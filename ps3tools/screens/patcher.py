import os
import shutil
import tempfile

from PySide6.QtCore import QMetaMethod, Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog,
                               QDialogButtonBox, QFrame,
                               QGraphicsBlurEffect, QHBoxLayout,
                               QListWidget,
                               QInputDialog, QLabel, QMessageBox, QProgressBar,
                               QSizePolicy,
                               QPushButton, QSizePolicy, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from ps3diag import parsers, transport
from ps3tools import titles
from ps3tools.patching import backup as backups
from ps3tools.patching import flow
from ps3tools.patching import npcache
from ps3tools.patching.ftpwrite import FtpWriter

FIRMWARE_PAGE = "/cpursx.ps3"

FIRMWARE_PROMPT = (
    "This console did not say which firmware it is running, which is "
    "unusual.\n\nThe patched file is signed differently for each, and the "
    "wrong one gives a game that will not start, so it is worth being sure.")
from ps3tools.patching.signer import Signer
from ps3tools.shell import icons
from ps3tools.shell import widgets
from ps3tools.shell.registry import register
from ps3tools.shell.screen import Screen

try:
    from ps3tools import detect
except ImportError:
    detect = None

try:
    from ps3tools.shell.consolestats import read_page_text as read_page
except ImportError:
    read_page = None

BEFORE_NOTICE = (
    "Before you start, make sure the game has not been run since the console "
    "was last switched on. If you have played it, restart your PlayStation 3 "
    "and leave it sitting on the XMB.")

RESTART_NOTICE = ("Now fully restart your PlayStation 3 before running "
                  "the game.")

NOTICE_BLUR = 9

UNTESTED_LINE = "This release has not been tested."

FOLDER_PROMPT = (
    "Type the folder this game is installed in on the console, for example "
    "/dev_hdd0/game/BLES01032.\n\n"
    "The files in it are read and checked before anything is written, and the "
    "fix is refused if they are not the ones it expects. Your originals are "
    "copied to the Desktop first, the same as on any other release.")

TYPED_MISSING = "typed_folder_missing"

GAME_FOLDER = "/dev_hdd0/game"

SUCCESS_HEADING = "The fix is on the console"
SUCCESS_BODY = (
    "The files were replaced and then read back off the console. Every one of "
    "them came back already fixed, so this is confirmed rather than assumed.")

VERDICT_FIXED = "{name} on this console is already fixed. Nothing to do."
VERDICT_NOT_FIXED = "{name} on this console has not been fixed yet."
VERDICT_MIXED = "Some of {name}'s files are fixed and some are not."

VERDICT_STRANGE = ("{name} on this console has files that are not what the "
                   "fix expects.")
VERDICT_UNREAD = "{name} on this console could not be checked."

VERDICT_SOME_STRANGE = "Some of its files are not what the fix expects."
VERDICT_UNTESTED = "Nobody has reported back on this release yet."

VERDICT_TOKENS = {
    VERDICT_FIXED: "ok",
    VERDICT_NOT_FIXED: "warn",
    VERDICT_MIXED: "warn",
    VERDICT_STRANGE: "error",
    VERDICT_UNREAD: "warn",
}

RUNNING_NOTICE = (
    "{name} is running on the console now, as {title_id}. Nothing can be "
    "patched while the console has the game loaded: the files would be "
    "replaced on the hard drive and the console would carry on running the "
    "copy it already has.\n\n"
    "Quit the game, restart your PlayStation 3, leave it sitting on the XMB "
    "and press Scan again.")

STATE_TOKENS = {
    flow.PATCHED: "ok",
    flow.NOT_PATCHED: "warn",
    flow.UNRECOGNISED: "error",
    flow.NOT_EXAMINED: "warn",
    flow.CANNOT_DECRYPT: "warn",
    flow.REPLACED: "error",
    flow.NO_SITE: "text_dim",
}

STATE_WORDS = {
    flow.PATCHED: "already fixed",
    flow.NOT_PATCHED: "needs fixing",
    flow.UNRECOGNISED: "not recognised",
    flow.NOT_EXAMINED: "not checked",
    flow.CANNOT_DECRYPT: "cannot be opened",
    flow.REPLACED: "replaced",
    flow.NO_SITE: "not affected",
}


def _wrapping(widget, vertical=QSizePolicy.Policy.Minimum):
    if isinstance(widget, QLabel):
        widget.setWordWrap(True)
    policy = QSizePolicy(QSizePolicy.Policy.Preferred, vertical)
    policy.setHeightForWidth(True)
    widget.setSizePolicy(policy)
    return widget


def _state_message(location, name):
    state = location.state
    title_id = location.title_id

    if state == flow.UNREACHABLE:
        return ("error", "The console did not answer", (
            "Nothing was read from the console and nothing has been changed on "
            "it.\n\n"
            "Check all four of these, then press Scan again:\n"
            "    the console is switched on;\n"
            "    it is sitting on its main menu and not inside a game;\n"
            "    webMAN is running on it;\n"
            "    it is connected to the same router as this computer."))

    if state == flow.LIST_FAILED:
        return ("error", "This program could not read the console's game list", (
            "This is a fault in this program. Nothing is wrong with your "
            "console or your game, and you have not done anything to cause "
            "it.\n\n"
            "The console answered, but the list of installed games came back "
            "in a form this program could not make sense of, so it cannot say "
            "what is installed. Nothing has been read from your game and "
            "nothing has been changed on the console.\n\n"
            "Pressing Scan again is worth one try. If it says this a second "
            "time, this is one to report, with the line below."))

    if state == flow.NOT_INSTALLED:
        return ("text_dim", f"{name} is not installed on this console", (
            f"The console answered and its list of installed games was read. "
            f"There is no copy of {name} in it: no game installed to the hard "
            f"drive, no disc copy, and no title update.\n\n"
            f"This fix changes files that arrive with the game's title update, "
            f"so the game has to be installed and played once with the console "
            f"online before there is anything here to fix.\n\n"
            f"If the game is on the console and this search has missed "
            f"it, the button below takes the folder it is in. The files in "
            f"it are checked before anything is written."))

    if state == TYPED_MISSING:
        typed = getattr(location, "typed_path", "") or "That folder"
        return ("warn", "That folder is not on the console", (
            f"{typed} was not there when the console was asked for it, so "
            f"nothing has been read and nothing has been changed.\n\n"
            f"Check the path against what webMAN or an FTP client shows, and "
            f"give the folder the game is installed in under {GAME_FOLDER}, "
            f"for example {GAME_FOLDER}/BLES01032. The button below asks "
            f"again."))

    if state == flow.NO_UPDATE:
        return ("info", "The title update has not been downloaded yet", (
            f"Nothing is wrong. This is the usual thing to see the first "
            f"time.\n\n"
            f"{name} is on the console{_as_id(title_id)}, but the fix changes "
            f"files that only arrive with the game's title update, and that "
            f"update has not been installed yet.\n\n"
            f"Game updates can fetch it and put it on the console for you. "
            f"The button below goes straight there with {name} picked "
            f"out.\n\n"
            f"The other way round is to connect the console to the internet, "
            f"start {name} once and let it download its own update, which "
            f"usually takes a few minutes. Either way, come back here and "
            f"press Scan again afterwards."))

    if state == flow.UNKNOWN_VARIANT:
        return ("warn", "This tool cannot tell which game this folder holds", (
            f"{title_id or 'The folder on the console'} holds files that "
            f"could belong to more than one game, and its title ID is not one "
            f"this tool has written down, so there is nothing here that says "
            f"which game this is.\n\n"
            f"A fix meant for one game and applied to another is a game that "
            f"stops starting, so nothing has been read out of these files and "
            f"nothing on the console has been changed. The copy on your "
            f"console is exactly as it was."))

    return ("text_dim", "Nothing to report", "")


COUNT_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five",
               6: "six"}


def _count_word(number):
    return COUNT_WORDS.get(number, str(number))


def _and_list(parts):
    parts = [str(part) for part in parts if part]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


MOST_FILE_ROWS = 6

ROW_PADDING = 8


LEFT_ALONE = {
    flow.PATCHED: "{name} is already fixed",
    flow.UNRECOGNISED: "{name} is not a build this fix was written for",
    flow.REPLACED: "{name} has been replaced with another of the game's "
                   "binaries",
    flow.CANNOT_DECRYPT: "{name} could not be opened",
    flow.NOT_EXAMINED: "{name} could not be checked by this program",
}


def _all_fixed(report):
    if report is None or not report.ok:
        return False
    if not any(item.state == flow.PATCHED for item in report.files):
        return False
    return all(item.state in (flow.PATCHED, flow.NO_SITE)
               for item in report.files)


