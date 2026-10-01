import errno
import ftplib
import hashlib
import json
import os
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime

from ps3diag import config
from ps3diag.parsers import parse_ftp_list
from ps3diag.regioncodes import describe_name, find_title_id

from . import inventory, titles

HOME_ROOT = "/dev_hdd0/home"

USER_DIR = re.compile(r"^\d{8}$")

MAX_USERS = 16
MAX_SAVES_PER_USER = 400

MAX_SAVE_FILE_BYTES = 32 * 1024 * 1024

NO_RESTORE_NOTICE = (
    "This is a copy. It cannot be put back. PS3 saves are "
    "normally locked to the console and the account that made them, so "
    "copying these files on to a console does not restore them. Keep them "
    "for safekeeping and for reading on a PC. Nothing on the console was "
    "changed, moved or deleted to make this copy."
)

NO_READER = (
    "This connection cannot fetch save files, so nothing was copied. The "
    "list of saves above is still correct. Tell whoever gave you this "
    "program that the save transport is not switched on in this build."
)

NOTHING_PICKED = (
    "Nothing was ticked, so there was nothing to copy. Tick a user to take "
    "all of their saves, or tick individual saves."
)

NO_HOME = (
    "This console has no /dev_hdd0/home folder, which is where the PS3 keeps "
    "every user's saves. That normally means no user profile has been created "
    "on it yet. Switch the console on, let it reach the main menu, and try "
    "again."
)

NO_SAVEDATA = (
    "This user has no savedata folder yet, so they have no saves to copy. "
    "That is normal for a profile that has never played a game."
)

UNREADABLE_SAVE = (
    "The console refused to list this save folder, so what is inside it is "
    "not known and it was not copied."
)


def _reason(exc):
    text = str(exc).strip()
    return text or exc.__class__.__name__


def _lost_console(where, exc):
    return (f"The console stopped answering while {where} was being read, so "
            f"this list may be incomplete. Anything found before that is "
            f"kept. Check it is still switched on, still on the main menu and "
            f"still on the network, then try again. ({_reason(exc)})")


@dataclass
class SaveFile:
    name: str = ""
    path: str = ""
    size: int = 0


@dataclass
class SaveFolder:
    user_id: str = ""
    folder: str = ""
    path: str = ""
    title_id: str = None
    game_name: str = None
    region: str = None
    platform: str = None
    files: list = field(default_factory=list)
    listed: bool = False
    note: str = None

    @property
    def key(self):
        return f"{self.user_id}/{self.folder}"

    @property
    def readable(self):
        return self.note is None

    @property
    def display_name(self):
        return self.game_name or self.folder

    @property
    def named(self):
        return self.game_name is not None

    @property
    def size_known(self):
        return self.listed

    @property
    def total_bytes(self):
        return sum(item.size for item in self.files) if self.listed else 0


@dataclass
class SaveUser:
    user_id: str = ""
    path: str = ""
    savedata_path: str = ""
    saves: list = field(default_factory=list)
    note: str = None

    @property
    def total_bytes(self):
        return sum(save.total_bytes for save in self.saves)

    @property
    def size_known(self):
        return all(save.size_known for save in self.saves)


@dataclass
class Survey:
    users: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    inventory: dict = field(default_factory=dict)

    def note(self, text):
        if text and text not in self.notes:
            self.notes.append(text)

    def problem(self, text):
        self.note(text)
        if text and text not in self.errors:
            self.errors.append(text)

    @property
    def complete(self):
        return not self.errors

    @property
    def saves(self):
        return [save for user in self.users for save in user.saves]

    @property
    def save_count(self):
        return len(self.saves)

    @property
    def total_bytes(self):
        return sum(save.total_bytes for save in self.saves)

    @property
    def size_known(self):
        return all(save.size_known for save in self.saves)

    def find(self, key):
        for save in self.saves:
            if save.key == key:
                return save
        return None


def build_inventory(lister):
    return inventory.read(lister, packages=False).names()


def name_for(title_id, inventory=None):
    if not title_id:
        return None
    entry = titles.config_for(title_id)
    if entry and entry.get("name"):
        return entry["name"]
    return (inventory or {}).get(title_id.upper())


def describe_folder(user_id, folder, inventory=None):
    title_id = find_title_id(folder)
    info = describe_name(folder)
    return SaveFolder(
        user_id=user_id,
        folder=folder,
        path=f"{HOME_ROOT}/{user_id}/savedata/{folder}",
        title_id=title_id,
        game_name=name_for(title_id, inventory),
        region=info.get("region"),
        platform=info.get("platform"),
    )


