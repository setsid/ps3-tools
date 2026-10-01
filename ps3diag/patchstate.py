import base64
import binascii
import importlib.util
import json
import os
import re
import struct
from collections import namedtuple

from . import config
from .findings import Finding
from .parsers import parse_ftp_list
from .regioncodes import find_title_id

SCHEMA_VERSION = 1
ARTEFACT_NAME = "patches/patch-state.json"
CATEGORY = "games"

PATCHED = "patched"
UNPATCHED = "unpatched"
UNKNOWN = "unknown"
MISSING = "missing"

INSTALLED = "installed"
NO_UPDATE = "no_update"

NO_UPDATE_NOTE = ("the game is here but its title update has not been "
                  "installed. The fix changes files that arrive with the "
                  "update, so there is nothing to patch until it has been "
                  "installed. That is normal and nothing is wrong")

HIGH = "high"
LOW = "low"

NO_KEYS = ("The patch is inside the encrypted part of the file and ps3-diag "
           "has no keys, so the instruction itself was not checked.")

GAME_DIR = "/dev_hdd0/game/%s/USRDIR"

Reference = namedtuple("Reference", "state title_id update size sha1")
Binary = namedtuple("Binary",
                    "name affected purpose key_revision app_type elf_size "
                    "references")
Title = namedtuple("Title",
                   "key title repo advice title_ids verified_title_ids "
                   "name_patterns binaries")

BO2 = Title(
    key="bo2",
    title="Call of Duty: Black Ops II",
    repo="https://github.com/setsid/bo2-ps3-psn-freeze-fix",
    advice=("All three have to be done: fixing only the multiplayer binary "
            "leaves campaign and zombies freezing. Each file is re-signed "
            "with the content ID, application type and key revision read back "
            "off your own copy, so it boots the way the original did rather "
            "than depending on the extra custom firmware controls being left "
            "switched on. Keep the originals: they are the only way back, and "
            "one cannot be rebuilt from a patched copy."),
    title_ids=(
        "BCKS10223", "BCKS10232", "BCUS91450",
        "BLES01717", "BLES01718", "BLES01719", "BLES01720",
        "BLJM60548", "BLJM60549", "BLJM61109", "BLJM61110", "BLJM61230",
        "BLJM61231",
        "BLUS31011", "BLUS31080", "BLUS31140", "BLUS31141", "BLUS41005",
        "NPEB01204", "NPEB01205", "NPEB01206", "NPEB01207",
        "NPUB31054", "NPUB31055", "NPUB31056",
    ),
    verified_title_ids=("BLES01717", "BLES01718", "BLUS31011", "BLUS31140"),
    name_patterns=(re.compile(r"(?i)\bblack\s*ops\s*(?:2|ii)\b"),
                   re.compile(r"(?i)\bbo\s*2\b"),
                   re.compile(r"(?i)\bblops\s*2\b")),
    binaries=(
        Binary("EBOOT.BIN", True, "campaign and zombies", 0x1C, 0x21,
               11706540,
               (Reference(UNPATCHED, "BLES01717", "1.19", 6108656,
                          "fceadf136dd4fbb6d0cb72f7df4a1eb35f7a33cb"),
                Reference(PATCHED, "BLES01717", "1.19", 6095184,
                          "bf32afcbefe96e1424215ffa5036088007f8d10e"),
                Reference(PATCHED, "BLES01717", "1.19", 6096288, None))),
        Binary("t6_ps3f.self", True,
               "campaign and zombies, the copy the console often loads",
               0x1C, 0x20, 11706540,
               (Reference(UNPATCHED, "BLES01717", "1.19", 6108656,
                          "457ba9131098a124b26e80b955722198e48dac35"),
                Reference(PATCHED, "BLES01717", "1.19", 6096288, None))),
        Binary("t6mp_ps3f.self", True, "multiplayer", 0x1C, 0x20, 14215768,
               (Reference(UNPATCHED, "BLES01717", "1.19", 7254288,
                          "0099df2812e45fcc36642df0ac014c4e3d4641c9"),
                Reference(PATCHED, "BLES01717", "1.19", 7214528,
                          "8af1f859c9fc0a96aae7b2e23abf5dd19b2cdce7"),
                Reference(PATCHED, "BLES01717", "1.19", 7215488, None))),
    ))

