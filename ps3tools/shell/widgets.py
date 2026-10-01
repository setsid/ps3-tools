from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QPoint,
                            QPropertyAnimation, QRect, QSize, Property, Qt,
                            Signal)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import (QAbstractButton, QFrame, QHBoxLayout, QLabel,
                               QLayout, QSizePolicy, QToolButton, QVBoxLayout,
                               QWidget)

from . import icons


PRIMARY = "primary"
DANGER = "danger"
NEUTRAL = ""


def set_role(button, role=NEUTRAL):
    button.setProperty(PRIMARY, role == PRIMARY)
    button.setProperty(DANGER, role == DANGER)
    style = button.style()
    if style is not None:
        style.unpolish(button)
        style.polish(button)
    return button


PROGRESS_LINES = 4


def fit_progress_label(label, lines=PROGRESS_LINES):
    metrics = QFontMetrics(label.font())
    label.setWordWrap(True)
    label.setMinimumHeight(metrics.lineSpacing() * lines)
    label.setSizePolicy(QSizePolicy.Policy.Preferred,
                        QSizePolicy.Policy.MinimumExpanding)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft
                       | Qt.AlignmentFlag.AlignTop)
    return label


def mix(first, second, amount):
    one, two = QColor(first), QColor(second)
    return QColor(
        round(one.red() + (two.red() - one.red()) * amount),
        round(one.green() + (two.green() - one.green()) * amount),
        round(one.blue() + (two.blue() - one.blue()) * amount),
    ).name()


PILL_SIDES = 9
PILL_ENDS = 3
PILL_MINIMUM_HEIGHT = 18

PILL_HOVER_MS = 140
PILL_HOVER_EDGE = 0.45
PILL_HOVER_FILL = 0.10


def pill_colours(theme, token="accent", hover=0.0):
    colour = theme.colour
    return (mix(colour("surface_alt"), colour(token),
                PILL_HOVER_FILL * hover),
            colour(token),
            mix(colour("border"), colour(token),
                0.55 + PILL_HOVER_EDGE * hover))


def pill_font(base):
    font = QFont(base)
    font.setPointSizeF(max(7.0, base.pointSizeF() - 1.0))
    font.setWeight(QFont.Weight.DemiBold)
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.6)
    return font


def pill_size(base, text):
    metrics = QFontMetrics(pill_font(base))
    return QSize(metrics.horizontalAdvance(text) + 2 * PILL_SIDES,
                 max(PILL_MINIMUM_HEIGHT, metrics.height() + 2 * PILL_ENDS))


def pill_rule(theme, font, height, hover=0.0):
    fill, ink, edge = pill_colours(theme, hover=hover)
    return (f"background: {fill}; color: {ink}; border: 1px solid {edge};"
            f" border-radius: {height // 2}px;"
            f" font-size: {font.pointSizeF():g}pt; font-weight: 600;")


def draw_pill(painter, rect, text, base, theme, hover=0.0):
    fill, ink, edge = pill_colours(theme, hover=hover)
    radius = rect.height() / 2.0
    painter.setPen(QColor(edge))
    painter.setBrush(QColor(fill))
    painter.drawRoundedRect(rect.adjusted(0, 0, -1, -1), radius, radius)
    painter.setPen(QColor(ink))
    painter.setFont(pill_font(base))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


def wrapped_lines(metrics, text, width, limit):
    words = (text or "").split()
    if not words:
        return []
    lines = [words[0]]
    for word in words[1:]:
        candidate = lines[-1] + " " + word
        if metrics.horizontalAdvance(candidate) <= width:
            lines[-1] = candidate
        elif len(lines) < limit:
            lines.append(word)
        else:
            lines[-1] = candidate
    return [line if metrics.horizontalAdvance(line) <= width
            else metrics.elidedText(line, Qt.TextElideMode.ElideRight, width)
            for line in lines]


def all_of_it(text, lines):
    return " ".join(lines) == " ".join((text or "").split())


