import datetime
import os
import platform
import sys
import tempfile
import threading
import traceback
from collections import deque
from urllib.parse import quote

from ps3diag import config, redaction

from . import APP_NAME, FULL_NAME, VERSION

SUPPORT_ADDRESS = "setsid.research@proton.me"

BREADCRUMB_LIMIT = 50

FILE_STEM = APP_NAME.replace(" ", "-")

WHAT_HAPPENED = (
    "{name} has stopped unexpectedly. Whatever you were doing did not finish, "
    "and anything not already saved has been lost. Your PS3 has not been "
    "changed by this.")

NOTHING_SENT = (
    "Nothing has been sent anywhere. This program does not report crashes by "
    "itself and never contacts anything except the console you point it at. "
    "If you would like this looked at, email the file yourself with it "
    "attached.")

REDACTED_NOTE = (
    "Console identifiers have been replaced with placeholders in the file "
    "before it was written, the same way the diagnostic zip does it. That "
    "covers the IDPS, the PSID, MAC addresses, and account and sign-in IDs.")

REDACTION_FAILED = (
    "The report body was withheld.\n\n"
    "Redaction failed while this file was being written, and the identifiers "
    "in the report could not be replaced. Writing it unredacted would have put "
    "console identifiers in a file meant to be emailed, so the body was "
    "dropped instead. The exception type is above; there is nothing else to "
    "recover from here.")

_breadcrumbs = deque(maxlen=BREADCRUMB_LIMIT)
_lock = threading.Lock()

_handling = False


def note(action):
    try:
        text = str(action)
    except Exception:
        text = "<action could not be described>"
    try:
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
    except Exception:
        stamp = "--:--:--"
    with _lock:
        _breadcrumbs.append(f"{stamp}  {text}")


def breadcrumbs():
    with _lock:
        return list(_breadcrumbs)


def clear():
    with _lock:
        _breadcrumbs.clear()


def _pyside_version():
    try:
        import PySide6
        return PySide6.__version__
    except Exception:
        return "not available"


def _qt_version():
    try:
        from PySide6.QtCore import qVersion
        return qVersion()
    except Exception:
        return "not available"


def environment():
    lines = [
        f"Application: {FULL_NAME} {VERSION}",
        f"Frozen build: {'yes' if getattr(sys, 'frozen', False) else 'no'}",
    ]
    try:
        lines.append(f"OS:          {platform.platform()}")
    except Exception:
        lines.append(f"OS:          {sys.platform}")
    lines.append(f"Python:      {platform.python_version()} "
                 f"({platform.python_implementation()})")
    lines.append(f"PySide6:     {_pyside_version()}")
    lines.append(f"Qt:          {_qt_version()}")
    return lines


def _traceback_text(exc_type, exc_value, exc_tb):
    try:
        lines = traceback.format_exception(exc_type, exc_value, exc_tb)
        text = "".join(lines).strip()
        if text:
            return text
    except Exception:
        pass
    try:
        name = getattr(exc_type, "__name__", None) or repr(exc_type)
    except Exception:
        name = "unknown exception"
    return (f"{name}\n\n"
            f"The traceback could not be formatted. The exception did not "
            f"survive being turned into text.")


def compose(exc_type=None, exc_value=None, exc_tb=None, thread_name=None):
    try:
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        stamp = "unknown"
    parts = [f"{FULL_NAME} crash report",
             f"Written: {stamp}",
             ""]
    parts.extend(environment())
    if thread_name:
        parts.append(f"Thread:      {thread_name}")
    parts.extend(["", "-- recent actions " + "-" * 57, ""])
    trail = breadcrumbs()
    if trail:
        parts.extend(trail)
    else:
        parts.append("(nothing was recorded)")
    parts.extend(["", "-- traceback " + "-" * 62, ""])
    parts.append(_traceback_text(exc_type, exc_value, exc_tb))
    parts.append("")
    return "\n".join(parts)


def redacted(text):
    try:
        cleaned, _findings = redaction.redact(text)
    except Exception as exc:
        header = (f"{FULL_NAME} crash report\n\n"
                  f"Redaction error: {exc.__class__.__name__}\n\n")
        return header + REDACTION_FAILED + "\n", False
    return cleaned, True


def candidate_dirs(settings=None):
    paths = []
    try:
        configured = (settings or {}).get("output_dir") or ""
    except Exception:
        configured = ""
    if configured:
        paths.append(configured)
    for finder in (config.desktop_dir, config.user_dir, tempfile.gettempdir):
        try:
            found = finder()
        except Exception:
            continue
        if found:
            paths.append(found)
    return paths


def filename(when=None):
    when = when or datetime.datetime.now()
    return f"{FILE_STEM}-crash-{when.strftime('%Y%m%d-%H%M%S')}.txt"


def write_log(text, settings=None, directory=None):
    body, _ok = redacted(text)
    name = filename()
    targets = [directory] if directory else candidate_dirs(settings)
    for folder in targets:
        path = os.path.join(folder, name)
        try:
            os.makedirs(folder, exist_ok=True)
            with open(path, "w", encoding="utf-8", errors="replace") as handle:
                handle.write(body)
            return path
        except (OSError, ValueError, TypeError):
            continue
    return None