def _fix_state(report):
    fixed, stock, strange, unread = [], [], [], []
    for item in report.files:
        if item.state == flow.PATCHED:
            fixed.append(item)
        elif item.state == flow.NOT_PATCHED:
            stock.append(item)
        elif item.state in (flow.UNRECOGNISED, flow.REPLACED):
            strange.append(item)
        elif item.state in (flow.CANNOT_DECRYPT, flow.NOT_EXAMINED):
            unread.append(item)
    return fixed, stock, strange, unread


def _listening(owner, name):
    try:
        meta = owner.metaObject()
        for index in range(meta.methodCount()):
            method = meta.method(index)
            if (method.methodType() == QMetaMethod.Signal
                    and bytes(method.name()).decode() == name):
                return owner.isSignalConnected(method)
    except (AttributeError, RuntimeError, TypeError, UnicodeDecodeError):
        return False
    return False


def _as_id(title_id):
    return f" as {title_id}" if title_id else ""


def _human(count):
    if not count:
        return ""
    value = float(count)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return ""


class PatcherScreen(Screen):
    group = "fixes"

    CONFIRM_WITH = ""

    NOTICES = ()

    BACKGROUND = ()

    CREDIT = ()

    MORE_SUMMARY = "More about this fix"

    title_key = ""

    request_tool = Signal(str, str)

    event_noted = Signal(str)

    def __init__(self, services, parent=None):
        super().__init__(services, parent)
        self.config = titles.TITLES.get(self.title_key, {})
        self._firmware_kind = ""
        self._firmware_line = ""
        self._firmware_host = ""
        self._firmware_choice = ""
        self._scan = None
        self._declined = set()
        self._location = None
        self._panel_token = ""
        self._task = None
        self._writing = False
        self._read_back_wanted = False
        self._reading_back = False
        self._patch_message = ""
        self._restore_message = ""
        self._scan_text = ""
        self._restoring = False
        self._restored_ok = False
        self._update_state = None
        self._backup_root = None
        self._title_id = ""
        self._release = ""
        self._folder = ""
        self._running = ""
        self._build()
        if self.theme is not None:
            try:
                self.theme.changed.connect(self._repaint)
            except (AttributeError, RuntimeError):
                pass

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        self._heading = QLabel(self.config.get("name", self.title))
        self._heading.setObjectName("heading")
        font = self._heading.font()
        font.setPointSize(font.pointSize() + 4)
        font.setBold(True)
        self._heading.setFont(font)
        layout.addWidget(self._heading)

        self._verdict_line = QLabel("")
        self._verdict_line.setWordWrap(True)
        verdict_font = self._verdict_line.font()
        verdict_font.setPointSize(verdict_font.pointSize() + 3)
        verdict_font.setBold(True)
        self._verdict_line.setFont(verdict_font)
        self._verdict_token = ""
        self._verdict_line.hide()
        layout.addWidget(self._verdict_line)

        self._symptom = QLabel(self.blurb or self.config.get("symptom", ""))
        self._symptom.setWordWrap(True)
        layout.addWidget(self._symptom)

        self._credit = None
        if self.CREDIT:
            words, link = self.CREDIT
            label = QLabel(f'{words} <a href="{link}">{link}</a>'
                           if link else words)
            label.setWordWrap(True)
            label.setObjectName("dim")
            label.setOpenExternalLinks(True)
            label.setToolTip(f"Open {link} in your browser." if link else "")
            layout.addWidget(label)
            self._credit = label

        self._notices = []
        for body, emphasis, token in self.NOTICES:
            frame = QFrame()
            frame.setObjectName("sidenotice")
            box = QVBoxLayout(frame)
            box.setContentsMargins(16, 12, 16, 12)
            box.setSpacing(6)
            words = _wrapping(QLabel(body))
            box.addWidget(words)
            loud = _wrapping(QLabel(emphasis))
            loud_font = loud.font()
            loud_font.setBold(True)
            loud.setFont(loud_font)
            loud.setVisible(bool(emphasis))
            box.addWidget(loud)
            _wrapping(frame, QSizePolicy.Policy.Minimum)
            layout.addWidget(frame)
            self._notices.append((frame, words, loud, token))
        self._paint_notice()

        self._more = widgets.Disclosure(self.MORE_SUMMARY)
        self._more.setText(self.more_about_this_fix())
        layout.addWidget(self._more)

        self._where = QLabel("")
        self._where.setWordWrap(True)
        layout.addWidget(self._where)

        self._success = QFrame()
        self._success.setObjectName("successpanel")
        success = QHBoxLayout(self._success)
        success.setContentsMargins(16, 14, 16, 14)
        success.setSpacing(12)
        self._success_icon = QLabel("")
        self._success_icon.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        self._success_icon.setFixedWidth(28)
        success.addWidget(self._success_icon)
        words = QVBoxLayout()
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(4)
        self._success_heading = QLabel(SUCCESS_HEADING)
        self._success_heading.setWordWrap(True)
        success_font = self._success_heading.font()
        success_font.setPointSize(success_font.pointSize() + 2)
        success_font.setBold(True)
        self._success_heading.setFont(success_font)
        words.addWidget(self._success_heading)
        self._success_body = QLabel(SUCCESS_BODY)
        self._success_body.setWordWrap(True)
        words.addWidget(self._success_body)
        success.addLayout(words, 1)
        self._success.hide()
        layout.addWidget(self._success)

        self._running_notice = QFrame()
        self._running_notice.setObjectName("runningnotice")
        running = QVBoxLayout(self._running_notice)
        running.setContentsMargins(16, 14, 16, 14)
        running.setSpacing(0)
        self._running_text = _wrapping(QLabel(""))
        self._running_text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        running.addWidget(self._running_text)
        _wrapping(self._running_notice, QSizePolicy.Policy.Minimum)
        self._running_notice.hide()
        layout.addWidget(self._running_notice)

        self._update = QFrame()
        self._update.setObjectName("updatenotice")
        update = QVBoxLayout(self._update)
        update.setContentsMargins(16, 14, 16, 14)
        update.setSpacing(6)
        self._update_heading = QLabel("")
        self._update_heading.setWordWrap(True)
        update_font = self._update_heading.font()
        update_font.setPointSize(update_font.pointSize() + 2)
        update_font.setBold(True)
        self._update_heading.setFont(update_font)
        update.addWidget(self._update_heading)
        self._update_body = QLabel("")
        self._update_body.setWordWrap(True)
        self._update_body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        update.addWidget(self._update_body)
        row = QHBoxLayout()
        row.setContentsMargins(0, 4, 0, 0)
        self._updates_button = QPushButton("Go to Game updates")
        self._updates_button.clicked.connect(self._on_open_updates)
        row.addWidget(self._updates_button)
        row.addStretch(1)
        update.addLayout(row)
        self._update.hide()
        layout.addWidget(self._update)

        self._panel = QFrame()
        self._panel.setObjectName("statepanel")
        panel = QVBoxLayout(self._panel)
        panel.setContentsMargins(16, 14, 16, 14)
        panel.setSpacing(8)
        self._panel_heading = QLabel("")
        self._panel_heading.setWordWrap(True)
        heading_font = self._panel_heading.font()
        heading_font.setPointSize(heading_font.pointSize() + 2)
        heading_font.setBold(True)
        self._panel_heading.setFont(heading_font)
        panel.addWidget(self._panel_heading)
        self._panel_body = QLabel("")
        self._panel_body.setWordWrap(True)
        self._panel_body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        panel.addWidget(self._panel_body)
        self._panel_reason = QLabel("")
        self._panel_reason.setWordWrap(True)
        self._panel_reason.setTextInteractionFlags(Qt.TextSelectableByMouse)
        panel.addWidget(self._panel_reason)
        panel_row = QHBoxLayout()
        panel_row.setContentsMargins(0, 4, 0, 0)
        self._panel_button = QPushButton("Get the title update")
        self._panel_button.clicked.connect(self._on_open_updates)
        self._panel_button.hide()
        panel_row.addWidget(self._panel_button)
        self._folder_button = QPushButton("Enter the folder myself")
        self._folder_button.clicked.connect(self._on_type_folder)
        self._folder_button.hide()
        panel_row.addWidget(self._folder_button)
        panel_row.addStretch(1)
        panel.addLayout(panel_row)
        self._panel.hide()
        layout.addWidget(self._panel)

        self._files = QTreeWidget()
        self._files.setColumnCount(4)
        self._files.setHeaderLabels(["File", "What it is", "Size", "State"])
        self._files.setRootIsDecorated(False)
        self._files.setUniformRowHeights(True)
        self._files.setSelectionMode(QAbstractItemView.NoSelection)
        self._files.setFocusPolicy(Qt.NoFocus)
        self._files.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._files.itemChanged.connect(self._on_file_ticked)
        self._fit_files(len(self.config.get("binaries", ())))
        layout.addWidget(self._files, 1)

        self._filler = QWidget()
        self._filler.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._filler.hide()
        layout.addWidget(self._filler, 1)

        self._detail = QLabel("")
        self._detail.setWordWrap(True)
        self._detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self._detail)

        self._next_step = QLabel("")
        self._next_step.setWordWrap(True)
        self._next_step.setTextFormat(Qt.RichText)
        self._next_step.setOpenExternalLinks(True)
        self._next_step.hide()
        layout.addWidget(self._next_step)

        self._stage = QLabel("")
        widgets.fit_progress_label(self._stage)
        layout.addWidget(self._stage)

        self._count = QLabel("")
        self._count.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._count.hide()
        layout.addWidget(self._count)

        self._bar = QProgressBar()
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.hide()
        layout.addWidget(self._bar)

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        layout.addWidget(line)

        buttons = QHBoxLayout()
        self._confirm = QCheckBox(self.CONFIRM_WITH)
        self._confirm.setVisible(bool(self.CONFIRM_WITH))
        self._confirm.toggled.connect(self._on_confirmed)
        self._back = QPushButton("Back")
        self._back.clicked.connect(self._on_back)
        buttons.addWidget(self._back)
        buttons.addStretch(1)
        self._rescan = QPushButton("Scan again")
        self._rescan.clicked.connect(self._on_rescan)
        buttons.addWidget(self._rescan)
        self._restore = QPushButton("Put the originals back")
        widgets.set_role(self._restore, widgets.DANGER)
        self._restore.clicked.connect(self._on_restore)
        buttons.addWidget(self._restore)
        buttons.addWidget(self._confirm)
        self._patch = QPushButton("Apply the fix")
        widgets.set_role(self._patch, widgets.PRIMARY)
        self._patch.setDefault(True)
        self._patch.setEnabled(False)
        self._patch.clicked.connect(self._on_patch)
        buttons.addWidget(self._patch)
        self._paint_patch_button()
        layout.addLayout(buttons)

    def on_enter(self):
        self.ask_before_starting()
        self.start_scan()

    def on_leave(self):
        if self._task is not None and not (self._writing or self._reading_back):
            self._task.cancel()
            self._task = None

    def can_leave(self):
        return not (self._writing or self._reading_back)

    def leave_blocked_reason(self):
        if self._writing:
            return ("A file on the console is part written. Wait for this to "
                    "finish: switching away now can leave the game unable to "
                    "start.")
        return ("The fix has been applied and the console is being read back "
                "to confirm it. Wait for that to finish.")

    def start_scan(self):
        if self._writing:
            return None
        host = self.connection.host if self.connection else ""
        if not host:
            self._detail.setText("")
            self._show_state(
                "warn", "No console address has been entered yet",
                "Type the console's address into the box at the top of "
                "this window, or press Find my PS3 next to it.")
            self._files.clear()
            self._patch.setEnabled(False)
            self._restore.setEnabled(False)
            return None

        self._files.clear()
        if not self._reading_back:
            self._patch_message = ""
            self._restore_message = ""
            self._restored_ok = False
            self._hide_success()
        self._scan_text = ""
        self._detail.setText(self._compose(""))
        self._hide_update()
        self._hide_verdict()
        self._running = self.running_this_game()
        self._show_running(self._running)
        if self._running:
            self._clear_state()
            self._files.clear()
            self._set_busy(False, "")
            self._rescan.setEnabled(True)
            self._patch.setEnabled(False)
            self._restore.setEnabled(False)
            self._scan = None
            return None
        self._clear_state()
        self._patch.setEnabled(False)
        self._rescan.setEnabled(False)
        self._restore.setEnabled(False)
        self._set_busy(True, "Reading the console back"
                       if self._reading_back else "Looking at the console")
        title_key = self.title_key
        tool = self._scetool()

        lister = self._lister
        writer = self._writer

        extras = self.scan_extras
        wanted = self._release
        folder = self._folder

        def work(control):
            return _scan_console(host, title_key, tool, lister, writer,
                                 control.progress, control, extras, wanted,
                                 folder)

        task = self.submit(work)
        task.progress.connect(self._on_progress)
        task.finished.connect(self._on_scanned)
        task.failed.connect(self._on_failed)
        task.done.connect(self._scan_done)
        self._task = task
        return task

    def _on_rescan(self):
        self._release = ""
        self._folder = ""
        self.start_scan()

    def _scan_done(self):
        self._reading_back = False
        self._back.setEnabled(True)
        self._set_busy(False)

    def scan_extras(self, lister):
        return {}

    def on_scan_extras(self, extras):
        pass

    def patch_ready(self):
        return True, ""

    def patch_allowed(self):
        if self._running:
            return False
        return not self.CONFIRM_WITH or self._confirm.isChecked()

    def _on_confirmed(self, _checked):
        if self._scan is None or self._writing:
            return
        self._patch.setEnabled(
            self._scan.can_patch
            and not (self._update_state is not None
                     and self._update_state.blocks)
            and self.patch_allowed())

    def _notice_dialogue(self, title, body, button="OK"):
        effect = QGraphicsBlurEffect(self)
        effect.setBlurRadius(NOTICE_BLUR)
        self.setGraphicsEffect(effect)
        try:
            box = QDialog(self)
            box.setWindowTitle(title)
            box.setModal(True)
            rows = QVBoxLayout(box)
            rows.setContentsMargins(20, 18, 20, 16)
            rows.setSpacing(14)
            words = _wrapping(QLabel(body))
            words.setMinimumWidth(420)
            rows.addWidget(words)
            buttons = QDialogButtonBox(QDialogButtonBox.Ok)
            buttons.button(QDialogButtonBox.Ok).setText(button)
            buttons.accepted.connect(box.accept)
            rows.addWidget(buttons)
            box.exec()
        finally:
            self.setGraphicsEffect(None)

    def ask_before_starting(self):
        self._notice_dialogue("Before you start", BEFORE_NOTICE, "Continue")

    def say_restart_needed(self):
        self._notice_dialogue("Restart the console", RESTART_NOTICE)

    def more_about_this_fix(self):
        parts = [self.config.get("symptom", "")]
        for body, emphasis in self.BACKGROUND:
            parts.append(" ".join(part for part in (body, emphasis) if part))
        return "\n\n".join(part for part in parts if part)

    def ask_firmware(self):
        choices = ["PS3HEN", "Custom firmware (Cobra, Evilnat, Rebug and the "
                   "rest)"]
        picked, said_yes = QInputDialog.getItem(
            self, "Which firmware is this console running?",
            FIRMWARE_PROMPT, choices, 0, False)
        if not said_yes:
            return ""
        return "hen" if picked == choices[0] else "cfw"

    def ask_for_folder(self):
        typed, said_yes = QInputDialog.getText(
            self, "Where is the game?", FOLDER_PROMPT)
        return typed.strip() if said_yes else ""

    def patch_context(self):
        return None

    def patch_extras(self, writer, workdir):
        return ()

    def _scetool(self):
        return Signer(firmware_kind=self.effective_firmware())

    def effective_firmware(self):
        read = self.firmware_kind()
        if read in ("cfw", "hen"):
            return read
        return self._firmware_choice

    def firmware_is_settled(self):
        return self.effective_firmware() in ("cfw", "hen")

    def firmware_words(self):
        kind = self.firmware_kind()
        line = self._firmware_line or ""
        if kind == "hen":
            return f"Firmware: {line} (HEN)" if line else "Firmware: HEN"
        if kind == "cfw":
            return (f"Firmware: {line} (custom firmware)" if line
                    else "Firmware: custom firmware")
        if line:
            return (f"Firmware: {line}. This does not name HEN or a custom "
                    f"firmware, so which one it is has to be said below.")
        return ("The console did not say which firmware it is running, so "
                "which one it is has to be said below.")

    def set_firmware_choice(self, kind):
        self._firmware_choice = kind if kind in ("cfw", "hen") else ""
        self._on_confirmed(None)

    def firmware_kind(self):
        host = self.connection.host
        if not host:
            return ""
        if self._firmware_host != host:
            self._firmware_host = host
            found = self._read_firmware(host)
            self._firmware_kind, self._firmware_line = found
            self._firmware_choice = ""
        return self._firmware_kind

    def _read_firmware(self, host):
        try:
            page = transport.HttpProbe(host).get(FIRMWARE_PAGE)
            if not getattr(page, "ok", False):
                return "", ""
            found = parsers.parse_firmware_line(page.body)
            return (found.get("firmware_kind", ""),
                    found.get("firmware_line", ""))
        except Exception:                                   # noqa: BLE001
            return "", ""

    def _read_running_page(self, host):
        if read_page is None:
            return ""
        try:
            return read_page(host) or ""
        except Exception:                                   # noqa: BLE001
            return ""

    def running_this_game(self):
        host = self.connection.host if self.connection else ""
        if not host:
            return ""
        page = self._read_running_page(host)
        if not page:
            return ""
        for title_id in self._releases_to_check():
            if parsers.title_is_loaded(page, title_id):
                return titles.normalise(title_id)
        return ""

    def _releases_to_check(self):
        found = []
        chosen = getattr(self, "_release", "") or ""
        if chosen:
            found.append(chosen)
        found += [item for item in self.config.get("title_ids", ())
                  if item not in found]
        return found

    def _show_running(self, title_id):
        if not title_id:
            self._running_notice.hide()
            return
        self._running_text.setText(RUNNING_NOTICE.format(
            name=self.config.get("short") or self.config.get("name")
            or self.title,
            title_id=title_id))
        self._paint_running()
        self._running_notice.show()

    def _paint_running(self):
        accent = self._colour_name("warn") or self._colour_name("text")
        surface = self._colour_name("surface_alt") \
            or self._colour_name("surface")
        text = self._colour_name("text")
        if not (accent and surface and text):
            return
        self._running_notice.setStyleSheet(
            f"QFrame#runningnotice {{ background-color: {surface};"
            f" border: 1px solid {accent};"
            f" border-left: 6px solid {accent};"
            f" border-radius: 6px; }}")
        self._running_text.setStyleSheet(f"color: {text}; border: none;")

    def _lister(self, host):
        return transport.FtpLister(host)

    def _writer(self, host):
        return FtpWriter(host)

    def _fit_files(self, rows):
        rows = max(1, min(rows, MOST_FILE_ROWS))
        header = self._files.header()
        header_height = max(header.height(), header.sizeHint().height())
        row_height = self._files.sizeHintForRow(0)
        if row_height <= 0:
            row_height = self._files.fontMetrics().height() + ROW_PADDING
        self._files.setMinimumHeight(header_height + rows * row_height
                                     + 2 * self._files.frameWidth())

    def _choose_release(self, title_ids):
        box = QDialog(self)
        box.setWindowTitle("Which copy of the game?")
        rows = QVBoxLayout(box)
        words = _wrapping(QLabel(
            "There is more than one copy of this game on the console. Choose "
            "the one to fix. The others are left exactly as they are.\n\n"
            "If you pick the wrong one, put its originals back from the "
            "button on this screen and run it again on the other."))
        words.setMinimumWidth(420)
        rows.addWidget(words)
        listing = QListWidget()
        for title_id in title_ids:
            listing.addItem(_release_label(title_id))
        listing.setCurrentRow(-1)
        rows.addWidget(listing)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok
                                   | QDialogButtonBox.Cancel)
        buttons.accepted.connect(box.accept)
        buttons.rejected.connect(box.reject)
        rows.addWidget(buttons)
        ok = buttons.button(QDialogButtonBox.Ok)
        ok.setEnabled(False)
        listing.currentRowChanged.connect(
            lambda row: ok.setEnabled(row >= 0))
        listing.itemDoubleClicked.connect(lambda _item: box.accept())
        if box.exec() != QDialog.Accepted or listing.currentRow() < 0:
            return ""
        return title_ids[listing.currentRow()]

    def _on_type_folder(self):
        if self._writing or self._reading_back:
            return
        typed = self.ask_for_folder()
        if not typed:
            return
        if not _folder_title_id(typed):
            self._show_state(
                "warn", "That does not look like a folder on the console",
                f"Nothing has been read and nothing has been changed.\n\n"
                f"The console keeps installed games in {GAME_FOLDER}, one "
                f"folder each, and the path typed was {typed}. Give that "
                f"folder, for example {GAME_FOLDER}/BLES01032. The button "
                f"below asks again.",
                offer_folder=True)
            return
        self._folder = typed
        self.start_scan()

    def _on_scanned(self, result):
        location, report, where = result[0], result[1], result[2]
        self.on_scan_extras(result[3] if len(result) > 3 else {})
        self._scan = report
        self._location = location
        self._task = None
        self._rescan.setEnabled(True)
        self._where.setText(self._where_words(where))
        self._files.clear()
        self._refresh_restore(
            (report.title_id if report is not None else "")
            or (location.title_id if location is not None else ""))
        if (report is None and location is not None and location.ready
                and len(location.title_ids) > 1 and not self._release):
            self._rescan.setEnabled(True)
            chosen = self._choose_release(location.title_ids)
            if chosen:
                self._release = chosen
                self.start_scan()
                return
            self._patch.setEnabled(False)
            self._restore.setEnabled(False)
            self._hide_update()
            self._show_state(
                "text_dim", "There is more than one copy of this game",
                "Press Scan again and choose which one to fix. Nothing has "
                "been read and nothing will be written until you do.",
                reason="On the console: "
                       + _and_list(location.title_ids) + ".")
            return
        if report is None:
            self._patch.setEnabled(False)
            self._hide_update()
            self._hide_verdict()
            if self._reading_back:
                self._read_back_failed(
                    location.reason if location is not None else "")
                return
            if location is not None:
                self._report_state(location)
            return
        self._clear_state()

        actionable = {item.name for item in report.to_patch}
        for item in report.files:
            if item.name in self._declined:
                item.selected = False
        self._files.blockSignals(True)
        for item in report.files:
            row = QTreeWidgetItem([
                item.name,
                (item.record or {}).get("purpose", ""),
                _human(item.size),
                STATE_WORDS.get(item.state,
                                item.detail or "not in this folder")])
            token = STATE_TOKENS.get(item.state, "text_dim")
            colour = self._colour(token)
            if colour:
                row.setForeground(3, colour)
            row.setToolTip(3, item.detail)
            row.setData(0, Qt.UserRole, item.name)
            if item.name in actionable:
                row.setFlags(row.flags() | Qt.ItemIsUserCheckable)
                row.setCheckState(0, Qt.Checked if item.selected
                                  else Qt.Unchecked)
            else:
                row.setFlags(row.flags() & ~Qt.ItemIsUserCheckable)
            self._files.addTopLevelItem(row)
        self._files.blockSignals(False)
        for column in range(4):
            self._files.resizeColumnToContents(column)
        self._fit_files(len(report.files))

        self._show_verdict(report)

        self._scan_text = self._verdict(report)
        self._detail.setText(self._compose(self._scan_text))
        self._show_next_step(report)
        self._update_state = flow.update_check(report.title_id,
                                               self._installed_version())
        self._show_update(self._update_state)
        self._patch.setEnabled(report.can_patch
                               and not self._update_state.blocks
                               and self.patch_allowed())
        confirmed = bool(self._reading_back and self._patch_message
                         and _all_fixed(report))
        if confirmed:
            self._show_success()
        self.status_message.emit(
            f"{report.title_id}: " +
            (f"{len(report.to_patch)} file(s) to fix" if report.to_patch
             else "nothing to do"))
        if confirmed or (self._reading_back and self._restored_ok):
            self.say_restart_needed()

    def next_step_words(self):
        repo = self.config.get("repo", "")
        if not repo:
            return ""
        return (f"If the game files have already been modified, for example "
                f"by a mod menu that replaces the eboot, this tool will not "
                f"touch them. The manual scetool sequence in "
                f"<a href=\"{repo}\">the repo</a> will, because it lets you "
                f"supply the signing details yourself.")

    def _show_next_step(self, report):
        words = self.next_step_words()
        if report is None or not report.unrecognised or not words:
            self._next_step.setText("")
            self._next_step.hide()
            return
        self._next_step.setText(words)
        self._next_step.show()

    def _on_file_ticked(self, row, column):
        if column != 0 or self._scan is None:
            return
        name = row.data(0, Qt.UserRole)
        item = self._scan.file_for(name) if name else None
        if item is None:
            return
        item.selected = row.checkState(0) == Qt.Checked
        if item.selected:
            self._declined.discard(name)
        else:
            self._declined.add(name)
        self._scan_text = self._verdict(self._scan)
        self._detail.setText(self._compose(self._scan_text))
        self._patch.setEnabled(
            self._scan.can_patch
            and not (self._update_state is not None
                     and self._update_state.blocks)
            and self.patch_allowed())

    def _report_state(self, location):
        name = self.config.get("name", self.title)
        token, heading, body = _state_message(location, name)
        reason = ""
        if location.reason:
            reason = f"What the console said: {location.reason}"
        notes = [note for note in location.notes if note]
        if notes and location.state in (flow.LIST_FAILED, flow.UNREACHABLE):
            reason = "\n\n".join([reason] + notes) if reason else "\n\n".join(notes)
        self._show_state(token, heading, body, reason,
                         offer_updates=location.state == flow.NO_UPDATE,
                         offer_folder=location.state in (flow.NOT_INSTALLED,
                                                         TYPED_MISSING))
        self._detail.setText(self._compose(""))
        self._show_next_step(None)
        self.status_message.emit(heading)

    def _show_state(self, token, heading, body, reason="",
                    offer_updates=False, offer_folder=False):
        self._panel_token = token
        self._panel_heading.setText(heading)
        self._panel_body.setText(body)
        self._panel_body.setVisible(bool(body))
        self._panel_reason.setText(reason)
        self._panel_reason.setVisible(bool(reason))
        self._panel_button.setVisible(bool(offer_updates))
        self._folder_button.setVisible(bool(offer_folder))
        self._paint_state()
        self._panel.show()
        self._files.setVisible(False)
        self._filler.setVisible(True)

    def _clear_state(self):
        self._panel_token = ""
        self._panel_button.hide()
        self._folder_button.hide()
        self._panel.hide()
        self._files.setVisible(True)
        self._filler.setVisible(False)

    def _paint_state(self):
        accent = self._colour_name(self._panel_token) or self._colour_name("text")
        surface = self._colour_name("surface_alt") or self._colour_name("surface")
        border = self._colour_name("border") or accent
        text = self._colour_name("text")
        dim = self._colour_name("text_dim") or text
        if not accent or not surface:
            return
        self._panel.setStyleSheet(
            f"QFrame#statepanel {{ background-color: {surface};"
            f" border: 1px solid {border};"
            f" border-left: 6px solid {accent};"
            f" border-radius: 6px; }}")
        self._panel_heading.setStyleSheet(f"color: {accent}; border: none;")
        self._panel_body.setStyleSheet(f"color: {text}; border: none;")
        self._panel_reason.setStyleSheet(f"color: {dim}; border: none;")

    def _untested(self):
        installation = getattr(self._location, "installation", None)
        return bool(getattr(installation, "untested", False))

    def _where_words(self, where):
        if not where or not self._untested():
            return where
        return f"{where}. {UNTESTED_LINE}"

    def verdict_words(self, report):
        if report is None:
            return "", ""
        name = (self.config.get("short") or self.config.get("name")
                or self.title)
        fixed, stock, strange, unread = _fix_state(report)
        if fixed and stock:
            pattern = VERDICT_MIXED
        elif fixed:
            pattern = VERDICT_FIXED
        elif stock:
            pattern = VERDICT_NOT_FIXED
        elif strange:
            pattern = VERDICT_STRANGE
        elif unread:
            pattern = VERDICT_UNREAD
        else:
            return "", ""
        line = pattern.format(name=name)
        if strange and (fixed or stock):
            line = f"{line} {VERDICT_SOME_STRANGE}"
        if self._untested():
            line = f"{line} {VERDICT_UNTESTED}"
        return VERDICT_TOKENS.get(pattern, "text"), line

    def _show_verdict(self, report):
        token, line = self.verdict_words(report)
        if not line:
            self._hide_verdict()
            return
        self._verdict_token = token
        self._verdict_line.setText(line)
        self._paint_verdict()
        self._verdict_line.show()

    def _hide_verdict(self):
        self._verdict_token = ""
        self._verdict_line.setText("")
        self._verdict_line.hide()

    def _paint_verdict(self):
        ink = (self._colour_name(self._verdict_token)
               or self._colour_name("text"))
        if ink:
            self._verdict_line.setStyleSheet(f"color: {ink};")

    def _paint_success(self):
        accent = self._colour_name("ok") or self._colour_name("text")
        surface = self._colour_name("surface_alt") or self._colour_name("surface")
        text = self._colour_name("text")
        if not (accent and surface and text):
            return
        self._success.setStyleSheet(
            f"QFrame#successpanel {{ background-color: {surface};"
            f" border: 1px solid {accent};"
            f" border-left: 6px solid {accent};"
            f" border-radius: 6px; }}")
        self._success_heading.setStyleSheet(f"color: {accent}; border: none;")
        self._success_body.setStyleSheet(f"color: {text}; border: none;")
        try:
            ratio = float(self.devicePixelRatioF())
        except (AttributeError, TypeError, ValueError):
            ratio = 1.0
        self._success_icon.setPixmap(icons.pixmap("check", accent, 22, ratio))

    def _paint_notice(self):
        surface = self._colour_name("surface_alt") \
            or self._colour_name("surface")
        text = self._colour_name("text")
        if not (surface and text):
            return
        for frame, words, loud, token in self._notices:
            accent = self._colour_name(token) or text
            frame.setStyleSheet(
                f"QFrame#sidenotice {{ background-color: {surface};"
                f" border: 1px solid {accent};"
                f" border-left: 6px solid {accent};"
                f" border-radius: 6px; }}"
                f"QFrame#sidenotice QLabel {{ background: transparent;"
                f" border: none; }}")
            words.setStyleSheet(f"color: {text}; border: none;")
            loud.setStyleSheet(f"color: {accent}; border: none;")

    def _paint_count(self):
        dim = self._colour_name("text_dim")
        if dim:
            self._count.setStyleSheet(f"color: {dim};")

    def _plan(self, report):
        writing = [item.name for item in report.chosen]
        leaving = []
        for item in report.files:
            if not item.present or item.name in writing:
                continue
            if item.state == flow.NO_SITE:
                continue
            if item.state == flow.NOT_PATCHED:
                leaving.append(f"{item.name} was unticked")
                continue
            words = LEFT_ALONE.get(item.state)
            if words:
                leaving.append(words.format(name=item.name))
        lines = []
        if writing:
            lines.append(
                f"{_and_list(writing)} will be replaced. Your originals are "
                f"copied to the Desktop first, and put back automatically if "
                f"anything goes wrong.")
        if leaving:
            said = "it is" if len(leaving) == 1 else "they are"
            lines.append(f"{_and_list(leaving)}, so {said} left exactly as "
                         f"{said}.")
        return lines

    def _completeness(self, report):
        carriers = [item for item in report.files if item.site]
        done = [item for item in carriers if item.state == flow.PATCHED]
        if not done or len(carriers) < 2:
            return self.config.get("set_advice", "")
        writing = [item.name for item in report.chosen]
        left = [item.name for item in carriers
                if item.present and item.state != flow.PATCHED
                and item.name not in writing]
        has = "has" if len(done) == 1 else "have"
        opening = (f"{_count_word(len(done)).capitalize()} of the "
                   f"{_count_word(len(carriers))} files that carry the "
                   f"binary {has} the fix already.")
        if not left:
            return f"{opening} Writing {_and_list(writing)} completes the set."
        stays = "stays" if len(left) == 1 else "stay"
        return (f"{opening} {_and_list(left)} {stays} stock after this run, "
                f"and the game keeps freezing until the set is complete.")

    def _verdict(self, report):
        if report.error:
            return report.error
        lines = self._plan(report)
        if not report.chosen:
            if report.already_patched and not report.blocked:
                lines = ["Everything here is already fixed. Nothing to do."]
            elif report.to_patch:
                lines.append("Tick at least one file to apply the fix to.")
            else:
                lines.append("There is nothing here this program can write.")
        if report.cannot_decrypt:
            names = _and_list([item.name for item in report.cannot_decrypt])
            lines.append(
                f"{names} could not be opened by this tool. {report.title_id} "
                f"is one of the releases of this game that locks its files "
                f"differently from the ones the fix has been proved on, and "
                f"without opening them there is no way to fix them. Nothing "
                f"is wrong with your console, your game or your connection. "
                f"If you want to report it, the thing to quote is "
                f"{report.title_id}.")
        if report.not_examined:
            missing = ", ".join(sorted(
                {item.missing_tool for item in report.not_examined
                 if item.missing_tool}))
            names = _and_list([item.name for item in report.not_examined])
            lines.append(
                f"This program could not check {names}. "
                + (f"{missing} is missing from this build of the program, "
                   f"which is a fault in this program and not in your "
                   f"console or your game. " if missing else "")
                + "Nothing here says anything is wrong with your files: it "
                  "is a check that did not run.")
        if report.unrecognised:
            names = _and_list([item.name for item in report.unrecognised])
            lines.append(
                f"{names} is not a build this fix was written for, so it is "
                f"left alone. Sending a patch to the wrong build of a binary "
                f"is how an install stops starting."
                if len(report.unrecognised) == 1 else
                f"{names} are not builds this fix was written for, so they "
                f"are left alone. Sending a patch to the wrong build of a "
                f"binary is how an install stops starting.")
        for image, writing, leaving in report.half_pairs():
            lines.append(
                f"{_and_list(writing)} and {_and_list(leaving)} are the same "
                f"binary signed twice, and only "
                f"{_and_list(writing)} can be written here. A copy of that "
                f"binary that has the fix and one that does not is the "
                f"half-finished state the fix's own notes say can freeze the "
                f"game. Going ahead is still yours to decide, and everything "
                f"written is backed up first.")
        if report.chosen:
            lines.append(self._completeness(report))
            lines.append(self.config.get("advice", ""))
        if not report.verified and not report.cannot_decrypt:
            if report.unrecognised:
                lines.append(
                    f"{report.title_id} is a release nobody has confirmed "
                    f"this fix on yet, and this is where that shows: the "
                    f"files opened, but what is inside them is not the build "
                    f"the fix was written for. Quote {report.title_id} if you "
                    f"report this.")
            elif not report.not_examined and not self._untested():
                lines.append(
                    f"{report.title_id} is a release nobody has confirmed "
                    f"this fix on yet. Its files opened and their contents "
                    f"are what the fix expects, which is the check that "
                    f"matters, but you would be the first to report back on "
                    f"this release.")
        lines.extend(note for note in report.notes
                     if note not in lines)
        for item in report.files:
            if item.state in (flow.UNRECOGNISED, flow.NOT_EXAMINED):
                lines.append(f"{item.name}: {item.detail} "
                             f"(sha1 {item.sha1 or 'not read'})")
            elif item.state == flow.REPLACED:
                lines.append(f"{item.name}: sha1 "
                             f"{item.sha1 or 'not read'}")
        return "\n\n".join(line for line in lines if line)

    def _on_patch(self):
        if self._scan is None or not self._scan.can_patch:
            return
        if self._update_state is not None and self._update_state.blocks:
            return
        if self._running:
            return
        if not self.firmware_is_settled():
            self.set_firmware_choice(self.ask_firmware())
            if not self.firmware_is_settled():
                return
        ready, why = self.patch_ready()
        if not ready:
            if why:
                QMessageBox.information(self, "Not yet", why)
            return
        names = _and_list([item.name for item in self._scan.chosen])
        untested = ""
        if self._untested():
            untested = (f"{UNTESTED_LINE} The files were read and the patch "
                        f"site was found in them, which is the check that "
                        f"decides whether the fix fits.\n\n")
        answer = QMessageBox.question(
            self, "Apply the fix",
            f"{names} on the console will be replaced.\n\n"
            f"{untested}"
            f"Your original files are copied to the Desktop first and are put "
            f"back automatically if anything goes wrong. Close the game "
            f"completely before continuing: it is the running binary.\n\n"
            f"Do not switch the console off while this is happening.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return

        host = self.connection.host
        report = self._scan
        tool = self._scetool()
        self._writing = True
        self._read_back_wanted = False
        self._patch.setEnabled(False)
        self._rescan.setEnabled(False)
        self._back.setEnabled(False)
        self._set_busy(True, "Backing up your files")

        open_writer = self._writer
        context = self.patch_context()
        collect = self.patch_extras

        def work(control):
            workdir = tempfile.mkdtemp(prefix="ps3tools-extra-")
            try:
                with open_writer(host) as writer:
                    return flow.patch(writer, tool, report,
                                      progress=control.progress,
                                      context=context,
                                      extra_files=collect(writer, workdir))
            finally:
                shutil.rmtree(workdir, ignore_errors=True)

        task = self.submit(work)
        task.progress.connect(self._on_progress)
        task.finished.connect(self._on_patched)
        task.failed.connect(self._on_failed)
        task.done.connect(self._finished_writing)
        self._task = task

    def _finished_writing(self):
        self._writing = False
        self._task = None
        if self._read_back_wanted:
            self._read_back_wanted = False
            self._reading_back = True
            if self.start_scan() is not None:
                return
            self._reading_back = False
            self._read_back_failed("")
        self._restoring = False
        self._back.setEnabled(True)
        self._rescan.setEnabled(True)
        self._restore.setEnabled(True)
        self._set_busy(False)

    def _on_patched(self, result):
        lines = []
        if result.changed:
            lines.append(f"Changed in {result.title_id}: "
                         + ", ".join(result.changed) + ".")
            lines.append(f"Your original files are in {result.folder}. Keep "
                         f"them: they are the only way back.")
            lines.append("The patched files are re-signed with the original "
                         "NPDRM control block and application type, so they "
                         "boot the way the originals did and do not need any "
                         "extra custom firmware controls switched on. If one "
                         "of them does not start, put the originals back: "
                         "they are the only way to undo this.")
        if result.error:
            lines.append(result.error)
        if result.restored:
            lines.append("Put back: " + ", ".join(result.restored) + ".")
        lines.extend(result.notes)
        message = "\n\n".join(line for line in lines if line)
        worked = bool(result.ok and result.changed)
        if worked:
            self._patch_message = message
        else:
            self._patch_message = ""
        self._detail.setText(message)
        self.status_message.emit(
            "Finished" if result.ok else "Nothing was changed")
        if worked:
            self.event_noted.emit(f"{self.title} applied")
        self._read_back_wanted = worked

    def _show_success(self):
        self._success_heading.setText(SUCCESS_HEADING)
        self._success_body.setText(SUCCESS_BODY)
        self._paint_success()
        self._success.show()

    def _hide_success(self):
        self._success.hide()

    def _read_back_failed(self, reason=""):
        self._scan = None
        self._location = None
        self._patch.setEnabled(False)
        self._hide_success()
        self._hide_update()
        self._hide_verdict()
        self._files.clear()
        self._files.setVisible(False)
        self._filler.setVisible(True)
        lines = [
            "The fix was applied, but the console could not be read back "
            "afterwards to confirm it. That is not the same as the fix having "
            "failed: the files named above were written, and your original "
            "files are where the message above says they are.",
            "Press Scan again once the console is answering, and this screen "
            "will show the state of the files as they are now."]
        if reason:
            lines.append(f"What the console said: {reason}")
        self._detail.setText(self._compose("\n\n".join(lines)))
        self.status_message.emit("Applied, but not read back")

    def _installed_version(self):
        installation = getattr(self._location, "installation", None)
        return getattr(installation, "tu_version", None)

    def _update_words(self, check):
        name = self.config.get("short", self.config.get("name", self.title))
        if check.verdict == flow.UPDATE_DIFFERS:
            return (
                "This copy of the game is not the version the fix was "
                "checked on",
                f"The fix for {name} was checked on update {check.verified}, "
                f"and this console has update {check.installed} installed. "
                f"The change it makes is at one exact place inside the game's "
                f"files, and that place moves between versions, so applying "
                f"it to a different version is how an install stops "
                f"starting.\n\n"
                f"Nothing is wrong with your console or your game, and "
                f"nothing has been changed. Install update "
                f"{check.verified} for {name}, come back here and press Scan "
                f"again, and the fix will be offered normally.")
        return (
            "This program could not tell which version of the game is "
            "installed",
            f"The fix for {name} was checked on update {check.verified}. The "
            f"console did not give up the version it has installed, so this "
            f"program cannot confirm you are on that one.\n\n"
            f"Nothing is wrong with your game. The files themselves are read "
            f"and checked before anything is written, and a version the fix "
            f"does not fit is refused at that point, so the fix is still "
            f"offered. If you know the game has not been updated, install "
            f"update {check.verified} first.")

    def _show_update(self, check):
        if check is None or check.verdict in (flow.UPDATE_MATCHES,
                                              flow.UPDATE_NOT_ESTABLISHED):
            self._hide_update()
            return
        heading, body = self._update_words(check)
        self._update_heading.setText(heading)
        self._update_body.setText(body)
        self._paint_update()
        self._update.show()

    def _hide_update(self):
        self._update.hide()

    def _paint_update(self):
        accent = self._colour_name("warn") or self._colour_name("text")
        surface = self._colour_name("surface_alt") or self._colour_name("surface")
        text = self._colour_name("text")
        if not (accent and surface and text):
            return
        self._update.setStyleSheet(
            f"QFrame#updatenotice {{ background-color: {surface};"
            f" border: 1px solid {accent};"
            f" border-left: 6px solid {accent};"
            f" border-radius: 6px; }}")
        self._update_heading.setStyleSheet(f"color: {accent}; border: none;")
        self._update_body.setStyleSheet(f"color: {text}; border: none;")

    def _on_open_updates(self):
        if not self.can_leave():
            return
        if _listening(self, "request_tool"):
            self.request_tool.emit("updates", self.title_key)
            return
        self.request_home.emit()

    def _refresh_restore(self, title_id):
        found = bool(title_id) and bool(self._backups(title_id))
        self._restore.setEnabled(found)
        self._restore.setToolTip(
            "" if found else
            f"There is no backup of {title_id or 'this game'} on this "
            f"computer. Every time this program applies the fix it copies "
            f"your original files to a folder called "
            f"\u201c{backups.FOLDER_NAME}\u201d on the Desktop first.")

    def _backups(self, title_id):
        return backups.find(title_id, root=self._backup_root)

    def _choose_backup(self, found):
        if len(found) == 1:
            return found[0]
        labels = [item.label for item in found]
        chosen, agreed = QInputDialog.getItem(
            self, "Which backup?",
            "There is more than one backup of this game. The most recent is "
            "at the top.", labels, 0, False)
        if not agreed:
            return None
        return found[labels.index(chosen)] if chosen in labels else None

    def _backup_contents(self, checks):
        lines = []
        for row in checks:
            when = row["modified"].strftime("%d %B %Y at %H:%M") \
                if row["modified"] else "date unknown"
            state = ("checked and unchanged" if row["ok"]
                     else row["reason"] or "cannot be checked")
            lines.append(f"    {row['name']}  -  {_human(row['size'])}  -  "
                         f"{when}  -  {state}")
        return "\n".join(lines)

    def _confirm_restore(self, chosen, checks):
        return QMessageBox.question(
            self, "Put the originals back",
            f"These files will be copied back onto the console, over the "
            f"patched ones:\n\n{self._backup_contents(checks)}\n\n"
            f"They are from {chosen.folder}, taken on {chosen.taken_text}, "
            f"and every one of them has been checked against the record "
            f"written when the copy was made.\n\n"
            f"This is safe. Your backup is not changed by this and you can "
            f"apply the fix again afterwards whenever you like. Close the "
            f"game completely before continuing.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

    def _say_restore(self, text, status=""):
        self._restore_message = text
        self._detail.setText(self._compose(self._scan_text))
        self.status_message.emit(status or "Nothing has been put back")

    def _on_restore(self):
        if self._writing or self._reading_back:
            return
        title_id = (self._scan.title_id if self._scan is not None
                    else (self._location.title_id if self._location else ""))
        if not title_id:
            self._say_restore(
                "This program does not know yet which game is on the console, "
                "so it cannot tell which backup belongs to it. Press Scan "
                "again first. Nothing has been sent to the console.")
            return

        if not os.path.isdir(backups.root_folder(self._backup_root)):
            self._say_restore(
                f"There are no backups on this computer yet, so there is "
                f"nothing to put back.\n\n"
                f"Every time this program applies the fix it copies your "
                f"original files to a folder called "
                f"\u201c{backups.FOLDER_NAME}\u201d on the Desktop first. "
                f"That folder is not there, which means the fix has not been "
                f"applied from this computer. Nothing has been changed.")
            return

        found = self._backups(title_id)
        if not found:
            self._say_restore(
                f"There is no backup of {title_id} on this computer, so there "
                f"is nothing to put back for this game.\n\n"
                f"The backups this program makes are in a folder called "
                f"\u201c{backups.FOLDER_NAME}\u201d on the Desktop, and each "
                f"one is named after the game it came from. If you made a "
                f"backup on another computer, copy that folder into this one "
                f"and press this again. Nothing has been changed.")
            return

        chosen = self._choose_backup(found)
        if chosen is None:
            return

        reason = flow.restore_refusal(chosen, title_id)
        if reason:
            self._say_restore(reason, "Nothing has been put back")
            return

        checks = backups.verify(chosen)
        if not self._confirm_restore(chosen, checks):
            return

        host = self.connection.host
        self._writing = True
        self._restoring = True
        self._read_back_wanted = False
        self._restored_ok = False
        self._patch.setEnabled(False)
        self._rescan.setEnabled(False)
        self._restore.setEnabled(False)
        self._back.setEnabled(False)
        self._hide_success()
        self._hide_update()
        self._set_busy(True, "Putting your original files back")

        open_writer = self._writer

        def work(control):
            with open_writer(host) as writer:
                return flow.restore(writer, chosen, title_id,
                                    progress=control.progress)

        task = self.submit(work)
        task.progress.connect(self._on_progress)
        task.finished.connect(self._on_restored)
        task.failed.connect(self._on_failed)
        task.done.connect(self._finished_writing)
        self._task = task

    def _on_restored(self, result):
        lines = []
        if result.restored:
            lines.append("Put back: " + ", ".join(result.restored) + ".")
            lines.append(
                "Each file was read back off the console afterwards and came "
                "back matching the backup, so this is confirmed rather than "
                "assumed.")
            lines.append(
                f"Your backup in {result.folder} has not been changed. You "
                f"can apply the fix again whenever you like.")
        if result.error:
            lines.append(result.error)
        lines.extend(result.notes)
        message = "\n\n".join(line for line in lines if line)
        worked = bool(result.ok and result.restored)
        self._restore_message = message
        if worked:
            self._patch_message = ""
        self._restored_ok = worked
        self._detail.setText(message)
        self.status_message.emit(
            "The originals are back on the console" if worked
            else "Nothing has been put back")
        self._read_back_wanted = worked

    def _compose(self, text):
        return "\n\n".join(
            line for line in (self._restore_message, self._patch_message, text)
            if line)

    def _on_progress(self, event):
        if not isinstance(event, dict):
            return
        self._stage.setText(event.get("message", ""))
        sent, size = event.get("bytes"), event.get("of")
        if sent and size:
            self._bar.setRange(0, 100)
            self._bar.setValue(int(100 * sent / size))
            self._show_count(
                f"{int(100 * sent / size)}%  -  "
                f"{_human(sent)} of {_human(size)}")
            return
        total = event.get("total") or 0
        done = event.get("done") or 0
        if total:
            self._bar.setRange(0, total)
            self._bar.setValue(done)
            self._show_count(f"{done} of {total}")

    def _show_count(self, text):
        self._count.setText(text)
        self._paint_count()
        self._count.setVisible(bool(text))

    def _on_failed(self, message):
        self._task = None
        self._rescan.setEnabled(True)
        self._restore.setEnabled(True)
        self._patch.setEnabled(False)
        if self._reading_back:
            self._read_back_failed(message)
            return
        if self._restoring:
            self._restore_message = (
                f"Putting the originals back stopped: {message}. Your backup "
                f"folder has not been changed and is still complete. Check "
                f"the console is switched on with webMAN running, then press "
                f"Put the originals back again: doing it a second time is "
                f"safe.")
            self._detail.setText(self._compose(self._scan_text))
            self.status_message.emit("Stopped")
            return
        if self._writing:
            self._detail.setText(
                f"Something went wrong that this program did not expect: "
                f"{message}. Nothing has been changed on the console.")
        else:
            self._show_state(
                "error", "This program stopped with a fault of its own",
                "Something went wrong here that this program did not expect, "
                "so it stopped. Nothing has been read from your game and "
                "nothing has been changed on the console.",
                f"What went wrong: {message}")
        self.status_message.emit("Stopped")

    def _on_back(self):
        if self.can_leave():
            self.request_home.emit()

    def _set_busy(self, busy, message=""):
        self._bar.setVisible(busy)
        if message:
            self._stage.setText(message)
        if not busy:
            self._stage.setText("")
            self._show_count("")
        self.busy_changed.emit(busy)

    def _paint_patch_button(self):
        accent = self._colour_name("accent")
        on_accent = self._colour_name("accent_text")
        border = self._colour_name("border")
        dim = self._colour_name("text_dim")
        surface = self._colour_name("surface_alt")
        if not (accent and on_accent and border and dim and surface):
            return
        self._patch.setStyleSheet(
            f"QPushButton {{ background: {accent}; color: {on_accent};"
            f" border: 1px solid {accent}; border-radius: 7px;"
            f" padding: 6px 18px; font-weight: 600; }}"
            f"QPushButton:hover {{ border: 1px solid {on_accent}; }}"
            f"QPushButton:disabled {{ background: {surface}; color: {dim};"
            f" border: 1px solid {border}; font-weight: 400; }}")

    def _colour_name(self, token):
        try:
            return self.theme.colour(token)
        except (AttributeError, NotImplementedError, KeyError):
            return ""

    def _colour(self, token):
        try:
            name = self.theme.colour(token)
        except (AttributeError, NotImplementedError, KeyError):
            return None
        return QBrush(QColor(name)) if name else None

    def _repaint(self):
        self._paint_patch_button()
        self._paint_count()
        if self._notices:
            self._paint_notice()
        if not self._success.isHidden():
            self._paint_success()
        if not self._update.isHidden():
            self._paint_update()
        if not self._running_notice.isHidden():
            self._paint_running()
        if not self._verdict_line.isHidden():
            self._paint_verdict()
        if self._writing:
            return
        if self._panel_token:
            self._paint_state()
        if self._scan is not None:
            self._on_scanned((self._location, self._scan, self._where.text()))


def _release_label(title_id):
    return f"{title_id} in {titles.usrdir_for(title_id)}"


def _folder_title_id(typed):
    parts = [part for part in str(typed or "").replace("\\", "/").split("/")
             if part]
    if parts and parts[-1].upper() == "USRDIR":
        parts = parts[:-1]
    if not parts:
        return ""
    if [part.lower() for part in parts[:-1]] != \
            GAME_FOLDER.strip("/").split("/"):
        return ""
    return titles.normalise(parts[-1])


class _TypedRelease:
    untested = True
    verified = False
    tu_version = None

    def __init__(self, title_id):
        self.title_id = title_id


def _typed_location(lister, folder):
    title_id = _folder_title_id(folder)
    try:
        lister.list_dir(titles.usrdir_for(title_id) + "/")
    except Exception as exc:                                # noqa: BLE001
        location = flow.Location(
            TYPED_MISSING, [title_id],
            reason=f"{exc.__class__.__name__}: {exc}")
    else:
        location = flow.Location(flow.READY, [title_id],
                                 installation=_TypedRelease(title_id))
    location.typed_path = folder
    return location


def _scan_console(host, title_key, tool, open_lister, open_writer, progress,
                  control, extras=None, wanted="", folder=""):
    progress({"stage": "find",
              "message": ("reading the folder you gave" if folder
                          else "looking for the game on the console"),
              "done": 0, "total": 1})
    detector = detect.find_installations if detect is not None else None
    extra = {}
    with open_lister(host) as lister:
        if folder:
            location = _typed_location(lister, folder)
        else:
            location = flow.locate(lister, title_key, detector=detector,
                                   wanted=wanted)
        if extras is not None:
            extra = extras(lister) or {}

    if control.cancelled:
        return None, None, "", extra
    if not location.ready:
        return location, None, "", extra

    if len(location.title_ids) > 1 and not wanted:
        return location, None, "", extra
    title_id = location.title_id
    with open_writer(host) as writer:
        report = flow.scan(writer, tool, title_id, progress=progress,
                           title_key=title_key)
    return location, report, _release_label(title_id), extra


EBOOT_MODS = (
    "This fix changes EBOOT.BIN. If you have mods installed, put the original "
    "stock EBOOT.BIN back on the console first, patch it here, then add your "
    "mods back to the patched EBOOT.BIN.")
EBOOT_MODS_ACTION = "This tool will refuse to patch a modified EBOOT.BIN."


@register
class BlackOpsTwoPatcher(PatcherScreen):
    title_key = "bo2"
    key = "bo2"
    title = "Black Ops II patch"
    blurb = ("Stops the freeze that happens whenever a PSN session becomes "
             "active.")
    tile = "B2"
    order = 10
    NOTICES = (
        (EBOOT_MODS, EBOOT_MODS_ACTION, "warn"),
    )


@register
class ModernWarfareThreePatcher(PatcherScreen):
    title_key = "mw3"
    key = "mw3"
    title = "Modern Warfare 3 patch"
    blurb = ("Stops multiplayer lobbies dropping you back to the menu on a "
             "newer PSN account.")
    tile = "M3"
    order = 20


ACCOUNT_LINE = ("The fix will be tied to {label}. It reads that account's own "
                "identity, so if you sign in with a different PSN account "
                "afterwards, run this again.")

ACCOUNT_CHOICE = ("There are {count} accounts on this console. You will be "
                  "asked which one is signed in before anything is written, "
                  "with the one that signed in most recently offered first.")

CAUTION = (
    "Only apply this if your rank actually resets. Accounts made before late "
    "2018 already work, and this fix would give them an identity the server "
    "does not hold.")
CAUTION_ACTION = "If your progress saves, leave this alone."

CONFIRM = "My rank resets to 1 every time I play"

ACCOUNT_MISSING = (
    "No account on this console has an np_cache.dat yet. That file is written "
    "the first time an account signs in to PSN, and the fix reads the account "
    "ID out of it. Sign in to PSN once on the console and run this again.")

ACCOUNT_UNREADABLE = (
    "np_cache.dat is on this console and would not come off it, so the fix "
    "has no account ID to work from. Signing in to PSN again will not change "
    "this. What went wrong:")

ACCOUNT_NO_ID = (
    "np_cache.dat came off this console and the fix could not read an account "
    "ID out of it. What the file says:")


MW2_CREDIT_WORDS = "The Modern Warfare 2 fix is built from work by Jakes625."
MW2_CREDIT_LINK = "https://github.com/jacob-schroeder/IW4-Binaries"


@register
class ModernWarfareTwoPatcher(PatcherScreen):
    title_key = "mw2"
    key = "mw2"
    title = "Modern Warfare 2 stats fix"
    blurb = ("Stops multiplayer showing level 1 and keeping nothing on a "
             "newer PSN account.")
    tile = "M2"
    order = 40
    CREDIT = (MW2_CREDIT_WORDS, MW2_CREDIT_LINK)

    BACKGROUND = (
        ("The identity the server holds you under is in the reply the game "
         "reads when it signs in, so the fix uses that rather than working "
         "one out. Where the reply carries no identity, the game is left to "
         "do exactly what it did before.",
         "An account that already works is handed the identity it already "
         "had, so this is not a fix that can be applied to the wrong "
         "account."),
        (f"{MW2_CREDIT_WORDS} His releases carry about twenty security "
         f"patches and a script compiler as well; none of that is in this "
         f"program, which applies the stats fix and nothing else.",
         f"His work is at {MW2_CREDIT_LINK}."),
    )


@register
class BlackOpsOnePatcher(PatcherScreen):
    title_key = "bo1"
    key = "bo1"
    title = "Black Ops 1 stats fix"
    blurb = ("Stops multiplayer opening at rank 1 on a PSN account made after "
             "2018.")
    tile = "B1"
    CONFIRM_WITH = CONFIRM

    NOTICES = (
        (CAUTION, CAUTION_ACTION, "warn"),
    )

    BACKGROUND = (
        ("If you cannot find a public match, the map packs are the cause "
         "rather than this fix. Black Ops 1 will not place you in a public "
         "game while its map packs are installed. Renaming or removing them "
         "lets matchmaking work again. This has been confirmed on two "
         "consoles.",
         "This is being looked into, and the aim is a fix that leaves the "
         "map packs alone."),
    )
    order = 30

    def __init__(self, services, parent=None):
        super().__init__(services, parent)
        self._users = []
        self._all_users = []
        self._user = None
        self._account_problem = ""

    def scan_extras(self, lister):
        try:
            return {"users": npcache.users(lister)}
        except npcache.NoAccount as exc:
            return {"users": [], "problem": str(exc)}

    def on_scan_extras(self, extras):
        if not extras:
            return
        self._all_users = list(extras.get("users") or [])
        self._users = npcache.with_cache(self._all_users)
        self._user = self._users[0] if len(self._users) == 1 else None
        self._account_problem = extras.get("problem", "")

    def patch_ready(self):
        if self._account_problem:
            return False, self._account_problem
        if not self._users:
            return False, self._no_account_words()
        if len(self._users) == 1:
            self._user = self._users[0]
            return True, ""
        labels = [person.label for person in self._users]
        chosen, said_yes = QInputDialog.getItem(
            self, "Which account is signed in?",
            "The fix reads the identity of the account signed in on the "
            "console. There is more than one account here.\n\nThe one that "
            "signed in most recently is first and is already selected. If "
            "you pick the wrong one the fix will do nothing, and running it "
            "again with the right one puts it right.",
            labels, 0, False)
        if not said_yes:
            return False, ""
        self._user = self._users[labels.index(chosen)]
        return True, ""

    def patch_context(self):
        return {}

    def content_id(self):
        if self._scan is None:
            return ""
        for item in self._scan.files:
            if item.site is not None and item.content_id:
                return item.content_id
        return ""

    def patch_extras(self, writer, workdir):
        if self._user is None:
            raise npcache.NoAccount(ACCOUNT_MISSING)
        content_id = self.content_id()
        if not content_id:
            raise npcache.NoAccount(
                "the content ID could not be read off the multiplayer "
                "binary, and the copy has to go in the folder that names, so "
                "nothing has been written.")
        raw = npcache.read_for(writer, self._user.folder)
        npcache.account_id(raw)
        return (npcache.place(writer, content_id, raw, workdir),)

    def next_step_words(self):
        return ("If the game files have already been modified, for example by "
                "a mod menu that replaces the eboot, this tool will not touch "
                "them. Put the stock files back on the console first, run "
                "this fix on those, and then apply your own changes again on "
                "top of the patched files.")

    def _no_account_words(self):
        if npcache.none_have_the_file(self._all_users):
            return ACCOUNT_MISSING
        stuck = npcache.why_unreadable(self._all_users)
        if stuck:
            return ACCOUNT_UNREADABLE + "\n\n" + "\n".join(stuck)
        empty = npcache.why_no_account_id(self._all_users)
        if empty:
            return ACCOUNT_NO_ID + "\n\n" + "\n".join(empty)
        return ACCOUNT_MISSING

    def _plan(self, report):
        lines = super()._plan(report)
        if not writing_anything(report):
            return lines
        if self._account_problem:
            lines.append(self._account_problem)
        elif not self._users:
            lines.append(self._no_account_words())
        elif self._user is not None:
            lines.append(ACCOUNT_LINE.format(label=self._user.label))
        else:
            lines.append(ACCOUNT_CHOICE.format(count=len(self._users)))
        return lines


def writing_anything(report):
    return bool(report is not None and report.chosen)