class PillBadge(QLabel):
    hover_changed = Signal()

    def __init__(self, text, theme, parent=None):
        super().__init__(text, parent)
        self._theme = theme
        self._hover = 0.0
        base = parent.font() if parent is not None else self.font()
        self.setObjectName("pillBadge")
        self.setFont(pill_font(base))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedSize(pill_size(base, text))
        self._hover_animation = QPropertyAnimation(self, b"hover", self)
        self._hover_animation.setDuration(PILL_HOVER_MS)
        self._hover_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._paint()
        theme.changed.connect(self._paint)

    @property
    def hover_animation(self):
        return self._hover_animation

    def get_hover(self):
        return self._hover

    def set_hover(self, value):
        self._hover = float(value)
        self._paint()
        self.hover_changed.emit()

    hover = Property(float, get_hover, set_hover)

    def enterEvent(self, event):
        self._hover_to(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_to(0.0)
        super().leaveEvent(event)

    def _hover_to(self, value):
        self._hover_animation.stop()
        self._hover_animation.setStartValue(self._hover)
        self._hover_animation.setEndValue(value)
        self._hover_animation.start()

    def _paint(self):
        self.setStyleSheet("QLabel { " + pill_rule(self._theme, self.font(),
                                                   self.height(),
                                                   self._hover) + " }")


class FlowLayout(QLayout):
    def __init__(self, parent=None, margin=0, spacing=14):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout(rect, apply=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(),
                            margins.top() + margins.bottom())

    def _layout(self, rect, apply):
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(),
                             -margins.right(), -margins.bottom())
        x, y, line_height = area.x(), area.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > area.right() and line_height > 0:
                x = area.x()
                y = y + line_height + self._spacing
                next_x = x + hint.width() + self._spacing
                line_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + margins.bottom()


class FlowHost(QWidget):
    def __init__(self, spacing=16, parent=None):
        super().__init__(parent)
        self.flow = FlowLayout(self, 0, spacing)

    def sync_height(self):
        height = self.flow.heightForWidth(max(self.width(), 1))
        if height != self.minimumHeight() or height != self.maximumHeight():
            self.setMinimumHeight(height)
            self.setMaximumHeight(height)
            self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync_height()


DOT_BREATH_MS = 2500
DOT_BREATH_DIM = 0.65
DOT_BREATH_FULL = 1.0


class StatusDot(QWidget):
    def __init__(self, colour="#888888", diameter=10, parent=None):
        super().__init__(parent)
        self._colour = colour
        self._diameter = diameter
        self._breath = DOT_BREATH_FULL
        self.setFixedSize(diameter + 8, diameter + 8)
        self._breathing = QPropertyAnimation(self, b"breath", self)
        self._breathing.setDuration(DOT_BREATH_MS)
        self._breathing.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._breathing.setStartValue(DOT_BREATH_DIM)
        self._breathing.setKeyValueAt(0.5, DOT_BREATH_FULL)
        self._breathing.setEndValue(DOT_BREATH_DIM)
        self._breathing.setLoopCount(-1)

    @property
    def breathing(self):
        return self._breathing

    def is_breathing(self):
        return self._breathing.state() == QAbstractAnimation.State.Running

    def set_breathing(self, on):
        if bool(on) == self.is_breathing():
            return
        if on:
            self._breathing.start()
        else:
            self._breathing.stop()
            self.set_breath(DOT_BREATH_FULL)

    def get_breath(self):
        return self._breath

    def set_breath(self, value):
        self._breath = float(value)
        self.update()

    breath = Property(float, get_breath, set_breath)

    def set_colour(self, colour):
        if colour != self._colour:
            self._colour = colour
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(self._breath)
        painter.setPen(Qt.PenStyle.NoPen)
        centre = self.rect().center()
        halo = QColor(self._colour)
        halo.setAlpha(60)
        painter.setBrush(halo)
        radius = (self._diameter + 6) / 2
        painter.drawEllipse(centre, radius, radius)
        painter.setBrush(QColor(self._colour))
        radius = self._diameter / 2
        painter.drawEllipse(centre, radius, radius)
        painter.end()