def survey(lister, inventory=None):
    report = Survey()
    try:
        _walk_home(lister, report)
    except ftplib.error_perm:
        report.note(NO_HOME)
    except Exception as exc:                                # noqa: BLE001
        report.problem(_lost_console(HOME_ROOT, exc))

    try:
        report.inventory = (build_inventory(lister) if inventory is None
                            else dict(inventory))
    except Exception:                                       # noqa: BLE001
        report.inventory = {}
    _apply_names(report)
    return report


def _apply_names(report):
    for save in report.saves:
        if save.game_name is None:
            save.game_name = name_for(save.title_id, report.inventory)


def _walk_home(lister, report):
    entries, unparsed = parse_ftp_list(lister.list_dir(HOME_ROOT + "/"))
    if unparsed:
        report.problem(f"{len(unparsed)} line(s) of the {HOME_ROOT} listing "
                       f"were in a format this tool does not recognise and "
                       f"were skipped, so a user profile may have been missed.")
    names = sorted({entry["name"] for entry in entries
                    if entry.get("kind") == "directory"
                    and USER_DIR.match(entry.get("name", ""))})
    if not names:
        report.note("No user profiles were found on this console, so there "
                    "are no saves to copy.")
        return
    if len(names) > MAX_USERS:
        report.problem(f"This console lists {len(names)} user profiles, which "
                       f"is more than expected. Only the first {MAX_USERS} "
                       f"were looked at.")
        names = names[:MAX_USERS]

    for user_id in names:
        user = SaveUser(user_id=user_id,
                        path=f"{HOME_ROOT}/{user_id}",
                        savedata_path=f"{HOME_ROOT}/{user_id}/savedata")
        report.users.append(user)
        try:
            _walk_user(lister, report, user)
        except ftplib.error_perm:
            user.note = NO_SAVEDATA
        except Exception as exc:                            # noqa: BLE001
            user.note = ("The console stopped answering while this user's "
                         "saves were being read, so some of them may be "
                         "missing.")
            report.problem(_lost_console(user.savedata_path, exc))
            return


def _walk_user(lister, report, user):
    entries, unparsed = parse_ftp_list(
        lister.list_dir(user.savedata_path + "/"))
    if unparsed:
        report.problem(f"{len(unparsed)} line(s) of user {user.user_id}'s "
                       f"savedata listing were in a format this tool does not "
                       f"recognise and were skipped, so a save may have been "
                       f"missed.")
    folders = sorted({entry.get("name", "") for entry in entries
                      if entry.get("kind") == "directory"
                      and entry.get("name", "") not in (".", "..")})
    if len(folders) > MAX_SAVES_PER_USER:
        report.problem(f"User {user.user_id} has {len(folders)} save folders, "
                       f"which is more than expected. Only the first "
                       f"{MAX_SAVES_PER_USER} were looked at.")
        folders = folders[:MAX_SAVES_PER_USER]

    for folder in folders:
        user.saves.append(describe_folder(user.user_id, folder,
                                          report.inventory))

    if not user.saves and user.note is None:
        user.note = ("This user's savedata folder is empty, so they have no "
                     "saves to copy.")


def read_files(lister, save):
    if save.listed:
        return None
    save.note = None
    ask = getattr(lister, "list_dir", None)
    if ask is None:
        save.note = UNREADABLE_SAVE
        return "refused"
    try:
        listing = ask(save.path + "/")
    except ftplib.error_perm:
        save.note = UNREADABLE_SAVE
        return "refused"
    except Exception:                                       # noqa: BLE001
        save.note = ("The console stopped answering before this save could be "
                     "opened, so what is inside it is not known.")
        return "lost"
    entries, _unparsed = parse_ftp_list(listing)
    files = []
    for entry in entries:
        name = entry.get("name", "")
        if not name or name in (".", ".."):
            continue
        if entry.get("kind") != "file":
            continue
        files.append(SaveFile(name=name,
                              path=f"{save.path}/{name}",
                              size=int(entry.get("size") or 0)))
    files.sort(key=lambda item: item.name.lower())
    save.files = files
    save.listed = True
    return None


@dataclass
class CopiedFile:
    name: str = ""
    source: str = ""
    stored: str = ""
    size: int = 0
    sha256: str = ""


@dataclass
class SaveResult:
    key: str = ""
    user_id: str = ""
    folder: str = ""
    display_name: str = ""
    title_id: str = None
    source: str = ""
    files: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    note: str = None

    @property
    def complete(self):
        return not self.skipped and self.note is None and bool(self.files)

    @property
    def bytes_copied(self):
        return sum(item.size for item in self.files)


