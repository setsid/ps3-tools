import re
import struct
from dataclasses import dataclass, field

SECTOR = 2048

VOLUME_DESCRIPTOR_LBA = 16
MAX_VOLUME_DESCRIPTORS = 16
UDF_ANCHOR_LBA = 256
MAX_VDS_SECTORS = 32
MAX_UDF_EXTENTS = 16

MAX_READ = 1 << 20
MAX_DIRECTORY_BYTES = 64 * 1024
MAX_SFO_BYTES = 32 * 1024
MAX_CNF_BYTES = 8 * 1024
MAX_SFO_ENTRIES = 1024

SFO_MAGIC = b"\x00PSF"

PS3_SFO_PATH = ("PS3_GAME", "PARAM.SFO")
PS2_CNF_PATH = ("SYSTEM.CNF",)

PROMOTED_KEYS = ("TITLE_ID", "TITLE", "APP_VER", "CATEGORY", "PS3_SYSTEM_VER")

METHOD_NONE = "none"
METHOD_SFO = "param_sfo"
METHOD_CNF = "system_cnf"


@dataclass
class IsoIdentity:
    method: str = METHOD_NONE
    title_id: str = None
    title: str = None
    app_version: str = None
    category: str = None
    ps3_system_ver: str = None
    filesystem: str = None
    reason: str = None
    fields: dict = field(default_factory=dict)

    @property
    def identified(self):
        return self.title_id is not None

    def to_dict(self):
        return {
            "method": self.method,
            "title_id": self.title_id,
            "title": self.title,
            "app_version": self.app_version,
            "category": self.category,
            "ps3_system_ver": self.ps3_system_ver,
            "filesystem": self.filesystem,
            "reason": self.reason,
        }


class _Reader:
    def __init__(self, read_range):
        self._read_range = read_range
        self.short = False
        self.error = None

    def __call__(self, offset, length):
        if offset < 0 or length <= 0:
            return b""
        length = min(length, MAX_READ)
        try:
            data = self._read_range(offset, length)
        except Exception as exc:                      # noqa: BLE001
            self.error = str(exc) or exc.__class__.__name__
            self.short = True
            return b""
        if not isinstance(data, (bytes, bytearray, memoryview)):
            self.error = "read_range did not return bytes"
            self.short = True
            return b""
        data = bytes(data)[:length]
        if len(data) < length:
            self.short = True
        return data


def _u16(data, offset):
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


_VERSION_SUFFIX = re.compile(r";\d+$")


def _normalise_name(name):
    name = _VERSION_SUFFIX.sub("", name.strip())
    return name.rstrip(".").upper()


