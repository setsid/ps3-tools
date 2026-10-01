import time

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve,
                            QPropertyAnimation, QSize, Property, Qt,
                            Signal)
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QPushButton, QSizePolicy, QWidget)

from ps3diag.parsers import (html_to_text, human_size, parse_cpursx,
                            parse_hdd_free, parse_identity,
                            parse_running_title, parse_storage)
from ps3diag.transport import HttpProbe

from ..updates import free_bytes_for
from . import icons
from .widgets import IconLabel, mix

PATHS = ("/", "/cpursx.ps3")

TIMEOUT = 5.0

WARM_C = 70.0
HOT_C = 80.0

VALUE_FADE_MS = 100

VALUE_FADE_FLOOR = 0.15

FLASH_KEYS = ("cpu", "rsx")
FLASH_MS = 320

FLASH_STRENGTH = 0.55

STRIP_IN_MS = 180
STRIP_OUT_MS = 150

STRIP_SLIDE_PX = 6


def make_probe(host, timeout=TIMEOUT):
    return HttpProbe(host, timeout=timeout)


RUNNING_PATHS = ("/cpursx.ps3",)


def read_page_text(host, probe_factory=None, cancelled=lambda: False,
                   paths=RUNNING_PATHS):
    probe = (probe_factory or make_probe)(host, TIMEOUT)
    parts = []
    for path in paths:
        if cancelled():
            return ""
        response = probe.get(path)
        if response.ok:
            parts.append(html_to_text(response.body))
    return "\n".join(parts)


def read_console(host, probe_factory=None, cancelled=lambda: False):
    probe = (probe_factory or make_probe)(host, TIMEOUT)
    parts = []
    for path in PATHS:
        if cancelled():
            return {}
        response = probe.get(path)
        if response.ok:
            parts.append(html_to_text(response.body))
    if not parts:
        return {}
    text = "\n".join(parts)
    facts = dict(parse_identity(text))
    facts.update(parse_cpursx(text))
    facts["devices"] = parse_storage(text)
    free = parse_hdd_free(text)
    if free is not None:
        facts["hdd_free_bytes"] = free
    facts["running_title"] = parse_running_title(text)
    return facts


def free_space_text(facts, device="dev_hdd0"):
    facts = facts or {}
    free = free_bytes_for(facts.get("devices"), device)
    if free is None:
        free = facts.get("hdd_free_bytes")
    if free is None:
        return ""
    return f"{human_size(free)} free"


def relative_time(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "just now"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} hr ago"
    days = hours // 24
    return "1 day ago" if days == 1 else f"{days} days ago"


def firmware_text(facts):
    facts = facts or {}
    kind = (facts.get("firmware_kind") or "").strip().lower()
    version = (facts.get("firmware_version") or "").strip()
    if kind == "hen":
        return f"HEN {(facts.get('hen_version') or version).strip()}".strip()
    if kind == "cfw":
        cobra = (facts.get("cobra_version") or "").strip()
        return f"CFW Cobra {cobra}" if cobra else f"CFW {version}".strip()
    if kind == "ofw":
        return f"OFW {version}".strip()
    return ""


def running_title(facts):
    return (facts or {}).get("running_title") or ""


def _number(value):
    if float(value).is_integer():
        return str(int(value))
    return f"{float(value):.1f}"


def temperature_token(celsius):
    if celsius > HOT_C:
        return "error"
    if celsius >= WARM_C:
        return "warn"
    return "ok"


def _temperature(facts, key):
    value = facts.get(key)
    if not isinstance(value, (int, float)):
        return None
    return f"{_number(value)} °C", temperature_token(float(value))


def _cpu(facts):
    return _temperature(facts, "cpu_temp_c")


def _rsx(facts):
    return _temperature(facts, "rsx_temp_c")


def _fan(facts):
    speed = facts.get("fan_speed_percent")
    if not isinstance(speed, int):
        return None
    mode = facts.get("fan_mode")
    return (f"{speed}% {mode}" if mode else f"{speed}%"), "text"


def _firmware(facts):
    return None


def _uptime(facts):
    uptime = facts.get("uptime")
    if not uptime:
        return None
    return str(uptime), "text"


FIELDS = (
    ("cpu", "CPU", _cpu),
    ("rsx", "RSX", _rsx),
    ("fan", "Fan", _fan),
    ("uptime", "Uptime", _uptime),
)


