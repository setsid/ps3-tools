import ftplib
import hashlib
import os
import shutil
import struct
import tempfile

from ps3diag import parsers, patchstate
from ps3tools import titles

from . import backup as backups
from .scetool import (FIELD_TITLES, ScetoolError, SigningProfile,
                      title_id_from)

NOT_PATCHED = "not patched"
PATCHED = "patched"
UNRECOGNISED = "unrecognised"
NOT_EXAMINED = "not examined"
NO_SITE = "no patch site"
CANNOT_DECRYPT = "cannot decrypt"
REPLACED = "replaced"

SIGNING = {
    "bo1": SigningProfile(compressed="TRUE", skip_sections="FALSE",
                          use_template=False, carry_ids=True),
    "bo2": SigningProfile(compressed="TRUE", skip_sections="FALSE",
                          use_template=False, carry_ids=True),
    "mw3": SigningProfile(compressed="FALSE", skip_sections="TRUE",
                          use_template=True, carry_ids=False),
}

FIELD_FALLBACKS = {
    "bo1": {"auth_id": "1010000001000003", "vendor_id": "01000002",
            "app_version": "0001000000000000"},
    "bo2": {"auth_id": "1010000001000003", "vendor_id": "01000002",
            "app_version": "0001000000000000",
            "fw_version": "0004002000000000"},
    "mw3": {"auth_id": "1010000001000003", "vendor_id": "01000002",
            "app_version": "0001000000000000",
            "fw_version": "0004000000000000"},
}

SIGN_FIELDS = ("key_revision", "self_type", "app_type", "licence_type",
               "content_id", "auth_id", "vendor_id", "app_version",
               "fw_version")

CARRIED_FIELDS = ("self_type", "app_type", "licence_type",
                  "content_id", "cid_fn_hash")


class PatchFailed(Exception):
    pass


def cannot_decrypt_detail(title_id, name, verified, reason=""):
    title_id = (title_id or "").upper()
    if verified:
        return (f"{name} could not be unlocked, even though {title_id} is a "
                f"release this fix has worked on before. The copy on the "
                f"console may have been replaced or rebuilt by something "
                f"else. Nothing has been changed"
                + (f". {reason}" if reason else ""))
    return (f"{name} could not be unlocked. {title_id} is a release of this "
            f"game that signs its files differently from the ones this fix "
            f"has been proved on, so this tool cannot patch it. Nothing is "
            f"wrong with your console or your copy of the game, and nothing "
            f"has been changed. Quote {title_id} if you report this"
            + (f". {reason}" if reason else ""))


def _sha1(data):
    return hashlib.sha1(data).hexdigest()


def _is_bl(word):
    value = struct.unpack(">I", word)[0]
    return (value >> 26) == 18 and bool(value & 1)


def _bytes_state(site, word):
    if word == site.get("patched"):
        return PATCHED
    stock = site.get("stock")
    if stock is not None and word == stock:
        return NOT_PATCHED
    if site.get("stock_is") == "bl" and _is_bl(word):
        return NOT_PATCHED
    return None


def pattern_site_state(image, kind):
    found = patchstate.decrypted_state(image, kind)
    if found.get("tool_fault"):
        return NOT_EXAMINED, (
            f"{found.get('missing') or 'a file this program needs'} is not "
            f"part of this build of the program, so the patch site was never "
            f"looked at. This is a fault in this program. Nothing is wrong "
            f"with the file on the console.")
    if found["state"] == patchstate.UNKNOWN:
        return UNRECOGNISED, found["evidence"]
    return (PATCHED if found["state"] == patchstate.PATCHED else NOT_PATCHED,
            found["evidence"])


def looks_like(config, site_name, image, kind):
    for record in config.get("binaries", ()):
        other = record.get("site")
        if not other or other == site_name:
            continue
        found = titles.PATCH_SITES.get(other)
        if not found:
            continue
        state, _detail = site_state(found, image, kind)
        if state in (PATCHED, NOT_PATCHED):
            return other
    return ""


def replaced_detail(name, config, looks_like_site):
    purpose = ""
    for record in config.get("binaries", ()):
        if record.get("site") == looks_like_site:
            purpose = record.get("purpose", "")
            break
    site = titles.PATCH_SITES.get(looks_like_site) or {}
    other = site.get("image") or looks_like_site
    return (f"{name} is not the binary it is supposed to be. What is in it is "
            f"{other}"
            + (f", the one that carries {purpose}" if purpose else "")
            + f". A file with this name holding another of the game's "
              f"binaries has been replaced, which a mod menu does when it "
              f"puts a re-signed copy of one in place of another. It is left "
              f"alone: the fix's site means something else inside it, and "
              f"patching it would produce a file that starts and then fails.")


def site_offset(site, image, kind):
    if site.get("located_by") != "pattern":
        return site.get("file_offset")
    return patchstate.decrypted_state(image, kind).get("offset")


