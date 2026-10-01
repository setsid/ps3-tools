import base64
import importlib
import ipaddress
import json
import os
import pkgutil
import sys
import threading
import time

from PySide6.QtCore import (QByteArray, QEasingCurve, QParallelAnimationGroup,
                            QPoint, QPointF, QPropertyAnimation, QRectF, QSize,
                            QVariantAnimation, Property, Qt, QTimer, QUrl,
                            Signal)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QDesktopServices,
                           QFont, QGuiApplication, QIcon, QImage, QPainter,
                           QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFrame, QInputDialog,
                               QMessageBox,
                               QGraphicsBlurEffect, QGraphicsOpacityEffect,
                               QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QProgressBar, QPushButton,
                               QVBoxLayout, QWidget)

from ps3diag import config, discovery
from .. import profiles
from ps3diag.parsers import SIGNATURE_THRESHOLD, looks_like_webman, \
    webman_score
from ps3diag.transport import HttpProbe, tcp_open

from .. import APP_NAME, FULL_NAME, PROJECT_URL, VENDOR, VERSION, crashreport
from . import consolestats, icons, registry, widgets
from .consolestats import relative_time  # noqa: F401
from .launcher import Launcher
from .screen import ConnectionState, Services
from .theme import AppTheme, menu_palette, qt_palette, stylesheet
from .updatebanner import UpdateBanner
from .widgets import StatusDot

CHECK_TIMEOUT = 8.0

SCAN_CONNECT_TIMEOUT = 1.0

SCAN_FETCH_TIMEOUT = 4.0

CHECK_LABEL = "Check IP"
CHECK_HINT = ("Ask the console at this address whether it is there and "
              "running webMAN.")
DISCONNECT_LABEL = "Disconnect"
DISCONNECT_HINT = ("Stop using this console, so a different one can be found. "
                   "Nothing is sent to the console.")

SCAN_CONNECT_TIMEOUT_KEY = "scan_connect_timeout"
SCAN_FETCH_TIMEOUT_KEY = "scan_fetch_timeout"


def _timeout(settings, key, default):
    try:
        value = float((settings or {}).get(key, default))
    except (TypeError, ValueError):
        return default
    return value if 0.05 <= value <= 60.0 else default


def _seconds(value):
    return f"{value:g} second" + ("" if value == 1 else "s")

TRANSITION_MS = 200

HOME_KEY = "__home__"

CANNOT_REACH = (
    "Could not reach {host}. Check the PS3 is switched on, that it is showing "
    "the main menu rather than running a game, that webMAN is running, and "
    "that it is plugged into the same router as this PC.")

NOT_WEBMAN = (
    "Something answered at {host}, but it is not webMAN. Check the address is "
    "the console's and not the router's, and that webMAN is running.")

CONNECTION_WORDS = {
    "unknown": ("Not checked", "text_dim"),
    "checking": ("Checking", "info"),
    "connected": ("Connected", "ok"),
    "unreachable": ("Cannot be reached", "error"),
}


SETTINGS_FILE = "ps3-tools.json"


def settings_paths():
    return config.candidate_paths(SETTINGS_FILE)


def load_settings():
    config.migrate(SETTINGS_FILE)
    for path in settings_paths():
        try:
            with open(path, encoding="utf-8") as handle:
                stored = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(stored, dict):
            stored["_path"] = path
            return stored
    return {"host": config.load().get("ip", "")}


def save_settings(settings):
    payload = {}
    for key, value in settings.items():
        if key.startswith("_"):
            continue
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            continue
        payload[key] = value
    for path in settings_paths():
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
            return path
        except OSError:
            continue
    return None


KNOWN_SCREEN_MODULES = ("about", "diagnostics", "gameupdates",
                        "installpkg", "monitor", "patcher", "saves",
                        "transfer")


def _bundled_screens():
    from ..screens import (about, diagnostics, gameupdates,  # noqa: F401
                           installpkg, monitor, patcher, saves, transfer)
    return (about, diagnostics, patcher)


def _discover_screen_modules(package):
    try:
        found = [info.name for info in pkgutil.iter_modules(
            list(getattr(package, "__path__", [])))
            if not info.name.startswith("_")]
    except Exception:
        found = []
    return found, bool(found)


def load_screen_modules():
    problems = []
    try:
        package = importlib.import_module("ps3tools.screens")
    except Exception as exc:
        return [f"The tool modules could not be loaded: {exc}"]

    discovered, enumerated = _discover_screen_modules(package)
    names = list(discovered)
    names.extend(name for name in KNOWN_SCREEN_MODULES if name not in names)

    for name in names:
        full = f"{package.__name__}.{name}"
        try:
            importlib.import_module(full)
        except ModuleNotFoundError as exc:
            if name in discovered or exc.name != full:
                problems.append(f"{name} could not be loaded: {exc}")
        except Exception as exc:
            problems.append(f"{name} could not be loaded: {exc}")

    if not enumerated and not registry.screens():
        problems.append(
            "No tool modules could be found in this build. Reinstall it or "
            "ask whoever sent it to you for the full version.")
    return problems


def _chevron(colour, size=14):
    ratio = 2
    pixmap = QPixmap(size * ratio, size * ratio)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(colour), 1.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    path.moveTo(size * 0.63, size * 0.18)
    path.lineTo(size * 0.33, size * 0.5)
    path.lineTo(size * 0.63, size * 0.82)
    painter.drawPath(path)
    painter.end()
    return pixmap


def back_arrow_icon(colour, dim_colour, size=14):
    icon = QIcon(_chevron(colour, size))
    icon.addPixmap(_chevron(dim_colour, size), QIcon.Mode.Disabled)
    return icon


LOGO_BLUE_EXCESS = 60


SHUTDOWN_WAIT_MS = 4000

BRAND_LOGO_HEIGHT = 44

LOGO_CHEVRONS = (40, 64, 260, 260)
LOGO_WORDMARK = (340, 74, 949, 176)
LOGO_BYLINE = (340, 217, 586, 269)

LOGO_GAP = 81

LOGO_BYLINE_MIN = 13

LOGO_FILE = "logo.png"


def brand_logo_path():
    for base in (config.bundle_dir(), config.app_dir()):
        candidate = os.path.join(base, LOGO_FILE)
        if os.path.isfile(candidate):
            return candidate
    return ""


