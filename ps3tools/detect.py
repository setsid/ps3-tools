import ftplib
from dataclasses import dataclass, field

from ps3diag import isoid
from ps3diag.parsers import parse_ftp_list

from . import inventory, titles

GAME_ROOT = inventory.GAME_ROOT
TITLE_DIR = inventory.TITLE_ID
MAX_TITLE_DIRS = inventory.MAX_TITLES

READY = "ready"
NO_UPDATE = "no_update"
NOT_FOUND = "not_found"
UNKNOWN_VARIANT = "unknown_variant"

COD_MARKERS = frozenset({"t6_ps3f.self", "t6mp_ps3f.self", "default_mp.self"})

PARAM_SFO = ("{path}/PARAM.SFO", "{path}/USRDIR/PARAM.SFO")

NO_VERSION = "The installed title update version could not be read."

NO_READER = (f"{NO_VERSION} This connection has no way to fetch PARAM.SFO "
             f"from the title's folder, and the only other evidence is the "
             f"hash of Sony's update package, which is not on the console.")


TITLES = titles.TITLES


@dataclass
class Installation:
    title_id: str = None
    title_key: str = None
    name: str = None
    short: str = None
    region: str = None
    path: str = None
    usrdir: str = None
    state: str = NOT_FOUND
    files: list = field(default_factory=list)
    expected: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    tu_version: str = None
    tu_detail: str = None
    config: dict = None
    verified: bool = False
    candidate_keys: tuple = ()
    untested: bool = False

    @property
    def ready(self):
        return self.state == READY


@dataclass
class Report:
    installations: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def for_title(self, key):
        key = _title_key(key)
        if key is None:
            return []
        found = [item for item in self.installations if item.title_key == key]
        found += [item for item in self.installations
                  if item.title_key is None and key in item.candidate_keys]
        return found or [_absent(key)]


def find_installations(lister, param_sfo_reader=None):
    report = Report()
    if param_sfo_reader is None:
        param_sfo_reader = getattr(lister, "download_bytes", None)
    try:
        _walk(lister, report, param_sfo_reader)
    except Exception as exc:                                # noqa: BLE001
        report.note(f"The console stopped answering while it was being "
                    f"checked, so this list may be incomplete. Check it is "
                    f"still switched on and still on the network, then try "
                    f"again. ({_reason(exc)})")
    return report


def _walk(lister, report, param_sfo_reader):
    found = inventory.installed(lister)
    report.notes.extend(found.notes)
    if found.game_root_unknown:
        return

    for place in found.installed_places():
        name = place.name
        try:
            installation = _examine(lister, name, param_sfo_reader)
        except ftplib.error_perm:
            continue
        except Exception as exc:                            # noqa: BLE001
            report.note(f"The console stopped answering while "
                        f"{GAME_ROOT}/{name} was being read, so this list may "
                        f"be incomplete. Anything found before that is kept. "
                        f"Check the console is still switched on and on the "
                        f"network, then try again. ({_reason(exc)})")
            break
        if installation is not None:
            report.installations.append(installation)
            _note_installation(report, installation)

    unknown = [item.title_id for item in report.installations
               if item.state == UNKNOWN_VARIANT]
    if unknown:
        report.note(_unknown_variants_note(unknown))

    if not report.installations:
        report.note("No Call of Duty installation was found in "
                    "/dev_hdd0/game on this console.")


