import datetime
import ftplib
import hashlib
import importlib.util
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock as mock

from support import ROOT  # noqa: F401  (puts the project on sys.path)

from mock_webman import MockWebmanFtp

from ps3diag import patchstate, transport
from ps3tools import titles
from ps3tools.patching import backup as backups
from ps3tools.patching import flow, scetool
from ps3tools.patching.ftpwrite import FtpWriter

_spec = importlib.util.spec_from_file_location(
    "make_images", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "fixtures", "patching", "make_images.py"))
images = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(images)

BO2_ID = "BLES01717"
MW3_ID = "BLES01428"
BO2_CONTENT = "EP0002-BLES01717_00-CODBLOPS2PATCH09"
MW3_CONTENT = "EP0002-BLES01428_00-MW3P000000000124"


class FakeScetool:
    problem = ""

    def __init__(self, fail_signing=None):
        self.calls = []
        self.fail_signing = fail_signing

    def info(self, path, klicensee=None):
        with open(path, "rb") as handle:
            fields, _key, _image = images.unwrap(handle.read())
        self.calls.append(("info", os.path.basename(path), klicensee))
        parsed = scetool.parse_header(images.header_text(fields))
        missing = [name for name in scetool.REQUIRED_FIELDS
                   if name not in parsed]
        if missing:
            raise scetool.ScetoolError(f"no {missing} in the header")
        parsed["raw"] = images.header_text(fields)
        return parsed

    def decrypt(self, path, destination, klicensee=None):
        with open(path, "rb") as handle:
            _fields, wanted, image = images.unwrap(handle.read())
        self.calls.append(("decrypt", os.path.basename(path), klicensee))
        if wanted != (klicensee or ""):
            raise scetool.ScetoolError(
                f"decrypting {os.path.basename(path)} produced nothing. The "
                f"usual cause is the wrong klicensee for this title.")
        with open(destination, "wb") as handle:
            handle.write(image)
        return image

    def sign(self, profile, info, source, elf_path, destination, target_name,
             klicensee=None, grown_segments=False):
        self.calls.append(("sign", target_name, klicensee, profile))
        self.grown = grown_segments
        if self.fail_signing and target_name in self.fail_signing:
            raise scetool.ScetoolError(f"signing {target_name} failed")
        with open(elf_path, "rb") as handle:
            image = handle.read()
        fields = {name: info[name] for name in images.info_for("x", "y", "z")
                  if name in info}
        fields["cid_fn_hash"] = images.cid_fn_hash(target_name)
        with open(destination, "wb") as handle:
            handle.write(images.wrap(fields, klicensee or "", image))
        return "signed"


LINE = "-rw-rw-rw-   1 root     root  %11d Sep 06 19:51 %s"
GAME_DIR = ("drwxrwxrwx   1 root     root            0 Sep 06 19:51 "
            "BLES01717\ndrwxrwxrwx   1 root     root            0 Sep 13 "
            "10:39 BLES01428\ndrwxrwxrwx   1 root     root            0 Aug "
            "22 16:02 PSNPATCH\n")


def self_file(title_key, name, state="stock", content_id=None):
    record = next(item for item in titles.TITLES[title_key]["binaries"]
                  if item["name"] == name)
    site = titles.site_for(record)
    if title_key == "bo2":
        image = images.bo2_image(state, offset=site["file_offset"])
        fields = images.info_for(content_id or BO2_CONTENT,
                                 "UEXEC" if name == "EBOOT.BIN" else "USPRX",
                                 name, key_revision="001C",
                                 fw_version="0004002000000000")
    else:
        image = (images.mw3_image(state) if site
                 else images.mw3_image(state, offset=0x2000, size=0x4000))
        fields = images.info_for(content_id or MW3_CONTENT, "USPRX", name,
                                 key_revision="0019",
                                 fw_version="0004000000000000")
    return images.wrap(fields, record["klicensee"] or "", image)


def console(title_id, files, writable=True, fault=None):
    usrdir = titles.usrdir_for(title_id)
    listing = "\n".join(LINE % (len(body), name)
                        for name, body in sorted(files.items())) + "\n"
    listings = {usrdir + "/": listing.encode(),
                "/dev_hdd0/game/": GAME_DIR.encode()}
    stored = {f"{usrdir}/{name}": body for name, body in files.items()}
    return MockWebmanFtp(listings=listings, files=stored, writable=writable,
                         fault=fault)


def factory_for(server):
    def factory():
        ftp = ftplib.FTP()
        ftp.connect("127.0.0.1", server.port, timeout=10)
        ftp.login("anonymous", "anonymous@")
        return ftp
    return factory


RETAIL_DUMP = """[*] SCE Header:
 Magic                   SCE
 Version                 0x2
 Key Revision            0x0010
 Header Type             [SELF]
[*] Application Info:
 Auth-ID                 [retail game/update]
 Vendor-ID               [normal]
 SELF-Type               [NPDRM Application]
 Version                 01.00
[*] Control Info:
 NPDRM Info
 License Type            [Free]
 App Type                {app_type}
 ContentID               UP0002-BLUS31011_00-CODBLOPS2PATCH09
"""


class EveryTitleTheProgramCanPatch(unittest.TestCase):
    def build_prologue(self, key):
        module = patchstate.patcher_module(key)
        report = flow.PatchReport("BLES00000")
        with tempfile.TemporaryDirectory() as folder:
            return flow._build_all(FakeScetool(), [], None, key, module,
                                   folder, None, report)

    def test_the_build_path_knows_every_title(self):
        for key in titles.TITLES:
            with self.subTest(title=key):
                self.assertEqual(self.build_prologue(key), {})

    def test_every_title_has_a_patch_script_on_disk(self):
        for key in titles.TITLES:
            with self.subTest(title=key):
                self.assertIsNotNone(patchstate.patcher_module(key),
                                     patchstate.PATCHER_FILES.get(key))
                self.assertIn(key, patchstate.PATCHER_FILES)
                self.assertIn(key, patchstate.PATCHER_ENV)

    def test_every_title_has_a_fix_the_flow_can_apply(self):
        for key in titles.TITLES:
            with self.subTest(title=key):
                module = patchstate.patcher_module(key)
                with self.assertRaises(Exception) as caught:
                    flow.apply_fix(b"\x7fELF" + bytes(0x200), key, module)
                self.assertNotIn(f"there is no fix for {key}",
                                 str(caught.exception))

    def test_every_title_reads_its_own_state_from_a_decrypted_image(self):
        for key in titles.TITLES:
            with self.subTest(title=key):
                found = patchstate.decrypted_state(b"\x7fELF" + bytes(0x200),
                                                   key)
                self.assertFalse(found.get("tool_fault"), found)
                self.assertEqual(found["state"], patchstate.UNKNOWN)

    def test_only_the_fix_that_moves_a_segment_says_it_does(self):
        declared = {key for key in titles.TITLES
                    if getattr(patchstate.patcher_module(key),
                               "EXTENDS_SEGMENT", False)}
        self.assertEqual(declared, {"mw2"})

    def test_every_title_has_a_card_and_an_icon(self):
        from ps3tools.shell import icons, registry
        keys = {item.key for item in registry.screens()}
        for key in titles.TITLES:
            with self.subTest(title=key):
                self.assertIn(key, keys)
                self.assertTrue(icons.for_key(key))


class WhatTheHeaderReadSaysWhenItCannotRead(unittest.TestCase):
    def scetool(self, output):
        from ps3tools.patching.signer import Signer

        class Canned:
            text = staticmethod(lambda: output)
            npdrm_is_zeroed = False
            fake_signed = False

        tool = Signer()
        tool.describe = lambda path, klicensee=None: Canned()
        return tool

    def test_a_value_it_does_not_know_is_kept_apart_from_a_missing_one(self):
        info, unreadable = scetool.read_header(
            RETAIL_DUMP.format(app_type="[0x08]"))
        self.assertNotIn("app_type", info)
        self.assertEqual(unreadable["app_type"], "[0x08]")
        self.assertEqual(info["licence_type"], "FREE")
        self.assertEqual(info["key_revision"], "0010")
        self.assertTrue(info["content_id"])

    def test_a_known_value_reads_as_it_always_did(self):
        info, unreadable = scetool.read_header(
            RETAIL_DUMP.format(app_type="[Update SPRX]"))
        self.assertEqual(info["app_type"], "USPRX")
        self.assertEqual(unreadable, {})

    def test_the_message_names_the_value_that_was_printed(self):
        tool = self.scetool(RETAIL_DUMP.format(app_type="[0x08]"))
        with self.assertRaises(scetool.ScetoolError) as caught:
            tool.info("t6mp_ps3f.self")
        said = str(caught.exception)
        self.assertIn("gives its App type as '[0x08]'", said)
        self.assertNotIn("has no App type", said)
        self.assertIn("Key Revision", said)

    def test_a_field_that_really_is_absent_still_says_so(self):
        without = "\n".join(line for line in
                             RETAIL_DUMP.format(app_type="[Update SPRX]")
                             .splitlines()
                             if "App Type" not in line)
        tool = self.scetool(without)
        with self.assertRaises(scetool.ScetoolError) as caught:
            tool.info("t6mp_ps3f.self")
        self.assertIn("has no App type in its header", str(caught.exception))

    def test_parse_header_still_answers_the_way_it_did(self):
        parsed = scetool.parse_header(
            RETAIL_DUMP.format(app_type="[Update SPRX]"))
        self.assertEqual(parsed["app_type"], "USPRX")


TRUNCATED_DUMP = """scetool 0.2.9 <public build> (C) 2011-2012 by naehrwert
NP local license handling (C) 2012 by flatz

[*] SCE Header:
 Magic           0x53434500 [OK]
 Version         0x00000002
 Key Revision    0x0010
"""


class OutputThatStopsPartWayThrough(unittest.TestCase):
    def scetool(self, output):
        from ps3tools.patching.signer import Signer

        class Canned:
            text = staticmethod(lambda: output)
            npdrm_is_zeroed = False
            fake_signed = False

        tool = Signer()
        tool.describe = lambda path, klicensee=None: Canned()
        return tool

    def test_a_dump_that_stops_early_is_not_called_a_missing_field(self):
        tool = self.scetool(TRUNCATED_DUMP)
        with self.assertRaises(scetool.ScetoolError) as caught:
            tool.info("t6mp_ps3f.self")
        said = str(caught.exception)
        self.assertNotIn("has no", said)
        self.assertNotIn("App type", said)
        self.assertIn("stopped before it printed the details", said)
        self.assertIn("read that did not finish", said)

    def test_it_says_how_much_came_back_and_where_it_stopped(self):
        tool = self.scetool(TRUNCATED_DUMP)
        with self.assertRaises(scetool.ScetoolError) as caught:
            tool.info("t6mp_ps3f.self")
        said = str(caught.exception)
        self.assertIn("6 line(s)", said)
        self.assertIn("Key Revision    0x0010", said)

    def test_a_dump_that_reached_the_details_is_judged_on_them(self):
        tool = self.scetool(RETAIL_DUMP.format(app_type="[0x08]"))
        with self.assertRaises(scetool.ScetoolError) as caught:
            tool.info("t6mp_ps3f.self")
        self.assertIn("gives its App type", str(caught.exception))

    def test_reaching_the_block_is_what_separates_the_two(self):
        self.assertFalse(scetool.reached_app_info(TRUNCATED_DUMP))
        self.assertTrue(scetool.reached_app_info(
            RETAIL_DUMP.format(app_type="[Update SPRX]")))
        self.assertFalse(scetool.reached_app_info(""))


class AShortCopyOffTheConsole(unittest.TestCase):
    LISTED = 14215768

    class ShortWriter:
        def __init__(self, listed, sending):
            self.listed = listed
            self.sending = sending
            self.asked = []

        def list_dir(self, path):
            return ("drwxrwxrwx 1 root root 0 Jan 1 00:00 .\n"
                    "-rw-rw-rw- 1 root root %d Jan 1 00:00 t6mp_ps3f.self"
                    % self.listed)

        def retrieve(self, path, destination, on_block=None):
            self.asked.append(path)
            with open(destination, "wb") as handle:
                handle.write(b"\x00" * self.sending)
            return {"bytes": self.sending, "sha1": "0" * 40}

    class ExplodingScetool:
        problem = ""

        def info(self, path, klicensee=None):
            raise AssertionError("part of a file was handed to scetool")

        def decrypt(self, *args, **kwargs):
            raise AssertionError("part of a file was handed to scetool")

    def scan_with(self, sending):
        writer = self.ShortWriter(self.LISTED, sending)
        return flow.scan(writer, self.ExplodingScetool(), BO2_ID), writer

    def test_part_of_a_file_is_never_read_as_though_it_were_the_file(self):
        report, _writer = self.scan_with(4096)
        item = report.file_for("t6mp_ps3f.self")
        self.assertEqual(item.state, flow.NOT_EXAMINED)

    def test_it_names_both_numbers_so_the_cause_is_visible(self):
        report, _writer = self.scan_with(4096)
        item = report.file_for("t6mp_ps3f.self")
        self.assertIn("4096 bytes arrived", item.detail)
        self.assertIn(str(self.LISTED), item.detail)

    def test_nothing_is_concluded_about_the_file_itself(self):
        report, _writer = self.scan_with(4096)
        self.assertEqual(report.unrecognised, [])
        self.assertEqual([item.name for item in report.not_examined],
                         ["t6mp_ps3f.self"])
        self.assertFalse(report.can_patch)

    def test_a_whole_file_is_read_the_way_it_always_was(self):
        with self.assertRaises(AssertionError):
            self.scan_with(self.LISTED)


