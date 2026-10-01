import ftplib
import re
import socket
import time
import urllib.error
import urllib.request

from . import VERSION
from .parsers import recode_ftp_line

USER_AGENT = f"ps3-diag/{VERSION}"

DEFAULT_HTTP_TIMEOUT = 20.0
DEFAULT_FTP_TIMEOUT = 30.0

RECONNECT_PAUSES = (0.5, 1.5)


class UnsafeRequest(Exception):
    pass


SAFE_PATHS = frozenset({
    "/",
    "/index.ps3",
    "/cpursx.ps3",
    "/setup.ps3",
    "/dev_hdd0",
    "/dev_hdd0/",
})

SAFE_LISTING = re.compile(
    r"^/dev_(?:hdd\d|usb\d{1,3}|sd|ms|cf|bdvd|ntfs\d*)"
    r"(?:/[A-Za-z0-9 _.,'&()\[\]+@!~-]+)*/?$"
)

DENIED_TOKENS = (
    "mount", "umount", "unmount", "delete", "del.", "copy", "paste", "cut",
    "rename", "move", "mkdir", "rmdir", "chmod", "shutdown", "restart",
    "reboot", "poweroff", "standby", "suspend", "eject", "insert", "syscall",
    "install", "uninstall", "refresh", "rebuild", "format", "write", "upload",
    "toggle", "play", "boot", "exec", "launch", "kill", "wake", "update",
    "flash", "blind", "lock", "unlock", "led", "buzzer", "fan.ps3", "set.ps3",
    "dl.ps3", "wm_", "action", "cmd", "pad.ps3", "quit", "exit",
)


def assert_safe_path(path):
    if not isinstance(path, str) or not path.startswith("/"):
        raise UnsafeRequest(f"not a rooted path: {path!r}")
    if "?" in path or "#" in path or "&" in path.split("/", 1)[0]:
        raise UnsafeRequest(f"query strings are never sent: {path!r}")
    if ".." in path:
        raise UnsafeRequest(f"path traversal: {path!r}")
    lowered = path.lower()
    for token in DENIED_TOKENS:
        if token in lowered:
            raise UnsafeRequest(f"path contains the denied token {token!r}: "
                                f"{path!r}")
    if path in SAFE_PATHS or SAFE_LISTING.match(path):
        return path
    raise UnsafeRequest(f"path is not on the read-only allowlist: {path!r}")


def force_byte_safe(ftp):
    if ftp is None:
        return ftp
    ftp.encoding = "latin-1"
    sock = getattr(ftp, "sock", None)
    if sock is not None:
        try:
            ftp.file = sock.makefile("r", encoding="latin-1")
        except OSError:
            pass
    return ftp


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Response:
    def __init__(self, path, status, body, content_type="", elapsed=0.0,
                 error=None):
        self.path = path
        self.status = status
        self.body = body or ""
        self.content_type = content_type
        self.elapsed = elapsed
        self.error = error

    @property
    def ok(self):
        return self.error is None and self.status == 200 and bool(self.body)

    def __repr__(self):
        return (f"<Response {self.path} status={self.status} "
                f"bytes={len(self.body)} error={self.error!r}>")


class HttpProbe:
    def __init__(self, host, timeout=DEFAULT_HTTP_TIMEOUT, opener=None,
                 log=None):
        self.host = host
        self.timeout = timeout
        self.attempts = []
        self.log = log
        self._opener = opener or urllib.request.build_opener(NoRedirects)

    def get(self, path):
        assert_safe_path(path)
        url = f"http://{self.host}{path}"
        started = time.monotonic()
        request = urllib.request.Request(
            url, method="GET",
            headers={"User-Agent": USER_AGENT, "Connection": "close",
                     "Accept": "*/*"})
        try:
            with self._opener.open(request, timeout=self.timeout) as handle:
                raw = handle.read()
                response = Response(
                    path, getattr(handle, "status", 200),
                    raw.decode("utf-8", errors="replace"),
                    handle.headers.get("Content-Type", ""),
                    time.monotonic() - started)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except OSError:
                pass
            response = Response(path, exc.code, body, "",
                                time.monotonic() - started)
        except (urllib.error.URLError, socket.timeout, OSError,
                ValueError) as exc:
            response = Response(path, 0, "", "", time.monotonic() - started,
                                error=str(exc))
        self.attempts.append(response)
        if self.log:
            self.log.event("http", path=path, status=response.status,
                           bytes=len(response.body),
                           content_type=response.content_type,
                           seconds=round(response.elapsed, 2),
                           error=response.error)
        return response

    def try_all(self, paths):
        out = []
        for path in paths:
            try:
                assert_safe_path(path)
            except UnsafeRequest as exc:
                if self.log:
                    self.log.event("refused", path=path, reason=str(exc))
                continue
            out.append(self.get(path))
        return out


