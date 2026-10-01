import html as html_module
import re

from .regioncodes import find_title_id

SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3,
              "TB": 1024 ** 4, "PB": 1024 ** 5}

_TAG = re.compile(r"<[^>]+>")
_SCRIPT = re.compile(r"(?is)<(script|style)\b.*?</\1>")
_BREAK = re.compile(r"(?i)<\s*(br|/tr|/p|/div|/h[1-6]|/li)\s*/?>")


def html_to_text(body):
    if body is None:
        return ""
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    text = _SCRIPT.sub(" ", body)
    text = _BREAK.sub("\n", text)
    text = _TAG.sub(" ", text)
    text = html_module.unescape(text)
    text = text.replace(" ", " ").replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def human_size(count):
    if count is None:
        return ""
    value = float(count)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def parse_size(number, unit):
    try:
        return int(float(number) * SIZE_UNITS[unit.upper()])
    except (TypeError, ValueError, KeyError):
        return None


LIST_LINE = re.compile(
    r"^(?P<type>[-dlbcps])(?P<perms>[rwxstST-]{9})\S*\s+"
    r"(?:(?P<links>\d+)\s+)?"
    r"(?P<owner>\S+)\s+(?P<group>\S+)\s+"
    r"(?P<size>\d+)\s+"
    r"(?P<month>[A-Za-z]{3})\s+(?P<day>\d{1,2})\s+"
    r"(?P<stamp>\d{1,2}:\d{2}|\d{4})\s+"
    r"(?P<name>.+)$"
)

KINDS = {"-": "file", "d": "directory", "l": "link", "b": "block",
         "c": "char", "p": "pipe", "s": "socket"}


DOT_ENTRIES = (".", "..")


def real_entries(entries):
    return [entry for entry in entries
            if entry.get("name") not in DOT_ENTRIES]


def parse_ftp_list(text):
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    entries = []
    unparsed = []
    for raw in (text or "").splitlines():
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if re.match(r"(?i)^total\s+\d+$", line.strip()):
            continue
        match = LIST_LINE.match(line)
        if not match:
            unparsed.append(line)
            continue
        name = match.group("name")
        target = None
        if match.group("type") == "l" and " -> " in name:
            name, _, target = name.partition(" -> ")
        entries.append({
            "name": name,
            "kind": KINDS.get(match.group("type"), "other"),
            "size": int(match.group("size")),
            "permissions": match.group("type") + match.group("perms"),
            "owner": match.group("owner"),
            "group": match.group("group"),
            "modified": f"{match.group('month')} {match.group('day')} "
                        f"{match.group('stamp')}",
            "link_target": target,
        })
    return entries, unparsed


WEBMAN_VERSION = re.compile(r"(?i)webMAN(?:\s*MOD)?\s*v?\.?\s*"
                            r"(\d+\.\d+(?:\.\d+)?[a-z]?)")
FIRMWARE = re.compile(r"(?i)\b(\d\.\d{2})\s*(CEX|DEX|DECR)\b")
FIRMWARE_LOOSE = re.compile(r"(?i)firmware[:\s]*v?(\d\.\d{2})")
COBRA = re.compile(r"(?i)\bcobra\s*v?\.?\s*([\d.]+)")
CFW_NAMES = ("Evilnat", "Rebug", "Ferrox", "Habib", "Rogero", "Mamba",
             "Cobra", "HEN", "HFW", "Darknet", "Overflow", "Wutangrza")
SYSCALL = re.compile(r"(?i)syscall\s*(\d+)?\s*[:\s]*\b(enabled|disabled|"
                     r"open|closed|partial|blocked)\b")
UPTIME = re.compile(r"(?i)\buptime[:\s]*([0-9hmsd :]+)")
SYSTIME = re.compile(r"(?i)system\s*time[:\s]*([0-9]{4}-[0-9]{2}-[0-9]{2}"
                     r"[ T][0-9:]{5,8})")
HEN_VER = re.compile(r"(?i)\bHEN\s*v?\.?\s*([\d.]+)")