class ConsoleCase(unittest.TestCase):
    def start(self, title_id, files, writable=True, fault=None):
        server = console(title_id, files, writable=writable, fault=fault)
        server.start()
        self.addCleanup(server.stop)
        self.server = server
        self.title_id = title_id
        return server

    def writer(self, cls=FtpWriter, **extra):
        made = cls("127.0.0.1", timeout=10, factory=factory_for(self.server),
                   **extra)
        self.addCleanup(made.close)
        return made

    def workspace(self):
        folder = tempfile.mkdtemp(prefix="ps3tools-test-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        return folder

    def remote(self, name):
        return f"{titles.usrdir_for(self.title_id)}/{name}"

    def image_of(self, blob):
        _fields, _key, image = images.unwrap(blob)
        return image


class TheWriteClient(ConsoleCase):
    def setUp(self):
        self.start(MW3_ID, {"default_mp.self": self_file("mw3",
                                                         "default_mp.self")})

    def test_it_lists_sizes_and_reads_a_whole_file(self):
        writer = self.writer()
        text = writer.list_dir(titles.usrdir_for(MW3_ID))
        self.assertIn("default_mp.self", text)
        remote = self.remote("default_mp.self")
        self.assertEqual(writer.size(remote),
                         len(self.server.files[remote]))
        self.assertEqual(writer.retrieve_bytes(remote),
                         self.server.files[remote])

    def test_it_stores_and_deletes(self):
        writer = self.writer()
        folder = self.workspace()
        path = os.path.join(folder, "small")
        with open(path, "wb") as handle:
            handle.write(b"hello")
        writer.store(path, "/dev_hdd0/tmp/small")
        self.assertEqual(self.server.written["/dev_hdd0/tmp/small"], b"hello")
        self.assertTrue(writer.delete("/dev_hdd0/tmp/small"))
        self.assertFalse(writer.delete("/dev_hdd0/tmp/gone"))

    def test_a_dead_control_connection_is_reconnected_once(self):
        opened = []
        base = factory_for(self.server)
        dropped = []

        def factory():
            ftp = base()
            opened.append(ftp)
            return ftp

        def fault(verb, argument):
            if verb == "LIST" and not dropped:
                dropped.append(verb)
                return "DROP"
            return None

        self.server.fault = fault
        writer = FtpWriter("127.0.0.1", timeout=10, factory=factory)
        self.addCleanup(writer.close)
        self.assertIn("default_mp.self",
                      writer.list_dir(titles.usrdir_for(MW3_ID)))
        self.assertEqual(len(opened), 2)

    def test_a_refusal_is_not_retried(self):
        opened = []
        base = factory_for(self.server)

        def factory():
            ftp = base()
            opened.append(ftp)
            return ftp

        writer = FtpWriter("127.0.0.1", timeout=10, factory=factory)
        self.addCleanup(writer.close)
        with self.assertRaises(ftplib.error_perm):
            writer.retrieve_bytes("/dev_hdd0/game/nothing/here")
        self.assertEqual(len(opened), 1)


class TheScan(ConsoleCase):
    def scan(self, title_id, tool=None):
        return flow.scan(self.writer(), tool or FakeScetool(), title_id)

    def test_an_unknown_title_id_is_refused_without_touching_the_console(self):
        self.start(MW3_ID, {"default_mp.self": self_file("mw3",
                                                         "default_mp.self")})
        report = flow.scan(self.writer(), FakeScetool(), "BLJM61034")
        self.assertFalse(report.ok)
        self.assertIn("not one of the games this tool fixes", report.error)
        self.assertFalse(report.can_patch)
        self.assertEqual(self.server.commands, [])

    def test_every_known_title_id_is_accepted_and_nothing_else_is(self):
        for title_id in titles.KNOWN_TITLE_IDS:
            self.assertIsNotNone(titles.config_for(title_id), title_id)
        for title_id in titles.NOT_A_TITLE + ("BLES01702", "", "BLUS99999"):
            self.assertIsNone(titles.config_for(title_id), title_id)

    def test_a_release_nobody_has_confirmed_is_attempted_not_refused(self):
        self.assertFalse(titles.is_verified("BLES01430"))
        self.assertTrue(titles.is_recognised("BLES01430"))
        content = "EP0002-BLES01430_00-MW3P000000000124"
        self.start("BLES01430",
                   {"default_mp.self": self_file("mw3", "default_mp.self",
                                                 content_id=content),
                    "default.self": self_file("mw3", "default.self",
                                              content_id=content)})
        report = self.scan("BLES01430")
        self.assertTrue(report.ok, report.error)
        self.assertFalse(report.verified)
        self.assertEqual(report.file_for("default_mp.self").state,
                         flow.NOT_PATCHED)
        self.assertTrue(report.can_patch)

    def test_an_unverified_release_still_has_its_offset_cross_checked(self):
        record = next(item for item in titles.MW3_BINARIES
                      if item["name"] == "default_mp.self")
        odd = images.wrap(
            images.info_for("EP0002-BLES01430_00-MW3P000000000124", "USPRX",
                            "default_mp.self", key_revision="0019",
                            fw_version="0004000000000000"),
            record["klicensee"],
            images.mw3_image("stock", offset=0x2000))
        self.start("BLES01430", {"default_mp.self": odd})
        report = self.scan("BLES01430")
        item = report.file_for("default_mp.self")
        self.assertEqual(item.state, flow.UNRECOGNISED)
        self.assertIn("00330D20", item.detail)
        self.assertFalse(report.can_patch)

    def test_a_release_whose_files_will_not_open_is_its_own_answer(self):
        record = next(item for item in titles.MW3_BINARIES
                      if item["name"] == "default_mp.self")
        locked = images.wrap(
            images.info_for("EP0002-BLES01430_00-MW3P000000000124", "USPRX",
                            "default_mp.self", key_revision="0019",
                            fw_version="0004000000000000"),
            record["klicensee"][::-1], images.mw3_image("stock"))
        self.start("BLES01430", {"default_mp.self": locked})
        report = self.scan("BLES01430")
        item = report.file_for("default_mp.self")
        self.assertEqual(item.state, flow.CANNOT_DECRYPT)
        self.assertNotEqual(item.state, flow.UNRECOGNISED)
        self.assertNotEqual(item.state, flow.NOT_EXAMINED)
        self.assertIn("BLES01430", item.detail)
        self.assertFalse(report.can_patch)
        self.assertEqual(report.unrecognised, [])
        self.assertEqual(report.not_examined, [])
        for forbidden in ("not installed", "your fault", "fault in this "
                          "program"):
            self.assertNotIn(forbidden, item.detail.lower())
        self.assertEqual(self.server.written, {})

    def test_the_verified_and_unverified_distinction_is_queryable(self):
        self.assertTrue(titles.is_verified(MW3_ID))
        self.assertTrue(titles.is_verified(BO2_ID))
        self.assertFalse(titles.is_verified("BLES01430"))
        self.assertTrue(set(titles.VERIFIED_TITLE_IDS)
                        <= set(titles.KNOWN_TITLE_IDS))
        self.assertLess(len(titles.VERIFIED_TITLE_IDS),
                        len(titles.KNOWN_TITLE_IDS))
        for title_id, key in titles.VERIFIED_TITLE_IDS.items():
            self.assertEqual(titles.KNOWN_TITLE_IDS[title_id], key)
            self.assertIsNotNone(titles.sku_for(title_id), title_id)

    def test_the_two_halves_recognise_exactly_the_same_releases(self):
        for spec in patchstate.TITLES:
            mine = sorted(title_id
                          for title_id, key in titles.KNOWN_TITLE_IDS.items()
                          if key == spec.key)
            self.assertEqual(sorted(spec.title_ids), mine, spec.key)
            self.assertEqual(
                sorted(spec.verified_title_ids),
                sorted(title_id
                       for title_id, key in titles.VERIFIED_TITLE_IDS.items()
                       if key == spec.key), spec.key)

    def test_a_title_id_in_neither_list_is_neither_game(self):
        for title_id in ("BLJS10032", "BLES01702", "BLUS99999", "NPEB02143",
                         "BLJM61034"):
            self.assertFalse(titles.is_recognised(title_id), title_id)
            self.assertIsNone(titles.config_for(title_id), title_id)
            self.assertFalse(titles.is_verified(title_id), title_id)

    def test_state_comes_from_the_bytes_and_not_from_the_size(self):
        stock = self_file("mw3", "default_mp.self", "stock")
        patched = self_file("mw3", "default_mp.self", "patched")
        self.assertEqual(len(stock), len(patched))

        self.start(MW3_ID, {"default_mp.self": stock,
                            "default.self": self_file("mw3", "default.self")})
        report = self.scan(MW3_ID)
        self.assertEqual(report.file_for("default_mp.self").state,
                         flow.NOT_PATCHED)
        self.assertTrue(report.can_patch)

        self.tearDown_servers()
        self.start(MW3_ID, {"default_mp.self": patched,
                            "default.self": self_file("mw3", "default.self")})
        report = self.scan(MW3_ID)
        self.assertEqual(report.file_for("default_mp.self").state,
                         flow.PATCHED)
        self.assertFalse(report.can_patch)

    def tearDown_servers(self):
        self.server.stop()

    def test_default_self_is_reported_but_has_no_patch_site(self):
        self.start(MW3_ID, {"default_mp.self": self_file("mw3",
                                                         "default_mp.self"),
                            "default.self": self_file("mw3", "default.self")})
        report = self.scan(MW3_ID)
        other = report.file_for("default.self")
        self.assertEqual(other.state, flow.NO_SITE)
        self.assertTrue(other.present)
        self.assertEqual([item.name for item in report.to_patch],
                         ["default_mp.self"])

    def test_bytes_matching_neither_value_are_never_patched(self):
        self.start(MW3_ID, {"default_mp.self": self_file("mw3",
                                                         "default_mp.self",
                                                         "neither")})
        report = self.scan(MW3_ID)
        item = report.file_for("default_mp.self")
        self.assertEqual(item.state, flow.UNRECOGNISED)
        self.assertTrue(item.sha1)
        self.assertFalse(report.can_patch)

        result = flow.patch(self.writer(), FakeScetool(), report,
                            root=self.workspace())
        self.assertFalse(result.ok)
        self.assertEqual(self.server.written, {})

    def test_a_site_at_the_wrong_offset_is_unrecognised(self):
        record = next(item for item in titles.MW3_BINARIES
                      if item["name"] == "default_mp.self")
        odd = images.wrap(
            images.info_for(MW3_CONTENT, "USPRX", "default_mp.self",
                            key_revision="0019",
                            fw_version="0004000000000000"),
            record["klicensee"],
            images.mw3_image("stock", offset=0x2000))
        self.start(MW3_ID, {"default_mp.self": odd})
        report = self.scan(MW3_ID)
        item = report.file_for("default_mp.self")
        self.assertEqual(item.state, flow.UNRECOGNISED)
        self.assertIn("00330D20", item.detail)
        self.assertFalse(report.can_patch)

    def test_the_files_that_will_not_open_are_named_and_left_alone(self):
        content = "EP0002-BLES01720_00-CODBLOPS2PATCH09"
        files = {"EBOOT.BIN": self_file("bo2", "EBOOT.BIN",
                                        content_id=content)}
        for name in ("t6_ps3f.self", "t6mp_ps3f.self"):
            record = next(item for item in titles.BO2_BINARIES
                          if item["name"] == name)
            site = titles.site_for(record)
            files[name] = images.wrap(
                images.info_for(content, "USPRX", name, key_revision="001C",
                                fw_version="0004002000000000"),
                record["klicensee"][::-1],
                images.bo2_image("stock", offset=site["file_offset"]))
        self.start("BLES01720", files)
        report = self.scan("BLES01720")
        self.assertEqual(sorted(item.name for item in report.cannot_decrypt),
                         ["t6_ps3f.self", "t6mp_ps3f.self"])
        self.assertEqual([item.name for item in report.to_patch],
                         ["EBOOT.BIN"])
        self.assertEqual(report.error, "")
        self.assertTrue(report.can_patch)
        pairs = report.half_pairs()
        self.assertEqual(len(pairs), 1)
        _image, writing, leaving = pairs[0]
        self.assertEqual(writing, ["EBOOT.BIN"])
        self.assertEqual(leaving, ["t6_ps3f.self"])
        result = flow.patch(self.writer(), FakeScetool(), report,
                            root=self.workspace())
        self.assertEqual([path.rsplit("/", 1)[-1]
                          for path in sorted(self.server.written)],
                         ["EBOOT.BIN"])
        self.assertEqual(result.changed, ["EBOOT.BIN"])

    def test_the_wrong_klicensee_on_a_verified_release_blames_nobody(self):
        record = next(item for item in titles.MW3_BINARIES
                      if item["name"] == "default_mp.self")
        wrong = images.wrap(
            images.info_for(MW3_CONTENT, "USPRX", "default_mp.self",
                            key_revision="0019",
                            fw_version="0004000000000000"),
            record["klicensee"][::-1], images.mw3_image("stock"))
        self.start(MW3_ID, {"default_mp.self": wrong})
        report = self.scan(MW3_ID)
        item = report.file_for("default_mp.self")
        self.assertEqual(item.state, flow.CANNOT_DECRYPT)
        self.assertIn(MW3_ID, item.detail)
        self.assertIn("worked on before", item.detail)
        self.assertFalse(report.can_patch)

    def test_the_wrong_klicensee_is_reported_rather_than_guessed_at(self):
        record = next(item for item in titles.MW3_BINARIES
                      if item["name"] == "default_mp.self")
        wrong = images.wrap(
            images.info_for(MW3_CONTENT, "USPRX", "default_mp.self",
                            key_revision="0019",
                            fw_version="0004000000000000"),
            record["klicensee"][::-1], images.mw3_image("stock"))
        self.start(MW3_ID, {"default_mp.self": wrong})
        report = self.scan(MW3_ID)
        item = report.file_for("default_mp.self")
        self.assertEqual(item.state, flow.CANNOT_DECRYPT)
        self.assertIn("klicensee", item.detail)
        self.assertFalse(report.can_patch)

    def test_black_ops_two_scans_all_three_files(self):
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in ("EBOOT.BIN", "t6_ps3f.self",
                                         "t6mp_ps3f.self")})
        report = self.scan(BO2_ID)
        self.assertEqual(sorted(item.name for item in report.to_patch),
                         ["EBOOT.BIN", "t6_ps3f.self", "t6mp_ps3f.self"])
        self.assertTrue(report.can_patch)

    def test_one_unrecognised_file_does_not_stop_the_other_two(self):
        files = {name: self_file("bo2", name)
                 for name in ("EBOOT.BIN", "t6_ps3f.self")}
        files["t6mp_ps3f.self"] = self_file("bo2", "t6mp_ps3f.self", "neither")
        self.start(BO2_ID, files)
        report = self.scan(BO2_ID)
        self.assertEqual(len(report.to_patch), 2)
        self.assertTrue(report.can_patch)
        self.assertEqual([item.name for item in report.blocked],
                         ["t6mp_ps3f.self"])

    def test_the_unrecognised_file_is_still_never_written(self):
        files = {name: self_file("bo2", name)
                 for name in ("EBOOT.BIN", "t6_ps3f.self")}
        files["t6mp_ps3f.self"] = self_file("bo2", "t6mp_ps3f.self", "neither")
        self.start(BO2_ID, files)
        report = self.scan(BO2_ID)
        self.assertNotIn("t6mp_ps3f.self",
                         [item.name for item in report.chosen])
        out = flow.patch(self.writer(), FakeScetool(), report,
                         root=self.workspace())
        self.assertNotIn("t6mp_ps3f.self", out.uploaded)
        self.assertNotIn("t6mp_ps3f.self", out.changed)

    def test_a_missing_file_does_not_stop_the_ones_that_are_there(self):
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in ("EBOOT.BIN", "t6_ps3f.self")})
        report = self.scan(BO2_ID)
        self.assertEqual(report.missing, ["t6mp_ps3f.self"])
        self.assertTrue(report.can_patch)
        self.assertEqual(len(report.chosen), 2)

    def test_files_from_two_different_installs_are_refused(self):
        files = {name: self_file("bo2", name)
                 for name in ("EBOOT.BIN", "t6_ps3f.self")}
        files["t6mp_ps3f.self"] = self_file(
            "bo2", "t6mp_ps3f.self",
            content_id="UP0002-BLUS31011_00-CODBLOPS2PATCH09")
        self.start(BO2_ID, files)
        report = self.scan(BO2_ID)
        self.assertFalse(report.ok)
        self.assertIn("ContentID", report.error)
        self.assertFalse(report.can_patch)

    def test_a_scetool_that_cannot_run_stops_the_scan_with_its_own_reason(self):
        self.start(MW3_ID, {"default_mp.self": self_file("mw3",
                                                         "default_mp.self")})

        class Unusable(FakeScetool):
            problem = "scetool is a Windows program and this is not Windows."

        report = self.scan(MW3_ID, Unusable())
        self.assertFalse(report.ok)
        self.assertIn("Windows", report.error)

    def test_the_signer_runs_on_whatever_this_is(self):
        from ps3tools.patching.signer import Signer
        real = Signer()
        self.assertEqual(real.problem, "")
        self.assertTrue(real.available)

    def test_a_keys_file_that_is_not_there_says_which_file(self):
        from ps3tools.patching.signer import Signer
        broken = Signer(keys_path="/nowhere/at/all/keys")
        self.assertIn("/nowhere/at/all/keys", broken.problem)
        self.assertFalse(broken.available)


class TheBackup(ConsoleCase):
    def setUp(self):
        self.files = {"default_mp.self": self_file("mw3", "default_mp.self")}
        self.start(MW3_ID, self.files)

    def test_it_copies_and_checks_against_the_console(self):
        folder = os.path.join(self.workspace(), "backup")
        saved = backups.make(self.writer(), titles.usrdir_for(MW3_ID),
                             ["default_mp.self"], folder)
        entry = saved.entry_for("default_mp.self")
        with open(entry["path"], "rb") as handle:
            self.assertEqual(handle.read(), self.files["default_mp.self"])
        self.assertEqual(
            entry["sha1"],
            hashlib.sha1(self.files["default_mp.self"]).hexdigest())

    def test_it_refuses_when_the_local_folder_cannot_be_made(self):
        blocker = os.path.join(self.workspace(), "in-the-way")
        with open(blocker, "wb") as handle:
            handle.write(b"not a folder")
        with self.assertRaises(backups.BackupFailed) as caught:
            backups.make(self.writer(), titles.usrdir_for(MW3_ID),
                         ["default_mp.self"],
                         os.path.join(blocker, "backup"))
        self.assertIn("Nothing has been changed", str(caught.exception))

    def test_it_refuses_when_the_console_will_not_hand_the_file_over(self):
        self.server.fault = lambda verb, argument: (
            "550 no such file" if verb == "RETR" else None)
        with self.assertRaises(backups.BackupFailed):
            backups.make(self.writer(), titles.usrdir_for(MW3_ID),
                         ["default_mp.self"],
                         os.path.join(self.workspace(), "backup"))


class ThePatch(ConsoleCase):
    def scan_and_patch(self, title_id, files, fault=None, writer_class=None,
                       root=None, tool=None, **writer_extra):
        self.start(title_id, files)
        tool = tool or FakeScetool()
        report = flow.scan(self.writer(), tool, title_id)
        self.assertTrue(report.can_patch, report.error or report.notes)
        if fault is not None:
            self.server.fault = fault
        writer = self.writer(writer_class or FtpWriter, **writer_extra)
        result = flow.patch(writer, tool, report,
                            root=root or self.workspace())
        return report, result

    def test_a_clean_run_writes_the_patched_file_and_keeps_the_original(self):
        original = self_file("mw3", "default_mp.self")
        report, result = self.scan_and_patch(
            MW3_ID, {"default_mp.self": original,
                     "default.self": self_file("mw3", "default.self")})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.changed, ["default_mp.self"])

        remote = self.remote("default_mp.self")
        self.assertEqual(list(self.server.written), [remote])
        landed = self.image_of(self.server.written[remote])
        site = titles.PATCH_SITES["mw3-multiplayer"]
        self.assertEqual(landed[site["file_offset"]:site["file_offset"] + 4],
                         site["patched"])
        self.assertNotIn(self.remote("default.self"), self.server.written)

        entry = result.backup.entry_for("default_mp.self")
        with open(entry["path"], "rb") as handle:
            self.assertEqual(handle.read(), original)
        self.assertTrue(os.path.isdir(result.folder))

    def test_black_ops_two_writes_all_three_files(self):
        files = {name: self_file("bo2", name)
                 for name in ("EBOOT.BIN", "t6_ps3f.self", "t6mp_ps3f.self")}
        report, result = self.scan_and_patch(BO2_ID, files)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(sorted(result.changed),
                         ["EBOOT.BIN", "t6_ps3f.self", "t6mp_ps3f.self"])
        campaign = titles.PATCH_SITES["bo2-campaign"]
        multiplayer = titles.PATCH_SITES["bo2-multiplayer"]
        for name, site in (("EBOOT.BIN", campaign),
                           ("t6_ps3f.self", campaign),
                           ("t6mp_ps3f.self", multiplayer)):
            landed = self.image_of(self.server.written[self.remote(name)])
            self.assertEqual(
                landed[site["file_offset"]:site["file_offset"] + 4],
                site["patched"], name)

    def test_the_name_on_the_console_is_what_feeds_the_filename_hash(self):
        tool = FakeScetool()
        self.scan_and_patch(MW3_ID,
                            {"default_mp.self": self_file("mw3",
                                                          "default_mp.self")},
                            tool=tool)
        signed = [call for call in tool.calls if call[0] == "sign"]
        self.assertEqual([call[1] for call in signed], ["default_mp.self"])
        self.assertEqual(signed[0][2], titles.MW3_KLICENSEE)

    def test_a_backup_that_cannot_be_written_stops_before_anything_else(self):
        blocker = os.path.join(self.workspace(), "in-the-way")
        with open(blocker, "wb") as handle:
            handle.write(b"not a folder")
        _report, result = self.scan_and_patch(
            MW3_ID, {"default_mp.self": self_file("mw3", "default_mp.self")},
            root=blocker)
        self.assertFalse(result.ok)
        self.assertIn("Nothing has been changed", result.error)
        self.assertEqual(self.server.written, {})
        self.assertEqual(result.changed, [])

    def test_a_backup_the_console_will_not_hand_over_stops_before_anything(self):
        def fault(verb, argument):
            return "550 no such file" if verb == "RETR" else None

        _report, result = self.scan_and_patch(
            MW3_ID, {"default_mp.self": self_file("mw3", "default_mp.self")},
            fault=fault)
        self.assertFalse(result.ok)
        self.assertEqual(self.server.written, {})
        self.assertIsNone(result.backup)

    def test_an_upload_that_dies_mid_write_is_detected_and_rolled_back(self):
        original = self_file("mw3", "default_mp.self")
        attempts = []

        def fault(verb, argument):
            if verb != "STOR":
                return None
            attempts.append(argument)
            return "TRUNCATE:1000" if len(attempts) <= 2 else None

        _report, result = self.scan_and_patch(
            MW3_ID, {"default_mp.self": original}, fault=fault)
        self.assertFalse(result.ok)
        self.assertEqual(result.changed, [])
        self.assertEqual(result.restored, ["default_mp.self"])
        self.assertEqual(result.restore_failed, [])
        remote = self.remote("default_mp.self")
        self.assertEqual(self.server.written[remote], original)
        self.assertEqual(self.server.files[remote], original)

    def test_a_file_that_reads_back_wrong_is_rolled_back_and_reported(self):
        original = self_file("mw3", "default_mp.self")
        server_holder = self

        class Corrupting(FtpWriter):
            stores = 0

            def store(self, source, path, on_block=None):
                sent = super().store(source, path, on_block)
                Corrupting.stores += 1
                if Corrupting.stores == 1:
                    held = bytearray(server_holder.server.files[path])
                    held[-1] ^= 0xFF
                    server_holder.server.files[path] = bytes(held)
                return sent

        Corrupting.stores = 0
        _report, result = self.scan_and_patch(
            MW3_ID, {"default_mp.self": original}, writer_class=Corrupting)
        self.assertFalse(result.ok)
        self.assertIn("does not match what was sent", result.error)
        self.assertEqual(result.changed, [])
        self.assertEqual(result.restored, ["default_mp.self"])
        remote = self.remote("default_mp.self")
        self.assertEqual(self.server.files[remote], original)

    def test_the_console_disappearing_mid_patch_leaves_a_usable_backup(self):
        original = self_file("mw3", "default_mp.self")

        def fault(verb, argument):
            return "DROP" if verb == "STOR" else None

        _report, result = self.scan_and_patch(
            MW3_ID, {"default_mp.self": original}, fault=fault)
        self.assertFalse(result.ok)
        self.assertEqual(result.changed, [])
        self.assertEqual(self.server.written, {})
        self.assertTrue(result.restore_failed)
        self.assertIn(result.folder, result.error)
        self.assertIn("by hand", result.error)
        entry = result.backup.entry_for("default_mp.self")
        with open(entry["path"], "rb") as handle:
            self.assertEqual(handle.read(), original)

    def test_signing_that_fails_writes_nothing_at_all(self):
        _report, result = self.scan_and_patch(
            MW3_ID, {"default_mp.self": self_file("mw3", "default_mp.self")},
            tool=FakeScetool(fail_signing={"default_mp.self"}))
        self.assertFalse(result.ok)
        self.assertEqual(self.server.written, {})
        self.assertIn("Nothing has been written", result.error)

    def test_a_rebuild_that_does_not_come_back_the_same_writes_nothing(self):
        class Careless(FakeScetool):
            def sign(self, profile, info, source, elf_path, destination,
                     target_name, klicensee=None, grown_segments=False):
                with open(elf_path, "r+b") as handle:
                    handle.seek(0x800)
                    handle.write(b"\xDE\xAD\xBE\xEF")
                return super().sign(profile, info, source, elf_path,
                                    destination, target_name, klicensee)

        _report, result = self.scan_and_patch(
            MW3_ID, {"default_mp.self": self_file("mw3", "default_mp.self")},
            tool=Careless())
        self.assertFalse(result.ok)
        self.assertEqual(self.server.written, {})

    def test_progress_is_reported_per_file_and_per_stage(self):
        events = []
        self.start(MW3_ID, {"default_mp.self": self_file("mw3",
                                                         "default_mp.self")})
        tool = FakeScetool()
        report = flow.scan(self.writer(), tool, MW3_ID, progress=events.append)
        result = flow.patch(self.writer(), tool, report,
                            root=self.workspace(), progress=events.append)
        self.assertTrue(result.ok, result.error)
        stages = {event["stage"] for event in events}
        self.assertLessEqual({"scan", "backup", "build", "upload", "done"},
                             stages)
        self.assertTrue(any(event.get("bytes") for event in events),
                        "no byte counts were reported, so the bar is a spinner")