def site_state(site, image, kind):
    if site.get("located_by") == "pattern":
        return pattern_site_state(image, kind)
    offset = site["file_offset"]
    if len(image) < offset + 4:
        return UNRECOGNISED, (
            f"the decrypted binary is {len(image)} bytes, and the patch site "
            f"for this title is at {offset:08X}, past the end of it")
    word = bytes(image[offset:offset + 4])

    found = patchstate.decrypted_state(image, kind)
    if found.get("tool_fault"):
        return NOT_EXAMINED, (
            f"{found.get('missing') or 'a file this program needs'} is not "
            f"part of this build of the program, so the patch site was never "
            f"looked at. This is a fault in this program. Nothing is wrong "
            f"with the file on the console.")
    if found["state"] == patchstate.UNKNOWN:
        return UNRECOGNISED, found["evidence"]
    candidates = found.get("offsets") or (
        (found["offset"],) if found.get("offset") is not None else ())
    if offset not in candidates:
        return UNRECOGNISED, (
            f"the fix's own site finding puts the patch at file offset "
            f"{found.get('offset', 0):08X}, where the verified table for this "
            f"title says {offset:08X}. This is not the build the fix was "
            f"written against")

    by_finder = PATCHED if found["state"] == patchstate.PATCHED else NOT_PATCHED
    by_bytes = _bytes_state(site, word)
    if by_bytes is None:
        return UNRECOGNISED, (
            f"the four bytes at file offset {offset:08X} are "
            f"{word.hex().upper()}, which is neither the stock nor the "
            f"patched instruction for this title")
    if by_bytes != by_finder:
        return UNRECOGNISED, (
            f"the four bytes at file offset {offset:08X} read as {by_bytes} "
            f"and the fix's own check reads as {by_finder}")
    return by_bytes, (f"the four bytes at file offset {offset:08X} are "
                      f"{word.hex().upper()}, which is {by_bytes}")


class FileScan:
    def __init__(self, name, record, remote):
        self.name = name
        self.record = record
        self.remote = remote
        self.size = None
        self.sha1 = ""
        self.state = ""
        self.detail = ""
        self.offset = None
        self.image = record.get("image") if record else None
        self.image_sha1 = ""
        self.body_sha1 = ""
        self.info = {}
        self.present = False
        self.selected = True
        self.missing_tool = ""

    @property
    def site(self):
        return titles.site_for(self.record)

    @property
    def content_id(self):
        return self.info.get("content_id", "")

    @property
    def needs_patching(self):
        return self.state == NOT_PATCHED

    def __repr__(self):
        return f"<FileScan {self.name} {self.state or 'unread'}>"


class ScanReport:
    def __init__(self, title_id, config=None, usrdir=""):
        self.title_id = titles.normalise(title_id)
        self.config = config
        self.title_key = config["key"] if config else None
        self.usrdir = usrdir
        self.files = []
        self.notes = []
        self.error = ""
        self.verified = titles.is_verified(self.title_id)
        self.untested = False

    @property
    def ok(self):
        return not self.error

    @property
    def present(self):
        return [item for item in self.files if item.present]

    @property
    def to_patch(self):
        return [item for item in self.files if item.needs_patching]

    @property
    def unrecognised(self):
        return [item for item in self.files if item.state == UNRECOGNISED]

    @property
    def not_examined(self):
        return [item for item in self.files if item.state == NOT_EXAMINED]

    @property
    def cannot_decrypt(self):
        return [item for item in self.files if item.state == CANNOT_DECRYPT]

    @property
    def replaced(self):
        return [item for item in self.files if item.state == REPLACED]

    @property
    def missing(self):
        return [item.name for item in self.files
                if not item.present and item.site]

    @property
    def chosen(self):
        return [item for item in self.to_patch if item.selected]

    @property
    def blocked(self):
        return [item for item in self.files
                if item.site and item.state in (UNRECOGNISED, NOT_EXAMINED,
                                                CANNOT_DECRYPT, REPLACED)]

    @property
    def already_patched(self):
        return [item for item in self.files if item.state == PATCHED]

    def half_pairs(self):
        chosen = {item.name for item in self.chosen}
        by_image = {}
        for item in self.files:
            if item.image and item.present:
                by_image.setdefault(item.image, []).append(item)
        out = []
        for image, items in sorted(by_image.items()):
            writing = [item.name for item in items if item.name in chosen]
            leaving = [item.name for item in items
                       if item.name not in chosen and item.state != PATCHED]
            if writing and leaving:
                out.append((image, writing, leaving))
        return out

    @property
    def can_patch(self):
        return bool(self.ok and self.chosen)

    def file_for(self, name):
        for item in self.files:
            if item.name == name:
                return item
        return None


def _listing(writer, usrdir):
    text = writer.list_dir(usrdir)
    entries, unparsed = parsers.parse_ftp_list(text)
    return {entry["name"]: entry for entry in entries}, unparsed