def mailto_url(path=None):
    subject = f"{FULL_NAME} {VERSION} crash report"
    where = path or "(the log file could not be written)"
    body = ("Something went wrong in the program.\n\n"
            f"The log file is at:\n{where}\n\n"
            "Please attach that file to this email before sending it. "
            "Nothing was sent automatically.\n\n"
            "What I was doing at the time:\n")
    return (f"mailto:{quote(SUPPORT_ADDRESS, safe='@')}"
            f"?subject={quote(subject, safe='')}"
            f"&body={quote(body, safe='')}")


def ensure_application():
    try:
        from PySide6.QtWidgets import QApplication
    except Exception:
        return None
    try:
        existing = QApplication.instance()
        if existing is not None:
            return existing
        if threading.current_thread() is not threading.main_thread():
            return None
        return QApplication(sys.argv[:1] or [FILE_STEM])
    except Exception:
        return None


def build_dialog(path=None, parent=None, report=None):
    from PySide6.QtCore import Qt, QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel,
                                   QPlainTextEdit, QVBoxLayout)

    dialog = QDialog(parent)
    dialog.setWindowTitle(f"{APP_NAME} has stopped")
    dialog.setMinimumWidth(520)

    rows = QVBoxLayout(dialog)
    rows.setContentsMargins(20, 18, 20, 16)
    rows.setSpacing(12)

    def line(text, rich=False):
        label = QLabel(text, dialog)
        label.setWordWrap(True)
        if rich:
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setOpenExternalLinks(True)
        else:
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
        rows.addWidget(label)
        return label

    head = line(WHAT_HAPPENED.format(name=FULL_NAME))
    font = head.font()
    font.setBold(True)
    head.setFont(font)

    if path:
        line(f"A log of what happened was saved to:\n{path}")
        line(REDACTED_NOTE)
    else:
        line("A log file could not be written. There was nowhere on this "
             "machine to put it, so the details are below instead. Select "
             "them and copy them into the email.")
        if report:
            details = QPlainTextEdit(report, dialog)
            details.setReadOnly(True)
            details.setMinimumHeight(180)
            rows.addWidget(details)
    line(NOTHING_SENT)

    address = mailto_url(path)
    line(f'Email it to <a href="{address}">{SUPPORT_ADDRESS}</a>, attaching '
         f'the file above.', rich=True)

    buttons = QDialogButtonBox(dialog)
    close = buttons.addButton("Close", QDialogButtonBox.ButtonRole.RejectRole)
    close.clicked.connect(dialog.reject)
    if path:
        folder = buttons.addButton("Open containing folder",
                                   QDialogButtonBox.ButtonRole.ActionRole)
        folder.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(os.path.dirname(os.path.abspath(path)))))
    rows.addWidget(buttons)

    dialog.log_path = path
    dialog.mailto = address
    return dialog


def _on_gui_thread(application):
    from PySide6.QtCore import QThread
    return QThread.currentThread() == application.thread()


def show_dialog(path=None, parent=None, report=None):
    application = ensure_application()
    if application is None:
        return False
    if not _on_gui_thread(application):
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, application, lambda: _show_now(path, None, report))
        return True
    return _show_now(path, parent, report)


def _show_now(path=None, parent=None, report=None):
    try:
        dialog = build_dialog(path, parent, report)
        dialog.exec()
        return True
    except Exception:
        return False


def _to_stderr(text, path):
    try:
        body, _ok = redacted(text)
        sys.stderr.write(body + "\n")
        if path:
            sys.stderr.write(f"Crash log written to {path}\n")
        sys.stderr.flush()
    except Exception:
        pass


_installed_settings = None


def configure(settings):
    global _installed_settings
    _installed_settings = settings
    return settings


def handle(exc_type=None, exc_value=None, exc_tb=None, thread_name=None,
           settings=None, dialog=True):
    global _handling
    if _handling:
        return None
    _handling = True
    if settings is None:
        settings = _installed_settings
    try:
        try:
            report = compose(exc_type, exc_value, exc_tb, thread_name)
        except Exception:
            report = f"{FULL_NAME} {VERSION}\n\nThe report could not be built."
        try:
            path = write_log(report, settings=settings)
        except Exception:
            path = None
        _to_stderr(report, path)
        if dialog:
            try:
                shown, _ok = redacted(report)
                show_dialog(path, report=None if path else shown)
            except Exception:
                pass
        return path
    except Exception:
        return None
    finally:
        _handling = False


def install(settings=None, dialog=True):
    configure(settings)
    previous = (sys.excepthook, threading.excepthook)

    def is_a(exc_type, kinds):
        try:
            return exc_type is not None and issubclass(exc_type, kinds)
        except TypeError:
            return False

    def excepthook(exc_type, exc_value, exc_tb):
        if is_a(exc_type, (KeyboardInterrupt, SystemExit)):
            previous[0](exc_type, exc_value, exc_tb)
            return
        handle(exc_type, exc_value, exc_tb, settings=settings, dialog=dialog)

    def thread_hook(args):
        if is_a(getattr(args, "exc_type", None), SystemExit):
            return
        name = getattr(getattr(args, "thread", None), "name", None)
        handle(getattr(args, "exc_type", None),
               getattr(args, "exc_value", None),
               getattr(args, "exc_traceback", None),
               thread_name=name, settings=settings, dialog=dialog)

    sys.excepthook = excepthook
    threading.excepthook = thread_hook
    return previous