def parse_identity(text):
    out = {}
    match = WEBMAN_VERSION.search(text)
    if match:
        out["webman_version"] = match.group(1)
    match = FIRMWARE.search(text)
    if match:
        out["firmware"] = match.group(1)
        out["firmware_type"] = match.group(2).upper()
    else:
        match = FIRMWARE_LOOSE.search(text)
        if match:
            out["firmware"] = match.group(1)
    found = [name for name in CFW_NAMES
             if re.search(rf"(?i)\b{name}\b", text)]
    if found:
        out["cfw_markers"] = found
        builds = [name for name in found
                  if name.lower() not in ("cobra", "mamba", "hen", "hfw")]
        if builds:
            out["cfw_name"] = builds[0]
    match = COBRA.search(text)
    if match:
        out["cobra_version"] = match.group(1)
    match = HEN_VER.search(text)
    if match:
        out["hen_version"] = match.group(1)
    match = SYSCALL.search(text)
    if match:
        out["syscall_state"] = match.group(2).lower()
        if match.group(1):
            out["syscall_number"] = match.group(1)
    match = UPTIME.search(text)
    if match:
        out["uptime"] = match.group(1).strip()
    match = SYSTIME.search(text)
    if match:
        out["console_time"] = match.group(1).strip()
    return out


FW_LINE = re.compile(r"(?i)\b(\d\.\d{2}(?:\.\d+)?)(?![\w.])"
                     r"(?:\s+[A-Za-z][\w.-]*){0,2}?\s*"
                     r"\b(?:CEX|DEX|DECR|HFW)\b")
REGION_ON_LINE = re.compile(r"(?i)\b(CEX|DEX|DECR)\b")
HFW_ON_LINE = re.compile(r"(?i)\bHFW\b")
HEN_ON_LINE = re.compile(r"(?i)\b(?:PS3)?HEN\b\s*v?\.?\s*(\d+(?:\.\d+)*)?")
COBRA_ON_LINE = re.compile(r"(?i)\bcobra\b\s*v?\.?\s*(\d+(?:\.\d+)*)?")
MAMBA_ON_LINE = re.compile(r"(?i)\bmamba\b")
CFW_WORD = re.compile(r"(?i)\bCFW\b")
BUILD_NAMES = tuple(name for name in CFW_NAMES
                    if name.lower() not in ("cobra", "mamba", "hen", "hfw"))
BUILD_NAME = re.compile(r"(?i)\b(" + "|".join(BUILD_NAMES) + r")\b")


def _names_a_payload(line):
    return bool(BUILD_NAME.search(line) or HEN_ON_LINE.search(line)
                or COBRA_ON_LINE.search(line) or MAMBA_ON_LINE.search(line))


def _kind_from_line(line):
    if BUILD_NAME.search(line):
        return "cfw"
    if HEN_ON_LINE.search(line):
        return "hen"
    if (COBRA_ON_LINE.search(line) or MAMBA_ON_LINE.search(line)
            or CFW_WORD.search(line)):
        return "cfw"
    return ""


def _kind_from_page(text):
    if BUILD_NAME.search(text):
        return "cfw"
    if HEN_VER.search(text):
        return "hen"
    if COBRA.search(text):
        return "cfw"
    return ""


def _firmware_line(text):
    first_line, first_match = None, None
    lines = (text or "").splitlines()
    for line in lines:
        match = FW_LINE.search(line)
        if match is None:
            continue
        if _names_a_payload(line):
            return line, match
        if first_match is None:
            first_line, first_match = line, match
    if first_match is not None:
        return first_line, first_match
    for line in lines:
        match = FIRMWARE_LOOSE.search(line)
        if match:
            return line, match
    return None, None


