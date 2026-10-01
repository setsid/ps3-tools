import hashlib
import re

SALT = "ps3-diag/1"

_HEX = "[0-9A-Fa-f]"

RULES = (
    ("IDPS", re.compile(r"(?i)\bIDPS\b[\s:=]*(?:<[^>]*>[\s:=]*)*((?:0x)?"
                        + _HEX + r"{32})")),
    ("PSID", re.compile(r"(?i)\bPSID\b[\s:=]*(?:<[^>]*>[\s:=]*)*((?:0x)?"
                        + _HEX + r"{32})")),
    ("IDPS", re.compile(r"\b(0000000100" + _HEX + r"{22})\b")),
    ("ACCOUNT", re.compile(r"(?i)\b(?:account[\s_-]?id|accountid|np[\s_-]?"
                           r"account)\b[\s:=]*(?:<[^>]*>[\s:=]*)*(" + _HEX
                           + r"{16})")),
    ("MAC", re.compile(r"\b((?:" + _HEX + r"{2}[:-]){5}" + _HEX + r"{2})\b")),
    ("MAC", re.compile(r"(?i)\bMAC(?:\s*address)?\b[\s:=]*(?:<[^>]*>[\s:=]*)*"
                       r"(" + _HEX + r"{12})\b")),
    ("EMAIL", re.compile(r"\b([\w.+-]+@[\w-]+\.[\w.-]*\w)\b")),
    ("ONLINE-ID", re.compile(r"(?i)\b(?:online[\s_-]?id|psn[\s_-]?id|np[\s_-]?"
                             r"id|sign[\s_-]?in[\s_-]?id|user(?:name)?)\b"
                             r"[\s:=]*(?:<[^>]*>[\s:=]*)*([A-Za-z0-9_-]{3,32})")),
    ("CONSOLE-NAME", re.compile(r"(?i)\b(?:console[\s_-]?(?:name|nick)|"
                                r"nickname)\b[\s:=]*(?:<[^>]*>[\s:=]*)*"
                                r"([^\r\n<]{1,48})")),
)

NOT_IDENTIFIERS = {"none", "null", "n/a", "na", "unknown", "unset", "default",
                   "not set", "-", "--", "empty", "root", "anonymous", "user",
                   "admin", "guest", "ps3", "webman", "disabled", "enabled"}


def placeholder(kind, value):
    normalised = value.strip().lower().removeprefix("0x")
    if kind == "MAC":
        normalised = normalised.replace(":", "").replace("-", "")
    digest = hashlib.sha256(
        f"{SALT}:{kind}:{normalised}".encode("utf-8")).hexdigest()
    return f"[{kind}-{digest[:8]}]"


def redact(text, include_identifiers=False):
    if not text:
        return text, {}
    findings = {}
    result = text
    for kind, pattern in RULES:
        def swap(match, kind=kind):
            value = match.group(1)
            if value.strip().lower() in NOT_IDENTIFIERS:
                return match.group(0)
            stand_in = placeholder(kind, value)
            findings[stand_in] = kind
            if include_identifiers:
                return match.group(0)
            start, end = match.span(1)
            return (match.group(0)[:start - match.start()] + stand_in
                    + match.group(0)[end - match.start():])
        result = pattern.sub(swap, result)
    return result, findings


def summarise(findings):
    counts = {}
    for kind in findings.values():
        counts[kind] = counts.get(kind, 0) + 1
    return counts
