import contextlib
import datetime
import ftplib
import hashlib
import os
import re
import ssl
import time
import urllib.error
import urllib.request
import threading
import xml.etree.ElementTree as ElementTree
from concurrent import futures
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ps3diag import collectors, config, isoid, parsers, regioncodes
from ps3diag.parsers import human_size

try:
    from ps3diag import isoreader
except ImportError:                                         # pragma: no cover
    isoreader = None

from . import detect, inventory, profiles, titles
from .consoleactions import ActionFailed, PACKAGE_NAME, PACKAGES_PATH
from .update import USER_AGENT, compare_versions


MANIFEST_HOST = "a0.ww.np.dl.playstation.net"

MANIFEST_URL = "https://{host}/tpl/np/{title_id}/{title_id}-ver.xml"

TITLE_ID = inventory.TITLE_ID

PACKAGE_HOSTS = (".playstation.net", ".playstation.com", ".sony.net",
                 ".sonyentertainmentnetwork.com")

MANIFEST_TIMEOUT = 15.0

DOWNLOAD_TIMEOUT = 60.0

BLOCK = 262144

PACKAGES_DIR = PACKAGES_PATH

SPACE_MARGIN = 256 * 1024 * 1024

TLS_MESSAGE = (
    "The connection to {host} could not be confirmed as Sony's.\n\n"
    "Nothing has been downloaded. This program checks that the update list "
    "really came from Sony before it trusts anything in it, because the "
    "checksum it uses to verify the downloaded file comes from that same "
    "list. It will not skip that check.\n\n"
    "The console can still fetch the update itself in the usual way. Start "
    "the game with the console online and let it download. That is slower "
    "than this tool and it works.")

CERT_WRONG_MESSAGE = (
    "The certificate shipped with this program is not the one it expects, so "
    "it has not tried to reach Sony.\n\n"
    "Nothing has been downloaded. If you built this yourself, the file in "
    "certs is not the right root. If you did not, do not use this copy.")

CERT_MISSING_MESSAGE = (
    "This copy of the program is missing the certificate it needs to confirm "
    "it is talking to Sony, so it has not tried.\n\n"
    "That is a fault in this build. Nothing is wrong with your computer or "
    "your connection, and nothing has been downloaded. The console can still "
    "fetch updates itself in the usual way.")


class UpdateError(Exception):
    pass


class ManifestUnreadable(UpdateError):
    pass


class TitleNotListed(UpdateError):
    pass


class CertificateMissing(UpdateError):
    pass


class TlsNotTrusted(UpdateError):
    pass


class DownloadFailed(UpdateError):
    pass


class VerificationFailed(UpdateError):
    pass


class NotEnoughSpace(UpdateError):
    pass


class UploadFailed(UpdateError):
    pass


@dataclass
class Package:
    version: str = ""
    size: int = 0
    sha1sum: str = ""
    url: str = ""
    system_version: str = None

    @property
    def usable(self):
        return bool(self.url) and self.size > 0 and len(self.sha1sum) == 40


@dataclass
class Manifest:
    title_id: str = ""
    name: str = ""
    packages: list = field(default_factory=list)
    empty: bool = False

    @property
    def latest(self):
        best = None
        for package in self.packages:
            if not package.usable:
                continue
            if best is None or _newer(package.version, best.version):
                best = package
        return best


def _newer(candidate, current):
    try:
        return compare_versions(candidate, current) > 0
    except ValueError:
        return False


def manifest_url(title_id):
    cleaned = (title_id or "").strip().upper()
    if not TITLE_ID.match(cleaned):
        raise ValueError(f"not a title ID: {title_id!r}")
    return MANIFEST_URL.format(host=MANIFEST_HOST, title_id=cleaned)


CERT_NAME = "scei-dnas-root-05.pem"
CERT_FOLDER = "certs"

CERT_SHA256 = ("51d5a7833f67f1d1c6212f75997e4b83"
               "dada0f7910ba4b5a3fa4e9b7b9bc827c")


def certificate_fingerprint(path):
    with open(path, "r", encoding="ascii", errors="replace") as handle:
        pem = handle.read()
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def certificate_is_expected(path):
    try:
        return certificate_fingerprint(path) == CERT_SHA256
    except Exception:                                       # noqa: BLE001
        return False


def certificate_path():
    for base in (config.bundle_dir(), config.app_dir()):
        candidate = os.path.join(base, CERT_FOLDER, CERT_NAME)
        if os.path.isfile(candidate):
            return candidate
    return ""


def ssl_context():
    path = certificate_path()
    if not path:
        raise CertificateMissing(CERT_MISSING_MESSAGE)
    if not certificate_is_expected(path):
        raise CertificateMissing(CERT_WRONG_MESSAGE)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cafile=path)
    context.set_ciphers("ALL:@SECLEVEL=0")
    return context


