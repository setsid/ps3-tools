import math
import time
from dataclasses import dataclass

from .updates import free_bytes_for

DEFAULT_LIMIT = 4000

GAP_FACTOR = 2.5


@dataclass(frozen=True)
class Series:
    key: str
    label: str
    unit: str
    token: str
    source: str
    floor: float = None
    ceiling: float = None
    least_span: float = 5.0
    decimals: int = 0
    scale: float = 1.0
    levels: tuple = ()


TEMPERATURE_FLOOR = 40.0

LEVELS = ((70.0, "warn"), (80.0, "error"))

SERIES = (
    Series("cpu", "CPU", "°C", "accent", "cpu_temp_c",
           floor=TEMPERATURE_FLOOR, least_span=10.0, levels=LEVELS),
    Series("rsx", "RSX", "°C", "info", "rsx_temp_c",
           floor=TEMPERATURE_FLOOR, least_span=10.0, levels=LEVELS),
    Series("fan", "Fan", "%", "warn", "fan_speed_percent",
           floor=0.0, ceiling=100.0, least_span=100.0),
    Series("free", "HDD free", "GB", "ok", "hdd_free_bytes",
           least_span=1.0, decimals=1, scale=1.0 / 1024 ** 3),
)

GRAPHS = (
    ("temperature", "Temperature", ("cpu", "rsx")),
    ("fan", "Fan speed", ("fan",)),
    ("free", "Free space", ("free",)),
)


def series_for(key):
    for item in SERIES:
        if item.key == key:
            return item
    raise KeyError(f"no series called {key!r}")


def value_of(facts, series):
    raw = (facts or {}).get(series.source)
    if series.key == "free" and raw is None:
        raw = free_bytes_for((facts or {}).get("devices"), "dev_hdd0")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw) * series.scale


CSV_HEAD = (["epoch", "time"]
            + [f"{series.key} ({series.unit})" for series in SERIES]
            + ["title"])


class ReadingsFileError(Exception):
    def __init__(self, message, path="", field="", expected=None,
                 found=None):
        self.path = path
        self.field = field
        self.expected = expected
        self.found = found
        parts = [message]
        if field:
            parts.append(f"field: {field}")
        if expected is not None:
            parts.append(f"expected: {expected}")
        if found is not None:
            parts.append(f"found: {found}")
        if path:
            parts.append(f"file: {path}")
        super().__init__("; ".join(str(part) for part in parts))


@dataclass(frozen=True)
class Reading:
    at: float
    values: dict
    title: str = ""

    def value(self, key):
        return self.values.get(key)


TIGHT_UNITS = ("%",)


def format_value(value, series):
    if value is None:
        return ""
    gap = "" if series.unit in TIGHT_UNITS else " "
    if series.decimals:
        return f"{value:.{series.decimals}f}{gap}{series.unit}"
    if float(value).is_integer():
        return f"{int(value)}{gap}{series.unit}"
    return f"{value:.1f}{gap}{series.unit}"


class History:
    def __init__(self, limit=DEFAULT_LIMIT):
        self.limit = limit
        self._readings = []
        self.misses = 0
        self.last_miss_at = None

    def __len__(self):
        return len(self._readings)

    @property
    def readings(self):
        return tuple(self._readings)

    def append(self, facts, at=None):
        at = time.time() if at is None else at
        values = {}
        for series in SERIES:
            found = value_of(facts, series)
            if found is not None:
                values[series.key] = found
        if not values:
            self.misses += 1
            self.last_miss_at = at
            return None
        title = str((facts or {}).get("running_title") or "")
        reading = Reading(at, values, title)
        self._readings.append(reading)
        if len(self._readings) > self.limit:
            del self._readings[:len(self._readings) - self.limit]
        return reading

    @property
    def first_at(self):
        return self._readings[0].at if self._readings else None

    @property
    def last_at(self):
        return self._readings[-1].at if self._readings else None

    def points(self, key, span=None, now=None):
        points = [(item.at, item.values[key])
                  for item in self._readings if key in item.values]
        if span is None or not points:
            return tuple(points)
        end = points[-1][0] if now is None else now
        return tuple(point for point in points if point[0] >= end - span)

    def latest(self, key):
        for item in reversed(self._readings):
            if key in item.values:
                return item.values[key]
        return None

    def extremes(self, key, span=None, now=None):
        values = [value for _at, value in self.points(key, span, now)]
        if not values:
            return None, None
        return min(values), max(values)

    def to_csv(self):
        rows = [",".join(CSV_HEAD)]
        for item in self._readings:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S",
                                  time.localtime(item.at))
            cells = [f"{item.at:.3f}", stamp]
            for series in SERIES:
                value = item.values.get(series.key)
                cells.append("" if value is None else f"{value:g}")
            cells.append(item.title)
            rows.append(",".join(cells))
        return "\n".join(rows) + "\n"

    @classmethod
    def from_csv(cls, text, path=""):
        lines = [line for line in (text or "").splitlines() if line.strip()]
        if not lines:
            raise ReadingsFileError(
                "the file is empty", path=path, field="the whole file",
                expected="a header row and one row per reading")
        head = [cell.strip().lower() for cell in lines[0].split(",")]
        if "epoch" not in head:
            raise ReadingsFileError(
                "the first row does not name the columns", path=path,
                field="header", expected="a column called epoch",
                found=lines[0][:80])
        at_column = head.index("epoch")
        columns = {}
        for series in SERIES:
            for index, name in enumerate(head):
                if name == series.key or name.startswith(series.key + " "):
                    columns[series.key] = index
                    break
        if not columns:
            raise ReadingsFileError(
                "none of the columns hold a figure this program graphs",
                path=path, field="header",
                expected=", ".join(series.key for series in SERIES),
                found=", ".join(head)[:120])
        title_column = head.index("title") if "title" in head else None

        history = cls()
        for number, line in enumerate(lines[1:], start=2):
            cells = line.split(",")
            if at_column >= len(cells):
                raise ReadingsFileError(
                    "a row is too short to hold the time it was read",
                    path=path, field=f"row {number}",
                    expected=f"{at_column + 1} columns", found=len(cells))
            try:
                at = float(cells[at_column])
            except ValueError:
                raise ReadingsFileError(
                    "a row's time is not a number", path=path,
                    field=f"row {number}, epoch",
                    expected="seconds since 1970",
                    found=cells[at_column][:40]) from None
            values = {}
            for key, index in columns.items():
                if index >= len(cells) or not cells[index].strip():
                    continue
                try:
                    values[key] = float(cells[index])
                except ValueError:
                    raise ReadingsFileError(
                        "a reading is not a number", path=path,
                        field=f"row {number}, {key}", expected="a number",
                        found=cells[index][:40]) from None
            if not values:
                continue
            title = ""
            if title_column is not None and title_column < len(cells):
                title = cells[title_column].strip()
            history._readings.append(Reading(at, values, title))
        if not history._readings:
            raise ReadingsFileError(
                "the file holds no readings", path=path, field="rows",
                expected="at least one row with a figure on it",
                found=f"{len(lines) - 1} rows, none of them usable")
        history._readings.sort(key=lambda item: item.at)
        return history


