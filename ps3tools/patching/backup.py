import datetime
import hashlib
import json
import os

from .ftpwrite import TransferFailed, sha1_of_file

FOLDER_NAME = "PS3 Tools backups"

MANIFEST_NAME = "backup-contents.json"
MANIFEST_FORMAT = 1


class BackupFailed(Exception):
    pass


def desktop():
    home = os.path.expanduser("~")
    candidate = os.path.join(home, "Desktop")
    return candidate if os.path.isdir(candidate) else home


def folder_for(title_id, root=None, when=None):
    when = when or datetime.datetime.now()
    base = os.path.join(root or desktop(), FOLDER_NAME,
                        f"{title_id.upper()} {when:%Y-%m-%d}")
    candidate = base
    index = 2
    while os.path.exists(candidate):
        candidate = f"{base} ({index})"
        index += 1
    return candidate


class Backup:
    def __init__(self, folder, title_id, usrdir="", taken=None, problem=""):
        self.folder = folder
        self.title_id = (title_id or "").upper()
        self.usrdir = usrdir
        self.taken = taken
        self.problem = problem
        self.entries = []

    @property
    def label(self):
        name = os.path.basename(self.folder.rstrip(os.sep)) or self.folder
        return f"{name} ({self.taken_text})" if self.taken else name

    @property
    def taken_text(self):
        if not self.taken:
            return "date not recorded"
        return self.taken.strftime("%d %B %Y at %H:%M")

    def __len__(self):
        return len(self.entries)

    @property
    def names(self):
        return [entry["name"] for entry in self.entries]

    def entry_for(self, name):
        for entry in self.entries:
            if entry["name"] == name:
                return entry
        return None


def make(writer, usrdir, names, folder, progress=None, reread=True,
         title_id=None, when=None):
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        raise BackupFailed(
            f"The backup folder could not be created at {folder} ({exc}). "
            f"Nothing has been changed on the console. Check there is room on "
            f"the disk and that the Desktop is writable.")

    backup = Backup(folder, title_id or _title_id_from(usrdir), usrdir,
                    when or datetime.datetime.now())
    for index, name in enumerate(names):
        remote = f"{usrdir}/{name}"
        local = os.path.join(folder, name)
        if progress:
            progress({"stage": "backup", "file": name, "done": index,
                      "total": len(names),
                      "message": f"copying {name} to the backup folder"})
        try:
            pulled = writer.retrieve(
                remote, local,
                on_block=(lambda sent, total, _name=name, _i=index:
                          progress and progress(
                              {"stage": "backup", "file": _name, "done": _i,
                               "total": len(names), "bytes": sent,
                               "of": total,
                               "message": f"copying {_name}"})))
        except TransferFailed as exc:
            raise BackupFailed(f"{name} could not be copied off the console. "
                               f"{exc} Nothing has been changed.")
        except OSError as exc:
            raise BackupFailed(
                f"{name} could not be written to {folder} ({exc}). Nothing "
                f"has been changed on the console.")
        except Exception as exc:
            raise BackupFailed(
                f"{name} could not be copied off the console "
                f"({exc.__class__.__name__}: {exc}). Nothing has been "
                f"changed.")

        try:
            on_disk = os.path.getsize(local)
            disk_hash = sha1_of_file(local)
        except OSError as exc:
            raise BackupFailed(
                f"The copy of {name} could not be read back from {folder} "
                f"({exc}). Nothing has been changed on the console.")
        if on_disk != pulled["bytes"] or disk_hash != pulled["sha1"]:
            raise BackupFailed(
                f"The copy of {name} on this computer does not match what "
                f"came off the console ({pulled['bytes']} bytes in, "
                f"{on_disk} bytes on disk). The disk may be full. Nothing "
                f"has been changed on the console.")

        if reread:
            if progress:
                progress({"stage": "backup", "file": name, "done": index,
                          "total": len(names),
                          "message": f"checking the backup of {name}"})
            try:
                again = writer.retrieve_bytes(remote)
            except Exception as exc:
                raise BackupFailed(
                    f"The backup of {name} could not be checked against the "
                    f"console ({exc.__class__.__name__}: {exc}). Nothing has "
                    f"been changed.")
            if hashlib.sha1(again).hexdigest() != disk_hash:
                raise BackupFailed(
                    f"The backup of {name} does not match the file on the "
                    f"console when it is read a second time, so the copy "
                    f"cannot be trusted. Nothing has been changed.")

        backup.entries.append({"name": name, "path": local, "remote": remote,
                               "size": on_disk, "sha1": disk_hash})

    write_manifest(backup)
    if progress:
        progress({"stage": "backup", "file": "", "done": len(names),
                  "total": len(names),
                  "message": f"backup complete in {folder}"})
    return backup


