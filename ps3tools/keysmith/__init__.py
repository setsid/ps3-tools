import os

from . import fself as _fself
from . import keys as _keys
from . import report as _report
from . import sign as _sign
from .errors import (DecryptionFailed, KeyNotFound, NotAnSce, SceError,
                     SigningFailed, TruncatedFile, UnsupportedSce)
from .self import SelfFile

__all__ = [
    "inspect", "decrypt", "sign", "fake_sign", "read", "Description",
    "SceError", "NotAnSce", "UnsupportedSce", "TruncatedFile", "KeyNotFound",
    "DecryptionFailed", "SigningFailed", "SelfFile", "VERSION",
]

VERSION = "1.0.0"


def _bytes_of(file):
    if isinstance(file, (bytes, bytearray, memoryview)):
        return bytes(file), ""
    path = os.fspath(file)
    with open(path, "rb") as handle:
        return handle.read(), path


def _klic(klicensee):
    if not klicensee:
        return b""
    if isinstance(klicensee, (bytes, bytearray)):
        return bytes(klicensee)
    text = str(klicensee).strip().replace(" ", "")
    try:
        return bytes.fromhex(text)
    except ValueError:
        raise KeyNotFound(
            "the klicensee is not hex", field="klicensee",
            expected="32 hex characters", found=klicensee) from None


def read(file):
    data, path = _bytes_of(file)
    return SelfFile(data, path)


class Description:
    def __init__(self, self_file, metadata=None):
        self.file = self_file
        self.metadata = metadata
        self.fake_signed = _fself.is_fake_signed(self_file)

    @property
    def key_revision(self):
        return self.file.sce.key_revision

    @property
    def content_id(self):
        npdrm = self.npdrm
        return npdrm.content_id_text if npdrm else ""

    @property
    def npdrm(self):
        if self.fake_signed:
            return _fself.npdrm_block(self.file)
        return self.file.npdrm

    @property
    def npdrm_is_zeroed(self):
        return _fself.has_zeroed_npdrm(self.file)

    def lines(self):
        return _report.describe(self.file, self.metadata)

    def text(self):
        return "\n".join(self.lines())


def inspect(file, klicensee="", keys_path=""):
    parsed = read(file)
    if _fself.is_fake_signed(parsed):
        return Description(parsed)
    store = _keys.load(keys_path) if keys_path else None
    try:
        metadata = parsed.decrypt_metadata(_klic(klicensee), store)
    except SceError:
        metadata = None
    return Description(parsed, metadata)


def decrypt(file, klicensee="", keys_path=""):
    parsed = read(file)
    if _fself.is_fake_signed(parsed):
        return _fself.to_elf(parsed)
    store = _keys.load(keys_path) if keys_path else None
    return parsed.to_elf(_klic(klicensee), store)


def sign(elf, template, klicensee="", keys_path="", filename="",
         key_revision=None, grown_segments=False):
    parsed = template if isinstance(template, SelfFile) else read(template)
    if isinstance(elf, (str, os.PathLike)):
        with open(os.fspath(elf), "rb") as handle:
            elf = handle.read()
    elf = bytes(elf)
    if _fself.is_fake_signed(parsed):
        return _fself.rebuild(parsed, elf)
    store = _keys.load(keys_path) if keys_path else None
    return _sign.rebuild(parsed, elf, _klic(klicensee), store,
                         filename=filename, key_revision=key_revision,
                         grown_segments=grown_segments)


def fake_sign(elf, template, klicensee="", keys_path="", filename=""):
    parsed = template if isinstance(template, SelfFile) else read(template)
    if isinstance(elf, (str, os.PathLike)):
        with open(os.fspath(elf), "rb") as handle:
            elf = handle.read()
    elf = bytes(elf)
    if _fself.is_fake_signed(parsed):
        return _fself.rebuild(parsed, elf)
    store = _keys.load(keys_path) if keys_path else None
    return _fself.from_retail(parsed, elf, filename=filename,
                              klicensee=_klic(klicensee), store=store)
