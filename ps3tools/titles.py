UPDATE_MANIFEST_URL = ("https://a0.ww.np.dl.playstation.net/tpl/np/"
                       "{title_id}/{title_id}-ver.xml")

BO2_KLICENSEE = "8C10AC1473DF38ADD7A4F2EE8C838DAB"
MW3_KLICENSEE = "496E66696E697479576172644B657900"
MW2_KLICENSEE = MW3_KLICENSEE
BO1_KLICENSEE = "AF0A8F0A8909F09234091AFADF909AF0"

FREE = None


PATCH_SITES = {
    "bo2-campaign": {
        "image": "v119.elf",
        "vaddr": 0x004A80F0,
        "file_offset": 0x004980F0,
        "stock_is": "bl",
        "patched": b"\x60\x00\x00\x00",
        "note": "a bl to the CRM logging call, replaced with a nop",
    },
    "bo2-multiplayer": {
        "image": "mp.elf",
        "vaddr": 0x0050B414,
        "file_offset": 0x004FB414,
        "stock_is": "bl",
        "patched": b"\x60\x00\x00\x00",
        "note": "a bl to the CRM logging call, replaced with a nop",
    },
    "mw3-multiplayer": {
        "image": "default_mp.elf",
        "vaddr": 0x00340D20,
        "file_offset": 0x00330D20,
        "stock": b"\x60\x7C\x00\x00",
        "patched": b"\x3B\x80\x00\x00",
        "note": "the account identifier comparison, forced to the good path",
    },
    "mw2-multiplayer": {
        "image": "default_mp.elf",
        "located_by": "pattern",
        "note": ("one instruction in the auth reply parser, sent into a code "
                 "cave that seeds the identity cache with the server's own "
                 "user ID"),
    },
    "bo1-multiplayer": {
        "image": "t5mp.elf",
        "located_by": "pattern",
        "note": ("the call that hashes the online ID, sent into a code cave "
                 "that hashes the account ID instead"),
    },
}

NOP = b"\x60\x00\x00\x00"


def binary(name, klicensee, site, image, purpose):
    return {"name": name, "klicensee": klicensee, "site": site,
            "image": image, "purpose": purpose}


BO2_BINARIES = (
    binary("EBOOT.BIN", FREE, "bo2-campaign", "v119.elf",
           "campaign and zombies"),
    binary("t6_ps3f.self", BO2_KLICENSEE, "bo2-campaign", "v119.elf",
           "campaign and zombies, the copy the game actually spawns"),
    binary("t6mp_ps3f.self", BO2_KLICENSEE, "bo2-multiplayer", "mp.elf",
           "multiplayer"),
)

BO1_BINARIES = (
    binary("t5mp_ps3f.self", BO1_KLICENSEE, "bo1-multiplayer", "t5mp.elf",
           "multiplayer"),
    binary("t5_ps3f.self", BO1_KLICENSEE, None, None,
           "campaign and zombies; unaffected"),
    binary("EBOOT.BIN", FREE, None, None,
           "the launcher; unaffected"),
)

MW2_BINARIES = (
    binary("default_mp.self", MW2_KLICENSEE, "mw2-multiplayer",
           "default_mp.elf", "multiplayer"),
    binary("default.self", MW2_KLICENSEE, None, None,
           "campaign and Spec Ops; unaffected"),
)

MW3_BINARIES = (
    binary("default_mp.self", MW3_KLICENSEE, "mw3-multiplayer",
           "default_mp.elf", "multiplayer"),
    binary("default.self", MW3_KLICENSEE, None, None,
           "campaign and Spec Ops; unaffected"),
)


BO2_TITLE_IDS = (
    "BCKS10223", "BCKS10232", "BCUS91450",
    "BLES01717", "BLES01718", "BLES01719", "BLES01720",
    "BLJM60548", "BLJM60549", "BLJM61109", "BLJM61110", "BLJM61230",
    "BLJM61231",
    "BLUS31011", "BLUS31080", "BLUS31140", "BLUS31141", "BLUS41005",
    "NPEB01204", "NPEB01205", "NPEB01206", "NPEB01207",
    "NPUB31054", "NPUB31055", "NPUB31056",
)

MW2_TITLE_IDS = (
    "BLES00683", "BLES00684", "BLES00685", "BLES00686", "BLES00687",
    "BLES00690",
    "BLUS30377",
)

