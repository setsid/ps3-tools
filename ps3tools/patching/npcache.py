import os
import re
import struct

from ps3diag import patchstate
from ps3diag.parsers import parse_ftp_list


def _by_name(text):
    entries, _unparsed = parse_ftp_list(text)
    return {entry["name"]: entry for entry in entries}

HOME = "/dev_hdd0/home"

NAME = "np_cache.dat"

USERNAME = "localusername"

FOLDER = re.compile(r"^\d{8}$")

ACCOUNT_ID_BYTES = 8

ONLINE_ID_AT = 8
ONLINE_ID_BYTES = 16

ONLINE_ID_ALLOWED = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
ONLINE_ID_MINIMUM = 3

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun",
          "jul", "aug", "sep", "oct", "nov", "dec")

MOST = 64 * 1024


class NoAccount(Exception):
    pass


class User:
    def __init__(self, folder, name="", has_cache=False, online_id="",
                 written=None, account_id=None, unreadable="",
                 no_account=""):
        self.folder = folder
        self.name = name
        self.has_cache = has_cache
        self.account_id = account_id
        self.unreadable = unreadable
        self.no_account = no_account
        self.online_id = online_id
        self.written = written or ()

    @property
    def usable(self):
        return self.account_id is not None

    @property
    def label(self):
        if self.online_id:
            return f"{self.online_id} ({self.folder})"
        return self.folder

    def __repr__(self):
        return (f"User({self.folder!r}, {self.online_id!r}, "
                f"cache={self.has_cache}, account={self.account_id})")


def _written(entry):
    stamp = (entry or {}).get("modified", "")
    parts = stamp.split()
    if len(parts) != 3:
        return ()
    month = MONTHS.index(parts[0][:3].lower()) + 1 \
        if parts[0][:3].lower() in MONTHS else 0
    try:
        day = int(parts[1])
    except ValueError:
        return ()
    if ":" in parts[2]:
        hour, _, minute = parts[2].partition(":")
        try:
            return (1, month, day, int(hour), int(minute))
        except ValueError:
            return ()
    try:
        return (0, int(parts[2]), month, day, 0)
    except ValueError:
        return ()


def _read_text(lister, path):
    try:
        raw = lister.download_account_file(path)
    except Exception:                                       # noqa: BLE001
        return ""
    return raw.split(b"\x00")[0].decode("utf-8", "replace").strip()


def users(lister):
    try:
        listing = lister.list_dir(HOME)
    except Exception as exc:                                # noqa: BLE001
        raise NoAccount(
            f"{HOME} could not be listed ({exc.__class__.__name__}: {exc}). "
            f"Check the console is switched on and that webMAN is running.")
    found = []
    for name in sorted(_by_name(listing)):
        if not FOLDER.match(name):
            continue
        path = f"{HOME}/{name}"
        try:
            inner = _by_name(lister.list_dir(path))
        except Exception:                                   # noqa: BLE001
            inner = {}
        entry = inner.get(NAME)
        raw = b""
        unreadable = ""
        if entry is not None:
            try:
                raw = lister.download_account_file(f"{path}/{NAME}")
            except Exception as exc:                        # noqa: BLE001
                unreadable = (f"{path}/{NAME} could not be read "
                              f"({exc.__class__.__name__}: {exc})")
        account = None
        no_account = ""
        if raw:
            try:
                account = account_id(raw)
            except NoAccount as exc:
                no_account = f"{path}/{NAME}: {exc}"
        found.append(User(name, _read_text(lister, f"{path}/{USERNAME}"),
                          entry is not None, online_id(raw),
                          _written(entry), account, unreadable, no_account))
    found.sort(key=lambda person: person.written, reverse=True)
    return found


def with_cache(people):
    return [person for person in people if person.usable]


def none_have_the_file(people):
    return not any(person.has_cache for person in people)


def why_unreadable(people):
    return [person.unreadable for person in people if person.unreadable]


def why_no_account_id(people):
    return [person.no_account for person in people if person.no_account]


def path_for(folder):
    return f"{HOME}/{folder}/{NAME}"


def read_for(lister, folder):
    path = path_for(folder)
    try:
        raw = lister.download_account_file(path)
    except Exception as exc:                                # noqa: BLE001
        raise NoAccount(
            f"{path} could not be read ({exc.__class__.__name__}: {exc}).")
    if len(raw) < ACCOUNT_ID_BYTES:
        raise NoAccount(
            f"{path} is {len(raw)} bytes and the account ID is the first "
            f"{ACCOUNT_ID_BYTES}, so there is nothing in it to read.")
    return raw[:MOST]


def account_id(raw):
    if len(raw) < ACCOUNT_ID_BYTES:
        raise NoAccount("there are not eight bytes of account ID here")
    value = struct.unpack(">Q", raw[:ACCOUNT_ID_BYTES])[0]
    if not value:
        raise NoAccount(
            "the account ID in np_cache.dat is zero, which means this account "
            "has not finished signing in to PSN. Sign in once and run the fix "
            "again.")
    return value


def online_id(raw):
    field = raw[ONLINE_ID_AT:ONLINE_ID_AT + ONLINE_ID_BYTES]
    text = field.split(b"\x00")[0].decode("ascii", "ignore").strip()
    if len(text) < ONLINE_ID_MINIMUM:
        return ""
    return text if set(text) <= ONLINE_ID_ALLOWED else ""


def destination(content_id):
    module = patchstate.patcher_module("bo1")
    if module is None:
        raise NoAccount(
            "the Black Ops 1 fix is not part of this build of the program, "
            "so there is nowhere to put the copy. This is a fault in this "
            "program and nothing is wrong with your console.")
    return module.np_cache_path(module.title_id_from_content_id(content_id))


def stage(raw, workdir, name=NAME):
    path = os.path.join(workdir, name)
    with open(path, "wb") as handle:
        handle.write(raw)
    return path


def place(writer, content_id, raw, workdir):
    return destination(content_id), stage(raw, workdir)