class BrandLogo(QLabel):
    def __init__(self, path, url, height, parent=None):
        super().__init__(parent)
        self.url = url
        self._source = QImage(path)
        self._height = height
        self._cache = {}
        self.setObjectName("brandLogo")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"Open {url} in your browser.")
        self.setAccessibleName(f"{FULL_NAME}, opens {url}")

    @property
    def usable(self):
        return not self._source.isNull()

    def apply_theme(self, dark):
        if not self.usable:
            return
        pixmap = self._cache.get(dark)
        if pixmap is None:
            pixmap = QPixmap.fromImage(self._render(dark))
            self._cache[dark] = pixmap
        self.setPixmap(pixmap)
        self.setFixedSize(pixmap.size())

    def _render(self, dark):
        ratio = self.devicePixelRatioF() if hasattr(
            self, "devicePixelRatioF") else 1.0
        tall = max(1, int(self._height * ratio))
        source = self._laid_out(tall)
        image = source.scaledToHeight(
            tall, Qt.TransformationMode.SmoothTransformation)
        image = image.convertToFormat(QImage.Format.Format_ARGB32)
        if not dark:
            _invert_neutrals(image)
        image.setDevicePixelRatio(ratio)
        return image

    def _laid_out(self, tall):
        full = self._cropped(_union(LOGO_CHEVRONS, LOGO_WORDMARK,
                                    LOGO_BYLINE))
        byline_height = (LOGO_BYLINE[3] - LOGO_BYLINE[1])
        if byline_height * tall / max(1, full.height()) >= LOGO_BYLINE_MIN:
            return full
        chevrons = self._cropped(LOGO_CHEVRONS)
        wordmark = self._cropped(LOGO_WORDMARK)
        width = chevrons.width() + LOGO_GAP + wordmark.width()
        height = max(chevrons.height(), wordmark.height())
        composed = QImage(width, height, QImage.Format.Format_ARGB32)
        composed.fill(Qt.GlobalColor.transparent)
        painter = QPainter(composed)
        painter.drawImage(0, (height - chevrons.height()) // 2, chevrons)
        painter.drawImage(chevrons.width() + LOGO_GAP,
                          (height - wordmark.height()) // 2, wordmark)
        painter.end()
        return composed

    def _cropped(self, box):
        left, top, right, bottom = box
        return self._source.copy(left, top, right - left, bottom - top)

    def open(self):
        return QDesktopServices.openUrl(QUrl(self.url))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.open()
        super().mouseReleaseEvent(event)


def _union(*boxes):
    return (min(box[0] for box in boxes), min(box[1] for box in boxes),
            max(box[2] for box in boxes), max(box[3] for box in boxes))


def _invert_neutrals(image):
    for y in range(image.height()):
        for x in range(image.width()):
            pixel = image.pixelColor(x, y)
            alpha = pixel.alpha()
            if not alpha:
                continue
            red, green, blue = pixel.red(), pixel.green(), pixel.blue()
            if blue - (red + green) / 2 > LOGO_BLUE_EXCESS:
                continue
            level = 255 - (red + green + blue) // 3
            image.setPixelColor(x, y, QColor(level, level, level, alpha))


class LinkLabel(QLabel):
    def __init__(self, text, url, parent=None):
        super().__init__(text, parent)
        self.url = url
        self.setObjectName("brandLink")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"Open {url} in your browser.")
        self.setAccessibleName(f"{text}, opens {url}")

    def open(self):
        return QDesktopServices.openUrl(QUrl(self.url))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.open()
        super().mouseReleaseEvent(event)

    def enterEvent(self, event):
        self._underline(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._underline(False)
        super().leaveEvent(event)

    def _underline(self, on):
        font = QFont(self.font())
        font.setUnderline(on)
        self.setFont(font)


VIRTUAL_SUBNETS = discovery.VIRTUAL_SUBNETS


def _private_address(addresses):
    return discovery.preferred_address(addresses)


def _listed(items):
    items = [item for item in items if item]
    if len(items) < 2:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + " and " + items[-1]


def _networks_label(addresses):
    networks = []
    for address in addresses:
        network = _subnet_label(address)
        if network and network not in networks:
            networks.append(network)
    return _listed(networks)


def _subnet_label(address):
    try:
        network = ipaddress.ip_network(f"{address}/24", strict=False)
    except ValueError:
        return ""
    return str(network)


class CandidateDialog(QDialog):
    def __init__(self, candidates, parent=None):
        super().__init__(parent)
        self.setWindowTitle("More than one PS3 answered")
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 18, 20, 18)
        column.setSpacing(12)

        blurb = QLabel(
            "These answered like a PS3 running webMAN. Pick the one you want "
            "to work on; the address goes into the box and nothing is done to "
            "it until you ask.", self)
        blurb.setWordWrap(True)
        column.addWidget(blurb)

        self._list = QListWidget(self)
        for candidate in candidates:
            text = (f"{candidate.address}  -  {candidate.title}"
                    if candidate.title else candidate.address)
            item = QListWidgetItem(text, self._list)
            item.setData(Qt.ItemDataRole.UserRole, candidate.address)
        self._list.setCurrentRow(0)
        self._list.itemDoubleClicked.connect(self.accept)
        column.addWidget(self._list)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)

    def chosen(self):
        item = self._list.currentItem()
        return "" if item is None else item.data(Qt.ItemDataRole.UserRole)


class AnimatedTick(QWidget):
    finished = Signal()

    def __init__(self, colour, size=72, parent=None):
        super().__init__(parent)
        self._colour = colour
        self._progress = 0.0
        self.setFixedSize(size, size)
        self._animation = QPropertyAnimation(self, b"progress", self)
        self._animation.setDuration(420)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.finished.connect(self.finished)

    def start(self):
        self._animation.stop()
        self._progress = 0.0
        self._animation.start()

    def get_progress(self):
        return self._progress

    def set_progress(self, value):
        self._progress = float(value)
        self.update()

    progress = Property(float, get_progress, set_progress)

    def paintEvent(self, _event):
        side = min(self.width(), self.height())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(self._colour))
        pen.setWidthF(max(2.0, side * 0.09))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        inset = pen.widthF()
        box = QRectF(inset, inset, side - inset * 2, side - inset * 2)
        ring = min(1.0, self._progress / 0.6)
        if ring > 0:
            painter.drawArc(box, 90 * 16, -int(360 * 16 * ring))
        mark = max(0.0, (self._progress - 0.45) / 0.55)
        if mark > 0:
            points = [(0.30, 0.52), (0.44, 0.66), (0.71, 0.38)]
            path = QPainterPath()
            path.moveTo(side * points[0][0], side * points[0][1])
            first = QPointF(side * points[1][0], side * points[1][1])
            second = QPointF(side * points[2][0], side * points[2][1])
            if mark <= 0.5:
                where = mark / 0.5
                path.lineTo(
                    side * points[0][0] + (first.x() - side * points[0][0])
                    * where,
                    side * points[0][1] + (first.y() - side * points[0][1])
                    * where)
            else:
                where = (mark - 0.5) / 0.5
                path.lineTo(first)
                path.lineTo(first.x() + (second.x() - first.x()) * where,
                            first.y() + (second.y() - first.y()) * where)
            painter.drawPath(path)


class Spinner(QWidget):
    def __init__(self, colour, size=18, parent=None):
        super().__init__(parent)
        self._colour = colour
        self._angle = 0
        self.setFixedSize(size, size)
        self._animation = QPropertyAnimation(self, b"angle", self)
        self._animation.setDuration(1100)
        self._animation.setStartValue(0)
        self._animation.setEndValue(360)
        self._animation.setLoopCount(-1)

    def set_colour(self, colour):
        self._colour = colour
        self.update()

    def get_angle(self):
        return self._angle

    def set_angle(self, value):
        self._angle = int(value)
        self.update()

    angle = Property(int, get_angle, set_angle)

    def showEvent(self, event):
        super().showEvent(event)
        self._animation.start()

    def hideEvent(self, event):
        self._animation.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._animation.stop()
        super().closeEvent(event)

    def paintEvent(self, _event):
        side = min(self.width(), self.height())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(self._colour))
        pen.setWidthF(max(1.6, side * 0.13))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        inset = pen.widthF()
        box = QRectF(inset, inset, side - inset * 2, side - inset * 2)
        painter.drawArc(box, -self._angle * 16, 270 * 16)