def read_fields(facts):
    out = []
    for key, label, reader in FIELDS:
        found = reader(facts or {})
        if found is not None:
            out.append((key, label, found[0], found[1]))
    return tuple(out)


class _Rule(QWidget):
    def __init__(self, theme, parent=None):
        super().__init__(parent)
        self._theme = theme
        self.setFixedSize(1, 16)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(self._theme.colour("border")))
        painter.end()


class _Stat(QWidget):
    def __init__(self, key, caption, value, token, theme, parent=None):
        super().__init__(parent)
        self.key = key
        self.token = token
        self._theme = theme
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(7)
        self.caption = QLabel(caption, self)
        self.value = QLabel(value, self)
        self.value.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.caption)
        row.addWidget(self.value)
        self.setAccessibleName(f"{caption} {value}")
        self._fade = 1.0
        self._flash = 0.0
        self._pending = None
        self._fading = QPropertyAnimation(self, b"fade", self)
        self._fading.setDuration(VALUE_FADE_MS)
        self._fading.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._fading.setStartValue(1.0)
        self._fading.setKeyValueAt(0.5, VALUE_FADE_FLOOR)
        self._fading.setEndValue(1.0)
        self._fading.finished.connect(self._take_the_new_value)
        self._flashing = QPropertyAnimation(self, b"flash", self)
        self._flashing.setDuration(FLASH_MS)
        self._flashing.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._flashing.setStartValue(0.0)
        self._flashing.setKeyValueAt(0.2, 1.0)
        self._flashing.setEndValue(0.0)
        theme.changed.connect(self.apply_theme)
        self.apply_theme()

    @property
    def fade_animation(self):
        return self._fading

    @property
    def flash_animation(self):
        return self._flashing

    def set_value(self, value, token):
        if value == self.value.text() and token == self.token:
            return False
        self._pending = (value, token)
        self._fading.stop()
        self._fading.start()
        if self.key in FLASH_KEYS:
            self._flashing.stop()
            self._flashing.start()
        return True

    def finish_animations(self):
        for animation in (self._fading, self._flashing):
            if animation.state() == QAbstractAnimation.State.Running:
                animation.setCurrentTime(animation.duration())
        self._take_the_new_value()

    def _take_the_new_value(self):
        if self._pending is None:
            return
        value, token = self._pending
        self._pending = None
        self.token = token
        self.value.setText(value)
        self.setAccessibleName(f"{self.caption.text()} {value}")
        self.apply_theme()

    def get_fade(self):
        return self._fade

    def set_fade(self, value):
        self._fade = float(value)
        if (self._pending is not None
                and self._fading.currentTime() * 2 >= self._fading.duration()):
            self._take_the_new_value()
            return
        self.apply_theme()

    fade = Property(float, get_fade, set_fade)

    def get_flash(self):
        return self._flash

    def set_flash(self, value):
        self._flash = float(value)
        self.apply_theme()

    flash = Property(float, get_flash, set_flash)

    def apply_theme(self):
        self.caption.setStyleSheet(
            f"color: {self._theme.colour('text_dim')};")
        self.value.setStyleSheet(
            f"color: {self._value_ink()}; font-weight: 600;")

    def _value_ink(self):
        colour = self._theme.colour(self.token)
        if self._flash > 0.0:
            colour = mix(colour, self._theme.colour("text"),
                         FLASH_STRENGTH * self._flash)
        if self._fade >= 1.0:
            return colour
        ink = QColor(colour)
        return (f"rgba({ink.red()}, {ink.green()}, {ink.blue()},"
                f" {max(0.0, min(1.0, self._fade)):.3f})")

    def value_colour(self):
        return self._theme.colour(self.token)


