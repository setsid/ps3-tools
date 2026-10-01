import re
from dataclasses import dataclass, field

from ps3diag import collectors, parsers, regioncodes

TITLE_ID = re.compile(r"^[A-Z]{4}\d{5}$")

GAME_FOLDERS = tuple(name for name in collectors.GAME_FOLDERS
                     if name != "PKG")

DEVICES = ("dev_hdd0",)

GAME_ROOT = "/dev_hdd0/game"
PACKAGES_FOLDER = "/dev_hdd0/packages"

MAX_TITLES = 60

INSTALLED = "installed"
DISC_IMAGE = "disc image"
FOLDER_GAME = "folder game"
PACKAGE = "package"

IMAGE_SUFFIXES = (".iso", ".bin", ".img", ".mdf", ".cso")

CONTENT_ID = re.compile(
    r"^[A-Z]{2}\d{4}-([A-Z]{4}\d{5})_\d{2}-[A-Za-z0-9_]+$")

_CONTENT_ID_START = re.compile(r"^[A-Z]{2}\d{4}-([A-Z]{4}\d{5})_\d{2}-")


@dataclass
class Place:
    where: str = ""
    path: str = ""
    name: str = ""
    size: int = 0
    device: str = ""
    folder: str = ""
    holds_game: bool = None

    @property
    def is_image(self):
        return self.where == DISC_IMAGE


@dataclass
class Title:
    title_id: str = ""
    name: str = ""
    places: list = field(default_factory=list)

    def where(self, kind):
        return [place for place in self.places if place.where == kind]

    @property
    def installed(self):
        return any(place.holds_game is not False
                   for place in self.where(INSTALLED))

    @property
    def images(self):
        return self.where(DISC_IMAGE)

    @property
    def folder_games(self):
        return self.where(FOLDER_GAME)

    @property
    def packages(self):
        return self.where(PACKAGE)

    @property
    def region(self):
        return regioncodes.describe_title_id(self.title_id)["region"]

    @property
    def platform(self):
        return regioncodes.describe_title_id(self.title_id)["platform"]

    @property
    def display_name(self):
        return self.name or self.title_id


@dataclass
class Inventory:
    titles: dict = field(default_factory=dict)
    entries: list = field(default_factory=list)
    unnamed: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    listings: dict = field(default_factory=dict)
    game_root_unknown: bool = False

    def get(self, title_id):
        return self.titles.get(_clean(title_id))

    def installed_ids(self):
        return sorted(key for key, title in self.titles.items()
                      if title.installed)

    def mark_empty(self, title_id, empty=True):
        title = self.get(title_id)
        if title is None:
            return False
        for place in title.where(INSTALLED):
            place.holds_game = not empty
        return True

    def empty_folders(self):
        return sorted(key for key, title in self.titles.items()
                      if title.where(INSTALLED)
                      and all(place.holds_game is False
                              for place in title.where(INSTALLED)))

    def installed_places(self):
        return [place for title in self.titles.values()
                for place in title.where(INSTALLED)]

    def is_installed(self, title_id):
        title = self.get(title_id)
        return bool(title and title.installed)

    def name_for(self, title_id):
        title = self.get(title_id)
        return (title.name or None) if title else None

    def names(self):
        return {key: title.name for key, title in self.titles.items()
                if title.name}


def _clean(title_id):
    return str(title_id or "").strip().upper()


def _add(inventory, title_id, place, name=""):
    title_id = _clean(title_id)
    if not title_id:
        return None
    title = inventory.titles.get(title_id)
    if title is None:
        title = Title(title_id=title_id)
        inventory.titles[title_id] = title
    title.places.append(place)
    if name and not title.name:
        title.name = name
    return title


_ID_ANYWHERE = re.compile(
    r"(?i)[\[(\s\-_]*\b[A-Z]{4}[-_]?\d{5}\b[\])\s\-_]*")
_EXTENSION = re.compile(r"(?i)\.(iso|bin|img|mdf|cso|pkg)$")
_SPACES = re.compile(r"\s+")


def name_in(entry_name, title_id=""):
    text = _EXTENSION.sub("", entry_name or "").strip()
    trimmed = _SPACES.sub(" ", _ID_ANYWHERE.sub(" ", text)).strip(" -_.[]()")
    if not trimmed:
        return ""
    if regioncodes.find_title_id(trimmed):
        return ""
    return "" if trimmed.upper() == _clean(title_id) else trimmed


