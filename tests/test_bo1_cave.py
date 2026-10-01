import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from ps3diag import patchstate
from test_bo1 import BASE, CAVE, IMAGE, build_image

bo1 = patchstate.patcher_module("bo1")


MASK = (1 << 64) - 1

MEMORY_SIZE = 0x40000

STACK_TOP = 0x30000

ONLINE_ID_AT = 0x20000

SCRATCH_AT = 0x20100

SENTINEL = 0x00F00000

XUID = 0x1122334455667788


class Unsupported(Exception):
    pass


def _signed(value, bits):
    top = 1 << (bits - 1)
    return value - (1 << bits) if value & top else value


def _signed64(value):
    return _signed(value & MASK, 64)


def _signed32(value):
    return _signed(value & 0xFFFFFFFF, 32)


class Machine:
    def __init__(self):
        self.memory = bytearray(MEMORY_SIZE)
        self.gpr = [0] * 32
        self.lr = 0
        self.cr = [[False] * 4 for _ in range(8)]
        self.pc = 0

    def write(self, address, raw):
        self.memory[address:address + len(raw)] = raw

    def read(self, address, length):
        return bytes(self.memory[address:address + length])

    def string(self, address):
        end = self.memory.index(0, address)
        return self.memory[address:end].decode("ascii")

    def map_image(self, image, data):
        position = image.locate(image.base, image.size)
        if position is None:
            raise AssertionError("the executable segment is not in the file")
        self.write(image.base, data[position:position + image.size])

    def put(self, register, value):
        self.gpr[register] = value & MASK

    def base_of(self, register):
        return 0 if register == 0 else self.gpr[register]

    def compare(self, field, left, right):
        self.cr[field] = [left < right, left > right, left == right, False]

    def step(self):
        if self.pc + 4 > len(self.memory):
            raise Unsupported("the machine ran off the end of memory at "
                              "%08X" % self.pc)
        word = struct.unpack_from(">I", self.memory, self.pc)[0]
        op = word >> 26
        rt = (word >> 21) & 31
        ra = (word >> 16) & 31
        rb = (word >> 11) & 31
        simm = _signed(word & 0xFFFF, 16)
        uimm = word & 0xFFFF
        ds = _signed(word & 0xFFFC, 16)
        self.pc += 4

        if op == 14:
            self.put(rt, self.base_of(ra) + simm)
        elif op == 15:
            self.put(rt, self.base_of(ra) + (simm << 16))
        elif op == 24:
            self.put(ra, self.gpr[rt] | uimm)
        elif op == 32:
            at = (self.base_of(ra) + simm) & MASK
            self.put(rt, struct.unpack_from(">I", self.memory, at)[0])
        elif op == 58 and (word & 3) == 0:
            at = (self.base_of(ra) + ds) & MASK
            self.put(rt, struct.unpack_from(">Q", self.memory, at)[0])
        elif op == 62 and (word & 3) in (0, 1):
            at = (self.base_of(ra) + ds) & MASK
            struct.pack_into(">Q", self.memory, at, self.gpr[rt])
            if word & 1:
                self.put(ra, at)
        elif op == 11:
            left = (_signed64(self.gpr[ra]) if (word >> 21) & 1
                    else _signed32(self.gpr[ra]))
            self.compare((word >> 23) & 7, left, simm)
        elif op == 31:
            self._extended(word, rt, ra, rb)
        elif op == 16:
            self._conditional(word)
        elif op == 18:
            target = self.pc - 4 + _signed(word & 0x03FFFFFC, 26)
            if word & 1:
                self.lr = self.pc
            self.pc = target & 0xFFFFFFFF
        elif op == 19 and (word >> 1) & 0x3FF == 16:
            self.pc = self.lr
        else:
            raise Unsupported("opcode %d at %08X (%08X) is not one this "
                              "interpreter knows" % (op, self.pc - 4, word))

    def _extended(self, word, rt, ra, rb):
        extended = (word >> 1) & 0x3FF
        if extended == 339:
            self.put(rt, self.lr)
        elif extended == 467:
            self.lr = self.gpr[rt]
        elif extended == 444:
            self.put(ra, self.gpr[rt] | self.gpr[rb])
        elif extended == 266:
            self.put(rt, self.gpr[ra] + self.gpr[rb])
        elif extended == 986:
            self.put(ra, _signed32(self.gpr[rt]))
        elif extended == 0:
            if (word >> 21) & 1:
                left, right = (_signed64(self.gpr[ra]),
                               _signed64(self.gpr[rb]))
            else:
                left, right = (_signed32(self.gpr[ra]),
                               _signed32(self.gpr[rb]))
            self.compare((word >> 23) & 7, left, right)
        else:
            raise Unsupported("extended opcode %d at %08X is not one this "
                              "interpreter knows" % (extended, self.pc - 4))

    def _conditional(self, word):
        bo = (word >> 21) & 31
        bi = (word >> 16) & 31
        bit = self.cr[bi // 4][bi % 4]
        if bo == 12:
            taken = bit
        elif bo == 4:
            taken = not bit
        else:
            raise Unsupported("BO=%d at %08X is a form of conditional branch "
                              "this interpreter does not know"
                              % (bo, self.pc - 4))
        if taken:
            self.pc = (self.pc - 4 + _signed(word & 0xFFFC, 16)) & 0xFFFFFFFF


ENOENT = 0x8001000A

EIO = 0x80010005


class Console:
    def __init__(self, files=None, read_errors=()):
        self.files = dict(files or {})
        self.read_errors = set(read_errors)
        self.opened = []
        self.user_ids = []
        self.formatted = []
        self.closed = 0
        self.handles = {}
        self.next_fd = 11

    def fs_open(self, machine):
        path = machine.string(machine.gpr[3])
        self.opened.append(path)
        if path not in self.files:
            machine.put(3, ENOENT)
            return
        fd = self.next_fd
        self.next_fd += 1
        self.handles[fd] = path
        struct.pack_into(">I", machine.memory, machine.gpr[5], fd)
        machine.put(3, 0)

    def fs_read(self, machine):
        path = self.handles[machine.gpr[3] & 0xFFFFFFFF]
        if path in self.read_errors:
            machine.put(3, EIO)
            return
        wanted = machine.gpr[5]
        raw = self.files[path][:wanted]
        machine.write(machine.gpr[4], raw)
        struct.pack_into(">Q", machine.memory, machine.gpr[6], len(raw))
        machine.put(3, 0)

    def fs_close(self, machine):
        self.closed += 1
        machine.put(3, 0)

    def va(self, machine):
        fmt = machine.string(machine.gpr[3])
        assert fmt == "%llu", "the cave asked va() for %r" % fmt
        self.formatted.append((fmt, machine.gpr[4]))
        text = ("%d" % machine.gpr[4]).encode("ascii") + b"\x00"
        machine.write(SCRATCH_AT, text)
        machine.put(3, SCRATCH_AT)

    def get_user_id(self, machine):
        self.user_ids.append(machine.string(machine.gpr[3]))
        machine.put(3, XUID)


ACCOUNT_ID = 3034630675101139701
ACCOUNT_TEXT = "3034630675101139701"
ONLINE_ID = "shtum_pill34"

MARKERS = {29: 0xAAAA0000AAAA0029,
           30: 0xBBBB0000BBBB0030,
           31: 0xCCCC0000CCCC0031}

STEP_LIMIT = 4000


class Result:
    def __init__(self, console, machine, what, data, steps):
        self.console = console
        self.machine = machine
        self.what = what
        self.data = data
        self.steps = steps

    @property
    def paths(self):
        return self.what["paths"]

    @property
    def finished(self):
        return self.machine.pc == SENTINEL


def content_id_for(title_id):
    return f"EP0002-{title_id}_00-CODBLOPSPATCH012"


def run_cave(files=None, read_errors=(), title_id="BLES01031",
             online_id=ONLINE_ID, image=None):
    data, what = bo1.apply(IMAGE if image is None else image,
                           content_id_for(title_id))
    machine = Machine()
    machine.map_image(bo1.Image(data), data)
    machine.write(ONLINE_ID_AT, online_id.encode("ascii") + b"\x00")

    console = Console(files, read_errors)
    marks = what["landmarks"]
    intercepts = {marks["cellFsOpen"]: console.fs_open,
                  marks["cellFsRead"]: console.fs_read,
                  marks["cellFsClose"]: console.fs_close,
                  marks["va"]: console.va,
                  marks["getUserID"]: console.get_user_id}

    machine.gpr[1] = STACK_TOP
    machine.gpr[3] = ONLINE_ID_AT
    for register, value in MARKERS.items():
        machine.gpr[register] = value
    machine.lr = SENTINEL
    machine.pc = what["entry"]

    steps = 0
    while machine.pc != SENTINEL:
        steps += 1
        if steps > STEP_LIMIT:
            raise AssertionError(
                "the cave was still running after %d instructions, having "
                "opened %r" % (STEP_LIMIT, console.opened))
        handler = intercepts.get(machine.pc)
        if handler is not None:
            handler(machine)
            machine.pc = machine.lr
            continue
        machine.step()
    return Result(console, machine, what, data, steps)


def account_file(value=ACCOUNT_ID, extra=b"shtum_pill34\x00\x00\x00\x00"):
    return struct.pack(">Q", value) + extra


def the_path(title_id="BLES01031"):
    _out, what = bo1.apply(IMAGE, content_id_for(title_id))
    return what["paths"][0]


REAL_FILE = "/dev_hdd0/home/00000001/np_cache.dat"


class TheCaveReachesTheAccountId(unittest.TestCase):
    def test_the_copy_being_readable_reaches_the_account(self):
        result = run_cave(files={the_path(): account_file()})
        self.assertEqual(result.console.user_ids, [ACCOUNT_TEXT])

    def test_the_account_id_is_read_big_endian_out_of_the_first_eight(self):
        result = run_cave(files={the_path(): account_file()})
        self.assertEqual(result.console.formatted, [("%llu", ACCOUNT_ID)])

    def test_the_copy_is_the_only_file_it_asks_for(self):
        result = run_cave(files={the_path(): account_file()})
        self.assertEqual(result.console.opened, result.paths)
        self.assertEqual(len(result.console.opened), 1)
        self.assertIn("/USRDIR/", result.console.opened[0])

    def test_the_real_file_is_never_asked_for_even_when_it_is_there(self):
        result = run_cave(files={REAL_FILE: account_file(42),
                                 the_path(): account_file()})
        self.assertNotIn(REAL_FILE, result.console.opened)
        self.assertEqual(result.console.user_ids, [ACCOUNT_TEXT])

    def test_the_path_follows_the_title_into_the_run(self):
        result = run_cave(title_id="NPEB00756", files={})
        self.assertEqual(result.console.opened,
                         ["/dev_hdd0/game/NPEB00756/USRDIR/np_cache.dat"])


class EveryFailureEndsUpWhereItStarted(unittest.TestCase):
    def test_the_path_not_opening_falls_back_to_the_original_pointer(self):
        result = run_cave(files={})
        self.assertEqual(result.console.user_ids, [ONLINE_ID])
        self.assertEqual(result.console.opened, result.paths)

    def test_the_fallback_is_the_pointer_and_not_a_copy_of_the_string(self):
        result = run_cave(files={}, online_id="somebody_else")
        self.assertEqual(result.console.user_ids, ["somebody_else"])

    def test_a_read_that_fails_falls_back_rather_than_using_rubbish(self):
        path = the_path()
        result = run_cave(files={path: account_file()}, read_errors=[path])
        self.assertEqual(result.console.opened, [path])
        self.assertEqual(result.console.user_ids, [ONLINE_ID])

    def test_a_short_read_falls_back_rather_than_using_what_arrived(self):
        result = run_cave(files={the_path(): b"\x2A\x1F\x88\x99"})
        self.assertEqual(result.console.user_ids, [ONLINE_ID])

    def test_getUserID_is_called_exactly_once_however_the_run_goes(self):
        path = the_path()
        runs = [run_cave(files={}),
                run_cave(files={path: account_file()}),
                run_cave(files={path: b"\x01\x02"}),
                run_cave(files={path: account_file()}, read_errors=[path])]
        for result in runs:
            self.assertEqual(len(result.console.user_ids), 1,
                             result.console.opened)

    def test_every_file_it_opened_is_closed_again(self):
        path = the_path()
        result = run_cave(files={path: account_file()}, read_errors=[path])
        self.assertEqual(result.console.closed, 1)

    def test_a_file_that_never_opened_is_not_closed(self):
        result = run_cave(files={})
        self.assertEqual(result.console.closed, 0)


class ItGivesTheGameBackWhatItBorrowed(unittest.TestCase):
    def setUp(self):
        _out, self.what = bo1.apply(IMAGE, content_id_for("BLES01031"))
        self.path = self.what["paths"][0]

    def test_it_returns_to_its_caller_rather_than_running_on(self):
        result = run_cave(files={self.path: account_file()})
        self.assertTrue(result.finished)

    def test_the_frame_is_unwound_on_every_way_out(self):
        for files, errors in (({}, ()),
                              ({self.path: account_file()}, ()),
                              ({self.path: b"\x01\x02"}, ()),
                              ({self.path: account_file()}, [self.path])):
            result = run_cave(files=files, read_errors=errors)
            self.assertEqual(result.machine.gpr[1], STACK_TOP,
                             result.console.opened)

    def test_the_non_volatile_registers_come_back_as_they_went_in(self):
        for files in ({}, {self.path: account_file()},
                      {self.path: b"\x01\x02"}):
            result = run_cave(files=files)
            for register, value in MARKERS.items():
                self.assertEqual(result.machine.gpr[register], value,
                                 "r%d after %r" % (register, files))

    def test_the_link_register_is_the_one_it_was_given(self):
        result = run_cave(files={self.path: account_file()})
        self.assertEqual(result.machine.lr, SENTINEL)

    def test_the_cave_is_where_the_patcher_said_it_put_it(self):
        self.assertEqual(self.what["cave"], BASE + CAVE)
        self.assertEqual(self.what["entry"], BASE + CAVE + bo1.HEAD)

    def test_it_runs_the_same_in_an_image_laid_out_differently(self):
        other = build_image(cave_size=0x3000)
        _out, what = bo1.apply(other, content_id_for("BLUS30591"))
        result = run_cave(files={what["paths"][0]: account_file()},
                          title_id="BLUS30591", image=other)
        self.assertEqual(result.console.user_ids, [ACCOUNT_TEXT])
        self.assertTrue(result.finished)


if __name__ == "__main__":
    unittest.main()
