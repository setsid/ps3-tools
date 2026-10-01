import hashlib
import json
import os
import re
import time
import urllib.request

from ps3diag import config

from . import APP_NAME, PROJECT_URL, VERSION


REPOSITORY = "setsid/ps3-tools"

RELEASES_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"

USER_AGENT = f"{APP_NAME.replace(' ', '')}/{VERSION} (+{PROJECT_URL})"

TIMEOUT = 8.0

CACHE_SECONDS = 24 * 60 * 60

EMPTY_CACHE_SECONDS = 60 * 60

SETTING_ENABLED = "update_check_enabled"
SETTING_CACHE = "update_check_cache"

ENABLED_BY_DEFAULT = True

_CACHE_FIELDS = ("tag_name", "name", "body", "html_url", "assets")

_HASH = re.compile(r"\b([0-9a-fA-F]{64})\b")
_SEGMENT = re.compile(r"^\d+$")


def parse_version(text):
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if cleaned[:1] in ("v", "V"):
        cleaned = cleaned[1:]
    if not cleaned:
        return None
    parts = cleaned.split(".")
    if not all(_SEGMENT.match(part) for part in parts):
        return None
    return tuple(int(part) for part in parts)


def compare_versions(first, second):
    left = first if isinstance(first, tuple) else parse_version(first)
    right = second if isinstance(second, tuple) else parse_version(second)
    if left is None or right is None:
        raise ValueError("cannot compare an unreadable version")
    width = max(len(left), len(right))
    left = left + (0,) * (width - len(left))
    right = right + (0,) * (width - len(right))
    if left < right:
        return -1
    return 1 if left > right else 0


def is_newer(candidate, current=VERSION):
    try:
        return compare_versions(candidate, current) > 0
    except ValueError:
        return False


class Release:
    def __init__(self, payload):
        self.tag = (payload.get("tag_name") or "").strip()
        self.version = parse_version(self.tag)
        self.name = (payload.get("name") or "").strip() or self.tag
        self.notes = (payload.get("body") or "").strip()
        self.page_url = (payload.get("html_url") or "").strip()
        self.asset_name = ""
        self.asset_url = ""
        self.asset_size = 0
        assets = payload.get("assets")
        if isinstance(assets, list):
            for asset in assets:
                if not isinstance(asset, dict):
                    continue
                name = (asset.get("name") or "").strip()
                url = (asset.get("browser_download_url") or "").strip()
                if name.lower().endswith(".exe") and url:
                    self.asset_name, self.asset_url = name, url
                    self.asset_size = asset.get("size") or 0
                    break
        self.sha256 = sha256_from_notes(self.notes, self.asset_name)

    @property
    def verifiable(self):
        return bool(self.sha256)

    def summary(self):
        return f"Version {self.tag.lstrip('vV')} is available"


def sha256_from_notes(notes, asset_name=""):
    if not isinstance(notes, str) or not notes:
        return ""
    found = []
    for line in notes.splitlines():
        for match in _HASH.finditer(line):
            found.append((line, match.group(1).lower()))
    if not found:
        return ""
    if len(found) == 1:
        return found[0][1]
    if asset_name:
        named = [digest for line, digest in found if asset_name.lower()
                 in line.lower()]
        if len(named) == 1:
            return named[0]
    return ""


def urllib_fetcher(url, timeout=TIMEOUT):
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_release(fetcher=None, url=None):
    fetcher = urllib_fetcher if fetcher is None else fetcher
    try:
        raw = fetcher(RELEASES_URL if url is None else url, timeout=TIMEOUT)
    except Exception:
        return None
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        payload = json.loads(raw)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if not (payload.get("tag_name") or "").strip():
        return None
    return payload


def enabled(settings):
    value = (settings or {}).get(SETTING_ENABLED, ENABLED_BY_DEFAULT)
    return bool(value) if isinstance(value, bool) else ENABLED_BY_DEFAULT


def set_enabled(settings, value):
    settings[SETTING_ENABLED] = bool(value)


def _cache(settings):
    stored = (settings or {}).get(SETTING_CACHE)
    return stored if isinstance(stored, dict) else {}