class ConsoleStats(QWidget):
    visibility_changed = Signal(bool)

    def __init__(self, services, parent=None, probe_factory=None):
        super().__init__(parent)
        self.setObjectName("consoleStats")
        self._services = services
        self._theme = services.theme
        self._connection = services.connection
        self._probe_factory = probe_factory
        self._facts = {}
        self._stats = []
        self._task = None
        self._generation = 0
        self._due = False
        self._seen = (self._connection.host, self._connection.connection)

        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(16, 9, 10, 9)
        self._row.setSpacing(18)

        self._mark = IconLabel("console", "text_dim", self._theme, 16, self)
        self._row.addWidget(self._mark, 0, Qt.AlignmentFlag.AlignVCenter)

        self._refresh = QPushButton("", self)
        self._refresh.setProperty("flat", True)
        self._refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh.setToolTip("Read these figures from the console again.")
        self._refresh.setAccessibleName("Refresh the console figures")
        self._refresh.clicked.connect(self.refresh)
        self._row.addWidget(self._refresh, 0, Qt.AlignmentFlag.AlignVCenter)

        self._row.addStretch(1)
        self._free_label = QLabel("", self)
        self._free_label.setObjectName("dim")
        self._free_label.setAccessibleName("Free space on the console")
        self._free_label.setVisible(False)
        self._row.addWidget(self._free_label, 0,
                            Qt.AlignmentFlag.AlignVCenter)

        self._firmware_label = QLabel("", self)
        self._firmware_label.setObjectName("dim")
        self._firmware_label.setAccessibleName("Console firmware")
        self._firmware_label.setVisible(False)
        self._row.addWidget(self._firmware_label, 0,
                            Qt.AlignmentFlag.AlignVCenter)

        self._event_label = QLabel("", self)
        self._event_label.setObjectName("dim")
        self._event_label.setAccessibleName("The last thing that happened")
        self._event_label.setAlignment(Qt.AlignmentFlag.AlignRight
                                       | Qt.AlignmentFlag.AlignVCenter)
        self._event_label.setVisible(False)
        self._row.addWidget(self._event_label, 0,
                            Qt.AlignmentFlag.AlignVCenter)
        self._event = ""
        self._event_at = 0.0

        self._presence = 1.0
        self._row_margins = self._row.getContentsMargins()
        self._fade_effect = QGraphicsOpacityEffect(self)
        self._fade_effect.setOpacity(1.0)
        self.setGraphicsEffect(self._fade_effect)
        self._arriving = QPropertyAnimation(self, b"presence", self)
        self._arriving.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._arriving.setDuration(STRIP_IN_MS)
        self._arriving.finished.connect(self._settled)

        self._theme.changed.connect(self._apply_theme)
        self._connection.changed.connect(self._connection_changed)
        self._apply_theme()
        self.setVisible(False)

    @property
    def presence_animation(self):
        return self._arriving

    def get_presence(self):
        return self._presence

    def set_presence(self, value):
        self._presence = float(value)
        self._fade_effect.setOpacity(max(0.0, min(1.0, self._presence)))
        drop = round(STRIP_SLIDE_PX * (1.0 - self._presence))
        left, top, right, bottom = self._row_margins
        self._row.setContentsMargins(left, top + drop, right, bottom - drop)

    presence = Property(float, get_presence, set_presence)

    def finish_animations(self):
        if self._arriving.state() == QAbstractAnimation.State.Running:
            self._arriving.setCurrentTime(self._arriving.duration())
        for stat in self._stats:
            stat.finish_animations()

    def _settled(self):
        if self._presence <= 0.0:
            self.setVisible(False)

    def _arrive_or_leave(self, showing):
        self._arriving.stop()
        if showing:
            if self.isVisible() and self._presence >= 1.0:
                return
            if not self.isVisible():
                self.set_presence(0.0)
                self.setVisible(True)
            self._arriving.setDuration(STRIP_IN_MS)
            self._arriving.setStartValue(self._presence)
            self._arriving.setEndValue(1.0)
            self._arriving.start()
            return
        if not self.isVisible():
            self.set_presence(0.0)
            return
        self._arriving.setDuration(STRIP_OUT_MS)
        self._arriving.setStartValue(self._presence)
        self._arriving.setEndValue(0.0)
        self._arriving.start()

    def fields(self):
        return tuple((stat.key, stat.caption.text(), stat.value.text(),
                      stat.token) for stat in self._stats)

    def stat(self, key):
        for stat in self._stats:
            if stat.key == key:
                return stat
        return None

    @property
    def busy(self):
        return self._task is not None

    def clear(self):
        self._facts = {}
        self._draw()

    def refresh(self):
        host = (self._connection.host or "").strip()
        if not host or self._task is not None:
            return None
        self._generation += 1
        generation = self._generation
        factory = self._probe_factory

        def work(control):
            facts = read_console(host, factory, lambda: control.cancelled)
            return {"host": host, "facts": facts}

        task = self._services.submit(work)
        self._task = task
        self._refresh.setEnabled(False)
        task.finished.connect(
            lambda result: self._arrived(generation, result))
        task.failed.connect(lambda _message: self._finished(generation))
        task.done.connect(lambda: self._finished(generation))
        return task

    def _connection_changed(self):
        now = (self._connection.host, self._connection.connection)
        if now == self._seen:
            return
        self._seen = now
        if self._connection.connected:
            self._due = True
            self.wake()
            return
        self._due = False
        self.clear()

    def wake(self):
        if self._due and self._on_screen():
            self._due = False
            self.refresh()

    def _on_screen(self):
        parent = self.parentWidget()
        return parent is None or parent.isVisible()

    def _arrived(self, generation, result):
        if generation != self._generation or not result:
            return
        if result.get("host") != self._connection.host:
            return
        self._facts = result.get("facts") or {}
        self._draw()

    def _finished(self, generation):
        if generation != self._generation:
            return
        self._task = None
        self._refresh.setEnabled(True)

    def _draw(self):
        found = read_fields(self._facts)
        self._paint_right()
        if self._same_figures(found):
            for stat, (_key, _label, value, token) in zip(self._stats, found):
                stat.set_value(value, token)
            self.setToolTip(self._summary())
            self.updateGeometry()
            self.visibility_changed.emit(True)
            return

        for stat in self._stats:
            self._row.removeWidget(stat)
            stat.hide()
            stat.setParent(None)
            stat.deleteLater()
        for rule in self.findChildren(_Rule):
            self._row.removeWidget(rule)
            rule.hide()
            rule.setParent(None)
            rule.deleteLater()
        self._stats = []

        for index, (key, label, value, token) in enumerate(found):
            if index:
                rule = _Rule(self._theme, self)
                self._row.insertWidget(self._trailing_at(), rule,
                                       0, Qt.AlignmentFlag.AlignVCenter)
                rule.show()
            stat = _Stat(key, label, value, token, self._theme, self)
            self._row.insertWidget(self._trailing_at(), stat,
                                   0, Qt.AlignmentFlag.AlignVCenter)
            stat.show()
            self._stats.append(stat)

        self.setToolTip(self._summary())
        showing = bool(found) or self._has_right()
        self._arrive_or_leave(showing)
        self.updateGeometry()
        self.visibility_changed.emit(showing)

    def _trailing_at(self):
        return self._row.count() - 4

    def note_event(self, text):
        self._event = (text or "").strip()
        self._event_at = time.monotonic() if self._event else 0.0
        self._paint_right()

    def event_text(self):
        if not self._event:
            return ""
        ago = relative_time(time.monotonic() - self._event_at)
        return f"{self._event} · {ago}"

    def free_text(self):
        return self._free_label.text()

    def firmware_text_shown(self):
        return self._firmware_label.text()

    def _has_right(self):
        return bool(self.free_text() or self.firmware_text_shown()
                    or self.event_text())

    def _paint_right(self):
        free = free_space_text(self._facts) if self._facts else ""
        self._free_label.setText(free)
        self._free_label.setVisible(bool(free))
        firmware = firmware_text(self._facts) if self._facts else ""
        self._firmware_label.setText(firmware)
        self._firmware_label.setVisible(bool(firmware))
        event = self.event_text()
        self._event_label.setText(event)
        self._event_label.setVisible(bool(event))

    def _same_figures(self, found):
        if not found or not self._stats:
            return False
        return ([stat.key for stat in self._stats]
                == [key for key, _label, _value, _token in found])

    def _summary(self):
        bits = []
        version = self._facts.get("webman_version")
        if version:
            bits.append(f"webMAN {version}")
        host = (self._connection.host or "").strip()
        if host:
            bits.append(f"read from the console at {host}")
        return ". ".join(bits) + "." if bits else ""

    def _apply_theme(self):
        self._refresh.setIcon(icons.icon(
            "refresh", self._theme.colour("text_dim"), 15,
            self.devicePixelRatioF()))
        self._refresh.setIconSize(QSize(15, 15))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = self.rect().adjusted(0, 0, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(body, 10, 10)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._theme.colour("surface")))
        painter.drawPath(path)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QColor(self._theme.colour("border")))
        painter.drawPath(path)
        painter.end()