MW3 = Title(
    key="mw3",
    title="Call of Duty: Modern Warfare 3",
    repo="https://github.com/setsid/mw3-ps3-psn-fix",
    advice=("default.self is campaign and Spec Ops, is a separate binary, "
            "and the fix does not touch it."),
    title_ids=(
        "BCKS10195",
        "BLES01428", "BLES01429", "BLES01430", "BLES01431", "BLES01432",
        "BLES01433", "BLES01434",
        "BLJM60404", "BLJM60422", "BLJM60534", "BLJM60535", "BLJM61111",
        "BLJM61112",
        "BLUS30838", "BLUS30872", "BLUS30887",
        "NPEB00964", "NPEB00965", "NPEB00966", "NPEB00967", "NPEB00968",
        "NPEB00977", "NPEB00978",
        "NPEB90450", "NPEB90451",
        "NPUB30787", "NPUB30788",
    ),
    verified_title_ids=("BLES01428", "BLUS30838"),
    name_patterns=(re.compile(r"(?i)\bmodern\s*warfare\s*3\b"),
                   re.compile(r"(?i)\bmw\s*3\b")),
    binaries=(
        Binary("default_mp.self", True, "multiplayer", 0x19, 0x20, 7578328,
               (Reference(UNPATCHED, "BLES01428", "1.24", 7581072,
                          "1b02160e9daa943789ba5eda7258d1ce47d2df10"),
                Reference(UNPATCHED, "BLUS30838", "1.24", 7541328, None))),
        Binary("default.self", False, "campaign and Spec Ops", None, None,
               None, ()),
    ))

TITLES = (BO2, MW3)


SCE_MAGIC = 0x53434500
NPDRM_MAGIC = 0x4E504400
ELF_MAGIC = b"\x7fELF"

HEADER_TYPES = {1: "SELF", 2: "RVK", 3: "PKG", 4: "SPP"}
LICENCE_TYPES = {1: "network", 2: "local", 3: "free"}


def _u16(data, offset):
    return struct.unpack_from(">H", data, offset)[0]


def _u32(data, offset):
    return struct.unpack_from(">I", data, offset)[0]


def _u64(data, offset):
    return struct.unpack_from(">Q", data, offset)[0]


def header_bytes(record):
    if not isinstance(record, dict):
        return None
    raw = record.get("header_hex")
    if isinstance(raw, str) and raw.strip():
        try:
            return bytes.fromhex(re.sub(r"\s+", "", raw))
        except ValueError:
            return None
    raw = record.get("header_base64")
    if isinstance(raw, str) and raw.strip():
        try:
            return base64.b64decode(raw, validate=False)
        except (binascii.Error, ValueError):
            return None
    return None


def read_self_header(data):
    out = {"kind": "other", "notes": []}
    if not isinstance(data, (bytes, bytearray)):
        return out
    data = bytes(data)
    out["captured_bytes"] = len(data)
    if data[:4] == ELF_MAGIC:
        out["kind"] = "elf"
        out["notes"].append("starts with an ELF header, so it is not signed")
        return out
    if len(data) < 0x20:
        out["kind"] = "short"
        out["notes"].append("too short to hold an SCE header")
        return out
    try:
        magic = _u32(data, 0)
        if magic != SCE_MAGIC:
            out["notes"].append("no SCE magic at the start of the file")
            return out
        out["kind"] = "self"
        out["version"] = _u32(data, 0x04)
        out["key_revision"] = _u16(data, 0x08)
        header_type = _u16(data, 0x0A)
        out["header_type"] = header_type
        out["header_type_name"] = HEADER_TYPES.get(header_type)
        out["metadata_offset"] = _u32(data, 0x0C)
        out["header_length"] = _u64(data, 0x10)
        out["data_length"] = _u64(data, 0x18)
    except struct.error:
        out["notes"].append("SCE header is truncated")
        return out
    if header_type != 1:
        out["notes"].append("not a SELF: header type %s"
                            % out["header_type_name"] or header_type)
        return out
    try:
        control_offset = _u64(data, 0x58)
        control_size = _u64(data, 0x60)
        out["app_info_offset"] = _u64(data, 0x28)
        out["control_info_offset"] = control_offset
        out["control_info_size"] = control_size
    except struct.error:
        out["notes"].append("SELF header is truncated")
        return out
    app = _read_app_info(data, out.get("app_info_offset"))
    if app:
        out["app_info"] = app
    npdrm, note = _read_control_info(data, control_offset, control_size)
    if npdrm:
        out["npdrm"] = npdrm
    if note:
        out["notes"].append(note)
    return out