@dataclass
class Backup:
    folder: str = ""
    zip_path: str = None
    saves: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    started: str = ""
    finished: str = ""
    cancelled: bool = False
    complete: bool = True

    def note(self, text):
        if text and text not in self.notes:
            self.notes.append(text)

    @property
    def files_copied(self):
        return sum(len(save.files) for save in self.saves)

    @property
    def bytes_copied(self):
        return sum(save.bytes_copied for save in self.saves)

    @property
    def ok(self):
        return (bool(self.zip_path) and self.files_copied > 0
                and self.complete)


def destination_for(when=None, base=None):
    when = when or datetime.now()
    root = base or config.desktop_dir()
    return os.path.join(root, "PS3 Tools saves", when.strftime("%Y-%m-%d"))


def _emit(progress, **event):
    if progress is None:
        return
    try:
        progress(event)
    except Exception:                                       # noqa: BLE001
        pass


def _safe_component(text):
    cleaned = re.sub(r"[^A-Za-z0-9 ._@()\[\]+-]", "_", text or "")
    cleaned = cleaned.replace("..", "__").strip(" .")
    return cleaned or "unnamed"


def back_up(lister, selection, destination=None, save_reader=None,
            progress=None, cancelled=None, when=None):
    when = when or datetime.now()
    result = Backup(started=when.isoformat(timespec="seconds"))
    selection = list(selection or [])

    if not selection:
        result.note(NOTHING_PICKED)
        result.finished = result.started
        return result

    if save_reader is None:
        save_reader = getattr(lister, "download_save_bytes", None)
    if save_reader is None:
        result.note(NO_READER)
        result.finished = result.started
        return result

    result.folder = destination or destination_for(when)
    try:
        os.makedirs(result.folder, exist_ok=True)
    except OSError as exc:
        result.note(f"The folder for these saves could not be made. "
                    f"{_disk_advice(exc)} ({_reason(exc)})")
        result.finished = datetime.now().isoformat(timespec="seconds")
        return result

    name = f"PS3 saves {when.strftime('%Y-%m-%d %H%M%S')}.zip"
    path = os.path.join(result.folder, name)
    archive = None
    try:
        archive = zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED)
        result.zip_path = path
        _copy_all(lister, archive, selection, save_reader, result, progress,
                  cancelled)
        result.finished = datetime.now().isoformat(timespec="seconds")
        _write_manifest(archive, result)
    except OSError as exc:
        result.complete = False
        result.note(f"Copying stopped because the file could not be written. "
                    f"{_disk_advice(exc)} ({_reason(exc)})")
    except Exception as exc:                                # noqa: BLE001
        result.complete = False
        result.note(f"Copying stopped unexpectedly and what had already been "
                    f"copied has been kept. ({_reason(exc)})")
    finally:
        if archive is not None:
            try:
                archive.close()
            except Exception:                               # noqa: BLE001
                pass

    if not result.finished:
        result.finished = datetime.now().isoformat(timespec="seconds")
    return result


def _disk_advice(exc):
    if getattr(exc, "errno", None) == errno.ENOSPC:
        return ("This PC has run out of disk space. Free some space on the "
                "drive your Desktop is on and try again.")
    return ("Check there is space on this PC and that the Desktop folder can "
            "be written to.")


def _copy_all(lister, archive, selection, save_reader, result, progress,
              cancelled):
    total = len(selection)
    for index, save in enumerate(selection):
        if cancelled is not None and cancelled():
            result.cancelled = True
            result.note("Stopped before the rest of the saves were copied. "
                        "Everything copied up to that point is in the file.")
            return
        entry = SaveResult(key=save.key, user_id=save.user_id,
                           folder=save.folder,
                           display_name=save.display_name,
                           title_id=save.title_id, source=save.path)
        result.saves.append(entry)

        opened = read_files(lister, save)
        _emit(progress, kind="save_start", index=index, total=total,
              key=save.key, name=save.display_name,
              files=len(save.files), bytes=save.total_bytes)
        if opened == "lost":
            entry.note = save.note
            _emit(progress, kind="save_done", index=index, total=total,
                  key=save.key, copied=0, note=entry.note)
            result.note("The console stopped answering, so this save and the "
                        "ones after it were not copied. Everything copied "
                        "before it is in the file. Check the console is still "
                        "switched on and on the network, then run this again.")
            return

        if save.note is not None:
            entry.note = save.note
            _emit(progress, kind="save_done", index=index, total=total,
                  key=save.key, copied=0, note=entry.note)
            continue
        if not save.files:
            entry.note = "This save folder is empty, so nothing was copied."
            _emit(progress, kind="save_done", index=index, total=total,
                  key=save.key, copied=0, note=entry.note)
            continue

        lost = _copy_one(archive, save, entry, save_reader, result, progress,
                         index, total, cancelled)
        _emit(progress, kind="save_done", index=index, total=total,
              key=save.key, copied=len(entry.files), note=entry.note)
        if lost:
            result.note("The console stopped answering, so the saves after "
                        "this one were not copied. Everything copied before "
                        "it is in the file. Check the console is still "
                        "switched on and on the network, then run this again.")
            return
    return


