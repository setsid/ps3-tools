import re

FAT32_MAX_FILE_BYTES = 4 * 1024 ** 3

GAME_FOLDER_NAMES = ("PS3ISO", "PS2ISO", "PSXISO", "PSPISO", "BDISO", "DVDISO",
                     "GAMES", "PKG")

SPLIT_PART = re.compile(r"(?i)^(?P<base>.+\.iso)\.(?P<index>\d{1,3})$")
ISO_NAME = re.compile(r"(?i)\.iso(\.\d{1,3})?$")


def device_records(artefact_set):
    return _rows(_safely(artefact_set.devices))


def title_rows(artefact_set):
    return _rows(_safely(artefact_set.game_entries))


def startup_plugins(artefact_set):
    return _rows(_safely(artefact_set.boot_plugins))


def _safely(reader):
    try:
        return reader()
    except (AttributeError, TypeError, ValueError):
        return []


def _rows(value):
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def is_internal(device):
    return str(device or "").lower().startswith("dev_hdd")


def is_usb(device):
    return str(device or "").lower().startswith("dev_usb")


def describe_device(device):
    name = str(device or "").lower()
    if name == "dev_hdd0":
        return "the console's own internal drive"
    if name.startswith("dev_hdd"):
        return f"the second internal drive ({device})"
    if name.startswith("dev_usb"):
        return f"the USB drive shown as {device}"
    return str(device or "an unnamed drive")


def size_of(entry):
    value = (entry or {}).get("size")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def human_bytes(count):
    if count is None:
        return "an unknown size"
    value = float(count)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "bytes":
                return f"{int(value)} bytes"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def counted(count, singular, plural=None):
    if count == 1:
        return f"one {singular}"
    return f"{count} {plural or singular + 's'}"


def is_are(count):
    return "is" if count == 1 else "are"


def is_iso_name(name):
    return bool(ISO_NAME.search(str(name or "")))


def split_part(name):
    match = SPLIT_PART.match(str(name or ""))
    if not match:
        return None
    return match.group("base"), int(match.group("index"))


def files_by_device(artefact_set):
    grouped = {}
    for entry in title_rows(artefact_set):
        if entry.get("kind") != "file":
            continue
        grouped.setdefault(entry.get("device"), []).append(entry)
    return grouped


def folder_format_games(artefact_set):
    out = []
    for entry in title_rows(artefact_set):
        if entry.get("kind") != "directory":
            continue
        if str(entry.get("folder") or "").upper() != "GAMES":
            continue
        if str(entry.get("name") or "").upper() in GAME_FOLDER_NAMES:
            continue
        out.append(entry)
    return out


def oversize_files(entries):
    big = [entry for entry in entries
           if (size_of(entry) or 0) >= FAT32_MAX_FILE_BYTES]
    return sorted(big, key=lambda entry: size_of(entry) or 0, reverse=True)


def has_split_sets(entries):
    return any(split_part(entry.get("name")) for entry in entries)


def prepntfs_evidence(artefact_set):
    if not artefact_set.collected("plugins"):
        return None
    for plugin in startup_plugins(artefact_set):
        if not plugin.get("enabled"):
            continue
        if "prepntfs" in str(plugin.get("name") or "").lower():
            return str(plugin.get("path") or plugin.get("name"))
    return None