class FirstRunDialog(QDialog):
    LINGER_MS = 700

    def __init__(self, bar, theme, parent=None):
        super().__init__(parent)
        self._bar = bar
        self._theme = theme
        self._closing = False
        self.setObjectName("firstRun")
        self.setWindowTitle("Find your PS3")
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        self.body = QFrame(self)
        self.body.setObjectName("firstRunBody")
        self.body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        shell.addWidget(self.body)

        column = QVBoxLayout(self.body)
        column.setContentsMargins(28, 18, 28, 26)
        column.setSpacing(14)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addStretch(1)
        self.dismiss_button = QPushButton("\u2715", self)
        self.dismiss_button.setObjectName("dismiss")
        self.dismiss_button.setProperty("flat", True)
        self.dismiss_button.setFixedSize(30, 30)
        self.dismiss_button.setToolTip("Carry on without a console.")
        self.dismiss_button.setAccessibleName("Close")
        self.dismiss_button.clicked.connect(self.reject)
        top.addWidget(self.dismiss_button)
        column.addLayout(top)

        heading = QLabel("Let's find your PS3", self)
        heading_font = QFont(heading.font())
        heading_font.setPointSize(heading_font.pointSize() + 7)
        heading_font.setBold(True)
        heading.setFont(heading_font)
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addWidget(heading)

        blurb = QLabel(
            "Switch the console on, leave it on the main menu, and press the "
            "button. If you already know its address, type it in instead.",
            self)
        blurb.setWordWrap(True)
        blurb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addWidget(blurb)

        self.tick = AnimatedTick(theme.colour("ok") or theme.colour("accent"),
                                 parent=self)
        self.tick.hide()
        self.tick.finished.connect(self._after_tick)
        tick_row = QHBoxLayout()
        tick_row.addStretch(1)
        tick_row.addWidget(self.tick)
        tick_row.addStretch(1)
        column.addLayout(tick_row)

        self.find_button = QPushButton("Find my PS3", self)
        self.find_button.setObjectName("bigFind")
        self.find_button.setMinimumHeight(54)
        widgets.set_role(self.find_button, widgets.PRIMARY)
        find_font = QFont(self.find_button.font())
        find_font.setPointSize(find_font.pointSize() + 3)
        find_font.setBold(True)
        self.find_button.setFont(find_font)
        self.find_button.clicked.connect(self._on_find)
        column.addWidget(self.find_button)

        busy = QHBoxLayout()
        busy.setSpacing(8)
        busy.addStretch(1)
        self.spinner = Spinner(theme.colour("accent"), parent=self)
        self.spinner.hide()
        busy.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status = QLabel("", self)
        self.status.setObjectName("dim")
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        busy.addWidget(self.status, 0, Qt.AlignmentFlag.AlignVCenter)
        busy.addStretch(1)
        column.addLayout(busy)

        typed = QHBoxLayout()
        typed.setSpacing(8)
        self.address = QLineEdit(self)
        self.address.setPlaceholderText("or type it: 192.168.1.50")
        self.address.setMinimumWidth(210)
        self.address.setAccessibleName("PlayStation 3 address")
        self.address.returnPressed.connect(self._on_check)
        typed.addWidget(self.address, 1)
        self.check_button = QPushButton(CHECK_LABEL, self)
        self.check_button.clicked.connect(self._on_check)
        typed.addWidget(self.check_button)
        column.addLayout(typed)

        self._bar.connection.changed.connect(self._on_connection)
        self._on_connection()

    def _on_find(self):
        self.status.setText("Looking for a console on this network.")
        self.spinner.show()
        self._bar.find()

    def _on_check(self):
        host = self.address.text().strip()
        if not host:
            self.status.setText("Type the console's address, or press Find "
                                "my PS3.")
            return
        self._bar.set_address(host)
        self._bar.check()

    def _on_connection(self):
        state = self._bar.connection.connection
        if state == "connected":
            self._succeed()
            return
        scanning = self._bar.connection.scan == "scanning"
        busy = state == "checking" or scanning
        self.find_button.setEnabled(not busy)
        self.check_button.setEnabled(not busy)
        self.spinner.setVisible(busy)
        if busy:
            detail = self._bar.connection.scan_detail
            if detail:
                self.status.setText(detail)
            else:
                self.status.setText(
                    "Looking for a console on this network." if scanning
                    else "Asking that address whether it is there.")
            return
        detail = (self._bar.connection.scan_detail
                  or self._bar.connection.connection_detail)
        if state == "unreachable" and detail:
            self.status.setText(detail)
        elif self._bar.connection.scan == "none" and detail:
            self.status.setText(detail)

    def _succeed(self):
        if self._closing:
            return
        self._closing = True
        host = self._bar.connection.host
        self.status.setText(f"Found it at {host}.")
        self.spinner.hide()
        self.find_button.hide()
        self.check_button.hide()
        self.address.hide()
        self.dismiss_button.hide()
        self.tick.show()
        self.tick.start()

    def _after_tick(self):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self.accept)
        timer.start(self.LINGER_MS)


EVENT_SEPARATOR = "\u00b7"

AGO_TICK_MS = 30000


