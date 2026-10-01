import hashlib
import hmac
import os
import zlib

from . import aes
from . import ecdsa
from . import keys as keymod
from . import npdrm as npdrm_hash
from .errors import SigningFailed
from .self import effective_klicensee
from .structs import (COMPRESSED, CONTROL_DIGEST, CONTROL_FLAGS,
                      CONTROL_NPDRM, METADATA_ENCRYPTED, METADATA_PLAIN,
                      UNCOMPRESSED,
                      ControlInfo, MetadataHeader, MetadataInfo,
                      MetadataSection, SECTION_TYPE_PHDR, SECTION_TYPE_SHDR,
                      SceHeader, SelfHeader)

FAKE_KEY_REVISION = 0x8000

ZLIB_LEVEL = 6

SECTION_ALIGN = 0x10

DIGEST_CONSTANT = bytes.fromhex("627CB1808AB938E32C8C091708726A579E2586E4")

CONTROL_FLAGS_FOR_REVISION = {
    0x000A: bytes.fromhex("40" + "00" * 30 + "02"),
}

DIGEST_FIRMWARE_AT = 40
FIRMWARE_FOR_REVISION = {
    0x000A: 35500,
    0x0010: 36000,
    0x0019: 40000,
    0x001C: 42000,
}


SLOT_BYTES = 16
HASH_BYTES = 20
HMAC_KEY_BYTES = 0x40
HMAC_KEY_SLOT = 2
AES_KEY_SLOT = 6
AES_IV_SLOT = 7
ENCRYPTED_SLOTS = 8

NO_KEY_INDEX = 0xFFFFFFFF

SECTION_HASHED = 2


def _hmac_key(key_table, section):
    at = (section.sha1_index + HMAC_KEY_SLOT) * SLOT_BYTES
    key = bytes(key_table[at:at + HMAC_KEY_BYTES])
    if len(key) != HMAC_KEY_BYTES:
        raise SigningFailed(
            "the key table is too short to hold this section's HMAC key",
            field="sha1 index", found=len(key_table),
            expected=f"{at + HMAC_KEY_BYTES} bytes")
    return key


def _key_at(key_table, index):
    at = index * SLOT_BYTES
    key = bytes(key_table[at:at + SLOT_BYTES])
    if len(key) != SLOT_BYTES:
        raise SigningFailed(
            "the key table is too short to hold this section's key",
            field="key index", found=len(key_table),
            expected=f"{at + SLOT_BYTES} bytes")
    return key


def _fresh_key_material(encrypted):
    material = bytearray(SLOT_BYTES * HMAC_KEY_SLOT)
    material += os.urandom(HMAC_KEY_BYTES)
    if encrypted:
        material += os.urandom(SLOT_BYTES)
        material += os.urandom(SLOT_BYTES)
    return material


COMPRESSES_SECTIONS = {
    0x000A: True,
}

REBUILDS_SECTION_TABLE = {
    0x000A: True,
}

HEADER_ALIGN = 0x80

SIGNATURE_BYTES = ecdsa.SIGNATURE_BYTES


def copy_compression(metadata_value):
    return COMPRESSED if metadata_value == COMPRESSED else UNCOMPRESSED


def compresses_for(revision):
    return bool(COMPRESSES_SECTIONS.get(revision))


def rebuilds_section_table(revision):
    return bool(REBUILDS_SECTION_TABLE.get(revision))


def section_payloads(template, elf, metadata, headers=None):
    headers = template.program_headers if headers is None else headers
    out = []
    for section in metadata.sections:
        if section.section_type == SECTION_TYPE_PHDR:
            if section.index >= len(headers):
                raise SigningFailed(
                    "a metadata section names a program header that is not "
                    "there", path=template.path, field="section index",
                    expected=f"< {len(headers)}",
                    found=section.index)
            phdr = headers[section.index]
            body = elf[phdr.offset:phdr.offset + phdr.filesz]
            if len(body) != phdr.filesz:
                raise SigningFailed(
                    "the ELF is too short to hold a segment the template "
                    "describes", path=template.path,
                    field=f"segment {section.index}", expected=phdr.filesz,
                    found=len(body))
            if section.compressed == COMPRESSED:
                body = zlib.compress(body, ZLIB_LEVEL)
        elif section.section_type == SECTION_TYPE_SHDR:
            body = b"".join(shdr.pack() for shdr in template.section_headers)
            if not body:
                body = template.raw[section.data_offset:
                                    section.data_offset + section.data_size]
        else:
            body = template.raw[section.data_offset:
                                section.data_offset + section.data_size]
        out.append(body)
    return out