def urllib_fetcher(url, timeout=MANIFEST_TIMEOUT):
    request = urllib.request.Request(url, method="GET", headers={
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Connection": "close",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout,
                                    context=ssl_context()) as response:
            return response.read()
    except CertificateMissing:
        raise
    except urllib.error.URLError as exc:
        if _is_certificate_failure(exc):
            raise TlsNotTrusted(
                TLS_MESSAGE.format(host=MANIFEST_HOST)) from exc
        raise
    except ssl.SSLError as exc:
        if _is_certificate_failure(exc):
            raise TlsNotTrusted(
                TLS_MESSAGE.format(host=MANIFEST_HOST)) from exc
        raise


def urllib_stream(url, timeout=DOWNLOAD_TIMEOUT):
    request = urllib.request.Request(url, method="GET", headers={
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
    })
    return urllib.request.urlopen(request, timeout=timeout,
                                  context=ssl_context())


def _is_certificate_failure(exc):
    seen = 0
    while exc is not None and seen < 5:
        if isinstance(exc, ssl.SSLCertVerificationError):
            return True
        if isinstance(exc, ssl.SSLError) and "CERTIFICATE_VERIFY_FAILED" in \
                str(getattr(exc, "reason", "") or exc):
            return True
        text = str(getattr(exc, "reason", "") or "")
        if "CERTIFICATE_VERIFY_FAILED" in text or \
                "certificate verify failed" in text.lower():
            return True
        exc = getattr(exc, "reason", None)
        if isinstance(exc, str):
            return False
        seen += 1
    return False


def fetch_manifest(title_id, fetcher=None, timeout=MANIFEST_TIMEOUT):
    url = manifest_url(title_id)
    fetcher = urllib_fetcher if fetcher is None else fetcher
    try:
        raw = fetcher(url, timeout=timeout)
    except TlsNotTrusted:
        raise
    except Exception as exc:                                # noqa: BLE001
        if _is_certificate_failure(exc):
            raise TlsNotTrusted(
                TLS_MESSAGE.format(host=MANIFEST_HOST)) from exc
        if getattr(exc, "code", None) == 404:
            raise TitleNotListed(
                f"Sony's update list has no entry for {title_id}.") from exc
        raise ManifestUnreadable(
            f"Sony's update list for {title_id} could not be fetched. Check "
            f"this computer is connected to the internet, then try again. "
            f"({exc.__class__.__name__})") from exc
    return parse_manifest(raw, title_id)


def parse_manifest(raw, title_id=""):
    title_id = (title_id or "").strip().upper()
    if raw is None:
        raise ManifestUnreadable(
            f"Sony's update list for {title_id} could not be read.")
    if isinstance(raw, str):
        raw = raw.encode("utf-8", "replace")
    if not raw.strip():
        return Manifest(title_id=title_id, empty=True)
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise ManifestUnreadable(
            f"Sony's update list for {title_id} was not in a format this "
            f"program understands, so no update can be offered for this game. "
            f"This usually means something on this network answered "
            f"instead of Sony. ({exc})") from exc

    if root.tag != "titlepatch":
        raise ManifestUnreadable(
            f"Something other than Sony answered when this program asked for "
            f"{title_id}'s update list, so no update can be offered for this "
            f"game. If this computer is on a network that asks you to sign in "
            f"through your browser, sign in and try again.")

    manifest = Manifest(
        title_id=title_id or (root.get("titleid") or "").upper())
    for element in root.iter("package"):
        package = Package(
            version=(element.get("version") or "").strip(),
            size=_whole_number(element.get("size")),
            sha1sum=_sha1_text(element.get("sha1sum")),
            url=(element.get("url") or "").strip(),
            system_version=((element.get("ps3_system_ver") or "").strip()
                            or None),
        )
        manifest.packages.append(package)
    for element in root.iter("TITLE"):
        text = (element.text or "").strip()
        if text:
            manifest.name = text
    if not manifest.packages and not manifest.name:
        manifest.empty = True
    return manifest


def _whole_number(text):
    try:
        return max(0, int(str(text).strip()))
    except (TypeError, ValueError):
        return 0


def _sha1_text(text):
    cleaned = (text or "").strip().lower()
    return cleaned if re.fullmatch(r"[0-9a-f]{40}", cleaned) else ""


HOMEBREW_TITLES = {
    "BLES80608": "multiMAN",
}

INVENTORY_DEVICES = inventory.DEVICES
INVENTORY_FOLDERS = inventory.GAME_FOLDERS

ISO_SUFFIXES = getattr(isoreader, "ISO_SUFFIXES", (".iso",))

UPDATABLE_PLATFORMS = ("PS3 disc", "PS3 digital")


@dataclass
class InstalledTitle:
    title_id: str = ""
    path: str = ""
    version: str = None
    detail: str = ""
    known_name: str = None
    console_name: str = ""
    console_version: str = ""
    no_update_installed: bool = False
    source: str = "installed"
    from_image: bool = False


def scan_console(lister, param_sfo_reader=None, devices=None,
                 image_identifier=None, on_stage=None, verdict=None,
                 meter=None):
    def stage(text):
        if on_stage:
            on_stage(text)

    if param_sfo_reader is None:
        param_sfo_reader = getattr(lister, "download_bytes", None)
    if meter is not None:
        param_sfo_reader = meter.measured_reader(param_sfo_reader)

    found = {}
    notes = []
    homebrew = {}

    licence_only = []

    stage("Reading the games installed on the console")
    report = detect.find_installations(lister, param_sfo_reader)
    notes.extend(report.notes)
    total = len(report.installations)
    for index, installation in enumerate(report.installations, start=1):
        stage(f"Reading the version of {installation.title_id or 'a game'} "
              f"({index} of {total})")
        if not installation.title_id:
            continue
        if installation.title_id in HOMEBREW_TITLES:
            homebrew[installation.title_id] = HOMEBREW_TITLES[
                installation.title_id]
            continue
        version, detail = installation.tu_version, installation.tu_detail or ""
        if version is None:
            version, fallback = read_installed_version(param_sfo_reader,
                                                       installation.title_id)
            if version is None:
                detail = detail or fallback
            else:
                detail = ""
        if _licence_only_files(installation.files):
            licence_only.append(installation.title_id)
            continue
        found[installation.title_id] = InstalledTitle(
            title_id=installation.title_id,
            path=(installation.path
                  or f"{detect.GAME_ROOT}/{installation.title_id}"),
            version=version,
            detail=detail,
            known_name=installation.name,
        )

    stage("Looking at what else is installed")
    try:
        for title_id in _title_folders(lister, notes):
            if title_id in found:
                continue
            if title_id in HOMEBREW_TITLES:
                homebrew[title_id] = HOMEBREW_TITLES[title_id]
                continue
            path = f"{detect.GAME_ROOT}/{title_id}"
            details = read_title_details(param_sfo_reader, title_id)
            if details.absent and _licence_folder(lister, title_id):
                licence_only.append(title_id)
                continue
            found[title_id] = InstalledTitle(
                title_id=title_id, path=path,
                version=details.version or None,
                detail="" if details.version else details.detail,
                console_name=details.name,
                console_version=details.content_version)
    except Exception as exc:                                # noqa: BLE001
        notes.append(f"The console stopped answering while its installed "
                     f"games were being listed, so this list may be "
                     f"incomplete. Check it is still switched on, then try "
                     f"again. ({exc.__class__.__name__})")

    stage("Looking through the game folders on every device")
    if verdict is not None:
        verdict.setdefault("images_conclusive", False)
    entries = inventory_entries(lister, devices)
    unidentified = []
    for entry in entries:
        title_id = regioncodes.find_title_id(entry.get("name") or "")
        if title_id is None:
            if _is_image(entry):
                unidentified.append(entry)
            continue
        _add_inventory_title(found, homebrew, title_id, entry)

    if image_identifier is not None and unidentified:
        opened = len(unidentified)
        added, elsewhere, unreadable, unread = [], [], [], []
        seen_names = set()
        for row in _identify_images(image_identifier, unidentified, notes):
            title_id = row.get("title_id")
            name = row.get("name") or ""
            if not row.get("opened"):
                unread.append(name)
                continue
            seen_names.add(name)
            if not title_id:
                unreadable.append(name)
                continue
            outcome = _add_inventory_title(found, homebrew, title_id, row,
                                           from_image=True)
            if outcome == "added":
                added.append(name)
            else:
                elsewhere.append((name, title_id, outcome))
        notes.append(_image_pass_note(opened, added, elsewhere, unreadable,
                                      unread, listed=len(found)))
        if verdict is not None:
            verdict["images_conclusive"] = not unread and not unreadable
            verdict["images"] = {"opened": opened, "added": len(added),
                                 "elsewhere": len(elsewhere),
                                 "unreadable": len(unreadable),
                                 "unread": len(unread)}
        unidentified = [entry for entry in unidentified
                        if entry.get("name") not in seen_names]
    elif unidentified:
        notes.append(_unidentified_note(unidentified))

    left_out = sorted({title_id for title_id in licence_only
                       if title_id not in found})
    if left_out:
        notes.append(_licence_only_note(left_out))

    names = sorted(set(homebrew.values()))
    if names:
        notes.append(
            f"{_names_sentence(names)} "
            f"{'was' if len(names) == 1 else 'were'} found on this console. "
            f"{'It is' if len(names) == 1 else 'They are'} homebrew, so Sony "
            f"publishes no updates for "
            f"{'it' if len(names) == 1 else 'them'} and "
            f"{'it is' if len(names) == 1 else 'they are'} not listed "
            f"above.")

    return [found[key] for key in sorted(found)], notes, unidentified


def _add_inventory_title(found, homebrew, title_id, entry, from_image=False):
    title_id = title_id.upper()
    if title_id in found:
        return "already"
    if title_id in HOMEBREW_TITLES:
        homebrew[title_id] = HOMEBREW_TITLES[title_id]
        return "homebrew"
    if regioncodes.describe_title_id(title_id)["platform"] \
            not in UPDATABLE_PLATFORMS:
        return "other platform"
    found[title_id] = InstalledTitle(
        title_id=title_id,
        path=_entry_path(entry),
        version=None,
        detail="",
        no_update_installed=True,
        source="disc image" if _is_image(entry) else "folder game",
        from_image=from_image,
    )
    return "added"


def inventory_entries(lister, devices=None, folders=None):
    return inventory.read(lister, devices=devices, folders=folders,
                          packages=False).entries


def _entry_path(entry):
    device = (entry.get("device") or "").strip("/")
    folder = (entry.get("folder") or "").strip("/")
    name = entry.get("name") or ""
    return "/" + "/".join(part for part in (device, folder, name) if part)


def _is_image(entry):
    if entry.get("kind") not in (None, "file"):
        return False
    return (entry.get("name") or "").lower().endswith(tuple(ISO_SUFFIXES))


def _identify_images(image_identifier, entries, notes):
    try:
        return list(image_identifier(entries) or [])
    except Exception as exc:                                # noqa: BLE001
        notes.append(f"The disc images could not be read to find out which "
                     f"games they are ({exc.__class__.__name__}). The rest of "
                     f"this list is unaffected.")
        return []


PLATFORM_WORDS = {
    "PS2 or PSOne": "PS2 or PSOne games",
    "PSP": "PSP games",
}


def _image_pass_note(opened, added, elsewhere, unreadable, unread=(),
                     listed=0):
    read = opened - len(unread)
    parts = [f"Looked at {opened} disc image{'' if opened == 1 else 's'} on "
             f"the console."]
    if read and unread:
        parts.append(f"{read} of them could be read.")
    if added:
        parts.append(f"{len(added)} added to the list: "
                     f"{_names_sentence(added)}.")
    groups = {}
    for name, title_id, outcome in elsewhere:
        if outcome == "other platform":
            platform = regioncodes.describe_title_id(title_id)["platform"]
            key = PLATFORM_WORDS.get(platform, f"{platform} games")
        elif outcome == "homebrew":
            key = "homebrew"
        else:
            key = "already in the list above"
        groups.setdefault(key, []).append(name)
    for key in sorted(groups):
        names = groups[key]
        if key == "already in the list above":
            parts.append(f"{len(names)} {key}: {_names_sentence(names)}.")
        elif key == "homebrew":
            parts.append(f"{len(names)} homebrew, which Sony publishes no "
                         f"updates for: {_names_sentence(names)}.")
        else:
            parts.append(f"{len(names)} {key}, which Sony publishes no PS3 "
                         f"title updates for: {_names_sentence(names)}.")
    if unreadable:
        count = len(unreadable)
        parts.append(f"{count} {'was' if count == 1 else 'were'} read and "
                     f"{'has' if count == 1 else 'have'} nothing in "
                     f"{'it' if count == 1 else 'them'} that names a game: "
                     f"{_names_sentence(unreadable)}.")
    if unread:
        parts.append(f"{len(unread)} could not be read from the console, so "
                     f"nothing is known about "
                     f"{'it' if len(unread) == 1 else 'them'} yet: "
                     f"{_names_sentence(unread)}. Checking again is worth a "
                     f"try.")
    if (unreadable or unread) and not added and listed:
        parts.append(f"Every one of the {listed} game"
                     f"{'' if listed == 1 else 's'} listed above was found in "
                     f"a game folder on the console, so none of them depends "
                     f"on the images that could not be read.")
    if not added and not groups and not unreadable and not unread:
        parts.append("Nothing could be read out of them.")
    return " ".join(parts)


LICENCE_SUFFIXES = (".edat", ".rif", ".rap")


def _licence_only_files(files):
    seen = 0
    for entry in files or []:
        name = (entry.get("name") or "").strip()
        if name in (".", "..") or entry.get("kind") == "directory":
            continue
        seen += 1
        if not name.lower().endswith(LICENCE_SUFFIXES):
            return False
    return seen > 0


def _licence_folder(lister, title_id):
    root = f"{detect.GAME_ROOT}/{title_id}"
    seen = 0
    for path in (root, f"{root}/USRDIR"):
        try:
            listing = lister.list_dir(path + "/")
        except Exception:                                   # noqa: BLE001
            continue
        try:
            entries, _unparsed = parsers.parse_ftp_list(listing)
        except Exception:                                   # noqa: BLE001
            return False
        for entry in entries:
            name = (entry.get("name") or "").strip()
            if name in (".", "..") or entry.get("kind") == "directory":
                continue
            seen += 1
            if not name.lower().endswith(LICENCE_SUFFIXES):
                return False
    return seen > 0


def _licence_only_note(title_ids):
    one = len(title_ids) == 1
    return (f"{_names_sentence(title_ids)} "
            f"{'has' if one else 'have'} a folder under {detect.GAME_ROOT} "
            f"with no game in {'it' if one else 'them'}, which is what a "
            f"licence on its own looks like. No update is offered for "
            f"{'it' if one else 'them'}.")


def _unidentified_note(entries):
    names = [entry.get("name") or "" for entry in entries]
    count = len(entries)
    return (f"{count} disc image{'' if count == 1 else 's'} here "
            f"{'does' if count == 1 else 'do'} not have the game's ID in the "
            f"file name, so there is no way to tell which "
            f"game{'' if count == 1 else 's'} "
            f"{'it is' if count == 1 else 'they are'} without opening "
            f"{'it' if count == 1 else 'them'}: {_names_sentence(names)}.")


def _names_sentence(names):
    names = [str(name) for name in names if name]
    if not names:
        return "nothing"
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


RETRY_PAUSE_SECONDS = 1.5


def _unread_row(entry, error):
    return {"name": entry.get("name") or "", "opened": False,
            "title_id": None, "device": entry.get("device"),
            "folder": entry.get("folder"),
            "reason": f"the console stopped answering while it was being "
                      f"read ({error.__class__.__name__})"}


IMAGE_WORKERS = 4


class ScanMeter:
    def __init__(self, clock=time.monotonic):
        self.rows = []
        self._clock = clock
        self._lock = threading.Lock()

    def record(self, kind, name, seconds, size=0, reads=0):
        with self._lock:
            self.rows.append({"kind": kind, "name": name,
                              "seconds": round(float(seconds), 3),
                              "bytes": int(size or 0),
                              "reads": int(reads or 0)})

    @contextlib.contextmanager
    def timing(self, kind, name):
        started = self._clock()
        counter = {"bytes": 0, "reads": 0}
        try:
            yield counter
        finally:
            self.record(kind, name, self._clock() - started,
                        counter["bytes"], counter["reads"])

    def measured_reader(self, reader, kind="title"):
        if reader is None:
            return None

        def read(path, *args, **kwargs):
            name = str(path).strip("/").split("/")
            name = name[-2] if len(name) > 1 else str(path)
            with self.timing(kind, name) as counter:
                data = reader(path, *args, **kwargs)
                counter["reads"] = 1
                counter["bytes"] = len(data or b"")
                return data
        return read

    def totals(self, kind):
        rows = [row for row in self.rows if row["kind"] == kind]
        return {"count": len(rows),
                "seconds": round(sum(row["seconds"] for row in rows), 1),
                "bytes": sum(row["bytes"] for row in rows),
                "reads": sum(row["reads"] for row in rows)}

    def slowest(self, kind, limit=3):
        rows = [row for row in self.rows if row["kind"] == kind]
        return sorted(rows, key=lambda row: -row["seconds"])[:limit]

    def table(self):
        return [f"{row['kind']} {row['name']}: {row['seconds']}s, "
                f"{human_size(row['bytes'])}, {row['reads']} read(s)"
                for row in self.rows]

    def report(self):
        lines = []
        for kind, word in (("title", "title"), ("image", "disc image")):
            totals = self.totals(kind)
            if not totals["count"]:
                continue
            lines.append(
                f"{totals['count']} {word}"
                f"{'' if totals['count'] == 1 else 's'} read in "
                f"{totals['seconds']}s, {human_size(totals['bytes'])} over "
                f"{totals['reads']} read"
                f"{'' if totals['reads'] == 1 else 's'}.")
            named = ", ".join(f"{row['name']} {row['seconds']}s"
                              for row in self.slowest(kind))
            if named:
                lines.append(f"Slowest: {named}.")
        opening = self.totals("open")
        if opening["count"]:
            lines.append(f"{opening['count']} connection"
                         f"{'' if opening['count'] == 1 else 's'} opened, "
                         f"{opening['seconds']}s in total.")
        return " ".join(lines)


IMAGE_CACHE_KEY = "disc_images"

IMAGE_CACHE_LIMIT = 4000


def _image_key(entry):
    name = str(entry.get("name") or "").strip()
    size = int(entry.get("size") or 0)
    return f"{size}:{name}" if name and size > 0 else ""


def remembered_images(settings):
    store = (settings or {}).get(IMAGE_CACHE_KEY)
    return store if isinstance(store, dict) else {}


def remember_image(settings, entry, title_id):
    if settings is None or not title_id:
        return False
    key = _image_key(entry)
    if not key:
        return False
    store = settings.get(IMAGE_CACHE_KEY)
    if not isinstance(store, dict):
        store = {}
        settings[IMAGE_CACHE_KEY] = store
    if key not in store and len(store) >= IMAGE_CACHE_LIMIT:
        return False
    store[key] = str(title_id).upper()
    return True


def cached_image_identifier(identifier, settings):
    def identify(entries):
        entries = list(entries or [])
        known = remembered_images(settings)
        from_memory, wanted = [], []
        for entry in entries:
            title_id = known.get(_image_key(entry))
            if title_id:
                from_memory.append({
                    "name": entry.get("name") or "", "opened": True,
                    "title_id": title_id, "device": entry.get("device"),
                    "folder": entry.get("folder"), "cached": True})
            else:
                wanted.append(entry)
        found = list(identifier(wanted) or []) if wanted else []
        by_name = {entry.get("name"): entry for entry in wanted}
        for row in found:
            if row.get("opened") and row.get("title_id"):
                remember_image(settings,
                               by_name.get(row.get("name")) or row,
                               row.get("title_id"))
        return from_memory + found
    return identify


def parallel_image_identifier(open_lister, workers=IMAGE_WORKERS, budget=None,
                              on_progress=None, meter=None):
    def identify(entries):
        entries = [entry for entry in list(entries or []) if _is_image(entry)]
        if not entries:
            return []
        total = len(entries)
        shares = [entries[index::workers] for index in range(workers)]
        shares = [share for share in shares if share]
        begun = {}
        lock = threading.Lock()

        def reporter(index):
            def report(name):
                with lock:
                    started = sum(begun.values())
                    begun[index] = begun.get(index, 0) + 1
                    if on_progress:
                        on_progress(min(started, total), total, name)
            return report

        def attempt(share, report):
            with _measured_open(meter, open_lister) as lister:
                reader = isoreader.reader_for(lister)
                try:
                    payload = isoreader.identify_isos(
                        share, reader,
                        total_budget=(budget if budget is not None
                                      else isoreader.DEFAULT_TOTAL_BUDGET),
                        on_progress=_image_watch(meter, reader, report))
                finally:
                    reader.release()
            return payload.get("isos") or []

        def run(index):
            share = shares[index]
            for pause in (0, RETRY_PAUSE_SECONDS):
                if pause:
                    time.sleep(pause)
                with lock:
                    begun[index] = 0
                try:
                    return attempt(share, reporter(index))
                except Exception as exc:                    # noqa: BLE001
                    last = exc
            return [_unread_row(entry, last) for entry in share]

        found = []
        with futures.ThreadPoolExecutor(max_workers=len(shares)) as pool:
            for result in pool.map(run, range(len(shares))):
                found.extend(result)
        return found

    if isoreader is None:                                   # pragma: no cover
        return lambda entries: []
    return identify


@contextlib.contextmanager
def _measured_open(meter, open_lister):
    if meter is None:
        with open_lister() as lister:
            yield lister
        return
    with meter.timing("open", "connection"):
        opened = open_lister()
    with opened as lister:
        yield lister


def _image_watch(meter, reader, report):
    if meter is None:
        return lambda _done, _total, name: report(name)
    marks = {"at": time.monotonic(), "bytes": 0, "reads": 0}

    def watch(_done, _total, name):
        now = time.monotonic()
        read_bytes = getattr(reader, "bytes_read", 0) or 0
        reads = getattr(reader, "reads", 0) or 0
        meter.record("image", name, now - marks["at"],
                     read_bytes - marks["bytes"], reads - marks["reads"])
        marks.update(at=now, bytes=read_bytes, reads=reads)
        report(name)
    return watch


def image_identifier(lister, budget=None, on_progress=None):
    if isoreader is None:                                   # pragma: no cover
        return lambda entries: []

    def identify(entries):
        reader = isoreader.reader_for(lister)
        try:
            payload = isoreader.identify_isos(
                entries, reader,
                total_budget=(budget if budget is not None
                              else isoreader.DEFAULT_TOTAL_BUDGET),
                on_progress=on_progress)
        finally:
            reader.release()
        return payload.get("isos") or []

    return identify


def _title_folders(lister, notes):
    found = inventory.installed(lister)
    if found.game_root_unknown:
        raise UpdateError(
            f"{inventory.GAME_ROOT} could not be read from the console.")
    notes.extend(note for note in found.notes
                 if "were checked" in note or "were skipped" in note)
    return found.installed_ids()


NO_SUCH_PATH = "550"


def _path_is_absent(exc):
    if isinstance(exc, FileNotFoundError):
        return True
    return (isinstance(exc, ftplib.error_perm)
            and str(exc).strip().startswith(NO_SUCH_PATH))


def read_installed_state(param_sfo_reader, title_id):
    path = f"{detect.GAME_ROOT}/{title_id}/PARAM.SFO"
    if param_sfo_reader is None:
        return None, ("This connection has no way to read the game's details "
                      "from the console."), False
    try:
        data = param_sfo_reader(path)
    except Exception as exc:                                # noqa: BLE001
        why = (f"The installed version could not be read from the console "
               f"({exc.__class__.__name__}).")
        return None, why, _path_is_absent(exc)
    fields, reason = isoid.parse_param_sfo(data)
    version = isoid._normalise_version(fields.get("APP_VER"))
    if version:
        return version, "", False
    return None, (f"The installed version could not be read from this game's "
                  f"details on the console. "
                  f"({reason or 'PARAM.SFO carries no APP_VER'})"), False


@dataclass
class TitleOnConsole:
    readable: bool = False
    absent: bool = False
    version: str = ""
    content_version: str = ""
    name: str = ""
    detail: str = ""


def read_title_details(param_sfo_reader, title_id):
    path = f"{detect.GAME_ROOT}/{title_id}/PARAM.SFO"
    if param_sfo_reader is None:
        return TitleOnConsole(
            detail=("This connection has no way to read the game's details "
                    "from the console."))
    try:
        data = param_sfo_reader(path)
    except Exception as exc:                                # noqa: BLE001
        return TitleOnConsole(
            absent=_path_is_absent(exc),
            detail=(f"The console could not be asked about {title_id} "
                    f"({exc.__class__.__name__})."))
    fields, reason = isoid.parse_param_sfo(data)
    if not fields:
        return TitleOnConsole(
            detail=(f"The details at {path} could not be read. "
                    f"({reason or 'PARAM.SFO would not parse'})"))
    return TitleOnConsole(
        readable=True,
        version=isoid._normalise_version(fields.get("APP_VER")) or "",
        content_version=isoid._normalise_version(fields.get("VERSION")) or "",
        name=str(fields.get("TITLE") or "").strip())


def title_reader(lister):
    def read(title_id):
        return read_title_details(getattr(lister, "download_bytes", None),
                                  title_id)
    return read


def read_installed_version(param_sfo_reader, title_id):
    version, detail, _absent = read_installed_state(param_sfo_reader, title_id)
    return version, detail


CAN_UPDATE = ""
NO_UPDATE_EVER = "no update was ever released"
UP_TO_DATE = "up to date"
NO_SHA1 = "no checksum published"
UNKNOWN_SOURCE = "the download address is not one of Sony's"
MANIFEST_FAILED = "the update list could not be read"
NOT_LISTED = "Sony has no entry for this title"
REMEMBERED = "this is what the last check found"

FROM_GAME_FOLDER = "game folder"
FROM_DISC_IMAGE = "disc image"
FROM_MEMORY = "previous scan"


@dataclass
class TitleUpdate:
    title_id: str = ""
    name: str = ""
    found_in: str = ""
    last_seen: str = ""
    installed: str = None
    latest: str = None
    size: int = 0
    package: Package = None
    blocked: str = ""
    detail: str = ""
    nothing_installed: bool = False

    @property
    def out_of_date(self):
        if self.latest is None or self.installed is None:
            return False
        return _newer(self.latest, self.installed)

    @property
    def updatable(self):
        return not self.blocked and self.package is not None

    @property
    def size_text(self):
        return human_size(self.size) if self.size else ""

    @property
    def installed_text(self):
        if self.installed:
            return self.installed
        if self.nothing_installed:
            return "none"
        return "not known"

    @property
    def latest_text(self):
        if self.latest:
            return self.latest
        if self.blocked == NO_UPDATE_EVER:
            return "none published"
        if self.blocked == NOT_LISTED:
            return "none published"
        return "not known"

    @property
    def state_text(self):
        if self.blocked == NO_UPDATE_EVER:
            return "No update exists"
        if self.blocked == REMEMBERED:
            return "From the last check"
        if self.blocked == NOT_LISTED:
            return "Not in Sony's list"
        if self.blocked == MANIFEST_FAILED:
            return "Could not be checked"
        if self.out_of_date:
            return "Update available"
        if self.nothing_installed:
            return "Update available" if self.package else "None installed"
        if self.installed is None:
            return "Cannot tell"
        return "Up to date"


REMEMBERED_KEY = "updates_seen"

REMEMBERED_DAYS = 30


def _console_store(settings, host, make=False):
    if settings is None:
        return {}
    profiles.adopt_legacy(settings)
    if host and make:
        key = profiles.ensure(settings, host=host)
    elif host:
        key = profiles.for_host(settings, host)
    else:
        key = profiles.current_id(settings)
    if not key:
        return {}
    store = profiles.state(settings, key)
    old = settings.get(REMEMBERED_KEY)
    if isinstance(old, dict) and host and host in old:
        store.setdefault(REMEMBERED_KEY, old.pop(host))
        if not old:
            settings.pop(REMEMBERED_KEY, None)
    return store


def remember_scan(settings, host, rows, now=None):
    if settings is None or not host:
        return None
    store = _console_store(settings, host, make=True)
    if not profiles.current_id(settings):
        return None
    store[REMEMBERED_KEY] = {
        "checked": (now or datetime.datetime.now()).isoformat(timespec="seconds"),
        "titles": [
            {"title_id": row.title_id, "name": row.name,
             "installed": row.installed, "latest": row.latest,
             "size": row.size, "blocked": row.blocked,
             "found_in": row.found_in or FROM_MEMORY,
             "last_seen": row.last_seen,
             "behind": bool(row.out_of_date or (row.nothing_installed
                                                and row.package is not None))}
            for row in rows],
    }
    return store[REMEMBERED_KEY]


def remembered_scan(settings, host, now=None, max_days=REMEMBERED_DAYS):
    if settings is None or not host:
        return None
    entry = _console_store(settings, host).get(REMEMBERED_KEY)
    if not isinstance(entry, dict) or not isinstance(entry.get("titles"), list):
        return None
    stamp = entry.get("checked")
    try:
        when = datetime.datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return None
    age = (now or datetime.datetime.now()) - when
    if age.days > max_days or age.total_seconds() < 0:
        return None
    return entry


def remembered_rows(entry):
    rows = []
    for item in (entry or {}).get("titles", []):
        if not isinstance(item, dict) or not item.get("title_id"):
            continue
        rows.append(TitleUpdate(
            title_id=str(item.get("title_id")),
            name=str(item.get("name") or item.get("title_id")),
            installed=item.get("installed"),
            latest=item.get("latest"),
            size=item.get("size") or 0,
            found_in=str(item.get("found_in") or FROM_MEMORY),
            last_seen=str(item.get("last_seen") or ""),
            blocked=REMEMBERED,
            detail="This is what the last check found. Check again to see "
                   "what is true now."))
    return rows


def titles_behind(entry):
    out = []
    for item in (entry or {}).get("titles", []):
        if isinstance(item, dict) and item.get("behind") and \
                item.get("title_id"):
            out.append(str(item["title_id"]))
    return out


def merge_scan(previous, fresh, looked_in=(), looked_at=None, now=None):
    stamp = (now or datetime.datetime.now()).isoformat(timespec="seconds")
    kept = {row.title_id: row for row in previous or []}
    covered = set(looked_in or ())
    asked = ({str(title_id).upper() for title_id in looked_at}
             if looked_at is not None else None)

    seen = set()
    for row in fresh or []:
        row.last_seen = stamp
        if not row.found_in:
            row.found_in = FROM_GAME_FOLDER
        kept[row.title_id] = row
        seen.add(row.title_id)

    for title_id, row in list(kept.items()):
        if title_id in seen:
            continue
        if asked is not None:
            if title_id.upper() in asked:
                del kept[title_id]
            continue
        where = row.found_in or FROM_MEMORY
        if where in covered:
            del kept[title_id]

    return [kept[key] for key in sorted(kept)]


def console_name_for(installed):
    return (installed.console_name or installed.known_name
            or installed.title_id)


def console_version_for(installed):
    return installed.version or installed.console_version or None


def row_for(installed, manifest):
    name = (manifest.name or installed.known_name or installed.console_name
            or installed.title_id)
    row = TitleUpdate(title_id=installed.title_id, name=name,
                      installed=installed.version,
                      nothing_installed=installed.no_update_installed,
                      found_in=(FROM_DISC_IMAGE
                                if installed.source == "disc image"
                                else FROM_GAME_FOLDER))
    if manifest.empty and not manifest.packages:
        row.name = console_name_for(installed)
        row.installed = console_version_for(installed)
        row.blocked = NO_UPDATE_EVER
        row.detail = ("Sony never released a title update for this game, so "
                      "there is nothing to install. The game is complete as "
                      "it is.")
        if installed.no_update_installed:
            row.detail = ("Sony never released a title update for this game. "
                          "There is none installed because there has never "
                          "been one to install, and nothing is missing.")
        return row

    package = manifest.latest
    if package is None:
        row.blocked = NO_SHA1
        row.detail = ("Sony's update list for this game does not publish a "
                      "checksum for the download, so this program has no way "
                      "to prove a downloaded file is the right one. It will "
                      "not install a file it cannot check.")
        return row

    row.package = package
    row.latest = isoid._normalise_version(package.version) or package.version
    row.size = package.size
    if not is_sony_url(package.url):
        row.package = None
        row.blocked = UNKNOWN_SOURCE
        row.detail = ("The download address in Sony's update list is not on "
                      "one of Sony's own servers, so this program will not "
                      "fetch it.")
        return row

    if installed.no_update_installed:
        where = {"disc image": "as a disc image",
                 "folder game": "as a copied game"}.get(installed.source, "")
        row.detail = (f"This game is on the console {where} with no title "
                      f"update installed at all. The newest Sony published "
                      f"is {package.version}, which is "
                      f"{human_size(package.size)}.").replace("  ", " ")
        return row

    if installed.version is None:
        row.detail = (f"The newest title update Sony published is "
                      f"{package.version}. This program could not read which "
                      f"version is installed, so it cannot tell you whether "
                      f"you already have it. Installing it again is harmless. "
                      f"({installed.detail})".strip())
        return row

    if not row.out_of_date:
        row.blocked = UP_TO_DATE
        row.detail = (f"Version {installed.version} is installed and "
                      f"{package.version} is the newest Sony published, so "
                      f"this game is up to date.")
        return row

    row.detail = (f"Version {installed.version} is installed. Sony published "
                  f"{package.version}, which is {human_size(package.size)}.")
    return row


def is_sony_url(url):
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    return any(host == suffix.lstrip(".") or host.endswith(suffix)
               for suffix in PACKAGE_HOSTS)


def check_titles(installed_titles, fetcher=None, progress=None,
                 cancelled=None):
    rows = []
    total = len(installed_titles)
    for index, installed in enumerate(installed_titles, 1):
        if cancelled is not None and cancelled():
            break
        if progress:
            progress((index, total, installed.title_id))
        try:
            manifest = fetch_manifest(installed.title_id, fetcher=fetcher)
        except TlsNotTrusted:
            raise
        except TitleNotListed as exc:
            rows.append(TitleUpdate(
                title_id=installed.title_id,
                name=console_name_for(installed),
                installed=console_version_for(installed),
                nothing_installed=installed.no_update_installed,
                blocked=NOT_LISTED, detail=str(exc)))
            continue
        except (ManifestUnreadable, ValueError) as exc:
            row = TitleUpdate(title_id=installed.title_id,
                              name=console_name_for(installed),
                              installed=installed.version,
                              nothing_installed=installed.no_update_installed,
                              blocked=MANIFEST_FAILED, detail=str(exc))
            rows.append(row)
            continue
        rows.append(row_for(installed, manifest))
    return rows


@dataclass
class PackagesFolder:
    names: list = field(default_factory=list)
    sizes: dict = field(default_factory=dict)
    unknown: bool = False
    reason: str = ""

    @property
    def empty(self):
        return not self.names and not self.unknown


def scan_titles(lister, title_ids, on_stage=None):
    reader = getattr(lister, "download_bytes", None)
    found = []
    wanted = [str(title_id).upper() for title_id in (title_ids or [])]
    for index, title_id in enumerate(wanted, start=1):
        if on_stage:
            on_stage(f"Reading the version of {title_id} "
                     f"({index} of {len(wanted)})")
        version, detail, absent = read_installed_state(reader, title_id)
        path = f"{detect.GAME_ROOT}/{title_id}"
        found.append(InstalledTitle(title_id=title_id, path=path,
                                    version=version,
                                    detail="" if absent else detail,
                                    no_update_installed=absent))
    return found


def installed_title_ids(lister):
    try:
        return inventory.installed(lister).installed_ids()
    except Exception:                                       # noqa: BLE001
        return []


def console_packages(lister, installed=()):
    folder = inspect_packages_folder(lister)
    if folder.unknown:
        return [], folder.reason
    known = {str(title_id).upper() for title_id in (installed or ())}
    found = []
    for name in folder.names:
        item = PackageFile(path=f"{PACKAGES_DIR}/{name}", filename=name,
                           size=folder.sizes.get(name, 0))
        try:
            head = lister.download_bytes(item.path, max_bytes=PKG_HEAD_BYTES)
        except Exception as exc:                            # noqa: BLE001
            item.reason = (f"The start of this file could not be read from "
                           f"the console ({exc.__class__.__name__}), so there "
                           f"is nothing to say about what is in it.")
            found.append(item)
            continue
        _read_header(item, head)
        if not item.title_id:
            item.title_id = regioncodes.find_title_id(name) or ""
        if item.title_id:
            record = titles.config_for(item.title_id)
            if record:
                item.title = record.get("name") or item.title
            item.installed = item.title_id.upper() in known
        found.append(item)
    return found, ""


def inspect_packages_folder(lister):
    try:
        listing = lister.list_dir(PACKAGES_DIR + "/")
    except Exception as exc:                                # noqa: BLE001
        return PackagesFolder(
            unknown=True,
            reason=(f"The folder the console installs updates from could not "
                    f"be read ({exc.__class__.__name__})."))
    entries, _unparsed = parsers.parse_ftp_list(listing)
    files = [entry for entry in parsers.real_entries(entries)
             if entry["kind"] != "directory"]
    return PackagesFolder(
        names=sorted(entry["name"] for entry in files),
        sizes={entry["name"]: entry.get("size") or 0 for entry in files})


def free_bytes_for(devices, device="dev_hdd0"):
    for entry in devices or []:
        if (entry.get("device") or "").lower() == device.lower():
            value = entry.get("free_bytes")
            return value if isinstance(value, int) else None
    return None


def check_space(free, needed, device="dev_hdd0"):
    if free is None:
        return None
    if free >= needed + SPACE_MARGIN:
        return None
    raise NotEnoughSpace(
        f"There is not enough room on the console. The update needs "
        f"{human_size(needed)} and {device} has {human_size(free)} free.\n\n"
        f"Delete something from the console and try again. A game you have "
        f"finished or some old video clips will do it. Nothing has been "
        f"downloaded.")


def check_local_space(folder, needed):
    try:
        free = _disk_free(folder)
    except OSError:
        return None
    if free >= needed + (64 * 1024 * 1024):
        return None
    raise NotEnoughSpace(
        f"There is not enough room on this computer to download the update. "
        f"It is {human_size(needed)} and there is {human_size(free)} free. "
        f"Nothing has been downloaded.")


def _disk_free(folder):
    import shutil
    return shutil.disk_usage(folder).free


SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


def package_filename(package, title_id=""):
    tail = ""
    try:
        tail = urlsplit(package.url or "").path.rsplit("/", 1)[-1]
    except ValueError:
        tail = ""
    if SAFE_NAME.match(tail) and tail.lower().endswith(".pkg"):
        return tail
    version = re.sub(r"[^0-9A-Za-z.]", "", package.version or "0")
    cleaned = re.sub(r"[^0-9A-Za-z]", "", (title_id or "update").upper())
    return f"{cleaned or 'UPDATE'}_{version or '0'}.pkg"


PKG_FOOTER_BYTES = 32
PKG_FOOTER_DIGEST_BYTES = 20


@dataclass
class Downloaded:
    body_sha1: str = ""
    footer_sha1: str = ""
    size: int = 0


def download_package(package, destination, stream=None, on_block=None,
                     cancelled=None, timeout=DOWNLOAD_TIMEOUT):
    if not is_sony_url(package.url):
        raise DownloadFailed(
            "The download address for this update is not one of Sony's, so it "
            "was not fetched.")
    opener = urllib_stream if stream is None else stream
    digest = hashlib.sha1()
    pending = b""
    total = 0
    try:
        handle = opener(package.url, timeout=timeout)
    except Exception as exc:                                # noqa: BLE001
        raise DownloadFailed(
            f"The update could not be downloaded from Sony. Check this "
            f"computer is connected to the internet and try again. "
            f"({exc.__class__.__name__})") from exc
    try:
        with open(destination, "wb") as out:
            while True:
                if cancelled is not None and cancelled():
                    raise DownloadFailed("The download was stopped.")
                try:
                    block = handle.read(BLOCK)
                except Exception as exc:                    # noqa: BLE001
                    raise DownloadFailed(
                        f"The download stopped after "
                        f"{human_size(total)} of {human_size(package.size)}. "
                        f"Check this computer's internet connection and try "
                        f"again. ({exc.__class__.__name__})") from exc
                if not block:
                    break
                out.write(block)
                total += len(block)
                pending += block
                if len(pending) > PKG_FOOTER_BYTES:
                    digest.update(pending[:-PKG_FOOTER_BYTES])
                    pending = pending[-PKG_FOOTER_BYTES:]
                if on_block:
                    on_block(total, package.size)
    finally:
        close = getattr(handle, "close", None)
        if close:
            try:
                close()
            except Exception:                               # noqa: BLE001
                pass
    if package.size and total != package.size:
        raise DownloadFailed(
            f"The download stopped after {human_size(total)} of the "
            f"{human_size(package.size)} Sony said the update is. Nothing has "
            f"been copied to the console. Check this computer's internet "
            f"connection and try again.")
    footer = pending[-PKG_FOOTER_BYTES:] if total >= PKG_FOOTER_BYTES else b""
    return Downloaded(
        body_sha1=digest.hexdigest(),
        footer_sha1=footer[:PKG_FOOTER_DIGEST_BYTES].hex() if footer else "",
        size=total)


RETRY_ADVICE = (
    "This can happen if the download was corrupted on the way, so it is worth "
    "trying once more.")

SETTLED_ADVICE = (
    "This is the second time this download has failed in exactly the same "
    "way, so it is not a corrupted transfer and trying again will not change "
    "it. Either Sony's list and the file it points at disagree, or something "
    "between this computer and Sony is consistently handing back a different "
    "file.\n\n"
    "This tool will not install it. The console can still fetch the update "
    "itself: start the game with the console online and let it download.")


def verify_download(package, downloaded, history=None):
    expected = (package.sha1sum or "").lower()
    if not expected:
        raise VerificationFailed(
            "Sony's update list does not publish a checksum for this "
            "download, so there is no way to prove the file is the right one. "
            "It has not been copied to the console.")

    if isinstance(downloaded, str):
        downloaded = Downloaded(body_sha1=downloaded, footer_sha1="",
                                size=package.size)

    body = (downloaded.body_sha1 or "").lower()
    footer = (downloaded.footer_sha1 or "").lower()

    if package.size and downloaded.size != package.size:
        _refuse(package, history, ("size", downloaded.size),
                f"The update that was downloaded is not the size Sony "
                f"published.\n\n"
                f"Sony's list says {package.size:,} bytes "
                f"({human_size(package.size)}) and {downloaded.size:,} bytes "
                f"({human_size(downloaded.size)}) arrived. Nothing has been "
                f"copied to the console and the downloaded file has been "
                f"deleted.")

    if body != expected:
        _refuse(package, history, ("body", body),
                "The update that was downloaded is not the file Sony "
                "published.\n\n"
                "Its checksum does not match the one in Sony's update list. "
                "Nothing has been copied to the console and the downloaded "
                "file has been deleted.")

    if footer and footer != expected:
        _refuse(package, history, ("footer", footer),
                "The update that was downloaded does not agree with itself."
                "\n\n"
                "Every PS3 package ends with its own checksum, and the one in "
                "this file is not the checksum Sony's update list gives. "
                "Nothing has been copied to the console and the downloaded "
                "file has been deleted.")

    return True


def _refuse(package, history, fingerprint, reason):
    key = package.url or package.sha1sum
    repeated = history is not None and history.get(key) == fingerprint
    if history is not None:
        history[key] = fingerprint
    raise VerificationFailed(
        f"{reason}\n\n{SETTLED_ADVICE if repeated else RETRY_ADVICE}")


@dataclass
class Delivered:
    title_id: str = ""
    filename: str = ""
    remote_path: str = ""
    bytes_sent: int = 0
    sha1: str = ""
    version: str = ""
    skipped: bool = False
    reason: str = ""


def deliver(row, writer, folder, stream=None, progress=None, cancelled=None,
            free_bytes=None, history=None, installed_reader=None):
    package = row.package
    if package is None or not row.updatable:
        raise UpdateError(f"{row.name} cannot be updated: "
                          f"{row.blocked or 'there is no update for it'}.")

    if installed_reader is not None:
        current, _detail = installed_reader(row.title_id)
        if current and compare_versions(current, package.version) >= 0:
            return Delivered(
                title_id=row.title_id, skipped=True,
                reason=(f"{row.name} is already on {current}, which is not "
                        f"behind {package.version}. Nothing was downloaded."))

    check_space(free_bytes, package.size)
    check_local_space(folder, package.size)

    filename = package_filename(package, row.title_id)
    local = os.path.join(folder, filename)

    def on_block(done, total):
        if progress:
            progress(("download", row.title_id, done, total))

    arrived = download_package(package, local, stream=stream,
                               on_block=on_block, cancelled=cancelled)
    try:
        verify_download(package, arrived, history=history)
    except VerificationFailed:
        _remove(local)
        raise

    try:
        with _open_writer(writer) as pipe:
            remote, sent = upload_to_packages(local, pipe, filename=filename,
                                              progress=progress,
                                              label=row.title_id)
    finally:
        _remove(local)

    return Delivered(title_id=row.title_id, filename=filename,
                     remote_path=remote, bytes_sent=sent,
                     sha1=arrived.body_sha1, version=package.version)


@contextlib.contextmanager
def _open_writer(writer):
    if callable(writer):
        with writer() as opened:
            yield opened
        return
    yield writer


def upload_to_packages(local, writer, filename=None, progress=None, label=""):
    filename = filename or os.path.basename(local)
    if not SAFE_NAME.match(filename):
        raise UploadFailed(
            f"{filename} cannot be copied to the console: its name has "
            f"characters in it that the console's file system will not take. "
            f"Rename it using only letters, numbers, full stops, dashes and "
            f"underscores, then try again.")
    remote = f"{PACKAGES_DIR}/{filename}"
    try:
        writer.make_dir(PACKAGES_DIR)
        _clear_stale_package(writer, remote)

        def watch(done, total):
            if progress:
                progress(("upload", label or filename, done, total))

        sent = writer.store(local, remote, on_block=watch)
    except Exception as exc:                                # noqa: BLE001
        tidied = _clear_stale_package(writer, remote)
        raise UploadFailed(
            f"The console stopped answering while {filename} was being copied "
            f"to it. "
            + (f"The part of it that arrived has been removed from "
               f"{PACKAGES_DIR}. " if tidied else
               f"A part-copied file may be left in {PACKAGES_DIR}. ")
            + f"Check the console is switched on, on the same network and "
              f"sitting on its main menu, then try again. "
              f"({exc.__class__.__name__})") from exc
    return remote, sent or 0


def _clear_stale_package(writer, remote):
    remove = getattr(writer, "delete", None)
    if remove is None:
        return False
    try:
        return bool(remove(remote))
    except Exception:                                       # noqa: BLE001
        return False


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


PKG_MAGIC = b"\x7fPKG"

PKG_CONTENT_ID_AT = 0x30
PKG_CONTENT_ID_LENGTH = 0x24

PKG_TOTAL_SIZE_AT = 0x18

PKG_SFO_SEARCH = 256 * 1024

SFO_MAGIC = b"\x00PSF"

CONTENT_ID = inventory.CONTENT_ID


@dataclass
class PackageFile:
    path: str = ""
    filename: str = ""
    size: int = 0
    content_id: str = ""
    title_id: str = ""
    title: str = None
    is_package: bool = False
    installed: bool = False
    declined: bool = False
    reason: str = ""

    @property
    def size_text(self):
        return human_size(self.size)

    @property
    def describes_as(self):
        if not self.is_package:
            return self.reason or "not a package file"
        if self.title:
            return self.title
        if self.content_id:
            return self.content_id
        return "a package, with nothing in its header naming it"


def read_package_file(path):
    item = PackageFile(path=path, filename=os.path.basename(path))
    try:
        item.size = os.path.getsize(path)
        with open(path, "rb") as handle:
            head = handle.read(PKG_SFO_SEARCH)
    except OSError as exc:
        item.reason = (f"This file could not be read from this computer. It "
                       f"may have been moved, renamed or deleted since it was "
                       f"picked. ({exc.__class__.__name__})")
        return item

    return _read_header(item, head)


PKG_HEAD_BYTES = 4096


def _read_header(item, head):
    if head[:4] != PKG_MAGIC:
        item.reason = ("This is not a PlayStation 3 package file. Its first "
                       "few bytes are not the ones every .pkg starts with, so "
                       "the console would refuse it.")
        return item

    item.is_package = True

    if len(head) >= PKG_CONTENT_ID_AT + PKG_CONTENT_ID_LENGTH:
        raw = head[PKG_CONTENT_ID_AT:
                   PKG_CONTENT_ID_AT + PKG_CONTENT_ID_LENGTH]
        content_id = raw.split(b"\x00", 1)[0].decode("ascii",
                                                    "replace").strip()
        if CONTENT_ID.match(content_id):
            item.content_id = content_id
            item.title_id = CONTENT_ID.match(content_id).group(1)
        elif content_id:
            item.content_id = content_id

    claimed = 0
    if len(head) >= PKG_TOTAL_SIZE_AT + 8:
        claimed = int.from_bytes(
            head[PKG_TOTAL_SIZE_AT:PKG_TOTAL_SIZE_AT + 8], "big")
    if claimed and item.size and claimed != item.size:
        item.reason = (f"This file says it should be {human_size(claimed)} "
                       f"but it is {human_size(item.size)}, so it is "
                       f"incomplete. Copying it across would waste the time "
                       f"and the console would refuse it.")
        item.is_package = False
        return item

    offset = head.find(SFO_MAGIC)
    if offset >= 0:
        fields, _reason = isoid.parse_param_sfo(head[offset:])
        title = fields.get("TITLE")
        if isinstance(title, str) and title.strip():
            item.title = title.strip()
        if not item.title_id:
            candidate = (fields.get("TITLE_ID") or "").strip().upper()
            if TITLE_ID.match(candidate):
                item.title_id = candidate
    return item


def read_package_files(paths):
    return [read_package_file(path) for path in paths]


NO_WAY_TO_CHECK = (
    "Nothing can check this file for you. You chose it, so there is no "
    "checksum published by anybody to compare it against. Only install "
    "packages you trust and know the source of.")


INSTALL_POLL_SECONDS = 1.0

INSTALL_TIMEOUT_BASE_SECONDS = 30.0
INSTALL_TIMEOUT_PER_MB_SECONDS = 2.0
INSTALL_MINIMUM_TIMEOUT_SECONDS = 60.0

STATE_INSTALLED = "installed"
STATE_FAILED = "did not install"
STATE_UNCONFIRMED = "install not confirmed"
STATE_NOT_SENT = "not sent"


INSTALL_STATE_TOKENS = {
    STATE_INSTALLED: "ok",
    STATE_FAILED: "error",
    STATE_UNCONFIRMED: "warn",
    STATE_NOT_SENT: "text_dim",
}


def install_state_token(text):
    return INSTALL_STATE_TOKENS.get((text or "").strip(), "")


INSTALL_QUEUE_STAGES = ("installing", "waiting", "checking", "installed",
                        "unconfirmed")

INSTALL_STAGES = {
    "download": "downloading from Sony",
    "upload": "sending to the console",
    "installing": "installing",
    "waiting": "installing",
    "checking": "checking the installed version",
    "installed": STATE_INSTALLED,
    "unconfirmed": STATE_UNCONFIRMED,
}


def install_stage_text(stage, spent=None, allowed=None):
    words = INSTALL_STAGES.get(stage, "")
    if stage == "waiting" and allowed:
        return f"{words}, {int(spent or 0)} seconds of {int(allowed)}"
    return words


PACKAGE_TIMEOUT_BASE_SECONDS = 60.0
PACKAGE_TIMEOUT_PER_MB_SECONDS = 4.0
PACKAGE_MINIMUM_TIMEOUT_SECONDS = 120.0
PACKAGE_MAXIMUM_TIMEOUT_SECONDS = 4 * 60 * 60


def package_timeout_for(size_bytes):
    megabytes = max(0, int(size_bytes or 0)) / (1024 * 1024)
    allowed = (PACKAGE_TIMEOUT_BASE_SECONDS
               + PACKAGE_TIMEOUT_PER_MB_SECONDS * megabytes)
    return min(PACKAGE_MAXIMUM_TIMEOUT_SECONDS,
               max(PACKAGE_MINIMUM_TIMEOUT_SECONDS, allowed))


def install_timeout_for(size_bytes):
    megabytes = max(0, int(size_bytes or 0)) / (1024 * 1024)
    return max(INSTALL_MINIMUM_TIMEOUT_SECONDS,
               INSTALL_TIMEOUT_BASE_SECONDS
               + INSTALL_TIMEOUT_PER_MB_SECONDS * megabytes)


@dataclass
class Installed:
    filename: str = ""
    title_id: str = ""
    confirmed: bool = False
    reason: str = ""
    expected_version: str = ""
    installed_version: str = ""
    state: str = ""


def install(actions, filename):
    return actions.install_package(filename)


def package_checker(lister):
    def still_there(filename):
        folder = inspect_packages_folder(lister)
        if folder.unknown:
            return None
        return filename in folder.names
    return still_there


def version_reader(lister):
    def read(title_id):
        return read_installed_state(getattr(lister, "download_bytes", None),
                                    title_id)
    return read


SETTING_QUEUE_INSTALLS = "queue_installs"


def queue_installs(settings):
    value = (settings or {}).get(SETTING_QUEUE_INSTALLS, False)
    return bool(value) if isinstance(value, bool) else False


def set_queue_installs(settings, value):
    if settings is not None:
        settings[SETTING_QUEUE_INSTALLS] = bool(value)


def install_one(actions, filename, title_id, package_present, confirm=None,
                size=0, version="", on_progress=None,
                cancelled=None, poll_seconds=INSTALL_POLL_SECONDS,
                timeout_seconds=None, timeout_for=install_timeout_for,
                sleep=time.sleep, clock=time.monotonic):
    results = install_queue(
        actions, [(filename, title_id, size, version)], package_present,
        confirm=confirm, on_progress=on_progress,
        cancelled=cancelled, poll_seconds=poll_seconds,
        timeout_seconds=timeout_seconds, timeout_for=timeout_for,
        sleep=sleep, clock=clock)
    return results[0] if results else Installed(filename=filename,
                                                title_id=title_id or "")


def _queued(entry):
    parts = list(entry) + [None] * (4 - len(entry))
    filename, title_id, size, version = parts[:4]
    return (filename or "", (title_id or ""), int(size or 0), version or "")


def _install_progress(on_progress, filename, title_id, index, total):
    def say(stage, first=index, second=total):
        if on_progress:
            on_progress((stage, filename, first, second, title_id))
    return say


def version_confirmation(reader):
    def confirm(outcome):
        return _confirm_version(outcome, reader)

    def landed(outcome):
        if not outcome.expected_version or not outcome.title_id:
            return False
        try:
            version, _detail, _absent = _read_version(reader,
                                                      outcome.title_id)
        except Exception:                                   # noqa: BLE001
            return False
        return bool(version) and _same_version(version,
                                               outcome.expected_version)

    confirm.landed = landed
    return confirm


def directory_confirmation(reader):
    def confirm(outcome):
        said = f"{outcome.filename} was installed and the console has " \
               f"finished with it."
        if reader is None or not outcome.title_id:
            outcome.confirmed = False
            outcome.state = STATE_UNCONFIRMED
            outcome.reason = (
                f"{said} Nothing here says which title it is, so whether it "
                f"took cannot be confirmed from this end.")
            return outcome
        try:
            found = reader(outcome.title_id)
        except Exception as exc:                            # noqa: BLE001
            found = TitleOnConsole(
                detail=(f"The console could not be asked about "
                        f"{outcome.title_id} ({exc.__class__.__name__})."))
        outcome.installed_version = found.version or ""
        if found.readable:
            outcome.confirmed = True
            outcome.state = STATE_INSTALLED
            return outcome
        outcome.confirmed = False
        outcome.state = STATE_UNCONFIRMED
        where = f"{detect.GAME_ROOT}/{outcome.title_id}"
        if found.absent:
            outcome.reason = (
                f"{said} There is nothing at {where} to read, so whether it "
                f"took cannot be confirmed from this end. A package that adds "
                f"to a game already on the console leaves no folder of its "
                f"own.")
        else:
            outcome.reason = (
                f"{said} What is at {where} could not be read, so whether it "
                f"took cannot be confirmed from this end. "
                f"{found.detail}").strip()
        return outcome
    return confirm


def install_queue(actions, items, package_present, confirm=None,
                  on_progress=None, cancelled=None,
                  poll_seconds=INSTALL_POLL_SECONDS, timeout_seconds=None,
                  timeout_for=install_timeout_for,
                  sleep=time.sleep, clock=time.monotonic):
    done = []
    pending = [_queued(entry) for entry in items]
    total = len(pending)
    for index, item in enumerate(pending, start=1):
        filename, title_id, size, version = item
        if cancelled is not None and cancelled():
            return done + _not_sent(pending[index - 1:], "stopped")
        allowed = (timeout_for(size) if timeout_seconds is None
                   else timeout_seconds)
        say = _install_progress(on_progress, filename, title_id, index, total)
        say("installing")
        outcome = Installed(filename=filename, title_id=title_id,
                            expected_version=version,
                            state=STATE_UNCONFIRMED)
        try:
            install(actions, filename)
        except (UpdateError, ActionFailed) as exc:
            outcome.state = STATE_FAILED
            outcome.reason = str(exc)
        else:
            probe = getattr(confirm, "landed", None)
            ended = _wait_for_install(
                package_present, filename, poll_seconds, allowed, sleep,
                clock, cancelled,
                on_tick=lambda spent: say("waiting", spent, allowed),
                landed=(lambda: probe(outcome)) if probe else None)
            if ended == WAIT_STOPPED:
                outcome.reason = (
                    f"{filename} was still installing when this was stopped.")
            elif ended == WAIT_SILENT:
                outcome.reason = (
                    f"The console stopped answering while {filename} was "
                    f"installing, so this install could not be confirmed. It "
                    f"may still be installing on the console. Switch the "
                    f"console off and on to put its FTP server back, then "
                    f"look at what is in the packages folder.")
            elif ended == WAIT_TIMEOUT:
                outcome.reason = (
                    f"{filename} was still in the console's packages folder "
                    f"after {_minutes(allowed)}, so this install could not be "
                    f"confirmed in the time allowed. It may still be "
                    f"installing on the console. Look at the television.")
            else:
                say("checking")
                if confirm is None:
                    outcome.reason = (
                        f"{filename} was installed and the console has "
                        f"finished with it. Nothing checked whether it took, "
                        f"so it cannot be confirmed from this end.")
                else:
                    confirm(outcome)
        say("installed" if outcome.confirmed else "unconfirmed")
        done.append(outcome)
        if not outcome.confirmed and cancelled is not None and cancelled():
            return done + _not_sent(pending[index:], "stopped")
    return done


def _minutes(seconds):
    seconds = int(seconds or 0)
    if seconds < 120:
        return f"{seconds} seconds"
    return f"{round(seconds / 60)} minutes"


def _not_sent(items, why):
    reason = ("not sent: this was stopped before it got that far"
              if why == "stopped" else
              "not sent: the queue stopped before it got this far")
    return [Installed(filename=name, title_id=title or "", reason=reason,
                      state=STATE_NOT_SENT)
            for name, title, _size, _version in (_queued(entry)
                                                 for entry in items)]


WAIT_GONE = "gone"
WAIT_LANDED = "landed"
WAIT_TIMEOUT = "timeout"
WAIT_STOPPED = "stopped"
WAIT_SILENT = "silent"

CONSOLE_SILENT_SECONDS = 120.0


def _wait_for_install(package_present, filename, poll_seconds,
                      timeout_seconds, sleep, clock, cancelled=None,
                      on_tick=None, landed=None):
    started = clock()
    deadline = started + timeout_seconds
    spoke_last = started
    while True:
        try:
            present = package_present(filename)
        except Exception:                                   # noqa: BLE001
            present = None
        if present is False:
            return WAIT_GONE
        if present is None:
            if clock() - spoke_last >= CONSOLE_SILENT_SECONDS:
                return WAIT_SILENT
        else:
            spoke_last = clock()
        if landed is not None:
            try:
                if landed():
                    return WAIT_LANDED
            except Exception:                               # noqa: BLE001
                pass
        if cancelled is not None and cancelled():
            return WAIT_STOPPED
        spent = clock() - started
        if on_tick is not None:
            on_tick(spent)
        if clock() >= deadline:
            return WAIT_TIMEOUT
        sleep(poll_seconds)


def _confirm_version(outcome, installed_reader):
    if installed_reader is None or not outcome.expected_version:
        outcome.confirmed = False
        outcome.state = STATE_UNCONFIRMED
        outcome.reason = (
            f"{outcome.filename} was installed and the console has finished "
            f"with it. There is no version to check it against, so whether it "
            f"took cannot be confirmed from here.")
        return outcome
    try:
        version, detail, absent = _read_version(installed_reader,
                                                outcome.title_id)
    except Exception as exc:                                # noqa: BLE001
        version, absent = None, False
        detail = (f"The installed version could not be read from the console "
                  f"({exc.__class__.__name__}).")
    outcome.installed_version = version or ""
    if version and _same_version(version, outcome.expected_version):
        outcome.confirmed = True
        outcome.state = STATE_INSTALLED
        return outcome
    if version:
        outcome.state = STATE_FAILED
        outcome.reason = (
            f"{outcome.filename} did not install. "
            f"{outcome.expected_version} was sent to the console and "
            f"{outcome.title_id} still reports {version}.")
        return outcome
    if absent:
        outcome.state = STATE_FAILED
        outcome.reason = (
            f"{outcome.filename} did not install. "
            f"{outcome.expected_version} was sent to the console and "
            f"{outcome.title_id} has no title update on it at all.")
        return outcome
    outcome.state = STATE_UNCONFIRMED
    outcome.reason = (
        f"{outcome.filename} was sent and the console has finished with it. "
        f"The version {outcome.title_id} reports could not be read, so "
        f"whether {outcome.expected_version} went on is not known. "
        f"{detail}").strip()
    return outcome


def _read_version(installed_reader, title_id):
    answer = installed_reader(title_id)
    if isinstance(answer, tuple):
        parts = list(answer) + [None] * (3 - len(answer))
        return parts[0], parts[1] or "", bool(parts[2])
    return answer, "", False


def _same_version(candidate, wanted):
    try:
        return compare_versions(candidate, wanted) == 0
    except ValueError:
        return str(candidate).strip() == str(wanted).strip()


INSTALL_NOTICE = (
    "The console is installing now. Look at the television: it shows the "
    "install, and you press O on the console when it has finished. More than "
    "one queues up behind the first, so one press at the end covers them "
    "all.\n\n"
    "If nothing appears within a few seconds, the files are still there. "
    "Open Package Manager on the console, then Install Package Files, and "
    "pick them from the list.")