def scan(writer, tool, title_id, progress=None, workdir=None, title_key=""):
    title_id = titles.normalise(title_id)
    config = titles.config_for(title_id)
    if config is None and title_key:
        config = titles.TITLES.get(title_key)
    if config is None:
        report = ScanReport(title_id)
        report.error = (
            f"{title_id} is not one of the games this tool fixes. Nothing has "
            f"been read and nothing will be written.")
        return report

    usrdir = titles.usrdir_for(title_id)
    report = ScanReport(title_id, config, usrdir)
    report.untested = not titles.is_recognised(title_id)

    problem = getattr(tool, "problem", "")
    if problem:
        report.error = problem
        return report

    try:
        entries, unparsed = _listing(writer, usrdir)
    except Exception as exc:
        report.error = (
            f"{usrdir} could not be listed ({exc.__class__.__name__}: {exc}). "
            f"Check the console is switched on, that webMAN is running and "
            f"that the address is right.")
        return report
    if unparsed:
        report.notes.append(f"{len(unparsed)} lines of the directory listing "
                            f"were not understood and were ignored")

    records = config["binaries"]
    own_workdir = workdir is None
    workdir = workdir or tempfile.mkdtemp(prefix="ps3tools-scan-")
    states = {}
    try:
        for index, record in enumerate(records):
            item = FileScan(record["name"], record, f"{usrdir}/{record['name']}")
            report.files.append(item)
            entry = entries.get(record["name"])
            if entry is None or entry.get("kind") != "file":
                item.state = ""
                item.detail = "it is not in this folder"
                continue
            item.present = True
            item.size = entry.get("size")
            _scan_one(writer, tool, config, item, workdir, states,
                      index, len(records), progress, report)
    finally:
        if own_workdir:
            shutil.rmtree(workdir, ignore_errors=True)

    _cross_check(report)
    return report


def _scan_one(writer, tool, config, item, workdir, states, index, total,
              progress, report):
    kind = config["key"]
    local = os.path.join(workdir, item.name)
    listed_size = item.size

    def step(message, **extra):
        if progress:
            progress(dict({"stage": "scan", "file": item.name, "done": index,
                           "total": total, "message": message}, **extra))

    step(f"copying {item.name} from the console")
    try:
        pulled = writer.retrieve(
            item.remote, local,
            on_block=lambda sent, size: step(f"copying {item.name}",
                                             bytes=sent, of=size))
    except Exception as exc:
        item.state = NOT_EXAMINED
        item.detail = (f"it could not be copied off the console "
                       f"({exc.__class__.__name__}: {exc})")
        return
    item.sha1 = pulled["sha1"]
    item.size = pulled["bytes"]
    if isinstance(listed_size, int) and listed_size > 0 \
            and pulled["bytes"] != listed_size:
        item.state = NOT_EXAMINED
        item.detail = (
            f"{pulled['bytes']} bytes arrived and the console's own listing "
            f"says it is {listed_size}, so what was copied is part of the "
            f"file. Nothing was read out of it. Switch the console off and on "
            f"and scan again.")
        return

    step(f"reading the header of {item.name}")
    header_problem = ""
    try:
        item.info = tool.info(local, item.record["klicensee"])
    except ScetoolError as exc:
        header_problem = str(exc)

    site = item.site
    if site is None:
        item.state = NO_SITE
        item.detail = item.record["purpose"]
        return

    if header_problem:
        item.state = UNRECOGNISED
        item.detail = header_problem
        return

    step(f"decrypting {item.name}")
    image_path = os.path.join(workdir, item.name + ".elf")
    try:
        image = tool.decrypt(local, image_path, item.record["klicensee"])
    except ScetoolError as exc:
        item.state = CANNOT_DECRYPT
        item.detail = cannot_decrypt_detail(
            report.title_id, item.name, report.verified, str(exc))
        return
    item.image_sha1 = _sha1(image)

    step(f"reading the patch site in {item.name}")
    key = (item.image_sha1, item.record.get("site"))
    if key not in states:
        states[key] = site_state(site, image, kind) + \
            (site_offset(site, image, kind),)
    item.state, item.detail, found_at = states[key]
    if item.state == UNRECOGNISED:
        instead = looks_like(config, item.record.get("site"), image, kind)
        if instead:
            item.state = REPLACED
            item.detail = replaced_detail(item.name, config, instead)
    if item.state == NOT_EXAMINED:
        item.missing_tool = patchstate.PATCHER_FILES.get(kind, "")
    item.offset = (found_at if item.state not in (UNRECOGNISED, NOT_EXAMINED)
                   else None)
    if (item.state in (NOT_PATCHED, PATCHED)
            and site.get("located_by") != "pattern"):
        item.body_sha1 = _sha1(bytes(image[:item.offset]) +
                               bytes(image[item.offset + 4:]))


