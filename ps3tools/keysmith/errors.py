class SceError(Exception):
    def __init__(self, message, path="", field="", expected=None, found=None):
        self.path = str(path or "")
        self.field = field
        self.expected = expected
        self.found = found
        parts = []
        if self.path:
            parts.append(self.path)
        if field:
            parts.append(field)
        head = ": ".join(parts)
        detail = message
        if expected is not None or found is not None:
            detail = (f"{message} (expected {_show(expected)}, "
                      f"found {_show(found)})")
        super().__init__(f"{head}: {detail}" if head else detail)


class NotAnSce(SceError):
    pass


class UnsupportedSce(SceError):
    pass


class TruncatedFile(SceError):
    pass


class KeyNotFound(SceError):
    pass


class DecryptionFailed(SceError):
    pass


class SigningFailed(SceError):
    pass


def _show(value):
    if isinstance(value, (bytes, bytearray)):
        return value.hex().upper()
    if isinstance(value, int):
        return f"0x{value:X}"
    return repr(value)
