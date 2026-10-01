import ftplib
import hashlib
import os
import time

from ps3diag.parsers import recode_ftp_line
from ps3diag.transport import (MAX_ACCOUNT_BYTES, UnsafeRequest,
                               force_byte_safe, may_read_account)

IDLE_DROP_SECONDS = 20.0

RECONNECT_PAUSE = 1.5

DEFAULT_TIMEOUT = 60.0

BLOCK = 32768

UPLOAD_BLOCK = 1 << 20


class TransferFailed(Exception):
    pass


def sha1_of_file(path):
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class FtpWriter:
    def __init__(self, host, timeout=DEFAULT_TIMEOUT, factory=None, log=None):
        self.host = host
        self.timeout = timeout
        self.log = log
        self.banner = ""
        self._factory = factory or self._connect
        self._ftp = None
        self._last_ok = None

    def _connect(self):
        ftp = ftplib.FTP(encoding="latin-1")
        ftp.connect(self.host, 21, timeout=self.timeout)
        self.banner = (ftp.getwelcome() or "").strip()
        ftp.login("anonymous", "anonymous@")
        if self.log:
            self.log.event("ftp_write_login", banner=self.banner)
        return ftp

    def open(self):
        if self._ftp is None:
            self._ftp = force_byte_safe(self._factory())
            if not self.banner:
                self.banner = recode_ftp_line(
                    (self._ftp.getwelcome() or "").strip())
        return self._ftp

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

    def drop(self):
        if self._ftp is not None:
            try:
                self._ftp.close()
            except ftplib.all_errors:
                pass
            self._ftp = None

    def _command(self, run):
        try:
            answer = run(self.open())
        except ftplib.error_perm:
            raise
        except ftplib.all_errors as exc:
            if self.log:
                self.log.event("ftp_write_reconnect",
                               reason=exc.__class__.__name__)
            self.drop()
            self._pause_if_hurried()
            answer = run(self.open())
        self._last_ok = time.monotonic()
        return answer

    def _pause_if_hurried(self):
        if self._last_ok is None:
            return
        if time.monotonic() - self._last_ok < IDLE_DROP_SECONDS:
            time.sleep(RECONNECT_PAUSE)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def list_dir(self, path):
        def run(ftp):
            lines = []
            ftp.retrlines(f"LIST {path}", lines.append)
            return lines

        return "\n".join(recode_ftp_line(line) for line in self._command(run))

    def size(self, path):
        def run(ftp):
            ftp.voidcmd("TYPE I")
            reply = ftp.sendcmd(f"SIZE {path}")
            return int(reply[3:].strip()) if reply[:3] == "213" else None

        try:
            return self._command(run)
        except (ftplib.error_perm, ValueError):
            return None

    def retrieve(self, path, destination, on_block=None):
        expected = self.size(path)

        def run(ftp):
            digest = hashlib.sha1()
            total = 0
            with open(destination, "wb") as handle:
                def take(block):
                    nonlocal total
                    handle.write(block)
                    digest.update(block)
                    total += len(block)
                    if on_block:
                        on_block(total, expected)

                ftp.retrbinary(f"RETR {path}", take, blocksize=BLOCK)
            return {"bytes": total, "sha1": digest.hexdigest()}

        result = self._command(run)
        if expected is not None and result["bytes"] != expected:
            raise TransferFailed(
                f"{path} stopped after {result['bytes']} bytes of the "
                f"{expected} the console said it had. The console may have "
                f"been switched off or the game may have been started.")
        result["expected"] = expected
        return result

    def retrieve_bytes(self, path):
        def run(ftp):
            chunks = []
            ftp.retrbinary(f"RETR {path}", chunks.append, blocksize=BLOCK)
            return b"".join(chunks)

        return self._command(run)

    def download_account_file(self, path, max_bytes=MAX_ACCOUNT_BYTES):
        if not may_read_account(path):
            raise UnsafeRequest(f"not on the account allowlist: {path!r}")

        def run(ftp):
            chunks = []
            total = 0

            def take(block):
                nonlocal total
                if total >= max_bytes:
                    return
                chunks.append(block[:max_bytes - total])
                total += len(block)

            ftp.retrbinary(f"RETR {path}", take, blocksize=BLOCK)
            return b"".join(chunks)

        return self._command(run)

    def store(self, source, path, on_block=None):
        total_size = os.path.getsize(source)

        def run(ftp):
            sent = 0
            with open(source, "rb") as handle:
                def watch(block):
                    nonlocal sent
                    sent += len(block)
                    if on_block:
                        on_block(sent, total_size)

                ftp.storbinary(f"STOR {path}", handle, blocksize=BLOCK,
                               callback=watch)
            return sent

        sent = self._command(run)
        if self.log:
            self.log.event("ftp_store", path=path, bytes=sent)
        return sent

    def store_resumable(self, source, path, on_block=None,
                        should_continue=None, resume_from=None,
                        blocksize=UPLOAD_BLOCK):
        total_size = os.path.getsize(source)
        offset = resume_from
        if offset is None:
            remote = self.size(path)
            offset = remote if isinstance(remote, int) and remote > 0 else 0
        if offset < 0 or offset > total_size:
            offset = 0
        if offset == total_size and total_size:
            return {"bytes": total_size, "sent": 0, "offset": offset,
                    "complete": True}

        def run(ftp):
            sent = 0
            stopped = False
            with open(source, "rb") as handle:
                handle.seek(offset)
                ftp.voidcmd("TYPE I")
                connection = ftp.transfercmd(f"STOR {path}",
                                             rest=offset or None)
                try:
                    while True:
                        if should_continue is not None and \
                                not should_continue():
                            stopped = True
                            break
                        block = handle.read(blocksize)
                        if not block:
                            break
                        connection.sendall(block)
                        sent += len(block)
                        if on_block:
                            on_block(offset + sent, total_size)
                finally:
                    connection.close()
                ftp.voidresp()
            return {"bytes": offset + sent, "sent": sent, "offset": offset,
                    "complete": not stopped}

        result = self._command(run)
        if self.log:
            self.log.event("ftp_store_resumable", path=path,
                           bytes=result["sent"], offset=result["offset"],
                           complete=result["complete"])
        return result

    def make_dir(self, path):
        def run(ftp):
            return ftp.mkd(path)

        try:
            return self._command(run)
        except ftplib.error_perm:
            return path

    def delete(self, path):
        def run(ftp):
            ftp.delete(path)
            return True

        try:
            return self._command(run)
        except ftplib.error_perm:
            return False