def parse_firmware_line(text):
    facts = {"firmware_line": "", "firmware_version": "",
             "firmware_region": "", "firmware_kind": "",
             "cobra_version": "", "hen_version": ""}
    line, match = _firmware_line(text)
    if match is None:
        return facts
    facts["firmware_line"] = line
    facts["firmware_version"] = match.group(1)
    region = REGION_ON_LINE.search(line)
    if region:
        facts["firmware_region"] = region.group(1).upper()
    hen = HEN_ON_LINE.search(line)
    if hen and hen.group(1):
        facts["hen_version"] = hen.group(1)
    cobra = COBRA_ON_LINE.search(line)
    if cobra and cobra.group(1):
        facts["cobra_version"] = cobra.group(1)
    kind = _kind_from_line(line) or _kind_from_page(text)
    if not kind and facts["firmware_region"] and not HFW_ON_LINE.search(line):
        kind = "ofw"
    facts["firmware_kind"] = kind
    return facts


RUNNING_LABEL = re.compile(
    r"(?i)\b(?:game(?:\s*id)?|now\s+playing|playing|running|process|pid)"
    r"\b\s*[:=]")

TITLE_SHAPE = re.compile(r"(?i)\b[A-Z]{4}[-_]?\d{5}\b")


def title_is_loaded(text, title_id):
    wanted = (title_id or "").upper().replace("-", "").strip()
    if not TITLE_SHAPE.fullmatch(wanted):
        return False
    body = (text or "").upper().replace("-", "")
    return wanted in body


def parse_running_title(text):
    found = set()
    for line in (text or "").splitlines():
        label = RUNNING_LABEL.search(line)
        if label is None:
            continue
        for shape in TITLE_SHAPE.findall(line[label.end():]):
            title_id = find_title_id(shape)
            if title_id:
                found.add(title_id)
    return found.pop() if len(found) == 1 else ""


TEMP_C = r"([\d.]+)\s*(?:°|&deg;)?\s*C\b"
CPU_TEMP = re.compile(r"(?i)\bCPU\b[^0-9\n]{0,16}" + TEMP_C)
RSX_TEMP = re.compile(r"(?i)\bRSX\b[^0-9\n]{0,16}" + TEMP_C)
CPU_TEMP_F = re.compile(r"(?i)\bCPU\b[^\n]{0,24}?([\d.]+)\s*(?:°|&deg;)?\s*F\b")
RSX_TEMP_F = re.compile(r"(?i)\bRSX\b[^\n]{0,24}?([\d.]+)\s*(?:°|&deg;)?\s*F\b")
CLOCK = r"([\d.]+)\s*(MHz|GHz)"
CPU_CLOCK = re.compile(r"(?i)\bCPU\b(?:\s*clock)?[^0-9\n]{0,16}" + CLOCK)
RSX_CLOCK = re.compile(r"(?i)\bRSX\b(?:\s*clock)?[^0-9\n]{0,16}" + CLOCK)
MEM_CLOCK = re.compile(r"(?i)\bmem(?:ory)?\s*clock[^0-9\n]{0,16}" + CLOCK)
FAN_SPEED = re.compile(r"(?i)\bfan\b[^0-9\n]{0,24}(\d{1,3})\s*%")
FAN_MODE = re.compile(r"(?i)\bfan\b[^\n]{0,40}?\b(manual|auto(?:matic)?|"
                      r"syscon|dynamic|step|smooth)\b")


def _mhz(number, unit):
    try:
        value = float(number)
    except (TypeError, ValueError):
        return None
    return round(value * 1000) if unit.lower() == "ghz" else round(value)


def parse_cpursx(text):
    out = {}
    for key, pattern in (("cpu_temp_c", CPU_TEMP), ("rsx_temp_c", RSX_TEMP)):
        match = pattern.search(text)
        if match:
            out[key] = float(match.group(1))
    for key, pattern in (("cpu_temp_f", CPU_TEMP_F), ("rsx_temp_f", RSX_TEMP_F)):
        match = pattern.search(text)
        if match:
            out[key] = float(match.group(1))
    for key, pattern in (("cpu_clock_mhz", CPU_CLOCK),
                         ("rsx_clock_mhz", RSX_CLOCK),
                         ("memory_clock_mhz", MEM_CLOCK)):
        match = pattern.search(text)
        if match:
            value = _mhz(match.group(1), match.group(2))
            if value:
                out[key] = value
    match = FAN_SPEED.search(text)
    if match:
        out["fan_speed_percent"] = int(match.group(1))
    match = FAN_MODE.search(text)
    if match:
        out["fan_mode"] = match.group(1).lower()
    firmware = parse_firmware_line(text)
    for key, value in firmware.items():
        if value or key not in ("cobra_version", "hen_version"):
            out[key] = value
    return out