class ConnectionBar(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.setObjectName("connectionBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.services = services
        self._connection = services.connection
        self._theme = services.theme

        column = QVBoxLayout(self)
        column.setContentsMargins(24, 10, 24, 10)
        column.setSpacing(4)
        line = QWidget(self)
        column.addWidget(line)
        row = QHBoxLayout(line)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        self._console_button = QPushButton(self)
        self._console_button.setObjectName("consoleButton")
        self._console_button.setProperty("flat", True)
        self._console_button.setToolTip("Switch between your consoles, or "
                                        "give this one a name.")
        self._console_menu = QMenu(self._console_button)
        self._console_button.setMenu(self._console_menu)
        self._console_menu.aboutToShow.connect(self._fill_console_menu)
        self._console_button.clicked.connect(self._console_pressed)
        self._console_button.hide()
        row.addWidget(self._console_button)

        label = QLabel("PlayStation 3 address", self)
        row.addWidget(label)

        self._address = QLineEdit(self._connection.host, self)
        self._address.setPlaceholderText("for example 192.168.1.50")
        self._address.setClearButtonEnabled(True)
        self._address.setFixedWidth(200)
        self._address.setAccessibleName("PlayStation 3 address")
        self._address.textChanged.connect(self._address_typed)
        self._address.returnPressed.connect(self.check)
        row.addWidget(self._address)

        self._check_button = QPushButton(CHECK_LABEL, self)
        self._check_button.setProperty("primary", True)
        self._check_button.setToolTip(
            "Ask the console at that address whether it is there.")
        self._check_button.clicked.connect(self._check_or_disconnect)
        row.addWidget(self._check_button)

        self._find_button = QPushButton("Find my PS3", self)
        self._find_button.setToolTip(
            "Look for a console on this network and fill the address in.")
        self._find_button.clicked.connect(self.find)
        row.addWidget(self._find_button)

        row.addSpacing(8)
        self._dot = StatusDot(parent=self)
        row.addWidget(self._dot)
        self._state_label = QLabel("", self)
        font = QFont(self._state_label.font())
        font.setWeight(QFont.Weight.DemiBold)
        self._state_label.setFont(font)
        row.addWidget(self._state_label)

        row.addStretch(1)

        self._detail_label = QLabel("", self)
        self._detail_label.setObjectName("dim")
        self._detail_label.setWordWrap(True)
        self._detail_label.setVisible(False)
        column.addWidget(self._detail_label)

        self._scan_label = QLabel("", self)
        self._scan_label.setObjectName("scanHint")
        self._scan_label.setWordWrap(True)
        self._scan_label.setVisible(False)
        self._scan_label.setAccessibleName("Network search")
        column.addWidget(self._scan_label)

        self.scan_connect = None
        self.check_fetch = None
        self.scan_fetch = None
        self._scan_task = None
        self._scan_networks = ""

        self._console_host = ""
        self._console_facts = {}
        self._event = ""
        self._event_at = 0.0

        self._connection.changed.connect(self._refresh)
        self._theme.changed.connect(self._refresh)
        self._refresh()

    @property
    def connection(self):
        return self._connection

    def _address_typed(self, text):
        self._connection.set_host(text)

    def _check_or_disconnect(self):
        if self._connection.connection == "connected":
            return self.disconnect_console()
        return self.check()

    def disconnect_console(self):
        crashreport.note("disconnected from the console")
        self._connection.set_connection(
            "unknown", "Not connected. Press Find my PS3, or type an address "
                       "and press Check IP.")
        self._connection.set_scan("idle", "")
        self._address.setFocus(Qt.OtherFocusReason)
        self._address.selectAll()
        return True

    def check(self):
        host = self._address.text().strip()
        if not host:
            self._connection.set_connection(
                "unknown",
                "Type the console's IP address. It is on the PS3 under "
                "Settings, Network Settings, Settings and Connection Status "
                "List.")
            return None
        self._connection.set_host(host)
        crashreport.note("pressed Check")
        self._connection.set_connection("checking", f"Asking {host}.")

        def work(control):
            fetch = self.check_fetch
            if fetch is None:
                response = HttpProbe(host, timeout=CHECK_TIMEOUT).get("/")
                ok, body = response.ok, response.body
            else:
                body = fetch(host)
                ok = bool(body)
            if control.cancelled:
                return None
            return {"host": host, "ok": ok, "body": body or ""}

        task = self.services.submit(work)
        task.finished.connect(self._checked)
        task.failed.connect(self._check_failed)
        return task

    def _checked(self, result):
        if not result:
            return
        if result["host"] != self._connection.host:
            return
        host = result["host"]
        crashreport.note(f"check finished, reachable={bool(result['ok'])}")
        if result["ok"] and looks_like_webman(result["body"]):
            self._connection.set_connection(
                "connected", f"webMAN answered at {host}.")
            window = self.window()
            if hasattr(window, "sweep_status"):
                window.sweep_status()
        elif result["ok"]:
            self._connection.set_connection(
                "unreachable", NOT_WEBMAN.format(host=host))
        else:
            self._connection.set_connection(
                "unreachable", CANNOT_REACH.format(host=host))

    def _check_failed(self, message):
        crashreport.note("check failed")
        self._connection.set_connection(
            "unreachable",
            f"The check could not be completed: {message}")

    def _sync_console(self):
        host = self._connection.host if self._connection.connected else ""
        if host == self._console_host:
            return None
        self._console_host = host
        self._console_facts = {}
        self._paint_console()
        if not host:
            return None
        if not self.isVisible():
            self._console_host = ""
            return None
        read = self._read_console

        def work(control):
            if control.cancelled:
                return None
            return {"host": host, "facts": read(host) or {}}

        task = self.services.submit(work)
        task.finished.connect(self._console_read)
        return task

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_console()

    def _read_console(self, host):
        try:
            return consolestats.read_console(host)
        except Exception:                                   # noqa: BLE001
            return {}

    def _console_read(self, result):
        if not result or result.get("host") != self._console_host:
            return
        self._console_facts = result.get("facts") or {}
        self._paint_console()

    def _paint_console(self):
        firmware = consolestats.firmware_text(self._console_facts)
        free = consolestats.free_space_text(self._console_facts)

    def _scan_targets(self):
        interfaces = discovery.local_interfaces()
        addresses = discovery.choose_subnets(interfaces)
        hosts = discovery.scan_hosts(
            addresses, exclude=[item.address for item in interfaces])
        return addresses, hosts

    def find(self):
        if self._connection.scan == "scanning":
            return None
        crashreport.note("pressed Find")
        self._connection.set_scan("scanning", "Looking for a PS3.", [])
        settings = getattr(self.services, "settings", None)
        connect_timeout = _timeout(settings, SCAN_CONNECT_TIMEOUT_KEY,
                                   SCAN_CONNECT_TIMEOUT)
        fetch_timeout = _timeout(settings, SCAN_FETCH_TIMEOUT_KEY,
                                 SCAN_FETCH_TIMEOUT)

        def work(control):
            addresses, hosts = self._scan_targets()
            if isinstance(addresses, str):
                addresses = [addresses] if addresses else []
            addresses = list(addresses)
            self._scan_networks = _networks_label(addresses)
            if not hosts:
                return {"problem": (
                    "This PC's own network address could not be read, so "
                    "there is nowhere to search. Type the console's address "
                    "in instead.")}

            tally = {"answered": set(), "fetched": set(), "best": 0,
                     "best_host": ""}
            lock = threading.Lock()

            def fetch(host):
                response = HttpProbe(host, timeout=fetch_timeout).get("/")
                return response.body if response.ok else None

            real_connect = self.scan_connect or (
                lambda host: tcp_open(host, 80, connect_timeout))
            real_fetch = self.scan_fetch or fetch

            def counted_connect(host):
                opened = bool(real_connect(host))
                if opened:
                    with lock:
                        tally["answered"].add(host)
                return opened

            def counted_fetch(host):
                body = real_fetch(host)
                if not body:
                    return body
                score = webman_score(body)[0]
                with lock:
                    tally["fetched"].add(host)
                    if score > tally["best"]:
                        tally["best"], tally["best_host"] = score, host
                return body

            candidates = discovery.scan(
                hosts, counted_fetch,
                connect=counted_connect,
                connect_timeout=connect_timeout,
                on_progress=lambda done, total, found: control.progress(
                    (done, total, len(tally["answered"]))),
                should_stop=lambda: control.cancelled)
            return {"address": addresses[0] if addresses else "",
                    "addresses": addresses, "candidates": candidates,
                    "total": len(hosts), "tally": dict(tally),
                    "connect_timeout": connect_timeout}

        task = self.services.submit(work)
        task.progress.connect(self._scan_progress)
        task.finished.connect(self._scanned)
        task.failed.connect(self._scan_failed)
        self._scan_task = task
        return task

    def cancel_scan(self):
        task, self._scan_task = self._scan_task, None
        if task is not None:
            task.cancel()
        return task

    def _scan_progress(self, value):
        done, total = value[0], value[1]
        answered = value[2] if len(value) > 2 else 0
        networks = getattr(self, "_scan_networks", "")
        where = f" on {networks}" if networks else ""
        line = f"Looking for a PS3{where}: {done} of {total} addresses tried"
        line += (f", {answered} answered." if answered
                 else ", none has answered yet.")
        self._connection.set_scan("scanning", line)

    def _scanned(self, result):
        if not result:
            return
        if result.get("problem"):
            self._connection.set_scan("failed", result["problem"], [])
            return
        candidates = result["candidates"]
        crashreport.note(f"search finished, {len(candidates)} found")
        kind, message = discovery.describe_outcome(candidates)
        if kind == "none":
            message = f"{message} {self._scan_summary(result)}".strip()
        self._connection.set_scan(
            "none" if kind == "none" else "found", message, candidates)
        if kind == "one":
            self.set_address(candidates[0].address)
            self.check()
        elif kind == "several":
            self._choose(candidates)

    @staticmethod
    def _scan_summary(result):
        tally = result.get("tally") or {}
        addresses = result.get("addresses")
        if addresses is None:
            addresses = [result["address"]] if result.get("address") else []
        parts = []
        if len(addresses) == 1:
            parts.append(f"Searched {result.get('total', 0)} addresses on "
                         f"{_subnet_label(addresses[0])}, this PC being "
                         f"{addresses[0]}.")
        elif addresses:
            where = _listed(f"{_subnet_label(item)} (this PC {item})"
                            for item in addresses)
            parts.append(f"Searched {result.get('total', 0)} addresses on "
                         f"{where}.")
        answered = tally.get("answered", 0)
        answered = len(answered) if isinstance(answered, (set, list)) \
            else answered
        if not answered:
            parts.append(
                "Nothing answered on port 80 within "
                + _seconds(result.get("connect_timeout",
                                      SCAN_CONNECT_TIMEOUT))
                + ". If the console is on a different network from this PC, "
                  "or was too slow to answer, it would not be found.")
        else:
            fetched = tally.get("fetched", 0)
            fetched = len(fetched) if isinstance(fetched, (set, list)) \
                else fetched
            parts.append(f"{answered} answered on port 80 and {fetched} sent "
                         f"back a page.")
            best_host = tally.get("best_host")
            if best_host:
                parts.append(
                    f"The closest was {best_host}, which scored "
                    f"{tally.get('best', 0)} out of the "
                    f"{SIGNATURE_THRESHOLD} a webMAN page needs.")
        return " ".join(parts)

    def _scan_failed(self, message):
        crashreport.note("search failed")
        self._connection.set_scan(
            "failed", f"The search could not be completed: {message}", [])

    def _choose(self, candidates):
        dialog = CandidateDialog(candidates, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.chosen():
            self.set_address(dialog.chosen())
            self.check()

    def _refresh(self):
        self._paint_console_button()
        state = self._connection.connection
        word, token = CONNECTION_WORDS.get(state, ("Not checked", "text_dim"))
        colour = self._theme.colour(token)
        self._dot.set_colour(colour)
        self._dot.set_breathing(state == "connected")
        self._state_label.setText(word)
        self._state_label.setStyleSheet(f"color: {colour};")
        detail = self._connection.connection_detail
        self._detail_label.setText(detail)
        self._detail_label.setVisible(bool(detail))
        connected = state == "connected"
        scanning = self._connection.scan == "scanning"
        busy = state == "checking" or scanning
        self._check_button.setText(DISCONNECT_LABEL if connected
                                   else CHECK_LABEL)
        self._check_button.setProperty("primary", not connected)
        self._check_button.setProperty("danger", connected)
        self._check_button.setToolTip(
            DISCONNECT_HINT if connected else CHECK_HINT)
        self._check_button.setEnabled(connected or not busy)
        self._check_button.style().unpolish(self._check_button)
        self._check_button.style().polish(self._check_button)

        scan_detail = self._connection.scan_detail
        self._scan_label.setText(scan_detail)
        self._scan_label.setVisible(bool(scan_detail))
        self._scan_label.setStyleSheet(
            f"color: {self._theme.colour('text_dim')};")
        self._find_button.setEnabled(not scanning and not connected
                                     and state != "checking")

        if self._address.text().strip() != self._connection.host:
            blocked = self._address.blockSignals(True)
            self._address.setText(self._connection.host)
            self._address.blockSignals(blocked)

        self._sync_console()

    def state_text(self):
        return self._state_label.text()

    def detail_text(self):
        return self._detail_label.text()

    def visible_text(self):
        return " ".join(part for part in
                        (self._state_label.text(), self._detail_label.text())
                        if part)

    def scan_text(self):
        return self._scan_label.text()

    def set_address(self, host):
        self._address.setText(host)
        settings = getattr(self.services, "settings", None)
        if settings is not None and host:
            key = profiles.current_id(settings)
            if key and not profiles.for_host(settings, host):
                profiles.set_host(settings, key, host)
        self._paint_console_button()

    def _paint_console_button(self):
        settings = getattr(self.services, "settings", None)
        if settings is None:
            self._console_button.hide()
            return
        host = self._connection.host
        connected = self._connection.connection == "connected"
        known = profiles.all_profiles(settings)
        saved = profiles.named_id(settings, host) if host else ""
        self._console_button.setVisible(bool(connected or len(known) > 1))
        if saved:
            self._console_button.setText(known[saved]["name"])
            self._console_button.setMenu(self._console_menu)
            self._console_button.setToolTip(
                "Switch between your consoles, rename this one, or forget it.")
        else:
            self._console_button.setText("Save this console")
            self._console_button.setMenu(None)
            self._console_button.setToolTip(
                "Give this PS3 a name so it is remembered separately from "
                "any other.")

    def _console_pressed(self):
        settings = getattr(self.services, "settings", None)
        host = self._connection.host
        if settings is None or not host or profiles.named_id(settings, host):
            return
        name, taken = QInputDialog.getText(
            self, "Save this console", "What do you call this PS3?",
            text=profiles.DEFAULT_NAME)
        if not taken:
            return
        key = profiles.for_host(settings, host)
        if key:
            profiles.rename(settings, key, name)
            profiles.select(settings, key)
        else:
            profiles.add(settings, host=host, name=name)
        self._paint_console_button()

    def _fill_console_menu(self):
        settings = getattr(self.services, "settings", None)
        menu = self._console_menu
        menu.clear()
        if settings is None:
            return
        here = profiles.current_id(settings)
        for key, profile in profiles.all_profiles(settings).items():
            label = profile["name"]
            if profile["host"]:
                label = f"{label}  ({profile['host']})"
            action = QAction(label, menu)
            action.setCheckable(True)
            action.setChecked(key == here)
            action.triggered.connect(
                lambda _checked=False, chosen=key: self._switch_console(chosen))
            menu.addAction(action)
        menu.addSeparator()
        rename = QAction("Rename this console...", menu)
        rename.triggered.connect(self._rename_console)
        menu.addAction(rename)
        another = QAction("Add another console...", menu)
        another.triggered.connect(self._add_console)
        menu.addAction(another)
        forget = QAction("Forget this console", menu)
        forget.triggered.connect(self._forget_console)
        menu.addAction(forget)

    def _forget_console(self):
        settings = getattr(self.services, "settings", None)
        if settings is None:
            return
        key = profiles.current_id(settings)
        current = profiles.all_profiles(settings).get(key)
        if not current:
            return
        answer = QMessageBox.question(
            self, "Forget this console",
            f"Forget {current['name']}?\n\nIts saved address and the list "
            f"of games this program last found on it are removed from this "
            f"computer. Nothing on the console itself is changed.",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
        if answer != QMessageBox.Yes:
            return
        profiles.forget(settings, key)
        host = str(settings.get(profiles.HOST_KEY) or "")
        self._connection.set_host(host)
        self._address.setText(host)
        self._paint_console_button()

    def _switch_console(self, key):
        settings = getattr(self.services, "settings", None)
        if settings is None:
            return
        host = profiles.select(settings, key)
        self._connection.set_host(host)
        self._address.setText(host)
        self._paint_console_button()

    def _rename_console(self):
        settings = getattr(self.services, "settings", None)
        if settings is None:
            return
        key = profiles.ensure(settings, host=self._connection.host)
        current = profiles.all_profiles(settings).get(key, {})
        name, taken = QInputDialog.getText(
            self, "Name this console", "What do you call this PS3?",
            text=current.get("name", ""))
        if taken:
            profiles.rename(settings, key, name)
            self._paint_console_button()

    def _add_console(self):
        settings = getattr(self.services, "settings", None)
        if settings is None:
            return
        name, taken = QInputDialog.getText(
            self, "Add a console", "What do you call it?")
        if not taken:
            return
        profiles.add(settings, host="", name=name)
        self._connection.set_host("")
        self._address.setText("")
        self._paint_console_button()


class PageHost(QWidget):
    transition_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("pageHost")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.animations_enabled = True
        self._current = None
        self._outgoing = None
        self._group = None

    @property
    def current(self):
        return self._current

    @property
    def animating(self):
        return self._group is not None

    def set_page(self, widget, forward=True):
        if self._group is not None:
            return False
        if widget is self._current:
            return True

        previous = self._current
        self._current = widget
        widget.setParent(self)
        widget.setGeometry(self.rect())
        widget.show()
        widget.raise_()

        if (previous is None or not self.animations_enabled
                or not self.isVisible()):
            if previous is not None:
                previous.hide()
            return True

        self._outgoing = previous
        distance = self.width() or widget.width()
        offset = distance if forward else -distance

        fade = QGraphicsOpacityEffect(widget)
        fade.setOpacity(0.0)
        widget.setGraphicsEffect(fade)
        widget.move(offset, 0)

        group = QParallelAnimationGroup(self)
        for animation in (
                self._slide(widget, QPoint(offset, 0), QPoint(0, 0)),
                self._slide(previous, QPoint(0, 0), QPoint(-offset, 0)),
                self._fade(fade, 0.0, 1.0)):
            group.addAnimation(animation)
        group.finished.connect(self._settle)
        self._group = group
        group.start()
        return True

    def _slide(self, widget, start, end):
        animation = QPropertyAnimation(widget, b"pos", self)
        animation.setDuration(TRANSITION_MS)
        animation.setStartValue(start)
        animation.setEndValue(end)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        return animation

    def _fade(self, effect, start, end):
        animation = QPropertyAnimation(effect, b"opacity", self)
        animation.setDuration(TRANSITION_MS)
        animation.setStartValue(start)
        animation.setEndValue(end)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        return animation

    def _settle(self):
        self._group = None
        if self._outgoing is not None:
            self._outgoing.hide()
            self._outgoing.move(0, 0)
            self._outgoing = None
        if self._current is not None:
            self._current.setGraphicsEffect(None)
            self._current.setGeometry(self.rect())
        self.transition_finished.emit()

    def finish_now(self):
        if self._group is not None:
            self._group.stop()
            self._settle()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._group is None and self._current is not None:
            self._current.setGeometry(self.rect())


class MainWindow(QMainWindow):
    NOTICE_MS = 7000

    def __init__(self, services, problems=(), parent=None):
        super().__init__(parent)
        self.services = services
        self.settings = services.settings
        self.theme = services.theme
        self.connection = services.connection

        self._screen_classes = list(registry.screens())

        self._screens = {}
        self._current_key = HOME_KEY
        self._busy = False
        self._status = ""
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self._restore_status)

        self.setWindowTitle(FULL_NAME)
        self.setMinimumSize(1024, 720)
        self.resize(self._default_size())

        central = QWidget(self)
        self.setCentralWidget(central)
        column = QVBoxLayout(central)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        column.addWidget(self._build_chrome())
        self.connection_bar = ConnectionBar(services, self)
        column.addWidget(self.connection_bar)

        self.update_banner = UpdateBanner(services, self)
        column.addWidget(self.update_banner)

        self.pages = PageHost(self)
        column.addWidget(self.pages, 1)

        self.status_bar = self._build_status_bar()
        column.addWidget(self.status_bar)

        self.launcher = Launcher(self.theme, self)
        self.launcher.open_screen.connect(self.open_screen)
        self.launcher.rebuild(self._screen_classes)
        self.pages.set_page(self.launcher)

        self.theme.changed.connect(self._apply_theme)
        self._apply_theme()
        self._restore_geometry()
        self._update_chrome()

        if problems:
            self.notice(" ".join(problems), "error")

    def _default_size(self):
        width, height = 1280, 1050
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            room = screen.availableGeometry()
            width = min(width, max(self.minimumWidth(), room.width() - 80))
            height = min(height, max(self.minimumHeight(), room.height() - 80))
        return QSize(width, height)

    def _build_chrome(self):
        bar = QWidget(self)
        bar.setObjectName("chrome")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(bar)
        row.setContentsMargins(20, 10, 20, 10)
        row.setSpacing(14)

        row.addWidget(self._build_brand(bar))

        self._chrome_rule = self._build_rule(bar)
        row.addWidget(self._chrome_rule)

        self.back_button = QPushButton("Back to tools", bar)
        self.back_button.setObjectName("backButton")
        self.back_button.setShortcut(Qt.Key.Key_Escape)
        self.back_button.setToolTip("Return to the list of tools. Escape.")
        self.back_button.setIconSize(QSize(14, 14))
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.clicked.connect(self.go_home)
        row.addWidget(self.back_button)

        self.screen_title = QLabel("", bar)
        self.screen_title.setObjectName("screenTitle")
        row.addWidget(self.screen_title)

        row.addStretch(1)

        self.theme_button = QPushButton(bar)
        self.theme_button.setObjectName("themeButton")
        self.theme_button.setProperty("flat", True)
        self.theme_button.setToolTip("Light, dark, or whichever the desktop "
                                     "is using.")
        self.theme_button.setAccessibleName("Theme")
        self.theme_menu = self._build_theme_menu(bar)
        self.theme_button.setMenu(self.theme_menu)
        row.addWidget(self.theme_button)
        return bar

    def _build_brand(self, parent):
        brand = QWidget(parent)
        row = QHBoxLayout(brand)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(5)
        self.brand_logo = None
        self.vendor_link = LinkLabel(VENDOR, PROJECT_URL, brand)
        path = brand_logo_path()
        if path:
            logo = BrandLogo(path, PROJECT_URL, BRAND_LOGO_HEIGHT, brand)
            if logo.usable:
                logo.apply_theme(self.theme.dark)
                row.addWidget(logo)
                self.brand_logo = logo
                self.vendor_link.hide()
                return brand
            logo.deleteLater()
        title = QLabel(APP_NAME, brand)
        title.setObjectName("appTitle")
        row.addWidget(title)
        byline = QLabel("by", brand)
        byline.setObjectName("dim")
        row.addWidget(byline)
        row.addWidget(self.vendor_link)
        return brand

    def _build_rule(self, parent):
        rule = QFrame(parent)
        rule.setObjectName("chromeRule")
        rule.setFrameShape(QFrame.Shape.NoFrame)
        rule.setFixedWidth(1)
        rule.setVisible(False)
        return rule

    def _build_theme_menu(self, parent):
        menu = QMenu(parent)
        group = QActionGroup(menu)
        group.setExclusive(True)
        self._theme_actions = {}
        for mode, label in (("system", "Follow the desktop"),
                            ("light", "Light"),
                            ("dark", "Dark")):
            action = QAction(label, menu)
            action.setCheckable(True)
            action.setChecked(self.theme.mode == mode)
            action.triggered.connect(
                lambda _checked=False, chosen=mode: self._choose_theme(chosen))
            group.addAction(action)
            menu.addAction(action)
            self._theme_actions[mode] = action
        return menu

    def _choose_theme(self, mode):
        crashreport.note(f"chose the {mode} theme")
        self.theme.set_mode(mode)
        self.settings["theme_mode"] = mode
        for key, action in self._theme_actions.items():
            action.setChecked(key == mode)
        self._apply_theme()

    SWEEP_MS = 900

    def sweep_status(self):
        holder = getattr(self, "status_bar", None)
        sweep = getattr(self, "_status_sweep", None)
        if holder is None or sweep is None:
            return
        sweep.stop()
        sweep.start()

    def _build_status_bar(self):
        holder = QWidget(self)
        holder.setObjectName("statusBar")
        holder.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        self._sweep_position = 0.0
        self._status_sweep = QVariantAnimation(holder)
        self._status_sweep.setDuration(self.SWEEP_MS)
        self._status_sweep.setStartValue(0.0)
        self._status_sweep.setEndValue(1.0)
        self._status_sweep.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._status_sweep.setLoopCount(1)
        self._status_sweep.valueChanged.connect(self._on_sweep)
        self._status_sweep.finished.connect(lambda: self._on_sweep(0.0))

        self.busy_bar = QProgressBar(holder)
        self.busy_bar.setRange(0, 0)
        self.busy_bar.setTextVisible(False)
        self.busy_bar.setVisible(False)
        column.addWidget(self.busy_bar)

        row = QWidget(holder)
        line = QHBoxLayout(row)
        line.setContentsMargins(24, 8, 24, 8)
        line.setSpacing(12)
        self.status_label = QLabel("", row)
        self.status_label.setObjectName("statusHint")
        line.addWidget(self.status_label, 1)
        version = QLabel(f"Version {VERSION}", row)
        version.setObjectName("dim")
        line.addWidget(version)
        column.addWidget(row)
        return holder

    def _apply_theme(self):
        application = QGuiApplication.instance()
        if application is not None and hasattr(application, "setStyleSheet"):
            application.setPalette(qt_palette(self.theme))
            application.setStyleSheet(stylesheet(self.theme))
        self._style_menu()
        self._paint_theme_button()
        if getattr(self, "brand_logo", None) is not None:
            self.brand_logo.apply_theme(self.theme.dark)
        self.back_button.setIcon(back_arrow_icon(
            self.theme.colour("text"), self.theme.colour("text_dim")))
        self._paint_status()
        self.update()

    def _on_sweep(self, value):
        self._sweep_position = float(value or 0.0)
        holder = getattr(self, "status_bar", None)
        if holder is not None:
            holder.update()

    THEME_SPIN_MS = 260

    def _paint_theme_button(self):
        button = getattr(self, "theme_button", None)
        if button is None:
            return
        button.setIcon(icons.icon("theme", self.theme.colour("text"),
                                  size=18))
        button.setIconSize(QSize(18, 18))
        self._spin_theme_button(button)

    def _spin_theme_button(self, button):
        spin = getattr(self, "_theme_spin", None)
        if spin is None:
            spin = QVariantAnimation(button)
            spin.setDuration(self.THEME_SPIN_MS)
            spin.setLoopCount(1)
            spin.setEasingCurve(QEasingCurve.Type.InOutCubic)
            spin.setKeyValueAt(0.0, 18.0)
            spin.setKeyValueAt(0.5, 12.0)
            spin.setKeyValueAt(1.0, 18.0)
            spin.valueChanged.connect(
                lambda value: button.setIconSize(
                    QSize(int(value), int(value))))
            self._theme_spin = spin
        spin.stop()
        spin.start()

    def offer_to_find_console(self):
        if self.connection.host:
            return None
        dialog = FirstRunDialog(self.connection_bar, self.theme, self)
        self._blur(True)
        dialog.finished.connect(lambda _result: self._blur(False))
        dialog.show()
        self._centre_on_window(dialog)
        return dialog

    def _centre_on_window(self, dialog):
        dialog.adjustSize()
        centre = self.geometry().center()
        dialog.move(centre.x() - dialog.width() // 2,
                    centre.y() - dialog.height() // 2)

    def _blur(self, on):
        target = self.centralWidget()
        if target is None:
            return
        try:
            if on:
                effect = QGraphicsBlurEffect(target)
                effect.setBlurRadius(9)
                target.setGraphicsEffect(effect)
            else:
                target.setGraphicsEffect(None)
        except Exception:                                   # noqa: BLE001
            pass

    def _style_menu(self):
        menu = getattr(self, "theme_menu", None)
        if menu is None:
            return
        menu.setPalette(menu_palette(self.theme))
        menu.setStyleSheet(stylesheet(self.theme))

    def screen_for(self, key):
        if key in self._screens:
            return self._screens[key]
        screen_class = next(
            (item for item in self._screen_classes if item.key == key), None)
        if screen_class is None:
            screen_class = registry.screen_for(key)
        if screen_class is None:
            return None
        screen = screen_class(self.services, self)
        screen.busy_changed.connect(self._on_busy)
        screen.status_message.connect(self.set_status)
        screen.request_home.connect(self.go_home)
        if hasattr(screen, "request_tool"):
            screen.request_tool.connect(self._open_tool)
        if hasattr(screen, "event_noted"):
            screen.event_noted.connect(self.note_event)
        screen.hide()
        self._screens[key] = screen
        return screen

    def _open_tool(self, key, subject=""):
        target = self.screen_for(key)
        if target is None:
            crashreport.note(f"asked for the missing tool {key}")
            return False
        preselect = getattr(target, "preselect", None)
        if subject and callable(preselect):
            try:
                preselect(subject)
            except Exception:
                pass
        return self.open_screen(key)

    @property
    def screen_classes(self):
        return list(self._screen_classes)

    @property
    def current_key(self):
        return self._current_key

    @property
    def current_screen(self):
        return self._screens.get(self._current_key)

    def open_screen(self, key):
        if key == self._current_key:
            return True
        screen = self.screen_for(key)
        if screen is None:
            self.notice(f"There is no tool called {key}.", "error")
            return False
        if not self._leave_current():
            return False
        if not self.pages.set_page(screen, forward=True):
            return False
        self._current_key = key
        crashreport.note(f"opened {key}")
        self.set_status("")
        self._update_chrome()
        screen.on_enter()
        return True

    def go_home(self):
        if self._current_key == HOME_KEY:
            return True
        if not self._leave_current():
            return False
        if not self.pages.set_page(self.launcher, forward=False):
            return False
        self._current_key = HOME_KEY
        crashreport.note("went back to the launcher")
        self.set_status("")
        self._update_chrome()
        self.launcher.rebuild(self._screen_classes)
        return True

    def _leave_current(self):
        screen = self.current_screen
        if screen is None:
            return True
        if self._busy:
            self.notice(
                f"{screen.title} is still working. Wait for it to finish, or "
                f"stop it, before going anywhere else.", "warn")
            return False
        if not screen.can_leave():
            self.notice(f"{screen.title}: {_leave_reason(screen)}", "warn")
            return False
        screen.on_leave()
        return True

    def _update_chrome(self):
        home = self._current_key == HOME_KEY
        self.back_button.setEnabled(not home and not self._busy)
        self.back_button.setVisible(not home)
        self._chrome_rule.setVisible(not home)
        screen = self.current_screen
        self.screen_title.setText("" if screen is None else screen.title)
        self.setWindowTitle(FULL_NAME if screen is None
                            else f"{screen.title} - {FULL_NAME}")

    def _on_busy(self, busy):
        sender = self.sender()
        if sender is not None and sender is not self.current_screen:
            return
        self._busy = bool(busy)
        self.busy_bar.setVisible(self._busy)
        self._update_chrome()

    def set_status(self, message):
        self._status = message or ""
        self._notice_timer.stop()
        self._paint_status()

    def note_event(self, text):
        launcher = getattr(self, "launcher", None)
        strip = getattr(launcher, "stats", None) if launcher else None
        if strip is not None:
            strip.note_event(text)
        if text:
            self.sweep_status()

    def notice(self, message, token="warn"):
        self._notice_timer.stop()
        self.status_label.setText(message)
        self.status_label.setStyleSheet(f"color: {self.theme.colour(token)};")
        self._notice_timer.start(self.NOTICE_MS)

    def status_text(self):
        return self.status_label.text()

    def _restore_status(self):
        self._paint_status()

    def _paint_status(self):
        self.status_label.setText(self._status)
        self.status_label.setStyleSheet(
            f"color: {self.theme.colour('text_dim')};")

    def _restore_geometry(self):
        stored = self.settings.get("geometry")
        if not stored:
            return
        try:
            data = QByteArray(base64.b64decode(stored))
        except (ValueError, TypeError):
            return
        self.restoreGeometry(data)

    def store_settings(self):
        self.settings["host"] = self.connection.host
        self.settings["theme_mode"] = self.theme.mode
        self.settings["geometry"] = base64.b64encode(
            bytes(self.saveGeometry())).decode("ascii")
        return save_settings(self.settings)

    def closeEvent(self, event):
        screen = self.current_screen
        if screen is not None and not screen.can_leave():
            self.notice(f"{screen.title}: {_leave_reason(screen)} The window "
                        f"will close when it is safe.", "warn")
            event.ignore()
            return
        crashreport.note("closed the window")
        self.pages.finish_now()
        self.connection_bar.cancel_scan()
        if screen is not None:
            screen.on_leave()
        self._drain_workers()
        self.store_settings()
        super().closeEvent(event)

    def start_launch(self):
        host = self.connection.host if self.connection else ""
        dialog = None
        if host:
            self.connection_bar.check()
        else:
            dialog = self.offer_to_find_console()
        if dialog is not None:
            dialog.finished.connect(
                lambda _result: self.update_banner.reassert())
        self.update_banner.start_check(force=True,
                                       whatever_the_setting=True)
        return dialog

    def _drain_workers(self):
        try:
            if self.services.wait(SHUTDOWN_WAIT_MS):
                return
            still = ", ".join(self.services.running()) or "unnamed work"
            crashreport.note(f"closed with work still running: {still}")
        except Exception:                                   # noqa: BLE001
            pass


def _leave_reason(screen):
    try:
        return str(screen.leave_blocked_reason())
    except Exception:
        return ("It is part way through something that must not be "
                "interrupted.")


def _icon():
    for extension in ("ico", "png"):
        for base in (config.bundle_dir(), config.app_dir()):
            candidate = os.path.join(base, f"icon.{extension}")
            if os.path.isfile(candidate):
                return QIcon(candidate)
    return QIcon()


def _windows_taskbar_identity():
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            f"{VENDOR}.{APP_NAME}")
    except Exception:
        pass


def build(application, settings=None):
    settings = load_settings() if settings is None else settings
    crashreport.configure(settings)
    theme = AppTheme(settings.get("theme_mode", "system"))
    connection = ConnectionState(settings.get("host", ""))
    services = Services(connection, theme, settings)

    hints = QGuiApplication.styleHints()
    changed = getattr(hints, "colorSchemeChanged", None)
    if changed is not None:
        changed.connect(lambda _scheme: theme.refresh_from_system())

    problems = load_screen_modules()
    window = MainWindow(services, problems)
    application.setPalette(qt_palette(theme))
    application.setStyleSheet(stylesheet(theme))
    return window


SHUTDOWN_GRACE = 2.0


def lingering_threads():
    here = threading.current_thread()
    return [thread for thread in threading.enumerate()
            if thread is not here and thread.is_alive()
            and not thread.daemon]


def finish(code, wait=SHUTDOWN_GRACE, exit_now=None):
    deadline = time.monotonic() + max(0.0, wait)
    while lingering_threads() and time.monotonic() < deadline:
        time.sleep(0.05)
    left = lingering_threads()
    if not left:
        return code
    crashreport.note("still running at exit: " + ", ".join(
        sorted(thread.name for thread in left)))
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:                                   # noqa: BLE001
            pass
    (exit_now or os._exit)(code)
    return code


def main(argv=None):
    from PySide6.QtWidgets import QApplication

    _windows_taskbar_identity()
    application = QApplication(list(argv if argv is not None else sys.argv))
    application.setApplicationName(APP_NAME)
    application.setApplicationDisplayName(FULL_NAME)
    application.setOrganizationName(VENDOR)
    application.setApplicationVersion(VERSION)
    application.setWindowIcon(_icon())

    window = build(application)
    window.show()
    QTimer.singleShot(0, window.start_launch)
    return finish(application.exec())