SELF_TYPES = {1: "LV0", 2: "LV1", 3: "LV2", 4: "application", 5: "isoldr",
              6: "ldr", 8: "NPDRM application"}


def _read_app_info(data, offset):
    if not offset or offset + 0x20 > len(data):
        return {}
    try:
        self_type = _u32(data, offset + 0x0C)
        return {
            "auth_id": "%016X" % _u64(data, offset),
            "vendor_id": "%08X" % _u32(data, offset + 0x08),
            "self_type": self_type,
            "self_type_name": SELF_TYPES.get(self_type),
            "version": "%016X" % _u64(data, offset + 0x10),
        }
    except struct.error:
        return {}


def _read_control_info(data, offset, size):
    if not offset or not size:
        return {}, None
    end = min(len(data), offset + size)
    if offset + 0x10 > end:
        return {}, ("control info starts at 0x%X, past the %d bytes captured"
                    % (offset, len(data)))
    position = offset
    while position + 0x10 <= end:
        try:
            entry_type = _u32(data, position)
            entry_size = _u32(data, position + 0x04)
            has_next = _u64(data, position + 0x08)
        except struct.error:
            return {}, "control info is truncated"
        if entry_size < 0x10:
            return {}, "control info entry size is not believable"
        if entry_type == 3:
            return _read_npdrm(data, position + 0x10, position + entry_size)
        if not has_next:
            break
        position += entry_size
    return {}, None


def _read_npdrm(data, start, end):
    if start + 0x60 > min(end, len(data)):
        return {}, "NPDRM control info is past the end of what was captured"
    try:
        magic = _u32(data, start)
        licence_type = _u32(data, start + 0x08)
        app_type = _u32(data, start + 0x0C)
        content_id = data[start + 0x10:start + 0x40]
        cid_fn = data[start + 0x50:start + 0x60]
    except struct.error:
        return {}, "NPDRM control info is truncated"
    if magic != NPDRM_MAGIC:
        return {}, "NPDRM control info has the wrong magic"
    text = content_id.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    return {
        "licence_type": licence_type,
        "licence_type_name": LICENCE_TYPES.get(licence_type),
        "app_type": app_type,
        "content_id": text,
        "title_id": find_title_id(text.replace("_", " ")),
        "cid_fn_hash": cid_fn.hex(),
    }, None


PATCHER_ENV = {"bo2": "PS3DIAG_BO2_PATCHER", "mw3": "PS3DIAG_MW3_PATCHER",
               "bo1": "PS3DIAG_BO1_PATCHER", "mw2": "PS3DIAG_MW2_PATCHER"}

PATCHER_FILES = {"bo2": "patch-bo2.py", "mw3": "patch-mw3.py",
                 "mw2": "patch-mw2.py",
                 "bo1": "patch-bo1.py"}
BUNDLED_DIR = os.path.join("tools", "patchers")

PATCHER_PATHS = {"bo2": ("bo2/repo/patch-bo2.py", "bo2/patch-bo2.py",
                         "bo2-ps3-psn-freeze-fix/patch-bo2.py"),
                 "mw3": ("mw3-psn-fix/patch-mw3.py",
                         "mw3-ps3-psn-fix/patch-mw3.py"),
                 "bo1": ("bo1/repo/patch-bo1.py", "bo1/patch-bo1.py",
                         "bo1-ps3-stats-fix/patch-bo1.py"),
                 "mw2": ("mw2/repo/patch-mw2.py", "mw2/patch-mw2.py",
                         "mw2-ps3-stats-fix/patch-mw2.py")}

_patchers = {}


def _search_roots():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return (os.path.dirname(here), os.path.expanduser("~"), here)


def _bundled_candidates(kind):
    name = PATCHER_FILES.get(kind)
    if not name:
        return []
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    roots = []
    for root in (config.bundle_dir(), config.app_dir(), here):
        if root and root not in roots:
            roots.append(root)
    return [os.path.join(root, BUNDLED_DIR, name) for root in roots]


def patcher_module(kind):
    if kind in _patchers:
        return _patchers[kind]
    _patchers[kind] = None
    candidates = []
    env = os.environ.get(PATCHER_ENV.get(kind, ""), "")
    if env:
        candidates.append(env)
    candidates.extend(_bundled_candidates(kind))
    for root in _search_roots():
        for tail in PATCHER_PATHS.get(kind, ()):
            candidates.append(os.path.join(root, tail))
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            name = "ps3diag_patcher_%s" % kind
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except Exception:
            continue
        module.__ps3diag_path__ = path
        _patchers[kind] = module
        return module
    return None