DEVICE = re.compile(r"(?i)\b(dev_(?:hdd\d|usb\d{3}|sd|ms|cf|bdvd|flash\d?|"
                    r"ntfs\d*|blind|usb\d{1,3}))\b")
SIZE_TOKEN = re.compile(r"([\d.]+)\s*(TB|GB|MB|KB|B)\b", re.IGNORECASE)


HDD_FREE = re.compile(
    r"(?i)\bHDD\b[^\n]{0,24}?([\d.,]+)\s*(TB|GB|MB|KB)\b[^\n]{0,12}?\bfree\b")


def parse_hdd_free(text):
    match = HDD_FREE.search(text or "")
    if not match:
        return None
    return parse_size(match.group(1).replace(",", ""), match.group(2))


def parse_storage(text):
    devices = {}
    for line in text.splitlines():
        match = DEVICE.search(line)
        if not match:
            continue
        name = match.group(1).lower()
        tail = line[match.end():]
        sizes = SIZE_TOKEN.findall(tail)
        entry = devices.setdefault(name, {"device": name})
        if sizes:
            free = parse_size(*sizes[0])
            if free is not None:
                entry["free_bytes"] = free
                entry["free"] = human_size(free)
            if len(sizes) > 1:
                total = parse_size(*sizes[1])
                if total is not None:
                    entry["total_bytes"] = total
                    entry["total"] = human_size(total)
                    if free is not None and total:
                        entry["used_bytes"] = max(0, total - free)
                        entry["used"] = human_size(entry["used_bytes"])
                        entry["used_percent"] = round(
                            (total - free) * 100.0 / total, 1)
        if re.search(r"(?i)no\s+disc|not\s+mounted|empty", tail):
            entry["note"] = "no disc or not mounted"
    return list(devices.values())


NETWORK_FIELDS = (
    ("ip_address", r"(?i)\bIP(?:\s*address)?\b[:\s]*((?:\d{1,3}\.){3}\d{1,3})"),
    ("subnet_mask", r"(?i)\b(?:subnet\s*mask|netmask)\b[:\s]*"
                    r"((?:\d{1,3}\.){3}\d{1,3})"),
    ("gateway", r"(?i)\b(?:default\s*)?gateway\b[:\s]*"
                r"((?:\d{1,3}\.){3}\d{1,3})"),
    ("dns_primary", r"(?i)\b(?:primary\s*dns|dns\s*1)\b[:\s]*"
                    r"((?:\d{1,3}\.){3}\d{1,3})"),
    ("dns_secondary", r"(?i)\b(?:secondary\s*dns|dns\s*2)\b[:\s]*"
                      r"((?:\d{1,3}\.){3}\d{1,3})"),
    ("mac_address", r"(?i)\bMAC(?:\s*address)?\b[:\s]*"
                    r"((?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2})"),
    ("connection", r"(?i)\bconnection\b[:\s]*([^\n]{1,60})"),
    ("mtu", r"(?i)\bMTU\b[:\s]*(\d{3,5})"),
    ("proxy", r"(?i)\bproxy\b[:\s]*([^\n]{1,40})"),
    ("link_speed", r"(?i)\b(\d{2,4}\s*Mbps[^\n)]{0,24})"),
)


def parse_network(text):
    out = {}
    for key, pattern in NETWORK_FIELDS:
        match = re.search(pattern, text)
        if match:
            out[key] = match.group(1).strip()
    return out


