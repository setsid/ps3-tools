import re


PS3_REGIONS = {
    "E": ("Europe", "PAL"),
    "U": ("North America", "NTSC-U"),
    "J": ("Japan", "NTSC-J"),
    "H": ("Asia", "NTSC-J"),
    "A": ("Asia", "NTSC-J"),
    "K": ("Korea", "NTSC-K"),
    "C": ("China", "NTSC-J"),
    "I": ("Internal or press", "unknown"),
}

PS2_REGIONS = {
    "E": ("Europe", "PAL"),
    "U": ("North America", "NTSC-U"),
    "P": ("Japan", "NTSC-J"),
    "J": ("Japan", "NTSC-J"),
    "K": ("Korea", "NTSC-K"),
    "A": ("Asia", "NTSC-J"),
    "I": ("Internal or press", "unknown"),
}

PS3_CATEGORIES = {
    "A": "retail game, Sony published",
    "B": "retail game, third party published",
    "C": "retail game",
    "D": "demo or trial",
    "E": "add-on content",
    "F": "PSOne or PS2 Classic",
    "G": "PSP or minis title",
    "H": "add-on content",
    "I": "internal or test",
    "J": "PSOne Classic",
    "K": "add-on content",
    "M": "video or non-game",
    "S": "retail disc",
    "W": "theme or non-game",
    "X": "promotional",
    "Z": "not for resale",
}

PATTERNS = (
    ("PS3 disc", re.compile(r"\bB[CL][EUJAHKCI][SM]\d{5}\b"), PS3_REGIONS),
    ("PS3 digital", re.compile(r"\bNP[EUJAHKCI][A-Z]\d{5}\b"), PS3_REGIONS),
    ("PSP", re.compile(r"\bU[CL][EUJAHKCI][SMB]\d{5}\b"), PS3_REGIONS),
    ("PS2 or PSOne", re.compile(r"\bS[CL][EUPJKAI][SMD]\d{5}\b"), PS2_REGIONS),
)

_DASHED = re.compile(r"\b([A-Z]{4})[-_](\d{5})\b")


def find_title_id(name):
    if not name:
        return None
    upper = _DASHED.sub(r"\1\2", name.upper())
    best = None
    for _kind, pattern, _regions in PATTERNS:
        match = pattern.search(upper)
        if match and (best is None or match.start() < best[0]):
            best = (match.start(), match.group(0))
    return best[1] if best else None


def describe_title_id(title_id):
    out = {
        "title_id": title_id,
        "platform": None,
        "region": None,
        "video_standard": None,
        "media": None,
        "category": None,
        "category_letter": None,
        "publisher_class": None,
    }
    if not title_id:
        return out
    code = title_id.upper()
    for kind, pattern, regions in PATTERNS:
        if not pattern.fullmatch(code):
            continue
        out["platform"] = kind
        region, standard = regions.get(code[2], (None, None))
        out["region"] = region
        out["video_standard"] = standard
        out["category_letter"] = code[3]
        if kind == "PS3 digital":
            out["media"] = "download"
            out["category"] = PS3_CATEGORIES.get(code[3])
        elif kind == "PS3 disc":
            out["media"] = "Blu-ray disc"
            out["category"] = "retail game"
            out["publisher_class"] = ("Sony published" if code[1] == "C"
                                      else "third party published")
        elif kind == "PSP":
            out["media"] = "UMD or download"
            out["publisher_class"] = ("Sony published" if code[1] == "C"
                                      else "third party published")
        elif kind == "PS2 or PSOne":
            out["media"] = "disc"
            out["category"] = "demo" if code[3] == "D" else "retail game"
            out["publisher_class"] = ("Sony published" if code[1] == "C"
                                      else "third party published")
        break
    return out


def describe_name(name):
    return describe_title_id(find_title_id(name))


MODEL_REGIONS = {
    "0": "Japan",
    "1": "USA and Canada",
    "2": "Australia and New Zealand",
    "3": "United Kingdom and Ireland",
    "4": "Europe, Middle East and Africa",
    "5": "South Korea",
    "6": "Hong Kong and Singapore",
    "7": "Taiwan",
    "8": "Russia",
    "9": "China",
}

MODEL_CAPACITY = {
    "A": "20 GB or 120 GB as shipped",
    "B": "60 GB or 250 GB as shipped",
    "C": "80 GB or 320 GB as shipped",
    "D": "40 GB or 500 GB as shipped",
    "E": "160 GB as shipped",
    "F": "12 GB flash as shipped",
    "G": "500 GB as shipped",
}

MODEL = re.compile(r"\bCECH[-\s]?([A-Z]?\d{2,4})([A-Z])?\b")


def describe_model(text):
    out = {
        "model": None,
        "generation": None,
        "sales_region": None,
        "shipped_capacity": None,
        "ps2_compatibility": None,
    }
    if not text:
        return out
    match = MODEL.search(text.upper())
    if not match:
        return out
    digits, suffix = match.group(1), match.group(2) or ""
    out["model"] = f"CECH-{digits}{suffix}"
    if digits[0].isalpha():
        out["model"] = f"CECH{digits}{suffix}"
        out["generation"] = "original (fat)"
        letter = digits[0]
        if letter in "AB":
            out["ps2_compatibility"] = "full, PS2 hardware fitted"
        elif letter in "CE":
            out["ps2_compatibility"] = "partial, software emulation"
        else:
            out["ps2_compatibility"] = "none"
        return out
    series = int(digits[:2]) if len(digits) >= 2 else 0
    if series < 20:
        out["generation"] = "original (fat)"
        out["ps2_compatibility"] = "none"
    elif series < 40:
        out["generation"] = "slim"
        out["ps2_compatibility"] = "none"
    else:
        out["generation"] = "super slim"
        out["ps2_compatibility"] = "none"
    if len(digits) >= 4:
        out["sales_region"] = MODEL_REGIONS.get(digits[3])
    if suffix:
        out["shipped_capacity"] = MODEL_CAPACITY.get(suffix)
    return out


def tally_regions(names):
    counts = {}
    unknown = 0
    for name in names:
        info = describe_name(name)
        if info["region"]:
            counts[info["region"]] = counts.get(info["region"], 0) + 1
        else:
            unknown += 1
    return counts, unknown
