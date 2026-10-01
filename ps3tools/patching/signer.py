import os

from ps3tools import keysmith

from .scetool import (FIELD_TITLES, REQUIRED_FIELDS, ScetoolError,
                      read_header, reached_app_info)

HEN_KEY_REVISION = 0x000A


class Signer:
    def __init__(self, keys_path="", firmware_kind=""):
        self.keys_path = keys_path
        self.firmware_kind = str(firmware_kind or "").strip().lower()

    @property
    def key_revision(self):
        if self.firmware_kind == "hen":
            return HEN_KEY_REVISION
        return None

    @property
    def problem(self):
        from ps3tools.keysmith import keys as keymod
        try:
            keymod.load(self.keys_path)
        except keysmith.SceError as exc:
            return str(exc)
        except Exception as exc:                            # noqa: BLE001
            return f"the keys could not be loaded: {exc}"
        return ""

    @property
    def available(self):
        return not self.problem

    def describe(self, path, klicensee=None):
        try:
            return keysmith.inspect(path, klicensee or "", self.keys_path)
        except keysmith.SceError as exc:
            raise ScetoolError(str(exc)) from None

    def info(self, path, klicensee=None):
        name = os.path.basename(path)
        described = self.describe(path, klicensee)
        output = described.text()
        found, unreadable = read_header(output)
        missing = [field for field in REQUIRED_FIELDS if field not in found]
        if missing and described.npdrm_is_zeroed:
            raise ScetoolError(
                f"{name} carries an NPDRM block that is entirely zero. It has "
                f"been rebuilt by a tool that dropped it, and a console that "
                f"checks licences answers 8001000F to a file in that state. "
                f"The licence type, application type, content ID and CID_FN "
                f"hash all have to come from the retail file it was made "
                f"from, so put the stock file back and patch that.")
        if missing and not reached_app_info(output):
            lines = [line for line in output.splitlines() if line.strip()]
            ended = lines[-1].strip() if lines else "nothing at all"
            raise ScetoolError(
                f"reading {name} stopped before it printed the details. What "
                f"came back is {len(lines)} line(s), ending at {ended!r}, and "
                f"it never reached the Application Info block. Nothing here "
                f"says anything is wrong with the file: this is a read that "
                f"did not finish. The usual cause is the copy taken off the "
                f"console being short of the whole file. What was read:\n"
                f"{output}")
        if missing:
            parts = []
            absent = [f for f in missing if f not in unreadable]
            if absent:
                parts.append(f"{name} has no "
                             + ", ".join(FIELD_TITLES[f] for f in absent)
                             + " in its header")
            for field in (f for f in missing if f in unreadable):
                parts.append(f"{name} gives its {FIELD_TITLES[field]} as "
                             f"{unreadable[field]!r}, which this tool does "
                             f"not recognise")
            raise ScetoolError(
                "; ".join(parts) + f". It is not one of the signed binaries "
                f"this tool knows how to rebuild. What was read:\n{output}")
        found["raw"] = output
        found["fake_signed"] = described.fake_signed
        return found

    def decrypt(self, path, destination, klicensee=None):
        try:
            elf = keysmith.decrypt(path, klicensee or "", self.keys_path)
        except keysmith.SceError as exc:
            raise ScetoolError(str(exc)) from None
        if destination:
            with open(destination, "wb") as handle:
                handle.write(elf)
        return elf

    def sign(self, profile, info, source, elf_path, destination, target_name,
             klicensee=None, grown_segments=False):
        del profile, info
        try:
            with open(elf_path, "rb") as handle:
                elf = handle.read()
        except OSError as exc:
            raise ScetoolError(f"the patched ELF could not be read: "
                               f"{exc}") from None
        try:
            template = keysmith.read(source)
            if template.is_fake_signed:
                out = keysmith.fake_sign(elf, template, klicensee or "",
                                         self.keys_path,
                                         filename=target_name or "")
            else:
                out = keysmith.sign(elf, template, klicensee or "",
                                    self.keys_path,
                                    filename=target_name or "",
                                    key_revision=self.key_revision,
                                    grown_segments=grown_segments)
        except keysmith.SceError as exc:
            raise ScetoolError(str(exc)) from None
        except OSError as exc:
            raise ScetoolError(f"the file being rebuilt could not be read: "
                               f"{exc}") from None
        with open(destination, "wb") as handle:
            handle.write(out)
        if template.is_fake_signed:
            how = "fake signed"
        elif self.key_revision is None:
            how = "re-signed"
        else:
            how = f"re-signed at key revision 0x{self.key_revision:04X}"
        return (f"{how} {os.path.basename(destination)}, {len(out)} bytes")
