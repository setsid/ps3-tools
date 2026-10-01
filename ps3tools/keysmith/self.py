import struct
import zlib

from . import aes
from . import keys as keymod
from .errors import (DecryptionFailed, KeyNotFound, NotAnSce, TruncatedFile,
                     UnsupportedSce)
from .structs import (AppInfo, CONTROL_NPDRM, ControlInfo, ElfHeader,
                      MetadataHeader, MetadataInfo, MetadataSection, NpdrmInfo,
                      ProgramHeader, SCE_HEADER_SELF, SECTION_TYPE_PHDR,
                      SECTION_TYPE_SCEV, SECTION_TYPE_SHDR, SceHeader,
                      SceVersionInfo, SectionHeader, SectionInfo, SelfHeader)

NPDRM_SELF_TYPE = 8

DEBUG_KEY_REVISION = 0x8000

SELF_TYPE_NAMES_FOR_KEYS = {
    1: "LV0", 2: "LV1", 3: "LV2", 4: "APP", 5: "ISO", 6: "LDR",
    8: "NPDRM",
}


def effective_klicensee(store, klicensee):
    klic = bytes(klicensee) if klicensee else b""
    return klic or store.named_key("NP_klic_free")


class Metadata:
    def __init__(self, info, header, sections, key_material, optional,
                 signature, raw_length, start_iv):
        self.info = info
        self.header = header
        self.sections = sections
        self.keys = key_material
        self.optional = optional
        self.signature = signature
        self.raw_length = raw_length
        self.start_iv = start_iv

    def key_at(self, index):
        at = index * 16
        if at + 16 > len(self.keys):
            raise DecryptionFailed(
                f"key index {index} is past the {len(self.keys) // 16} keys "
                f"this file carries", field="key index", found=index)
        return self.keys[at:at + 16]