try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from ps3tools.shell.screen import ConnectionState, Services, Theme
    from ps3tools.screens import patcher
except ImportError:  # pragma: no cover - PySide6 is a hard dependency
    QApplication = None


class StubTheme(Theme if QApplication else object):
    changed = None

    def colour(self, token):
        return "#808080"

    @property
    def dark(self):
        return False


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class ScreenCase(ConsoleCase):
    application = None

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.application = QApplication.instance() or QApplication([])

    firmware = ("cfw", "4.93 CEX Cobra 8.5")

    running_page = ""

    def build(self, screen_class, host="127.0.0.1"):
        connection = ConnectionState(host)
        services = Services(connection, StubTheme())
        screen = screen_class(services)
        screen._read_firmware = lambda _host: self.firmware
        screen._read_running_page = lambda _host: self.running_page
        screen.dialogues = []
        screen.ask_before_starting = lambda: screen.dialogues.append("before")
        screen.say_restart_needed = lambda: screen.dialogues.append("restart")
        self.addCleanup(screen.deleteLater)
        server = getattr(self, "server", None)
        if server is not None:
            screen._scetool = lambda: FakeScetool()
            screen._lister = lambda host: transport.FtpLister(
                host, factory=factory_for(server))
            screen._writer = lambda host: FtpWriter(
                host, factory=factory_for(server))
        return screen, services

    def settle(self, services):
        deadline = time.monotonic() + 30.0
        quiet = 0
        while time.monotonic() < deadline:
            self.application.processEvents()
            idle = services.wait(50)
            self.application.processEvents()
            if services.running_tasks() or not idle:
                quiet = 0
                continue
            quiet += 1
            if quiet >= 3:
                for _ in range(10):
                    self.application.processEvents()
                return
        outstanding = ", ".join(services.running()) or "nothing named"
        raise AssertionError(
            f"work did not settle within thirty seconds; still running: "
            f"{outstanding}")


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class TheScreen(ScreenCase):
    def test_every_card_registers_from_one_class(self):
        from ps3tools.shell import registry
        keys = {item.key: item for item in registry.screens()}
        for key, tile in (("bo2", "B2"), ("mw3", "M3"), ("bo1", "B1"),
                          ("mw2", "M2")):
            self.assertIn(key, keys)
            self.assertIs(keys[key].__bases__[0], patcher.PatcherScreen)
            self.assertEqual(keys[key].tile, tile)
            self.assertEqual(keys[key].group, "fixes")
        orders = [keys[key].order for key in ("bo2", "mw3", "bo1", "mw2")]
        self.assertEqual(orders, sorted(orders))
        self.assertEqual(len(set(orders)), len(orders))

    def test_with_no_address_it_says_so_rather_than_hanging(self):
        screen, services = self.build(patcher.BlackOpsTwoPatcher, host="")
        self.assertIsNone(screen.start_scan())
        self.assertFalse(screen._patch.isEnabled())
        self.assertEqual(screen._detail.text(), "")
        self.assertIn("address", screen._panel_heading.text().lower())
        self.assertIn("address", screen._panel_body.text().lower())
        self.settle(services)

    def test_entering_the_screen_scans_without_a_button_being_pressed(self):
        self.start(MW3_ID, {"default_mp.self": self_file("mw3",
                                                         "default_mp.self"),
                            "default.self": self_file("mw3", "default.self")})
        screen, services = self.build(patcher.ModernWarfareThreePatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = None
        screen.on_enter()
        self.settle(services)
        self.assertEqual(screen._files.topLevelItemCount(), 2)
        self.assertTrue(screen._patch.isEnabled())
        self.assertIn("default_mp.self", screen._detail.text())
        self.assertEqual(self.server.written, {})

    def no_title_update(self):
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        found = flow.Location(flow.NO_UPDATE, title_ids=[BO2_ID])
        screen._on_scanned((found, None, ""))
        return screen

    def test_the_no_update_state_offers_to_fetch_it_from_game_updates(self):
        screen = self.no_title_update()
        self.assertFalse(screen._panel_button.isHidden())
        asked = []
        screen.request_tool.connect(lambda key, title: asked.append((key,
                                                                     title)))
        screen._panel_button.click()
        self.assertEqual(asked, [("updates", "bo2")])

    def test_launching_the_game_is_still_offered_as_the_other_way(self):
        screen = self.no_title_update()
        words = screen._panel_body.text()
        self.assertIn("Game updates can fetch it", words)
        self.assertIn("let it download its own update", words)

    def test_nothing_was_patched_so_there_is_nothing_to_put_back(self):
        screen = self.no_title_update()
        self.assertFalse(screen._restore.isEnabled())

    def test_it_refuses_to_navigate_away_while_writing(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        self.assertTrue(screen.can_leave())
        screen._writing = True
        self.assertFalse(screen.can_leave())


from ps3tools import detect as detection  # noqa: E402


class StubLister:
    def __init__(self, listing=GAME_DIR, open_error=None, list_error=None,
                 later_error=None):
        self.listing = listing
        self.open_error = open_error
        self.list_error = list_error
        self.later_error = later_error
        self.lists = 0

    def open(self):
        if self.open_error:
            raise self.open_error
        return self

    def list_dir(self, path):
        self.lists += 1
        if self.list_error:
            raise self.list_error
        if self.later_error and self.lists > 1:
            raise self.later_error
        return self.listing

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass


def installation(state, title_id=BO2_ID, key="bo2", tu_version=None,
                 expected=(), missing=()):
    config = titles.TITLES[key]
    unknown = state == "unknown_variant"
    return detection.Installation(
        title_id=title_id, title_key=None if unknown else key,
        name=config["name"], short=config["short"],
        path=f"/dev_hdd0/game/{title_id}",
        usrdir=titles.usrdir_for(title_id), state=state, config=config,
        expected=list(expected), missing=list(missing),
        tu_version=tu_version,
        candidate_keys=(key,) if unknown else (),
        verified=titles.is_verified(title_id))


def detector_for(*found, notes=()):
    report = detection.Report(installations=list(found), notes=list(notes))
    return lambda lister: report


class TheSearchForAnInstallation(unittest.TestCase):
    def test_a_console_that_does_not_answer_is_not_an_empty_hard_drive(self):
        lister = StubLister(open_error=OSError("timed out"))
        found = flow.locate(lister, "bo2", detector=detector_for())
        self.assertEqual(found.state, flow.UNREACHABLE)
        self.assertIn("timed out", found.reason)
        self.assertEqual(lister.lists, 0)

    def test_a_folder_that_cannot_be_listed_is_this_tools_problem(self):
        lister = StubLister(list_error=ftplib.error_perm("550 access denied"))
        found = flow.locate(lister, "bo2", detector=detector_for())
        self.assertEqual(found.state, flow.LIST_FAILED)
        self.assertIn("550", found.reason)

    def test_a_listing_in_an_unknown_format_is_not_read_as_nothing_installed(self):
        lister = StubLister(listing="totally unexpected\nlines of nonsense\n")
        found = flow.locate(lister, "bo2", detector=detector_for())
        self.assertEqual(found.state, flow.LIST_FAILED)
        self.assertIn("totally unexpected", found.reason)

    def test_a_console_that_dies_during_the_walk_is_not_nothing_installed(self):
        lister = StubLister(later_error=EOFError())
        found = flow.locate(lister, "bo2", detector=detector_for())
        self.assertEqual(found.state, flow.UNREACHABLE)

    def test_an_answering_console_with_no_copy_of_the_game_is_not_found(self):
        lister = StubLister()
        found = flow.locate(lister, "bo2", detector=detector_for())
        self.assertEqual(found.state, flow.NOT_INSTALLED)
        self.assertEqual(found.reason, "")

    def test_installed_without_a_title_update_keeps_its_own_state(self):
        lister = StubLister()
        found = flow.locate(lister, "bo2",
                            detector=detector_for(installation("no_update")))
        self.assertEqual(found.state, flow.NO_UPDATE)
        self.assertEqual(found.title_id, BO2_ID)

    def test_an_unknown_sku_is_kept_apart_from_a_missing_update(self):
        lister = StubLister()
        found = flow.locate(
            lister, "bo2",
            detector=detector_for(installation("unknown_variant")))
        self.assertEqual(found.state, flow.UNKNOWN_VARIANT)

    def test_a_ready_installation_wins_over_an_incomplete_one(self):
        lister = StubLister()
        found = flow.locate(
            lister, "bo2",
            detector=detector_for(installation("no_update"),
                                  installation("ready")))
        self.assertEqual(found.state, flow.READY)
        self.assertEqual(found.title_ids, [BO2_ID])

    def test_the_folder_holding_the_binaries_beats_a_licence_only_folder(self):
        wanted = [item["name"] for item in titles.binaries_for(BO2_ID)]
        licences = installation("no_update", title_id="BLUS31011",
                                expected=wanted, missing=wanted)
        game = installation("no_update", title_id="NPUB31054",
                            expected=wanted, missing=wanted[:1])
        found = flow.locate(StubLister(), "bo2",
                            detector=detector_for(licences, game))
        self.assertEqual(found.title_id, "NPUB31054")
        self.assertEqual(found.installation.title_id, "NPUB31054")

    def test_one_folder_is_not_reported_as_a_choice_between_folders(self):
        wanted = [item["name"] for item in titles.binaries_for(BO2_ID)]
        found = flow.locate(
            StubLister(), "bo2",
            detector=detector_for(installation("ready", expected=wanted)))
        self.assertEqual(found.state, flow.READY)
        self.assertEqual(
            [note for note in found.notes if "more than one folder" in note],
            [])

    def test_the_note_names_the_folder_that_was_used_and_the_others(self):
        wanted = [item["name"] for item in titles.binaries_for(BO2_ID)]
        licences = installation("no_update", title_id="BLUS31011",
                                expected=wanted, missing=wanted)
        game = installation("no_update", title_id="NPUB31054",
                            expected=wanted, missing=wanted[:1])
        found = flow.locate(StubLister(), "bo2",
                            detector=detector_for(licences, game))
        said = [note for note in found.notes if "more than one folder" in note]
        self.assertEqual(len(said), 1)
        self.assertIn("NPUB31054 was used", said[0])
        self.assertIn("BLUS31011", said[0])

    def test_without_the_detection_module_the_two_plain_answers_still_work(self):
        self.assertEqual(flow.locate(StubLister(), "bo2").state, flow.READY)
        self.assertEqual(
            flow.locate(StubLister(listing=""), "bo2").state,
            flow.NOT_INSTALLED)


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class TheStateTheScreenReports(ScreenCase):
    def screen_with(self, lister, detector=None):
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        screen._scetool = lambda: FakeScetool()
        screen._lister = lambda host: lister
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = (None if detector is None else
                          type("stub", (), {"find_installations":
                                            staticmethod(detector)}))
        screen.on_enter()
        self.settle(services)
        return screen

    def words(self, screen):
        return " ".join([screen._panel_heading.text(), screen._panel_body.text(),
                         screen._panel_reason.text()])

    def test_a_console_that_does_not_answer_says_what_to_check(self):
        screen = self.screen_with(StubLister(open_error=OSError("no route")),
                                  detector_for())
        self.assertTrue(screen._panel.isVisibleTo(screen))
        self.assertEqual(screen._panel_token, "error")
        self.assertIn("did not answer", screen._panel_heading.text())
        words = self.words(screen)
        for expected in ("switched on", "webMAN", "router", "main menu"):
            self.assertIn(expected, words)
        self.assertIn("no route", screen._panel_reason.text())
        self.assertFalse(screen._patch.isEnabled())

    def test_a_folder_that_could_not_be_listed_is_owned_not_blamed(self):
        screen = self.screen_with(
            StubLister(list_error=ftplib.error_perm("550 nope")),
            detector_for())
        self.assertEqual(screen._panel_token, "error")
        words = self.words(screen)
        self.assertIn("fault in this program", words)
        self.assertIn("you have not done anything to cause it", words)
        self.assertIn("550 nope", screen._panel_reason.text())
        self.assertNotIn("not installed", words)

    def test_nothing_installed_says_so_plainly_and_is_not_an_alarm(self):
        screen = self.screen_with(StubLister(), detector_for())
        self.assertEqual(screen._panel_token, "text_dim")
        words = self.words(screen)
        self.assertIn("not installed on this console", words)
        self.assertIn("no title update", words)

    def test_a_missing_title_update_is_not_presented_as_a_failure(self):
        screen = self.screen_with(
            StubLister(), detector_for(installation("no_update")))
        self.assertEqual(screen._panel_token, "info")
        self.assertNotIn(screen._panel_token, ("error", "warn"))
        words = self.words(screen)
        self.assertIn("title update has not been downloaded", words)
        self.assertIn("Nothing is wrong", words)
        self.assertIn("start", words.lower())
        self.assertIn("Scan again", words)
        for forbidden in ("error", "failed", "could not be reached"):
            self.assertNotIn(forbidden, words.lower() if forbidden.islower()
                             else words)

    def test_a_folder_that_could_be_two_games_is_the_one_refusal_left(self):
        screen = self.screen_with(
            StubLister(), detector_for(installation("unknown_variant")))
        self.assertEqual(screen._panel_token, "warn")
        words = self.words(screen)
        self.assertIn("cannot tell which game", words)
        self.assertIn("more than one game", words)
        self.assertIn("exactly as it was", words)
        self.assertFalse(screen._patch.isEnabled())

    def test_the_refusal_never_puts_another_game_in_front_of_anybody(self):
        screen = self.screen_with(
            StubLister(), detector_for(installation("unknown_variant")))
        words = self.words(screen).lower()
        for forbidden in ("delete", "remove", "uninstall", "ghosts"):
            self.assertNotIn(forbidden, words)

    def test_no_two_states_say_the_same_thing(self):
        said = set()
        for detector in (detector_for(),
                         detector_for(installation("no_update")),
                         detector_for(installation("unknown_variant"))):
            screen = self.screen_with(StubLister(), detector)
            said.add(screen._panel_heading.text())
        screen = self.screen_with(StubLister(open_error=OSError("gone")),
                                  detector_for())
        said.add(screen._panel_heading.text())
        screen = self.screen_with(
            StubLister(list_error=ftplib.error_perm("550 nope")),
            detector_for())
        said.add(screen._panel_heading.text())
        self.assertEqual(len(said), 5, said)

    def test_a_ready_installation_shows_the_files_and_no_panel(self):
        self.start(MW3_ID, {"default_mp.self": self_file("mw3",
                                                         "default_mp.self"),
                            "default.self": self_file("mw3", "default.self")})
        screen, services = self.build(patcher.ModernWarfareThreePatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(installation("ready", MW3_ID, "mw3")))})
        screen.on_enter()
        self.settle(services)
        self.assertEqual(screen._panel_token, "")
        self.assertFalse(screen._panel.isVisibleTo(screen))
        self.assertEqual(screen._files.topLevelItemCount(), 2)
        self.assertTrue(screen._patch.isEnabled())
        self.assertEqual(self.server.written, {})


class AModdedEboot(ConsoleCase):
    def modded_eboot(self, state="stock"):
        record = next(item for item in titles.TITLES["bo2"]["binaries"]
                      if item["name"] == "EBOOT.BIN")
        site = titles.site_for(record)
        image = bytearray(images.bo2_image(state, offset=site["file_offset"]))
        image[-16] ^= 0xFF
        fields = images.info_for(BO2_CONTENT, "UEXEC", "EBOOT.BIN",
                                 key_revision="001C",
                                 fw_version="0004002000000000")
        return images.wrap(fields, record["klicensee"] or "", bytes(image))

    def scan(self, eboot):
        files = {name: self_file("bo2", name)
                 for name in ("t6_ps3f.self", "t6mp_ps3f.self")}
        files["EBOOT.BIN"] = eboot
        self.start(BO2_ID, files)
        return flow.scan(self.writer(), FakeScetool(), BO2_ID)

    def test_a_modded_eboot_is_refused(self):
        report = self.scan(self.modded_eboot())
        item = report.file_for("EBOOT.BIN")
        self.assertEqual(item.state, flow.UNRECOGNISED)
        self.assertIn("modified", item.detail)
        self.assertIn("stock", item.detail)
        self.assertNotIn("EBOOT.BIN", [i.name for i in report.to_patch])

    def test_the_multiplayer_file_is_still_offered(self):
        report = self.scan(self.modded_eboot())
        self.assertEqual([i.name for i in report.to_patch], ["t6mp_ps3f.self"])

    def test_a_stock_eboot_beside_a_patched_copy_is_still_offered(self):
        files = {"t6_ps3f.self": self_file("bo2", "t6_ps3f.self",
                                           state="patched"),
                 "t6mp_ps3f.self": self_file("bo2", "t6mp_ps3f.self"),
                 "EBOOT.BIN": self_file("bo2", "EBOOT.BIN")}
        self.start(BO2_ID, files)
        report = flow.scan(self.writer(), FakeScetool(), BO2_ID)
        self.assertEqual(report.file_for("EBOOT.BIN").state, flow.NOT_PATCHED)
        self.assertEqual(report.file_for("t6_ps3f.self").state, flow.PATCHED)