def _examine(lister, folder, param_sfo_reader):
    title_id = folder.upper()
    path = f"{GAME_ROOT}/{folder}"
    usrdir = f"{path}/USRDIR"
    config = titles.config_for(title_id)
    barred = title_id in titles.NOT_A_TITLE

    files = _list_usrdir(lister, usrdir)

    if config is None:
        candidates = titles.keys_for_files(
            item["name"] for item in (files or []))
        if barred:
            candidates = ()
        elif not candidates:
            return None
        if len(candidates) == 1:
            config = TITLES[candidates[0]]
        else:
            return Installation(
                title_id=title_id, path=path, usrdir=usrdir,
                state=UNKNOWN_VARIANT, files=files or [],
                candidate_keys=candidates,
                tu_detail=("The files here could belong to more than one "
                           "game."))

    untested = not titles.is_recognised(title_id)
    sku = titles.sku_for(title_id) or {}
    expected = [record["name"] for record in config["binaries"]]
    present = {item["name"] for item in (files or [])}
    missing = [name for name in expected if name not in present]

    if files is None:
        state = NO_UPDATE
        tu_version, tu_detail = None, (
            "There is no USRDIR in this title's folder, which means the title "
            "update has not been installed yet.")
    else:
        state = READY if not missing else NO_UPDATE
        tu_version, tu_detail = _title_update(param_sfo_reader, path)

    return Installation(
        title_id=title_id, title_key=config["key"], name=config["name"],
        short=config["short"], region=sku.get("region"), path=path,
        usrdir=usrdir, state=state, files=files or [], expected=expected,
        missing=missing, tu_version=tu_version, tu_detail=tu_detail,
        config=config, untested=untested,
        verified=titles.is_verified(title_id) and not untested)


def _list_usrdir(lister, usrdir):
    try:
        listing = lister.list_dir(usrdir + "/")
    except ftplib.error_perm:
        return None
    entries, _unparsed = parse_ftp_list(listing)
    return [{"name": entry["name"], "kind": entry["kind"],
             "size": entry["size"], "modified": entry["modified"]}
            for entry in entries]


def _looks_like_cod(files):
    return bool(titles.keys_for_files(
        item["name"] for item in (files or [])))


def _title_update(param_sfo_reader, path):
    if param_sfo_reader is None:
        return None, NO_READER
    reason = None
    for candidate in (name.format(path=path) for name in PARAM_SFO):
        try:
            data = param_sfo_reader(candidate)
        except Exception as exc:                            # noqa: BLE001
            reason = reason or f"{candidate}: {_reason(exc)}"
            continue
        fields, parse_reason = isoid.parse_param_sfo(data)
        version = isoid._normalise_version(fields.get("APP_VER"))
        if version:
            return version, (f"Read from APP_VER in {candidate}, which the "
                             f"console rewrites when a title update is "
                             f"installed.")
        reason = (f"{candidate}: "
                  f"{parse_reason or 'PARAM.SFO carries no APP_VER'}")
    return None, f"{NO_VERSION} ({reason})"


def _note_installation(report, installation):
    if installation.state == UNKNOWN_VARIANT:
        return
    if not installation.verified and installation.state in (READY, NO_UPDATE):
        report.note(f"{installation.short} ({installation.title_id}) is a "
                    f"release nobody has confirmed this fix on yet. It will "
                    f"be tried, and if the files will not open the tool will "
                    f"say so and change nothing.")
    if installation.state == NO_UPDATE and installation.missing:
        report.note(f"{installation.short} ({installation.title_id}) has a "
                    f"USRDIR, but "
                    f"{_and_list(installation.missing)} is not in it.")


def _unknown_variants_note(title_ids):
    if len(title_ids) == 1:
        holds = "holds files that could belong to more than one game"
        them = "it"
    else:
        holds = "hold files that could belong to more than one game"
        them = "they"
    return (f"{_and_list(title_ids)} {holds}, so {them} will be left alone.")


def _absent(key):
    config = titles.TITLES[key]
    expected = [record["name"] for record in config["binaries"]]
    return Installation(
        title_key=key, name=config["name"], short=config["short"],
        state=NOT_FOUND, expected=expected, missing=list(expected),
        config=config,
        tu_detail="No installation of this title was found on the console.")


def _title_key(key):
    if not isinstance(key, str):
        return None
    key = key.strip()
    if key in titles.TITLES:
        return key
    return titles.KNOWN_TITLE_IDS.get(key.upper())


def _and_list(names):
    names = list(names)
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _reason(exc):
    text = str(exc).strip()
    return text or exc.__class__.__name__
