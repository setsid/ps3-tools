from PySide6.QtCore import QEvent, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QFontMetrics
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from .. import update
from .widgets import mix

NOTES_LIMIT = 420

DOWNLOADING = "Downloading. This does not replace the running program."

NO_ASSET = ("This release has no Windows download. Open the release page to "
            "see what is in it.")


def first_line(notes, limit=NOTES_LIMIT):
    for line in (notes or "").splitlines():
        line = " ".join(line.split())
        line = line.lstrip("#*->+ ").strip()
        if line:
            return line[:limit]
    return ""


class UpdateBanner(QWidget):
    checked = Signal(object)
    shown = Signal()
    dismissed = Signal()
    downloaded = Signal(object)

    def __init__(self, services, parent=None, fetcher=None, downloader=None,
                 opener=None, compact=True):
        super().__init__(parent)
        self.services = services
        self.theme = services.theme
        self.settings = services.settings
        self._fetcher = fetcher
        self._downloader = downloader
        self._opener = opener or self._open_url
        self.compact = bool(compact)
        self.release = None
        self._task = None
        self._downloading = False
        self._dismissed = False
        self._result = None
        self._message = ""
        self._status_full = ""
        self._eliding = False

        self.setObjectName("updateBanner")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred,
                           QSizePolicy.Policy.Fixed)

        column = QVBoxLayout(self)
        column.setContentsMargins(14, 6, 10, 6)
        column.setSpacing(2)

        row = QHBoxLayout()
        row.setSpacing(8)

        self.message = QLabel("")
        message_font = QFont(self.font())
        message_font.setWeight(QFont.Weight.DemiBold)
        self.message.setFont(message_font)
        self.message.setWordWrap(False)
        self.message.setMinimumWidth(1)
        self.message.setSizePolicy(QSizePolicy.Policy.Ignored,
                                   QSizePolicy.Policy.Fixed)
        self.message.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.message, 1)

        self.download_button = QPushButton(
            "Download" if self.compact else "Download to Desktop")
        self.download_button.setObjectName("updateDownload")
        self.download_button.clicked.connect(self.download)
        row.addWidget(self.download_button)

        self.page_button = QPushButton("Release page")
        self.page_button.clicked.connect(self.open_release_page)
        row.addWidget(self.page_button)

        self.folder_button = QPushButton("Open the folder")
        self.folder_button.clicked.connect(self.open_folder)
        self.folder_button.setVisible(False)
        row.addWidget(self.folder_button)

        self.dismiss_button = QPushButton("×")
        self.dismiss_button.setObjectName("updateDismiss")
        self.dismiss_button.setToolTip("Dismiss")
        self.dismiss_button.setFixedWidth(28)
        self.dismiss_button.clicked.connect(self.dismiss)
        row.addWidget(self.dismiss_button)
        column.addLayout(row)

        self.status = QLabel("")
        self.status.setWordWrap(False)
        self.status.setMinimumWidth(1)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored,
                                  QSizePolicy.Policy.Fixed)
        self.status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.setVisible(False)
        column.addWidget(self.status)

        self.message.installEventFilter(self)
        self.status.installEventFilter(self)

        self.theme.changed.connect(self._apply_theme)
        self._apply_theme()
        self._sync_actions()
        self.setVisible(False)

    def _apply_theme(self):
        colour = self.theme.colour
        accent, ink = colour("accent"), colour("accent_text")
        raised = mix(accent, ink, 0.18)
        hovered = mix(accent, ink, 0.32)
        edge = mix(accent, ink, 0.45)
        faded = mix(accent, ink, 0.55)
        self.setStyleSheet(f"""
#updateBanner {{ background: {accent}; border: 0; }}
#updateBanner QLabel {{ color: {ink}; background: transparent; }}
#updateBanner QPushButton {{
    background: {raised}; color: {ink};
    border: 1px solid {edge}; border-radius: 6px; padding: 3px 10px;
}}
#updateBanner QPushButton:hover {{ background: {hovered}; }}
#updateBanner QPushButton:pressed {{ background: {edge}; }}
#updateBanner QPushButton:disabled {{
    background: transparent; color: {faded}; border-color: {faded};
}}
#updateBanner QPushButton#updateDownload {{
    background: {ink}; color: {accent};
    border: 1px solid {ink}; font-weight: 600;
}}
#updateBanner QPushButton#updateDownload:hover {{
    background: {mix(ink, accent, 0.12)};
}}
#updateBanner QPushButton#updateDownload:disabled {{
    background: transparent; color: {faded}; border-color: {faded};
}}
#updateBanner QPushButton#updateDismiss {{
    background: transparent; border-color: transparent;
    font-weight: 600; padding: 3px 0;
}}
#updateBanner QPushButton#updateDismiss:hover {{ background: {raised}; }}
""")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.Resize
                and watched in (self.message, self.status)):
            self._elide()
        return super().eventFilter(watched, event)

    def _elide(self):
        if self._eliding:
            return
        self._eliding = True
        try:
            self._elide_now()
        finally:
            self._eliding = False

    def _elide_now(self):
        for label, text in ((self.message, self._message),
                            (self.status, self._status_full)):
            width = label.width()
            if width <= 0:
                label.setText(text)
                continue
            label.setText(QFontMetrics(label.font()).elidedText(
                text, Qt.TextElideMode.ElideRight, width))

    def message_text(self):
        return self._message

    def status_text(self):
        return self._status_full

    def _set_message(self, text):
        self._message = text
        self._elide()

    def _say(self, text):
        self._status_full = text
        if self.compact:
            self._set_message(text)
        else:
            self.status.setVisible(bool(text))
        self._elide()
        self.updateGeometry()

    def start_check(self, force=False, whatever_the_setting=False):
        if self._task is not None:
            return None
        if self._dismissed and not force and not whatever_the_setting:
            return None
        settings = self.settings
        fetcher = self._fetcher

        def work(control):
            return update.check(settings, fetcher=fetcher, force=force,
                                whatever_the_setting=whatever_the_setting)

        task = self.services.submit(work)
        self._task = task
        self._downloading = False
        task.finished.connect(self._checked)
        task.failed.connect(lambda _message: self._checked(None))
        task.done.connect(self._task_done)
        return task

    def _task_done(self):
        self._task = None
        self._downloading = False
        self._sync_actions()

    def _checked(self, release):
        if release is not None:
            self.show_release(release)
        self.checked.emit(release)

    def reassert(self):
        if self.release is None or self._dismissed:
            return False
        self.setVisible(True)
        return True

    def show_release(self, release):
        self.release = release
        self._dismissed = False
        self._result = None
        self._status_full = ""
        self.status.setVisible(False)
        self._set_message(self.release_line(release))
        self._sync_actions()
        self.setVisible(True)
        self.shown.emit()

    def release_line(self, release):
        line = f"{release.summary()}."
        if not release.asset_url:
            return f"{line} {NO_ASSET}"
        notes = first_line(release.notes)
        return f"{line}  {notes}" if notes else line

    def _sync_actions(self):
        release = self.release
        has_asset = bool(release is not None and release.asset_url)
        saved = bool(self._result is not None and self._result.ok)
        self.download_button.setVisible(release is not None and not saved)
        self.download_button.setEnabled(
            has_asset and not saved and not self._downloading)
        self.download_button.setToolTip("" if has_asset else NO_ASSET)
        self.page_button.setVisible(
            bool(release is not None and release.page_url))
        self.folder_button.setVisible(
            bool(self._result is not None and self._result.path))

    def download(self):
        if self.release is None or self._task is not None:
            return None
        if not self.release.asset_url:
            return None
        release = self.release
        downloader = self._downloader
        self._downloading = True
        self._say(DOWNLOADING)

        def work(control):
            return update.download(release, fetcher=downloader)

        task = self.services.submit(work)
        self._task = task
        task.finished.connect(self._download_finished)
        task.failed.connect(self._download_failed)
        task.done.connect(self._task_done)
        self._sync_actions()
        return task

    def _download_finished(self, result):
        self._result = result
        self._downloading = False
        self.downloaded.emit(result)
        self._say(result.detail)
        self._sync_actions()

    def _download_failed(self, message):
        self._result = None
        self._downloading = False
        self._say("The download did not finish. Fetch it from the release "
                  "page in your browser instead.")
        self._sync_actions()

    def open_release_page(self):
        if self.release is not None and self.release.page_url:
            return self._opener(self.release.page_url)
        return False

    def open_folder(self):
        result = self._result
        folder = result.folder if result is not None else ""
        if not folder:
            folder = update.target_folder()
        return self._opener(QUrl.fromLocalFile(folder).toString())

    def dismiss(self):
        self._dismissed = True
        self.setVisible(False)
        self.dismissed.emit()

    @staticmethod
    def _open_url(url):
        return QDesktopServices.openUrl(QUrl(url))
