from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from . import registry
from .consolestats import ConsoleStats
from .widgets import ComingSoonCard, IconLabel, ToolCard

SUPPORT_ADDRESS = "setsid.research@proton.me"

ADDRESS_HINT = (
    "The console shows its own address under Settings, Network Settings, "
    "Settings and Connection Status List.")

SUPPORT_HINT = "Something wrong? Write to " + SUPPORT_ADDRESS + "."

DISCORD_URL = "https://discord.gg/PDrSPNgeNj"

DISCORD_HINT = "Questions and reports in the Discord."


def _wording(screen_class):
    return (screen_class.key, screen_class.title, screen_class.blurb,
            getattr(screen_class, "badge", "") or "",
            getattr(screen_class, "note", "") or "",
            registry.group_of(screen_class).key)


COMING_SOON = ()


class CardGrid(QWidget):
    COLUMNS = 4
    GAP = 18

    MIN_CARD_WIDTH = 256

    MAX_CARD_WIDTH = round(ToolCard.CARD_WIDTH * 1.3)

    EXTRA_LINE = 20

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cards = []
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Fixed)

    def set_cards(self, cards):
        self._cards = list(cards)
        self.sync_height()

    def note_room(self, card_width):
        wanted = [0]
        for card in self._cards:
            ask = getattr(card, "note_height", None)
            if ask is not None:
                wanted.append(ask(card_width))
        return max(wanted)

    @property
    def cards(self):
        return list(self._cards)

    def metrics(self, width=None):
        usable = max(int(self.width() if width is None else width), 1)
        columns = self.COLUMNS
        while columns > 1:
            if (usable - (columns - 1) * self.GAP) / columns \
                    >= self.MIN_CARD_WIDTH:
                break
            columns -= 1
        card_width = (usable - (columns - 1) * self.GAP) // columns
        card_width = max(1, min(card_width, self.MAX_CARD_WIDTH))
        card_height = ToolCard.CARD_HEIGHT + self.note_room(card_width)
        if card_width < ToolCard.CARD_WIDTH:
            card_height += self.EXTRA_LINE
        block = columns * card_width + (columns - 1) * self.GAP
        return columns, card_width, card_height, max(0, (usable - block) // 2)

    def height_for(self, width=None):
        if not self._cards:
            return 0
        columns, _card_width, card_height, _left = self.metrics(width)
        rows = -(-len(self._cards) // columns)
        return rows * card_height + (rows - 1) * self.GAP

    def heightForWidth(self, width):
        return self.height_for(width)

    def hasHeightForWidth(self):
        return True

    def sizeHint(self):
        return QSize(self.COLUMNS * ToolCard.CARD_WIDTH
                     + (self.COLUMNS - 1) * self.GAP, self.height_for())

    def minimumSizeHint(self):
        return QSize(self.MIN_CARD_WIDTH, self.height_for())

    def sync_height(self):
        columns, card_width, card_height, left = self.metrics()
        for index, card in enumerate(self._cards):
            row, column = divmod(index, columns)
            card.setGeometry(left + column * (card_width + self.GAP),
                             row * (card_height + self.GAP),
                             card_width, card_height)
        height = self.height_for()
        if height != self.minimumHeight() or height != self.maximumHeight():
            self.setMinimumHeight(height)
            self.setMaximumHeight(height)
            self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.sync_height()

    def rows(self):
        columns = self.metrics()[0]
        return [self._cards[start:start + columns]
                for start in range(0, len(self._cards), columns)]

    def gutters(self):
        if not self._cards:
            return (0, 0)
        columns, card_width, _height, left = self.metrics()
        block = (min(columns, len(self._cards)) * card_width
                 + (min(columns, len(self._cards)) - 1) * self.GAP)
        return (left, self.width() - left - block)


class Section(QWidget):
    GAP_BELOW = 26

    def __init__(self, group, parent=None):
        super().__init__(parent)
        self.group = group
        self.setObjectName("launcherSection")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, self.GAP_BELOW)
        layout.setSpacing(0)

        self.heading = QLabel(group.heading, self)
        self.heading.setObjectName("sectionHeading")
        layout.addWidget(self.heading)

        self.blurb = QLabel(group.blurb, self)
        self.blurb.setObjectName("sectionBlurb")
        self.blurb.setWordWrap(True)
        self.blurb.setMaximumWidth(720)
        self.blurb.setVisible(bool(group.blurb))
        layout.addWidget(self.blurb)
        layout.addSpacing(12)

        self.grid = CardGrid(self)
        layout.addWidget(self.grid)

    @property
    def cards(self):
        return self.grid.cards

    def set_cards(self, cards):
        self.grid.set_cards(cards)
        self.setVisible(bool(cards))

    def sync_height(self):
        self.grid.sync_height()


class Launcher(QWidget):
    open_screen = Signal(str)

    def __init__(self, theme, parent=None, services=None):
        super().__init__(parent)
        self.setObjectName("launcher")
        self._theme = theme
        self._cards = []
        self._placeholders = []
        self._services = (services if services is not None
                          else getattr(parent, "services", None))
        self._resync = QTimer(self)
        self._resync.setSingleShot(True)
        self._resync.timeout.connect(self._sync_grid)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setObjectName("scrollHost")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        host = QWidget(scroll)
        host.setObjectName("launcher")
        scroll.setWidget(host)

        body = QVBoxLayout(host)
        body.setContentsMargins(32, 30, 32, 32)
        body.setSpacing(6)

        self.stats = None
        self._stats_gap = QWidget(host)
        self._stats_gap.setFixedHeight(18)
        self._stats_gap.setVisible(False)
        if self._services is not None:
            self.stats = ConsoleStats(self._services, host)
            self.stats.visibility_changed.connect(self._stats_gap.setVisible)
            body.addWidget(self.stats)
        body.addWidget(self._stats_gap)

        heading = QLabel("Choose a tool", host)
        heading.setObjectName("heading")
        body.addWidget(heading)

        self._subheading = QLabel("", host)
        self._subheading.setObjectName("subheading")
        self._subheading.setWordWrap(True)
        self._subheading.setMaximumWidth(720)
        body.addWidget(self._subheading)
        body.addSpacing(22)

        self._sections = []
        for group in registry.groups():
            section = Section(group, host)
            section.setVisible(False)
            body.addWidget(section)
            self._sections.append(section)

        self._empty = QLabel(
            "No tools are registered. This build is incomplete; reinstall it "
            "or ask whoever sent it to you for the full version.", host)
        self._empty.setObjectName("dim")
        self._empty.setWordWrap(True)
        self._empty.setVisible(False)
        body.addWidget(self._empty)

        body.addStretch(1)

        self._foot = QWidget(self)
        self._foot.setObjectName("launcherFoot")
        self._foot.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._foot.setSizePolicy(QSizePolicy.Policy.Preferred,
                                 QSizePolicy.Policy.Maximum)
        foot_rows = QVBoxLayout(self._foot)
        foot_rows.setContentsMargins(32, 14, 32, 16)
        foot_rows.setSpacing(8)

        self._footnote = QLabel(ADDRESS_HINT, self._foot)
        self._footnote.setObjectName("dim")
        self._footnote.setWordWrap(True)
        foot_rows.addLayout(self._foot_row("network", self._footnote))

        self._support = QLabel(SUPPORT_HINT, self._foot)
        self._support.setObjectName("dim")
        self._support.setWordWrap(True)
        self._support.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        foot_rows.addLayout(self._foot_row("mail", self._support))

        self._discord = QLabel(self._foot)
        self._discord.setObjectName("dim")
        self._discord.setWordWrap(True)
        self._discord.setOpenExternalLinks(True)
        self._discord.setToolTip(f"Open {DISCORD_URL} in your browser.")
        foot_rows.addLayout(self._foot_row("discord", self._discord))
        self._paint_discord()
        self._theme.changed.connect(self._paint_discord)

        outer.addWidget(self._foot)

        self.rebuild()

    def _paint_discord(self):
        try:
            accent = self._theme.colour("accent")
        except Exception:                                   # noqa: BLE001
            accent = "#4d8dfa"
        self._discord.setText(
            f'{DISCORD_HINT} <a href="{DISCORD_URL}" '
            f'style="color: {accent}; text-decoration: none;">Join it</a>.')

    def _foot_row(self, icon_name, label):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        mark = IconLabel(icon_name, "text_dim", self._theme, 16, self._foot)
        row.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
        label.setMaximumWidth(760)
        row.addWidget(label, 1, Qt.AlignmentFlag.AlignTop)
        row.addStretch(0)
        return row

    @property
    def cards(self):
        return list(self._cards)

    def card_keys(self):
        return [card.key for card in self._cards]

    def support_address(self):
        return SUPPORT_ADDRESS

    def rebuild(self, screens=None):
        if screens is None:
            screens = registry.screens()
        screens = list(screens)

        if (self._drawn() == [_wording(item) for item in screens]
                and len(self._placeholders) == len(COMING_SOON)):
            self._apply_count(len(self._cards))
            return

        for card in self._cards + self._placeholders:
            card.hide()
            card.setParent(None)
            card.deleteLater()
        self._cards = []
        self._placeholders = []

        for section in self._sections:
            mine = [item for item in screens
                    if registry.group_of(item) is section.group]
            cards = []
            for screen_class in mine:
                card = ToolCard(screen_class.key, screen_class.title,
                                screen_class.blurb, screen_class.tile,
                                self._theme, section.grid,
                                badge=getattr(screen_class, "badge", ""),
                                note=getattr(screen_class, "note", ""))
                card.activated.connect(self.open_screen)
                card.group = section.group.key
                card.show()
                cards.append(card)
                self._cards.append(card)
            if section is self._sections[-1]:
                for key, title, blurb, link_text, url, badge in COMING_SOON:
                    card = ComingSoonCard(key, title, blurb, link_text, url,
                                          self._theme, section.grid,
                                          badge=badge)
                    card.group = section.group.key
                    card.show()
                    self._placeholders.append(card)
                    cards.append(card)
            section.set_cards(cards)
        self._apply_count(len(self._cards))

    def _apply_count(self, count):
        self._empty.setVisible(count == 0)
        for section in self._sections:
            section.setVisible(bool(section.cards))
        self._subheading.setText(
            "Each one works on the console at the address above."
            if count else "")
        self._foot.setVisible(count > 0)
        self._sync_grid()
        self._resync.start(0)

    def _drawn(self):
        return [(card.key, card.text(), card.accessibleDescription(),
                 card.badge, card.note, getattr(card, "group", ""))
                for card in self._cards]

    @property
    def sections(self):
        return list(self._sections)

    @property
    def grids(self):
        return [section.grid for section in self._sections]

    def section_for(self, key):
        for section in self._sections:
            if section.group.key == key:
                return section
        return None

    def _sync_grid(self):
        for section in self._sections:
            section.sync_height()
        self.updateGeometry()

    def showEvent(self, event):
        super().showEvent(event)
        if self.stats is not None:
            self.stats.wake()

    def focus_first_card(self):
        if self._cards:
            self._cards[0].setFocus()