MW3_TITLE_IDS = (
    "BCKS10195",
    "BLES01428", "BLES01429", "BLES01430", "BLES01431", "BLES01432",
    "BLES01433", "BLES01434",
    "BLJM60404", "BLJM60422", "BLJM60534", "BLJM60535", "BLJM61111",
    "BLJM61112",
    "BLUS30838", "BLUS30872", "BLUS30887",
    "NPEB00964", "NPEB00965", "NPEB00966", "NPEB00967", "NPEB00968",
    "NPEB00977", "NPEB00978",
    "NPEB90450", "NPEB90451",
    "NPUB30787", "NPUB30788",
)

BO1_TITLE_IDS = (
    "BLES01031",
    "BLES01032",
    "BLES01033",
    "BLES01034",
    "BLES01035",
    "BLES01105",
    "BLUS30591",
    "BLJM60286", "BLJM60287",
    "NPEB00756", "NPUB30584",
)

NOT_A_TITLE = ("BLJM61034",)


TITLES = {
    "bo1": {
        "key": "bo1",
        "name": "Call of Duty: Black Ops",
        "short": "Black Ops 1",
        "binaries": BO1_BINARIES,
        "title_ids": BO1_TITLE_IDS,
        "latest_update": "1.13",
        "verified_update": "1.13",
        "repo": "https://github.com/setsid/bo1-ps3-stats-fix",
        "symptom": ("Multiplayer opens at rank 1 every time and nothing you "
                    "do is kept, on any PSN account made after late 2018. "
                    "The game asks the server about an identity the server "
                    "has never held, so there is nothing to send back."),
        "set_advice": ("Only the multiplayer binary is changed. The campaign "
                       "and the launcher are left alone."),
        "advice": ("The fix reads your account ID out of np_cache.dat and "
                   "puts a readable copy of that file in the game's own "
                   "folder for the game to read. It is tied to the account "
                   "that was signed in when it ran: sign in with a different "
                   "PSN account and run the fix again. The file is re-signed "
                   "using the content ID, application type and key revision "
                   "read back off your own copy. Keep the backup: it is the "
                   "only way back."),
        "publishes_update_hashes": False,
        "skus": {
            "BLES01031": {"region": "Europe", "updates": {}},
            "BLUS30591": {"region": "North America", "updates": {}},
        },
    },
    "bo2": {
        "key": "bo2",
        "name": "Call of Duty: Black Ops II",
        "short": "Black Ops II",
        "binaries": BO2_BINARIES,
        "title_ids": BO2_TITLE_IDS,
        "latest_update": "1.19",
        "verified_update": "1.19",
        "repo": "https://github.com/setsid/bo2-ps3-psn-freeze-fix",
        "symptom": ("The game freezes on PS3 while a PSN session is active. "
                    "It is a logging fault in the game. Your connection is "
                    "fine and your account has not been banned."),
        "set_advice": ("All three files carry the binary and all three have "
                       "to end up fixed. Patching only the multiplayer one "
                       "leaves campaign and zombies freezing."),
        "advice": ("Each file is re-signed using the content ID, application "
                   "type and key revision read back off your own copy, so it "
                   "boots the way the original did rather than depending on "
                   "the extra custom firmware controls being left switched "
                   "on. Keep the backups: they are the only way back, and an "
                   "original cannot be rebuilt from a patched copy."),
        "skus": {
            "BLUS31011": {"region": "North America",
                          "updates": {
                              "1.09": "a3557b87227c2c65193ecb2e9d637ed8"
                                      "da6e731e",
                              "1.19": "0aad7f0a4777f6ce82a3687d8ebc0f8d"
                                      "37bff6a9"}},
            "BLES01717": {"region": "Europe",
                          "updates": {
                              "1.09": "2fb88fe3bb68158b885a45c509be2355"
                                      "abdb8b97",
                              "1.19": "87c75a80a1df1518b5b2212c3c258ac7"
                                      "ef9094ac"}},
            "BLES01718": {"region": "Europe",
                          "updates": {
                              "1.09": "56d474a8e10f5b9114660ad8cd6b70b8"
                                      "4eb29517",
                              "1.19": "72269223d779d3c7dff0d5dbe86af17a"
                                      "9b807f1e"}},
            "BLUS31140": {"region": "North America",
                          "updates": {
                              "1.09": "e7ef3da3cb55f3931f5da20ba4871b8f"
                                      "c1cd667e",
                              "1.19": "af062f37bf01b04f5712cef9a7e7f931"
                                      "c9646458"}},
        },
    },
    "mw2": {
        "key": "mw2",
        "name": "Call of Duty: Modern Warfare 2",
        "short": "Modern Warfare 2",
        "binaries": MW2_BINARIES,
        "title_ids": MW2_TITLE_IDS,
        "latest_update": "1.14",
        "verified_update": "1.14",
        "repo": "https://github.com/jacob-schroeder/IW4-Binaries",
        "symptom": ("Multiplayer shows you at level 1 and keeps none of your "
                    "stats, on any PSN account made after late 2018. The "
                    "game works your identity out by hashing your online ID "
                    "and asks the server about that, and the server holds "
                    "you under a different one."),
        "set_advice": ("Only the multiplayer binary is changed. The campaign "
                       "and Spec Ops binary is left alone."),
        "advice": ("The correct identity is already in the reply the game is "
                   "reading when it signs in, so the fix takes it from there "
                   "instead of working one out. Nothing outside the game's "
                   "own folder is touched, and the fix is the same whichever "
                   "account you sign in with. Keep the backup: it is the "
                   "only way back."),
        "publishes_update_hashes": False,
        "skus": {},
    },
    "mw3": {
        "key": "mw3",
        "name": "Call of Duty: Modern Warfare 3",
        "short": "Modern Warfare 3",
        "binaries": MW3_BINARIES,
        "title_ids": MW3_TITLE_IDS,
        "latest_update": "1.24",
        "verified_update": "1.24",
        "repo": "https://github.com/setsid/mw3-ps3-psn-fix",
        "symptom": ("You reach a multiplayer lobby and are dropped back to "
                    "the menu about a second later, on any PSN account made "
                    "after late 2018. Campaign and Spec Ops are unaffected."),
        "set_advice": ("Only the multiplayer binary is changed. default.self "
                       "is campaign and Spec Ops and is left alone."),
        "advice": ("The file is re-signed using the content ID, application "
                   "type and key revision read back off your own copy, so it "
                   "boots the way the original did rather than depending on "
                   "the extra custom firmware controls being left switched "
                   "on. Keep the backup: it is the only way back, and the "
                   "original cannot be rebuilt from the patched copy."),
        "skus": {
            "BLUS30838": {"region": "North America",
                          "updates": {"1.24": "fc183a0e17a452dbcf492431668b"
                                              "1c96efbdc54c"}},
            "BLES01428": {"region": "Europe",
                          "updates": {"1.24": "a1fcbcb753bf36b4748fb8104699"
                                              "c56d9b6cc98c"}},
        },
    },
}