def decrypted_state(data, kind):
    out = {"state": UNKNOWN, "confidence": LOW, "evidence": ""}
    module = patcher_module(kind)
    if module is None:
        out["tool_fault"] = True
        out["missing"] = PATCHER_FILES.get(kind, "the %s patcher" % kind)
        out["evidence"] = ("%s is missing from this program, so the decrypted "
                           "binary was not examined"
                           % out["missing"])
        return out
    if not isinstance(data, (bytes, bytearray)):
        out["evidence"] = "no binary to examine"
        return out
    data = bytearray(data)
    try:
        if kind == "mw3":
            return _mw3_decrypted(module, data)
        if kind == "bo2":
            return _bo2_decrypted(module, data)
        if kind == "bo1":
            return _bo1_decrypted(module, data)
        if kind == "mw2":
            return _mw2_decrypted(module, data)
    except SystemExit as error:
        out["evidence"] = "the patcher stopped: %s" % (error or "no reason")
        return out
    except Exception as error:
        out["evidence"] = "could not examine the binary: %s" % error
        return out
    out["evidence"] = "no patch site is defined for %s" % kind
    return out


def _mw3_decrypted(module, data):
    offset, state = module.find_site(data)
    if offset is None:
        return {"state": UNKNOWN, "confidence": LOW,
                "evidence": ("the patch site was not found, so this is not "
                             "the MW3 multiplayer binary the fix was written "
                             "for")}
    return {"state": UNPATCHED if state == "stock" else PATCHED,
            "confidence": HIGH, "offset": offset,
            "evidence": ("the patcher's own signature matches at file offset "
                         "%08X and reads as %s" % (offset, state))}


def _mw2_decrypted(module, data):
    try:
        module.check(bytes(data))
        offset, state = module.find_site(bytes(data))
    except Exception as error:
        return {"state": UNKNOWN, "confidence": LOW,
                "evidence": ("the fix does not recognise this build: %s"
                             % error)}
    if state is None:
        return {"state": UNKNOWN, "confidence": LOW, "offset": offset,
                "evidence": ("the instruction the fix replaces has been "
                             "changed to something this program did not "
                             "write, so what is in this file is somebody "
                             "else's patch")}
    return {"state": UNPATCHED if state == module.STOCK else PATCHED,
            "confidence": HIGH, "offset": offset,
            "evidence": ("the fix's own signature matches at file offset "
                         "%08X and reads as %s" % (offset, state))}


def _bo1_decrypted(module, data):
    try:
        offset, state = module.find_site(bytes(data))
    except module.NotThisBuild as error:
        return {"state": UNKNOWN, "confidence": LOW,
                "evidence": "%s" % error}
    if state is None:
        return {"state": UNKNOWN, "confidence": LOW, "offset": offset,
                "evidence": ("the call at file offset %08X has been changed "
                             "to something this fix did not write, so the "
                             "file is left alone" % offset)}
    return {"state": UNPATCHED if state == "stock" else PATCHED,
            "confidence": HIGH, "offset": offset,
            "evidence": ("the call the fix replaces is at file offset %08X "
                         "and reads as %s" % (offset, state))}


def _bo2_decrypted(module, data):
    address = module.find_format_string(data)
    sites = module.find_construct(data, address)
    if len(sites) != 1:
        return {"state": UNKNOWN, "confidence": LOW,
                "evidence": ("the format string address is built in %d places, "
                             "so the patch site is ambiguous" % len(sites))}
    try:
        call = module.find_call(data, sites[0])
    except SystemExit:
        call = None
    if call is not None:
        return {"state": UNPATCHED, "confidence": HIGH, "offset": call,
                "evidence": ("the snprintf call the fix removes is still at "
                             "file offset %08X" % call)}
    found = _bo2_nop_sites(module, data, sites[0])
    if not found:
        return {"state": UNKNOWN, "confidence": LOW,
                "evidence": ("the call site could not be read, so this may "
                             "not be a Black Ops II binary")}
    return {"state": PATCHED, "confidence": HIGH, "offset": found[0],
            "offsets": tuple(found),
            "evidence": ("the call at file offset %08X has been replaced with "
                         "a nop" % found[0])}


