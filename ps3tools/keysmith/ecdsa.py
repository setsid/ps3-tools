import hashlib
import os

from .errors import SigningFailed

LDR_CURVE_BYTES = 121
VSH_CURVE_BYTES = 120

HALF_BYTES = 21
SIGNATURE_BYTES = HALF_BYTES * 2


class Curve:
    def __init__(self, p, a, b, order, gx, gy, ctype=0):
        self.p = p
        self.a = a
        self.b = b
        self.order = order
        self.g = (gx, gy)
        self.ctype = ctype

    def holds(self, candidate):
        if candidate is None:
            return False
        x, y = candidate
        if not (0 <= x < self.p and 0 <= y < self.p):
            return False
        return (y * y - x * x * x - self.a * x - self.b) % self.p == 0

    def __repr__(self):
        return f"<Curve ctype=0x{self.ctype:02X} {self.p.bit_length()} bit>"


def default_path(name="ldr_curves"):
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "data", name)


_CACHE = {}


def load(path=""):
    path = path or default_path()
    key = os.path.abspath(path)
    if key in _CACHE:
        return _CACHE[key]
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        if not os.path.exists(path):
            raise SigningFailed(
                "there is no curve table here. It is naehrwert's work and is "
                "not redistributed with this source, the same as the keys "
                "file. Put a copy of scetool's data folder at "
                + os.path.dirname(path) + ". Signing a file at key revision "
                "0x000A needs it, because that is where the curve the "
                "keyset's ctype names lives.",
                path=path, field="curve table") from None
        raise SigningFailed(f"the curve table could not be read "
                            f"({exc.strerror})", path=path,
                            field="curve table") from None
    if raw and len(raw) % LDR_CURVE_BYTES == 0:
        size = LDR_CURVE_BYTES
    elif raw and len(raw) % VSH_CURVE_BYTES == 0:
        size = VSH_CURVE_BYTES
    else:
        raise SigningFailed(
            "this curve table is not a whole number of entries",
            path=path, field="curve table", found=len(raw),
            expected=f"a multiple of {LDR_CURVE_BYTES} "
                     f"or {VSH_CURVE_BYTES}")
    clear = bytes(byte ^ 0xFF for byte in raw)
    curves = []
    for index in range(len(clear) // size):
        entry = clear[index * size:(index + 1) * size]
        at = 60 + (size - 5 * 20)
        curves.append(Curve(
            int.from_bytes(entry[0:20], "big"),
            int.from_bytes(entry[20:40], "big"),
            int.from_bytes(entry[40:60], "big"),
            int.from_bytes(entry[60:at], "big"),
            int.from_bytes(entry[at:at + 20], "big"),
            int.from_bytes(entry[at + 20:at + 40], "big"),
            index))
    _CACHE[key] = curves
    return curves


def curve(ctype, path=""):
    curves = load(path)
    index = int(ctype)
    if not 0 <= index < len(curves):
        raise SigningFailed(
            f"there is no curve {index} in a table of {len(curves)}",
            path=path or default_path(), field="ctype", found=index,
            expected=f"< {len(curves)}")
    return curves[index]


def _add(curve_, left, right):
    if left is None:
        return right
    if right is None:
        return left
    p = curve_.p
    x1, y1 = left
    x2, y2 = right
    if x1 == x2 and (y1 + y2) % p == 0:
        return None
    if left == right:
        slope = (3 * x1 * x1 + curve_.a) * pow(2 * y1, -1, p) % p
    else:
        slope = (y2 - y1) * pow((x2 - x1) % p, -1, p) % p
    x3 = (slope * slope - x1 - x2) % p
    return (x3, (slope * (x1 - x3) - y1) % p)


def multiply(curve_, scalar, point):
    result = None
    scalar = int(scalar)
    if scalar < 0:
        raise SigningFailed("a scalar cannot be negative", field="scalar",
                            found=scalar)
    while scalar:
        if scalar & 1:
            result = _add(curve_, result, point)
        point = _add(curve_, point, point)
        scalar >>= 1
    return result


def point(blob):
    raw = bytes(blob)
    if not raw or len(raw) % 2:
        raise SigningFailed("a public key is two halves of equal length",
                            field="public key", found=len(raw))
    half = len(raw) // 2
    return (int.from_bytes(raw[:half], "big"),
            int.from_bytes(raw[half:], "big"))


def _hash_value(curve_, digest):
    return int.from_bytes(bytes(digest), "big") % curve_.order


def split(signature):
    raw = bytes(signature)
    if len(raw) < SIGNATURE_BYTES:
        raise SigningFailed(
            "a signature is two halves of 21 bytes", field="signature",
            expected=SIGNATURE_BYTES, found=len(raw))
    return (int.from_bytes(raw[:HALF_BYTES], "big"),
            int.from_bytes(raw[HALF_BYTES:SIGNATURE_BYTES], "big"))


def verify(curve_, public, digest, signature):
    order = curve_.order
    r, s = split(signature)
    if not (0 < r < order and 0 < s < order):
        return False
    key = public if isinstance(public, tuple) else point(public)
    if not curve_.holds(key):
        return False
    value = _hash_value(curve_, digest)
    inverse = pow(s, -1, order)
    found = _add(curve_,
                 multiply(curve_, value * inverse % order, curve_.g),
                 multiply(curve_, r * inverse % order, key))
    if found is None:
        return False
    return found[0] % order == r


def sign(curve_, private, digest, nonce=None):
    order = curve_.order
    key = int.from_bytes(bytes(private), "big")
    if not key:
        raise SigningFailed(
            "this keyset has no private key, so it can check a signature "
            "and cannot make one. The keys file carries a private key for "
            "NPDRM key revisions 0x0001, 0x0004, 0x0007 and 0x000A, and "
            "zeros for every other", field="private key", found="zero")
    if key >= order:
        raise SigningFailed(
            "this private key is larger than the order of the curve its "
            "keyset's ctype names, so the key and the curve do not belong "
            "together", field="private key",
            found=f"{key.bit_length()} bits",
            expected=f"< {order.bit_length()} bits")
    value = _hash_value(curve_, digest)
    while True:
        k = int(nonce) % order if nonce is not None else _random_scalar(order)
        made = _halves(curve_, key, value, k)
        if made is not None:
            return made
        if nonce is not None:
            raise SigningFailed(
                "this nonce gives a signature with a half of zero, which is "
                "not a signature. Any other nonce will do",
                field="nonce", found=k)


def _halves(curve_, key, value, k):
    order = curve_.order
    if not k:
        return None
    found = multiply(curve_, k, curve_.g)
    if found is None:
        return None
    r = found[0] % order
    if not r:
        return None
    s = (value + r * key) * pow(k, -1, order) % order
    if not s:
        return None
    return r.to_bytes(HALF_BYTES, "big") + s.to_bytes(HALF_BYTES, "big")


def _random_scalar(order):
    while True:
        value = int.from_bytes(os.urandom((order.bit_length() + 7) // 8),
                               "big")
        if 0 < value < order:
            return value


def digest_of(data):
    return hashlib.sha1(bytes(data)).digest()