def _cross_check(report):
    present = [item for item in report.files if item.present]
    ids = {item.content_id for item in present if item.content_id}
    if len(ids) > 1:
        report.error = (
            "These files do not all carry the same ContentID (" +
            ", ".join(sorted(ids)) + "). They are from different installs or "
            "different consoles, and mixing them gives a set that fails for "
            "no obvious reason. Nothing will be written.")
        return

    for content_id in sorted(ids):
        found = title_id_from(content_id)
        if found and found.upper() != report.title_id:
            report.error = (
                f"The files in {report.usrdir} carry the ContentID "
                f"{content_id}, which is {found} and not {report.title_id}. "
                f"Nothing will be written.")
            return

    _same_image_check(report, present)

    if report.missing:
        report.notes.append(
            "not in this folder: " + ", ".join(report.missing))
    for item in report.unrecognised:
        report.notes.append(f"{item.name} was not recognised and will be left "
                            f"alone: {item.detail}")
    for item in report.replaced:
        report.notes.append(item.detail)
    for item in report.not_examined:
        report.notes.append(f"{item.name} could not be checked by this "
                            f"program and will be left alone: {item.detail}")
    if report.cannot_decrypt:
        names = ", ".join(item.name for item in report.cannot_decrypt)
        report.notes.append(
            f"could not be opened and will be left alone: {names}")


MODIFIED_DETAIL = (
    "{names} should be the same binary apart from the fix, and they are not. "
    "One of them has been modified, most likely by a mod. This tool will not "
    "patch a modified EBOOT.BIN. Put the original stock files back on the "
    "console, patch them here, then add your mods back to the patched "
    "EBOOT.BIN.")


def _same_image_check(report, present):
    by_body = {}
    for item in present:
        if item.image and item.body_sha1:
            by_body.setdefault(item.image, []).append(item)
    for image, items in sorted(by_body.items()):
        if len({item.body_sha1 for item in items}) < 2:
            continue
        for item in items:
            item.state = UNRECOGNISED
            item.offset = None
            item.detail = MODIFIED_DETAIL.format(
                names=", ".join(sorted(other.name for other in items)))
        return

    by_image = {}
    for item in present:
        if item.image and item.image_sha1 and item.state:
            by_image.setdefault((item.image, item.state), []).append(item)
    for (image, state), items in sorted(by_image.items()):
        if len({item.image_sha1 for item in items}) < 2:
            continue
        names = ", ".join(sorted(item.name for item in items))
        report.notes.append(
            f"{names} should all decrypt to {image} and each read as {state}, "
            f"and they do not decrypt to the same thing. One of them has been "
            f"replaced or came from a different install. Each file is still "
            f"judged on its own bytes, so what can be patched safely still "
            f"can be.")


def apply_fix(image, kind, module, context=None):
    data = bytearray(image)
    context = context or {}
    try:
        if kind == "bo1":
            content_id = context.get("content_id")
            if not content_id:
                raise PatchFailed(
                    "this file's content ID could not be read, and the fix "
                    "takes the folder it reads the account ID from out of "
                    "that rather than out of the folder's name, so nothing "
                    "has been changed")
            try:
                patched, what = module.apply(bytes(data), content_id)
            except module.NotThisBuild as exc:
                raise PatchFailed(f"{exc}.")
            return patched, what["offset"]
        if kind == "mw2":
            patched, what = module.apply(bytes(data))
            return patched, what["offset"]
        if kind == "mw3":
            offset, state = module.find_site(data)
            if offset is None:
                raise PatchFailed("the patch site was not found in the "
                                  "decrypted binary")
            data[offset:offset + 4] = module.PATCHED
            return bytes(data), offset
        if kind == "bo2":
            address = module.find_format_string(data)
            sites = module.find_construct(data, address)
            if len(sites) != 1:
                raise PatchFailed(
                    f"the format string address is built in {len(sites)} "
                    f"places, so the call to remove is ambiguous")
            call = module.find_call(data, sites[0])
            struct.pack_into(">I", data, call, module.NOP)
            return bytes(data), call
    except SystemExit as exc:
        raise PatchFailed(f"the fix stopped: {exc or 'no reason given'}")
    raise PatchFailed(f"there is no fix for {kind}")


class PatchReport:
    def __init__(self, title_id):
        self.title_id = title_id
        self.backup = None
        self.changed = []
        self.uploaded = []
        self.restored = []
        self.restore_failed = []
        self.notes = []
        self.error = ""

    @property
    def ok(self):
        return not self.error

    @property
    def folder(self):
        return self.backup.folder if self.backup else ""