def restore(writer, backup, names=None, progress=None):
    wanted = names if names is not None else backup.names
    restored = []
    failed = []
    for index, name in enumerate(wanted):
        entry = backup.entry_for(name)
        if entry is None:
            failed.append((name, "it is not in the backup"))
            continue
        if progress:
            progress({"stage": "restore", "file": name, "done": index,
                      "total": len(wanted),
                      "message": f"putting the original {name} back"})
        try:
            writer.store(entry["path"], entry["remote"])
            landed = writer.retrieve_bytes(entry["remote"])
        except Exception as exc:
            failed.append((name, f"{exc.__class__.__name__}: {exc}"))
            continue
        if hashlib.sha1(landed).hexdigest() != entry["sha1"]:
            failed.append((name, "what landed does not match the backup"))
            continue
        restored.append(name)
    return restored, failed


def _title_id_from(usrdir):
    parts = [part for part in (usrdir or "").replace("\\", "/").split("/")
             if part]
    for part in reversed(parts):
        if part.upper() != "USRDIR":
            return part.upper()
    return ""


def manifest_path(folder):
    return os.path.join(folder, MANIFEST_NAME)


def write_manifest(backup):
    record = {
        "format": MANIFEST_FORMAT,
        "title_id": backup.title_id,
        "usrdir": backup.usrdir,
        "taken": (backup.taken or datetime.datetime.now()).isoformat(
            timespec="seconds"),
        "files": [{"name": entry["name"], "remote": entry["remote"],
                   "size": entry["size"], "sha1": entry["sha1"]}
                  for entry in backup.entries],
    }
    try:
        with open(manifest_path(backup.folder), "w", encoding="utf-8") as out:
            json.dump(record, out, indent=2)
            out.write("\n")
    except OSError:
        return False
    return True


def _taken_from(text, folder):
    try:
        return datetime.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        pass
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(folder))
    except OSError:
        return None


def read_manifest(folder):
    path = manifest_path(folder)
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
    except FileNotFoundError:
        return Backup(
            folder, "", taken=_taken_from(None, folder),
            problem=("This folder has no record of what was copied into it, "
                     "so there is no way to check that the files in it are "
                     "still exactly what came off the console. It was made by "
                     "an older version of this program, or the file listing "
                     "its contents has been deleted."))
    except (OSError, ValueError) as exc:
        return Backup(
            folder, "", taken=_taken_from(None, folder),
            problem=(f"The record of what this folder holds could not be read "
                     f"({exc.__class__.__name__}), so the files in it cannot "
                     f"be checked."))
    if not isinstance(record, dict):
        return Backup(folder, "", taken=_taken_from(None, folder),
                      problem="The record of what this folder holds is not in "
                              "a form this program understands.")

    backup = Backup(folder, record.get("title_id") or "",
                    record.get("usrdir") or "",
                    _taken_from(record.get("taken"), folder))
    for item in record.get("files") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        name = str(item["name"])
        backup.entries.append({
            "name": name,
            "path": os.path.join(folder, name),
            "remote": item.get("remote") or f"{backup.usrdir}/{name}",
            "size": item.get("size"),
            "sha1": (item.get("sha1") or "").lower(),
        })
    if not backup.entries:
        backup.problem = ("The record of what this folder holds does not name "
                          "any files, so there is nothing here to put back.")
    return backup


def root_folder(root=None):
    return os.path.join(root or desktop(), FOLDER_NAME)


def find(title_id=None, root=None):
    base = root_folder(root)
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []

    wanted = "".join(character for character in (title_id or "").upper()
                     if character.isalnum())
    found = []
    for name in names:
        folder = os.path.join(base, name)
        if not os.path.isdir(folder):
            continue
        backup = read_manifest(folder)
        if wanted:
            if wanted not in {backup.title_id, name.split(" ")[0].upper()}:
                continue
        found.append(backup)
    found.sort(key=lambda item: (item.taken or datetime.datetime.min),
               reverse=True)
    return found


def verify(backup):
    results = []
    for entry in backup.entries:
        row = {"name": entry["name"], "path": entry["path"], "ok": False,
               "reason": "", "size": None, "modified": None,
               "recorded_size": entry.get("size"),
               "recorded_sha1": entry.get("sha1") or ""}
        try:
            row["size"] = os.path.getsize(entry["path"])
            row["modified"] = datetime.datetime.fromtimestamp(
                os.path.getmtime(entry["path"]))
        except OSError:
            row["reason"] = "it is not in the backup folder any more"
            results.append(row)
            continue
        if (entry.get("size") is not None
                and row["size"] != entry["size"]):
            row["reason"] = (f"it is {row['size']} bytes and it was "
                             f"{entry['size']} bytes when it was copied")
            results.append(row)
            continue
        try:
            digest = sha1_of_file(entry["path"])
        except OSError as exc:
            row["reason"] = f"it could not be read ({exc.strerror or exc})"
            results.append(row)
            continue
        row["sha1"] = digest
        if not entry.get("sha1"):
            row["reason"] = ("there is no record of what this file should "
                             "look like, so it cannot be checked")
        elif digest != entry["sha1"]:
            row["reason"] = ("it is not the same file that was copied off the "
                             "console; something has changed it since")
        else:
            row["ok"] = True
        results.append(row)
    return results


def all_good(results):
    return bool(results) and all(row["ok"] for row in results)
