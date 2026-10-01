from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot
from PySide6.QtWidgets import QWidget


CONNECTION_STATES = ("unknown", "checking", "connected", "unreachable")
SCAN_STATES = ("idle", "scanning", "found", "none", "failed")


class ConnectionState(QObject):
    changed = Signal()

    def __init__(self, host="", parent=None):
        super().__init__(parent)
        self._host = host
        self._connection = "unknown"
        self._connection_detail = ""
        self._banner = ""
        self._scan = "idle"
        self._scan_detail = ""
        self._candidates = []

    @property
    def host(self):
        return self._host

    def set_host(self, host):
        host = (host or "").strip()
        if host == self._host:
            return
        self._host = host
        self._connection = "unknown"
        self._connection_detail = ""
        self._banner = ""
        self.changed.emit()

    @property
    def connection(self):
        return self._connection

    @property
    def connection_detail(self):
        return self._connection_detail

    @property
    def banner(self):
        return self._banner

    @property
    def connected(self):
        return self._connection == "connected"

    def set_connection(self, state, detail="", banner=None):
        if state not in CONNECTION_STATES:
            raise ValueError(f"unknown connection state {state!r}")
        self._connection = state
        self._connection_detail = detail or ""
        if banner is not None:
            self._banner = banner
        self.changed.emit()

    @property
    def scan(self):
        return self._scan

    @property
    def scan_detail(self):
        return self._scan_detail

    @property
    def candidates(self):
        return list(self._candidates)

    def set_scan(self, state, detail="", candidates=None):
        if state not in SCAN_STATES:
            raise ValueError(f"unknown scan state {state!r}")
        self._scan = state
        self._scan_detail = detail or ""
        if candidates is not None:
            self._candidates = list(candidates)
        self.changed.emit()


class TaskControl:
    def __init__(self, task):
        self._task = task

    def progress(self, value):
        self._task.progress.emit(value)

    @property
    def cancelled(self):
        return self._task.is_cancelled


class Task(QObject):
    finished = Signal(object)
    failed = Signal(str)
    progress = Signal(object)
    done = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    @property
    def is_cancelled(self):
        return self._cancelled


class _Runner(QRunnable):
    def __init__(self, task, function):
        super().__init__()
        self._task = task
        self._function = function

    @Slot()
    def run(self):
        try:
            result = self._function(TaskControl(self._task))
        except Exception as exc:
            self._log_crash(exc)
            self._task.failed.emit(f"{exc.__class__.__name__}: {exc}")
        else:
            if not self._task.is_cancelled:
                self._task.finished.emit(result)
        finally:
            self._task.done.emit()

    @staticmethod
    def _log_crash(exc):
        try:
            from ..crashreport import handle
            handle(type(exc), exc, exc.__traceback__, dialog=False)
        except Exception:
            pass


THEME_TOKENS = (
    "bg", "surface", "surface_alt", "border",
    "text", "text_dim", "accent", "accent_text",
    "ok", "warn", "error", "info",
)


class Theme(QObject):
    changed = Signal()

    def colour(self, token):
        raise NotImplementedError

    @property
    def dark(self):
        raise NotImplementedError


class Services(QObject):
    def __init__(self, connection, theme, settings=None, parent=None):
        super().__init__(parent)
        self.connection = connection
        self.theme = theme
        self.settings = settings if settings is not None else {}
        self._pool = QThreadPool(self)
        self._tasks = []

    def submit(self, function):
        task = Task(self)
        task.label = getattr(function, "__qualname__", None) or "work"
        self._tasks.append(task)
        task.done.connect(lambda: self._forget(task))
        self._pool.start(_Runner(task, function))
        return task

    def _forget(self, task):
        if task in self._tasks:
            self._tasks.remove(task)

    def wait(self, milliseconds=10000):
        return self._pool.waitForDone(milliseconds)

    def cancel_all(self):
        for task in list(self._tasks):
            task.cancel()

    def running_tasks(self):
        return list(self._tasks)

    def running(self):
        return [getattr(task, "label", "work") for task in self._tasks]


class Screen(QWidget):
    key = ""
    title = ""
    blurb = ""
    tile = ""
    order = 100

    group = "tools"

    badge = ""

    note = ""

    busy_changed = Signal(bool)
    status_message = Signal(str)
    request_home = Signal()

    def __init__(self, services, parent=None):
        super().__init__(parent)
        self.services = services

    def on_enter(self):
        pass

    def on_leave(self):
        pass

    def can_leave(self):
        return True

    def leave_blocked_reason(self):
        return "This tool is in the middle of something that cannot be " \
               "interrupted. Wait for it to finish."

    @property
    def connection(self):
        return self.services.connection

    @property
    def theme(self):
        return self.services.theme

    def submit(self, function):
        return self.services.submit(function)