def patch(writer, tool, report, root=None, progress=None, when=None,
          reread=True, workdir=None, context=None, extra_files=()):
    out = PatchReport(report.title_id)
    if not report.can_patch:
        out.error = (report.error or
                     "There is nothing here that can safely be patched.")
        return out
    chosen = report.chosen

    kind = report.title_key
    module = patchstate.patcher_module(kind)
    if module is None:
        name = patchstate.PATCHER_FILES.get(kind, "the %s patcher" % kind)
        out.error = (f"{name} is not part of this build of the program, so "
                     f"the fix cannot be applied. This is a fault in this "
                     f"program. Nothing has been changed.")
        return out

    wanted = [item.name for item in chosen]
    folder = backups.folder_for(report.title_id, root, when)
    try:
        saved = backups.make(writer, report.usrdir, wanted, folder,
                             progress=progress, reread=reread,
                             title_id=report.title_id, when=when)
    except backups.BackupFailed as exc:
        out.error = str(exc)
        return out
    out.backup = saved

    for remote, local in extra_files or ():
        try:
            _send_extra(writer, remote, local, progress, out)
        except (PatchFailed, OSError) as exc:
            out.error = (f"{exc} Nothing has been patched, and your original "
                         f"files are in {folder}.")
            return out

    own_workdir = workdir is None
    workdir = workdir or tempfile.mkdtemp(prefix="ps3tools-patch-")
    try:
        try:
            built = _build_all(tool, chosen, saved, kind, module, workdir,
                               progress, out, context)
        except (PatchFailed, ScetoolError) as exc:
            out.error = (f"{exc} Nothing has been written to the console, and "
                         f"your original files are in {folder}.")
            return out
        _upload_all(writer, report, saved, built, progress, out)
    finally:
        if own_workdir:
            shutil.rmtree(workdir, ignore_errors=True)
    return out


def _send_extra(writer, remote, local, progress, out):
    name = os.path.basename(remote)
    if progress:
        progress({"stage": "upload", "file": name, "done": 0, "total": 1,
                  "message": f"putting {name} where the game can read it"})
    with open(local, "rb") as handle:
        wanted = handle.read()
    writer.store(local, remote)
    try:
        arrived = writer.retrieve_bytes(remote)
    except Exception as exc:
        raise PatchFailed(f"{name} was sent to {remote} and could not be read "
                          f"back ({exc.__class__.__name__}: {exc}).")
    if arrived != wanted:
        raise PatchFailed(
            f"{name} arrived at {remote} as {len(arrived)} bytes and "
            f"{len(wanted)} were sent, so the copy did not finish.")
    out.notes.append(f"{remote} is the copy the fix reads the account ID "
                     f"from. It is a snapshot of the account that was signed "
                     f"in when this ran.")


def _build_all(tool, chosen, saved, kind, module, workdir, progress, out,
               context=None):
    profile = SIGNING.get(kind)
    fallbacks = FIELD_FALLBACKS.get(kind, {})
    built = {}
    images = {}
    total = len(chosen)
    for index, item in enumerate(chosen):
        entry = saved.entry_for(item.name)
        source = entry["path"]
        klicensee = item.record["klicensee"]

        def step(message, **extra):
            if progress:
                progress(dict({"stage": "build", "file": item.name,
                               "done": index, "total": total,
                               "message": message}, **extra))

        step(f"decrypting {item.name}")
        image_path = os.path.join(workdir, item.name + ".elf")
        image = tool.decrypt(source, image_path, klicensee)

        step(f"applying the fix to {item.name}")
        patched, offset = apply_fix(
            image, kind, module,
            dict(context or {}, content_id=item.content_id))
        site = item.site
        expected = site.get("file_offset")
        if expected is not None and offset != expected:
            raise PatchFailed(
                f"the fix wants to change {item.name} at file offset "
                f"{offset:08X}, where the verified table for this title says "
                f"{expected:08X}.")
        state, detail = site_state(site, patched, kind)
        if state != PATCHED:
            raise PatchFailed(f"{item.name} does not read as patched after "
                              f"the fix was applied: {detail}.")
        images[item.name] = patched
        patched_path = os.path.join(workdir, item.name + ".patched.elf")
        with open(patched_path, "wb") as handle:
            handle.write(patched)

        step(f"signing {item.name}")
        info = dict(fallbacks)
        info.update(item.info)
        missing = [name for name in SIGN_FIELDS if not info.get(name)]
        if missing:
            raise PatchFailed(
                f"this scetool did not print "
                + ", ".join(FIELD_TITLES[name] for name in sorted(missing))
                + f" for {item.name}, and this fix has no verified value to "
                f"fall back on. Signing with a guess produces a file that is "
                f"valid and will not load, so nothing has been written.")
        used_fallback = [name for name in fallbacks if name not in item.info]
        if used_fallback:
            out.notes.append(
                f"{item.name}: this scetool did not print " +
                ", ".join(sorted(used_fallback)) +
                ", so the values the fix was verified against were used")
        destination = os.path.join(workdir, item.name + ".signed")
        tool.sign(profile, info, source, patched_path, destination,
                  item.name, klicensee,
                  grown_segments=bool(getattr(module, "EXTENDS_SEGMENT",
                                              False)))

        step(f"checking the rebuilt {item.name}")
        _verify_build(tool, item, source, destination, patched, klicensee,
                      workdir, kind)
        built[item.name] = destination
    return built


def _intended_key_revision(tool, item):
    wanted = getattr(tool, "key_revision", None)
    if wanted is None:
        return item.info.get("key_revision")
    return f"{wanted:04X}"