class AFileThatIsNotTheBinaryItShouldBe(ConsoleCase):
    def swapped_eboot(self, state="stock"):
        record = next(item for item in titles.TITLES["bo2"]["binaries"]
                      if item["name"] == "EBOOT.BIN")
        site = titles.PATCH_SITES["bo2-multiplayer"]
        image = images.bo2_image(state, offset=site["file_offset"])
        fields = images.info_for(BO2_CONTENT, "UEXEC", "EBOOT.BIN",
                                 key_revision="001C",
                                 fw_version="0004002000000000")
        return images.wrap(fields, record["klicensee"] or "", image)

    def scan_with_swapped_eboot(self, state="stock"):
        files = {name: self_file("bo2", name)
                 for name in ("t6_ps3f.self", "t6mp_ps3f.self")}
        files["EBOOT.BIN"] = self.swapped_eboot(state)
        self.start(BO2_ID, files)
        return flow.scan(self.writer(), FakeScetool(), BO2_ID)

    def test_it_is_reported_as_replaced_rather_than_unrecognised(self):
        report = self.scan_with_swapped_eboot()
        item = report.file_for("EBOOT.BIN")
        self.assertEqual(item.state, flow.REPLACED)
        self.assertNotIn(item, report.unrecognised)
        self.assertIn(item, report.replaced)

    def test_it_says_what_the_file_actually_is(self):
        report = self.scan_with_swapped_eboot()
        said = report.file_for("EBOOT.BIN").detail
        self.assertIn("EBOOT.BIN", said)
        self.assertIn("replaced", said)
        self.assertIn("mp.elf", said)
        self.assertIn("multiplayer", said)

    def test_it_is_never_written_to(self):
        report = self.scan_with_swapped_eboot()
        self.assertNotIn("EBOOT.BIN",
                         [item.name for item in report.to_patch])
        self.assertNotIn("EBOOT.BIN", [item.name for item in report.chosen])
        self.assertIn(report.file_for("EBOOT.BIN"), report.blocked)

    def test_the_files_beside_it_are_still_judged_on_their_own(self):
        report = self.scan_with_swapped_eboot()
        self.assertEqual(
            sorted(item.name for item in report.to_patch),
            ["t6_ps3f.self", "t6mp_ps3f.self"])
        self.assertTrue(report.can_patch)

    def test_it_is_not_reported_as_an_error_on_the_whole_title(self):
        report = self.scan_with_swapped_eboot()
        self.assertEqual(report.error, "")

    def test_the_scan_says_so_in_its_notes(self):
        report = self.scan_with_swapped_eboot()
        self.assertTrue(any("EBOOT.BIN" in note and "replaced" in note
                            for note in report.notes), report.notes)

    def test_an_already_patched_impostor_is_still_an_impostor(self):
        report = self.scan_with_swapped_eboot(state="patched")
        self.assertEqual(report.file_for("EBOOT.BIN").state, flow.REPLACED)

    def test_an_ordinary_set_is_untouched_by_the_check(self):
        files = {name: self_file("bo2", name)
                 for name in ("EBOOT.BIN", "t6_ps3f.self", "t6mp_ps3f.self")}
        self.start(BO2_ID, files)
        report = flow.scan(self.writer(), FakeScetool(), BO2_ID)
        self.assertEqual(report.replaced, [])
        self.assertEqual(sorted(item.name for item in report.to_patch),
                         ["EBOOT.BIN", "t6_ps3f.self", "t6mp_ps3f.self"])

    def test_a_build_nobody_has_seen_is_not_called_replaced(self):
        record = next(item for item in titles.TITLES["bo2"]["binaries"]
                      if item["name"] == "EBOOT.BIN")
        image = images.bo2_image("stock", offset=0x3000)
        fields = images.info_for(BO2_CONTENT, "UEXEC", "EBOOT.BIN",
                                 key_revision="001C",
                                 fw_version="0004002000000000")
        files = {name: self_file("bo2", name)
                 for name in ("t6_ps3f.self", "t6mp_ps3f.self")}
        files["EBOOT.BIN"] = images.wrap(fields, record["klicensee"] or "",
                                         image)
        self.start(BO2_ID, files)
        report = flow.scan(self.writer(), FakeScetool(), BO2_ID)
        self.assertEqual(report.file_for("EBOOT.BIN").state,
                         flow.UNRECOGNISED)
        self.assertEqual(report.replaced, [])


class ChoosingWhichCopyToPatch(ScreenCase):
    OTHER = "BLUS31011"

    def screen_with(self, *found, answer=None):
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        screen._scetool = lambda: FakeScetool()
        screen._lister = lambda host: StubLister()
        self.asked = []

        def choose(title_ids):
            self.asked.append(list(title_ids))
            return answer or ""

        screen._choose_release = choose
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        detector = detector_for(*found)
        patcher.detect = type("stub", (), {"find_installations":
                                           staticmethod(detector)})
        screen.on_enter()
        self.settle_twice(services)
        return screen, services

    def settle_twice(self, services):
        for _ in range(3):
            self.settle(services)

    def test_one_release_is_not_a_question(self):
        screen, _services = self.screen_with(installation("ready"))
        self.assertEqual(self.asked, [])
        self.assertIn(BO2_ID, screen._where.text())

    def test_the_release_is_named_even_when_there_is_only_one(self):
        screen, _services = self.screen_with(installation("ready"))
        self.assertIn(titles.usrdir_for(BO2_ID), screen._where.text())

    def test_two_releases_are_put_to_the_user(self):
        screen, _services = self.screen_with(
            installation("ready"), installation("ready", title_id=self.OTHER),
            answer=self.OTHER)
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(sorted(self.asked[0]), sorted([BO2_ID, self.OTHER]))
        self.assertIn(self.OTHER, screen._where.text())

    def test_nothing_is_read_from_the_copy_that_was_not_chosen(self):
        screen, _services = self.screen_with(
            installation("ready"), installation("ready", title_id=self.OTHER),
            answer=self.OTHER)
        self.assertEqual(screen._scan.title_id, self.OTHER)
        self.assertNotIn(BO2_ID, screen._where.text())

    def test_saying_no_reads_nothing_and_says_why(self):
        screen, _services = self.screen_with(
            installation("ready"), installation("ready", title_id=self.OTHER),
            answer=None)
        self.assertIsNone(screen._scan)
        self.assertFalse(screen._patch.isEnabled())
        words = " ".join([screen._panel_heading.text(),
                          screen._panel_body.text(),
                          screen._panel_reason.text()])
        self.assertIn("more than one copy", words)
        self.assertIn(BO2_ID, words)
        self.assertIn(self.OTHER, words)

    def test_scanning_again_asks_again(self):
        screen, services = self.screen_with(
            installation("ready"), installation("ready", title_id=self.OTHER),
            answer=self.OTHER)
        self.assertEqual(len(self.asked), 1)
        screen._on_rescan()
        self.settle_twice(services)
        self.assertEqual(len(self.asked), 2)


class ReconnectingCostsNothingWhenNobodyIsInAHurry(unittest.TestCase):
    def writer_that_drops_once(self, last_ok_ago):
        from ps3tools.patching import ftpwrite
        slept = []
        attempts = []

        class Flaky:
            sock = None

            def getwelcome(inner):
                return "220 webMANftpd 1.47.48q MOD [NTFS:0]"

            def voidcmd(inner, command):
                attempts.append(command)
                if len(attempts) == 1:
                    raise ftplib.error_temp("421 goodbye")
                return "200 ok"

            def quit(inner):
                raise ftplib.error_temp("421 already gone")

            def close(inner):
                pass

        writer = ftpwrite.FtpWriter("127.0.0.1", factory=Flaky)
        writer._last_ok = (None if last_ok_ago is None
                           else time.monotonic() - last_ok_ago)
        with mock.patch.object(ftpwrite.time, "sleep", slept.append):
            writer._command(lambda ftp: ftp.voidcmd("NOOP"))
        return slept, attempts

    def test_a_drop_moments_after_working_waits_before_retrying(self):
        slept, attempts = self.writer_that_drops_once(last_ok_ago=1.0)
        self.assertEqual(slept, [ftpwrite_pause()])
        self.assertEqual(len(attempts), 2)

    def test_a_drop_long_after_working_retries_straight_away(self):
        slept, attempts = self.writer_that_drops_once(last_ok_ago=600.0)
        self.assertEqual(slept, [])
        self.assertEqual(len(attempts), 2)

    def test_a_first_command_that_drops_does_not_wait(self):
        slept, _attempts = self.writer_that_drops_once(last_ok_ago=None)
        self.assertEqual(slept, [])

    def test_a_command_that_works_is_not_delayed_at_all(self):
        from ps3tools.patching import ftpwrite
        slept = []

        class Fine:
            sock = None

            def getwelcome(inner):
                return "220 webMANftpd 1.47.48q MOD [NTFS:0]"

            def voidcmd(inner, command):
                return "200 ok"

            def quit(inner):
                return "221 bye"

            def close(inner):
                pass

        writer = ftpwrite.FtpWriter("127.0.0.1", factory=Fine)
        with mock.patch.object(ftpwrite.time, "sleep", slept.append):
            writer._command(lambda ftp: ftp.voidcmd("NOOP"))
        self.assertEqual(slept, [])
        self.assertIsNotNone(writer._last_ok)


def ftpwrite_pause():
    from ps3tools.patching import ftpwrite
    return ftpwrite.RECONNECT_PAUSE


if __name__ == "__main__":
    unittest.main()


class _NoPatchers:
    def __enter__(self):
        self._saved = dict(patchstate._patchers)
        patchstate._patchers.clear()
        patchstate._patchers.update({"bo2": None, "mw3": None})
        return self

    def __exit__(self, *_exc):
        patchstate._patchers.clear()
        patchstate._patchers.update(self._saved)
        return False


class AFileThatCouldNotBeExamined(ConsoleCase):
    def scan(self, title_id):
        return flow.scan(self.writer(), FakeScetool(), title_id)

    def setUp(self):
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in ("EBOOT.BIN", "t6_ps3f.self",
                                         "t6mp_ps3f.self")})

    def test_a_missing_patcher_is_not_examined_rather_than_unrecognised(self):
        with _NoPatchers():
            report = self.scan(BO2_ID)
        self.assertEqual(len(report.not_examined), 3)
        self.assertEqual(report.unrecognised, [])
        self.assertFalse(report.can_patch)
        for item in report.not_examined:
            self.assertEqual(item.missing_tool, "patch-bo2.py")
            self.assertIsNone(item.offset)

    def test_the_reason_names_this_program_and_not_the_user_s_files(self):
        with _NoPatchers():
            report = self.scan(BO2_ID)
        detail = report.not_examined[0].detail
        self.assertIn("patch-bo2.py", detail)
        self.assertIn("fault in this program", detail)
        for blame in ("not one this fix was written for", "wrong build",
                      "stops starting", "not recognised"):
            self.assertNotIn(blame, detail)

    def test_the_two_states_do_not_share_a_sentence(self):
        with _NoPatchers():
            fault = self.scan(BO2_ID)
        odd = {name: self_file("bo2", name)
               for name in ("EBOOT.BIN", "t6_ps3f.self")}
        odd["t6mp_ps3f.self"] = self_file("bo2", "t6mp_ps3f.self", "neither")
        self.start(BO2_ID, odd)
        mismatch = self.scan(BO2_ID)
        self.assertNotEqual(fault.not_examined[0].detail,
                            mismatch.unrecognised[0].detail)
        self.assertNotIn("fault in this program",
                         mismatch.unrecognised[0].detail)
        self.assertNotIn("patch-bo2.py", mismatch.unrecognised[0].detail)
        self.assertIn("Black Ops II binary", mismatch.unrecognised[0].detail)

    def test_the_notes_say_it_could_not_be_checked_not_that_it_is_wrong(self):
        with _NoPatchers():
            report = self.scan(BO2_ID)
        notes = " ".join(report.notes)
        self.assertIn("could not be checked by this program", notes)
        self.assertNotIn("was not recognised", notes)

    def test_applying_with_no_patcher_says_whose_fault_it_is(self):
        report = self.scan(BO2_ID)
        self.assertTrue(report.can_patch)
        with _NoPatchers():
            result = flow.patch(self.writer(), FakeScetool(), report,
                                root=self.workspace())
        self.assertFalse(result.ok)
        self.assertIn("patch-bo2.py", result.error)
        self.assertIn("fault in this program", result.error)
        self.assertEqual(self.server.written, {})


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class WhatTheScreenSaysAboutTheTwoStates(ScreenCase):
    def _screen_after_scan(self):
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = None
        screen.on_enter()
        self.settle(services)
        return screen

    def the_mixed_install(self):
        files = {"EBOOT.BIN": self_file("bo2", "EBOOT.BIN", "patched"),
                 "t6_ps3f.self": self_file("bo2", "t6_ps3f.self", "stock"),
                 "t6mp_ps3f.self": self_file("bo2", "t6mp_ps3f.self",
                                             "neither")}
        self.start(BO2_ID, files)
        return self._screen_after_scan()

    def test_a_mixed_install_can_still_patch_the_file_that_needs_it(self):
        screen = self.the_mixed_install()
        self.assertTrue(screen._patch.isEnabled())
        self.assertEqual([item.name for item in screen._scan.chosen],
                         ["t6_ps3f.self"])

    def test_it_says_which_files_it_will_write_and_which_it_will_not(self):
        screen = self.the_mixed_install()
        words = screen._detail.text()
        self.assertIn("t6_ps3f.self will be replaced", words)
        self.assertIn("EBOOT.BIN is already fixed", words)
        self.assertIn("t6mp_ps3f.self is not a build this fix was written "
                      "for", words)

    def test_the_two_that_should_match_are_not_a_veto_when_one_is_patched(self):
        screen = self.the_mixed_install()
        self.assertEqual(screen._scan.error, "")
        self.assertTrue(screen._scan.ok)

    def test_a_file_can_be_taken_out_of_the_write_by_hand(self):
        screen = self.the_mixed_install()
        row = self.row_named(screen, "t6_ps3f.self")
        self.assertTrue(row.flags() & Qt.ItemIsUserCheckable)
        row.setCheckState(0, Qt.Unchecked)
        self.assertEqual(screen._scan.chosen, [])
        self.assertFalse(screen._patch.isEnabled())
        self.assertIn("t6_ps3f.self was unticked", screen._detail.text())
        row.setCheckState(0, Qt.Checked)
        self.assertTrue(screen._patch.isEnabled())

    def test_a_file_the_user_excluded_stays_excluded_across_a_scan(self):
        screen = self.the_mixed_install()
        self.row_named(screen, "t6_ps3f.self").setCheckState(0, Qt.Unchecked)
        self.assertEqual(screen._scan.chosen, [])
        screen.start_scan()
        self.settle(screen.services if hasattr(screen, "services")
                    else self.services)
        self.assertEqual(
            self.row_named(screen, "t6_ps3f.self").checkState(0),
            Qt.Unchecked)
        self.assertEqual(screen._scan.chosen, [])

    def test_ticking_it_again_puts_it_back_across_a_scan(self):
        screen = self.the_mixed_install()
        row = self.row_named(screen, "t6_ps3f.self")
        row.setCheckState(0, Qt.Unchecked)
        row.setCheckState(0, Qt.Checked)
        screen.start_scan()
        self.settle(screen.services if hasattr(screen, "services")
                    else self.services)
        self.assertEqual(
            self.row_named(screen, "t6_ps3f.self").checkState(0), Qt.Checked)

    def test_an_unrecognised_file_is_told_where_else_to_try(self):
        screen = self.the_mixed_install()
        self.assertFalse(screen._next_step.isHidden())
        said = screen._next_step.text()
        self.assertIn("already been modified", said)
        self.assertIn("mod menu", said)
        self.assertIn(patcher.titles.TITLES["bo2"]["repo"], said)

    def test_the_link_goes_to_the_repository_and_not_the_exe(self):
        screen = self.the_mixed_install()
        said = screen._next_step.text()
        self.assertNotIn(".exe", said)
        self.assertIn("github.com/setsid/bo2-ps3-psn-freeze-fix", said)

    def test_nothing_is_said_when_every_file_was_recognised(self):
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in ("EBOOT.BIN", "t6_ps3f.self",
                                         "t6mp_ps3f.self")})
        screen = self._screen_after_scan()
        self.assertEqual(screen._scan.unrecognised, [])
        self.assertTrue(screen._next_step.isHidden())

    def test_a_file_that_cannot_be_written_has_no_tick_box(self):
        screen = self.the_mixed_install()
        for name in ("EBOOT.BIN", "t6mp_ps3f.self"):
            row = self.row_named(screen, name)
            self.assertFalse(row.flags() & Qt.ItemIsUserCheckable, name)

    def row_named(self, screen, name):
        for index in range(screen._files.topLevelItemCount()):
            row = screen._files.topLevelItem(index)
            if row.text(0) == name:
                return row
        raise AssertionError(f"no row for {name}")

    def test_a_tool_fault_does_not_warn_the_user_about_their_own_install(self):
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in ("EBOOT.BIN", "t6_ps3f.self",
                                         "t6mp_ps3f.self")})
        with _NoPatchers():
            screen = self._screen_after_scan()
        words = screen._detail.text()
        self.assertIn("patch-bo2.py", words)
        self.assertIn("fault in this program", words)
        self.assertNotIn("this fix was written for", words)
        self.assertNotIn("stops starting", words)
        self.assertFalse(screen._patch.isEnabled())
        self.assertEqual(self.server.written, {})

    def test_an_unrecognised_file_still_gets_the_mismatch_warning(self):
        files = {name: self_file("bo2", name)
                 for name in ("EBOOT.BIN", "t6_ps3f.self")}
        files["t6mp_ps3f.self"] = self_file("bo2", "t6mp_ps3f.self", "neither")
        self.start(BO2_ID, files)
        screen = self._screen_after_scan()
        words = screen._detail.text()
        self.assertIn("this fix was written for", words)
        self.assertNotIn("fault in this program", words)
        self.assertTrue(screen._patch.isEnabled())

    def test_the_two_verdicts_are_not_the_same_words(self):
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in ("EBOOT.BIN", "t6_ps3f.self",
                                         "t6mp_ps3f.self")})
        with _NoPatchers():
            fault = self._screen_after_scan()._detail.text()
        files = {name: self_file("bo2", name)
                 for name in ("EBOOT.BIN", "t6_ps3f.self")}
        files["t6mp_ps3f.self"] = self_file("bo2", "t6mp_ps3f.self", "neither")
        self.start(BO2_ID, files)
        mismatch = self._screen_after_scan()._detail.text()
        self.assertTrue(fault)
        self.assertNotEqual(fault, mismatch)

    def test_the_column_does_not_call_an_unchecked_file_unrecognised(self):
        self.assertNotEqual(patcher.STATE_WORDS[flow.NOT_EXAMINED],
                            patcher.STATE_WORDS[flow.UNRECOGNISED])

    def test_it_does_not_ask_for_three_writes_when_one_is_already_done(self):
        files = {"EBOOT.BIN": self_file("bo2", "EBOOT.BIN", "patched"),
                 "t6_ps3f.self": self_file("bo2", "t6_ps3f.self", "stock"),
                 "t6mp_ps3f.self": self_file("bo2", "t6mp_ps3f.self",
                                             "stock")}
        self.start(BO2_ID, files)
        screen = self._screen_after_scan()
        words = screen._detail.text()
        self.assertEqual([item.name for item in screen._scan.chosen],
                         ["t6_ps3f.self", "t6mp_ps3f.self"])
        self.assertNotIn("all three", words.lower())
        self.assertIn("One of the three files that carry the binary has the "
                      "fix already.", words)
        self.assertIn("Writing t6_ps3f.self and t6mp_ps3f.self completes the "
                      "set.", words)
        self.assertIn("re-signed using the content ID", words)
        self.assertIn("Keep the backups", words)

    def test_it_still_says_all_three_when_none_of_them_is_done(self):
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in ("EBOOT.BIN", "t6_ps3f.self",
                                         "t6mp_ps3f.self")})
        screen = self._screen_after_scan()
        words = screen._detail.text()
        self.assertIn("All three files carry the binary and all three have "
                      "to end up fixed", words)
        self.assertIn("Keep the backups", words)

    def test_the_table_shows_every_row_of_a_three_file_title(self):
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in ("EBOOT.BIN", "t6_ps3f.self",
                                         "t6mp_ps3f.self")})
        screen = self._screen_after_scan()
        table = screen._files
        self.assertEqual(table.topLevelItemCount(), 3)
        row_height = table.sizeHintForRow(0)
        self.assertGreater(row_height, 0)
        self.assertGreaterEqual(table.minimumHeight(),
                                table.header().height() + 3 * row_height)
        table.resize(table.width(), table.minimumHeight())
        self.application.processEvents()
        last = table.topLevelItem(table.topLevelItemCount() - 1)
        self.assertLessEqual(table.visualItemRect(last).bottom(),
                             table.viewport().height())


