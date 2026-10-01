import os
import sys

_ISO = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "iso")
if _ISO not in sys.path:
    sys.path.insert(0, _ISO)

import make_fixtures                                             # noqa: E402

AWKWARD_NAME = ("Gran Turismo 5 & Prologue, Collector's Edition "
                "[BCES00569] (Europe).iso")

COLLIDING_NAMES = ("Metal Gear Solid 4 [BLES00246].iso",
                   "Metal Gear Solid 4 [BLUS30109].iso")

LYING_NAME = "Definitely A PS3 Game [PS3ISO].iso"


def _write(folder, name, blob):
    path = os.path.join(folder, name)
    with open(path, "wb") as handle:
        handle.write(blob)
    return path


def ps3(folder, name="game.iso", pad_to=None):
    return _write(folder, name, make_fixtures.build_ps3_bridge(pad_to=pad_to))


def ps3_udf(folder, name="udf.iso", pad_to=None):
    return _write(folder, name, make_fixtures.build_ps3_udf(pad_to=pad_to))


def ps2(folder, name="ps2.iso", pad_to=None):
    return _write(folder, name, make_fixtures.build_ps2(pad_to=pad_to))


def not_an_image(folder, name="holiday.iso", size=64 * 1024):
    return _write(folder, name, make_fixtures.build_not_an_iso(size=size))


def truncated(folder, name="cut-short.iso", keep=40 * 1024):
    return _write(folder, name, make_fixtures.build_truncated(keep=keep))