def _copy_one(archive, save, entry, save_reader, result, progress, index,
              total, cancelled):
    base = f"{_safe_component(save.user_id)}/{_safe_component(save.folder)}"
    done_bytes = 0
    for position, item in enumerate(save.files):
        if cancelled is not None and cancelled():
            entry.skipped.append((item.name, "stopped before this file"))
            continue
        if item.size > MAX_SAVE_FILE_BYTES:
            entry.skipped.append(
                (item.name, f"larger than {MAX_SAVE_FILE_BYTES // (1024*1024)} "
                            f"MB, which is not a size a save file should be"))
            continue
        try:
            blob = save_reader(item.path)
        except ftplib.error_perm as exc:
            entry.skipped.append((item.name,
                                  f"the console refused it ({_reason(exc)})"))
            continue
        except Exception as exc:                            # noqa: BLE001
            entry.skipped.append((item.name,
                                  f"the console stopped answering "
                                  f"({_reason(exc)})"))
            entry.note = ("The console stopped answering part way through "
                          "this save, so it is incomplete.")
            return True
        blob = bytes(blob or b"")
        stored = f"{base}/{_safe_component(item.name)}"
        archive.writestr(stored, blob)
        entry.files.append(CopiedFile(
            name=item.name, source=item.path, stored=stored, size=len(blob),
            sha256=hashlib.sha256(blob).hexdigest()))
        done_bytes += len(blob)
        _emit(progress, kind="file", index=index, total=total, key=save.key,
              name=save.display_name, file=item.name,
              done_files=position + 1, total_files=len(save.files),
              done_bytes=done_bytes, total_bytes=save.total_bytes)
    return False


MANIFEST_JSON = "manifest.json"
MANIFEST_TEXT = "manifest.txt"
READ_ME = "read me first.txt"


def manifest(result):
    return {
        "tool": "PS3 Tools by setsid",
        "what_this_is": "A copy of PS3 save data. Read only.",
        "restore": NO_RESTORE_NOTICE,
        "started": result.started,
        "finished": result.finished,
        "files_copied": result.files_copied,
        "bytes_copied": result.bytes_copied,
        "hash": "sha256",
        "notes": list(result.notes),
        "saves": [
            {
                "user": save.user_id,
                "folder": save.folder,
                "game": save.display_name,
                "title_id": save.title_id,
                "from": save.source,
                "note": save.note,
                "not_copied": [{"file": name, "why": why}
                               for name, why in save.skipped],
                "files": [
                    {
                        "file": item.name,
                        "from": item.source,
                        "in_this_zip": item.stored,
                        "bytes": item.size,
                        "sha256": item.sha256,
                    }
                    for item in save.files
                ],
            }
            for save in result.saves
        ],
    }


def manifest_text(result):
    lines = [
        "PS3 Tools by setsid: save data copy",
        "",
        NO_RESTORE_NOTICE,
        "",
        f"Started:  {result.started}",
        f"Finished: {result.finished}",
        f"Copied:   {result.files_copied} file(s), "
        f"{result.bytes_copied} bytes",
        "",
    ]
    for save in result.saves:
        lines.append(f"{save.display_name}")
        lines.append(f"    user {save.user_id}, folder {save.folder}")
        lines.append(f"    from {save.source}")
        if save.note:
            lines.append(f"    {save.note}")
        for item in save.files:
            lines.append(f"    {item.name}  {item.size} bytes  "
                         f"sha256 {item.sha256}")
        for name, why in save.skipped:
            lines.append(f"    {name}  NOT COPIED: {why}")
        lines.append("")
    if result.notes:
        lines.append("Notes")
        for note in result.notes:
            lines.append(f"    {note}")
        lines.append("")
    return "\n".join(lines)


def _write_manifest(archive, result):
    archive.writestr(MANIFEST_JSON,
                     json.dumps(manifest(result), indent=2, sort_keys=False))
    archive.writestr(MANIFEST_TEXT, manifest_text(result))
    archive.writestr(READ_ME, NO_RESTORE_NOTICE + "\n\nmanifest.txt lists "
                              "every file in this zip, where on the console it "
                              "came from, and a checksum for it.\n")