class _ColourfulTheme(Theme if QApplication else object):
    changed = None
    COLOURS = {"accent": "#1b5fd0", "accent_text": "#ffffff",
               "border": "#c6ccd8", "text_dim": "#525a68",
               "surface_alt": "#e4e8f0", "surface": "#ffffff",
               "text": "#12161d", "ok": "#0a6b45", "warn": "#8a4b00",
               "error": "#b3261e", "info": "#0f4fad", "bg": "#eef0f5"}

    def colour(self, token):
        return self.COLOURS[token]

    @property
    def dark(self):
        return False


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class TheApplyButton(ScreenCase):
    def _screen(self):
        connection = ConnectionState("127.0.0.1")
        services = Services(connection, _ColourfulTheme())
        screen = patcher.BlackOpsTwoPatcher(services)
        self.addCleanup(screen.deleteLater)
        return screen

    def test_enabled_it_is_filled_with_the_accent_and_its_own_text_colour(self):
        style = self._screen()._patch.styleSheet()
        self.assertIn(_ColourfulTheme.COLOURS["accent"], style)
        self.assertIn(_ColourfulTheme.COLOURS["accent_text"], style)

    def test_disabled_it_does_not_keep_the_accent_fill(self):
        style = self._screen()._patch.styleSheet()
        disabled = style.split("QPushButton:disabled", 1)[1]
        self.assertIn(_ColourfulTheme.COLOURS["text_dim"], disabled)
        self.assertNotIn(_ColourfulTheme.COLOURS["accent"], disabled)

    def test_no_colour_is_written_into_the_screen_by_hand(self):
        style = self._screen()._patch.styleSheet()
        for value in set(_ColourfulTheme.COLOURS.values()):
            style = style.replace(value, "")
        self.assertNotIn("#", style)


def _patch_result(title_id, changed=(), error="", restored=(), notes=()):
    result = flow.PatchReport(title_id)
    result.changed = list(changed)
    result.restored = list(restored)
    result.notes = list(notes)
    result.error = error
    return result


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class AfterAPatch(ScreenCase):
    BO2_FILES = ("EBOOT.BIN", "t6_ps3f.self", "t6mp_ps3f.self")

    def scanned_screen(self, state="stock"):
        self.start(BO2_ID, {name: self_file("bo2", name, state)
                            for name in self.BO2_FILES})
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(installation("ready", BO2_ID, "bo2")))})
        self.scans = []
        opener = screen._lister

        def counted(host):
            self.scans.append(host)
            return opener(host)

        screen._lister = counted
        screen.on_enter()
        self.settle(services)
        return screen, services

    def states(self, screen):
        return [screen._files.topLevelItem(row).text(3)
                for row in range(screen._files.topLevelItemCount())]

    def finish_patch(self, screen, result):
        screen._writing = True
        screen._on_patched(result)
        screen._finished_writing()

    def patch_the_console(self):
        for name in self.BO2_FILES:
            self.server.files[self.remote(name)] = self_file(
                "bo2", name, "patched")

    def test_a_successful_patch_reads_the_console_back_exactly_once(self):
        screen, services = self.scanned_screen()
        self.assertEqual(self.states(screen), ["needs fixing"] * 3)
        self.assertEqual(len(self.scans), 1)

        self.patch_the_console()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)

        self.assertEqual(len(self.scans), 2)
        self.assertEqual(self.states(screen), ["already fixed"] * 3)
        self.assertFalse(screen._patch.isEnabled())

    def test_the_read_back_does_not_wipe_the_result_the_user_just_earned(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)
        text = screen._detail.text()
        self.assertIn("Changed in %s: EBOOT.BIN, t6_ps3f.self, "
                      "t6mp_ps3f.self" % BO2_ID, text)
        self.assertIn("already fixed", text)

    def test_the_screen_is_held_until_the_read_back_has_finished(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.assertFalse(screen.can_leave())
        self.assertIn("read back", screen.leave_blocked_reason())
        self.settle(services)
        self.assertTrue(screen.can_leave())

    def test_a_read_back_that_fails_does_not_read_as_the_patch_failing(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()

        def gone(host):
            self.scans.append(host)
            raise OSError("the console stopped answering")

        screen._lister = gone
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)

        text = screen._detail.text()
        self.assertIn("Changed in %s: EBOOT.BIN" % BO2_ID, text)
        self.assertIn("could not be read back", text)
        self.assertIn("not the same as the fix having failed", text)
        self.assertNotIn("Nothing has been changed", text)
        self.assertTrue(screen.can_leave())

    def test_an_unreachable_console_after_a_patch_says_which_half_worked(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        screen._lister = lambda host: StubLister(
            open_error=OSError("no route to host"))
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)

        text = screen._detail.text()
        self.assertIn("Changed in %s: EBOOT.BIN" % BO2_ID, text)
        self.assertIn("could not be read back", text)
        self.assertIn("no route to host", text)
        self.assertNotIn("did not answer", screen._panel_heading.text())

    def test_a_failed_patch_is_not_rescanned_over_its_own_error(self):
        screen, services = self.scanned_screen()
        failed = _patch_result(
            BO2_ID, error="The console refused the upload halfway through.",
            restored=["EBOOT.BIN"])
        self.finish_patch(screen, failed)
        self.settle(services)

        self.assertEqual(len(self.scans), 1)
        text = screen._detail.text()
        self.assertIn("refused the upload", text)
        self.assertIn("Put back: EBOOT.BIN", text)
        self.assertNotIn("Changed:", text)
        self.assertTrue(screen.can_leave())

    def test_a_run_that_replaced_nothing_is_not_treated_as_a_patch(self):
        screen, services = self.scanned_screen()
        self.finish_patch(screen, _patch_result(
            BO2_ID, notes=["Nothing was left to do."]))
        self.settle(services)
        self.assertEqual(len(self.scans), 1)
        self.assertEqual(screen.dialogues.count("restart"), 0)

    def test_a_confirmed_patch_says_to_restart_the_console(self):
        screen, services = self.scanned_screen()
        self.assertEqual(screen.dialogues.count("restart"), 0)
        self.patch_the_console()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)
        self.assertEqual(screen.dialogues.count("restart"), 1)
        self.assertNotIn("restart your PlayStation 3",
                         screen._detail.text().lower())

    def test_the_restart_dialogue_comes_after_the_read_back(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.assertEqual(screen.dialogues.count("restart"), 0)
        self.settle(services)
        self.assertEqual(len(self.scans), 2)
        self.assertEqual(screen.dialogues.count("restart"), 1)

    def test_a_failed_patch_does_not_tell_anybody_to_restart_anything(self):
        screen, services = self.scanned_screen()
        self.finish_patch(screen, _patch_result(
            BO2_ID, error="Nothing was uploaded."))
        self.settle(services)
        self.assertEqual(screen.dialogues.count("restart"), 0)

    def test_scanning_again_by_hand_clears_the_last_patch_s_messages(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)
        screen.start_scan()
        self.settle(services)
        self.assertNotIn("Changed:", screen._detail.text())
        self.assertEqual(screen.dialogues.count("restart"), 1)

    def test_neither_panel_appears_before_the_read_back_has_answered(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.assertFalse(screen._success.isVisibleTo(screen))
        self.assertEqual(screen.dialogues.count("restart"), 0)
        self.settle(services)
        self.assertTrue(screen._success.isVisibleTo(screen))
        self.assertEqual(screen.dialogues.count("restart"), 1)

    def test_a_confirmed_patch_shows_the_green_panel_and_says_what_next(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)

        self.assertEqual(self.states(screen), ["already fixed"] * 3)
        self.assertTrue(screen._success.isVisibleTo(screen))
        self.assertEqual(screen.dialogues.count("restart"), 1)
        self.assertFalse(screen._success_icon.pixmap().isNull())
        self.assertIn("Changed in %s: EBOOT.BIN, t6_ps3f.self, "
                      "t6mp_ps3f.self" % BO2_ID,
                      screen._detail.text())

    def test_a_read_back_that_fails_is_not_dressed_up_as_a_success(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        def gone(host):
            raise OSError("the console stopped answering")

        screen._lister = gone
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)

        self.assertFalse(screen._success.isVisibleTo(screen))
        self.assertEqual(screen.dialogues.count("restart"), 0)
        self.assertIn("could not be read back", screen._detail.text())

    def test_an_unreachable_console_gets_neither_panel(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        screen._lister = lambda host: StubLister(
            open_error=OSError("no route to host"))
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)

        self.assertFalse(screen._success.isVisibleTo(screen))
        self.assertEqual(screen.dialogues.count("restart"), 0)
        self.assertIn("could not be read back", screen._detail.text())

    def test_a_file_still_needing_fixing_is_not_a_success(self):
        screen, services = self.scanned_screen()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)

        self.assertEqual(self.states(screen), ["needs fixing"] * 3)
        self.assertFalse(screen._success.isVisibleTo(screen))
        self.assertEqual(screen.dialogues.count("restart"), 0)

    def test_a_file_that_comes_back_unrecognised_is_not_a_success(self):
        screen, services = self.scanned_screen()
        for name in self.BO2_FILES:
            self.server.files[self.remote(name)] = self_file(
                "bo2", name, "neither")
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)

        self.assertEqual(self.states(screen), ["not recognised"] * 3)
        self.assertFalse(screen._success.isVisibleTo(screen))
        self.assertEqual(screen.dialogues.count("restart"), 0)

    def test_a_file_that_was_never_examined_is_not_a_success(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        with _NoPatchers():
            self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
            self.settle(services)

        self.assertEqual(self.states(screen), ["not checked"] * 3)
        self.assertFalse(screen._success.isVisibleTo(screen))
        self.assertEqual(screen.dialogues.count("restart"), 0)

    def test_a_failed_patch_never_reaches_the_success_panel(self):
        screen, services = self.scanned_screen()
        self.finish_patch(screen, _patch_result(
            BO2_ID, error="The console refused the upload halfway through."))
        self.settle(services)
        self.assertFalse(screen._success.isVisibleTo(screen))
        self.assertEqual(screen.dialogues.count("restart"), 0)

    def test_scanning_again_by_hand_takes_the_success_panel_away(self):
        screen, services = self.scanned_screen()
        self.patch_the_console()
        self.finish_patch(screen, _patch_result(BO2_ID, self.BO2_FILES))
        self.settle(services)
        self.assertTrue(screen._success.isVisibleTo(screen))
        screen.start_scan()
        self.settle(services)
        self.assertFalse(screen._success.isVisibleTo(screen))

    def test_the_success_panel_takes_its_green_from_the_theme(self):
        connection = ConnectionState("127.0.0.1")
        services = Services(connection, _ColourfulTheme())
        screen = patcher.BlackOpsTwoPatcher(services)
        self.addCleanup(screen.deleteLater)
        screen._show_success()
        style = (screen._success.styleSheet()
                 + screen._success_heading.styleSheet()
                 + screen._success_body.styleSheet())
        self.assertIn(_ColourfulTheme.COLOURS["ok"], style)
        style = style.replace("QFrame#successpanel", "")
        for value in set(_ColourfulTheme.COLOURS.values()):
            style = style.replace(value, "")
        self.assertNotIn("#", style)
        self.assertFalse(screen._success_icon.pixmap().isNull())


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class TheProgressReadout(ScreenCase):
    def screen(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        return screen

    def test_nothing_is_painted_on_the_bar_itself(self):
        screen = self.screen()
        self.assertFalse(screen._bar.isTextVisible())

    def test_the_size_of_a_transfer_is_readable_beside_the_bar(self):
        screen = self.screen()
        screen._set_busy(True, "Copying EBOOT.BIN")
        screen._on_progress({"stage": "backup", "message": "Copying EBOOT.BIN",
                             "bytes": int(3.1 * 1024 * 1024),
                             "of": int(6.9 * 1024 * 1024)})
        self.assertIn("3.1 MB of 6.9 MB", screen._count.text())
        self.assertTrue(screen._count.isVisibleTo(screen))
        self.assertNotIn("MB", screen._bar.format())
        self.assertEqual(screen._bar.value(), 44)

    def test_the_file_count_is_readable_too(self):
        screen = self.screen()
        screen._set_busy(True, "Building")
        screen._on_progress({"stage": "build", "message": "Building",
                             "done": 2, "total": 3})
        self.assertEqual(screen._count.text(), "2 of 3")
        self.assertTrue(screen._count.isVisibleTo(screen))
        self.assertNotIn("3", screen._bar.format())

    def test_the_readout_goes_away_when_the_work_does(self):
        screen = self.screen()
        screen._set_busy(True, "Copying")
        screen._on_progress({"message": "Copying", "done": 1, "total": 3})
        screen._set_busy(False)
        self.assertEqual(screen._count.text(), "")
        self.assertFalse(screen._count.isVisibleTo(screen))


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class AReleaseNobodyHasConfirmed(ScreenCase):
    TITLE_ID = "BLES01430"
    CONTENT = "EP0002-BLES01430_00-MW3P000000000124"

    def multiplayer(self, klicensee=None):
        record = next(item for item in titles.MW3_BINARIES
                      if item["name"] == "default_mp.self")
        return images.wrap(
            images.info_for(self.CONTENT, "USPRX", "default_mp.self",
                            key_revision="0019",
                            fw_version="0004000000000000"),
            record["klicensee"] if klicensee is None else klicensee,
            images.mw3_image("stock"))

    def screen_for(self, files):
        self.start(self.TITLE_ID, files)
        screen, services = self.build(patcher.ModernWarfareThreePatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(installation("ready", self.TITLE_ID, "mw3")))})
        screen.on_enter()
        self.settle(services)
        return screen

    def states(self, screen):
        return [screen._files.topLevelItem(row).text(3)
                for row in range(screen._files.topLevelItemCount())]

    def test_files_that_open_are_offered_the_fix_with_the_caveat_said(self):
        screen = self.screen_for({"default_mp.self": self.multiplayer()})
        self.assertEqual(self.states(screen)[0], "needs fixing")
        self.assertTrue(screen._patch.isEnabled())
        words = screen._detail.text()
        self.assertIn(self.TITLE_ID, words)
        self.assertIn("nobody has confirmed", words)
        self.assertEqual(self.server.written, {})

    def test_files_that_will_not_open_are_not_blamed_on_the_user(self):
        record = next(item for item in titles.MW3_BINARIES
                      if item["name"] == "default_mp.self")
        screen = self.screen_for(
            {"default_mp.self": self.multiplayer(record["klicensee"][::-1])})
        self.assertEqual(self.states(screen)[0], "cannot be opened")
        self.assertFalse(screen._patch.isEnabled())
        words = screen._detail.text()
        self.assertIn(self.TITLE_ID, words)
        self.assertIn("Nothing is wrong with your console", words)
        self.assertNotIn("not recognised", words)
        self.assertNotIn("fault in this program", words)
        self.assertNotIn("not installed", words)
        self.assertEqual(self.server.written, {})


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class AReleaseNobodyHasTested(ScreenCase):
    def screen_for_untested(self):
        self.start(MW3_ID, {"default_mp.self": self_file("mw3",
                                                         "default_mp.self"),
                            "default.self": self_file("mw3", "default.self")})
        screen, services = self.build(patcher.ModernWarfareThreePatcher)
        found = installation("ready", MW3_ID, "mw3")
        found.untested = True
        found.verified = False
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(found))})
        screen.on_enter()
        self.settle(services)
        return screen

    def test_an_untested_release_reads_as_a_warning_not_a_refusal(self):
        screen = self.screen_for_untested()
        words = screen._verdict_line.text()
        self.assertTrue(screen._verdict_line.isVisibleTo(screen))
        self.assertIn(patcher.VERDICT_UNTESTED, words)
        for forbidden in ("will not start", "nothing will be read",
                          "This is a refusal"):
            self.assertNotIn(forbidden, words)

    def test_the_untested_warning_is_a_clause_rather_than_a_banner(self):
        screen = self.screen_for_untested()
        self.assertFalse(hasattr(screen, "_untested_notice"))
        self.assertFalse(hasattr(patcher, "UNTESTED_BODY"))
        self.assertIn(patcher.VERDICT_UNTESTED, screen._verdict_line.text())
        self.assertTrue(screen._verdict_line.text().startswith(
            patcher.VERDICT_NOT_FIXED.format(name="Modern Warfare 3")))

    def test_the_fix_is_still_offered_on_a_release_nobody_has_tested(self):
        screen = self.screen_for_untested()
        self.assertEqual(screen._files.topLevelItemCount(), 2)
        self.assertTrue(screen._patch.isEnabled())
        self.assertEqual(self.server.written, {})

    def test_the_release_is_called_untested_where_the_screen_names_it(self):
        screen = self.screen_for_untested()
        self.assertIn(MW3_ID, screen._where.text())
        self.assertIn("This release has not been tested.",
                      screen._where.text())

    def test_the_last_box_before_writing_says_the_release_is_untested(self):
        screen = self.screen_for_untested()
        said = []

        def capture(parent, title, text, *rest):
            said.append(text)
            return patcher.QMessageBox.No

        with mock.patch.object(patcher.QMessageBox, "question", capture):
            screen._on_patch()
        self.assertEqual(len(said), 1)
        self.assertIn("This release has not been tested.", said[0])
        self.assertIn("the patch site was found", said[0])
        self.assertEqual(self.server.written, {})

    def test_the_same_point_is_not_made_twice_under_the_table(self):
        screen = self.screen_for_untested()
        self.assertNotIn("nobody has confirmed", screen._detail.text())


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class TypingWhereTheGameIs(ScreenCase):
    FILES = ("default_mp.self", "default.self")

    def screen_with_nothing_found(self, screen_class=None):
        self.start(MW3_ID, {name: self_file("mw3", name)
                            for name in self.FILES})
        screen, services = self.build(
            screen_class or patcher.ModernWarfareThreePatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations":
                                           staticmethod(detector_for())})
        screen.on_enter()
        self.settle(services)
        return screen, services

    def words(self, screen):
        return " ".join([screen._panel_heading.text(),
                         screen._panel_body.text(),
                         screen._panel_reason.text()])

    def answer(self, screen, path):
        screen.ask_for_folder = lambda: path

    def test_a_game_that_was_not_found_offers_to_be_told_where_it_is(self):
        screen, _services = self.screen_with_nothing_found()
        self.assertIn("not installed", screen._panel_heading.text())
        self.assertTrue(screen._folder_button.isVisibleTo(screen))
        self.assertIn("the button below takes the folder it is in",
                      screen._panel_body.text())

    def test_nothing_here_suggests_removing_a_game_to_make_a_scan_work(self):
        screen, _services = self.screen_with_nothing_found()
        words = (self.words(screen) + " " + screen._detail.text()).lower()
        for forbidden in ("delete", "remove", "uninstall"):
            self.assertNotIn(forbidden, words)

    def test_the_folder_the_user_types_is_read_and_called_untested(self):
        screen, services = self.screen_with_nothing_found()
        self.answer(screen, f"/dev_hdd0/game/{MW3_ID}")
        screen._folder_button.click()
        self.settle(services)
        self.assertEqual(screen._files.topLevelItemCount(), len(self.FILES))
        self.assertTrue(screen._patch.isEnabled())
        self.assertIn(patcher.VERDICT_UNTESTED, screen._verdict_line.text())
        self.assertIn("This release has not been tested.",
                      screen._where.text())
        self.assertEqual(self.server.written, {})

    def test_declining_to_type_one_reads_nothing(self):
        screen, services = self.screen_with_nothing_found()
        self.answer(screen, "")
        screen._folder_button.click()
        self.settle(services)
        self.assertIsNone(screen._scan)
        self.assertIn("not installed", screen._panel_heading.text())

    def test_a_path_outside_the_game_folder_is_answered_before_any_read(self):
        screen, services = self.screen_with_nothing_found()
        self.answer(screen, "C:/Games/BLES01428")
        screen._folder_button.click()
        self.settle(services)
        self.assertIsNone(screen._scan)
        self.assertIn("does not look like a folder",
                      screen._panel_heading.text())
        self.assertIn("/dev_hdd0/game", screen._panel_body.text())
        self.assertTrue(screen._folder_button.isVisibleTo(screen))

    def test_a_folder_that_is_not_on_the_console_says_so_and_asks_again(self):
        screen, services = self.screen_with_nothing_found()
        self.answer(screen, "/dev_hdd0/game/BLES09999")
        screen._folder_button.click()
        self.settle(services)
        self.assertIsNone(screen._scan)
        self.assertEqual(screen._panel_token, "warn")
        self.assertIn("not on the console", screen._panel_heading.text())
        self.assertIn("/dev_hdd0/game/BLES09999", screen._panel_body.text())
        self.assertTrue(screen._folder_button.isVisibleTo(screen))
        self.assertEqual(self.server.written, {})

    def test_the_path_may_name_the_folder_or_its_usrdir(self):
        self.assertEqual(patcher._folder_title_id(f"/dev_hdd0/game/{MW3_ID}"),
                         MW3_ID)
        self.assertEqual(
            patcher._folder_title_id(f"/dev_hdd0/game/{MW3_ID}/USRDIR/"),
            MW3_ID)
        self.assertEqual(patcher._folder_title_id("/dev_hdd0/GAME/bles01428"),
                         MW3_ID)
        self.assertEqual(patcher._folder_title_id(MW3_ID), "")
        self.assertEqual(patcher._folder_title_id(""), "")

    def test_all_three_screens_take_a_folder_the_user_types(self):
        for screen_class in (patcher.BlackOpsOnePatcher,
                             patcher.BlackOpsTwoPatcher,
                             patcher.ModernWarfareThreePatcher):
            self.assertIs(screen_class.ask_for_folder,
                          patcher.PatcherScreen.ask_for_folder)
            screen, _services = self.screen_with_nothing_found(screen_class)
            self.assertTrue(screen._folder_button.isVisibleTo(screen))