def _verify_build(tool, item, source, destination, patched, klicensee,
                  workdir, kind):
    roundtrip_path = os.path.join(workdir, item.name + ".roundtrip.elf")
    actual = tool.decrypt(destination, roundtrip_path, klicensee)
    if actual != patched:
        raise PatchFailed(
            f"the rebuilt {item.name} does not decrypt back to the patched "
            f"binary ({len(patched)} bytes in, {len(actual)} bytes out).")
    state, detail = site_state(item.site, actual, kind)
    if state != PATCHED:
        raise PatchFailed(f"the rebuilt {item.name} does not read as patched "
                          f"after the trip through scetool: {detail}.")
    rebuilt = tool.info(destination, klicensee)
    changed = [name for name in CARRIED_FIELDS
               if item.info.get(name) and rebuilt.get(name) != item.info[name]]
    wanted = _intended_key_revision(tool, item)
    if wanted and rebuilt.get("key_revision") != wanted:
        changed = ["key_revision"] + changed
    if changed:
        words = ", ".join(FIELD_TITLES[name] for name in changed)
        raise PatchFailed(
            f"the rebuilt {item.name} came back with a different {words}. A "
            f"file signed with the wrong one of those is perfectly valid and "
            f"will not load.")


def _upload_all(writer, report, saved, built, progress, out):
    total = len(built)
    for index, (name, path) in enumerate(sorted(built.items())):
        item = report.file_for(name)
        with open(path, "rb") as handle:
            expected = _sha1(handle.read())

        def step(message, **extra):
            if progress:
                progress(dict({"stage": "upload", "file": name, "done": index,
                               "total": total, "message": message}, **extra))

        step(f"writing {name} to the console")
        try:
            writer.store(path, item.remote,
                         on_block=lambda sent, size: step(f"writing {name}",
                                                          bytes=sent, of=size))
        except Exception as exc:
            _roll_back(writer, saved, out, progress,
                       f"{name} could not be written to the console "
                       f"({exc.__class__.__name__}: {exc}).")
            return
        out.uploaded.append(name)

        step(f"checking {name} on the console")
        try:
            landed = writer.retrieve_bytes(item.remote)
        except Exception as exc:
            _roll_back(writer, saved, out, progress,
                       f"{name} was written but could not be read back to "
                       f"check it ({exc.__class__.__name__}: {exc}).")
            return
        if _sha1(landed) != expected:
            _roll_back(
                writer, saved, out, progress,
                f"{name} does not match what was sent: "
                f"{len(landed)} bytes arrived where {os.path.getsize(path)} "
                f"were sent. The transfer did not finish.")
            return
        out.changed.append(name)
    if progress:
        progress({"stage": "done", "file": "", "done": total, "total": total,
                  "message": "finished"})


def _roll_back(writer, saved, out, progress, reason):
    restored, failed = backups.restore(writer, saved, progress=progress)
    out.restored = restored
    out.restore_failed = failed
    out.changed = []
    if failed:
        names = ", ".join(name for name, _why in failed)
        out.error = (
            f"{reason} Putting the original {names} back did not work either, "
            f"so the game may not start until it is restored by hand. Your "
            f"original files are in {saved.folder}. Switch the console off and "
            f"on, make sure webMAN is running, and copy them back into "
            f"{os.path.dirname(saved.entries[0]['remote'])} over FTP.")
    else:
        out.error = (f"{reason} The original files have been put back and the "
                     f"game is as it was. Your backup is in {saved.folder}.")


def installed_title_ids(lister, title_key=None):
    text = lister.list_dir("/dev_hdd0/game")
    entries, _unparsed = parsers.parse_ftp_list(text)
    found = []
    for entry in entries:
        if entry.get("kind") != "directory":
            continue
        name = entry["name"].upper()
        key = titles.KNOWN_TITLE_IDS.get(name)
        if key and (title_key is None or key == title_key):
            found.append(name)
    return found


UNREACHABLE = "unreachable"
LIST_FAILED = "list_failed"
NOT_INSTALLED = "not_found"
NO_UPDATE = "no_update"
UNKNOWN_VARIANT = "unknown_variant"
READY = "ready"

GAME_ROOT = "/dev_hdd0/game"


class Location:
    def __init__(self, state, title_ids=None, reason="", notes=None,
                 installation=None):
        self.state = state
        self.title_ids = list(title_ids or [])
        self.reason = reason
        self.notes = list(notes or [])
        self.installation = installation

    @property
    def title_id(self):
        return self.title_ids[0] if self.title_ids else ""

    @property
    def ready(self):
        return self.state == READY

    def __repr__(self):
        return f"<Location {self.state} {','.join(self.title_ids)}>"


def _files_present(item):
    expected = list(getattr(item, "expected", None) or [])
    missing = list(getattr(item, "missing", None) or [])
    return len(expected) - len(missing)


def _by_files_present(picked):
    return sorted(picked,
                  key=lambda item: (-_files_present(item),
                                    (item.title_id or "").upper()))