def _bo2_nop_sites(module, data, start):
    out = []
    seen_size = False
    for step in range(0, 16):
        position = start + 4 * step
        if position + 4 > len(data):
            break
        word = module.u32(data, position)
        if word == module.LI_R4_1B8:
            seen_size = True
            continue
        if seen_size and word == module.NOP:
            out.append(position)
    return out


def is_verified(spec, title_id):
    return (title_id or "").upper() in spec.verified_title_ids


def _match(entry):
    name = entry.get("name") or ""
    title_id = (entry.get("title_id") or find_title_id(name) or "").upper()
    for spec in TITLES:
        if title_id and title_id in spec.title_ids:
            return spec, title_id, "title ID"
    for spec in TITLES:
        if any(pattern.search(name) for pattern in spec.name_patterns):
            return spec, title_id or None, "name"
    return None, None, None


def installed_titles(artefact_set):
    records = artefact_set.facts(CATEGORY).get("installed_titles")
    if not isinstance(records, list):
        return None
    return [record for record in records if isinstance(record, dict)]


def installed_entry(spec, records, title_id):
    for record in records or []:
        found = (record.get("title_id") or "").upper()
        if title_id and found == title_id:
            return record
        if not title_id and spec is not None and found in spec.title_ids:
            return record
    return None


def collected_usrdir(artefact_set, title_id, spec=None):
    record = installed_entry(spec, installed_titles(artefact_set), title_id)
    if record is not None:
        files = [item for item in record.get("files") or []
                 if isinstance(item, dict)]
        return files, (record.get("path") or "games/facts.json")
    if not title_id:
        return None, ""
    for name in artefact_set.names("games/*%s*" % title_id):
        lowered = name.lower()
        if not lowered.endswith(".txt") or "usrdir" not in lowered:
            continue
        entries, _unparsed = parse_ftp_list(artefact_set.text(name, ""))
        return entries, name
    return None, ""


def _find_file(files, wanted):
    for record in files:
        if (record.get("name") or "").lower() == wanted.lower():
            return record
    return None


def _reference(binary, state):
    for reference in binary.references:
        if reference.state == state:
            return reference
    return None


def _reference_for_size(binary, state, size):
    if size is None:
        return None
    for reference in binary.references:
        if reference.state == state and reference.size == size:
            return reference
    return None


def _header_notes(binary, header, title_id):
    notes = []
    problem = None
    if header.get("kind") != "self":
        for note in header.get("notes", ()):
            notes.append(note)
        return notes, problem
    revision = header.get("key_revision")
    if revision is not None:
        notes.append("key revision 0x%04X" % revision)
        if binary.key_revision is not None and revision != binary.key_revision:
            notes.append("the fix was tested against key revision 0x%04X"
                         % binary.key_revision)
    npdrm = header.get("npdrm") or {}
    if npdrm.get("content_id"):
        notes.append("ContentID %s" % npdrm["content_id"])
    if npdrm.get("app_type") is not None:
        notes.append("application type 0x%02X" % npdrm["app_type"])
        if binary.app_type is not None and npdrm["app_type"] != binary.app_type:
            problem = ("%s is application type 0x%02X where this file should "
                       "be 0x%02X. A file signed with the wrong application "
                       "type is valid and will not load."
                       % (binary.name, npdrm["app_type"], binary.app_type))
    if npdrm.get("title_id") and title_id and npdrm["title_id"] != title_id:
        notes.append("the ContentID is for %s, not %s"
                     % (npdrm["title_id"], title_id))
    length = header.get("data_length")
    if length is not None and binary.elf_size:
        if length == binary.elf_size:
            notes.append("the decrypted image is %d bytes, which is the build "
                         "the fix was tested on" % length)
        else:
            notes.append("the decrypted image is %d bytes where the tested "
                         "build is %d, so this is a different title update"
                         % (length, binary.elf_size))
    return notes, problem


