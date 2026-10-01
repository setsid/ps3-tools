import ftplib
import re
import socket

from . import isoid, regioncodes, transport

SCHEMA_VERSION = 1

DEFAULT_BLOCK = 32 * 1024
DEFAULT_FILE_BUDGET = 256 * 1024
DEFAULT_TOTAL_BUDGET = 8 * 1024 * 1024

DEFAULT_TIMEOUT = 30.0
SETTLE_TIMEOUT = 5.0

METHOD_FILENAME = "filename"
METHOD_NONE = isoid.METHOD_NONE

ISO_SUFFIXES = (".iso",)

RANGED_READABLE = (
    re.compile(r"(?i)^/dev_(?:hdd\d|usb\d{1,3}|sd|ms|cf|ntfs\d*)"
               r"(?:/[^/]+)*/[^/]+\.iso$"),
)


def may_range_read(path):
    gate = getattr(transport, "may_range_read", None)
    if gate is not None:
        return bool(gate(path))
    return any(pattern.match(path) for pattern in RANGED_READABLE)


class RangeReadFailed(OSError):
    pass


class RangeReadRefused(transport.UnsafeRequest):
    pass


class FtpRangeReader:
    def __init__(self, connect, reset=None, timeout=DEFAULT_TIMEOUT, log=None):
        self._connect = connect
        self._reset = reset
        self.timeout = timeout
        self.log = log
        self.bytes_read = 0
        self.reads = 0
        self.aborted = 0
        self.dropped = 0
        self._ftp = None

    def _open(self):
        if self._ftp is None:
            self._ftp = self._connect()
        return self._ftp

    def _drop(self):
        ftp = self._ftp
        self._ftp = None
        if ftp is None:
            return
        self.dropped += 1
        if self._reset is not None:
            try:
                self._reset()
                return
            except Exception:                          # noqa: BLE001
                pass
        try:
            ftp.close()
        except Exception:                              # noqa: BLE001
            pass

    def release(self):
        ftp, self._ftp = self._ftp, None
        if ftp is None:
            return
        if self._reset is not None:
            try:
                self._reset()
                return
            except Exception:                          # noqa: BLE001
                return
        try:
            ftp.quit()
        except Exception:                              # noqa: BLE001
            try:
                ftp.close()
            except Exception:                          # noqa: BLE001
                pass

    close = release

    def _settle(self, ftp, cut_short):
        sock = getattr(ftp, "sock", None)
        previous = sock.gettimeout() if sock is not None else None
        try:
            if sock is not None:
                sock.settimeout(SETTLE_TIMEOUT)
            try:
                ftp.voidresp()
            except ftplib.error_temp:
                try:
                    ftp.voidresp()
                except ftplib.all_errors:
                    self._drop()
        except (OSError, EOFError, ftplib.Error, socket.timeout):
            self._drop()
        else:
            if sock is not None and self._ftp is not None:
                try:
                    sock.settimeout(previous)
                except OSError:
                    self._drop()
        if cut_short:
            self.aborted += 1

    def size(self, path):
        try:
            ftp = self._open()
            ftp.voidcmd("TYPE I")
            return ftp.size(path)
        except (ftplib.error_perm, ValueError):
            return None
        except ftplib.all_errors:
            self._drop()
            return None

    def read(self, path, offset, length):
        if not may_range_read(path):
            raise RangeReadRefused(
                f"not on the ranged-read allowlist: {path!r}")
        if length <= 0:
            return b""
        self.reads += 1
        try:
            ftp = self._open()
            ftp.voidcmd("TYPE I")
            connection = ftp.transfercmd(f"RETR {path}",
                                         rest=offset or None)
        except ftplib.all_errors as exc:
            self._drop()
            raise RangeReadFailed(
                f"the console would not start the read "
                f"({exc.__class__.__name__})") from exc
        data = bytearray()
        broke = None
        try:
            connection.settimeout(self.timeout)
            while len(data) < length:
                block = connection.recv(min(8192, length - len(data)))
                if not block:
                    break
                data += block
        except (OSError, socket.timeout) as exc:
            broke = exc
        finally:
            try:
                connection.close()
            except OSError:
                pass
        cut_short = len(data) >= length
        if self._ftp is not None:
            self._settle(ftp, cut_short)
        self.bytes_read += len(data)
        if self.log:
            self.log.event("ftp_range", path=path, offset=offset,
                           wanted=length, bytes=len(data), aborted=cut_short)
        if broke is not None:
            self._drop()
            raise RangeReadFailed(
                f"the console stopped sending after {len(data)} of {length} "
                f"bytes ({broke.__class__.__name__})") from broke
        return bytes(data)


def reader_for(lister, **kwargs):
    return FtpRangeReader(connect=lister.open, reset=lister.close, **kwargs)


class BytesReader:
    def __init__(self, files):
        self.files = dict(files)
        self.bytes_read = 0

    def size(self, path):
        data = self.files.get(path)
        return len(data) if data is not None else None

    def read(self, path, offset, length):
        data = self.files.get(path)
        if data is None:
            return b""
        chunk = data[offset:offset + length]
        self.bytes_read += len(chunk)
        return chunk

    def release(self):
        pass