def rebuild(template, elf, klicensee=b"", store=None, keep_layout=True,
            filename="", key_revision=None, grown_segments=False):
    if template.sce.key_revision == FAKE_KEY_REVISION:
        raise SigningFailed(
            "this template is a fake-signed SELF, which is rebuilt by the "
            "fself path rather than this one", path=template.path,
            field="key revision", expected="a retail key revision",
            found=template.sce.key_revision)
    store = store or keymod.load()
    headers = _check_geometry(template, elf, grown_segments)
    metadata = template.decrypt_metadata(klicensee, store)
    revision, keyset = _signing_keyset(template, store, key_revision)
    if rebuilds_section_table(key_revision):
        return _rebuild_from_elf(template, elf, metadata, klicensee, store,
                                 filename, key_revision, revision, keyset,
                                 headers)
    payloads = section_payloads(template, elf, metadata, headers)

    unchanged = all(
        len(payload) == section.data_size
        for payload, section in zip(payloads, metadata.sections))

    offsets = []
    if keep_layout and unchanged:
        offsets = [section.data_offset for section in metadata.sections]
    else:
        at = int(template.sce.header_length)
        for payload in payloads:
            offsets.append(at)
            at += len(payload)
            at = (at + SECTION_ALIGN - 1) // SECTION_ALIGN * SECTION_ALIGN

    key_table = bytearray(metadata.keys)
    stored = []
    for section, payload in zip(metadata.sections, payloads):
        original = template.raw[section.data_offset:
                                section.data_offset + section.data_size]
        plain = original
        if section.encrypted == 3 and original:
            plain = aes.ctr_crypt(metadata.key_at(section.key_index),
                                  metadata.key_at(section.iv_index), original)
        if payload == plain:
            stored.append(original)
            continue
        digest = hmac.new(_hmac_key(metadata.keys, section), payload,
                          hashlib.sha1).digest()
        at = section.sha1_index * SLOT_BYTES
        key_table[at:at + HASH_BYTES] = digest
        if section.encrypted == 3:
            blob = aes.ctr_crypt(metadata.key_at(section.key_index),
                                 metadata.key_at(section.iv_index), payload)
        else:
            blob = payload
        stored.append(blob)

    new_sections = []
    for section, offset, payload in zip(metadata.sections, offsets, payloads):
        copy = _copy_section(section)
        copy.data_offset = offset
        copy.data_size = len(payload)
        new_sections.append(copy)

    section_infos = [_copy_info(info) for info in template.section_infos]
    for section, offset, payload in zip(new_sections, offsets, payloads):
        if section.section_type == SECTION_TYPE_PHDR:
            info = section_infos[section.index]
            info.offset = offset
            info.size = len(payload)

    control_infos = _control_infos(template, elf, store, klicensee, filename,
                                   key_revision, unchanged)
    blob = _metadata_blob(metadata.header, new_sections, key_table,
                          metadata.optional, metadata.signature,
                          metadata.raw_length)
    moved = None if (keep_layout and unchanged) else _shdr_offset(new_sections)
    header = _header(template, control_infos, section_infos, metadata, blob,
                     klicensee, store, data_length=len(elf),
                     key_revision=revision, keyset=keyset,
                     shdr_offset=moved,
                     program_headers=_moved_headers(template, headers))

    if keep_layout and unchanged:
        out = bytearray(template.raw)
        out[:len(header)] = header
    else:
        out = bytearray(header)
    for offset, blob_bytes in zip(offsets, stored):
        if offset > len(out):
            out.extend(b"\x00" * (offset - len(out)))
        out[offset:offset + len(blob_bytes)] = blob_bytes

    if keep_layout and unchanged and len(out) < len(template.raw):
        out.extend(template.raw[len(out):])
    return bytes(out)


