#!/usr/bin/env python3
# Copyright (c) 2026 setsid
# SPDX-License-Identifier: MIT

import argparse
import hashlib
import struct
import sys

ANCHOR = bytes.fromhex(
    "88090017"
    "89490014"
    "89090015"
    "88e90016"
    "980b0017"
    "994b0014"
    "990b0015"
    "98eb0016")

HOOK_STOCK = 0x80010098

CONTINUATION = 0x90190024

CACHE_POINTER = 0x0072BACC
CACHE_POINTER_VALUE = 0x020AEFE0

CAVE = 0x006EC100

USER_ID_AT = 0xB0

CACHE_ID_AT = 8
CACHE_VALID_AT = 4

STOCK = "stock"
PATCHED = "patched"

EXTENDS_SEGMENT = True


class NotThisBuild(Exception):
    pass


def load_program_headers(data):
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
        filesz, memsz = struct.unpack_from(">QQ", data, base + 0x20)
        out.append((index, p_type, flags, offset, vaddr, filesz, memsz))
    return out


class Image:
    def __init__(self, data, holding=None):
        self.data = data
        self.headers = load_program_headers(data)
        if self.headers is None:
            raise NotThisBuild("this is not a 64 bit big endian ELF, so it is "
                               "not a decrypted PS3 executable")
        found = [item for item in self.headers
                 if item[1] == 1 and item[5] and (item[2] & 1)]
        if not found:
            raise NotThisBuild(
                "the image has no loadable executable segment, so it is not "
                "a decrypted PS3 executable")
        if holding is not None:
            found = [item for item in found
                     if item[3] <= holding < item[3] + item[5]] or found
        if len(found) != 1:
            raise NotThisBuild(
                f"the image has {len(found)} loadable executable segments "
                f"and this fix cannot tell which one holds the game's own "
                f"code")
        self.code = found[0]
        self.phoff = struct.unpack_from(">Q", data, 0x20)[0]
        self.phentsize = struct.unpack_from(">H", data, 0x36)[0]

    @property
    def base(self):
        _index, _type, _flags, offset, vaddr, _filesz, _memsz = self.code
        return vaddr - offset

    def at(self, vaddr):
        offset = vaddr - self.base
        if offset < 0 or offset + 4 > len(self.data):
            raise NotThisBuild(
                f"{vaddr:08X} is outside the file, which is "
                f"{len(self.data)} bytes")
        return offset

    def covers(self, vaddr, length=4):
        _index, _type, _flags, _offset, start, filesz, memsz = self.code
        end = start + min(filesz, memsz)
        return start <= vaddr and vaddr + length <= end

    def word(self, vaddr):
        return struct.unpack_from(">I", self.data, self.at(vaddr))[0]


def ha_lo(value):
    low = value & 0xFFFF
    high = ((value >> 16) + (1 if low & 0x8000 else 0)) & 0xFFFF
    return high, low


def lis(register, half):
    return 0x3C000000 | (register << 21) | (half & 0xFFFF)


def lwz(target, base, displacement):
    return 0x80000000 | (target << 21) | (base << 16) \
        | (displacement & 0xFFFF)


def branch(source, target):
    distance = target - source
    if distance & 3 or not -(1 << 25) <= distance < (1 << 25):
        raise NotThisBuild(
            f"the branch from {source:08X} to {target:08X} is {distance} "
            f"bytes, which a single branch instruction cannot reach")
    return 0x48000000 | (distance & 0x03FFFFFC)


def cave_words(hook, cave, pointer=CACHE_POINTER, displaced=HOOK_STOCK):
    high, low = ha_lo(pointer)
    words = [
        displaced,
        0xE9010000 | (USER_ID_AT & 0xFFFF),
        0x2C280000,
        0x4182001C,
        lis(11, high),
        lwz(11, 11, low),
        0xF9000008 | (11 << 16) | CACHE_ID_AT,
        0x7C2004AC,
        0x39400001,
        0x99400004 | (11 << 16) | CACHE_VALID_AT,
    ]
    home = cave + len(words) * 4
    words.append(branch(home, hook + 4))
    return words