INPUT_TAG = re.compile(r"(?is)<input\b([^>]*)>")
SELECT_TAG = re.compile(r"(?is)<select\b([^>]*)>(.*?)</select>")
OPTION_TAG = re.compile(r"(?is)<option\b([^>]*)>(.*?)(?=<option|\Z)")
ATTR = re.compile(r"""(?i)(\w[\w-]*)\s*=\s*("([^"]*)"|'([^']*)'|([^\s>]+))""")


def _attrs(chunk):
    out = {}
    for match in ATTR.finditer(chunk):
        name = match.group(1).lower()
        out[name] = (match.group(3) if match.group(3) is not None
                     else match.group(4) if match.group(4) is not None
                     else match.group(5) or "")
    for flag in ("checked", "selected", "disabled"):
        if re.search(rf"(?i)\b{flag}\b(?!\s*=)", chunk):
            out[flag] = "true"
    return out


def parse_setup(body):
    settings = {}
    for match in INPUT_TAG.finditer(body or ""):
        attrs = _attrs(match.group(1))
        name = attrs.get("name")
        if not name:
            continue
        kind = (attrs.get("type") or "text").lower()
        if kind in ("submit", "button", "image", "reset", "password"):
            continue
        if kind in ("checkbox", "radio"):
            settings[name] = ("on" if attrs.get("checked") else "off")
        else:
            settings[name] = attrs.get("value", "")
    for match in SELECT_TAG.finditer(body or ""):
        name = _attrs(match.group(1)).get("name")
        if not name:
            continue
        chosen = None
        for option in OPTION_TAG.finditer(match.group(2)):
            attrs = _attrs(option.group(1))
            label = html_module.unescape(_TAG.sub("", option.group(2))).strip()
            if attrs.get("selected"):
                chosen = attrs.get("value", label)
        if chosen is not None:
            settings[name] = chosen
    return settings


def parse_boot_plugins(text):
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    plugins = []
    for number, raw in enumerate((text or "").splitlines(), start=1):
        line = raw.strip().lstrip("﻿")
        if not line:
            continue
        disabled = line.startswith("#") or line.startswith(";")
        path = line.lstrip("#; ").strip().strip('"')
        if not path:
            continue
        if disabled and not re.match(r"(?i)^[/\\]|^\w+:", path):
            continue
        plugins.append({
            "line": number,
            "path": path,
            "enabled": not disabled,
            "name": path.replace("\\", "/").rsplit("/", 1)[-1],
        })
    return plugins


def parse_version_txt(text):
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    out = {}
    for line in (text or "").splitlines():
        parts = line.strip().strip(":").split(":")
        if len(parts) >= 2 and parts[0]:
            out[parts[0].strip()] = parts[1].strip()
        elif len(parts) == 1 and parts[0]:
            out.setdefault("flags", []).append(parts[0].strip())
    return out


