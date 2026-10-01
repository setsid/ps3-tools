import os

HOME = os.path.expanduser("~")

BO1_KLIC = "AF0A8F0A8909F09234091AFADF909AF0"
BO2_MP_KLIC = "8C10AC1473DF38ADD7A4F2EE8C838DAB"
IW_KLIC = "496E66696E697479576172644B657900"
FREE_KLIC = "72F990788F9CFF745725F08E4C128387"


class Sample:
    def __init__(self, key, path, klicensee="", note="", kind="self"):
        self.key = key
        self.path = os.path.join(HOME, path)
        self.klicensee = klicensee
        self.note = note
        self.kind = kind

    @property
    def there(self):
        return os.path.isfile(self.path)

    @property
    def size(self):
        return os.path.getsize(self.path) if self.there else 0

    def __repr__(self):
        return f"<Sample {self.key}>"


SAMPLES = [
    Sample("bo1-bles01031", "bo1-BLES01031/stock/t5mp_ps3f.self", BO1_KLIC,
           "BO1 EU multiplayer, key revision 0x0010"),
    Sample("bo1-blus30591", "bo1-regions/BLUS30591_t5mp_ps3f.self", BO1_KLIC,
           "BO1 US multiplayer"),
    Sample("bo1-bles01031-sp", "bo1-BLES01031/t5_ps3f.self", BO1_KLIC,
           "BO1 EU single player"),

    Sample("bo2-bles01717-eboot", "bo2-BLES01717-stock/EBOOT.BIN",
           FREE_KLIC, "BO2 EU EBOOT, key revision 0x001C"),
    Sample("bo2-bles01717-sp", "bo2-BLES01717-stock/t6_ps3f.self",
           BO2_MP_KLIC, "BO2 EU single player"),
    Sample("bo2-bles01717-mp", "bo2-BLES01717-stock/t6mp_ps3f.self",
           BO2_MP_KLIC, "BO2 EU multiplayer"),
    Sample("bo2-blus31140-eboot", "bo2/blus31140/BLUS31140 ORIGINAL/EBOOT.BIN",
           FREE_KLIC, "BO2 US EBOOT"),
    Sample("bo2-blus31140-sp", "bo2/blus31140/BLUS31140 ORIGINAL/t6_ps3f.self",
           BO2_MP_KLIC, "BO2 US single player"),
    Sample("bo2-blus31140-mp",
           "bo2/blus31140/BLUS31140 ORIGINAL/t6mp_ps3f.self",
           BO2_MP_KLIC, "BO2 US multiplayer"),

    Sample("mw3-eboot", "mw3/tu124/USRDIR/EBOOT.BIN", FREE_KLIC,
           "MW3 EBOOT, key revision 0x0019"),
    Sample("mw3-sp", "mw3/tu124/USRDIR/default.self", IW_KLIC,
           "MW3 single player"),
    Sample("mw3-mp", "mw3/tu124/USRDIR/default_mp.self", IW_KLIC,
           "MW3 multiplayer"),
    Sample("mw3-bles01428", "mw3-regions/BLES01428_default_mp.self", IW_KLIC,
           "MW3 BLES01428 multiplayer, fake signed", kind="fself"),

    Sample("mw2-eboot", "mw2-BLES00683/stock/EBOOT.BIN", FREE_KLIC,
           "MW2 EBOOT"),
    Sample("mw2-sp", "mw2-BLES00683/stock/default.self", IW_KLIC,
           "MW2 single player"),
    Sample("mw2-mp", "mw2-BLES00683/stock/default_mp.self", IW_KLIC,
           "MW2 multiplayer"),

    Sample("npeb00756-fself", "bo1-regions/NPEB00756_t5mp_ps3f.self",
           BO1_KLIC, "BO1 digital EU, fake signed", kind="fself"),
    Sample("npub30787-fself", "mw3-regions/NPUB30787_default_mp.self",
           IW_KLIC, "MW3 digital US, fake signed", kind="fself"),
]

BY_KEY = {sample.key: sample for sample in SAMPLES}

PAIRS = [
    ("bo1-patched", "bo1-BLES01031/t5mp_ps3f.self",
     "bo1-BLES01031/t5mp_ps3f.xuid.self", BO1_KLIC),
    ("bo2-eboot-rebuilt", "bo2/backup/EBOOT.BIN",
     "bo2/blus31140/rebuilt/EBOOT.BIN", BO2_MP_KLIC),
    ("bo2-mp-rebuilt", "bo2/backup/t6mp_ps3f.self",
     "bo2/blus31140/rebuilt/t6mp_ps3f.self", BO2_MP_KLIC),
]

BO1_ELF_SHA1 = "acccd87f23f84d72f7e9a5d5f174e4759f12f84a"
BO1_ELF_SIZE = 11906144


def present():
    return [sample for sample in SAMPLES if sample.there]


def selfs():
    return [s for s in present() if s.kind == "self"]


def fselfs():
    return [s for s in present() if s.kind == "fself"]