DOWNLOADABLE = (
    re.compile(r"^/dev_hdd0/crash_report/[^/]+$"),
    re.compile(r"^/dev_hdd0/boot_plugins(?:_nocobra)?\.txt$"),
    re.compile(r"^/dev_flash/vsh/etc/version\.txt$"),
    re.compile(r"^/dev_hdd0/tmp/wm(?:an|tmp)?[^/]*\.txt$"),
)

MAX_DOWNLOAD_BYTES = 512 * 1024


def may_download(path):
    return any(pattern.match(path) for pattern in DOWNLOADABLE)


RANGED_READABLE = (
    re.compile(r"(?i)^/dev_(?:hdd\d|usb\d{1,3}|sd|ms|cf|ntfs\d*)"
               r"(?:/[^/]+)*/[^/]+\.iso$"),
)


def may_range_read(path):
    return any(pattern.match(path) for pattern in RANGED_READABLE)


BYTE_READABLE = (
    re.compile(r"(?i)^/dev_hdd0/game/[A-Z]{4}\d{5}/PARAM\.SFO$"),
    re.compile(r"(?i)^/dev_hdd0/game/[A-Z]{4}\d{5}/USRDIR/PARAM\.SFO$"),
)

PACKAGE_READABLE = (
    re.compile(r"(?i)^/dev_hdd0/packages/"
               r"[A-Za-z0-9][A-Za-z0-9._\-]{0,127}\.pkg$"),
)

MAX_BYTE_READ = 64 * 1024


def may_read_bytes(path):
    return (any(pattern.match(path) for pattern in BYTE_READABLE)
            or any(pattern.match(path) for pattern in PACKAGE_READABLE))


_SAVE_SEGMENT = r"[A-Za-z0-9 _.,'&()\[\]+@!~-]{1,64}"

SAVE_READABLE = (
    re.compile(r"^/dev_hdd0/home/\d{8}/savedata"
               r"/(?!\.{1,2}/)" + _SAVE_SEGMENT +
               r"/(?!\.{1,2}$)" + _SAVE_SEGMENT + r"$"),
)

MAX_SAVE_BYTES = 32 * 1024 * 1024


def may_read_save(path):
    return any(pattern.match(path) for pattern in SAVE_READABLE)


ACCOUNT_READABLE = (
    re.compile(r"^/dev_hdd0/home/\d{8}/np_cache\.dat$"),
    re.compile(r"^/dev_hdd0/home/\d{8}/localusername$"),
)

MAX_ACCOUNT_BYTES = 64 * 1024


def may_read_account(path):
    return any(pattern.match(path) for pattern in ACCOUNT_READABLE)


