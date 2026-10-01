#!/usr/bin/env python3
import os
import struct

HERE = os.path.dirname(os.path.abspath(__file__))

SCE_MAGIC = 0x53434500
NPDRM_MAGIC = 0x4E504400

APP_INFO = 0x70
CONTROL_INFO = 0x3C0
CONTROL_SIZE = 0x100
TOTAL = CONTROL_INFO + CONTROL_SIZE


def self_header(key_revision, app_type, content_id, data_length,
                licence_type=3):
    data = bytearray(TOTAL)
    struct.pack_into(">IIHHIQQ", data, 0, SCE_MAGIC, 2, key_revision, 1,
                     0x4A0, 0xA80, data_length)
    struct.pack_into(">QQQQQQQQQQ", data, 0x20,
                     3, APP_INFO, 0x90, 0xD0, 0x5D2DFC, 0x290, 0x390,
                     CONTROL_INFO, CONTROL_SIZE, 0)
    struct.pack_into(">QIIQQ", data, APP_INFO,
                     0x1010000001000003, 0x01000002, 8,
                     0x0001000000000000, 0)
    position = CONTROL_INFO
    struct.pack_into(">IIQ", data, position, 1, 0x30, 1)
    position += 0x30
    struct.pack_into(">IIQ", data, position, 2, 0x40, 1)
    position += 0x40
    struct.pack_into(">IIQ", data, position, 3, 0x90, 0)
    body = position + 0x10
    struct.pack_into(">IIII", data, body, NPDRM_MAGIC, 1, licence_type,
                     app_type)
    encoded = content_id.encode("ascii")
    data[body + 0x10:body + 0x10 + len(encoded)] = encoded
    data[body + 0x50:body + 0x60] = bytes(range(0x10))
    return bytes(data)


def elf_header(entry=0):
    data = bytearray(0x40)
    data[0:4] = b"\x7fELF"
    data[4] = 2
    data[5] = 2
    data[6] = 1
    struct.pack_into(">HH", data, 0x10, 2, 0x15)
    struct.pack_into(">I", data, 0x14, 1)
    struct.pack_into(">QQQ", data, 0x18, entry, 0x40, 0)
    struct.pack_into(">HH", data, 0x36, 0x38, 0)
    return bytes(data)


def mw3_elf(patched):
    data = bytearray(0x200)
    data[0:0x40] = elf_header(0x340D20)
    site = 0x100
    words = [0x480FE2F9, 0x2C1B0002,
             0x3B800000 if patched else 0x607C0000, 0x4082009C]
    for index, word in enumerate(words):
        struct.pack_into(">I", data, site + 4 * index, word)
    return bytes(data)


FMT = b"crm %lld %s\x00"
FMT_OFFSET = 0x200
LOAD_BASE = 0x10000


def bo2_elf(patched):
    data = bytearray(0x300)
    data[0:0x40] = elf_header(0x10100)
    target = FMT_OFFSET + LOAD_BASE
    words = [
        0x3C800000 | ((target >> 16) & 0xFFFF),
        0x3BC40000 | (target & 0xFFFF),
        0x48000001,
        0x60670000,
        0x607F0000,
        0x388001B8,
        0x60C50000,
        0x60A60000,
        0x60000000 if patched else 0x48000001,
    ]
    for index, word in enumerate(words):
        struct.pack_into(">I", data, 0x100 + 4 * index, word)
    data[FMT_OFFSET:FMT_OFFSET + len(FMT)] = FMT
    return bytes(data)


def bo2_mp_elf(patched):
    data = bytearray(0x300)
    data[0:0x40] = elf_header(0x10100)
    target = FMT_OFFSET + LOAD_BASE
    words = [
        0x3C800000 | ((target >> 16) & 0xFFFF),
        0x3BC40000 | (target & 0xFFFF),
        0x48000001,
        0x60670000,
        0x388001B8,
        0x60000000,
        0x60C50000,
        0x60000000 if patched else 0x48000001,
    ]
    for index, word in enumerate(words):
        struct.pack_into(">I", data, 0x100 + 4 * index, word)
    data[FMT_OFFSET:FMT_OFFSET + len(FMT)] = FMT
    return bytes(data)


FILES = {
    "bo2/eboot-bles01717-stock.selfhdr":
        self_header(0x1C, 0x21, "EP0002-BLES01717_00-CODBLOPS2PATCH09",
                    11706540),
    "bo2/t6mp-bles01717-stock.selfhdr":
        self_header(0x1C, 0x20, "EP0002-BLES01717_00-CODBLOPS2PATCH09",
                    14215768),
    "bo2/eboot-blus31140-stock.selfhdr":
        self_header(0x1C, 0x21, "UP0002-BLUS31140_00-CODBLOPS2PATCH09",
                    11706540),
    "mw3/default_mp-bles01428-stock.selfhdr":
        self_header(0x19, 0x20, "EP0002-BLES01428_00-MW3P000000000124",
                    7578328),
    "mw3/default_mp-bles01428-wrong-app-type.selfhdr":
        self_header(0x19, 0x21, "EP0002-BLES01428_00-MW3P000000000124",
                    7578328),
    "bad/wrong-title.selfhdr":
        self_header(0x19, 0x20, "EP0002-BLES01702_00-TEKKENTAGTOURN2",
                    4194304),
    "bad/truncated.selfhdr":
        self_header(0x19, 0x20, "EP0002-BLES01428_00-MW3P000000000124",
                    7578328)[:0x100],
    "bad/short.selfhdr": b"SCE\x00\x00\x00\x00\x02",
    "bad/garbage.bin": bytes(range(256)) * 2,
    "bad/empty.bin": b"",
    "mw3/default_mp-stock.elf": mw3_elf(False),
    "mw3/default_mp-patched.elf": mw3_elf(True),
    "bo2/spzm-stock.elf": bo2_elf(False),
    "bo2/spzm-patched.elf": bo2_elf(True),
    "bo2/mp-stock.elf": bo2_mp_elf(False),
    "bo2/mp-patched.elf": bo2_mp_elf(True),
    "bad/not-a-game.elf": elf_header() + bytes(0x1C0),
}


def main():
    for name, content in FILES.items():
        path = os.path.join(HERE, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        print("%8d  %s" % (len(content), name))


if __name__ == "__main__":
    main()
