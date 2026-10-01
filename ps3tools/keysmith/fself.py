import hashlib

from .errors import SigningFailed, UnsupportedSce
from .structs import (AppInfo, CONTROL_DIGEST, CONTROL_NPDRM, ControlInfo,
                      ElfHeader, NPDRM_MAGIC, NpdrmInfo, ProgramHeader,
                      SCE_HEADER_SELF, SCE_MAGIC, SECTION_INFO_ENCRYPTED,
                      SECTION_INFO_PLAIN, SceHeader, SceVersionInfo,
                      SectionInfo, SelfHeader, UNCOMPRESSED)

FAKE_KEY_REVISION = 0x8000

FAKE_METADATA_ROOM = 0x500

DIGEST_ELF_SHA1_AT = 0x14
DIGEST_FIRMWARE_AT = 0x28
DIGEST_MIN_SIZE = 0x30

JUNK_NOTE = "carried through unchanged; it is padding, not data"


def is_fake_signed(self_file):
    return self_file.sce.key_revision == FAKE_KEY_REVISION


def npdrm_block(self_file):
    for block in self_file.control_infos:
        if block.info_type != CONTROL_NPDRM:
            continue
        magic = int.from_bytes(block.payload[:4], "big")
        if magic != NPDRM_MAGIC:
            return None
        return NpdrmInfo.read(block.payload, self_file.path)
    return None


def has_zeroed_npdrm(self_file):
    for block in self_file.control_infos:
        if block.info_type == CONTROL_NPDRM:
            return not any(block.payload)
    return False


def to_elf(self_file):
    if not is_fake_signed(self_file):
        raise UnsupportedSce(
            "this is not a fake-signed SELF, so it needs keys and the SELF "
            "path rather than this one", path=self_file.path,
            field="key revision", expected=FAKE_KEY_REVISION,
            found=self_file.sce.key_revision)
    out = bytearray()

    def put(at, blob):
        end = at + len(blob)
        if end > len(out):
            out.extend(b"\x00" * (end - len(out)))
        out[at:end] = blob

    put(0, self_file.elf_header.pack())
    put(self_file.elf_header.phoff,
        b"".join(phdr.pack() for phdr in self_file.program_headers))

    for index, info in enumerate(self_file.section_infos):
        if index >= len(self_file.program_headers):
            break
        if info.compressed == 2:
            raise UnsupportedSce(
                "a fake-signed SELF with a compressed section",
                path=self_file.path, field=f"section {index} compressed",
                expected=1, found=info.compressed)
        phdr = self_file.program_headers[index]
        if not info.size:
            continue
        end = info.offset + info.size
        if end > len(self_file.raw):
            raise UnsupportedSce(
                "a section runs past the end of the file",
                path=self_file.path, field=f"section {index}",
                expected=end, found=len(self_file.raw))
        put(phdr.offset, self_file.raw[info.offset:end])

    if self_file.section_headers and self_file.elf_header.shoff:
        put(self_file.elf_header.shoff,
            b"".join(shdr.pack() for shdr in self_file.section_headers))
    return bytes(out)


def rebuild(template, elf):
    if not is_fake_signed(template):
        raise SigningFailed(
            "the template is not a fake-signed SELF", path=template.path,
            field="key revision", expected=FAKE_KEY_REVISION,
            found=template.sce.key_revision)
    out = bytearray(template.raw)
    for index, info in enumerate(template.section_infos):
        if index >= len(template.program_headers) or not info.size:
            continue
        phdr = template.program_headers[index]
        body = elf[phdr.offset:phdr.offset + phdr.filesz]
        if len(body) != phdr.filesz:
            raise SigningFailed(
                "the ELF is too short to hold a segment the template "
                "describes", path=template.path,
                field=f"segment {index}", expected=phdr.filesz,
                found=len(body))
        if len(body) != info.size:
            raise SigningFailed(
                "a segment is not the size the section info records, so the "
                "layout would have to move", path=template.path,
                field=f"section {index} size", expected=info.size,
                found=len(body))
        out[info.offset:info.offset + len(body)] = body
    return bytes(out)