def _state_from_file(binary, record, header, title_id):
    notes = []
    size = record.get("size")
    if not isinstance(size, int):
        size = None
    sha1 = (record.get("sha1") or "").lower()
    stock = _reference(binary, UNPATCHED)

    if sha1:
        for reference in binary.references:
            if reference.sha1 and sha1 == reference.sha1:
                word = ("the stock file" if reference.state == UNPATCHED
                        else "the reference patched build")
                return reference.state, HIGH, [
                    "SHA-1 %s matches %s for %s title update %s exactly"
                    % (sha1, word, reference.title_id, reference.update)]
        notes.append("SHA-1 %s matches neither reference build" % sha1)

    header_notes = []
    problem = None
    if header:
        header_notes, problem = _header_notes(binary, header, title_id)
    same_build = header and binary.elf_size and \
        header.get("data_length") == binary.elf_size

    patched = _reference_for_size(binary, PATCHED, size)

    if size is not None and stock and size == stock.size:
        notes.append("the file is %d bytes, exactly the stock size for %s "
                     "title update %s" % (size, stock.title_id, stock.update))
        notes.extend(header_notes)
        notes.append(NO_KEYS)
        return UNPATCHED, LOW, notes
    if patched:
        notes.append("the file is %d bytes, which is the size this file comes "
                     "out at once the fix has been applied to %s title update "
                     "%s and it has been signed again"
                     % (size, patched.title_id, patched.update))
        notes.append("a patched file signed with different parameters is a "
                     "different size again, so this matching is evidence and "
                     "not proof")
        notes.extend(header_notes)
        notes.append(NO_KEYS)
        return PATCHED, LOW, notes
    if size is not None and same_build and stock:
        notes.append("the file is %d bytes where the stock file for this build "
                     "is %d, and the decrypted image is the size of the build "
                     "the fix was tested on" % (size, stock.size))
        notes.append("that means somebody has rebuilt and re-signed this file, "
                     "which is what applying the fix does, but the same is "
                     "true of any other rebuild")
        notes.extend(header_notes)
        notes.append(NO_KEYS)
        return UNKNOWN, LOW, notes
    if size is not None:
        if stock:
            notes.append("the file is %d bytes and the only build with "
                         "reference values is %s title update %s at %d bytes"
                         % (size, stock.title_id, stock.update, stock.size))
        else:
            notes.append("the file is %d bytes and there are no reference "
                         "values for it" % size)
    notes.extend(header_notes)
    notes.append(NO_KEYS)
    if problem:
        notes.append(problem)
    return UNKNOWN, LOW, notes


def _sentences(notes):
    text = ". ".join(note.rstrip(".") for note in notes if note)
    return text + "." if text else ""


def _binary_record(spec, binary, usrdir, files, source, title_id):
    out = {
        "name": binary.name,
        "path": "%s/%s" % (usrdir, binary.name) if usrdir else binary.name,
        "size": 0,
        "state": UNKNOWN,
        "evidence": "",
        "headline": "",
        "confidence": LOW,
        "affected": bool(binary.affected),
        "purpose": binary.purpose,
    }
    if not binary.affected:
        out["headline"] = "not touched by the fix"
        out["evidence"] = ("the fix does not touch this file, so there is no "
                           "patch state to report for it.")
        return out
    where = usrdir or "the folder the title update installs to"
    if files is None:
        out["headline"] = "%s was not listed" % where
        out["evidence"] = ("no listing of %s was collected, so it is not known "
                           "whether this file is even there. %s"
                           % (where, NO_KEYS))
        return out
    record = _find_file(files, binary.name)
    if record is None:
        out["state"] = MISSING
        out["confidence"] = HIGH
        out["headline"] = "not in the listing of %s" % where
        out["evidence"] = ("%s is not in the listing of %s taken from %s."
                           % (binary.name, where, source))
        return out
    size = record.get("size")
    out["size"] = size if isinstance(size, int) else 0
    header = None
    raw = header_bytes(record)
    if raw is not None:
        header = read_self_header(raw)
        if (header.get("kind") == "elf" and isinstance(size, int)
                and len(raw) >= size > 0):
            answer = decrypted_state(raw, spec.key)
            out["state"] = answer["state"]
            out["confidence"] = answer["confidence"]
            out["headline"] = "decrypted ELF, %s" % answer["evidence"]
            out["evidence"] = _sentences([
                "this file is a decrypted ELF and not a signed SELF, so the "
                "patch site itself was read", answer["evidence"]])
            return out
    state, confidence, notes = _state_from_file(binary, record, header,
                                                title_id)
    out["state"] = state
    out["confidence"] = confidence
    out["headline"] = notes[0] if notes else ""
    out["evidence"] = _sentences(notes)
    if header:
        out["header"] = header
        problem = _header_notes(binary, header, title_id)[1]
        if problem:
            out["header_problem"] = problem
    return out