def backup_on_disk(root, title_id, files, when=None, folder_name=None,
                   manifest=True, title_in_manifest=None):
    when = when or datetime.datetime(2026, 9, 1, 12, 0, 0)
    folder = os.path.join(root, backups.FOLDER_NAME,
                          folder_name or f"{title_id} {when:%Y-%m-%d}")
    os.makedirs(folder, exist_ok=True)
    usrdir = titles.usrdir_for(title_id)
    saved = backups.Backup(folder, title_in_manifest or title_id, usrdir, when)
    for name, body in files.items():
        path = os.path.join(folder, name)
        with open(path, "wb") as handle:
            handle.write(body)
        saved.entries.append({"name": name, "path": path,
                              "remote": f"{usrdir}/{name}",
                              "size": len(body),
                              "sha1": hashlib.sha1(body).hexdigest()})
    if manifest:
        backups.write_manifest(saved)
    return folder


class TheBackupManifest(ConsoleCase):
    def setUp(self):
        self.files = {"default_mp.self": self_file("mw3", "default_mp.self")}
        self.start(MW3_ID, self.files)

    def take_one(self):
        folder = os.path.join(self.workspace(), "backup")
        return backups.make(self.writer(), titles.usrdir_for(MW3_ID),
                            ["default_mp.self"], folder, title_id=MW3_ID)

    def test_taking_a_backup_writes_down_what_it_contains(self):
        saved = self.take_one()
        read = backups.read_manifest(saved.folder)
        self.assertEqual(read.problem, "")
        self.assertEqual(read.title_id, MW3_ID)
        self.assertEqual(read.names, ["default_mp.self"])
        entry = read.entry_for("default_mp.self")
        self.assertEqual(entry["sha1"],
                         hashlib.sha1(self.files["default_mp.self"]).hexdigest())
        self.assertEqual(entry["size"], len(self.files["default_mp.self"]))
        self.assertEqual(entry["remote"],
                         f"{titles.usrdir_for(MW3_ID)}/default_mp.self")
        self.assertIsNotNone(read.taken)

    def test_the_title_it_came_from_is_recorded_even_without_being_told(self):
        folder = os.path.join(self.workspace(), "backup")
        saved = backups.make(self.writer(), titles.usrdir_for(MW3_ID),
                             ["default_mp.self"], folder)
        self.assertEqual(backups.read_manifest(saved.folder).title_id, MW3_ID)

    def test_an_untouched_backup_checks_out(self):
        read = backups.read_manifest(self.take_one().folder)
        results = backups.verify(read)
        self.assertTrue(backups.all_good(results))
        self.assertEqual(results[0]["name"], "default_mp.self")
        self.assertIsNotNone(results[0]["modified"])
        self.assertEqual(results[0]["size"],
                         len(self.files["default_mp.self"]))

    def test_a_file_changed_since_it_was_copied_stops_checking_out(self):
        read = backups.read_manifest(self.take_one().folder)
        path = read.entry_for("default_mp.self")["path"]
        with open(path, "r+b") as handle:
            handle.seek(0x40)
            handle.write(b"\x00\x00\x00\x00")
        results = backups.verify(read)
        self.assertFalse(backups.all_good(results))
        self.assertIn("changed it", results[0]["reason"])

    def test_a_file_that_has_gone_missing_is_said_to_be_missing(self):
        read = backups.read_manifest(self.take_one().folder)
        os.remove(read.entry_for("default_mp.self")["path"])
        results = backups.verify(read)
        self.assertFalse(backups.all_good(results))
        self.assertIn("not in the backup folder", results[0]["reason"])

    def test_a_truncated_file_is_caught_on_its_size_alone(self):
        read = backups.read_manifest(self.take_one().folder)
        path = read.entry_for("default_mp.self")["path"]
        with open(path, "r+b") as handle:
            handle.truncate(16)
        results = backups.verify(read)
        self.assertFalse(backups.all_good(results))
        self.assertIn("bytes", results[0]["reason"])

    def test_a_folder_with_no_record_says_so_rather_than_looking_usable(self):
        folder = self.take_one().folder
        os.remove(backups.manifest_path(folder))
        read = backups.read_manifest(folder)
        self.assertIn("no record", read.problem)
        self.assertEqual(read.entries, [])

    def test_a_record_that_will_not_parse_is_not_read_as_an_empty_backup(self):
        folder = self.take_one().folder
        with open(backups.manifest_path(folder), "w", encoding="utf-8") as out:
            out.write("{not json at all")
        read = backups.read_manifest(folder)
        self.assertTrue(read.problem)
        self.assertEqual(read.entries, [])


class FindingABackup(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ps3tools-test-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.body = b"the original file" * 8

    def make(self, title_id, when, folder_name=None, **extra):
        return backup_on_disk(self.root, title_id, {"EBOOT.BIN": self.body},
                              when=when, folder_name=folder_name, **extra)

    def test_a_desktop_with_no_backup_folder_is_not_an_error(self):
        empty = os.path.join(self.root, "nothing-here")
        self.assertEqual(backups.find(BO2_ID, root=empty), [])
        self.assertFalse(os.path.isdir(backups.root_folder(empty)))

    def test_the_most_recent_comes_first(self):
        self.make(BO2_ID, datetime.datetime(2026, 1, 1, 9, 0),
                  folder_name="BLES01717 2026-01-01")
        self.make(BO2_ID, datetime.datetime(2026, 8, 30, 9, 0),
                  folder_name="BLES01717 2026-08-30")
        self.make(BO2_ID, datetime.datetime(2026, 4, 4, 9, 0),
                  folder_name="BLES01717 2026-04-04")
        found = backups.find(BO2_ID, root=self.root)
        self.assertEqual([item.taken.date().isoformat() for item in found],
                         ["2026-08-30", "2026-04-04", "2026-01-01"])

    def test_only_this_title_is_offered(self):
        self.make(BO2_ID, datetime.datetime(2026, 1, 1, 9, 0))
        self.make(MW3_ID, datetime.datetime(2026, 2, 2, 9, 0))
        found = backups.find(BO2_ID, root=self.root)
        self.assertEqual([item.title_id for item in found], [BO2_ID])

    def test_a_renamed_folder_is_matched_on_what_is_inside_it(self):
        self.make(BO2_ID, datetime.datetime(2026, 1, 1, 9, 0),
                  folder_name="my black ops backup")
        found = backups.find(BO2_ID, root=self.root)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].title_id, BO2_ID)

    def test_a_folder_with_no_record_is_still_listed_and_still_unusable(self):
        self.make(BO2_ID, datetime.datetime(2026, 1, 1, 9, 0), manifest=False)
        found = backups.find(BO2_ID, root=self.root)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0].problem)


class PuttingTheOriginalsBack(ConsoleCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ps3tools-test-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.stock = {"default_mp.self": self_file("mw3", "default_mp.self"),
                      "default.self": self_file("mw3", "default.self")}
        self.patched = dict(self.stock)
        self.patched["default_mp.self"] = self_file("mw3", "default_mp.self",
                                                    "patched")

    def console_and_backup(self, title_id=MW3_ID, saved=None, **extra):
        self.start(title_id, dict(self.patched))
        folder = backup_on_disk(
            self.root, title_id,
            saved if saved is not None
            else {"default_mp.self": self.stock["default_mp.self"]},
            **extra)
        return backups.read_manifest(folder)

    def test_the_originals_go_back_and_are_confirmed_off_the_console(self):
        backup = self.console_and_backup()
        result = flow.restore(self.writer(), backup, MW3_ID)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.restored, ["default_mp.self"])
        self.assertEqual(self.server.files[self.remote("default_mp.self")],
                         self.stock["default_mp.self"])

    def test_it_writes_where_the_console_has_this_game(self):
        backup = self.console_and_backup()
        flow.restore(self.writer(), backup, MW3_ID)
        self.assertIn(self.remote("default_mp.self"), self.server.written)

    def test_a_backup_of_another_game_is_refused_and_says_why(self):
        backup = self.console_and_backup(title_in_manifest=BO2_ID)
        result = flow.restore(self.writer(), backup, MW3_ID)
        self.assertFalse(result.ok)
        self.assertTrue(result.refused)
        self.assertIn(BO2_ID, result.error)
        self.assertIn(MW3_ID, result.error)
        self.assertIn("not that game's files", result.error)
        self.assertEqual(self.server.written, {})

    def test_a_backup_whose_files_have_changed_is_refused(self):
        backup = self.console_and_backup()
        path = backup.entry_for("default_mp.self")["path"]
        with open(path, "r+b") as handle:
            handle.seek(0x40)
            handle.write(b"\xff\xff\xff\xff")
        result = flow.restore(self.writer(), backup, MW3_ID)
        self.assertFalse(result.ok)
        self.assertTrue(result.refused)
        self.assertIn("default_mp.self", result.error)
        self.assertIn("not the original", result.error)
        self.assertEqual(self.server.written, {})

    def test_a_backup_with_no_record_of_itself_is_refused(self):
        backup = self.console_and_backup(manifest=False)
        result = flow.restore(self.writer(), backup, MW3_ID)
        self.assertFalse(result.ok)
        self.assertIn("no record", result.error)
        self.assertEqual(self.server.written, {})

    def test_no_refusal_ever_reaches_the_console(self):
        class Exploding:
            def __getattr__(self, name):
                raise AssertionError(
                    f"a refused restore reached the console: {name}")

        backup = self.console_and_backup(title_in_manifest=BO2_ID)
        result = flow.restore(Exploding(), backup, MW3_ID)
        self.assertTrue(result.refused)
        self.assertEqual(self.server.written, {})

    def test_a_console_that_disappears_partway_says_where_that_leaves_you(self):
        backup = self.console_and_backup(saved=dict(self.stock))
        self.server.fault = lambda verb, argument: (
            "DROP" if verb == "STOR" else None)
        result = flow.restore(self.writer(), backup, MW3_ID)
        self.assertFalse(result.ok)
        self.assertFalse(result.refused)
        self.assertIn("could not be written to the console", result.error)
        self.assertIn("backup has not been touched", result.error)
        self.assertIn("safe", result.error)

    def test_a_file_that_does_not_land_whole_is_caught_on_the_read_back(self):
        backup = self.console_and_backup()
        holder = self

        class Corrupting(FtpWriter):
            def store(self, source, path, on_block=None):
                sent = super().store(source, path, on_block)
                holder.server.files[path] = \
                    holder.server.files[path][:-4]
                return sent

        result = flow.restore(self.writer(cls=Corrupting), backup, MW3_ID)
        self.assertFalse(result.ok)
        self.assertIn("other than what was sent", result.error)
        self.assertEqual(result.restored, [])
        self.assertEqual(result.failed[0][0], "default_mp.self")

    def test_a_console_that_will_not_be_read_back_is_not_called_a_success(self):
        backup = self.console_and_backup()
        self.server.fault = lambda verb, argument: (
            "550 gone" if verb == "RETR" else None)
        result = flow.restore(self.writer(), backup, MW3_ID)
        self.assertFalse(result.ok)
        self.assertIn("could not be read back", result.error)
        self.assertEqual(result.restored, [])

    def test_progress_says_which_file_is_going_back(self):
        backup = self.console_and_backup()
        seen = []
        flow.restore(self.writer(), backup, MW3_ID, progress=seen.append)
        stages = {event["stage"] for event in seen}
        self.assertIn("restore", stages)
        self.assertIn("done", stages)
        self.assertTrue(any("default_mp.self" in event["message"]
                            for event in seen))


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class RestoringFromTheScreen(ScreenCase):
    BO2_FILES = ("EBOOT.BIN", "t6_ps3f.self", "t6mp_ps3f.self")

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ps3tools-test-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.stock = {name: self_file("bo2", name) for name in self.BO2_FILES}

    def scanned_screen(self, state="patched", title_id=BO2_ID,
                       tu_version="1.19"):
        self.start(title_id, {name: self_file("bo2", name, state)
                              for name in self.BO2_FILES})
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(installation("ready", title_id, "bo2",
                                      tu_version=tu_version)))})
        screen._backup_root = self.root
        screen._confirm_restore = lambda *args: True
        screen.on_enter()
        self.settle(services)
        return screen, services

    def settle_twice(self, services):
        for _ in range(3):
            self.settle(services)

    def states(self, screen):
        return [screen._files.topLevelItem(row).text(3)
                for row in range(screen._files.topLevelItemCount())]

    def test_with_no_backup_folder_it_says_there_is_nothing_to_put_back(self):
        screen, services = self.scanned_screen()
        screen._on_restore()
        self.settle(services)
        self.assertIn("no backups on this computer yet", screen._detail.text())
        self.assertIn(backups.FOLDER_NAME, screen._detail.text())
        self.assertEqual(self.server.written, {})

    def test_with_no_backup_of_this_game_it_says_which_game_it_looked_for(self):
        backup_on_disk(self.root, MW3_ID,
                       {"default_mp.self": self_file("mw3",
                                                     "default_mp.self")})
        screen, services = self.scanned_screen()
        screen._on_restore()
        self.settle(services)
        self.assertIn(f"no backup of {BO2_ID}", screen._detail.text())
        self.assertEqual(self.server.written, {})

    def test_one_file_that_does_not_check_out_leaves_the_rest_restorable(self):
        folder = backup_on_disk(self.root, BO2_ID, self.stock)
        with open(os.path.join(folder, "EBOOT.BIN"), "r+b") as handle:
            handle.seek(0x40)
            handle.write(b"\xff\xff\xff\xff")
        screen, services = self.scanned_screen()
        screen._on_restore()
        self.settle(services)
        self.assertIn("EBOOT.BIN", screen._detail.text())
        self.assertIn("not the original", screen._detail.text())
        written = [path.rsplit("/", 1)[-1] for path in self.server.written]
        self.assertNotIn("EBOOT.BIN", written)
        self.assertEqual(sorted(written), ["t6_ps3f.self", "t6mp_ps3f.self"])

    def test_the_button_is_dead_when_there_is_nothing_to_put_back(self):
        screen, _services = self.scanned_screen()
        self.assertFalse(screen._restore.isEnabled())
        self.assertIn("no backup", screen._restore.toolTip())

    def test_the_button_is_live_once_there_is_a_backup_of_this_game(self):
        backup_on_disk(self.root, BO2_ID, self.stock)
        screen, _services = self.scanned_screen()
        self.assertTrue(screen._restore.isEnabled())
        self.assertEqual(screen._restore.toolTip(), "")

    def test_a_backup_of_another_game_is_refused_on_screen(self):
        backup_on_disk(self.root, BO2_ID, self.stock,
                       title_in_manifest=MW3_ID)
        screen, services = self.scanned_screen()
        screen._on_restore()
        self.settle(services)
        self.assertIn("not that game's files", screen._detail.text())
        self.assertEqual(self.server.written, {})

    def test_a_refused_restore_never_asks_the_user_to_confirm_anything(self):
        backup_on_disk(self.root, BO2_ID, self.stock,
                       title_in_manifest=MW3_ID)
        screen, services = self.scanned_screen()
        asked = []
        screen._confirm_restore = lambda *args: asked.append(args) or True
        screen._on_restore()
        self.settle(services)
        self.assertEqual(asked, [])

    def test_what_is_in_the_backup_is_shown_before_anything_is_sent(self):
        backup_on_disk(self.root, BO2_ID, self.stock)
        screen, services = self.scanned_screen()
        shown = []

        def refuse(chosen, checks):
            shown.append((chosen, screen._backup_contents(checks)))
            return False

        screen._confirm_restore = refuse
        screen._on_restore()
        self.settle(services)
        chosen, text = shown[0]
        for name in self.BO2_FILES:
            self.assertIn(name, text)
        self.assertEqual(text.count("checked and unchanged"), 3)
        self.assertIn("2026", text)
        self.assertRegex(text, r"\d+(\.\d+)? (B|KB|MB|GB)")
        self.assertEqual(chosen.title_id, BO2_ID)
        self.assertEqual(self.server.written, {})
        self.assertEqual(screen.dialogues.count("restart"), 0)

    def test_putting_them_back_reads_the_console_and_says_to_restart_it(self):
        backup_on_disk(self.root, BO2_ID, self.stock)
        screen, services = self.scanned_screen()
        self.assertEqual(self.states(screen), ["already fixed"] * 3)

        screen._on_restore()
        self.settle_twice(services)

        for name in self.BO2_FILES:
            self.assertEqual(self.server.files[self.remote(name)],
                             self.stock[name])
        self.assertEqual(self.states(screen), ["needs fixing"] * 3)
        self.assertIn("Put back", screen._detail.text())
        self.assertEqual(screen.dialogues.count("restart"), 1)
        self.assertIn("apply the fix again", screen._detail.text())
        self.assertTrue(screen._patch.isEnabled())

    def test_the_success_panel_is_not_shown_for_a_restore(self):
        backup_on_disk(self.root, BO2_ID, self.stock)
        screen, services = self.scanned_screen()
        screen._on_restore()
        self.settle_twice(services)
        self.assertTrue(screen._success.isHidden())

    def test_the_newest_backup_is_the_one_offered(self):
        backup_on_disk(self.root, BO2_ID, self.stock,
                       when=datetime.datetime(2026, 1, 1, 9, 0),
                       folder_name="BLES01717 2026-01-01")
        backup_on_disk(self.root, BO2_ID, self.stock,
                       when=datetime.datetime(2026, 9, 1, 9, 0),
                       folder_name="BLES01717 2026-09-01")
        screen, _services = self.scanned_screen()
        offered = screen._backups(BO2_ID)
        self.assertEqual(offered[0].taken.date(), datetime.date(2026, 9, 1))
        self.assertEqual(len(offered), 2)

    def test_the_screen_cannot_be_left_while_files_are_going_back(self):
        screen, _services = self.scanned_screen()
        screen._writing = True
        self.assertFalse(screen.can_leave())

    def test_the_restore_only_ever_goes_through_the_write_client_seam(self):
        backup_on_disk(self.root, BO2_ID, self.stock)
        screen, services = self.scanned_screen()

        def refuse(host):
            raise AssertionError("the real write client was used")

        screen._writer = refuse
        screen._on_restore()
        self.settle_twice(services)
        self.assertIn("the real write client was used", screen._detail.text())
        self.assertIn("backup folder has not been changed",
                      screen._detail.text())
        self.assertEqual(self.server.written, {})
        self.assertEqual(screen.dialogues.count("restart"), 0)

    def test_a_console_that_goes_away_mid_restore_says_to_try_again(self):
        backup_on_disk(self.root, BO2_ID, self.stock)
        screen, services = self.scanned_screen()
        self.server.fault = lambda verb, argument: (
            "DROP" if verb == "STOR" else None)
        screen._on_restore()
        self.settle_twice(services)
        self.assertIn("could not be written to the console",
                      screen._detail.text())
        self.assertIn("safe", screen._detail.text())
        self.assertEqual(screen.dialogues.count("restart"), 0)


