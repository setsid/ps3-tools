import re
import uuid

CONSOLES_KEY = "consoles"
CURRENT_KEY = "current_console"

HOST_KEY = "host"

DEFAULT_NAME = "My PS3"

MAX_NAME = 40


def _profiles(settings):
    stored = (settings or {}).get(CONSOLES_KEY)
    return stored if isinstance(stored, dict) else {}


def _clean_name(name):
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    return text[:MAX_NAME]


def all_profiles(settings):
    out = {}
    for key, value in _profiles(settings).items():
        if not isinstance(value, dict):
            continue
        out[str(key)] = {
            "name": _clean_name(value.get("name")) or DEFAULT_NAME,
            "host": str(value.get("host") or "").strip(),
            "named": bool(value.get("named")),
        }
    return out


def current_id(settings):
    chosen = str((settings or {}).get(CURRENT_KEY) or "")
    return chosen if chosen in _profiles(settings) else ""


def current(settings):
    return all_profiles(settings).get(current_id(settings))


def ensure(settings, host="", name=""):
    if settings is None:
        return ""
    host = str(host or settings.get(HOST_KEY) or "").strip()
    existing = current_id(settings)
    if existing:
        if host:
            settings[CONSOLES_KEY][existing]["host"] = host
            settings[HOST_KEY] = host
        return existing
    for key, profile in all_profiles(settings).items():
        if host and profile["host"] == host:
            settings[CURRENT_KEY] = key
            return key
    return add(settings, host=host, name=name)


def named_id(settings, host):
    key = for_host(settings, host)
    if key and all_profiles(settings)[key]["named"]:
        return key
    return ""


def adopt_legacy(settings):
    if settings is None or all_profiles(settings):
        return ""
    host = str(settings.get(HOST_KEY) or "").strip()
    if not host:
        return ""
    legacy = settings.get("updates_seen")
    if not isinstance(legacy, dict) or host not in legacy:
        return ""
    return add(settings, host=host)


def is_saved(settings, host):
    key = for_host(settings, host)
    return bool(key) and bool(all_profiles(settings)[key]["named"])


def for_host(settings, host):
    host = str(host or "").strip()
    if not host:
        return ""
    for key, profile in all_profiles(settings).items():
        if profile["host"] == host:
            return key
    return ""


def add(settings, host="", name=""):
    if settings is None:
        return ""
    profiles = dict(_profiles(settings))
    key = uuid.uuid4().hex[:12]
    profiles[key] = {"name": _clean_name(name) or _next_name(settings),
                     "host": str(host or "").strip(),
                     "named": bool(_clean_name(name))}
    settings[CONSOLES_KEY] = profiles
    settings[CURRENT_KEY] = key
    if host:
        settings[HOST_KEY] = str(host).strip()
    return key


def _next_name(settings):
    taken = {profile["name"] for profile in all_profiles(settings).values()}
    if DEFAULT_NAME not in taken:
        return DEFAULT_NAME
    index = 2
    while f"{DEFAULT_NAME} {index}" in taken:
        index += 1
    return f"{DEFAULT_NAME} {index}"


def rename(settings, key, name):
    profiles = _profiles(settings)
    if key not in profiles:
        return ""
    cleaned = _clean_name(name) or _next_name(settings)
    profiles[key]["name"] = cleaned
    profiles[key]["named"] = True
    return cleaned


def select(settings, key):
    if key not in _profiles(settings):
        return ""
    settings[CURRENT_KEY] = key
    host = str(_profiles(settings)[key].get("host") or "").strip()
    settings[HOST_KEY] = host
    return host


def set_host(settings, key, host):
    profiles = _profiles(settings)
    if key not in profiles:
        return ""
    host = str(host or "").strip()
    profiles[key]["host"] = host
    if key == current_id(settings):
        settings[HOST_KEY] = host
    return host


def forget(settings, key):
    profiles = dict(_profiles(settings))
    if key not in profiles:
        return False
    del profiles[key]
    settings[CONSOLES_KEY] = profiles
    state = (settings or {}).get(STATE_KEY)
    if isinstance(state, dict):
        state.pop(key, None)
    if current_id(settings) == key:
        settings[CURRENT_KEY] = next(iter(profiles), "")
        settings[HOST_KEY] = (profiles.get(settings[CURRENT_KEY], {})
                              .get("host", "") if profiles else "")
    return True


STATE_KEY = "console_state"


def state(settings, key=None):
    if settings is None:
        return {}
    key = key or current_id(settings)
    if not key:
        return {}
    store = settings.get(STATE_KEY)
    if not isinstance(store, dict):
        store = {}
        settings[STATE_KEY] = store
    entry = store.get(key)
    if not isinstance(entry, dict):
        entry = {}
        store[key] = entry
    return entry