class FtpLister:
    def __init__(self, host, timeout=DEFAULT_FTP_TIMEOUT, factory=None,
                 log=None):
        self.host = host
        self.timeout = timeout
        self.log = log
        self.banner = ""
        self._factory = factory or self._connect
        self._ftp = None

    def _connect(self):
        ftp = ftplib.FTP(encoding="latin-1")
        ftp.connect(self.host, 21, timeout=self.timeout)
        self.banner = (ftp.getwelcome() or "").strip()
        ftp.login("anonymous", "anonymous@")
        if self.log:
            self.log.event("ftp_login", banner=self.banner)
        return ftp

    def open(self):
        if self._ftp is None:
            self._ftp = force_byte_safe(self._factory())
            if not self.banner:
                self.banner = recode_ftp_line(
                    (self._ftp.getwelcome() or "").strip())
        return self._ftp

    def _command(self, run):
        try:
            return run(self.open())
        except ftplib.error_perm:
            raise
        except ftplib.all_errors as exc:
            if self.log:
                self.log.event("ftp_reconnect", reason=exc.__class__.__name__)
            last = exc
            for pause in RECONNECT_PAUSES:
                self.close()
                time.sleep(pause)
                try:
                    return run(self.open())
                except ftplib.error_perm:
                    raise
                except ftplib.all_errors as retry_error:
                    last = retry_error
                    if self.log:
                        self.log.event(
                            "ftp_reconnect_failed",
                            reason=retry_error.__class__.__name__,
                            after=pause)
            raise last

    def list_dir(self, path):
        started = time.monotonic()

        def run(ftp):
            lines = []
            ftp.retrlines(f"LIST {path}", lines.append)
            return lines

        lines = [recode_ftp_line(line) for line in self._command(run)]
        if self.log:
            self.log.event("ftp_list", path=path, lines=len(lines),
                           seconds=round(time.monotonic() - started, 2))
        return "\n".join(lines)

    def download_text(self, path, max_bytes=MAX_DOWNLOAD_BYTES):
        if not may_download(path):
            raise UnsafeRequest(f"not on the download allowlist: {path!r}")
        chunks = []
        total = 0
        truncated = False

        def take(block):
            nonlocal total, truncated
            if total >= max_bytes:
                truncated = True
                return
            chunks.append(block[:max_bytes - total])
            total += len(block)

        self._command(lambda ftp: ftp.retrbinary(f"RETR {path}", take,
                                                 blocksize=8192))
        text = b"".join(chunks).decode("utf-8", errors="replace")
        if truncated or total > max_bytes:
            text += f"\n\n[truncated by ps3-diag at {max_bytes} bytes]\n"
        if self.log:
            self.log.event("ftp_read", path=path, bytes=total,
                           truncated=truncated)
        return text

    def download_bytes(self, path, max_bytes=MAX_BYTE_READ):
        if not may_read_bytes(path):
            raise UnsafeRequest(f"not on the byte-read allowlist: {path!r}")
        chunks = []
        total = 0

        def take(block):
            nonlocal total
            if total >= max_bytes:
                return
            chunks.append(block[:max_bytes - total])
            total += len(block)

        self._command(lambda ftp: ftp.retrbinary(f"RETR {path}", take,
                                                 blocksize=8192))
        if self.log:
            self.log.event("ftp_read_bytes", path=path, bytes=total)
        return b"".join(chunks)

    def download_save_bytes(self, path, max_bytes=MAX_SAVE_BYTES):
        if not may_read_save(path):
            raise UnsafeRequest(f"not on the save-read allowlist: {path!r}")
        chunks = []
        total = 0

        def take(block):
            nonlocal total
            if total >= max_bytes:
                return
            chunks.append(block[:max_bytes - total])
            total += len(block)

        self._command(lambda ftp: ftp.retrbinary(f"RETR {path}", take,
                                                 blocksize=32768))
        if self.log:
            self.log.event("ftp_read_save", path=path, bytes=total)
        return b"".join(chunks)

    def download_account_file(self, path, max_bytes=MAX_ACCOUNT_BYTES):
        if not may_read_account(path):
            raise UnsafeRequest(f"not on the account allowlist: {path!r}")
        chunks = []
        total = 0

        def take(block):
            nonlocal total
            if total >= max_bytes:
                return
            chunks.append(block[:max_bytes - total])
            total += len(block)

        self._command(lambda ftp: ftp.retrbinary(f"RETR {path}", take,
                                                 blocksize=8192))
        if self.log:
            self.log.event("ftp_read_account", path=path, bytes=total)
        return b"".join(chunks)

    def close(self):
        if self._ftp is not None:
            try:
                self._ftp.quit()
            except ftplib.all_errors:
                pass
            try:
                self._ftp.close()
            except ftplib.all_errors:
                pass
            self._ftp = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def tcp_open(host, port=80, timeout=0.4):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