def _wanted_first(ordered, wanted):
    if not wanted:
        return ordered
    picked = [item for item in ordered if item.title_id == wanted]
    if not picked:
        return ordered
    return picked + [item for item in ordered if item.title_id != wanted]


def _several_folders_note(chosen, others):
    names = ", ".join(item.title_id or "an unnamed folder" for item in others)
    detail = ""
    total = len(list(getattr(chosen, "expected", None) or []))
    if total:
        detail = (f", which holds {_files_present(chosen)} of the {total} "
                  f"files this fix changes")
    return (f"This game is in more than one folder on the console. "
            f"{chosen.title_id} was used{detail}. Also on the console: "
            f"{names}.")


def locate(lister, title_key, detector=None, wanted=""):
    opener = getattr(lister, "open", None)
    if opener is not None:
        try:
            opener()
        except Exception as exc:                            # noqa: BLE001
            return Location(UNREACHABLE, reason=_reason(exc))

    try:
        listing = lister.list_dir(GAME_ROOT + "/")
    except Exception as exc:                                # noqa: BLE001
        return Location(_failure_kind(exc), reason=_reason(exc))

    entries, unparsed = parsers.parse_ftp_list(listing)
    if unparsed and not entries:
        return Location(
            LIST_FAILED,
            reason=(f"the console sent {len(unparsed)} line(s) of listing and "
                    f"none of them were in a format this program understands. "
                    f"The first was: {unparsed[0].strip()}"))

    if detector is None:
        found = _known_ids(entries, title_key)
        if found:
            if wanted in found:
                found = [wanted] + [item for item in found if item != wanted]
            return Location(READY, found)
        return _confirmed_absence(lister)

    report = detector(lister)
    notes = list(getattr(report, "notes", []))
    found = report.for_title(title_key)
    for state in (READY, NO_UPDATE):
        picked = [item for item in found if item.state == state]
        if picked:
            ordered = _by_files_present(picked)
            ordered = _wanted_first(ordered, wanted)
            if len(ordered) > 1:
                notes.append(_several_folders_note(ordered[0], ordered[1:]))
            return Location(state, [item.title_id for item in ordered],
                            notes=notes, installation=ordered[0])

    strangers = [item for item in report.installations
                 if item.state == UNKNOWN_VARIANT
                 and title_key in (item.candidate_keys or ())]
    if strangers:
        return Location(UNKNOWN_VARIANT,
                        [item.title_id for item in strangers],
                        notes=notes, installation=strangers[0])
    return _confirmed_absence(lister, notes)


def _confirmed_absence(lister, notes=None):
    try:
        lister.list_dir(GAME_ROOT + "/")
    except Exception as exc:                                # noqa: BLE001
        return Location(_failure_kind(exc), reason=_reason(exc), notes=notes)
    return Location(NOT_INSTALLED, notes=notes)


def _failure_kind(exc):
    if isinstance(exc, ftplib.error_perm):
        return LIST_FAILED
    if isinstance(exc, (OSError, EOFError, ftplib.error_temp,
                        ftplib.error_proto, ftplib.error_reply)):
        return UNREACHABLE
    return LIST_FAILED


def _known_ids(entries, title_key):
    found = []
    for entry in entries:
        if entry.get("kind") != "directory":
            continue
        name = entry["name"].upper()
        key = titles.KNOWN_TITLE_IDS.get(name)
        if key and (title_key is None or key == title_key):
            found.append(name)
    return found


def _reason(exc):
    text = str(exc).strip()
    return f"{exc.__class__.__name__}: {text}" if text else exc.__class__.__name__


class RestoreReport:
    def __init__(self, title_id, backup=None):
        self.title_id = titles.normalise(title_id)
        self.backup = backup
        self.restored = []
        self.failed = []
        self.notes = []
        self.error = ""
        self.refused = False

    @property
    def ok(self):
        return not self.error

    @property
    def folder(self):
        return self.backup.folder if self.backup else ""


def _refusal(out, reason):
    out.error = reason
    out.refused = True
    return out


def restore_refusal(backup, title_id):
    if backup is None:
        return ("There is no backup here to put back. Nothing has been sent "
                "to the console.")
    if backup.problem:
        return (f"{backup.problem} Because of that, this folder cannot be "
                f"checked before it is used, and files that cannot be checked "
                f"are not sent to the console. Nothing has been changed. If "
                f"you have another backup of this game, try that one.")
    if not backup.entries:
        return ("There is no backup here to put back. Nothing has been sent "
                "to the console.")

    wanted = titles.normalise(title_id)
    if not wanted:
        return ("This program does not know which game is on the console at "
                "the moment, so it cannot tell whether this backup belongs to "
                "it. Press Scan again first. Nothing has been sent to the "
                "console.")
    if titles.normalise(backup.title_id) != wanted:
        return (f"This backup was taken from "
                f"{backup.title_id or 'another game'} and the console has "
                f"{wanted} on it, so these are not that game's files. Putting "
                f"them back would leave you with an install that will not "
                f"start. Nothing has been sent to the console.\n\n"
                f"Look for a backup folder whose name begins {wanted}.")

    good, bad = checked_entries(backup)
    if not good:
        detail = "\n".join(f"    {row['name']}: {row['reason']}"
                           for row in bad)
        return (f"This backup does not match the record written when it was "
                f"taken, so it is not safe to put back and nothing has been "
                f"sent to the console:\n\n{detail}\n\n"
                f"A file that has changed since it was copied is not the "
                f"original any more, and sending it to the console would be a "
                f"guess. If you have another backup of this game, try that "
                f"one.")
    return ""