class ToolCard(QAbstractButton):
    CARD_WIDTH = 344
    CARD_HEIGHT = 176
    PADDING = 20
    BADGE = 48
    ACTION = "Open"

    LIFT_PIXELS = 2
    LIFT_MS = 140

    TITLE_POINTS = 2.0

    NOTE_SIDES = 9
    NOTE_ENDS = 5
    NOTE_RADIUS = 8

    NOTE_LINES = 3
    NOTE_GAP = 8

    TITLE_LINES = 2

    activated = Signal(str)

    def __init__(self, key, title, blurb, tile, theme, parent=None,
                 icon_name=None, badge="", note=""):
        super().__init__(parent)
        self.key = key
        self._blurb = blurb
        self._tile = tile
        self.badge = badge or ""
        self.note = note or ""
        self.icon_name = (icons.for_key(key, title) if icon_name is None
                          else icon_name)
        self._theme = theme
        self._lift = 0.0
        self.setText(title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(title)
        self.setAccessibleDescription(
            f"{blurb} {self.note}".strip() if self.note else blurb)
        self.setToolTip(f"{blurb}\n\n{self.note}" if self.note else blurb)
        self._animation = QPropertyAnimation(self, b"lift", self)
        self._animation.setDuration(self.LIFT_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.clicked.connect(lambda: self.activated.emit(self.key))
        theme.changed.connect(self.update)

    def sizeHint(self):
        return QSize(self.CARD_WIDTH, self.CARD_HEIGHT)

    def get_lift(self):
        return self._lift

    def set_lift(self, value):
        self._lift = value
        self.update()

    lift = Property(float, get_lift, set_lift)

    @property
    def lift_animation(self):
        return self._animation

    def enterEvent(self, event):
        self._animate_to(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._animate_to(0.0)
        super().leaveEvent(event)

    def _animate_to(self, value):
        self._animation.stop()
        self._animation.setStartValue(self._lift)
        self._animation.setEndValue(value)
        self._animation.start()

    def body_rect(self, width=None, height=None):
        rect = QRect(0, 0,
                     self.width() if width is None else width,
                     self.height() if height is None else height)
        return rect.adjusted(1, 2, -1, -3)

    def title_font(self):
        font = QFont(self.font())
        font.setPointSizeF(self.font().pointSizeF() + self.TITLE_POINTS)
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def title_box(self, width=None, body=None):
        body = self.body_rect(width) if body is None else body
        left = body.left() + self.PADDING + self.BADGE + 14
        right = body.right() - self.PADDING
        return QRect(left, body.top() + self.PADDING,
                     max(1, right - left), self.BADGE)

    def title_layout(self, width=None, body=None):
        font = self.title_font()
        lines = wrapped_lines(QFontMetrics(font), self.text(),
                              self.title_box(width, body).width(),
                              self.TITLE_LINES)
        return font, lines

    def title_lines(self, width=None):
        return self.title_layout(width)[1]

    def note_font(self):
        font = QFont(self.font())
        font.setPointSizeF(max(7.0, self.font().pointSizeF() - 1.0))
        return font

    def note_width(self, width=None, body=None):
        body = self.body_rect(width) if body is None else body
        return max(1, body.width() - 2 * self.PADDING - 2 * self.NOTE_SIDES)

    def note_lines(self, width=None, body=None):
        if not self.note:
            return []
        return wrapped_lines(QFontMetrics(self.note_font()), self.note,
                             self.note_width(width, body), self.NOTE_LINES)

    def note_height(self, width=None, body=None):
        lines = self.note_lines(width, body)
        if not lines:
            return 0
        return (QFontMetrics(self.note_font()).lineSpacing() * len(lines)
                + 2 * self.NOTE_ENDS + self.NOTE_GAP)

    def note_box(self, body=None, width=None):
        body = self.body_rect(width) if body is None else body
        action_height = max(QFontMetrics(self.font()).height(), 18)
        bottom = body.bottom() - self.PADDING - action_height - self.NOTE_GAP
        height = max(0, self.note_height(body=body) - self.NOTE_GAP)
        room = body.width() - 2 * self.PADDING
        metrics = QFontMetrics(self.note_font())
        wanted = max([metrics.horizontalAdvance(line)
                      for line in self.note_lines(body=body)] or [0])
        return QRect(body.left() + self.PADDING, bottom - height,
                     min(room, wanted + 2 * self.NOTE_SIDES), height)

    def paintEvent(self, event):
        colour = self._theme.colour
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        pressed = self.isDown()
        raised = self._lift if not pressed else 0.0
        body = QRect(self.rect())
        body.adjust(1, 2, -1, -3)
        if pressed:
            body.adjust(0, 1, 0, 1)

        rise = round(self.LIFT_PIXELS * raised)
        if rise:
            body.translate(0, -rise)

        if raised > 0.01:
            shadow = QColor(0, 0, 0)
            for step in range(1, 5):
                shadow.setAlpha(int(16 * raised / step))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(shadow)
                painter.drawRoundedRect(
                    body.adjusted(-step, -step + 2, step, step + 2), 14, 14)

        surface = colour("surface")
        if pressed:
            fill = mix(surface, colour("accent"), 0.14)
        else:
            fill = mix(surface, colour("accent"), 0.06 * raised)
        towards_accent = min(1.0, raised + (0.6 if pressed else 0.0))
        border = mix(colour("border"), colour("accent"), towards_accent)

        path = QPainterPath()
        path.addRoundedRect(body, 14, 14)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fill))
        painter.drawPath(path)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QColor(border))
        painter.drawPath(path)

        padding = self.PADDING
        badge = QRect(body.left() + padding, body.top() + padding,
                      self.BADGE, self.BADGE)
        lit = pressed or raised >= 0.5
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colour("accent") if lit
                                else colour("surface_alt")))
        painter.drawRoundedRect(badge, 14, 14)

        mark = QColor(colour("accent_text") if lit else colour("accent"))
        if self.icon_name:
            glyph = icons.pixmap(self.icon_name, mark.name(), 24,
                                 self.devicePixelRatioF())
            painter.drawPixmap(
                QRect(badge.center().x() - 11, badge.center().y() - 11,
                      24, 24), glyph)
        else:
            tile_font = QFont(self.font())
            tile_font.setPointSizeF(self.font().pointSizeF() + 1.5)
            tile_font.setBold(True)
            tile_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.8)
            painter.setFont(tile_font)
            painter.setPen(mark)
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, self._tile)

        drawn_font, lines = self.title_layout(body=body)
        painter.setFont(drawn_font)
        painter.setPen(QColor(colour("text")))
        title_box = self.title_box(body=body)
        metrics = QFontMetrics(drawn_font)
        step = metrics.lineSpacing()
        top = title_box.center().y() - (len(lines) * step) // 2
        for index, line in enumerate(lines):
            painter.drawText(
                QRect(title_box.left(), top + index * step,
                      title_box.width(), step),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                line)

        action_font = QFont(self.font())
        action_font.setWeight(QFont.Weight.DemiBold)
        action_metrics = QFontMetrics(action_font)
        action_height = max(action_metrics.height(), 18)
        action_top = body.bottom() - padding - action_height
        blurb_bottom = action_top - self.note_height(body=body)

        painter.setFont(self.font())
        painter.setPen(QColor(colour("text_dim")))
        blurb_box = QRect(body.left() + padding, badge.bottom() + 14,
                          body.width() - 2 * padding,
                          max(0, blurb_bottom - badge.bottom() - 14 - 8))
        painter.drawText(
            blurb_box,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
                | Qt.TextFlag.TextWordWrap),
            self._blurb)

        accent = QColor(colour("accent"))
        accent.setAlphaF(0.72 + 0.28 * min(1.0, raised + (1.0 if pressed
                                                          else 0.0)))
        nudge = round(4 * (raised if not pressed else 1.0))
        painter.setFont(action_font)
        painter.setPen(accent)
        action_box = QRect(body.left() + padding, action_top,
                           body.width() - 2 * padding, action_height)
        painter.drawText(
            action_box,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.ACTION)
        arrow = icons.pixmap("forward", accent.name(), 16,
                             self.devicePixelRatioF())
        painter.setOpacity(accent.alphaF())
        painter.drawPixmap(
            QRect(action_box.left() + action_metrics.horizontalAdvance(
                      self.ACTION) + 6 + nudge,
                  action_box.center().y() - 8, 16, 16), arrow)
        painter.setOpacity(1.0)

        if self.note:
            note_font = self.note_font()
            note_metrics = QFontMetrics(note_font)
            box = self.note_box(body)
            fill, ink, edge = pill_colours(self._theme, "warn", raised)
            painter.setPen(QColor(edge))
            painter.setBrush(QColor(fill))
            painter.drawRoundedRect(box.adjusted(0, 0, -1, -1),
                                    self.NOTE_RADIUS, self.NOTE_RADIUS)
            painter.setFont(note_font)
            painter.setPen(QColor(ink))
            step = note_metrics.lineSpacing()
            top = box.top() + self.NOTE_ENDS
            for index, line in enumerate(self.note_lines(body=body)):
                painter.drawText(
                    QRect(box.left() + self.NOTE_SIDES, top + index * step,
                          box.width() - 2 * self.NOTE_SIDES, step),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    line)

        if self.badge:
            size = pill_size(self.font(), self.badge)
            pill = QRect(body.right() - padding - size.width(),
                         action_box.center().y() - size.height() // 2,
                         size.width(), size.height())
            draw_pill(painter, pill, self.badge, self.font(), self._theme,
                      raised)

        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QColor(colour("accent")))
            painter.drawRoundedRect(body.adjusted(2, 2, -2, -2), 11, 11)
        painter.end()


