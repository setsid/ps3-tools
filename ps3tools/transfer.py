import collections
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field

from ps3diag import isoid, parsers
from ps3tools import inventory
from ps3tools.updates import free_bytes_for


PS3 = "PS3ISO"
PS2 = "PS2ISO"
UNKNOWN = ""

FOLDERS = {PS3: "PS3ISO", PS2: "PS2ISO"}

DEFAULT_DEVICE = "dev_hdd0"

PS3_ROOT_MARKER = "PS3_DISC.SFB"

IMAGE_EXTENSIONS = (".iso",)

BROWSE_FOLDERS = inventory.GAME_FOLDERS


class TransferError(Exception):
    pass


class NotEnoughSpace(TransferError):
    pass


def _read_range_for(handle):
    def read_range(offset, length):
        handle.seek(offset)
        return handle.read(length)

    return read_range


def _has_root_file(read, name):
    for filesystem in isoid._filesystems(read, []):
        if filesystem.open((name,), 4096):
            return True
    return False


def identify_image(path):
    try:
        with open(path, "rb") as handle:
            read_range = _read_range_for(handle)
            identity = isoid.identify(read_range)
            if identity.method == isoid.METHOD_SFO:
                return PS3, identity
            if identity.method == isoid.METHOD_CNF:
                return PS2, identity
            reader = isoid._Reader(read_range)
            if _has_root_file(reader, PS3_ROOT_MARKER):
                identity.reason = (
                    "This is a PlayStation 3 disc image, but the part of it "
                    "that carries the game's name and ID could not be read.")
                return PS3, identity
            return UNKNOWN, identity
    except OSError as exc:
        return UNKNOWN, isoid.IsoIdentity(
            reason=f"This file could not be read ({exc.strerror or exc}).")


_BRACKETED = re.compile(r"[\[\(\{][^\]\)\}]*[\]\)\}]")

_UNWANTED = re.compile(r"[&,;:\[\]\(\)\{\}<>\"'`|?*/\\#%$!~^=+]")

_WHITESPACE = re.compile(r"\s+")

MAX_STEM = 42