def checked_entries(backup):
    rows = {row["name"]: row for row in backups.verify(backup)}
    good = [entry for entry in backup.entries
            if rows.get(entry["name"], {}).get("ok")]
    bad = [rows[name] for name in sorted(rows) if not rows[name]["ok"]]
    return good, bad


def restore(writer, backup, title_id, progress=None):
    out = RestoreReport(title_id, backup)
    reason = restore_refusal(backup, title_id)
    if reason:
        return _refusal(out, reason)

    wanted = titles.normalise(title_id)
    usrdir = titles.usrdir_for(wanted)
    entries, unusable = checked_entries(backup)
    for row in unusable:
        out.failed.append((row["name"], row["reason"]))
    if unusable:
        names = ", ".join(row["name"] for row in unusable)
        out.notes.append(
            f"{names} did not match the record written when the backup was "
            f"taken, so it was left alone. A file that has changed since it "
            f"was copied is not the original any more. Everything else in "
            f"this backup is still put back.")
    total = len(entries)
    for index, entry in enumerate(entries):
        name = entry["name"]
        remote = f"{usrdir}/{name}"

        def step(message, **extra):
            if progress:
                progress(dict({"stage": "restore", "file": name, "done": index,
                               "total": total, "message": message}, **extra))

        step(f"putting the original {name} back")
        try:
            writer.store(entry["path"], remote,
                         on_block=lambda sent, size: step(
                             f"putting the original {name} back",
                             bytes=sent, of=size))
        except Exception as exc:                            # noqa: BLE001
            out.failed.append(
                (name, f"it could not be written to the console "
                       f"({exc.__class__.__name__}: {exc})"))
            continue

        step(f"checking {name} on the console")
        try:
            landed = writer.retrieve_bytes(remote)
        except Exception as exc:                            # noqa: BLE001
            out.failed.append((name, f"it was written but could not be read "
                                     f"back to check it "
                                     f"({exc.__class__.__name__}: {exc})"))
            continue
        if _sha1(landed) != entry["sha1"]:
            out.failed.append(
                (name, f"it arrived on the console as something other than "
                       f"what was sent ({len(landed)} bytes arrived where "
                       f"{entry['size']} were sent), so the transfer did not "
                       f"finish"))
            continue
        out.restored.append(name)

    if out.failed:
        out.error = _restore_stopped(out)

    if progress:
        progress({"stage": "done", "file": "", "done": total, "total": total,
                  "message": "finished"})
    return out


def _restore_stopped(out):
    trouble = "\n".join(f"    {name}: {why}" for name, why in out.failed)
    done = (", ".join(out.restored) if out.restored else "none of them")
    return (f"These were not put back:\n\n{trouble}\n\n"
            f"Files put back: {done}. Your backup has not been touched and is "
            f"still complete, so nothing has been lost. Check the console is "
            f"switched on, sitting on its main menu with webMAN running, and "
            f"press this again: putting the same files back a second time is "
            f"safe and is the thing to do.")


UPDATE_MATCHES = "update_matches"
UPDATE_DIFFERS = "update_differs"
UPDATE_NOT_ESTABLISHED = "update_not_established"
UPDATE_UNREADABLE = "update_unreadable"


def _version(value):
    text = str(value or "").strip()
    return text.lstrip("0") if text and text[0] == "0" else text


class UpdateCheck:
    def __init__(self, verdict, title_id="", installed=None, verified=None):
        self.verdict = verdict
        self.title_id = titles.normalise(title_id)
        self.installed = installed
        self.verified = verified

    @property
    def blocks(self):
        return self.verdict == UPDATE_DIFFERS

    def __repr__(self):
        return (f"<UpdateCheck {self.verdict} installed={self.installed!r} "
                f"verified={self.verified!r}>")


def update_check(title_id, installed):
    verified = titles.verified_update_for(title_id)
    if not verified:
        return UpdateCheck(UPDATE_NOT_ESTABLISHED, title_id, installed, None)
    if not installed:
        return UpdateCheck(UPDATE_UNREADABLE, title_id, None, verified)
    if _version(installed) == _version(verified):
        return UpdateCheck(UPDATE_MATCHES, title_id, installed, verified)
    return UpdateCheck(UPDATE_DIFFERS, title_id, installed, verified)