def cave_bytes(hook, cave, pointer=CACHE_POINTER, displaced=HOOK_STOCK):
    return b"".join(struct.pack(">I", word)
                    for word in cave_words(hook, cave, pointer, displaced))


CAVE_BYTES = len(cave_words(0, 0)) * 4


def hook_offset(data):
    hits = []
    seen = []
    start = 0
    while True:
        found = data.find(ANCHOR, start)
        if found < 0:
            break
        start = found + 4
        site = found + len(ANCHOR)
        if site + 8 > len(data):
            continue
        after = struct.unpack_from(">I", data, site + 4)[0]
        seen.append(after)
        if after == CONTINUATION:
            hits.append(site)
    if not hits and seen:
        raise NotThisBuild(
            f"the instruction after the hook reads "
            f"{seen[0]:08X} and this fix returns to {CONTINUATION:08X}")
    if not hits:
        raise NotThisBuild(
            "the auth reply parser this fix hooks was not found, so this is "
            "not a build it was written for")
    if len(hits) > 1:
        raise NotThisBuild(
            f"the signature matched {len(hits)} places, so which one to hook "
            f"is ambiguous and nothing has been changed")
    return hits[0]


def read(data):
    offset = hook_offset(data)
    image = Image(data, holding=offset)
    return image, image.base + offset


def find_hook(data):
    return read(data)[1]


def find_site(data):
    data = bytes(data)
    image, hook = read(data)
    offset = image.at(hook)
    word = image.word(hook)
    if word == HOOK_STOCK:
        return offset, STOCK
    if (word & 0xFC000003) != 0x48000000:
        return offset, None
    distance = word & 0x03FFFFFC
    if distance & (1 << 25):
        distance -= (1 << 26)
    target = hook + distance
    try:
        at = image.at(target)
    except NotThisBuild:
        return offset, None
    wanted = cave_bytes(hook, target)
    if data[at:at + len(wanted)] == wanted:
        return offset, PATCHED
    return offset, None


def check(data):
    data = bytes(data)
    image, hook = read(data)
    word = image.word(hook)
    if word not in (HOOK_STOCK,) and find_site(data)[1] != PATCHED:
        raise NotThisBuild(
            f"the instruction at {hook:08X} reads {word:08X} and the fix "
            f"displaces {HOOK_STOCK:08X}")
    after = image.word(hook + 4)
    if after != CONTINUATION:
        raise NotThisBuild(
            f"the instruction at {hook + 4:08X} reads {after:08X} and this "
            f"fix returns to {CONTINUATION:08X}")
    pointer = image.word(CACHE_POINTER)
    if pointer != CACHE_POINTER_VALUE:
        raise NotThisBuild(
            f"the identity cache pointer at {CACHE_POINTER:08X} reads "
            f"{pointer:08X} and this fix is written for "
            f"{CACHE_POINTER_VALUE:08X}")
    return {"hook": hook, "offset": image.at(hook), "cave": CAVE,
            "cache_pointer": CACHE_POINTER, "cache": pointer}


def coverage(data, through=None):
    image = Image(data, holding=hook_offset(data))
    end = CAVE + CAVE_BYTES if through is None else through
    index, _type, _flags, offset, vaddr, filesz, memsz = image.code
    needed = end - vaddr
    if image.covers(CAVE, CAVE_BYTES):
        return True, index, filesz, filesz
    starts = [item[3] for item in image.headers
              if item[1] == 1 and item[5] and item[3] > offset + filesz]
    wanted = min(starts) - offset if starts else needed
    if wanted < needed:
        wanted = needed
    return False, index, filesz, wanted


