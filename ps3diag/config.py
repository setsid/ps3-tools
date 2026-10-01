import json
import os
import shutil
import sys

from . import APP_NAME

FILENAME = f"{APP_NAME}.json"

USER_FOLDER = "ps3-tools"

DEFAULTS = {
    "ip": "",
    "theme": "system",
    "window_geometry": "",
    "last_screen": "",
    "include_identifiers": False,
    "categories": {},
    "http_timeout": 20.0,
    "ftp_timeout": 30.0,
    "run_timeout": 900.0,
    "output_dir": "",
}


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def bundle_dir():
    return getattr(sys, "_MEIPASS", app_dir())


def user_dir():
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = (os.environ.get("XDG_CONFIG_HOME")
                or os.path.join(os.path.expanduser("~"), ".config"))
    return os.path.join(base, USER_FOLDER)


def settings_path(filename=None):
    return os.path.join(user_dir(), filename or FILENAME)


def legacy_path(filename=None):
    return os.path.join(app_dir(), filename or FILENAME)


def migrate(filename=None):
    target = settings_path(filename)
    source = legacy_path(filename)
    if os.path.abspath(source) == os.path.abspath(target):
        return None
    if not os.path.isfile(source) or os.path.exists(target):
        return None
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.move(source, target)
        return target
    except OSError:
        return None


def candidate_paths(filename=None):
    return [settings_path(filename), legacy_path(filename)]


def desktop_dir():
    home = os.path.expanduser("~")
    for name in ("Desktop", "desktop"):
        candidate = os.path.join(home, name)
        if os.path.isdir(candidate):
            return candidate
    if sys.platform == "win32":
        profile = os.environ.get("USERPROFILE")
        if profile and os.path.isdir(os.path.join(profile, "Desktop")):
            return os.path.join(profile, "Desktop")
    return home


def load():
    migrate()
    settings = dict(DEFAULTS)
    for path in candidate_paths():
        try:
            with open(path, encoding="utf-8") as handle:
                stored = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(stored, dict):
            for key, value in stored.items():
                if key in DEFAULTS:
                    settings[key] = value
            settings["_path"] = path
            break
    return settings


def save(settings):
    payload = {key: value for key, value in settings.items()
               if key in DEFAULTS}
    for path in candidate_paths():
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
            return path
        except OSError:
            continue
    return None