def fill_npdrm(template_bytes, source_npdrm):
    from .self import SelfFile
    parsed = SelfFile(template_bytes, "rebuilt")
    at = parsed.self_header.control_info_offset
    for block in parsed.control_infos:
        if block.info_type == CONTROL_NPDRM:
            payload = source_npdrm.pack()
            if len(payload) != block.size - block.HEAD_SIZE:
                raise SigningFailed(
                    "the NPDRM block is not the size this file has room for",
                    field="NPDRM block size",
                    expected=block.size - block.HEAD_SIZE,
                    found=len(payload))
            out = bytearray(template_bytes)
            out[at + block.HEAD_SIZE:at + block.size] = payload
            return bytes(out)
        at += block.size
    raise SigningFailed("this file has no NPDRM control block to fill in",
                        field="control info")


def from_retail(template, elf, filename="", klicensee=b"", store=None):
    if is_fake_signed(template):
        raise SigningFailed(
            "the template is already fake signed, so rebuild() keeps its "
            "header rather than building a new one", path=template.path,
            field="key revision", expected="a retail key revision",
            found=template.sce.key_revision)
    elf = bytes(elf)
    elf_header = ElfHeader.read(elf, 0, template.path)
    program_headers = _check_shape(template, elf, elf_header)

    phnum = elf_header.phnum
    app_info_offset = SceHeader.SIZE + SelfHeader.SIZE
    elf_offset = app_info_offset + AppInfo.SIZE
    phdr_offset = elf_offset + ElfHeader.SIZE
    section_info_offset = phdr_offset + phnum * ProgramHeader.SIZE
    sce_version_offset = section_info_offset + phnum * SectionInfo.SIZE
    control_info_offset = sce_version_offset + SceVersionInfo.SIZE

    control_infos = _fake_control_infos(template, elf, filename, klicensee,
                                        store)
    control_info_size = sum(block.size for block in control_infos)

    metadata_offset = control_info_offset + control_info_size - SceHeader.SIZE
    header_length = metadata_offset + FAKE_METADATA_ROOM

    shdr_offset = 0
    if elf_header.shoff and elf_header.shnum:
        shdr_offset = header_length + elf_header.shoff

    section_infos = []
    for index, phdr in enumerate(program_headers):
        original = (template.section_infos[index]
                    if index < len(template.section_infos) else None)
        encrypted = SECTION_INFO_PLAIN
        unknown1 = unknown2 = 0
        if original is not None:
            unknown1, unknown2 = original.unknown1, original.unknown2
            if original.encrypted != SECTION_INFO_ENCRYPTED:
                encrypted = original.encrypted
        section_infos.append(SectionInfo(
            header_length + phdr.offset, phdr.filesz, UNCOMPRESSED,
            unknown1, unknown2, encrypted))

    version = SceVersionInfo(template.sce_version.header_type, 0,
                             SceVersionInfo.SIZE,
                             template.sce_version.unknown3)

    sce = SceHeader(SCE_MAGIC, template.sce.version, FAKE_KEY_REVISION,
                    SCE_HEADER_SELF, metadata_offset, header_length, len(elf))
    self_header = SelfHeader(
        template.self_header.header_type, app_info_offset, elf_offset,
        phdr_offset, shdr_offset, section_info_offset, sce_version_offset,
        control_info_offset, control_info_size, template.self_header.padding)

    head = bytearray(header_length)
    head[0:SceHeader.SIZE] = sce.pack()
    head[SceHeader.SIZE:app_info_offset] = self_header.pack()
    head[app_info_offset:elf_offset] = template.app_info.pack()
    head[elf_offset:phdr_offset] = elf_header.pack()
    at = phdr_offset
    for phdr in program_headers:
        head[at:at + ProgramHeader.SIZE] = phdr.pack()
        at += ProgramHeader.SIZE
    at = section_info_offset
    for info in section_infos:
        head[at:at + SectionInfo.SIZE] = info.pack()
        at += SectionInfo.SIZE
    head[sce_version_offset:control_info_offset] = version.pack()
    at = control_info_offset
    for block in control_infos:
        head[at:at + block.size] = block.pack()
        at += block.size
    head[at:header_length] = _metadata_junk(header_length - at, elf)
    return bytes(head) + elf


