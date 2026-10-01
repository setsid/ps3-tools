#!/usr/bin/env python3
# Copyright (c) 2026 setsid
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import re
import shutil
import struct
import sys

MARK = b"BO1XUID\x01"
HEAD = len(MARK) + 4

USRDIR_PATH = "/dev_hdd0/game/%s/USRDIR/np_cache.dat"

ACCOUNT_ID_BYTES = 8

TITLE_ID_LENGTH = 9

CONTENT_ID = re.compile(r"-([A-Z]{4}\d{5})_")

FNID_CELL_FS_OPEN = 0x718BF5F8
FNID_CELL_FS_READ = 0x4D5FF8E2
FNID_CELL_FS_CLOSE = 0x2CB51F0D

PRX_PARAM_MAGIC = 0x1B434CEC
PT_PRX_PARAM = 0x60000002


class NotThisBuild(Exception):
    pass


Segment = struct.Struct(">II QQQ QQQ")


def load_segments(data):
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 2:
        return None
    phoff = struct.unpack_from(">Q", data, 0x20)[0]
    phentsize, phnum = struct.unpack_from(">HH", data, 0x36)
    out = []
    for index in range(phnum):
        base = phoff + index * phentsize
        if base + 0x38 > len(data):
            break
        p_type, flags = struct.unpack_from(">II", data, base)
        offset, vaddr = struct.unpack_from(">QQ", data, base + 0x08)
        filesz = struct.unpack_from(">Q", data, base + 0x20)[0]
        out.append((p_type, flags, offset, vaddr, filesz))
    return out


def executable_segment(segments):
    found = [item for item in (segments or [])
             if item[0] == 1 and item[4] and (item[1] & 1)]
    if len(found) != 1:
        raise NotThisBuild(
            f"the image has {len(found)} loadable executable segments and "
            f"this fix is written for one")
    _type, _flags, offset, vaddr, filesz = found[0]
    return offset, vaddr, filesz


class Image:
    def __init__(self, data):
        self.data = data
        self.segments = load_segments(data)
        if self.segments is None:
            raise NotThisBuild("this is not a 64 bit big endian ELF, so it is "
                               "not a decrypted PS3 executable")
        self.offset, self.base, self.size = executable_segment(self.segments)
        self.end = self.base + self.size

    def contains(self, vaddr, length=4):
        return self.base <= vaddr and vaddr + length <= self.end

    def at(self, vaddr):
        if not self.contains(vaddr):
            raise NotThisBuild(f"{vaddr:08X} is outside the executable "
                               f"segment")
        return self.offset + (vaddr - self.base)

    def word(self, vaddr):
        return struct.unpack_from(">I", self.data, self.at(vaddr))[0]

    def vaddr_of(self, file_offset):
        return self.base + (file_offset - self.offset)

    def locate(self, vaddr, length=4):
        for p_type, _flags, offset, base, filesz in self.segments:
            if p_type != 1 or not filesz:
                continue
            if base <= vaddr and vaddr + length <= base + filesz:
                return offset + (vaddr - base)
        return None

    def read_word(self, vaddr):
        position = self.locate(vaddr)
        if position is None:
            return None
        return struct.unpack_from(">I", self.data, position)[0]

    def words(self):
        data = self.data
        for position in range(self.offset, self.offset + self.size - 3, 4):
            yield (self.base + (position - self.offset),
                   struct.unpack_from(">I", data, position)[0])

    def find_words(self, pattern):
        end = self.offset + self.size
        for match in re.finditer(pattern, self.data[self.offset:end]):
            position = self.offset + match.start()
            if (position - self.offset) % 4 or position + 4 > end:
                continue
            yield (self.vaddr_of(position),
                   struct.unpack_from(">I", self.data, position)[0])


def _op(word):
    return word >> 26


def _rt(word):
    return (word >> 21) & 31


def _ra(word):
    return (word >> 16) & 31


def _simm(word):
    value = word & 0xFFFF
    return value - 0x10000 if value & 0x8000 else value


def is_branch(word, link=None):
    if _op(word) != 18 or (word & 2):
        return False
    return link is None or bool(word & 1) == link


def branch_target(vaddr, word):
    offset = word & 0x03FFFFFC
    if offset & 0x02000000:
        offset -= 0x04000000
    return (vaddr + offset) & 0xFFFFFFFF