class _BudgetedRanges:
    def __init__(self, reader, path, block, budget, spend, size=None):
        self.reader = reader
        self.path = path
        self.block = block
        self.budget = budget
        self.spend = spend
        self.size = size
        self.bytes_read = 0
        self.exhausted = False
        self.refused = None
        self.short = False
        self._blocks = {}

    def _block(self, index):
        if index in self._blocks:
            return self._blocks[index]
        offset = index * self.block
        if self.size is not None and offset >= self.size:
            self._blocks[index] = b""
            return b""
        if self.bytes_read + self.block > self.budget or not self.spend(
                self.block):
            self.exhausted = True
            return b""
        try:
            data = self.reader.read(self.path, offset, self.block)
        except transport.UnsafeRequest as exc:
            self.refused = str(exc)
            data = b""
        except Exception as exc:                       # noqa: BLE001
            self.refused = str(exc) or exc.__class__.__name__
            data = b""
        else:
            if len(data) < self.block:
                self.short = True
        self._blocks[index] = data
        self.bytes_read += len(data)
        return data

    def __call__(self, offset, length):
        out = bytearray()
        position = offset
        end = offset + length
        while position < end:
            index = position // self.block
            block = self._block(index)
            start = position - index * self.block
            chunk = block[start:start + (end - position)]
            if not chunk:
                break
            out += chunk
            position += len(chunk)
        return bytes(out)


def _is_iso(entry):
    if entry.get("kind") not in (None, "file"):
        return False
    name = entry.get("name") or ""
    return name.lower().endswith(ISO_SUFFIXES)


def _path_for(entry):
    device = (entry.get("device") or "").strip("/")
    folder = (entry.get("folder") or "").strip("/")
    name = entry.get("name") or ""
    parts = [part for part in (device, folder, name) if part]
    return "/" + "/".join(parts)


def _row(entry, path, identity, bytes_read, reason, opened=True):
    name = entry.get("name") or ""
    from_name = regioncodes.find_title_id(name)
    title_id = identity.title_id
    method = identity.method
    if title_id is None and from_name:
        method = METHOD_FILENAME
        title_id = from_name
    elif title_id is None:
        method = METHOD_NONE
    mismatch = bool(from_name and identity.title_id
                    and from_name.upper() != identity.title_id.upper())
    return {
        "name": name,
        "opened": bool(opened),
        "device": entry.get("device"),
        "folder": entry.get("folder"),
        "path": path,
        "size": entry.get("size"),
        "method": method,
        "title_id": title_id,
        "title": identity.title,
        "app_version": identity.app_version,
        "category": identity.category,
        "region": regioncodes.describe_title_id(title_id)["region"],
        "bytes_read": bytes_read,
        "name_mismatch": mismatch,
        "reason": reason,
    }


def identify_isos(entries, reader, block=DEFAULT_BLOCK,
                  file_budget=DEFAULT_FILE_BUDGET,
                  total_budget=DEFAULT_TOTAL_BUDGET, log=None,
                  on_progress=None):
    isos = []
    spent = [0]
    todo = [entry for entry in (entries or []) if _is_iso(entry)]
    total = len(todo)
    done = 0

    def spend(count):
        if spent[0] + count > total_budget:
            return False
        spent[0] += count
        return True

    for entry in todo:
        if on_progress:
            on_progress(done, total, entry.get("name") or "")
        done += 1
        path = _path_for(entry)
        if not may_range_read(path):
            identity = isoid.IsoIdentity(
                reason="not on the ranged-read allowlist, so the image was "
                       "not opened")
            isos.append(_row(entry, path, identity, 0, identity.reason,
                             opened=False))
            continue
        size = entry.get("size") or None
        ranges = _BudgetedRanges(reader, path, block, file_budget, spend,
                                 size=size)
        identity = isoid.identify(ranges)
        reason = identity.reason
        opened = True
        if not identity.identified:
            if ranges.refused:
                reason = f"the image could not be read: {ranges.refused}"
                opened = False
            elif ranges.exhausted:
                reason = (f"stopped after {ranges.bytes_read} bytes without "
                          f"finding the identity")
                opened = False
            elif ranges.short:
                reason = ("part of the image did not arrive, so what is in "
                          "it is still unknown")
                opened = False
        isos.append(_row(entry, path, identity, ranges.bytes_read, reason,
                         opened=opened))
        if log:
            log.event("iso_identity", path=path, method=isos[-1]["method"],
                      title_id=isos[-1]["title_id"],
                      bytes=ranges.bytes_read,
                      mismatch=isos[-1]["name_mismatch"])
        release = getattr(reader, "release", None)
        if callable(release):
            release()
    return {"schema_version": SCHEMA_VERSION, "isos": isos}


def mismatches(payload):
    return [row for row in (payload or {}).get("isos", [])
            if row.get("name_mismatch")]