def _cache_fresh(settings, now):
    stored = _cache(settings)
    if "checked" not in stored:
        return False
    window = (CACHE_SECONDS if _cache_still_useful(stored)
              else EMPTY_CACHE_SECONDS)
    try:
        checked = float(stored["checked"])
    except (TypeError, ValueError):
        return False
    return 0 <= (now - checked) < window


def _cache_still_useful(stored):
    release = stored.get("release")
    if not isinstance(release, dict):
        return False
    return is_newer(Release(release).tag)


def _store(settings, payload, now):
    trimmed = None
    if isinstance(payload, dict):
        trimmed = {key: payload[key] for key in _CACHE_FIELDS
                   if key in payload}
    settings[SETTING_CACHE] = {"checked": now, "release": trimmed}


def check(settings, fetcher=None, now=None, force=False,
          whatever_the_setting=False):
    if settings is None:
        settings = {}
    if not enabled(settings) and not whatever_the_setting:
        return None
    now = time.time() if now is None else now

    if not force and _cache_fresh(settings, now):
        cached = _cache(settings).get("release")
        payload = cached if isinstance(cached, dict) else None
    else:
        payload = fetch_release(fetcher=fetcher)
        _store(settings, payload, now)

    if payload is None:
        return None
    release = Release(payload)
    if not is_newer(release.tag):
        return None
    return release


def clear_cache(settings):
    if settings is not None:
        settings.pop(SETTING_CACHE, None)


class Download:
    def __init__(self, path="", verified=None, detail="", ok=False,
                 digest=""):
        self.path = path
        self.verified = verified
        self.detail = detail
        self.ok = ok
        self.digest = digest

    @property
    def folder(self):
        return os.path.dirname(self.path) if self.path else ""


def download_fetcher(url, timeout=TIMEOUT):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def target_folder():
    return config.desktop_dir()


MAX_NAME_ATTEMPTS = 50


def free_path(folder, name, version=""):
    stem, extension = os.path.splitext(name)
    version = (version or "").strip().lstrip("vV")
    if version and version not in stem:
        stem = f"{stem}-{version}"
    candidate = os.path.join(folder, stem + extension)
    if not os.path.exists(candidate):
        return candidate
    for index in range(2, MAX_NAME_ATTEMPTS + 2):
        candidate = os.path.join(folder, f"{stem} ({index}){extension}")
        if not os.path.exists(candidate):
            return candidate
    return os.path.join(folder, stem + extension)


def download(release, fetcher=None, folder=None, timeout=TIMEOUT):
    if release is None or not release.asset_url:
        return Download(detail="This release has no download attached to it. "
                               "Open the release page and fetch it by hand.")
    fetcher = download_fetcher if fetcher is None else fetcher
    folder = target_folder() if folder is None else folder
    try:
        data = fetcher(release.asset_url, timeout=timeout)
    except Exception:
        return Download(detail="The download did not finish. Check the "
                               "connection and try again, or fetch it from "
                               "the release page in your browser.")
    if not isinstance(data, (bytes, bytearray)):
        return Download(detail="The download did not arrive as a file.")
    data = bytes(data)
    digest = digest_bytes(data)

    if release.sha256 and digest != release.sha256:
        return Download(
            verified=False, digest=digest,
            detail="The downloaded file does not match the checksum published "
                   "with the release, so it has not been kept. Do not run any "
                   "copy of it. Try again, and if it fails a second time say "
                   "so before running anything.")

    try:
        os.makedirs(folder, exist_ok=True)
        path = free_path(folder,
                         os.path.basename(release.asset_name)
                         or "ps3-tools-update.exe",
                         release.tag)
        with open(path, "wb") as handle:
            handle.write(data)
    except OSError:
        return Download(detail="The file could not be saved to your Desktop. "
                               "It may be full or write protected.")
    name = os.path.basename(path)

    if release.sha256:
        return Download(
            path=path, verified=True, ok=True, digest=digest,
            detail=f"Saved to your Desktop as {name}, and it matches the "
                   f"checksum published with the release. Close this program "
                   f"and run the new file.")
    return Download(
        path=path, verified=None, ok=True, digest=digest,
        detail=f"Saved to your Desktop as {name}. The release notes did not "
               f"publish a checksum, so this file has not been verified. "
               f"Its sha256 is {digest}.")