def _title_record(artefact_set, spec, entry, title_id):
    device = entry.get("device") or "dev_hdd0"
    folder = entry.get("folder") or ""
    name = entry.get("name") or ""
    location = "/" + "/".join(part for part in (device, folder, name) if part)
    records = installed_titles(artefact_set)
    installed = installed_entry(spec, records, title_id)
    if installed is not None and not title_id:
        title_id = (installed.get("title_id") or "").upper()
    usrdir = GAME_DIR % title_id if title_id else ""
    files, source = collected_usrdir(artefact_set, title_id, spec)
    if files is not None:
        update_state = INSTALLED
    elif records is not None:
        update_state = NO_UPDATE
    else:
        update_state = UNKNOWN
    record = {
        "fix_key": spec.key,
        "title_id": title_id or "",
        "title": spec.title,
        "verified": is_verified(spec, title_id),
        "location": location,
        "install_kind": entry.get("kind") or "",
        "usrdir": usrdir,
        "listing_source": source,
        "update_state": update_state,
        "repo": spec.repo,
        "advice": spec.advice,
        "binaries": [] if update_state == NO_UPDATE else
                    [_binary_record(spec, binary, usrdir, files, source,
                                    title_id)
                     for binary in spec.binaries],
    }
    if update_state == NO_UPDATE:
        record["note"] = NO_UPDATE_NOTE
    elif entry.get("kind") == "file":
        record["note"] = ("this title is an image file. Its USRDIR is inside "
                          "the image and is not listed, and the fix patches "
                          "the copy that the title update installs to "
                          "/dev_hdd0/game in any case")
    return record


def patch_state(artefact_set):
    payload = {"schema_version": SCHEMA_VERSION, "titles": [],
               "notes": [NO_KEYS], "games_collected": False}
    try:
        payload["games_collected"] = bool(artefact_set.collected(CATEGORY))
        if not payload["games_collected"]:
            payload["notes"].append(
                "the game inventory was not collected, so no conclusion is "
                "drawn about any title being installed or not")
            return payload
        seen = set()
        for entry in artefact_set.game_entries():
            if not isinstance(entry, dict):
                continue
            spec, title_id, how = _match(entry)
            if spec is None:
                continue
            key = (spec.key, title_id or "", entry.get("name") or "")
            if key in seen:
                continue
            seen.add(key)
            record = _title_record(artefact_set, spec, entry, title_id)
            record["matched_by"] = how
            if how == "name":
                record.setdefault("note", "")
                unknowns = ("the region and title update are not known"
                            if record.get("update_state") != NO_UPDATE
                            else "which region this copy is cannot be said")
                record["note"] = ("matched on the name rather than a known "
                                  "title ID, so %s. %s"
                                  % (unknowns, record["note"])).strip()
            payload["titles"].append(record)
        if not payload["titles"]:
            payload["notes"].append(
                "neither title with a known PSN fix was found in the game "
                "inventory")
    except Exception as error:
        payload["notes"].append("patch state detection failed: %s" % error)
    return payload


def patch_state_json(artefact_set):
    return json.dumps(patch_state(artefact_set), indent=2, sort_keys=True)


def record_into(artefact_set):
    payload = patch_state(artefact_set)
    artefact_set.put(ARTEFACT_NAME,
                     json.dumps(payload, indent=2, sort_keys=True))
    return payload


FREEZE = {
    "bo2": ("Black Ops II freezes the whole console when a PSN session becomes "
            "active: at launch while signed in, on a mode switch, or on "
            "signing in from inside multiplayer."),
    "mw3": ("Modern Warfare 3 drops you back to the multiplayer menu about a "
            "second after you reach a lobby, on any PSN account made after "
            "late 2018."),
}


def findings(artefact_set):
    out = []
    try:
        payload = patch_state(artefact_set)
        grouped = {}
        for record in payload.get("titles", []):
            grouped.setdefault(record.get("fix_key", ""), []).append(record)
        for spec in TITLES:
            records = grouped.get(spec.key)
            if records:
                out.extend(_fix_findings(spec, records))
    except Exception:
        return out
    return out


def _collect(records, wanted):
    out = []
    for record in records:
        for binary in record.get("binaries", []):
            if binary.get("affected") and binary.get("state") in wanted:
                out.append(binary)
    return out


def _named(binaries):
    out = []
    for binary in binaries:
        if binary["name"] not in out:
            out.append(binary["name"])
    return out


def _evidence(binaries):
    return ["%s: %s" % (binary["path"], binary["headline"] or binary["state"])
            for binary in binaries]


