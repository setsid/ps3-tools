import re
from collections import namedtuple

class ScetoolError(Exception):
    pass


APP_SECTIONS = ("application info", "app info", "program identification")

HEADER_FIELDS = {
    "key_revision": ((), ("key revision", "key-revision")),
    "self_type": ((), ("self-type", "self type", "selftype")),
    "auth_id": ((), ("auth-id", "auth id", "authid")),
    "vendor_id": ((), ("vendor-id", "vendor id", "vendorid")),
    "app_version": (APP_SECTIONS, ("app version", "version")),
    "fw_version": ((), ("fw version", "firmware version", "self-fw-version")),
    "licence_type": ((), ("licence type", "license type", "drm type",
                          "np license type", "np licence type")),
    "app_type": ((), ("app type", "app-type", "apptype", "application type",
                      "np app type")),
    "content_id": ((), ("contentid", "content id", "content-id")),
    "cid_fn_hash": ((), ("cid_fn hash", "cid-fn hash", "cid fn hash",
                         "cidfn hash", "real filename hash",
                         "real fname hash")),
}

REQUIRED_FIELDS = ("key_revision", "self_type", "app_type", "licence_type",
                   "content_id")

SELF_TYPES = {"npdrm": "NPDRM", "app": "APP", "application": "APP",
              "lv0": "LV0", "lv1": "LV1", "lv2": "LV2", "iso": "ISO",
              "ldr": "LDR"}
SELF_TYPE_NUMBERS = {1: "LV0", 2: "LV1", 3: "LV2", 4: "APP", 5: "ISO",
                     6: "LDR", 8: "NPDRM"}
APP_TYPES = {"sprx": "SPRX", "exec": "EXEC", "executable": "EXEC",
             "usprx": "USPRX", "update sprx": "USPRX",
             "uexec": "UEXEC", "update exec": "UEXEC",
             "update executable": "UEXEC"}
APP_TYPE_NUMBERS = {0x01: "SPRX", 0x02: "EXEC", 0x20: "USPRX", 0x21: "UEXEC"}
LICENCE_TYPES = {"free": "FREE", "local": "LOCAL", "network": "NETWORK"}
LICENCE_TYPE_NUMBERS = {1: "NETWORK", 2: "LOCAL", 3: "FREE"}
AUTH_ID_NAMES = {"retail game/update": "1010000001000003"}
VENDOR_ID_NAMES = {"normal": "01000002"}

FIELD_TITLES = {
    "key_revision": "Key revision",
    "self_type": "SELF type",
    "auth_id": "Auth-ID",
    "vendor_id": "Vendor-ID",
    "app_version": "App version",
    "fw_version": "Firmware version",
    "licence_type": "Licence type",
    "app_type": "App type",
    "content_id": "ContentID",
    "cid_fn_hash": "CID_FN hash",
}


def _bracketed(text):
    match = re.search(r"\[([^\]]*)\]", text)
    return match.group(1) if match else text


def _number(text):
    match = re.search(r"0x([0-9A-Fa-f]+)", text)
    if match:
        return int(match.group(1), 16)
    match = re.search(r"\b(\d+)\b", text)
    return int(match.group(1)) if match else None


def _hex_value(text, digits):
    match = re.search(r"0x([0-9A-Fa-f]+)", text)
    if not match:
        match = re.search(r"\b([0-9A-Fa-f]{%d})\b" % digits, text)
    if not match:
        return None
    return match.group(1).upper().rjust(digits, "0")[-digits:]


def _id_value(text, digits, names):
    value = _hex_value(text, digits)
    if value is not None:
        return value
    return names.get(_bracketed(text).strip().lower())


def _named_value(text, names, numbers, priority=()):
    lowered = _bracketed(text).strip().lower()
    for key in priority:
        if key in lowered:
            return names[key]
    if lowered in names:
        return names[lowered]
    for key, value in names.items():
        if key in lowered:
            return value
    number = _number(text)
    return numbers.get(number)


def _version_value(text):
    raw = _bracketed(text).strip()
    match = re.fullmatch(r"(\d{1,2})\.(\d{2})", raw)
    if match:
        return "%04X%04X00000000" % (int(match.group(1)), int(match.group(2)))
    digits = re.sub(r"[^0-9A-Fa-f]", "", raw)
    return digits.upper().rjust(16, "0")[-16:] if digits else None


def _content_id(text):
    value = _bracketed(text).replace("\x00", "").strip()
    return value if re.fullmatch(r"[A-Za-z0-9_\-]{1,48}", value) else None


NORMALISERS = {
    "key_revision": lambda v: _hex_value(v, 4),
    "auth_id": lambda v: _id_value(v, 16, AUTH_ID_NAMES),
    "vendor_id": lambda v: _id_value(v, 8, VENDOR_ID_NAMES),
    "self_type": lambda v: _named_value(v, SELF_TYPES, SELF_TYPE_NUMBERS,
                                        priority=("npdrm",)),
    "app_type": lambda v: _named_value(v, APP_TYPES, APP_TYPE_NUMBERS),
    "licence_type": lambda v: _named_value(v, LICENCE_TYPES,
                                           LICENCE_TYPE_NUMBERS),
    "app_version": _version_value,
    "fw_version": _version_value,
    "content_id": _content_id,
    "cid_fn_hash": lambda v: re.sub(r"[^0-9A-Fa-f]", "", v).upper() or None,
}


def parse_header(text):
    return read_header(text)[0]


def read_header(text):
    found = {}
    section = ""
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("[*]"):
            section = line[3:].strip().rstrip(":").lower()
            continue
        lowered = line.lower()
        for name, (sections, labels) in HEADER_FIELDS.items():
            if name in found:
                continue
            if sections and not any(part in section for part in sections):
                continue
            for label in labels:
                if not lowered.startswith(label):
                    continue
                value = line[len(label):].lstrip(" :\t")
                if value:
                    found[name] = value
                break
    info = {}
    unreadable = {}
    for name, value in found.items():
        normalised = NORMALISERS[name](value)
        if normalised:
            info[name] = normalised
        else:
            unreadable[name] = value.strip()
    return info, unreadable


def reached_app_info(text):
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("[*]"):
            continue
        section = line[3:].strip().rstrip(":").lower()
        if any(part in section for part in APP_SECTIONS):
            return True
    return False


def title_id_from(content_id):
    match = re.search(r"-([A-Za-z]{4}\d{5})_", content_id or "")
    return match.group(1) if match else ""


SigningProfile = namedtuple(
    "SigningProfile", "compressed skip_sections use_template carry_ids")