class IconLabel(QWidget):
    def __init__(self, name, token, theme, size=16, parent=None):
        super().__init__(parent)
        self._name = name
        self._token = token
        self._theme = theme
        self._size = size
        self.setFixedSize(size, size + 2)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(
            QRect(0, 2, self._size, self._size),
            icons.pixmap(self._name, self._theme.colour(self._token),
                         self._size, self.devicePixelRatioF()))
        painter.end()


class Disclosure(QWidget):
    def __init__(self, summary="Details", parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self._header = QToolButton()
        self._header.setCheckable(True)
        self._header.setChecked(False)
        self._header.setAutoRaise(True)
        self._header.setArrowType(Qt.RightArrow)
        self._header.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self._header.setText(summary)
        self._header.setCursor(Qt.PointingHandCursor)
        self._header.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._header.toggled.connect(self._on_toggled)
        layout.addWidget(self._header)
        self._body = QLabel("")
        self._body.setWordWrap(True)
        self._body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._body.hide()
        layout.addWidget(self._body)
        self._summary = summary
        self.setVisible(False)

    def _on_toggled(self, open_now):
        self._header.setArrowType(Qt.DownArrow if open_now else Qt.RightArrow)
        self._body.setVisible(bool(open_now) and bool(self._body.text()))

    def setText(self, text):
        text = text or ""
        self._body.setText(text)
        self.setVisible(bool(text))
        self._body.setVisible(bool(text) and self._header.isChecked())

    def text(self):
        return self._body.text()

    def set_summary(self, summary):
        self._summary = summary or "Details"
        self._header.setText(self._summary)

    def summary(self):
        return self._summary

    def is_open(self):
        return self._header.isChecked()

    def set_open(self, open_now):
        self._header.setChecked(bool(open_now))

    @property
    def header(self):
        return self._header


class ComingSoonCard(QFrame):
    CARD_WIDTH = ToolCard.CARD_WIDTH
    CARD_HEIGHT = ToolCard.CARD_HEIGHT
    PADDING = ToolCard.PADDING

    STATUS = "Under development"

    def __init__(self, key, title, blurb, link_text, url, theme,
                 parent=None, badge=""):
        super().__init__(parent)
        self.key = key
        self.url = url
        self.badge = badge or ""
        self._theme = theme
        self.setObjectName("comingsoon")
        self.resize(self.CARD_WIDTH, self.CARD_HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName(f"{title}, under development")
        self.setAccessibleDescription(blurb)

        box = QVBoxLayout(self)
        box.setContentsMargins(self.PADDING, self.PADDING,
                               self.PADDING, self.PADDING)
        box.setSpacing(8)

        self._status = None
        self._pill = None
        if not self.badge:
            self._status = QLabel(self.STATUS)
            status_font = QFont(self.font())
            status_font.setWeight(QFont.Weight.DemiBold)
            status_font.setLetterSpacing(
                QFont.SpacingType.AbsoluteSpacing, 0.8)
            status_font.setPointSizeF(max(7.0,
                                          self.font().pointSizeF() - 0.5))
            self._status.setFont(status_font)
            box.addWidget(self._status)

        self._title = QLabel(title)
        self._title.setFont(self.title_font())
        self._title.setWordWrap(True)
        box.addWidget(self._title)

        self._blurb = QLabel(blurb)
        self._blurb.setWordWrap(True)
        box.addWidget(self._blurb)
        box.addStretch(1)

        self._link = QLabel(f'<a href="{url}">{link_text}</a>')
        self._link.setOpenExternalLinks(True)
        self._link.setToolTip(f"Open {url} in your browser.")
        last = QHBoxLayout()
        last.setContentsMargins(0, 0, 0, 0)
        last.setSpacing(8)
        last.addWidget(self._link, 1, Qt.AlignmentFlag.AlignVCenter)
        if self.badge:
            self._pill = PillBadge(self.badge, theme, self)
            self._pill.hover_changed.connect(self._paint)
            last.addWidget(self._pill, 0, Qt.AlignmentFlag.AlignVCenter)
        box.addLayout(last)

        self._paint()
        theme.changed.connect(self._paint)

    def sizeHint(self):
        return QSize(self.CARD_WIDTH, self.CARD_HEIGHT)

    def title_font(self):
        font = QFont(self.font())
        font.setPointSizeF(self.font().pointSizeF() + ToolCard.TITLE_POINTS)
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def text(self):
        return self._title.text()

    def _pill_rule(self):
        if self._pill is None:
            return ""
        return ("QFrame#comingsoon QLabel#pillBadge { "
                + pill_rule(self._theme, self._pill.font(),
                            self._pill.height(), self._pill.hover) + " }")

    def _paint(self):
        colour = self._theme.colour
        self.setStyleSheet(
            f"QFrame#comingsoon {{ background: {colour('bg')};"
            f" border: 1px dashed {colour('border')};"
            f" border-radius: 14px; }}"
            f"QFrame#comingsoon QLabel {{ background: transparent;"
            f" border: none; }}"
            + self._pill_rule())
        if self._pill is not None:
            self._pill._paint()
        if self._status is not None:
            self._status.setStyleSheet(f"color: {colour('text_dim')};")
        title = self.title_font()
        self._title.setStyleSheet(
            f"color: {colour('text')};"
            f" font-size: {title.pointSizeF():g}pt; font-weight: 600;")
        self._blurb.setStyleSheet(f"color: {colour('text_dim')};")
        self._link.setStyleSheet(f"color: {colour('accent')};")