def _directory_records(data):
    position = 0
    limit = len(data)
    while position < limit:
        length = data[position]
        if length == 0:
            position = (position // SECTOR + 1) * SECTOR
            continue
        if length < 33 or position + length > limit:
            return
        yield data[position:position + length]
        position += length


class _Iso9660:
    def __init__(self, read, root_record, joliet=False):
        self.read = read
        self.name = "joliet" if joliet else "iso9660"
        self._joliet = joliet
        self.root = (_u32(root_record, 2), _u32(root_record, 10), True)

    def _decode(self, raw):
        if self._joliet:
            return raw.decode("utf-16-be", errors="replace")
        return raw.decode("ascii", errors="replace")

    def _extent(self, lba, length):
        if lba <= 0 or length <= 0:
            return b""
        return self.read(lba * SECTOR, length)

    def _child(self, data, wanted):
        for record in _directory_records(data):
            name_length = record[32]
            if name_length == 0 or 33 + name_length > len(record):
                continue
            raw = record[33:33 + name_length]
            if raw in (b"\x00", b"\x01"):
                continue
            if _normalise_name(self._decode(raw)) != wanted:
                continue
            return (_u32(record, 2), _u32(record, 10),
                    bool(record[25] & 0x02))
        return None

    def open(self, parts, cap):
        lba, length, _is_dir = self.root
        for index, part in enumerate(parts):
            want_directory = index < len(parts) - 1
            data = self._extent(lba, min(length, MAX_DIRECTORY_BYTES))
            if not data:
                return None
            found = self._child(data, part.upper())
            if found is None:
                return None
            lba, length, is_directory = found
            if is_directory != want_directory:
                return None
        return self._extent(lba, min(length, cap)) or None


def _iso9660_filesystems(read, notes):
    sectors = read(VOLUME_DESCRIPTOR_LBA * SECTOR,
                   SECTOR * MAX_VOLUME_DESCRIPTORS)
    if len(sectors) < SECTOR:
        notes.append("the image ends before its volume descriptors")
        return
    if sectors[1:6] != b"CD001":
        notes.append("no ISO 9660 volume descriptor at sector 16")
        return
    found = 0
    for index in range(len(sectors) // SECTOR):
        descriptor = sectors[index * SECTOR:(index + 1) * SECTOR]
        if descriptor[1:6] != b"CD001":
            continue
        kind = descriptor[0]
        if kind == 255:
            break
        if kind not in (1, 2):
            continue
        joliet = kind == 2 and descriptor[88:91] in (b"%/@", b"%/C", b"%/E")
        if kind == 2 and not joliet:
            continue
        found += 1
        yield _Iso9660(read, descriptor[156:190], joliet=joliet)
    if not found:
        notes.append("the ISO 9660 descriptors carry no usable filesystem")


def _tag_ok(data, identifier):
    if len(data) < 16 or _u16(data, 0) != identifier:
        return False
    total = sum(data[:4]) + sum(data[5:16])
    return total % 256 == data[4]


class _Udf:
    name = "udf"

    def __init__(self, read, partition_start, root_lbn):
        self.read = read
        self.partition_start = partition_start
        self._root_lbn = root_lbn

    def _sector(self, lbn):
        return self.read((self.partition_start + lbn) * SECTOR, SECTOR)

    def _entry(self, lbn, cap):
        data = self._sector(lbn)
        if _tag_ok(data, 261):
            extended = False
        elif _tag_ok(data, 266):
            extended = True
        else:
            return None, b""
        file_type = data[16 + 11]
        flags = _u16(data, 16 + 18)
        base = 216 if extended else 176
        attribute_length = _u32(data, base - 8)
        descriptor_length = _u32(data, base - 4)
        start = base + attribute_length
        if start + descriptor_length > len(data):
            return file_type, b""
        descriptors = data[start:start + descriptor_length]
        if flags & 0x07 == 3:
            return file_type, descriptors[:cap]
        stride = 16 if flags & 0x07 == 1 else 8
        out = bytearray()
        for index in range(min(len(descriptors) // stride, MAX_UDF_EXTENTS)):
            chunk = descriptors[index * stride:(index + 1) * stride]
            raw_length = _u32(chunk, 0)
            if raw_length >> 30:
                break
            length = raw_length & 0x3FFFFFFF
            if length == 0:
                break
            position = _u32(chunk, 4)
            wanted = min(length, cap - len(out))
            if wanted <= 0:
                break
            out += self.read((self.partition_start + position) * SECTOR,
                             wanted)
            if len(out) >= cap:
                break
        return file_type, bytes(out)

    @staticmethod
    def _child(data, wanted):
        position = 0
        while position + 38 <= len(data):
            if not _tag_ok(data[position:position + 16], 257):
                return None
            characteristics = data[position + 18]
            name_length = data[position + 19]
            implementation_length = _u16(data, position + 36)
            start = position + 38 + implementation_length
            raw = data[start:start + name_length]
            length = (38 + implementation_length + name_length + 3) & ~3
            if raw and not characteristics & 0x08:
                if raw[0] == 16:
                    name = raw[1:].decode("utf-16-be", errors="replace")
                else:
                    name = raw[1:].decode("latin-1", errors="replace")
                if _normalise_name(name) == wanted:
                    return _u32(data, position + 24)
            position += length
        return None

    def open(self, parts, cap):
        lbn = self._root_lbn
        for index, part in enumerate(parts):
            want_directory = index < len(parts) - 1
            file_type, data = self._entry(lbn, MAX_DIRECTORY_BYTES)
            if file_type != 4 or not data:
                return None
            found = self._child(data, part.upper())
            if found is None:
                return None
            lbn = found
            if not want_directory:
                file_type, data = self._entry(lbn, cap)
                return data or None
        return None


def _udf_filesystem(read, notes):
    anchor = read(UDF_ANCHOR_LBA * SECTOR, SECTOR)
    if not _tag_ok(anchor, 2):
        notes.append("no UDF anchor descriptor at sector 256")
        return None
    location = _u32(anchor, 20)
    count = min(max(_u32(anchor, 16) // SECTOR, 1), MAX_VDS_SECTORS)
    partition_start = None
    fileset_lbn = None
    for index in range(count):
        descriptor = read((location + index) * SECTOR, SECTOR)
        if len(descriptor) < SECTOR:
            break
        identifier = _u16(descriptor, 0)
        if identifier == 8:
            break
        if identifier == 5 and _tag_ok(descriptor, 5):
            partition_start = _u32(descriptor, 188)
        elif identifier == 6 and _tag_ok(descriptor, 6):
            fileset_lbn = _u32(descriptor, 252)
    if partition_start is None or fileset_lbn is None:
        notes.append("the UDF volume descriptor sequence is incomplete")
        return None
    fileset = read((partition_start + fileset_lbn) * SECTOR, SECTOR)
    if not _tag_ok(fileset, 256):
        notes.append("the UDF file set descriptor is missing")
        return None
    return _Udf(read, partition_start, _u32(fileset, 404))


def parse_param_sfo(data):
    if data is None:
        return {}, "PARAM.SFO could not be read"
    if len(data) < 20:
        return {}, "PARAM.SFO is shorter than its own header"
    if data[:4] != SFO_MAGIC:
        return {}, "PARAM.SFO does not start with the PSF magic"
    _version, key_start, data_start, count = struct.unpack_from("<IIII",
                                                                data, 4)
    if count > MAX_SFO_ENTRIES:
        return {}, f"PARAM.SFO claims {count} entries, which is not credible"
    out = {}
    reason = None
    for index in range(count):
        entry = 20 + index * 16
        if entry + 16 > len(data):
            reason = "PARAM.SFO is truncated part way through its index table"
            break
        key_offset, fmt, used, _maximum, data_offset = struct.unpack_from(
            "<HHIII", data, entry)
        key_at = key_start + key_offset
        end = data.find(b"\x00", key_at)
        if key_at >= len(data) or end < 0:
            reason = "PARAM.SFO is truncated part way through its key table"
            break
        key = data[key_at:end].decode("ascii", errors="replace")
        value_at = data_start + data_offset
        raw = data[value_at:value_at + used]
        if len(raw) < used:
            reason = "PARAM.SFO is truncated part way through its data table"
            if not raw:
                break
        if fmt == 0x0404:
            out[key] = (struct.unpack_from("<I", raw)[0]
                        if len(raw) >= 4 else None)
        elif fmt in (0x0004, 0x0204):
            out[key] = raw.split(b"\x00", 1)[0].decode("utf-8",
                                                       errors="replace")
        else:
            out[key] = raw.hex()
    if not out and reason is None:
        reason = "PARAM.SFO carries no entries"
    return out, reason


def _normalise_version(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value:
        return None
    return re.sub(r"^0+(?=\d)", "", value)


def parse_system_cnf(raw):
    if raw is None:
        return {}
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="replace")
    out = {}
    for line in raw.splitlines():
        key, separator, value = line.partition("=")
        if not separator:
            continue
        key = key.strip().upper()
        if key:
            out[key] = value.strip().strip("\x00")
    return out


_BOOT_ID = re.compile(r"^([A-Z]{4})(\d{5})$")


def title_id_from_boot(value):
    if not value:
        return None
    tail = re.split(r"[\\/:]", value.strip())[-1]
    tail = tail.split(";")[0]
    core = tail.replace("_", "").replace(".", "").replace("-", "").upper()
    match = _BOOT_ID.match(core)
    return match.group(1) + match.group(2) if match else None


def identify(read_range):
    read = _Reader(read_range)
    try:
        return _identify(read)
    except Exception as exc:                          # noqa: BLE001
        return IsoIdentity(reason=f"the image could not be walked: {exc}")


def identify_bytes(data):
    data = bytes(data or b"")

    def read_range(offset, length):
        return data[offset:offset + length]

    return identify(read_range)


def _filesystems(read, notes):
    for filesystem in _iso9660_filesystems(read, notes):
        yield filesystem
    udf = _udf_filesystem(read, notes)
    if udf is not None:
        yield udf


def _identify(read):
    notes = []
    tried = []
    for filesystem in _filesystems(read, notes):
        tried.append(filesystem)
        sfo = filesystem.open(PS3_SFO_PATH, MAX_SFO_BYTES)
        if sfo:
            return _from_sfo(sfo, filesystem.name)
        cnf = filesystem.open(PS2_CNF_PATH, MAX_CNF_BYTES)
        if cnf:
            return _from_cnf(cnf, filesystem.name)
    return IsoIdentity(filesystem=tried[0].name if tried else None,
                       reason=_no_identity_reason(read, tried, notes))


def _no_identity_reason(read, filesystems, notes):
    if read.error:
        return f"the image could not be read: {read.error}"
    if filesystems:
        if read.short:
            return ("the image ends before PS3_GAME/PARAM.SFO or SYSTEM.CNF "
                    "could be reached")
        return "the image holds neither PS3_GAME/PARAM.SFO nor SYSTEM.CNF"
    return notes[0] if notes else "the image is not ISO 9660 or UDF"


def _from_sfo(data, filesystem):
    fields, reason = parse_param_sfo(data)
    identity = IsoIdentity(filesystem=filesystem, fields=fields,
                           reason=reason)
    title_id = fields.get("TITLE_ID")
    if isinstance(title_id, str) and title_id.strip():
        identity.method = METHOD_SFO
        identity.title_id = title_id.strip().upper()
    elif reason is None:
        identity.reason = "PARAM.SFO carries no TITLE_ID"
    identity.title = (fields.get("TITLE") or None)
    identity.app_version = _normalise_version(fields.get("APP_VER"))
    identity.category = (fields.get("CATEGORY") or None)
    identity.ps3_system_ver = _normalise_version(
        fields.get("PS3_SYSTEM_VER")) or None
    return identity


def _from_cnf(data, filesystem):
    fields = parse_system_cnf(data)
    boot = fields.get("BOOT2") or fields.get("BOOT")
    title_id = title_id_from_boot(boot)
    identity = IsoIdentity(filesystem=filesystem, fields=fields)
    if title_id:
        identity.method = METHOD_CNF
        identity.title_id = title_id
        identity.app_version = _normalise_version(fields.get("VER"))
    elif boot:
        identity.reason = (f"SYSTEM.CNF boots {boot!r}, which carries no "
                           f"title ID")
    else:
        identity.reason = "SYSTEM.CNF has no BOOT2 line"
    return identity