KNOWN_TITLE_IDS = {
    title_id: config["key"]
    for config in TITLES.values()
    for title_id in config["title_ids"]
    if title_id not in NOT_A_TITLE
}

VERIFIED_TITLE_IDS = {
    title_id: config["key"]
    for config in TITLES.values()
    for title_id in config["skus"]
}

USRDIR = "/dev_hdd0/game/{title_id}/USRDIR"


def normalise(title_id):
    return "".join(character for character in (title_id or "").upper()
                   if character.isalnum())


def config_for(title_id):
    key = KNOWN_TITLE_IDS.get(normalise(title_id))
    return TITLES.get(key) if key else None


def is_recognised(title_id):
    return normalise(title_id) in KNOWN_TITLE_IDS


def is_verified(title_id):
    return normalise(title_id) in VERIFIED_TITLE_IDS


def sku_for(title_id):
    config = config_for(title_id)
    if not config:
        return None
    return config["skus"].get(normalise(title_id))


def publishes_update_hashes(title_id):
    config = config_for(title_id)
    if config is None:
        return True
    return bool(config.get("publishes_update_hashes", True))


def verified_update_for(title_id):
    sku = sku_for(title_id)
    if not sku:
        return None
    config = config_for(title_id)
    return sku.get("verified_update") or (config or {}).get("verified_update")


def site_for(binary_record):
    return PATCH_SITES.get(binary_record.get("site")) if binary_record else None


def binaries_for(title_id):
    config = config_for(title_id)
    return config["binaries"] if config else ()


GENERIC_BINARY_NAMES = frozenset({"EBOOT.BIN"})


def naming_files(key):
    config = TITLES.get(key)
    if not config:
        return frozenset()
    return frozenset(record["name"] for record in config["binaries"]
                     if record["name"] not in GENERIC_BINARY_NAMES)


def keys_for_files(names):
    present = {str(name) for name in (names or ())}
    return tuple(key for key in TITLES
                 if naming_files(key) & present)


def usrdir_for(title_id):
    return USRDIR.format(title_id=normalise(title_id))


def update_for(title_id, sha1):
    sku = sku_for(title_id)
    if not sku:
        return None
    wanted = (sha1 or "").lower()
    for version, digest in sku.get("updates", {}).items():
        if digest == wanted:
            return version
    return None