def remote_name(filename, title_id=None):
    stem, extension = os.path.splitext(os.path.basename(filename or ""))
    extension = (extension or ".iso").lower()
    stem = unicodedata.normalize("NFKD", stem)
    stem = stem.encode("ascii", "ignore").decode("ascii")
    stem = _BRACKETED.sub(" ", stem)
    stem = _UNWANTED.sub(" ", stem)
    stem = _WHITESPACE.sub(" ", stem).strip(" .-_")
    if len(stem) > MAX_STEM:
        cut = stem[:MAX_STEM]
        if " " in cut[MAX_STEM // 2:]:
            cut = cut[:cut.rfind(" ")]
        stem = cut.strip(" .-_")
    if not stem:
        stem = (title_id or "GAME").strip() or "GAME"
    return stem + extension


def _free_name(wanted, taken):
    if wanted.lower() not in taken:
        return wanted
    stem, extension = os.path.splitext(wanted)
    for number in range(2, 1000):
        candidate = f"{stem} {number}{extension}"
        if candidate.lower() not in taken:
            return candidate
    raise TransferError(
        f"There are already too many files on the console called something "
        f"like {wanted}. Rename this one on your computer first.")


WAITING = "waiting"
SENDING = "sending"
DONE = "done"
ALREADY = "already there"
RESUMING = "resuming"
PARTIAL = "part copied"
FAILED = "failed"
SKIPPED = "not copied"


@dataclass
class QueueItem:
    path: str = ""
    filename: str = ""
    size: int = 0
    platform: str = UNKNOWN
    device: str = DEFAULT_DEVICE
    name: str = ""
    title: str = None
    title_id: str = None
    reason: str = None
    status: str = WAITING
    resume_from: int = 0
    sent: int = 0
    detail: str = ""
    present: str = ""
    present_bytes: int = 0
    installed: bool = False
    wanted: bool = True
    ticked: bool = None

    @property
    def declined(self):
        return self.ticked is False
    overwrite: bool = False

    @property
    def identified(self):
        return self.platform in FOLDERS

    @property
    def destination(self):
        if not self.identified:
            return ""
        return f"/{self.device}/{FOLDERS[self.platform]}"

    @property
    def remote_path(self):
        return f"{self.destination}/{self.name}" if self.destination else ""

    @property
    def size_text(self):
        return parsers.human_size(self.size)

    @property
    def describes_as(self):
        if not self.identified:
            return "Not recognised"
        kind = "PlayStation 3 game" if self.platform == PS3 \
            else "PlayStation 2 game"
        if self.title and self.title_id:
            return f"{kind}: {self.title} ({self.title_id})"
        if self.title_id:
            return f"{kind}: {self.title_id}"
        return kind

    @property
    def remaining(self):
        return max(0, self.size - self.resume_from)

    @property
    def plan_text(self):
        if not self.identified:
            return "Not recognised, so it will not be copied"
        again = self.wanted and self.overwrite
        if self.status == DONE and not again:
            return "Copied, and it is on the console now"
        if self.status == ALREADY and not again:
            return "Already on the console; not copied again"
        if self.status == PARTIAL:
            return (f"Part copied ({parsers.human_size(self.resume_from)} of "
                    f"{self.size_text}); running this again carries on")
        if self.status == FAILED:
            return "Did not copy"
        if self.status == SKIPPED:
            return "Not copied"
        if self.present == "same":
            if self.wanted and self.overwrite:
                return "Already on the console; it will be copied over again"
            return "Already on the console; it will not be copied"
        if self.installed:
            if self.wanted:
                return (f"{self.title_id} is already installed on this "
                        f"console. This is the disc image of it, which is a "
                        f"separate thing, and it will be copied")
            return (f"{self.title_id} is already installed on this console. "
                    f"This is the disc image of it, which is a separate "
                    f"thing. Tick it to copy it as well")
        if not self.wanted:
            return "Not ticked, so it will not be copied"
        if self.present == "shorter":
            return (f"Part copied already "
                    f"({parsers.human_size(self.present_bytes)} of "
                    f"{self.size_text}); it will carry on from there")
        if self.present == "different":
            return (f"A different file of that name is already there; this "
                    f"one will be called {self.name}")
        return "It will be copied"


def inspect(path, device=DEFAULT_DEVICE):
    filename = os.path.basename(path)
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        return QueueItem(path=path, filename=filename, status=FAILED,
                         reason=f"This file could not be read "
                                f"({exc.strerror or exc}).")
    platform, identity = identify_image(path)
    item = QueueItem(path=path, filename=filename, size=size,
                     platform=platform, device=device,
                     title=identity.title, title_id=identity.title_id,
                     reason=identity.reason)
    item.name = remote_name(filename, identity.title_id)
    return item


def build_queue(paths, device=DEFAULT_DEVICE, existing=None):
    items = [inspect(path, device) for path in paths]
    assign_names(items, existing)
    return items


def assign_names(items, existing=None):
    taken = {str(name).lower() for name in (existing or ())}
    for item in items:
        if not item.identified:
            continue
        item.name = _free_name(item.name or remote_name(item.filename,
                                                        item.title_id), taken)
        taken.add(item.name.lower())
    return items


def unidentified(items):
    return [item for item in items if not item.identified]


def sendable(items):
    return [item for item in items if item.identified]


def chosen(items):
    return [item for item in sendable(items) if item.wanted]


def total_bytes(items):
    return sum(item.size for item in sendable(items))


def bytes_to_send(items):
    return sum(item.remaining for item in chosen(items))


def installed_and_ticked(items):
    return [item for item in installed_on_console(items) if item.wanted]


def bytes_without_installed(items):
    skip = {id(item) for item in installed_and_ticked(items)}
    return sum(item.remaining for item in chosen(items)
               if id(item) not in skip)


@dataclass
class ConsoleFile:
    folder: str = ""
    name: str = ""
    size: int = 0
    directory: bool = False

    @property
    def size_text(self):
        return "" if self.directory else parsers.human_size(self.size)


def read_listing(lister, path):
    try:
        text = lister.list_dir(path)
    except Exception:                                     # noqa: BLE001
        return None
    entries, _unparsed = parsers.parse_ftp_list(text)
    return {entry["name"].lower(): entry
            for entry in parsers.real_entries(entries)}


def console_games(lister, device=DEFAULT_DEVICE, folders=BROWSE_FOLDERS):
    found = inventory.read(lister, devices=[device], folders=folders,
                           packages=False)
    files = [ConsoleFile(folder=row.get("folder") or "",
                         name=row.get("name") or "",
                         size=row.get("size") or 0,
                         directory=row.get("kind") == "directory")
             for row in found.entries]
    files.sort(key=lambda item: (item.folder, item.name.lower()))
    return files, found.listings, found.installed_ids()


def _proposed(item):
    if item.ticked is not None:
        return item.ticked
    return not item.installed


def match_console(items, listings, installed=()):
    known = {str(title_id).upper() for title_id in (installed or ())}
    for item in items:
        item.present = ""
        item.present_bytes = 0
        item.installed = bool(item.title_id
                              and item.title_id.upper() in known)
        if not item.identified:
            item.wanted = False
            item.overwrite = False
            continue
        found = listings.get(item.destination, {}).get(item.name.lower())
        if found is None:
            item.wanted = _proposed(item)
            item.overwrite = False
            continue
        item.present_bytes = found
        if found == item.size:
            item.present = "same"
            if item.wanted and item.overwrite:
                continue
            item.wanted = False
            item.overwrite = False
        elif found < item.size:
            item.present = "shorter"
            item.wanted = _proposed(item)
            item.overwrite = False
        else:
            item.present = "different"
            item.wanted = _proposed(item)
            item.overwrite = False
    return items


ALREADY_LEAD = ("These are already on the console. The name and the size both "
                "match what is there, so they will not be copied again:")

PART_LEAD = ("These are part copied on the console already. Each one carries "
             "on from where it stopped:")

DIFFERENT_LEAD = ("The console already has a different file under each of "
                  "these names. Each one is copied under a name of its own so "
                  "that what is already there is left alone:")

OVERWRITE_LEAD = ("These are already on the console and you have ticked them, "
                  "so they will be copied over the top:")

INSTALLED_WHY = ("A disc image is a separate thing from an installed game and "
                 "there are reasons to want both, so these arrive unticked. "
                 "Tick any you do want")

INSTALLED_LEAD = ("These games are already installed on this console and you "
                  "have ticked them, so their disc images will be copied:")


def already_on_console(items):
    return [item for item in items
            if item.identified and item.present == "same"
            and not (item.wanted and item.overwrite)]


def part_on_console(items):
    return [item for item in items
            if item.identified and item.present == "shorter"]


def clashing_on_console(items):
    return [item for item in items
            if item.identified and item.present == "different"]


def overwriting(items):
    return [item for item in items
            if item.identified and item.present == "same"
            and item.wanted and item.overwrite]


def installed_on_console(items):
    return [item for item in items
            if item.identified and item.installed and item.present != "same"]


def console_notes(items):
    lines = []
    for lead, group in ((ALREADY_LEAD, already_on_console(items)),
                        (PART_LEAD, part_on_console(items)),
                        (DIFFERENT_LEAD, clashing_on_console(items)),
                        (OVERWRITE_LEAD, overwriting(items)),
                        (INSTALLED_LEAD, installed_on_console(items))):
        if not group:
            continue
        if lines:
            lines.append("")
        lines.append(lead)
        lines += [_listed(item, lead) for item in group]
    return lines


def describe_installed(item):
    said = ", ".join(part for part in (item.title, item.title_id) if part)
    return f"{item.name} ({said})" if said else item.name


def _listed(item, lead):
    if lead is not INSTALLED_LEAD:
        return f"    {item.name}"
    return f"    {describe_installed(item)}"


def settle_after_run(items):
    for item in items:
        if item.status in (DONE, ALREADY):
            item.present = "same"
            item.present_bytes = item.size
            item.wanted = False
            item.overwrite = False
        elif item.status == PARTIAL and item.resume_from:
            item.present = "shorter"
            item.present_bytes = item.resume_from
            item.overwrite = False
    return items


SPACE_MARGIN = 1024 * 1024 * 1024


def check_space(free, needed, device=DEFAULT_DEVICE):
    if free is None:
        return None
    if free >= needed + SPACE_MARGIN:
        return None
    raise NotEnoughSpace(
        f"There is not enough room on the console. What you have chosen "
        f"needs {parsers.human_size(needed)} and {device} has "
        f"{parsers.human_size(free)} free.\n\n"
        f"Delete a game you have finished from the console, or take some "
        f"files out of the list, and try again. Nothing has been copied.")


def free_for(devices, device=DEFAULT_DEVICE):
    return free_bytes_for(devices, device)


def storage_devices(devices):
    names = []
    for entry in devices or []:
        name = (entry.get("device") or "").lower()
        if name.startswith("dev_hdd") or name.startswith("dev_usb"):
            names.append(name)
    if DEFAULT_DEVICE not in names:
        names.insert(0, DEFAULT_DEVICE)
    return sorted(set(names), key=lambda item: (not item.startswith("dev_hdd"),
                                                item))


ASSUMED_RATE = 4 * 1024 * 1024

HONEST_SPEED = (
    "Copying a game to the console is slow, and this program cannot make it "
    "faster. The console takes files at about 4 MB a second however they are "
    "sent to it, so one game can take several hours and a full drive can take "
    "days. What this does instead is tell you beforehand how long it will "
    "take, show you it happening, and carry on from where it stopped if "
    "something interrupts it.")

TIPS = (
    "Connect the console to the router with a network cable rather than "
    "Wi-Fi. Of everything on this list, this is the one that makes a real "
    "difference.",
    "A faster hard drive, or an SSD, in the console helps somewhat. It is "
    "worth having for other reasons, but do not expect it to transform this.",
    "Leave the console on its main menu with no game running while this "
    "happens, so it is not doing something else at the same time.",
    "Stop this computer going to sleep partway through. A sleeping computer "
    "stops the copy; it can be picked up again afterwards, but only once you "
    "come back to it.",
)


def format_duration(seconds):
    if seconds is None:
        return "unknown"
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "less than a minute"
    minutes = seconds // 60
    if minutes < 60:
        return f"about {minutes} minute{'s' if minutes != 1 else ''}"
    hours = minutes / 60.0
    if hours < 24:
        rounded = round(hours * 2) / 2
        if rounded == int(rounded):
            rounded = int(rounded)
        return f"about {rounded} hour{'s' if rounded != 1 else ''}"
    days = hours / 24.0
    rounded = round(days * 2) / 2
    if rounded == int(rounded):
        rounded = int(rounded)
    return f"about {rounded} day{'s' if rounded != 1 else ''}"


def format_rate(bytes_per_second):
    if not bytes_per_second:
        return ""
    return f"{parsers.human_size(int(bytes_per_second))} a second"


def estimate_seconds(count, rate=ASSUMED_RATE):
    if not count or not rate:
        return None
    return count / float(rate)


def _sized(files, count, rate):
    how_long = format_duration(estimate_seconds(count, rate))
    return (f"{files} file{'s' if files != 1 else ''}, "
            f"{parsers.human_size(count)} and {how_long}")


def without_installed_estimate(items, rate=ASSUMED_RATE):
    group = installed_and_ticked(items)
    if not group:
        return ""
    count = bytes_without_installed(items)
    one = len(group) == 1
    says = ("That total includes one game this console already has "
            "installed." if one else
            f"That total includes {len(group)} games this console already "
            f"has installed.")
    without = "Without it" if one else "Without them"
    if not count:
        return f"{says} {without} there is nothing left to copy."
    left = _sized(len(chosen(items)) - len(group), count, rate)
    return f"{says} {without} the queue is {left}."


def time_estimate(items, rate=ASSUMED_RATE):
    count = bytes_to_send(items)
    if not count:
        return "There is nothing left to copy."
    files = len(chosen(items))
    how_long = format_duration(estimate_seconds(count, rate))
    said = (f"{files} file{'s' if files != 1 else ''}, "
            f"{parsers.human_size(count)} to copy. At the speed a PS3 "
            f"normally manages that is {how_long}. You can leave it running "
            f"and come back to it.")
    rest = without_installed_estimate(items, rate)
    return f"{said}\n\n{rest}" if rest else said


class RateMeter:
    WINDOW = 20.0

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._samples = collections.deque()

    def add(self, done):
        now = self._clock()
        self._samples.append((now, done))
        while len(self._samples) > 2 and now - self._samples[0][0] > self.WINDOW:
            self._samples.popleft()

    @property
    def rate(self):
        if len(self._samples) < 2:
            return 0.0
        (first_time, first_bytes) = self._samples[0]
        (last_time, last_bytes) = self._samples[-1]
        span = last_time - first_time
        if span <= 0:
            return 0.0
        return max(0.0, (last_bytes - first_bytes) / span)


@dataclass
class Progress:
    stage: str = SENDING
    index: int = 0
    count: int = 0
    name: str = ""
    file_done: int = 0
    file_total: int = 0
    overall_done: int = 0
    overall_total: int = 0
    rate: float = 0.0
    eta: float = None

    @property
    def file_percent(self):
        if not self.file_total:
            return 0
        return min(100, int(self.file_done * 100 / self.file_total))

    @property
    def overall_percent(self):
        if not self.overall_total:
            return 0
        return min(100, int(self.overall_done * 100 / self.overall_total))

    def headline(self):
        if self.stage == "listing":
            return "Looking at what is already on the console"
        if self.stage == "checking":
            return "Checking what arrived"
        if self.stage == "done":
            return "Finished"
        return f"Copying {self.name}"

    def detail(self):
        if self.stage != SENDING:
            return ""
        parts = [f"File {self.index} of {self.count}",
                 f"{parsers.human_size(self.file_done)} of "
                 f"{parsers.human_size(self.file_total)}"]
        rate = format_rate(self.rate)
        if rate:
            parts.append(rate)
        if self.eta is not None:
            parts.append(f"{format_duration(self.eta)} left")
        return "   ".join(parts)

    def overall_detail(self):
        return (f"{parsers.human_size(self.overall_done)} of "
                f"{parsers.human_size(self.overall_total)} copied in total")


class Controller:
    def __init__(self, sleep=time.sleep):
        self._sleep = sleep
        self._paused = False
        self._cancelled = False

    def pause(self):
        self._paused = True

    def resume(self):
        self._paused = False

    def cancel(self):
        self._cancelled = True
        self._paused = False

    @property
    def paused(self):
        return self._paused

    @property
    def cancelled(self):
        return self._cancelled

    def should_continue(self):
        while self._paused and not self._cancelled:
            self._sleep(0.05)
        return not self._cancelled


@dataclass
class Report:
    sent: list = field(default_factory=list)
    already: list = field(default_factory=list)
    partial: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    renamed: list = field(default_factory=list)
    cancelled: bool = False
    bytes_sent: int = 0
    seconds: float = 0.0
    checked: bool = False
    check_reason: str = ""


def _listing(writer, path):
    try:
        text = writer.list_dir(path)
    except Exception as exc:                              # noqa: BLE001
        raise TransferError(
            f"The folder {path} on the console could not be read "
            f"({exc.__class__.__name__}). The console may have been switched "
            f"off, or it may not have that folder.") from exc
    entries, _unparsed = parsers.parse_ftp_list(text)
    return {entry["name"].lower(): entry["size"] for entry in entries
            if entry["kind"] != "directory"}


class Transfer:
    def __init__(self, items, writer, control=None, free_bytes=None,
                 clock=time.monotonic):
        self.items = list(items)
        self.writer = writer
        self.control = control or Controller()
        self.free_bytes = free_bytes
        self._clock = clock
        self._meter = RateMeter(clock)
        self._report = Report()
        self._overall_done = 0
        self._overall_total = 0
        self._on_progress = None

    def prepare(self):
        queue = chosen(self.items)
        for item in self.items:
            if not item.identified:
                item.status = SKIPPED
                item.detail = "Not recognised, so it was not copied."
                self._report.skipped.append(item)
            elif not item.wanted:
                item.status = SKIPPED
                item.detail = (
                    "Already on the console, and you left it unticked, so it "
                    "was not copied again."
                    if item.present == "same" else
                    "You did not tick this one, so it was not copied.")
                self._report.skipped.append(item)
        folders = []
        for item in queue:
            if item.destination not in folders:
                folders.append(item.destination)
        listings = {}
        for folder in folders:
            try:
                self.writer.make_dir(folder)
            except Exception:                             # noqa: BLE001
                pass
            listings[folder] = _listing(self.writer, folder)
        plan(queue, listings, self._report)
        self._overall_total = sum(item.size for item in queue)
        self._overall_done = sum(item.resume_from for item in queue
                                 if item.status in (RESUMING, ALREADY))
        check_space(self.free_bytes, bytes_to_send(queue),
                    queue[0].device if queue else DEFAULT_DEVICE)
        return listings

    def run(self, on_progress=None):
        self._on_progress = on_progress
        started = self._clock()
        self._emit(Progress(stage="listing", count=len(chosen(self.items))))
        self.prepare()
        count = len(chosen(self.items))
        for index, item in enumerate(chosen(self.items), start=1):
            if item.status == ALREADY:
                self._report.already.append(item)
                continue
            if not self.control.should_continue():
                item.status = SKIPPED
                item.detail = "Stopped before this one was started."
                self._report.skipped.append(item)
                continue
            self._send(item, index, count)
        self._report.cancelled = self.control.cancelled
        self._report.seconds = self._clock() - started
        self._check()
        self._emit(Progress(stage="done", count=count,
                            overall_done=self._overall_done,
                            overall_total=self._overall_total))
        return self._report

    def _send(self, item, index, count):
        try:
            live_size = os.path.getsize(item.path)
        except OSError:
            item.status = FAILED
            item.detail = ("This file is no longer on your computer. It was "
                           "not copied.")
            self._report.failed.append(item)
            return
        if live_size != item.size:
            item.size = live_size
            item.resume_from = 0
        item.status = SENDING
        base = self._overall_done - item.resume_from

        def on_block(done, total):
            item.sent = done
            self._overall_done = base + done
            self._meter.add(self._overall_done)
            rate = self._meter.rate
            left = max(0, self._overall_total - self._overall_done)
            self._emit(Progress(
                stage=SENDING, index=index, count=count, name=item.name,
                file_done=done, file_total=total,
                overall_done=self._overall_done,
                overall_total=self._overall_total, rate=rate,
                eta=(left / rate) if rate else None))

        try:
            result = self.writer.store_resumable(
                item.path, item.remote_path, on_block=on_block,
                should_continue=self.control.should_continue,
                resume_from=item.resume_from)
        except Exception as exc:                          # noqa: BLE001
            item.status = FAILED
            item.detail = (
                f"The copy stopped ({exc.__class__.__name__}). What reached "
                f"the console is kept, so running this again carries on from "
                f"where it got to rather than starting over.")
            self._report.failed.append(item)
            self.control.cancel()
            return
        sent = int(result.get("sent", 0))
        landed = int(result.get("bytes", item.resume_from + sent))
        self._report.bytes_sent += sent
        self._overall_done = base + landed
        if result.get("complete"):
            item.status = DONE
            item.detail = ""
            self._report.sent.append(item)
        else:
            item.status = PARTIAL
            item.resume_from = landed
            item.detail = (
                f"Stopped after {parsers.human_size(item.resume_from)} of "
                f"{parsers.human_size(item.size)}. The part that arrived is "
                f"kept; starting this again carries on from there. The "
                f"console will not play it until it is finished.")
            self._report.partial.append(item)

    def _check(self):
        landed = [item for item in self.items
                  if item.status in (DONE, ALREADY)]
        if not landed:
            return
        self._emit(Progress(stage="checking",
                            overall_done=self._overall_done,
                            overall_total=self._overall_total))
        folders = []
        for item in landed:
            if item.destination not in folders:
                folders.append(item.destination)
        listings = {}
        try:
            for folder in folders:
                listings[folder] = _listing(self.writer, folder)
        except TransferError as exc:
            self._report.check_reason = str(exc)
            return
        self._report.checked = True
        for item in landed:
            found = listings.get(item.destination, {}).get(item.name.lower())
            if found is None:
                item.status = FAILED
                item.detail = ("The console does not have this file, even "
                               "though it was sent. Nothing arrived.")
                self._report.missing.append(item)
            elif found != item.size:
                item.status = FAILED
                item.detail = (
                    f"Only {parsers.human_size(found)} of "
                    f"{parsers.human_size(item.size)} is on the console. It "
                    f"is not complete and will not play.")
                self._report.missing.append(item)
        for item in self._report.missing:
            if item in self._report.sent:
                self._report.sent.remove(item)
            if item in self._report.already:
                self._report.already.remove(item)

    def _emit(self, progress):
        if self._on_progress is not None:
            self._on_progress(progress)


def plan(items, listings, report=None):
    report = report if report is not None else Report()
    for item in items:
        existing = listings.get(item.destination, {})
        found = existing.get(item.name.lower())
        if found is None:
            continue
        if found == item.size:
            if not (item.wanted and item.overwrite):
                item.status = ALREADY
                item.resume_from = item.size
                item.detail = ("This is already on the console. It was not "
                               "sent again.")
                continue
            item.resume_from = 0
            item.detail = ("It was already on the console and has been copied "
                           "over again.")
            continue
        if found < item.size:
            item.status = RESUMING
            item.resume_from = found
            item.detail = (
                f"{parsers.human_size(found)} of this is already on the "
                f"console from a run that did not finish. It carries on from "
                f"there rather than starting again.")
            continue
        was = item.name
        taken = set(existing) | {other.name.lower() for other in items
                                 if other is not item}
        item.name = _free_name(item.name, taken)
        item.detail = (f"The console already has a different file called "
                       f"{was}, so this one is being called {item.name}.")
        report.renamed.append((was, item.name))
    return report
