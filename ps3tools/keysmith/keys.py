import os
import re

from .errors import KeyNotFound, SceError

SECTION = re.compile(r"^\[([^\]]+)\]\s*$")
SETTING = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


class KeySet:
    def __init__(self, name, fields, source="", line=0):
        self.name = name
        self.fields = fields
        self.source = source
        self.line = line

    def _hex(self, field, required=True):
        raw = self.fields.get(field, "")
        if not raw:
            if required:
                raise KeyNotFound(f"keyset [{self.name}] has no {field}",
                                  path=self.source, field=field)
            return b""
        try:
            return bytes.fromhex(raw)
        except ValueError:
            raise KeyNotFound(f"keyset [{self.name}] has a {field} that is "
                              f"not hex", path=self.source, field=field,
                              found=raw) from None

    @property
    def type(self):
        return self.fields.get("type", "")

    @property
    def self_type(self):
        return self.fields.get("self_type", "")

    @property
    def revision(self):
        raw = self.fields.get("revision", "")
        if not raw:
            return None
        try:
            return int(raw, 16)
        except ValueError:
            return None

    @property
    def version(self):
        raw = self.fields.get("version", "")
        try:
            return int(raw, 16) if raw else 0
        except ValueError:
            return 0

    @property
    def erk(self):
        return self._hex("erk")

    @property
    def riv(self):
        return self._hex("riv")

    @property
    def key(self):
        return self._hex("key")

    @property
    def public(self):
        return self._hex("pub", required=False)

    @property
    def private(self):
        return self._hex("priv", required=False)

    @property
    def curve_type(self):
        raw = self.fields.get("ctype", "")
        try:
            return int(raw, 16) if raw else 0
        except ValueError:
            return 0

    def __repr__(self):
        rev = self.revision
        return (f"<KeySet {self.name} {self.self_type} "
                f"rev={'-' if rev is None else f'0x{rev:04X}'}>")


class KeyStore:
    def __init__(self, keysets, source=""):
        self.keysets = list(keysets)
        self.source = source

    @classmethod
    def from_text(cls, text, source=""):
        keysets = []
        name = ""
        fields = {}
        start = 0
        for number, raw in enumerate(text.splitlines(), start=1):
            line = raw.strip()
            if not line or line.startswith(("#", ";")):
                continue
            header = SECTION.match(line)
            if header:
                if name:
                    keysets.append(KeySet(name, fields, source, start))
                name = header.group(1)
                fields = {}
                start = number
                continue
            setting = SETTING.match(line)
            if not setting:
                raise SceError(
                    f"line {number} is neither a [section] nor a name=value "
                    f"setting", path=source, field="keys file", found=line)
            if not name:
                raise SceError(f"line {number} sets a value before any "
                               f"[section]", path=source, field="keys file",
                               found=line)
            fields[setting.group(1)] = setting.group(2)
        if name:
            keysets.append(KeySet(name, fields, source, start))
        if not keysets:
            raise SceError("no keysets in this file", path=source,
                           field="keys file")
        return cls(keysets, source)

    @classmethod
    def from_file(cls, path):
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
        except OSError as exc:
            if not os.path.exists(path):
                raise SceError(
                    "there is no keys file here. The keyset is naehrwert's "
                    "work and is not redistributed with this source, the "
                    "same as scetool never was. Put a copy of scetool's data "
                    "folder at " + os.path.dirname(path) + ". It has to "
                    "carry key revisions 0010, 0019 and 001C, which are what "
                    "Black Ops 1, Modern Warfare 3 and Black Ops II are "
                    "signed with.", path=path, field="keys file") from None
            raise SceError(f"the keys file could not be read "
                           f"({exc.strerror})",
                           path=path, field="keys file") from None
        return cls.from_text(raw.decode("latin-1"), source=str(path))

    def named(self, name):
        found = [keyset for keyset in self.keysets if keyset.name == name]
        if not found:
            raise KeyNotFound(f"no keyset named [{name}]", path=self.source,
                              field="keys file")
        if len(found) > 1:
            raise KeyNotFound(f"[{name}] appears {len(found)} times and it "
                              f"should appear once", path=self.source,
                              field="keys file")
        return found[0]

    def named_key(self, name):
        return self.named(name).key

    def candidates(self, self_type, revision):
        return [keyset for keyset in self.keysets
                if keyset.type == "SELF"
                and keyset.self_type == self_type
                and keyset.revision == revision]

    def require_candidates(self, self_type, revision, path=""):
        found = self.candidates(self_type, revision)
        if not found:
            known = sorted({f"0x{k.revision:04X}" for k in self.keysets
                            if k.type == "SELF" and k.self_type == self_type
                            and k.revision is not None})
            raise KeyNotFound(
                f"no {self_type} keyset for key revision 0x{revision:04X}. "
                f"This keys file has {', '.join(known) or 'none'}",
                path=path or self.source, field="key revision",
                found=revision)
        return found


def default_path():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "data", "keys")


_CACHE = {}


def load(path=""):
    path = path or default_path()
    key = os.path.abspath(path)
    if key not in _CACHE:
        _CACHE[key] = KeyStore.from_file(path)
    return _CACHE[key]