def _rebuild_from_elf(template, elf, metadata, klicensee, store, filename,
                      key_revision, revision, keyset, headers=None):
    sections, payloads, key_table = _elf_section_table(
        template, elf, compresses_for(key_revision), headers)
    key_count = len(key_table) // SLOT_BYTES
    signature_at, header_length = _header_geometry(template, metadata,
                                                   len(sections), key_count)

    at = header_length
    offsets = []
    for payload in payloads:
        offsets.append(at)
        at += len(payload)
        at = (at + SECTION_ALIGN - 1) // SECTION_ALIGN * SECTION_ALIGN

    stored = []
    for section, offset, payload in zip(sections, offsets, payloads):
        section.data_offset = offset
        digest = hmac.new(_hmac_key(key_table, section), payload,
                          hashlib.sha1).digest()
        hash_at = section.sha1_index * SLOT_BYTES
        key_table[hash_at:hash_at + HASH_BYTES] = digest
        if section.encrypted == METADATA_ENCRYPTED:
            payload = aes.ctr_crypt(_key_at(key_table, section.key_index),
                                    _key_at(key_table, section.iv_index),
                                    payload)
        stored.append(payload)

    control_infos = _control_infos(template, elf, store, klicensee, filename,
                                   key_revision, unchanged=False)
    section_infos = _elf_section_infos(template, sections)
    head = MetadataHeader(signature_at, metadata.header.unknown1,
                          len(sections), key_count,
                          metadata.header.opt_header_size,
                          metadata.header.unknown2, metadata.header.unknown3)
    metadata_at = _metadata_at(template)
    room = header_length - signature_at
    signable = can_sign(keyset)
    field = (bytes(room) if signable
             else _signature_field(metadata, signature_at, header_length))
    blob = _metadata_blob(head, sections, key_table, metadata.optional,
                          field, header_length - metadata_at)

    end = max(offset + len(payload)
              for offset, payload in zip(offsets, payloads))
    header = _header(template, control_infos, section_infos, metadata, blob,
                     klicensee, store, data_length=end - header_length,
                     key_revision=revision, keyset=keyset,
                     header_length=header_length,
                     shdr_offset=_shdr_offset(sections),
                     sign_at=signature_at if signable else None,
                     program_headers=_moved_headers(template, headers))
    out = bytearray(header)
    for offset, blob_bytes in zip(offsets, stored):
        if offset > len(out):
            out.extend(b"\x00" * (offset - len(out)))
        out[offset:offset + len(blob_bytes)] = blob_bytes
    return bytes(out)


def _elf_section_table(template, elf, compress, headers=None):
    headers = template.program_headers if headers is None else headers
    sections = []
    payloads = []
    key_table = bytearray()
    slot = 0
    for index, phdr in enumerate(headers):
        body = elf[phdr.offset:phdr.offset + phdr.filesz]
        if len(body) != phdr.filesz:
            raise SigningFailed(
                "the ELF is too short to hold a segment its own program "
                "headers describe", path=template.path,
                field=f"segment {index}", expected=phdr.filesz,
                found=len(body))
        packed = zlib.compress(body, ZLIB_LEVEL) if compress else body
        smaller = len(packed) < len(body)
        sections.append(MetadataSection(
            0, len(packed) if smaller else len(body), SECTION_TYPE_PHDR,
            index, SECTION_HASHED, slot, METADATA_ENCRYPTED,
            slot + AES_KEY_SLOT, slot + AES_IV_SLOT,
            COMPRESSED if smaller else UNCOMPRESSED))
        payloads.append(packed if smaller else body)
        key_table += _fresh_key_material(encrypted=True)
        slot += ENCRYPTED_SLOTS

    table = b"".join(shdr.pack() for shdr in template.section_headers)
    if table:
        sections.append(MetadataSection(
            0, len(table), SECTION_TYPE_SHDR, len(sections) + 1,
            SECTION_HASHED, slot, METADATA_PLAIN, NO_KEY_INDEX, NO_KEY_INDEX,
            UNCOMPRESSED))
        payloads.append(table)
        key_table += _fresh_key_material(encrypted=False)
    return sections, payloads, key_table