def title_id_in_package(name):
    match = _CONTENT_ID_START.match(str(name or "").strip().upper())
    return match.group(1) if match else ""


def is_image(entry):
    if entry.get("kind") not in (None, "file"):
        return False
    return (entry.get("name") or "").lower().endswith(IMAGE_SUFFIXES)


def installed(lister):
    found = Inventory()
    _read_installed(lister, found)
    return found


def read(lister, devices=None, folders=None, packages=True):
    found = Inventory()
    _read_installed(lister, found)
    _read_game_folders(lister, found, devices, folders)
    if packages:
        _read_packages(lister, found)
    return found


def _read_installed(lister, found):
    try:
        listing = lister.list_dir(GAME_ROOT + "/")
    except Exception as exc:                                # noqa: BLE001
        if _is_refusal(exc):
            found.notes.append(
                f"There is no {GAME_ROOT} folder on this console, so nothing "
                f"is installed to the hard drive yet.")
        else:
            found.game_root_unknown = True
            found.notes.append(
                f"The console stopped answering while {GAME_ROOT} was being "
                f"read, so this list may be incomplete. Check it is still "
                f"switched on, then try again. ({exc.__class__.__name__})")
        return
    entries, unparsed = parsers.parse_ftp_list(listing)
    if unparsed:
        found.notes.append(
            f"{len(unparsed)} line(s) of the {GAME_ROOT} listing were in a "
            f"format this tool does not recognise and were skipped.")
    folders = [entry for entry in entries
               if entry.get("kind") == "directory"
               and TITLE_ID.match((entry.get("name") or "").upper())]
    if len(folders) > MAX_TITLES:
        found.notes.append(
            f"This console has {len(folders)} games installed. The first "
            f"{MAX_TITLES} were checked.")
        folders = folders[:MAX_TITLES]
    for entry in folders:
        name = entry.get("name") or ""
        title_id = name.upper()
        _add(found, title_id,
             Place(where=INSTALLED, path=f"{GAME_ROOT}/{name}", name=name,
                   device="dev_hdd0", folder="game"))


def _read_game_folders(lister, found, devices=None, folders=None):
    for device in devices or DEVICES:
        device = str(device).strip("/")
        if not device:
            continue
        for folder in (folders or GAME_FOLDERS):
            path = f"/{device}/{folder}"
            try:
                listing = lister.list_dir(path + "/")
            except Exception:                               # noqa: BLE001
                continue
            try:
                entries, _unparsed = parsers.parse_ftp_list(listing)
            except Exception:                               # noqa: BLE001
                continue
            found.listings[path] = {}
            for entry in entries[:collectors.MAX_GAME_ENTRIES]:
                name = entry.get("name") or ""
                if name in (".", ".."):
                    continue
                row = dict(entry)
                row["device"] = device
                row["folder"] = folder
                found.entries.append(row)
                found.listings[path][name.lower()] = entry.get("size") or 0
                _place_entry(found, row, device, folder, path)


def _place_entry(found, row, device, folder, path):
    name = row.get("name") or ""
    title_id = regioncodes.find_title_id(name)
    if title_id is None:
        if is_image(row):
            found.unnamed.append(row)
        return
    where = DISC_IMAGE if is_image(row) else FOLDER_GAME
    _add(found, title_id,
         Place(where=where, path=f"{path}/{name}", name=name,
               size=row.get("size") or 0, device=device, folder=folder),
         name=name_in(name, title_id))


def _read_packages(lister, found):
    try:
        listing = lister.list_dir(PACKAGES_FOLDER + "/")
    except Exception:                                       # noqa: BLE001
        return
    try:
        entries, _unparsed = parsers.parse_ftp_list(listing)
    except Exception:                                       # noqa: BLE001
        return
    for entry in entries:
        name = entry.get("name") or ""
        if name in (".", "..") or entry.get("kind") == "directory":
            continue
        title_id = title_id_in_package(name)
        if not title_id:
            continue
        _add(found, title_id,
             Place(where=PACKAGE, path=f"{PACKAGES_FOLDER}/{name}",
                   name=name, size=entry.get("size") or 0,
                   device="dev_hdd0", folder="packages"))


def _is_refusal(exc):
    return exc.__class__.__name__ == "error_perm"