def _check_shape(template, elf, elf_header):
    for field in ("type", "machine", "entry", "phoff", "phnum", "shoff",
                  "shnum"):
        mine = getattr(elf_header, field)
        theirs = getattr(template.elf_header, field)
        if mine != theirs:
            raise SigningFailed(
                "the ELF does not have the shape the retail file had, so it "
                "is not the binary this template identifies",
                path=template.path, field=f"ELF {field}", expected=theirs,
                found=mine)
    program_headers = []
    for index in range(elf_header.phnum):
        at = elf_header.phoff + index * ProgramHeader.SIZE
        phdr = ProgramHeader.read(elf, at, template.path)
        theirs = template.program_headers[index]
        for field in ("type", "offset", "filesz", "memsz", "vaddr", "flags"):
            if getattr(phdr, field) != getattr(theirs, field):
                raise SigningFailed(
                    "a program header has moved, so the section layout read "
                    "off the retail file no longer describes this ELF",
                    path=template.path,
                    field=f"program header {index} {field}",
                    expected=getattr(theirs, field),
                    found=getattr(phdr, field))
        end = phdr.offset + phdr.filesz
        if end > len(elf):
            raise SigningFailed(
                "the ELF is too short to hold a segment its own program "
                "headers describe", path=template.path,
                field=f"segment {index}", expected=end, found=len(elf))
        program_headers.append(phdr)
    end = elf_header.shoff + elf_header.shnum * 0x40
    if elf_header.shoff and end > len(elf):
        raise SigningFailed(
            "the ELF is too short to hold its own section header table",
            path=template.path, field="section headers", expected=end,
            found=len(elf))
    return program_headers


def _fake_control_infos(template, elf, filename, klicensee, store):
    blocks = []
    carried_npdrm = False
    for block in template.control_infos:
        if (block.info_type == CONTROL_DIGEST
                and len(block.payload) >= DIGEST_MIN_SIZE):
            payload = bytearray(block.payload)
            payload[DIGEST_ELF_SHA1_AT:DIGEST_ELF_SHA1_AT + 20] = (
                hashlib.sha1(elf).digest())
            blocks.append(ControlInfo(block.info_type, block.size, block.next,
                                      bytes(payload)))
        elif block.info_type == CONTROL_NPDRM:
            carried_npdrm = True
            blocks.append(_carry_npdrm(block, template, filename, klicensee,
                                       store))
        else:
            blocks.append(block)
    if not carried_npdrm:
        raise SigningFailed(
            "the template has no NPDRM control block to carry over, and a "
            "fake-signed file without one answers 8001000F on a console that "
            "checks licences", path=template.path, field="control info",
            expected="an NPDRM block", found="none")
    return blocks


def _carry_npdrm(block, template, filename, klicensee, store):
    magic = int.from_bytes(block.payload[:4], "big")
    if magic != NPDRM_MAGIC:
        raise SigningFailed(
            "the template's NPDRM block has no magic, so carrying it over "
            "would write the zeroed block that answers 8001000F",
            path=template.path, field="NPDRM magic", expected=NPDRM_MAGIC,
            found=magic)
    if not filename:
        return block

    from . import keys as keymod
    from . import npdrm as npdrm_hash
    store = store or keymod.load()
    payload = bytearray(block.payload)
    content_id = bytes(payload[npdrm_hash.CONTENT_ID_AT:
                               npdrm_hash.CONTENT_ID_AT
                               + npdrm_hash.CONTENT_ID_BYTES])
    payload[npdrm_hash.CID_FN_HASH_AT:npdrm_hash.CID_FN_HASH_AT + 16] = (
        npdrm_hash.cid_fn_hash(store, content_id, filename))
    klic = bytes(klicensee) or store.named_key("NP_klic_free")
    payload[npdrm_hash.CI_HASH_AT:npdrm_hash.CI_HASH_AT + 16] = (
        npdrm_hash.ci_hash(store, bytes(payload), klic))
    return ControlInfo(block.info_type, block.size, block.next, bytes(payload))


def _metadata_junk(length, elf):
    out = bytearray()
    block = hashlib.sha1(elf).digest()
    while len(out) < length:
        block = hashlib.sha1(block).digest()
        out += block
    return bytes(out[:length])