def recode_ftp_line(line):
    if not isinstance(line, str):
        return line
    raw = line.encode("latin-1", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


FTP_BANNER = re.compile(r"(?i)webMANftpd\s+v?([\d.]+[a-z]?)")
FTP_NTFS = re.compile(r"(?i)\[\s*NTFS\s*:\s*(\d+)\s*\]")


def parse_ftp_banner(text):
    out = {}
    if not text:
        return out
    out["ftp_banner"] = text.strip()
    match = FTP_BANNER.search(text)
    if match:
        out["ftpd_version"] = match.group(1)
    match = FTP_NTFS.search(text)
    if match:
        out["ntfs_mounts"] = int(match.group(1))
    return out


SIGNATURE_MARKERS = (
    (4, re.compile(r"(?i)webman")),
    (3, re.compile(r"(?i)cpursx\.ps3")),
    (2, re.compile(r"(?i)\.ps3[\"'?>]")),
    (2, re.compile(r"(?i)dev_hdd0")),
    (2, re.compile(r"(?i)\bPS3\b")),
    (1, re.compile(r"(?i)dev_usb\d")),
    (1, re.compile(r"(?i)\bsyscall")),
    (1, re.compile(r"(?i)wm_|wmtoolbar")),
)
SIGNATURE_THRESHOLD = 5


def webman_score(body):
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    score = 0
    markers = []
    for weight, pattern in SIGNATURE_MARKERS:
        match = pattern.search(body or "")
        if match:
            score += weight
            markers.append(match.group(0))
    return score, markers


def looks_like_webman(body):
    return webman_score(body)[0] >= SIGNATURE_THRESHOLD


IPV4 = re.compile(r"\b((?:\d{1,3}\.){3}\d{1,3})\b")
IPCONFIG_V4 = re.compile(r"(?i)IPv4 Address[^\n:]*:\s*((?:\d{1,3}\.){3}\d{1,3})")
IP_ADDR_V4 = re.compile(r"(?m)^\s*inet\s+((?:\d{1,3}\.){3}\d{1,3})/(\d{1,2})")


def parse_ipconfig(text):
    return [address for address in IPCONFIG_V4.findall(text or "")
            if not address.startswith("127.")]


def parse_ip_addr(text):
    return [address for address, _bits in IP_ADDR_V4.findall(text or "")
            if not address.startswith("127.")]


IPCONFIG_FIELD = re.compile(r"^\s+(?P<label>.+?)\s+:\s?(?P<value>.*)$")
IP_ROUTE_DEFAULT = re.compile(
    r"(?m)^\s*(?:default|0\.0\.0\.0/0)\b(?P<rest>[^\n]*)$")
IP_ROUTE_DEV = re.compile(r"\bdev\s+(\S+)")
IP_ROUTE_VIA = re.compile(r"\bvia\s+((?:\d{1,3}\.){3}\d{1,3})")
IP_ADDR_HEADER = re.compile(r"^\d+:\s*(?P<name>[^:@\s]+)")


def _first_ipv4(text):
    for candidate in IPV4.findall(text or ""):
        if all(int(part) < 256 for part in candidate.split(".")):
            return candidate
    return ""


def parse_ipconfig_adapters(text):
    adapters = []
    current = None
    label = ""
    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        if not raw[:1].isspace():
            current = {"name": raw.strip().rstrip(":").strip(),
                       "addresses": [], "gateway": ""}
            adapters.append(current)
            label = ""
            continue
        if current is None:
            current = {"name": "", "addresses": [], "gateway": ""}
            adapters.append(current)
        match = IPCONFIG_FIELD.match(raw)
        if match:
            label = match.group("label").strip(" .").lower()
            value = match.group("value")
        else:
            value = raw
        address = _first_ipv4(value)
        if not address or address.startswith("127."):
            continue
        if label.startswith("default gateway"):
            if not current["gateway"] and address != "0.0.0.0":
                current["gateway"] = address
        elif "ipv4 address" in label:
            if address not in current["addresses"]:
                current["addresses"].append(address)
    return [adapter for adapter in adapters
            if adapter["addresses"] or adapter["gateway"]]


def parse_ip_addr_devices(text):
    devices = []
    current = None
    for raw in (text or "").splitlines():
        header = (IP_ADDR_HEADER.match(raw.strip())
                  if raw[:1].isdigit() else None)
        if header:
            current = {"name": header.group("name"), "addresses": []}
            devices.append(current)
            continue
        found = IP_ADDR_V4.match(raw)
        if not found or current is None:
            continue
        address = found.group(1)
        if address.startswith("127.") or address in current["addresses"]:
            continue
        current["addresses"].append(address)
    return [device for device in devices if device["addresses"]]


def parse_ip_route_default(text):
    routes = []
    for match in IP_ROUTE_DEFAULT.finditer(text or ""):
        rest = match.group("rest")
        device = IP_ROUTE_DEV.search(rest)
        if not device:
            continue
        via = IP_ROUTE_VIA.search(rest)
        routes.append({"device": device.group(1),
                       "gateway": via.group(1) if via else ""})
    return routes