def _installs(records):
    return ", ".join(sorted({record.get("title_id") or record["location"]
                             for record in records}))


def _fix_findings(spec, records):
    pending = [record for record in records
               if record.get("update_state") == NO_UPDATE]
    unpatched = _collect(records, (UNPATCHED,))
    unresolved = _collect(records, (UNKNOWN, MISSING))
    applied = _collect(records, (PATCHED,))
    problems = [binary for record in records
                for binary in record.get("binaries", [])
                if binary.get("header_problem")]
    where = _installs(records)
    out = []

    if problems:
        out.append(Finding(
            rule_id="%s-self-wrong-app-type" % spec.key,
            severity="error",
            title="A %s game binary is signed in a way that will not load"
                  % spec.title,
            explanation=("One of the files the fix replaces has been signed "
                         "with the wrong application type. A file like that is "
                         "perfectly valid and the console still will not load "
                         "it, so the game fails with nothing obviously wrong."),
            fix=("Re-sign it with the same parameters as the original, or put "
                 "your backup of it back. The tool at %s reads the parameters "
                 "off your own file and does this for you." % spec.repo),
            evidence=[binary["header_problem"] for binary in problems],
            category=CATEGORY))

    if unpatched:
        names = _named(unpatched)
        out.append(Finding(
            rule_id="%s-psn-fix-not-applied" % spec.key,
            severity="warn",
            title="%s (%s) does not have the PSN fix applied" % (spec.title,
                                                                 where),
            explanation=("%s There is a fix for it, and these files are still "
                         "the stock ones: %s."
                         % (FREEZE.get(spec.key, ""), ", ".join(names))),
            fix=("Apply the fix from %s to %s. %s Keep the originals: they are "
                 "the only way back and they cannot be rebuilt from the "
                 "patched copies." % (spec.repo, ", ".join(names),
                                      spec.advice)),
            evidence=_evidence(unpatched),
            category=CATEGORY))

    if unresolved and not unpatched:
        names = _named(unresolved)
        out.append(Finding(
            rule_id="%s-psn-fix-state-unknown" % spec.key,
            severity="info",
            title="Cannot tell whether the PSN fix is applied to %s (%s)"
                  % (spec.title, where),
            explanation=("%s Whether the fix is in these files cannot be read "
                         "from here: they are encrypted with keys this tool "
                         "does not have, and %s."
                         % (FREEZE.get(spec.key, ""),
                            _unresolved_reason(unresolved))),
            fix=("If the game does that, the fix and how to check it by hand "
                 "are at %s." % spec.repo),
            evidence=_evidence(unresolved),
            category=CATEGORY))

    if pending:
        out.append(Finding(
            rule_id="%s-title-update-not-installed" % spec.key,
            severity="info",
            title="%s is installed but its update has not been downloaded yet"
                  % spec.title,
            explanation=("%s The fix for that changes files that only arrive "
                         "when the game downloads its own update, and this "
                         "console has not downloaded it for this game yet, so "
                         "there is nothing to fix at the moment. Nothing is "
                         "wrong with the game." % FREEZE.get(spec.key, "")),
            fix=("Start the game once with the console connected to the "
                 "internet and let it install its update, then run this check "
                 "again. If the fix is needed by then it will be reported."),
            evidence=["%s: no title update in /dev_hdd0/game"
                      % (record.get("location")
                         or record.get("title_id") or spec.title)
                      for record in pending],
            category=CATEGORY))

    if applied and not unpatched and not unresolved:
        out.append(Finding(
            rule_id="%s-psn-fix-applied" % spec.key,
            severity="info",
            title="%s (%s) looks as though the PSN fix has been applied"
                  % (spec.title, where),
            explanation=("The game files match the patched build rather than "
                         "the stock one. That is read off the size and the "
                         "plain part of the header of encrypted files, so it "
                         "is an inference and not a reading of the patched "
                         "instruction itself."),
            fix="",
            evidence=_evidence(applied),
            category=CATEGORY))
    return out


def _unresolved_reason(binaries):
    if all("was not listed" in (binary["headline"] or "")
           for binary in binaries):
        return ("the folder the fix patches was not listed, so it is not even "
                "known whether they are there")
    if any(binary["state"] == MISSING for binary in binaries):
        return "some of them are not where the fix expects them"
    return ("their size does not match either build there are reference "
            "figures for")
