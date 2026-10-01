import re
import socket
import urllib.error
import urllib.request

from ps3diag.transport import NoRedirects

DEFAULT_TIMEOUT = 30.0

MAX_LOGGED_BODY = 2000

USER_AGENT = "ps3-tools-updates"

PACKAGES_PATH = "/dev_hdd0/packages"

INSTALL_PREFIX = "/install.ps3" + PACKAGES_PATH + "/"

PACKAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,127}\.pkg$")


def install_path(filename):
    name = (filename or "").strip()
    if not PACKAGE_NAME.match(name):
        raise ActionRefused(f"not a package file name: {filename!r}")
    return INSTALL_PREFIX + name


class ActionRefused(Exception):
    pass


class ActionFailed(Exception):
    pass


def assert_allowed(path):
    if not isinstance(path, str) or not path.startswith("/"):
        raise ActionRefused(f"not a rooted path: {path!r}")
    if "?" in path or "#" in path or "&" in path:
        raise ActionRefused(f"query strings are never sent: {path!r}")
    if ".." in path:
        raise ActionRefused(f"path traversal: {path!r}")
    if not path.startswith(INSTALL_PREFIX):
        raise ActionRefused(f"not on the action allowlist: {path!r}")
    if not PACKAGE_NAME.match(path[len(INSTALL_PREFIX):]):
        raise ActionRefused(f"not a package file name: {path!r}")
    return path


class ActionResponse:
    def __init__(self, path, status, body=""):
        self.path = path
        self.status = status
        self.body = body or ""

    @property
    def ok(self):
        return self.status == 200

    def __repr__(self):
        return (f"<ActionResponse {self.path} status={self.status} "
                f"bytes={len(self.body)}>")


class ConsoleActions:
    def __init__(self, host, timeout=DEFAULT_TIMEOUT, opener=None, log=None):
        self.host = (host or "").strip()
        self.timeout = timeout
        self.log = log
        self.requests = []
        self._opener = opener or urllib.request.build_opener(NoRedirects)

    def _get(self, path):
        assert_allowed(path)
        if not self.host:
            raise ActionFailed(
                "No console address has been entered, so there is nothing to "
                "send this to.")
        url = f"http://{self.host}{path}"
        request = urllib.request.Request(
            url, method="GET",
            headers={"User-Agent": USER_AGENT, "Connection": "close",
                     "Accept": "*/*"})
        self.requests.append(path)
        try:
            with self._opener.open(request, timeout=self.timeout) as handle:
                raw = handle.read()
                status = getattr(handle, "status", 200)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except OSError:
                pass
            return ActionResponse(path, exc.code, body)
        except (urllib.error.URLError, socket.timeout, OSError,
                ValueError) as exc:
            raise ActionFailed(
                f"The console stopped answering. Check it is still switched "
                f"on, still on the same network and still sitting on its main "
                f"menu. ({exc.__class__.__name__})") from exc
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        if self.log:
            self.log.event("console_action", path=path, status=status,
                           body=raw[:MAX_LOGGED_BODY])
        return ActionResponse(path, status, raw)

    def install_package(self, filename):
        path = install_path(filename)
        response = self._get(path)
        if not response.ok:
            raise ActionFailed(
                f"The console answered {response.status} when it was asked to "
                f"install {filename}. The file has been copied across and is "
                f"still there: you can install it yourself from the console, "
                f"under Package Manager.")
        return response