def runs(points, gap):
    out = []
    current = []
    for point in points:
        if current and point[0] - current[-1][0] > gap:
            out.append(tuple(current))
            current = []
        current.append(point)
    if current:
        out.append(tuple(current))
    return tuple(out)


def episodes(points, level, gap):
    out = []
    start = None
    last = None
    peak = None
    for at, value in points:
        broken = last is not None and at - last > gap
        if value >= level and not broken:
            if start is None:
                start = at
                peak = value
            else:
                peak = max(peak, value)
        else:
            if start is not None:
                out.append((start, last, peak))
            start = at if value >= level else None
            peak = value if value >= level else None
        last = at
    if start is not None:
        out.append((start, last, peak))
    return tuple(out)


def title_spans(readings, gap):
    out = []
    start = None
    current = ""
    last = None
    for reading in readings:
        broken = last is not None and reading.at - last > gap
        title = reading.title
        if title != current or broken:
            if current and start is not None:
                out.append((start, last, current))
            current = title
            start = reading.at if title else None
        last = reading.at
    if current and start is not None:
        out.append((start, last, current))
    return tuple(out)


def title_words(title_id):
    if not title_id:
        return ""
    from .titles import config_for
    config = config_for(title_id)
    if not config:
        return title_id
    return f"{config.get('short') or config.get('name')} ({title_id})"


def bounds(values, floor=None, ceiling=None, least_span=1.0, pad=0.1):
    values = [value for value in values if value is not None]
    if not values:
        low = 0.0 if floor is None else floor
        high = low + least_span if ceiling is None else ceiling
        return low, high
    low, high = float(min(values)), float(max(values))
    want = max((high - low) * (1 + 2 * pad), least_span)
    if floor is not None and ceiling is not None \
            and want >= ceiling - floor:
        return float(floor), float(ceiling)
    middle = (high + low) / 2
    low, high = middle - want / 2, middle + want / 2
    if floor is not None and low < floor:
        high += floor - low
        low = floor
    if ceiling is not None and high > ceiling:
        low -= high - ceiling
        high = ceiling
    if floor is not None:
        low = max(low, floor)
    if ceiling is not None:
        high = min(high, ceiling)
    if high - low <= 0:
        high = low + least_span
    return low, high


def nice_step(span, count):
    if span <= 0 or count <= 0:
        return 1.0
    rough = span / count
    power = 10 ** math.floor(math.log10(rough))
    for multiple in (1, 2, 5, 10):
        if multiple * power >= rough:
            return multiple * power
    return 10 * power


def ticks(low, high, count=4):
    if high <= low:
        return (low,)
    step = nice_step(high - low, count)
    first = math.ceil(low / step) * step
    out = []
    value = first
    while value <= high + step * 1e-9:
        out.append(round(value, 10))
        value += step
    return tuple(out)


def duration_words(seconds):
    seconds = int(round(max(0.0, seconds)))
    if seconds < 60:
        return f"{seconds}s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m" if rest < 30 else f"{minutes + 1}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h" if not minutes else f"{hours}h {minutes}m"


TIME_STEPS = (5, 10, 15, 30, 60, 120, 300, 600, 900, 1800,
              3600, 7200, 10800, 21600, 43200, 86400)


def time_step(span, count):
    if span <= 0 or count <= 0:
        return TIME_STEPS[0]
    rough = span / count
    for step in TIME_STEPS:
        if step >= rough:
            return step
    return TIME_STEPS[-1]


def time_labels(span, count=4):
    if span <= 0:
        return ((0.0, "now"),)
    step = time_step(span, count)
    out = [(0.0, "now")]
    value = step
    while value <= span + step * 1e-9:
        out.append((float(value), duration_words(value)))
        value += step
    return tuple(out)