def is_prologue(word):
    return (_op(word) == 62 and _rt(word) == 1 and _ra(word) == 1
            and (word & 3) == 1)


FIRST_PAIR = re.compile(rb"[\x88-\x8b].\x00\x00[\x98-\x9b].\x00\x07",
                        re.DOTALL)


def find_reversals(image):
    found = []
    for vaddr, _word in image.find_words(FIRST_PAIR):
        if not image.contains(vaddr, 64):
            break
        source = destination = None
        for step in range(8):
            load = image.word(vaddr + step * 8)
            store = image.word(vaddr + step * 8 + 4)
            if _op(load) != 34 or _op(store) != 38:
                break
            if (load & 0xFFFF) != step or (store & 0xFFFF) != (7 - step):
                break
            if _rt(load) != _rt(store):
                break
            if source is None:
                source, destination = _ra(load), _ra(store)
            elif (_ra(load), _ra(store)) != (source, destination):
                break
        else:
            found.append(vaddr)
    return found


def find_length_setups(image, register=8, length=8, window=0x60, wanted=6):
    pattern = struct.pack(">I", (14 << 26) | (register << 21) | length)
    found = []
    start = image.offset
    limit = image.offset + image.size
    while True:
        position = image.data.find(pattern, start, limit)
        if position < 0:
            return found
        start = position + 1
        if (position - image.offset) % 4:
            continue
        vaddr = image.vaddr_of(position)
        loads = 0
        for step in range(1, window // 4 + 1):
            if not image.contains(vaddr + step * 4):
                break
            if _op(image.word(vaddr + step * 4)) == 34:
                loads += 1
        if loads >= wanted:
            found.append(vaddr)


def enclosing_function(image, vaddr, limit=0x4000):
    for step in range(0, limit, 4):
        here = vaddr - step
        if not image.contains(here):
            break
        if is_prologue(image.word(here)):
            return here
    raise NotThisBuild(
        f"no function prologue within {limit:#x} bytes before {vaddr:08X}")


def find_get_user_id(image):
    by_reversal = set()
    for vaddr in find_reversals(image):
        try:
            by_reversal.add(enclosing_function(image, vaddr))
        except NotThisBuild:
            continue
    by_length = set()
    for vaddr in find_length_setups(image):
        try:
            by_length.add(enclosing_function(image, vaddr))
        except NotThisBuild:
            continue
    both = sorted(by_reversal & by_length)
    if len(both) == 1:
        return both[0]
    raise NotThisBuild(
        f"the byte reversal signature and the length signature agree on "
        f"{len(both)} functions, and this fix needs exactly one. The "
        f"reversal matched {len(by_reversal)} and the length matched "
        f"{len(by_length)}")


ANY_BRANCH = re.compile(rb"[\x48-\x4b]", re.DOTALL)


def find_callers(image, target):
    return [vaddr for vaddr, word in image.find_words(ANY_BRANCH)
            if is_branch(word, link=True)
            and branch_target(vaddr, word) == target]


def find_marked_calls(image):
    return [vaddr for vaddr, word in image.find_words(ANY_BRANCH)
            if is_branch(word, link=True)
            and cave_head(image, branch_target(vaddr, word))]


def find_hook(image, get_user_id):
    callers = find_callers(image, get_user_id)
    marked = find_marked_calls(image)
    if len(marked) > 1:
        raise NotThisBuild(
            f"{len(marked)} calls lead into a cave this fix wrote, and there "
            f"should be one. This file has been patched more than once")
    if marked:
        return marked[0], callers
    if not callers:
        raise NotThisBuild(f"nothing calls the function at "
                           f"{get_user_id:08X}, so it is not getUserID")
    return callers[0], callers


def find_bytes(image, wanted):
    position = image.data.find(wanted, image.offset,
                               image.offset + image.size)
    if position < 0:
        raise NotThisBuild(f"{wanted!r} is not in the executable segment")
    return image.vaddr_of(position)


def find_address_builds(image, target, window=8):
    high = (target >> 16) & 0xFFFF
    pattern = re.compile(
        rb"[\x3c-\x3f]." + re.escape(struct.pack(">H", high)), re.DOTALL)
    found = []
    for vaddr, word in image.find_words(pattern):
        if _op(word) != 15 or (word & 0xFFFF) != high:
            continue
        register = _rt(word)
        for step in range(1, window + 1):
            if not image.contains(vaddr + step * 4):
                break
            second = image.word(vaddr + step * 4)
            if _op(second) == 14 and _ra(second) == register:
                if (high << 16) + _simm(second) == target:
                    found.append(vaddr + step * 4)
                break
            if _op(second) == 24 and _rt(second) == register:
                if (high << 16) + (second & 0xFFFF) == target:
                    found.append(vaddr + step * 4)
                break
    return found


def find_formatter(image, format_string, window=0x30):
    targets = set()
    for vaddr in find_address_builds(image, format_string):
        for step in range(1, window // 4 + 1):
            if not image.contains(vaddr + step * 4):
                break
            word = image.word(vaddr + step * 4)
            if is_branch(word, link=False):
                targets.add(branch_target(vaddr + step * 4, word))
                break
            if is_branch(word, link=True):
                break
    if len(targets) == 1:
        return targets.pop()
    raise NotThisBuild(
        f"the references to the format string branch to {len(targets)} "
        f"different places, and this fix needs them to agree on one")


def title_id_from_content_id(content_id):
    found = CONTENT_ID.search((content_id or "").upper())
    if not found:
        raise NotThisBuild(
            f"{content_id!r} is not a content ID with a title in it, so "
            f"there is no folder to tell the fix to read from")
    return found.group(1)


def np_cache_path(title_id):
    title_id = (title_id or "").upper()
    if len(title_id) != TITLE_ID_LENGTH or not title_id.isalnum() \
            or not title_id.isascii():
        raise NotThisBuild(
            f"{title_id!r} is not a title ID. It has to be "
            f"{TITLE_ID_LENGTH} upper case letters and digits, and the fix "
            f"will not write a path built from anything else")
    return USRDIR_PATH % title_id


def prx_param(image):
    for p_type, _flags, offset, vaddr, filesz in image.segments:
        if p_type != PT_PRX_PARAM or filesz < 0x20:
            continue
        size, magic = struct.unpack_from(">II", image.data, offset)
        if magic == PRX_PARAM_MAGIC:
            return struct.unpack_from(">II", image.data, offset + 24)
    raise NotThisBuild("the image has no PRX parameter segment, so its "
                       "imports cannot be resolved")


def imports(image):
    start, end = prx_param(image)
    found = {}
    vaddr = start
    while start <= vaddr < end:
        position = image.locate(vaddr, 0x2C)
        if position is None:
            break
        size = image.data[position]
        if size < 0x2C:
            break
        count = struct.unpack_from(">H", image.data, position + 6)[0]
        nids, functions = struct.unpack_from(">II", image.data, position + 20)
        for index in range(count):
            nid = image.read_word(nids + index * 4)
            thunk = image.read_word(functions + index * 4)
            if nid is None or thunk is None:
                break
            found.setdefault(nid, thunk)
        vaddr += size
    return found


def find_import(table, fnid, name):
    thunk = table.get(fnid)
    if thunk is None:
        raise NotThisBuild(f"this binary does not import {name}, which the "
                           f"fix needs to read the account ID")
    return thunk


def find_cave(image, needed):
    window = image.data[image.offset:image.offset + image.size]
    best = None
    for match in re.finditer(rb"\x00{64,}", window):
        start = image.offset + match.start()
        length = match.end() - match.start()
        padding = -start % 4
        start += padding
        length -= padding
        if length >= needed and (best is None or length > best[1]):
            best = (start, length)
    if best is None:
        raise NotThisBuild(
            f"there is no run of {needed} free bytes in the executable "
            f"segment to put the fix's own code in")
    return image.vaddr_of(best[0]), best[1]


def _d(op, rt, ra, si):
    return (op << 26) | (rt << 21) | (ra << 16) | (si & 0xFFFF)


def _ds(op, rt, ra, ds, xo):
    return (op << 26) | (rt << 21) | (ra << 16) | (ds & 0xFFFC) | xo


def lis(rt, value):
    return _d(15, rt, 0, value)


def ori(ra, rs, value):
    return (24 << 26) | (rs << 21) | (ra << 16) | (value & 0xFFFF)


def addi(rt, ra, value):
    return _d(14, rt, ra, value)


def li(rt, value):
    return _d(14, rt, 0, value)


def mr(rt, rs):
    return (31 << 26) | (rs << 21) | (rt << 16) | (rs << 11) | (444 << 1)


def std(rs, ra, d):
    return _ds(62, rs, ra, d, 0)


def stdu(rs, ra, d):
    return _ds(62, rs, ra, d, 1)


def ld(rt, ra, d):
    return _ds(58, rt, ra, d, 0)


def lwz(rt, ra, d):
    return _d(32, rt, ra, d)


def extsw(ra, rs):
    return (31 << 26) | (rs << 21) | (ra << 16) | (986 << 1)


def mflr(rt):
    return (31 << 26) | (rt << 21) | (8 << 16) | (339 << 1)


def mtlr(rs):
    return (31 << 26) | (rs << 21) | (8 << 16) | (467 << 1)


def blr():
    return (19 << 26) | (20 << 21) | (16 << 1)


def cmpwi(bf, ra, value):
    return (11 << 26) | (bf << 23) | (ra << 16) | (value & 0xFFFF)


def cmpdi(bf, ra, value):
    return (11 << 26) | (bf << 23) | (1 << 21) | (ra << 16) | (value & 0xFFFF)


def cmpd(bf, ra, rb):
    return (31 << 26) | (bf << 23) | (1 << 21) | (ra << 16) | (rb << 11)


def bl(frm, to):
    offset = to - frm
    if not -(1 << 25) <= offset < (1 << 25):
        raise NotThisBuild(f"a call from {frm:08X} to {to:08X} is "
                           f"{abs(offset):#x} bytes, which is further than "
                           f"one branch reaches")
    return (18 << 26) | (offset & 0x03FFFFFC) | 1


def b(frm, to):
    offset = to - frm
    if not -(1 << 25) <= offset < (1 << 25):
        raise NotThisBuild(f"a branch from {frm:08X} to {to:08X} is "
                           f"{abs(offset):#x} bytes, which is further than "
                           f"one branch reaches")
    return (18 << 26) | (offset & 0x03FFFFFC)


def bc(bo, bi, frm, to):
    offset = to - frm
    if not -(1 << 15) <= offset < (1 << 15):
        raise NotThisBuild("a conditional branch inside the cave is out of "
                           "range, which means the cave has been built wrong")
    return (16 << 26) | (bo << 21) | (bi << 16) | (offset & 0xFFFC)


def beq(frm, to, cr=0):
    return bc(12, cr * 4 + 2, frm, to)


def bne(frm, to, cr=0):
    return bc(4, cr * 4 + 2, frm, to)


def load32(rt, value):
    return [lis(rt, (value >> 16) & 0xFFFF), ori(rt, rt, value & 0xFFFF)]


FRAME = 0x100
FD = 0x70
NREAD = 0x78
ACCOUNT = 0x80
SAVE_R30 = 0xE8
SAVE_R31 = 0xF0
LR_SLOT = FRAME + 0x10


class Landmarks:
    def __init__(self, get_user_id, hook, callers, format_string, formatter,
                 fs_open, fs_read, fs_close, cave, cave_size):
        self.get_user_id = get_user_id
        self.hook = hook
        self.callers = callers
        self.format_string = format_string
        self.formatter = formatter
        self.fs_open = fs_open
        self.fs_read = fs_read
        self.fs_close = fs_close
        self.cave = cave
        self.cave_size = cave_size

    def as_dict(self):
        return {"getUserID": self.get_user_id, "hook": self.hook,
                "callers": list(self.callers), "%llu": self.format_string,
                "va": self.formatter, "cellFsOpen": self.fs_open,
                "cellFsRead": self.fs_read, "cellFsClose": self.fs_close,
                "cave": self.cave, "cave_size": self.cave_size}

    def __repr__(self):
        said = []
        for name, value in self.as_dict().items():
            if name == "callers":
                continue
            said.append(f"{name}={value:08X}" if isinstance(value, int)
                        else f"{name}={value}")
        return "Landmarks(" + ", ".join(said) + ")"


CAVE_HEADROOM = 512


def find_landmarks(image):
    get_user_id = find_get_user_id(image)
    hook, callers = find_hook(image, get_user_id)
    format_string = find_bytes(image, b"%llu\x00")
    formatter = find_formatter(image, format_string)
    table = imports(image)
    fs_open = find_import(table, FNID_CELL_FS_OPEN, "cellFsOpen")
    fs_read = find_import(table, FNID_CELL_FS_READ, "cellFsRead")
    fs_close = find_import(table, FNID_CELL_FS_CLOSE, "cellFsClose")
    cave, size = find_cave(image, CAVE_HEADROOM)
    return Landmarks(get_user_id, hook, callers, format_string, formatter,
                     fs_open, fs_read, fs_close, cave, size)


def cave_head(image, entry):
    start = entry - HEAD
    position = image.locate(start, HEAD)
    if position is None:
        return None
    if image.data[position:position + len(MARK)] != MARK:
        return None
    length = struct.unpack_from(">I", image.data, position + len(MARK))[0]
    if not HEAD <= length <= (1 << 20):
        return None
    return start, length


def build_cave(marks, cave, paths):
    entry = cave + HEAD
    code = []

    def here():
        return entry + len(code) * 4

    def emit(*words):
        code.extend(words)
        return len(code) - len(words)

    def address(index):
        return entry + index * 4

    emit(mflr(0))
    emit(stdu(1, 1, -FRAME))
    emit(std(0, 1, LR_SLOT))
    emit(std(31, 1, SAVE_R31))
    emit(std(30, 1, SAVE_R30))
    emit(mr(31, 3))

    starts = []
    failures = []
    successes = []
    slots = []
    for number, _path in enumerate(paths):
        starts.append(len(code))
        slots.append(emit(*load32(3, 0)))

        emit(li(4, 0))
        emit(addi(5, 1, FD))
        emit(li(6, 0))
        emit(li(7, 0))
        emit(bl(here(), marks.fs_open))
        emit(cmpwi(0, 3, 0))
        open_failed = emit(0)

        emit(lwz(3, 1, FD))
        emit(extsw(3, 3))
        emit(addi(4, 1, ACCOUNT))
        emit(li(5, ACCOUNT_ID_BYTES))
        emit(addi(6, 1, NREAD))
        emit(bl(here(), marks.fs_read))
        emit(mr(30, 3))

        emit(lwz(3, 1, FD))
        emit(extsw(3, 3))
        emit(bl(here(), marks.fs_close))

        emit(cmpwi(0, 30, 0))
        read_failed = emit(0)
        emit(ld(4, 1, NREAD))
        emit(cmpdi(0, 4, ACCOUNT_ID_BYTES))
        short_read = emit(0)

        failures.append((open_failed, read_failed, short_read))
        if number < len(paths) - 1:
            successes.append(emit(0))

    formatting = len(code)
    emit(*load32(3, marks.format_string))
    emit(ld(4, 1, ACCOUNT))
    emit(bl(here(), marks.formatter))
    emit(cmpdi(0, 3, 0))
    no_string = emit(0)
    emit(bl(here(), marks.get_user_id))
    done = emit(0)

    fallback = len(code)
    emit(mr(3, 31))
    emit(bl(here(), marks.get_user_id))

    epilogue = len(code)
    emit(ld(0, 1, LR_SLOT))
    emit(ld(31, 1, SAVE_R31))
    emit(ld(30, 1, SAVE_R30))
    emit(mtlr(0))
    emit(addi(1, 1, FRAME))
    emit(blr())

    for number, (open_failed, read_failed, short_read) in enumerate(failures):
        following = (starts[number + 1] if number + 1 < len(starts)
                     else fallback)
        for index in (open_failed, read_failed, short_read):
            code[index] = bne(address(index), address(following))
    for index in successes:
        code[index] = b(address(index), address(formatting))
    code[no_string] = beq(address(no_string), address(fallback))
    code[done] = b(address(done), address(epilogue))

    strings = [path.encode("ascii") + b"\x00" for path in paths]
    at = entry + len(code) * 4
    for number, encoded in enumerate(strings):
        code[slots[number]] = lis(3, (at >> 16) & 0xFFFF)
        code[slots[number] + 1] = ori(3, 3, at & 0xFFFF)
        at += len(encoded)

    blob = bytearray(MARK) + b"\x00\x00\x00\x00"
    for word in code:
        blob += struct.pack(">I", word)
    for encoded in strings:
        blob += encoded
    struct.pack_into(">I", blob, len(MARK), len(blob))
    return bytes(blob), entry


STOCK = "stock"
PATCHED = "patched"


def find_site(data):
    image = Image(data)
    marks = find_landmarks(image)
    offset = image.at(marks.hook)
    word = image.word(marks.hook)
    if not is_branch(word, link=True):
        return offset, None
    target = branch_target(marks.hook, word)
    if target == marks.get_user_id:
        return offset, STOCK
    if cave_head(image, target):
        return offset, PATCHED
    return offset, None


def apply(data, content_id):
    title_id = title_id_from_content_id(content_id)
    _offset, state = find_site(data)
    if state is None:
        raise NotThisBuild(
            "the call this fix replaces has already been changed to "
            "something else, so the file is left alone")
    if state == PATCHED:
        data = restore(data)
    image = Image(data)
    marks = find_landmarks(image)
    paths = [np_cache_path(title_id)]
    blob, entry = build_cave(marks, marks.cave, paths)
    if len(blob) > marks.cave_size:
        raise NotThisBuild(
            f"the fix needs {len(blob)} bytes and the largest free run in "
            f"this build is {marks.cave_size}")
    out = bytearray(data)
    cave_at = image.at(marks.cave)
    if any(out[cave_at:cave_at + len(blob)]):
        raise NotThisBuild(
            f"the {len(blob)} bytes at {marks.cave:08X} are not all zero, so "
            f"this is not free space and nothing has been written")
    out[cave_at:cave_at + len(blob)] = blob
    hook_at = image.at(marks.hook)
    struct.pack_into(">I", out, hook_at, bl(marks.hook, entry))
    return bytes(out), {"hook": marks.hook, "offset": hook_at,
                        "cave": marks.cave, "entry": entry,
                        "bytes": len(blob), "paths": paths,
                        "title_id": title_id,
                        "landmarks": marks.as_dict()}


def restore(data):
    image = Image(data)
    get_user_id = find_get_user_id(image)
    hook, _callers = find_hook(image, get_user_id)
    out = bytearray(data)
    word = image.word(hook)
    if is_branch(word, link=True):
        head = cave_head(image, branch_target(hook, word))
        if head:
            start, length = head
            position = image.locate(start, length)
            if position is not None:
                out[position:position + length] = b"\x00" * length
    struct.pack_into(">I", out, image.at(hook), bl(hook, get_user_id))
    return bytes(out)


def sha1(path):
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("binary", help="decrypted Black Ops 1 MP ELF")
    parser.add_argument("-o", "--output",
                        help="write here instead of in place")
    parser.add_argument("--content-id",
                        help="the content ID out of this file's own SELF "
                             "header, which scetool -i prints. The title in "
                             "it says which folder the fix reads "
                             "np_cache.dat from")
    parser.add_argument("--check", action="store_true",
                        help="report what was found and the state, then stop")
    parser.add_argument("--restore", action="store_true",
                        help="put the original call back")
    args = parser.parse_args()

    data = open(args.binary, "rb").read()
    print("input   %s" % args.binary)
    print("size    %d bytes" % len(data))
    print("sha1    %s" % sha1(args.binary))

    try:
        image = Image(data)
        marks = find_landmarks(image)
    except NotThisBuild as exc:
        sys.exit("this is not a build the fix understands: %s" % exc)

    for name, value in marks.as_dict().items():
        if name == "callers":
            print("callers %s" % " ".join("%08X" % item for item in value))
        elif name == "cave_size":
            print("free    %d bytes at the cave" % value)
        else:
            print("%-7s %08X" % (name, value))

    _offset, state = find_site(data)
    print("state   %s" % (state or "not recognised"))
    if args.check:
        return
    if state is None:
        sys.exit("the hook calls something this program did not write, so it "
                 "is left alone")

    if args.restore:
        if state == STOCK:
            print("nothing to do, already stock")
            return
        out = restore(data)
    else:
        if state == PATCHED:
            print("nothing to do, already patched")
            return
        if not args.content_id:
            sys.exit("--content-id is needed to patch. Read it off the SELF "
                     "with scetool -i; it looks like "
                     "EP0002-BLES01031_00-CODBLOPSPATCH012. There is no "
                     "default because a default would be one title's folder "
                     "written into every other title's patch.")
        out, what = apply(data, args.content_id)
        print()
        print("title   %s" % what["title_id"])
        for path in what["paths"]:
            print("path    %s" % path)
        print("cave    %08X, %d bytes" % (what["cave"], what["bytes"]))

    destination = args.output or args.binary
    if args.output:
        shutil.copyfile(args.binary, destination)
    open(destination, "wb").write(out)
    print("wrote   %s" % destination)
    print("sha1    %s" % hashlib.sha1(out).hexdigest())


if __name__ == "__main__":
    main()