def _metadata_at(template):
    return (int(template.sce.metadata_offset) + SceHeader.SIZE
            + MetadataInfo.SIZE)


def _header_geometry(template, metadata, section_count, key_count):
    signature_at = (_metadata_at(template) + MetadataHeader.SIZE
                    + section_count * MetadataSection.SIZE
                    + key_count * SLOT_BYTES
                    + metadata.header.opt_header_size)
    end = signature_at + SIGNATURE_BYTES
    length = (end + HEADER_ALIGN - 1) // HEADER_ALIGN * HEADER_ALIGN
    return signature_at, length


def can_sign(keyset):
    private = bytes(getattr(keyset, "private", b"") or b"")
    return any(private)


def _signature_field(metadata, signature_at, header_length):
    carried = bytes(metadata.signature[:SIGNATURE_BYTES])
    return carried.ljust(header_length - signature_at, b"\x00")


def _signed_metadata(head, blob, run_at, sign_at, keyset, path):
    curve = ecdsa.curve(keyset.curve_type)
    digest = ecdsa.digest_of(bytes(head[:sign_at]))
    signature = ecdsa.sign(curve, keyset.private, digest)
    if len(signature) != SIGNATURE_BYTES:
        raise SigningFailed(
            "the signature came out the wrong length", path=path,
            field="signature", expected=SIGNATURE_BYTES,
            found=len(signature))
    at = sign_at - run_at
    if at < 0 or at + SIGNATURE_BYTES > len(blob):
        raise SigningFailed(
            "the metadata run has no room for a signature where the header "
            "says one goes", path=path, field="signature input length",
            expected=f"{at + SIGNATURE_BYTES} bytes of metadata",
            found=len(blob))
    if not ecdsa.verify(curve, keyset.public, digest, signature):
        raise SigningFailed(
            "the signature this keyset produced does not verify against the "
            "public key the same keyset carries, so the private key and the "
            "curve its ctype names do not belong together",
            path=path, field="signature",
            found=f"ctype 0x{keyset.curve_type:02X}")
    out = bytearray(blob)
    out[at:at + SIGNATURE_BYTES] = signature
    return bytes(out)


def _moved_headers(template, headers):
    if not headers:
        return None
    theirs = template.program_headers
    if len(headers) != len(theirs):
        return headers
    same = all(mine.pack() == other.pack()
               for mine, other in zip(headers, theirs))
    return None if same else headers


def _shdr_offset(sections):
    for section in sections:
        if section.section_type == SECTION_TYPE_SHDR:
            return section.data_offset
    return None


def _elf_section_infos(template, sections):
    infos = [_copy_info(info) for info in template.section_infos]
    for section in sections:
        if section.section_type != SECTION_TYPE_PHDR:
            continue
        if section.index >= len(infos):
            raise SigningFailed(
                "the template has fewer section infos than the ELF has "
                "program headers", path=template.path, field="section info",
                expected=f"> {section.index}", found=len(infos))
        info = infos[section.index]
        info.offset = section.data_offset
        info.size = section.data_size
        info.compressed = copy_compression(section.compressed)
    return infos


def _control_infos(template, elf, store, klicensee, filename, key_revision,
                   unchanged):
    moved = (key_revision is not None
             and key_revision != template.sce.key_revision)
    control_infos = []
    for block in template.control_infos:
        if (block.info_type == CONTROL_DIGEST and len(block.payload) >= 0x30
                and (not unchanged or moved)):
            payload = bytearray(block.payload)
            if not unchanged:
                payload[0:20] = DIGEST_CONSTANT
                payload[20:40] = hashlib.sha1(elf).digest()
            _set_firmware(payload, template.sce.key_revision, key_revision)
            control_infos.append(ControlInfo(block.info_type, block.size,
                                             block.next, bytes(payload)))
        elif block.info_type == CONTROL_FLAGS and moved:
            control_infos.append(_control_flags(block, key_revision))
        elif block.info_type == CONTROL_NPDRM:
            control_infos.append(_npdrm_block(block, store, klicensee,
                                              filename))
        else:
            control_infos.append(block)
    return control_infos