class SelfFile:
    def __init__(self, data, path=""):
        self.data = memoryview(bytes(data))
        self.raw = bytes(data)
        self.path = str(path)
        self.metadata = None
        self.keyset = None
        self._parse()

    @classmethod
    def from_file(cls, path):
        with open(path, "rb") as handle:
            return cls(handle.read(), path)

    def _parse(self):
        data = self.raw
        path = self.path
        self.sce = SceHeader.read(data, 0, path)
        if self.sce.header_type != SCE_HEADER_SELF:
            raise UnsupportedSce(
                "this is not a SELF", path=path, field="SCE header type",
                expected="SELF", found=self.sce.type_name)
        self.self_header = SelfHeader.read(data, SceHeader.SIZE, path)
        self.app_info = AppInfo.read(data, self.self_header.app_info_offset,
                                     path)
        self.elf_header = ElfHeader.read(data, self.self_header.elf_offset,
                                         path)

        at = self.self_header.phdr_offset
        self.program_headers = []
        for index in range(self.elf_header.phnum):
            self.program_headers.append(ProgramHeader.read(
                data, at + index * ProgramHeader.SIZE, path))

        at = self.self_header.section_info_offset
        self.section_infos = []
        for index in range(self.elf_header.phnum):
            self.section_infos.append(
                SectionInfo.read(data, at + index * SectionInfo.SIZE, path))

        self.sce_version = SceVersionInfo.read(
            data, self.self_header.sce_version_offset, path)

        self.control_infos = []
        at = self.self_header.control_info_offset
        end = at + self.self_header.control_info_size
        while at < end:
            block = ControlInfo.read(data, at, path)
            self.control_infos.append(block)
            at += block.size

        self.section_headers = []
        at = self.self_header.shdr_offset
        if at and self.elf_header.shnum:
            want = at + self.elf_header.shnum * SectionHeader.SIZE
            if want <= len(data):
                for index in range(self.elf_header.shnum):
                    self.section_headers.append(SectionHeader.read(
                        data, at + index * SectionHeader.SIZE, path))

    @property
    def is_npdrm(self):
        return self.app_info.self_type == NPDRM_SELF_TYPE

    @property
    def is_fake_signed(self):
        return self.sce.key_revision == DEBUG_KEY_REVISION

    @property
    def npdrm(self):
        for block in self.control_infos:
            if block.info_type == CONTROL_NPDRM:
                return NpdrmInfo.read(block.payload, self.path)
        return None

    @property
    def keyset_self_type(self):
        return SELF_TYPE_NAMES_FOR_KEYS.get(self.app_info.self_type, "")

    def metadata_key_material(self, klicensee=b"", store=None):
        store = store or keymod.load()
        offset = self.sce.metadata_offset + SceHeader.SIZE
        if offset + MetadataInfo.SIZE > len(self.raw):
            raise TruncatedFile(
                "the metadata info runs past the end of the file",
                path=self.path, field="metadata offset",
                expected=offset + MetadataInfo.SIZE, found=len(self.raw))
        raw = self.raw[offset:offset + MetadataInfo.SIZE]

        if self.is_npdrm:
            klic = effective_klicensee(store, klicensee)
            if len(klic) != 16:
                raise KeyNotFound(
                    "a klicensee is sixteen bytes", path=self.path,
                    field="klicensee", expected=16, found=len(klic))
            per_title = aes.ecb_decrypt(store.named_key("NP_klic_key"), klic)
            raw = aes.cbc_decrypt(per_title, b"\x00" * 16, raw)

        self_type = self.keyset_self_type
        if not self_type:
            raise KeyNotFound(
                "this SELF type has no keysets", path=self.path,
                field="SELF type", found=self.app_info.self_type)
        candidates = store.require_candidates(self_type, self.sce.key_revision,
                                              self.path)
        for keyset in candidates:
            info = MetadataInfo.read(
                aes.cbc_decrypt(keyset.erk, keyset.riv, raw), 0, self.path)
            if info.looks_decrypted:
                return info, keyset
        raise DecryptionFailed(
            "the metadata info did not decrypt: its padding is not zero with "
            "any of the " + str(len(candidates)) + " keysets for key "
            "revision 0x%04X. " % self.sce.key_revision
            + ("The klicensee is the usual cause." if self.is_npdrm
               else "The key revision is the usual cause."),
            path=self.path, field="metadata info")

    def decrypt_metadata(self, klicensee=b"", store=None):
        if self.metadata is not None:
            return self.metadata
        info, keyset = self.metadata_key_material(klicensee, store)
        self.keyset = keyset

        start = self.sce.metadata_offset + SceHeader.SIZE + MetadataInfo.SIZE
        available = self.sce.header_length - start
        if available <= 0:
            raise TruncatedFile(
                "the header is too short to hold any metadata",
                path=self.path, field="header length",
                expected=f"> 0x{start:X}", found=self.sce.header_length)
        blob = aes.ctr_crypt(info.key, info.iv,
                             self.raw[start:start + available])

        header = MetadataHeader.read(blob, 0, self.path)
        at = MetadataHeader.SIZE
        sections = []
        for index in range(header.section_count):
            sections.append(MetadataSection.read(blob, at, self.path))
            at += MetadataSection.SIZE
        key_material = blob[at:at + header.key_count * 16]
        at += header.key_count * 16
        optional = blob[at:at + header.opt_header_size]
        at += header.opt_header_size
        signature = blob[at:]

        self.metadata = Metadata(info, header, sections, key_material,
                                 optional, signature, available, info.iv)
        return self.metadata

    def printed_iv(self, metadata):
        blocks = (metadata.raw_length + 15) // 16
        value = int.from_bytes(metadata.start_iv, "big")
        return ((value + blocks) & ((1 << 128) - 1)).to_bytes(16, "big")

    def section_bytes(self, section, metadata):
        start = section.data_offset
        end = start + section.data_size
        if end > len(self.raw):
            raise TruncatedFile(
                "a section runs past the end of the file", path=self.path,
                field=f"section {section.index} data",
                expected=end, found=len(self.raw))
        blob = self.raw[start:end]
        if section.encrypted == 3:
            key = metadata.key_at(section.key_index)
            counter = metadata.key_at(section.iv_index)
            blob = aes.ctr_crypt(key, counter, blob)
        if section.compressed == 2:
            try:
                blob = zlib.decompress(blob)
            except zlib.error as exc:
                raise DecryptionFailed(
                    f"a compressed section would not decompress ({exc}). The "
                    f"usual cause is the wrong key, because a section that "
                    f"decrypted wrongly is not valid zlib",
                    path=self.path,
                    field=f"section {section.index} data") from None
        return blob

    def to_elf(self, klicensee=b"", store=None):
        metadata = self.decrypt_metadata(klicensee, store)
        out = bytearray()

        def put(at, blob):
            end = at + len(blob)
            if end > len(out):
                out.extend(b"\x00" * (end - len(out)))
            out[at:end] = blob

        put(0, self.elf_header.pack())
        headers = b"".join(phdr.pack() for phdr in self.program_headers)
        put(self.elf_header.phoff, headers)

        for section in metadata.sections:
            blob = self.section_bytes(section, metadata)
            if section.section_type == SECTION_TYPE_PHDR:
                if section.index >= len(self.program_headers):
                    raise DecryptionFailed(
                        "a metadata section names a program header that is "
                        "not there", path=self.path,
                        field="metadata section index",
                        expected=f"< {len(self.program_headers)}",
                        found=section.index)
                phdr = self.program_headers[section.index]
                if section.compressed == 2 and len(blob) != phdr.filesz:
                    raise DecryptionFailed(
                        "a compressed section decompressed to the wrong "
                        "length", path=self.path,
                        field=f"segment {section.index}",
                        expected=phdr.filesz, found=len(blob))
                put(phdr.offset, blob)
            elif section.section_type == SECTION_TYPE_SHDR:
                put(self.elf_header.shoff, blob)
            elif section.section_type == SECTION_TYPE_SCEV:
                continue

        if self.section_headers and self.elf_header.shoff:
            blob = b"".join(shdr.pack() for shdr in self.section_headers)
            put(self.elf_header.shoff, blob)
        return bytes(out)