class TheVerifiedUpdateCheck(unittest.TestCase):
    def test_the_verified_version_is_not_read_off_the_manifest(self):
        self.assertEqual(titles.verified_update_for(BO2_ID), "1.19")
        self.assertEqual(titles.verified_update_for(MW3_ID), "1.24")
        for key in ("bo2", "mw3"):
            self.assertIn("verified_update", titles.TITLES[key])

    def test_the_installed_version_matching_is_the_ordinary_case(self):
        found = flow.update_check(BO2_ID, "1.19")
        self.assertEqual(found.verdict, flow.UPDATE_MATCHES)
        self.assertFalse(found.blocks)

    def test_the_console_spelling_and_a_person_s_are_the_same_version(self):
        self.assertEqual(flow.update_check(BO2_ID, "01.19").verdict,
                         flow.UPDATE_MATCHES)

    def test_another_version_blocks_and_keeps_both_numbers(self):
        found = flow.update_check(BO2_ID, "1.09")
        self.assertEqual(found.verdict, flow.UPDATE_DIFFERS)
        self.assertTrue(found.blocks)
        self.assertEqual((found.installed, found.verified), ("1.09", "1.19"))

    def test_a_version_that_could_not_be_read_is_its_own_answer(self):
        found = flow.update_check(BO2_ID, None)
        self.assertEqual(found.verdict, flow.UPDATE_UNREADABLE)
        self.assertIsNone(found.installed)
        self.assertEqual(found.verified, "1.19")
        self.assertFalse(found.blocks)

    def test_an_unverified_release_has_nothing_to_compare_against(self):
        unverified = "NPEB01204"
        self.assertTrue(titles.is_recognised(unverified))
        self.assertFalse(titles.is_verified(unverified))
        self.assertIsNone(titles.verified_update_for(unverified))
        found = flow.update_check(unverified, "1.09")
        self.assertEqual(found.verdict, flow.UPDATE_NOT_ESTABLISHED)
        self.assertFalse(found.blocks)
        self.assertIsNone(found.verified)

    def test_a_title_that_is_not_ours_at_all_claims_nothing(self):
        found = flow.update_check("BLES99999", "1.00")
        self.assertEqual(found.verdict, flow.UPDATE_NOT_ESTABLISHED)
        self.assertFalse(found.blocks)


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class TheUpdateGateOnScreen(ScreenCase):
    BO2_FILES = ("EBOOT.BIN", "t6_ps3f.self", "t6mp_ps3f.self")

    def scanned_screen(self, tu_version, title_id=BO2_ID):
        content = f"EP0002-{title_id}_00-CODBLOPS2PATCH09"
        self.start(title_id, {name: self_file("bo2", name,
                                              content_id=content)
                              for name in self.BO2_FILES})
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        self.detector = detector_for(installation("ready", title_id, "bo2",
                                                  tu_version=tu_version))
        patcher.detect = type("stub", (), {
            "find_installations": staticmethod(
                lambda lister: self.detector(lister))})
        screen.on_enter()
        self.settle(services)
        return screen, services

    def words(self, screen):
        return " ".join([screen._update_heading.text(),
                         screen._update_body.text(), screen._detail.text()])

    def test_the_verified_version_is_offered_the_fix_as_before(self):
        screen, _services = self.scanned_screen("1.19")
        self.assertTrue(screen._patch.isEnabled())
        self.assertTrue(screen._update.isHidden())

    def test_another_version_does_not_get_the_fix_offered(self):
        screen, _services = self.scanned_screen("1.09")
        self.assertFalse(screen._patch.isEnabled())
        self.assertFalse(screen._update.isHidden())
        said = self.words(screen)
        self.assertIn("1.19", said)
        self.assertIn("1.09", said)
        self.assertIn("stops starting", said)
        self.assertIn("Nothing is wrong with your console", said)

    def test_pressing_apply_on_the_wrong_version_writes_nothing(self):
        screen, services = self.scanned_screen("1.09")
        screen._on_patch()
        self.settle(services)
        self.assertEqual(self.server.written, {})

    def test_the_way_out_is_the_game_updates_card_on_this_title(self):
        screen, _services = self.scanned_screen("1.09")
        asked = []
        screen.request_tool.connect(lambda key, title: asked.append((key,
                                                                     title)))
        screen._updates_button.click()
        self.assertEqual(asked, [("updates", "bo2")])

    def test_with_nothing_listening_the_button_still_goes_somewhere(self):
        screen, _services = self.scanned_screen("1.09")
        home = []
        screen.request_home.connect(lambda: home.append(True))
        screen._updates_button.click()
        self.assertEqual(home, [True])

    def test_updating_and_scanning_again_offers_the_fix(self):
        screen, services = self.scanned_screen("1.09")
        self.assertFalse(screen._patch.isEnabled())
        self.detector = detector_for(installation("ready", BO2_ID, "bo2",
                                                  tu_version="1.19"))
        screen.start_scan()
        self.settle(services)
        self.assertTrue(screen._patch.isEnabled())
        self.assertTrue(screen._update.isHidden())

    def test_a_version_that_could_not_be_read_is_not_called_the_wrong_one(self):
        screen, _services = self.scanned_screen(None)
        said = self.words(screen)
        self.assertFalse(screen._update.isHidden())
        self.assertIn("could not tell which version", said)
        self.assertNotIn("has update None", said)
        self.assertNotIn("is not the version the fix was checked on", said)
        self.assertTrue(screen._patch.isEnabled())

    def test_an_unverified_release_is_never_told_its_update_is_out_of_date(self):
        screen, _services = self.scanned_screen("1.09", title_id="NPEB01204")
        self.assertTrue(screen._update.isHidden())
        said = self.words(screen)
        self.assertNotIn("stops starting", screen._update_body.text())
        self.assertIn("nobody has confirmed", said)
        self.assertTrue(screen._patch.isEnabled())

    def test_no_colour_is_written_into_the_update_panel_by_hand(self):
        screen, _services = self.scanned_screen("1.09")
        sheet = screen._update.styleSheet() + screen._update_heading.styleSheet()
        self.assertNotIn("#f", sheet.lower().replace("#808080", ""))


class SigningForTheFirmwareThatIsThere(unittest.TestCase):
    def signer(self, kind):
        from ps3tools.patching.signer import Signer
        return Signer(firmware_kind=kind)

    def test_a_hen_console_is_re_signed_against_the_3_55_keyset(self):
        from ps3tools.patching import signer as signer_module
        self.assertEqual(self.signer("hen").key_revision, 0x000A)
        self.assertEqual(signer_module.HEN_KEY_REVISION, 0x000A)

    def test_custom_firmware_keeps_the_revision_the_file_carries(self):
        self.assertIsNone(self.signer("cfw").key_revision)

    def test_stock_firmware_keeps_the_revision_the_file_carries(self):
        self.assertIsNone(self.signer("ofw").key_revision)

    def test_nothing_is_fake_signed_for_the_firmware_it_is_going_to(self):
        for kind in ("hen", "cfw", "ofw", ""):
            with self.subTest(firmware=kind):
                self.assertFalse(hasattr(self.signer(kind), "fake_signs"))

    def test_a_console_that_did_not_say_keeps_what_has_shipped(self):
        for unknown in ("", None, "   "):
            with self.subTest(firmware=unknown):
                self.assertIsNone(self.signer(unknown).key_revision)

    def test_the_firmware_is_read_off_the_console_and_never_asked(self):
        from ps3tools.screens import patcher as patcher_module
        screen = patcher_module.PatcherScreen
        self.assertTrue(hasattr(screen, "firmware_kind"))
        self.assertTrue(hasattr(screen, "_read_firmware"))
        self.assertEqual(patcher_module.FIRMWARE_PAGE, "/cpursx.ps3")

    def test_an_unknown_firmware_is_never_taken_for_custom_firmware(self):
        from ps3tools.screens import patcher as patcher_module
        screen = patcher_module.PatcherScreen
        for name in ("effective_firmware", "firmware_is_settled",
                     "firmware_words", "set_firmware_choice"):
            self.assertTrue(hasattr(screen, name), name)

    def test_the_signer_is_given_nothing_it_was_not_told(self):
        self.assertIsNone(self.signer("").key_revision)


class FirmwareTheConsoleDidNotName(ScreenCase):
    firmware = ("", "4.90 HFW")

    def screen(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        screen.firmware_kind()
        return screen

    def test_apply_asks_which_it_is_rather_than_staying_disabled(self):
        screen = self.screen()
        self.assertFalse(screen.firmware_is_settled())
        self.assertTrue(hasattr(screen, "ask_firmware"))

    def test_nothing_is_chosen_for_the_user(self):
        screen = self.screen()
        self.assertEqual(screen.effective_firmware(), "")

    def test_answering_hen_settles_it(self):
        screen = self.screen()
        screen.set_firmware_choice("hen")
        self.assertEqual(screen.effective_firmware(), "hen")
        self.assertTrue(screen.firmware_is_settled())
        self.assertEqual(screen._scetool().key_revision, 0x000A)

    def test_answering_custom_firmware_settles_it(self):
        screen = self.screen()
        screen.set_firmware_choice("cfw")
        self.assertIsNone(screen._scetool().key_revision)

    def test_the_line_the_console_gave_is_shown(self):
        screen = self.screen()
        self.assertIn("4.90 HFW", screen.firmware_words())

    def test_anything_else_is_not_an_answer(self):
        screen = self.screen()
        for rubbish in ("ofw", "maybe", "", None):
            with self.subTest(answer=rubbish):
                screen.set_firmware_choice(rubbish)
                self.assertFalse(screen.firmware_is_settled())

    def test_a_different_console_is_asked_again(self):
        screen = self.screen()
        screen.set_firmware_choice("hen")
        self.assertEqual(screen.effective_firmware(), "hen")
        screen._firmware_host = "192.168.0.9"
        screen.connection.host
        screen.firmware_kind()
        self.assertEqual(screen.effective_firmware(), "")


class FirmwareTheConsoleNamed(ScreenCase):
    firmware = ("hen", "4.93 CEX PS3HEN 3.5.0")

    def test_a_hen_console_is_settled_without_asking(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        self.assertEqual(screen.effective_firmware(), "hen")
        self.assertTrue(screen.firmware_is_settled())
        self.assertEqual(screen._scetool().key_revision, 0x000A)

    def test_the_firmware_is_shown_as_read(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        words = screen.firmware_words()
        self.assertIn("4.93 CEX PS3HEN 3.5.0", words)
        self.assertIn("HEN", words)


class ApplyBecomesAvailableWhenTheBoxIsTicked(ScreenCase):
    def ready_screen(self):
        screen, _services = self.build(patcher.BlackOpsOnePatcher)
        screen._scan = _ScanStub()
        screen._update_state = None
        screen._writing = False
        return screen

    def test_ticking_the_box_enables_apply(self):
        screen = self.ready_screen()
        self.assertFalse(screen.patch_allowed())
        screen._confirm.setChecked(True)
        self.assertTrue(screen.patch_allowed())
        self.assertTrue(screen._patch.isEnabled())

    def test_unticking_it_disables_apply_again(self):
        screen = self.ready_screen()
        screen._confirm.setChecked(True)
        screen._confirm.setChecked(False)
        self.assertFalse(screen.patch_allowed())
        self.assertFalse(screen._patch.isEnabled())

    def test_an_unknown_firmware_no_longer_disables_the_button(self):
        screen = self.ready_screen()
        screen._firmware_host = screen.connection.host
        screen._firmware_kind = ""
        screen._firmware_choice = ""
        screen._confirm.setChecked(True)
        self.assertFalse(screen.firmware_is_settled())
        self.assertTrue(screen.patch_allowed())

    def test_the_three_screens_share_the_firmware_question(self):
        for screen_class in (patcher.BlackOpsOnePatcher,
                             patcher.BlackOpsTwoPatcher,
                             patcher.ModernWarfareThreePatcher):
            with self.subTest(screen=screen_class.__name__):
                self.assertIs(screen_class.ask_firmware,
                              patcher.PatcherScreen.ask_firmware)


class _ScanStub:
    can_patch = True
    chosen = ()
    untested = False


ALL_THREE = (patcher.BlackOpsOnePatcher, patcher.BlackOpsTwoPatcher,
             patcher.ModernWarfareThreePatcher)

BO2_SET = ("EBOOT.BIN", "t6_ps3f.self", "t6mp_ps3f.self")


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class TheDialogueBeforeAnythingHappens(ScreenCase):
    def recording_screen(self, screen_class=None):
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in BO2_SET})
        screen, services = self.build(
            screen_class or patcher.BlackOpsTwoPatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(installation("ready", BO2_ID, "bo2")))})
        done = []
        screen.ask_before_starting = lambda: done.append("dialogue")
        opener = screen._lister

        def counted(host):
            done.append("scan")
            return opener(host)

        def read(_host):
            done.append("read the console")
            return ""

        screen._lister = counted
        screen._read_running_page = read
        return screen, services, done

    def test_the_dialogue_comes_before_the_scan_and_before_any_read(self):
        screen, services, done = self.recording_screen()
        screen.on_enter()
        self.settle(services)
        self.assertEqual(done[0], "dialogue")
        self.assertIn("scan", done)
        self.assertIn("read the console", done)

    def test_nothing_at_all_has_happened_when_the_dialogue_is_put_up(self):
        screen, services, done = self.recording_screen()
        seen = {}

        def answer():
            seen["done"] = list(done)
            seen["task"] = screen._task
            seen["rows"] = screen._files.topLevelItemCount()
            seen["scan"] = screen._scan
            done.append("dialogue")

        screen.ask_before_starting = answer
        screen.on_enter()
        self.settle(services)
        self.assertEqual(seen["done"], [])
        self.assertIsNone(seen["task"])
        self.assertIsNone(seen["scan"])
        self.assertEqual(seen["rows"], 0)

    def test_the_dialogue_says_the_game_must_not_have_been_run(self):
        self.assertEqual(patcher.BEFORE_NOTICE, (
            "Before you start, make sure the game has not been run since the "
            "console was last switched on. If you have played it, restart "
            "your PlayStation 3 and leave it sitting on the XMB."))

    def test_every_screen_asks_it_from_the_same_one_implementation(self):
        for screen_class in ALL_THREE:
            with self.subTest(screen=screen_class.__name__):
                self.assertIs(screen_class.ask_before_starting,
                              patcher.PatcherScreen.ask_before_starting)
                self.assertIs(screen_class._notice_dialogue,
                              patcher.PatcherScreen._notice_dialogue)

    def test_the_screen_behind_a_dialogue_is_blurred_and_comes_back(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        seen = []

        def peek(_box):
            effect = screen.graphicsEffect()
            seen.append((type(effect).__name__,
                         effect.blurRadius() if effect else 0))
            return 1

        with mock.patch.object(patcher.QDialog, "exec", peek):
            patcher.PatcherScreen.ask_before_starting(screen)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], "QGraphicsBlurEffect")
        self.assertGreater(seen[0][1], 0)
        self.assertIsNone(screen.graphicsEffect())


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class TheDialogueWhenTheFilesHaveMoved(ScreenCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ps3tools-test-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def scanned_screen(self, state="stock"):
        self.start(BO2_ID, {name: self_file("bo2", name, state)
                            for name in BO2_SET})
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(installation("ready", BO2_ID, "bo2",
                                      tu_version="1.19")))})
        screen._backup_root = self.root
        screen._confirm_restore = lambda *args: True
        screen.on_enter()
        self.settle(services)
        return screen, services

    def test_it_says_to_restart_the_console_and_nothing_else(self):
        self.assertEqual(
            patcher.RESTART_NOTICE,
            "Now fully restart your PlayStation 3 before running the game.")

    def test_a_patch_that_is_confirmed_shows_it_exactly_once(self):
        screen, services = self.scanned_screen()
        for name in BO2_SET:
            self.server.files[self.remote(name)] = self_file(
                "bo2", name, "patched")
        screen._writing = True
        screen._on_patched(_patch_result(BO2_ID, BO2_SET))
        screen._finished_writing()
        self.settle(services)
        self.assertEqual(screen.dialogues.count("restart"), 1)

    def test_a_restore_that_is_confirmed_shows_the_same_one_dialogue(self):
        stock = {name: self_file("bo2", name) for name in BO2_SET}
        backup_on_disk(self.root, BO2_ID, stock)
        screen, services = self.scanned_screen(state="patched")
        screen._on_restore()
        for _ in range(3):
            self.settle(services)
        self.assertEqual(screen.dialogues.count("restart"), 1)

    def test_the_framed_panels_it_replaced_are_gone_from_the_screen(self):
        screen, _services = self.scanned_screen()
        self.assertFalse(hasattr(screen, "_restart"))
        self.assertFalse(hasattr(screen, "_restart_text"))
        self.assertFalse(hasattr(patcher, "RESTART_AFTER_RESTORE"))
        self.assertFalse(hasattr(patcher.PatcherScreen,
                                 "_show_restart_notice"))

    def test_every_screen_says_it_from_the_same_one_implementation(self):
        for screen_class in ALL_THREE:
            with self.subTest(screen=screen_class.__name__):
                self.assertIs(screen_class.say_restart_needed,
                              patcher.PatcherScreen.say_restart_needed)

    def test_both_dialogues_are_built_by_one_method_with_one_shape(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        shown = []
        screen._notice_dialogue = lambda *args: shown.append(args)
        patcher.PatcherScreen.ask_before_starting(screen)
        patcher.PatcherScreen.say_restart_needed(screen)
        self.assertEqual([args[1] for args in shown],
                         [patcher.BEFORE_NOTICE, patcher.RESTART_NOTICE])


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class WhatIsLeftAboveTheFileTable(ScreenCase):
    SHAPE = ("_heading", "_verdict_line", "_symptom", "_more", "_where",
             "_success", "_running_notice", "_update", "_panel", "_files")

    def test_the_expander_is_closed_when_the_screen_opens(self):
        for screen_class in ALL_THREE:
            with self.subTest(screen=screen_class.__name__):
                screen, _services = self.build(screen_class)
                self.assertFalse(screen._more.is_open())
                self.assertEqual(screen._more.summary(),
                                 "More about this fix")

    def test_the_expander_holds_the_explanation_that_was_on_the_screen(self):
        for key, screen_class in (("bo1", patcher.BlackOpsOnePatcher),
                                  ("bo2", patcher.BlackOpsTwoPatcher),
                                  ("mw3",
                                   patcher.ModernWarfareThreePatcher)):
            with self.subTest(screen=screen_class.__name__):
                screen, _services = self.build(screen_class)
                self.assertIn(titles.TITLES[key]["symptom"],
                              screen._more.text())

    def test_one_line_above_it_says_what_the_fix_does(self):
        for screen_class in ALL_THREE:
            with self.subTest(screen=screen_class.__name__):
                screen, _services = self.build(screen_class)
                self.assertEqual(screen._symptom.text(), screen_class.blurb)
                self.assertNotIn(". ", screen._symptom.text())

    def test_the_warning_that_changes_what_somebody_does_stays_in_view(self):
        screen, _services = self.build(patcher.BlackOpsOnePatcher)
        self.assertEqual(len(screen._notices), 1)
        _frame, words, loud, _token = screen._notices[0]
        self.assertEqual(words.text(), patcher.CAUTION)
        self.assertEqual(loud.text(), patcher.CAUTION_ACTION)

    def test_the_note_that_changes_nothing_moved_into_the_expander(self):
        screen, _services = self.build(patcher.BlackOpsOnePatcher)
        framed = " ".join(words.text() + " " + loud.text()
                          for _frame, words, loud, _token in screen._notices)
        self.assertNotIn("map packs", framed)
        self.assertIn("map packs", screen._more.text())
        self.assertIn("matchmaking", screen._more.text())

    def test_the_other_two_screens_have_nothing_framed_above_the_table(self):
        screen, _services = self.build(patcher.ModernWarfareThreePatcher)
        self.assertEqual(screen._notices, [])

    def test_black_ops_two_warns_about_mods_in_the_eboot(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        self.assertEqual(len(screen._notices), 1)
        _frame, words, loud, _token = screen._notices[0]
        self.assertIn("stock EBOOT.BIN", words.text())
        self.assertIn("refuse", loud.text())

    def test_the_three_screens_are_laid_out_in_the_same_order(self):
        for screen_class in ALL_THREE:
            with self.subTest(screen=screen_class.__name__):
                screen, _services = self.build(screen_class)
                layout = screen.layout()
                places = [layout.indexOf(getattr(screen, name))
                          for name in self.SHAPE]
                self.assertNotIn(-1, places)
                self.assertEqual(places, sorted(places))

    def test_one_implementation_of_all_of_it_and_never_three(self):
        shared = ("ask_before_starting", "say_restart_needed",
                  "_notice_dialogue", "more_about_this_fix", "verdict_words",
                  "_show_verdict", "running_this_game", "_read_running_page",
                  "patch_allowed")
        for screen_class in ALL_THREE:
            for name in shared:
                with self.subTest(screen=screen_class.__name__, seam=name):
                    self.assertIs(getattr(screen_class, name),
                                  getattr(patcher.PatcherScreen, name))


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class TheVerdictUnderTheGamesName(ScreenCase):
    def scanned(self, states):
        self.start(BO2_ID, {name: self_file("bo2", name, states[name])
                            for name in BO2_SET})
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(installation("ready", BO2_ID, "bo2")))})
        screen.on_enter()
        self.settle(services)
        return screen

    def every_file(self, state):
        return {name: state for name in BO2_SET}

    def test_a_game_that_is_already_fixed_says_there_is_nothing_to_do(self):
        screen = self.scanned(self.every_file("patched"))
        self.assertTrue(screen._verdict_line.isVisibleTo(screen))
        self.assertEqual(
            screen._verdict_line.text(),
            "Black Ops II on this console is already fixed. Nothing to do.")
        self.assertEqual(screen._verdict_token, "ok")

    def test_a_game_that_has_not_been_fixed_says_so(self):
        screen = self.scanned(self.every_file("stock"))
        self.assertEqual(screen._verdict_line.text(),
                         "Black Ops II on this console has not been fixed "
                         "yet.")
        self.assertEqual(screen._verdict_token, "warn")

    def test_a_half_finished_set_says_some_and_some(self):
        states = self.every_file("stock")
        states["EBOOT.BIN"] = "patched"
        screen = self.scanned(states)
        self.assertEqual(
            screen._verdict_line.text(),
            "Some of Black Ops II's files are fixed and some are not.")

    def test_it_sits_above_the_notices_and_above_the_table(self):
        screen = self.scanned(self.every_file("stock"))
        layout = screen.layout()
        self.assertLess(layout.indexOf(screen._heading),
                        layout.indexOf(screen._verdict_line))
        for below in (screen._symptom, screen._more, screen._files,
                      screen._panel, screen._update):
            self.assertLess(layout.indexOf(screen._verdict_line),
                            layout.indexOf(below))

    def test_it_is_larger_and_bolder_than_the_line_under_it(self):
        screen = self.scanned(self.every_file("stock"))
        self.assertTrue(screen._verdict_line.font().bold())
        self.assertGreater(screen._verdict_line.font().pointSize(),
                           screen._symptom.font().pointSize())

    def test_nothing_is_claimed_before_the_console_has_been_read(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        self.assertFalse(screen._verdict_line.isVisibleTo(screen))
        self.assertEqual(screen._verdict_line.text(), "")

    def test_files_that_are_not_what_the_fix_expects_read_on_that_line(self):
        screen = self.scanned(self.every_file("neither"))
        self.assertEqual(screen._verdict_line.text(),
                         "Black Ops II on this console has files that are "
                         "not what the fix expects.")
        self.assertEqual(screen._verdict_token, "error")

    def test_one_strange_file_among_stock_ones_is_said_on_that_line_too(self):
        states = self.every_file("stock")
        states["EBOOT.BIN"] = "neither"
        screen = self.scanned(states)
        self.assertEqual(
            screen._verdict_line.text(),
            "Black Ops II on this console has not been fixed yet. Some of "
            "its files are not what the fix expects.")

    def test_an_untested_release_is_a_clause_and_never_a_banner(self):
        states = self.every_file("stock")
        self.start(BO2_ID, {name: self_file("bo2", name, states[name])
                            for name in BO2_SET})
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        found = installation("ready", BO2_ID, "bo2")
        found.untested = True
        found.verified = False
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(found))})
        screen.on_enter()
        self.settle(services)
        self.assertTrue(screen._verdict_line.text().endswith(
            patcher.VERDICT_UNTESTED))
        self.assertFalse(hasattr(screen, "_untested_notice"))

    def test_every_screen_answers_it_from_the_same_one_implementation(self):
        for screen_class in ALL_THREE:
            with self.subTest(screen=screen_class.__name__):
                self.assertIs(screen_class.verdict_words,
                              patcher.PatcherScreen.verdict_words)