def _signing_keyset(template, store, key_revision):
    if key_revision is None:
        return template.sce.key_revision, template.keyset
    revision = int(key_revision)
    if revision == template.sce.key_revision:
        return revision, template.keyset
    if revision == FAKE_KEY_REVISION:
        raise SigningFailed(
            "0x8000 is what a fake-signed SELF carries rather than a keyset "
            "revision, and a fake-signed file is built by the fself path "
            "rather than this one", path=template.path, field="key revision",
            expected="a retail key revision", found=revision)
    self_type = template.keyset_self_type
    if not self_type:
        raise SigningFailed(
            "this SELF type has no keysets, so it cannot be rebuilt against "
            "another key revision", path=template.path, field="SELF type",
            found=template.app_info.self_type)
    return revision, store.require_candidates(self_type, revision,
                                              template.path)[0]


def _control_flags(block, revision):
    want = CONTROL_FLAGS_FOR_REVISION.get(revision)
    if want is None or len(want) != len(block.payload):
        return block
    return ControlInfo(block.info_type, block.size, block.next, want)


def _set_firmware(payload, was, now):
    if now is None or now == was:
        return
    version = FIRMWARE_FOR_REVISION.get(now)
    if version is None:
        return
    payload[DIGEST_FIRMWARE_AT:DIGEST_FIRMWARE_AT + 8] = (
        version.to_bytes(8, "big"))


def _npdrm_block(block, store, klicensee, filename):
    payload = bytearray(block.payload)
    if filename:
        content_id = bytes(payload[npdrm_hash.CONTENT_ID_AT:
                                   npdrm_hash.CONTENT_ID_AT
                                   + npdrm_hash.CONTENT_ID_BYTES])
        digest = npdrm_hash.cid_fn_hash(store, content_id, filename)
        payload[npdrm_hash.CID_FN_HASH_AT:
                npdrm_hash.CID_FN_HASH_AT + 16] = digest
    klic = effective_klicensee(store, klicensee)
    payload[npdrm_hash.CI_HASH_AT:npdrm_hash.CI_HASH_AT + 16] = (
        npdrm_hash.ci_hash(store, bytes(payload), klic))
    return ControlInfo(block.info_type, block.size, block.next, bytes(payload))


GROWABLE = ("filesz", "memsz")


def _check_geometry(template, elf, grown_segments=False):
    from .structs import ElfHeader, ProgramHeader
    head = ElfHeader.read(elf, 0, template.path)
    for field in ("entry", "phoff", "shoff", "phnum", "shnum", "type",
                  "machine"):
        mine = getattr(head, field)
        theirs = getattr(template.elf_header, field)
        if mine != theirs:
            raise SigningFailed(
                "the ELF does not have the shape the original had, so the "
                "section layout read off the original does not describe it",
                path=template.path, field=f"ELF {field}", expected=theirs,
                found=mine)
    out = []
    for index, phdr in enumerate(template.program_headers):
        at = head.phoff + index * ProgramHeader.SIZE
        other = ProgramHeader.read(elf, at, template.path)
        for field in ("type", "offset", "filesz", "memsz", "vaddr", "flags"):
            mine = getattr(other, field)
            theirs = getattr(phdr, field)
            if mine == theirs:
                continue
            if grown_segments and field in GROWABLE and mine > theirs:
                continue
            raise SigningFailed(
                "a program header has moved, so the section layout read "
                "off the original no longer describes this ELF",
                path=template.path,
                field=f"program header {index} {field}",
                expected=theirs, found=mine)
        if other.offset + other.filesz > len(elf):
            raise SigningFailed(
                "a program header describes more of the file than there is",
                path=template.path, field=f"program header {index} filesz",
                expected=f"at most {len(elf) - other.offset}",
                found=other.filesz)
        out.append(other)
    return out