def extend(data, wanted, index):
    image = Image(data, holding=hook_offset(data))
    out = bytearray(data)
    base = image.phoff + index * image.phentsize
    offset = struct.unpack_from(">Q", out, base + 0x08)[0]
    if offset + wanted > len(out):
        raise NotThisBuild(
            f"the executable segment would have to run to {offset + wanted} "
            f"bytes and the file is {len(out)}")
    struct.pack_into(">QQ", out, base + 0x20, wanted, wanted)
    return bytes(out)


def apply(data):
    data = bytes(data)
    _offset, state = find_site(data)
    if state is None:
        raise NotThisBuild(
            "the instruction this fix replaces has already been changed to "
            "something else, so the file is left alone")
    if state == PATCHED:
        return data, {"already": True, **check(data)}
    facts = check(data)
    hook = facts["hook"]
    image = Image(data, holding=facts["offset"])
    cave_at = image.at(CAVE)
    blob = cave_bytes(hook, CAVE)
    if any(data[cave_at:cave_at + len(blob)]):
        raise NotThisBuild(
            f"the {len(blob)} bytes at {CAVE:08X} are not all zero, so this "
            f"is not free space and nothing has been written")
    covered, index, filesz, wanted = coverage(data)
    out = bytearray(data)
    out[cave_at:cave_at + len(blob)] = blob
    struct.pack_into(">I", out, facts["offset"], branch(hook, CAVE))
    result = bytes(out)
    if not covered:
        result = extend(result, wanted, index)
    facts.update({"already": False, "bytes": len(blob),
                  "segment": index, "was_executable": covered,
                  "filesz_was": filesz,
                  "filesz_now": filesz if covered else wanted})
    return result, facts


def restore(data):
    data = bytes(data)
    offset, state = find_site(data)
    if state != PATCHED:
        return data
    image = Image(data, holding=offset)
    out = bytearray(data)
    cave_at = image.at(CAVE)
    out[cave_at:cave_at + CAVE_BYTES] = b"\x00" * CAVE_BYTES
    struct.pack_into(">I", out, offset, HOOK_STOCK)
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
    parser.add_argument("binary", help="decrypted Modern Warfare 2 MP ELF")
    parser.add_argument("-o", "--output",
                        help="write here instead of in place")
    parser.add_argument("--check", action="store_true",
                        help="report what was found and the state, then stop")
    parser.add_argument("--restore", action="store_true",
                        help="put the displaced instruction back")
    args = parser.parse_args()

    data = open(args.binary, "rb").read()
    print("input   %s" % args.binary)
    print("size    %d bytes" % len(data))
    print("sha1    %s" % sha1(args.binary))

    try:
        facts = check(data)
        _offset, state = find_site(data)
    except NotThisBuild as exc:
        sys.exit("this is not a build the fix understands: %s" % exc)

    print("hook    %08X" % facts["hook"])
    print("cave    %08X" % facts["cave"])
    print("cache   %08X reads %08X" % (facts["cache_pointer"],
                                       facts["cache"]))
    print("state   %s" % (state or "not recognised"))
    covered, index, filesz, wanted = coverage(data)
    print("segment %d, filesz %08X, %s" % (
        index, filesz,
        "the cave is already executable" if covered
        else "would grow to %08X to make the cave executable" % wanted))
    if args.check:
        return
    if state is None:
        sys.exit("the instruction this fix replaces has been changed to "
                 "something else, so the file is left alone")

    if args.restore:
        if state == STOCK:
            print("nothing to do, already stock")
            return
        out = restore(data)
    else:
        if state == PATCHED:
            print("nothing to do, already patched")
            return
        out, what = apply(data)
        print("wrote   %d bytes at %08X" % (what["bytes"], what["cave"]))
        if not what["was_executable"]:
            print("grew    segment %d from %08X to %08X so the cave is "
                  "executable" % (what["segment"], what["filesz_was"],
                                  what["filesz_now"]))

    where = args.output or args.binary
    with open(where, "wb") as handle:
        handle.write(out)
    print("output  %s" % where)


if __name__ == "__main__":
    main()