@unittest.skipIf(QApplication is None, "PySide6 is not available")
class RefusingToPatchAGameTheConsoleHasLoaded(ScreenCase):
    def scanned(self, running):
        self.running_page = (
            f"https://a0.ww.np.dl.playstation.net/tpl/np/{running}/"
            f"{running}-ver.xml\n/dev_hdd0/game/{running}/USRDIR\n"
            f"pid=01060200") if running else ""
        self.start(BO2_ID, {name: self_file("bo2", name)
                            for name in BO2_SET})
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        self.addCleanup(setattr, patcher, "detect", patcher.detect)
        patcher.detect = type("stub", (), {"find_installations": staticmethod(
            detector_for(installation("ready", BO2_ID, "bo2")))})
        screen.on_enter()
        self.settle(services)
        return screen, services

    def test_this_screens_own_game_running_stops_the_fix_being_applied(self):
        screen, _services = self.scanned(BO2_ID)
        self.assertFalse(screen._patch.isEnabled())
        self.assertFalse(screen.patch_allowed())
        self.assertTrue(screen._running_notice.isVisibleTo(screen))

    def test_it_says_which_release_and_what_to_do_about_it(self):
        screen, _services = self.scanned(BO2_ID)
        words = screen._running_text.text()
        self.assertIn(BO2_ID, words)
        self.assertIn("Black Ops II is running on the console now", words)
        self.assertIn("Quit the game", words)
        self.assertIn("restart your PlayStation 3", words)
        self.assertIn("press Scan again", words)

    def test_pressing_apply_anyway_sends_nothing_and_asks_nothing(self):
        screen, services = self.scanned(BO2_ID)
        asked = []

        def capture(*args, **kwargs):
            asked.append(args)
            return patcher.QMessageBox.No

        with mock.patch.object(patcher.QMessageBox, "question", capture):
            screen._on_patch()
        self.settle(services)
        self.assertEqual(asked, [])
        self.assertEqual(self.server.written, {})

    def test_another_game_running_is_not_a_reason_to_refuse(self):
        screen, _services = self.scanned(MW3_ID)
        self.assertTrue(screen._patch.isEnabled())
        self.assertTrue(screen.patch_allowed())
        self.assertFalse(screen._running_notice.isVisibleTo(screen))

    def test_a_title_this_tool_has_never_heard_of_is_not_a_reason_either(self):
        screen, _services = self.scanned("BLES99999")
        self.assertTrue(screen._patch.isEnabled())
        self.assertFalse(screen._running_notice.isVisibleTo(screen))

    def test_a_console_sitting_on_the_xmb_is_left_alone(self):
        screen, _services = self.scanned("")
        self.assertTrue(screen._patch.isEnabled())
        self.assertFalse(screen._running_notice.isVisibleTo(screen))
        self.assertEqual(screen.running_this_game(), "")

    def test_the_answer_is_read_again_on_every_scan(self):
        screen, services = self.scanned(BO2_ID)
        self.assertFalse(screen._patch.isEnabled())
        screen._read_running_page = lambda _host: ""
        screen._rescan.click()
        self.settle(services)
        self.assertTrue(screen._patch.isEnabled())
        self.assertFalse(screen._running_notice.isVisibleTo(screen))

    def test_a_console_that_will_not_say_is_never_turned_into_a_refusal(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)

        def silent(_host):
            raise OSError("the console stopped answering")

        with mock.patch.object(patcher, "read_page", silent):
            self.assertEqual(
                patcher.PatcherScreen._read_running_page(screen, "127.0.0.1"),
                "")

    def test_a_console_that_is_not_running_a_game_reads_as_the_xmb(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        with mock.patch.object(patcher, "read_page", lambda _host: ""):
            self.assertEqual(
                patcher.PatcherScreen._read_running_page(screen, "127.0.0.1"),
                "")
        page = f"/dev_hdd0/game/{BO2_ID}/USRDIR pid=01060200"
        with mock.patch.object(patcher, "read_page", lambda _host: page):
            self.assertEqual(
                patcher.PatcherScreen._read_running_page(screen, "127.0.0.1"),
                page)

    def test_the_read_goes_through_one_seam_and_nothing_else(self):
        screen, _services = self.build(patcher.BlackOpsTwoPatcher)
        self.assertTrue(hasattr(patcher.PatcherScreen, "_read_running_page"))
        screen._read_running_page = lambda host: "/game/bles-01717/USRDIR"
        self.assertEqual(screen.running_this_game(), BO2_ID)


class TheKeyRevisionIsCheckedAgainstWhatWasAskedFor(unittest.TestCase):
    class Item:
        def __init__(self, revision="0010"):
            self.info = {"key_revision": revision}

    def expected_for(self, kind):
        from ps3tools.patching.flow import _intended_key_revision
        from ps3tools.patching.signer import Signer
        return _intended_key_revision(Signer(firmware_kind=kind), self.Item())

    def test_a_hen_console_expects_the_3_55_revision(self):
        self.assertEqual(self.expected_for("hen"), "000A")

    def test_custom_firmware_expects_the_file_s_own(self):
        self.assertEqual(self.expected_for("cfw"), "0010")

    def test_a_console_that_did_not_say_expects_the_file_s_own(self):
        for unknown in ("", "ofw"):
            with self.subTest(firmware=unknown):
                self.assertEqual(self.expected_for(unknown), "0010")

    def test_the_revision_is_no_longer_compared_against_the_original(self):
        from ps3tools.patching.flow import CARRIED_FIELDS
        self.assertNotIn("key_revision", CARRIED_FIELDS)

    def test_the_fields_that_must_survive_are_still_checked(self):
        from ps3tools.patching.flow import CARRIED_FIELDS
        for name in ("self_type", "app_type", "licence_type", "content_id",
                     "cid_fn_hash"):
            self.assertIn(name, CARRIED_FIELDS)

    def test_a_revision_that_is_neither_is_still_a_fault(self):
        from ps3tools.patching.flow import _intended_key_revision
        from ps3tools.patching.signer import Signer
        wanted = _intended_key_revision(Signer(firmware_kind="hen"),
                                        self.Item())
        self.assertNotEqual(wanted, "0019")
        self.assertEqual(wanted, "000A")


class SpottingTheGameTheConsoleHasOpen(ScreenCase):
    PAGE = ("https://a0.ww.np.dl.playstation.net/tpl/np/BLES01031/"
            "BLES01031-ver.xml\n"
            "/dev_hdd0/game/BLES01031/USRDIR\n"
            "/dev_hdd0/game/BLES01031/ICON0.PNG\n"
            "pid=01060200")

    def screen_showing(self, page, screen_class=None):
        screen, _services = self.build(
            screen_class or patcher.BlackOpsOnePatcher)
        screen._read_running_page = lambda _host: page
        return screen

    def test_the_game_is_spotted_by_its_title_id(self):
        screen = self.screen_showing(self.PAGE)
        self.assertEqual(screen.running_this_game(), "BLES01031")

    def test_the_pid_does_not_matter(self):
        for pid in ("01050200", "01060200"):
            with self.subTest(pid=pid):
                page = self.PAGE.replace("01060200", pid)
                self.assertEqual(
                    self.screen_showing(page).running_this_game(),
                    "BLES01031")

    def test_another_game_is_not_this_screen_s_business(self):
        for screen_class in (patcher.BlackOpsTwoPatcher,
                             patcher.ModernWarfareThreePatcher):
            with self.subTest(screen=screen_class.__name__):
                screen = self.screen_showing(self.PAGE, screen_class)
                self.assertEqual(screen.running_this_game(), "")

    def test_a_console_on_the_xmb_is_not_running_anything(self):
        screen = self.screen_showing("webMAN MOD 1.47.42\nCPU 48 C")
        self.assertEqual(screen.running_this_game(), "")

    def test_a_page_that_could_not_be_read_is_not_a_refusal(self):
        screen = self.screen_showing("")
        self.assertEqual(screen.running_this_game(), "")

    def test_another_release_of_the_same_game_still_counts(self):
        page = self.PAGE.replace("BLES01031", "BLES01032")
        self.assertEqual(self.screen_showing(page).running_this_game(),
                         "BLES01032")

    def test_all_three_screens_share_the_one_implementation(self):
        for screen_class in (patcher.BlackOpsTwoPatcher,
                             patcher.ModernWarfareThreePatcher):
            self.assertIs(screen_class.running_this_game,
                          patcher.PatcherScreen.running_this_game)
            self.assertIs(screen_class._read_running_page,
                          patcher.PatcherScreen._read_running_page)


class TheScanStopsWhenTheGameIsLoaded(ScreenCase):
    PAGE = ("/dev_hdd0/game/{title_id}/USRDIR\n"
            "/dev_hdd0/game/{title_id}/ICON0.PNG\npid=01060200")

    def opened(self, running):
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        screen._read_running_page = lambda _host: (
            self.PAGE.format(title_id=running) if running else "")
        self.asked = []
        original = screen._lister

        def counted(host):
            self.asked.append(host)
            return original(host)

        screen._lister = counted
        return screen, services

    def test_nothing_is_read_off_the_console(self):
        screen, services = self.opened(BO2_ID)
        screen.start_scan()
        self.settle(services)
        self.assertEqual(self.asked, [])

    def test_no_scan_task_is_started_at_all(self):
        screen, services = self.opened(BO2_ID)
        self.assertIsNone(screen.start_scan())
        self.settle(services)

    def test_the_table_is_left_empty(self):
        screen, services = self.opened(BO2_ID)
        screen.start_scan()
        self.settle(services)
        self.assertEqual(screen._files.topLevelItemCount(), 0)

    def test_the_screen_is_not_left_looking_busy(self):
        screen, services = self.opened(BO2_ID)
        screen.start_scan()
        self.settle(services)
        self.assertFalse(screen._patch.isEnabled())

    def test_scan_again_is_the_way_back(self):
        screen, services = self.opened(BO2_ID)
        screen.start_scan()
        self.settle(services)
        self.assertTrue(screen._rescan.isEnabled())

    def test_a_console_with_nothing_loaded_scans_as_before(self):
        screen, services = self.opened("")
        screen.start_scan()
        self.settle(services)
        self.assertTrue(self.asked, "the scan should have read the console")


class TheRunningCheckIsAskedAfreshEveryScan(ScreenCase):
    def test_only_the_page_that_says_what_is_open_is_read(self):
        from ps3tools.shell.consolestats import RUNNING_PATHS
        self.assertEqual(RUNNING_PATHS, ("/cpursx.ps3",))
        self.assertNotIn("/", RUNNING_PATHS)

    def test_the_figures_still_read_both_pages(self):
        from ps3tools.shell.consolestats import PATHS
        self.assertIn("/", PATHS)
        self.assertIn("/cpursx.ps3", PATHS)

    def test_nothing_is_remembered_between_scans(self):
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        answers = [f"/dev_hdd0/game/{BO2_ID}/USRDIR pid=01060200", ""]
        screen._read_running_page = lambda _host: answers.pop(0)
        self.assertEqual(screen.running_this_game(), BO2_ID)
        self.assertEqual(screen.running_this_game(), "")

    def test_every_scan_asks_the_console_again(self):
        screen, services = self.build(patcher.BlackOpsTwoPatcher)
        asked = []
        screen._read_running_page = lambda host: asked.append(host) or ""
        for _ in range(3):
            screen.running_this_game()
        self.assertEqual(len(asked), 3)