def _copy_section(section):
    from .structs import MetadataSection
    return MetadataSection(section.data_offset, section.data_size,
                           section.section_type, section.index,
                           section.hashed, section.sha1_index,
                           section.encrypted, section.key_index,
                           section.iv_index, section.compressed)


def _copy_info(info):
    from .structs import SectionInfo
    return SectionInfo(info.offset, info.size, info.compressed, info.unknown1,
                       info.unknown2, info.encrypted)


def _metadata_blob(header, sections, key_table, optional, signature,
                   expected):
    parts = [header.pack()]
    parts += [section.pack() for section in sections]
    parts.append(bytes(key_table))
    parts.append(bytes(optional))
    parts.append(bytes(signature))
    blob = b"".join(parts)
    if len(blob) != expected:
        raise SigningFailed(
            "the rebuilt metadata does not fill the room the header leaves "
            "for it", field="metadata length", expected=expected,
            found=len(blob))
    return blob


def _header(template, control_infos, section_infos, metadata, blob, klicensee,
            store, data_length=None, key_revision=None, keyset=None,
            header_length=None, shdr_offset=None, sign_at=None,
            program_headers=None):
    sce = template.sce
    keyset = keyset or template.keyset
    revision = sce.key_revision if key_revision is None else int(key_revision)
    head = bytearray(template.raw[:int(sce.header_length)])
    length = sce.data_length if data_length is None else data_length
    room = int(sce.header_length if header_length is None else header_length)
    if room > len(head):
        head.extend(b"\x00" * (room - len(head)))
    del head[room:]
    if (length != sce.data_length or revision != sce.key_revision
            or room != sce.header_length):
        updated = SceHeader(sce.magic, sce.version, revision,
                            sce.header_type, sce.metadata_offset,
                            room, length)
        head[0:SceHeader.SIZE] = updated.pack()

    if shdr_offset is not None:
        own = template.self_header
        moved = SelfHeader(own.header_type, own.app_info_offset,
                           own.elf_offset, own.phdr_offset, shdr_offset,
                           own.section_info_offset, own.sce_version_offset,
                           own.control_info_offset, own.control_info_size,
                           own.padding)
        head[SceHeader.SIZE:SceHeader.SIZE + SelfHeader.SIZE] = moved.pack()

    if program_headers is not None:
        at = template.self_header.phdr_offset
        for phdr in program_headers:
            packed = phdr.pack()
            head[at:at + len(packed)] = packed
            at += len(packed)

    at = template.self_header.control_info_offset
    for block in control_infos:
        packed = block.pack()
        head[at:at + len(packed)] = packed
        at += block.size

    at = template.self_header.section_info_offset
    for info in section_infos:
        packed = info.pack()
        head[at:at + len(packed)] = packed
        at += len(packed)

    info = MetadataInfo(metadata.info.key, b"\x00" * 16, metadata.start_iv,
                        b"\x00" * 16)
    info_at = sce.metadata_offset + SceHeader.SIZE
    run_at = info_at + MetadataInfo.SIZE

    head[info_at:info_at + MetadataInfo.SIZE] = info.pack()
    head[run_at:run_at + len(blob)] = blob
    if sign_at is not None:
        blob = _signed_metadata(head, blob, run_at, sign_at, keyset,
                                template.path)

    wrapped = aes.cbc_encrypt(keyset.erk, keyset.riv, info.pack())
    if template.is_npdrm:
        klic = bytes(klicensee) or store.named_key("NP_klic_free")
        per_title = aes.ecb_decrypt(store.named_key("NP_klic_key"), klic)
        wrapped = aes.cbc_encrypt(per_title, b"\x00" * 16, wrapped)
    head[info_at:info_at + MetadataInfo.SIZE] = wrapped
    encrypted = aes.ctr_crypt(metadata.info.key, metadata.start_iv, blob)
    head[run_at:run_at + len(encrypted)] = encrypted
    return bytes(head)
