import ftplib
import os
import shutil
import tempfile
import time
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys                                                      # noqa: E402

from support import fixture_path                                # noqa: E402

_GENERATORS = fixture_path("transfer")
if _GENERATORS not in sys.path:
    sys.path.insert(0, _GENERATORS)

import make_transfer                                            # noqa: E402
from mock_webman import MockWebmanFtp                           # noqa: E402

from PySide6.QtCore import Qt                                   # noqa: E402
from PySide6.QtWidgets import QApplication                      # noqa: E402

from ps3diag import parsers                                     # noqa: E402
from ps3diag import transport as real_transport                 # noqa: E402
from ps3tools import transfer                                   # noqa: E402
from ps3tools.patching import ftpwrite as real_ftpwrite         # noqa: E402
from ps3tools.patching.ftpwrite import FtpWriter                # noqa: E402
from ps3tools.screens import transfer as transfer_screen        # noqa: E402
from ps3tools.shell.screen import (ConnectionState, Services,   # noqa: E402
                                   THEME_TOKENS, Theme)

APP = QApplication.instance() or QApplication([])

COLOURS = {token: "#%06x" % (0x010203 + index * 0x111111)
           for index, token in enumerate(THEME_TOKENS)}

PS3_DIR = "/dev_hdd0/PS3ISO"
PS2_DIR = "/dev_hdd0/PS2ISO"


class StubTheme(Theme):
    def colour(self, token):
        return COLOURS[token]

    @property
    def dark(self):
        return False


class NetworkAttempted(BaseException):
    pass


class ExplodingClient:
    def __init__(self, *args, **kwargs):
        raise NetworkAttempted(
            "a real network client was constructed; nothing in this suite may "
            "reach anything but the loopback mock")


def listing_text(entries):
    lines = ["drwxrwxrwx   1 root  root             0 Jan  1 00:00 .",
             "drwxrwxrwx   1 root  root             0 Jan  1 00:00 .."]
    for entry in entries:
        name, size = entry[0], entry[1]
        directory = len(entry) > 2 and entry[2]
        kind = "d" if directory else "-"
        lines.append(f"{kind}rw-rw-rw-   1 root  root  {size:>12} "
                     f"Jan  1 00:00 {name}")
    return "\n".join(lines)


class FakeLister:
    def __init__(self, listings=None):
        self.listings = dict(listings or {})
        self.asked = []

    def list_dir(self, path):
        self.asked.append(path)
        key = path if path in self.listings else path.rstrip("/")
        if key not in self.listings:
            raise ftplib.error_perm("550 no such directory")
        return listing_text(self.listings[key])

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class WriterBackedLister(FakeLister):
    def __init__(self, writer, folders=(PS3_DIR, PS2_DIR)):
        FakeLister.__init__(self)
        self.writer = writer
        self.folders = tuple(folders)

    def list_dir(self, path):
        self.asked.append(path)
        if path not in self.folders:
            raise ftplib.error_perm("550 no such directory")
        return listing_text(
            [(os.path.basename(name), len(body))
             for name, body in sorted(self.writer.files.items())
             if os.path.dirname(name) == path])


class ConsoleGone(Exception):
    pass


class UnreachableLister(FakeLister):
    def __enter__(self):
        raise ConsoleGone("the console stopped answering")


class FakeWriter:
    def __init__(self, files=None, folders=(PS3_DIR, PS2_DIR), chunk=4096,
                 fail_after=None, refuse_listing=(), refuse_mkd=False):
        self.files = dict(files or {})
        self.folders = set(folders)
        self.chunk = chunk
        self.fail_after = fail_after
        self.refuse_listing = set(refuse_listing)
        self.refuse_mkd = refuse_mkd
        self.made = []
        self.listed = []
        self.stores = []
        self.closed = False

    def list_dir(self, path):
        self.listed.append(path)
        if path in self.refuse_listing or path not in self.folders:
            raise ftplib.error_perm("550 no such directory")
        entries = [(os.path.basename(name), len(body))
                   for name, body in sorted(self.files.items())
                   if os.path.dirname(name) == path]
        return listing_text(entries)

    def size(self, path):
        body = self.files.get(path)
        return len(body) if body is not None else None

    def make_dir(self, path):
        self.made.append(path)
        if self.refuse_mkd:
            raise ftplib.error_perm("550 refused")
        self.folders.add(path)
        return path

    def store_resumable(self, source, path, on_block=None,
                        should_continue=None, resume_from=None,
                        blocksize=None):
        with open(source, "rb") as handle:
            data = handle.read()
        existing = self.files.get(path, b"")
        offset = len(existing) if resume_from is None else resume_from
        if offset < 0 or offset > len(data):
            offset = 0
        body = bytearray(existing[:offset])
        position = offset
        sent = 0
        complete = True
        while position < len(data):
            if should_continue is not None and not should_continue():
                complete = False
                break
            if self.fail_after is not None and sent >= self.fail_after:
                self.files[path] = bytes(body)
                raise ConsoleGone("the console stopped answering")
            block = data[position:position + self.chunk]
            body += block
            position += len(block)
            sent += len(block)
            if on_block:
                on_block(position, len(data))
        self.files[path] = bytes(body)
        self.stores.append((path, offset, sent, complete))
        return {"bytes": len(body), "sent": sent, "offset": offset,
                "complete": complete}

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class ImageCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="ps3-transfer-test-")
        self.addCleanup(lambda: shutil.rmtree(self.folder,
                                              ignore_errors=True))

    def ps3(self, name="game.iso", pad_to=256 * 1024):
        return make_transfer.ps3(self.folder, name, pad_to=pad_to)

    def ps2(self, name="ps2.iso", pad_to=200 * 1024):
        return make_transfer.ps2(self.folder, name, pad_to=pad_to)

    @staticmethod
    def size(path):
        return os.path.getsize(path)


class NamingTheFile(unittest.TestCase):
    def test_the_ampersand_that_broke_the_real_transfer_is_removed(self):
        name = transfer.remote_name(make_transfer.AWKWARD_NAME)
        self.assertNotIn("&", name)

    def test_commas_and_brackets_go_too(self):
        name = transfer.remote_name(make_transfer.AWKWARD_NAME)
        for character in (",", "[", "]", "(", ")", "'"):
            self.assertNotIn(character, name, name)

    def test_the_bracketed_parts_are_dropped_whole(self):
        name = transfer.remote_name("Gran Turismo 5 [BCES00569] (Europe).iso")
        self.assertEqual(name, "Gran Turismo 5.iso")

    def test_a_long_name_is_shortened_at_a_word(self):
        long_name = ("The Elder Scrolls Four Oblivion Game of the Year "
                     "Edition Special Extended.iso")
        name = transfer.remote_name(long_name)
        self.assertLessEqual(len(name), transfer.MAX_STEM + len(".iso"))
        self.assertFalse(name.startswith(" "))
        self.assertTrue(long_name.startswith(os.path.splitext(name)[0]))

    def test_the_extension_survives_and_is_lower_case(self):
        self.assertTrue(transfer.remote_name("GAME.ISO").endswith(".iso"))

    def test_accents_are_folded_rather_than_dropped(self):
        self.assertEqual(transfer.remote_name("Pokémon Rumble.iso"),
                         "Pokemon Rumble.iso")

    def test_a_name_made_only_of_punctuation_falls_back_to_the_title_id(self):
        name = transfer.remote_name("[BCES00569].iso", title_id="BCES00569")
        self.assertEqual(name, "BCES00569.iso")

    def test_two_files_that_shorten_the_same_do_not_collide(self):
        items = [transfer.QueueItem(filename=name, platform=transfer.PS3,
                                    name=transfer.remote_name(name))
                 for name in make_transfer.COLLIDING_NAMES]
        transfer.assign_names(items)
        self.assertNotEqual(items[0].name, items[1].name)
        self.assertEqual(items[0].name, "Metal Gear Solid 4.iso")
        self.assertEqual(items[1].name, "Metal Gear Solid 4 2.iso")

    def test_a_name_already_on_the_console_is_stepped_around(self):
        item = transfer.QueueItem(filename="Game.iso", platform=transfer.PS3,
                                  name="Game.iso")
        transfer.assign_names([item], existing=["game.iso"])
        self.assertEqual(item.name, "Game 2.iso")


class ReadingTheImage(ImageCase):
    def test_a_ps3_image_is_identified_from_its_param_sfo(self):
        item = transfer.inspect(self.ps3())
        self.assertEqual(item.platform, transfer.PS3)
        self.assertEqual(item.title_id, "BLES01428")
        self.assertEqual(item.destination, PS3_DIR)

    def test_a_ps2_image_is_identified_from_its_system_cnf(self):
        item = transfer.inspect(self.ps2())
        self.assertEqual(item.platform, transfer.PS2)
        self.assertEqual(item.title_id, "SLUS21782")
        self.assertEqual(item.destination, PS2_DIR)

    def test_the_filename_is_never_believed(self):
        path = make_transfer.ps2(self.folder, make_transfer.LYING_NAME)
        item = transfer.inspect(path)
        self.assertEqual(item.platform, transfer.PS2)
        self.assertEqual(item.destination, PS2_DIR)

    def test_a_udf_only_image_is_identified_too(self):
        path = make_transfer.ps3_udf(self.folder)
        self.assertEqual(transfer.inspect(path).platform, transfer.PS3)

    def test_something_that_is_not_an_image_is_reported_not_guessed(self):
        item = transfer.inspect(make_transfer.not_an_image(self.folder))
        self.assertFalse(item.identified)
        self.assertTrue(item.reason)
        self.assertEqual(item.destination, "")

    def test_a_truncated_image_says_where_it_stopped(self):
        item = transfer.inspect(make_transfer.truncated(self.folder))
        self.assertFalse(item.identified)
        self.assertIn("image", item.reason.lower())

    def test_a_file_that_is_not_there_is_not_a_crash(self):
        item = transfer.inspect(os.path.join(self.folder, "gone.iso"))
        self.assertFalse(item.identified)
        self.assertTrue(item.reason)

    def test_the_root_marker_places_a_ps3_disc_with_an_unreadable_sfo(self):
        path = self.ps3()
        with mock.patch.object(transfer.isoid, "identify",
                               return_value=transfer.isoid.IsoIdentity(
                                   reason="PARAM.SFO carries no TITLE_ID")):
            with mock.patch.object(transfer, "_has_root_file",
                                   return_value=True):
                platform, identity = transfer.identify_image(path)
        self.assertEqual(platform, transfer.PS3)
        self.assertIn("could not be read", identity.reason)


class TheQueue(ImageCase):
    def test_the_queue_says_what_each_one_is_and_where_it_is_going(self):
        items = transfer.build_queue([self.ps3("A Game [BLES01428].iso"),
                                      self.ps2("Another & One.iso")])
        self.assertEqual(items[0].destination, PS3_DIR)
        self.assertEqual(items[1].destination, PS2_DIR)
        self.assertEqual(items[0].name, "A Game.iso")
        self.assertEqual(items[1].name, "Another One.iso")
        self.assertIn("PlayStation 3", items[0].describes_as)
        self.assertIn("PlayStation 2", items[1].describes_as)

    def test_the_size_and_total_are_real_numbers(self):
        items = transfer.build_queue([self.ps3(pad_to=300 * 1024)])
        self.assertEqual(items[0].size, 300 * 1024)
        self.assertEqual(transfer.total_bytes(items), 300 * 1024)

    def test_something_unidentified_is_listed_separately(self):
        items = transfer.build_queue(
            [self.ps3(), make_transfer.not_an_image(self.folder)])
        self.assertEqual(len(transfer.unidentified(items)), 1)
        self.assertEqual(len(transfer.sendable(items)), 1)


class WhatIsAlreadyThere(ImageCase):
    def test_the_game_folders_are_listed_read_only(self):
        lister = FakeLister({PS3_DIR: [("Old Game.iso", 1024)],
                             PS2_DIR: [("Ico.iso", 512)]})
        files, listings, _installed = transfer.console_games(lister)
        self.assertEqual([item.name for item in files],
                         ["Ico.iso", "Old Game.iso"])
        self.assertEqual(listings[PS3_DIR], {"old game.iso": 1024})
        self.assertNotIn("/dev_hdd0/PSPISO", listings)

    def test_a_queued_file_already_there_is_marked_and_left_unticked(self):
        path = self.ps3("A Game.iso", pad_to=8192)
        items = transfer.build_queue([path])
        transfer.match_console(items,
                               {PS3_DIR: {"a game.iso": self.size(path)}})
        self.assertEqual(items[0].present, "same")
        self.assertFalse(items[0].wanted)
        self.assertIn("Already on the console", items[0].plan_text)

    def test_the_match_is_made_on_the_name_it_will_have_not_the_local_one(self):
        path = self.ps3("A Game & Friends [BLES01428].iso", pad_to=8192)
        items = transfer.build_queue([path])
        transfer.match_console(
            items, {PS3_DIR: {"a game friends.iso": self.size(path)}})
        self.assertEqual(items[0].present, "same")

    def test_a_shorter_file_of_that_name_is_a_partial_not_a_collision(self):
        items = transfer.build_queue([self.ps3("A Game.iso", pad_to=8192)])
        transfer.match_console(items, {PS3_DIR: {"a game.iso": 4096}})
        self.assertEqual(items[0].present, "shorter")
        self.assertTrue(items[0].wanted)
        self.assertIn("carry on", items[0].plan_text)

    def test_a_longer_file_of_that_name_is_a_collision_not_a_partial(self):
        items = transfer.build_queue([self.ps3("A Game.iso", pad_to=8192)])
        transfer.match_console(items, {PS3_DIR: {"a game.iso": 900000}})
        self.assertEqual(items[0].present, "different")
        self.assertIn("different file", items[0].plan_text)

    def test_an_unticked_file_is_not_counted_in_the_estimate(self):
        items = transfer.build_queue([self.ps3(pad_to=8192)])
        items[0].wanted = False
        self.assertEqual(transfer.bytes_to_send(items), 0)
        self.assertEqual(transfer.chosen(items), [])


class TheTickTheUserTookOut(ImageCase):
    def queued(self, name="A Game.iso"):
        return transfer.build_queue([self.ps3(name, pad_to=8192)])

    def test_a_row_the_user_unticked_stays_unticked_when_asked_again(self):
        items = self.queued()
        items[0].wanted = False
        items[0].ticked = False
        transfer.match_console(items, {PS3_DIR: {}})
        self.assertFalse(items[0].wanted)
        transfer.match_console(items, {PS3_DIR: {}})
        self.assertFalse(items[0].wanted)

    def test_a_duplicate_found_for_the_first_time_still_unticks_itself(self):
        path = self.ps3("A Game.iso", pad_to=8192)
        items = transfer.build_queue([path])
        transfer.match_console(items,
                               {PS3_DIR: {"a game.iso": self.size(path)}})
        self.assertEqual(items[0].present, "same")
        self.assertFalse(items[0].wanted)

    def test_a_row_nobody_has_touched_is_still_ticked_by_the_scan(self):
        items = self.queued()
        transfer.match_console(items, {PS3_DIR: {}})
        self.assertTrue(items[0].wanted)

    def test_a_part_copied_row_the_user_unticked_is_left_alone(self):
        items = self.queued()
        items[0].wanted = False
        items[0].ticked = False
        transfer.match_console(items, {PS3_DIR: {"a game.iso": 4096}})
        self.assertEqual(items[0].present, "shorter")
        self.assertFalse(items[0].wanted)

    def test_a_run_unticking_what_it_copied_is_not_a_user_decision(self):
        items = self.queued()
        items[0].status = transfer.DONE
        transfer.settle_after_run(items)
        self.assertFalse(items[0].wanted)
        self.assertIsNot(items[0].ticked, False)


class AGameAlreadyInstalledOnTheConsole(ImageCase):
    INSTALLED = "BLES01428"

    def queued(self, name="A Game.iso"):
        return transfer.build_queue([self.ps3(name, pad_to=8192)])

    def test_the_title_id_is_matched_against_what_is_installed(self):
        items = self.queued()
        self.assertEqual(items[0].title_id, self.INSTALLED)
        transfer.match_console(items, {}, [self.INSTALLED])
        self.assertTrue(items[0].installed)

    def test_it_arrives_unticked_so_hours_cannot_start_by_accident(self):
        items = self.queued()
        transfer.match_console(items, {}, [self.INSTALLED])
        self.assertFalse(items[0].wanted)
        self.assertIn("already installed on this console", items[0].plan_text)
        self.assertIn(self.INSTALLED, items[0].plan_text)

    def test_ticking_one_survives_the_console_being_read_again(self):
        items = self.queued()
        transfer.match_console(items, {}, [self.INSTALLED])
        items[0].ticked = True
        transfer.match_console(items, {}, [self.INSTALLED])
        self.assertTrue(items[0].wanted)

    def test_the_same_image_already_in_the_folder_is_still_a_duplicate(self):
        path = self.ps3("A Game.iso", pad_to=8192)
        items = transfer.build_queue([path])
        transfer.match_console(items,
                               {PS3_DIR: {"a game.iso": self.size(path)}},
                               [self.INSTALLED])
        self.assertEqual(items[0].present, "same")
        self.assertFalse(items[0].wanted)
        self.assertIn("Already on the console", items[0].plan_text)

    def test_a_duplicate_image_is_not_also_reported_as_installed(self):
        path = self.ps3("A Game.iso", pad_to=8192)
        items = transfer.build_queue([path])
        transfer.match_console(items,
                               {PS3_DIR: {"a game.iso": self.size(path)}},
                               [self.INSTALLED])
        self.assertEqual(transfer.installed_on_console(items), [])

    def test_the_notes_name_only_the_ones_the_user_ticked(self):
        items = self.queued()
        transfer.match_console(items, {}, [self.INSTALLED])
        self.assertEqual(transfer.console_notes(transfer.chosen(items)), [])
        items[0].ticked = True
        transfer.match_console(items, {}, [self.INSTALLED])
        said = "\n".join(transfer.console_notes(transfer.chosen(items)))
        self.assertIn("already installed on this console", said)
        self.assertIn(self.INSTALLED, said)
        self.assertIn("will be copied", said)

    def test_a_game_that_is_not_installed_says_nothing(self):
        items = self.queued()
        transfer.match_console(items, {}, ["BLES99999"])
        self.assertFalse(items[0].installed)
        self.assertEqual(transfer.console_notes(items), [])
        self.assertEqual(items[0].plan_text, "It will be copied")

    def test_a_console_that_could_not_be_asked_claims_nothing(self):
        items = self.queued()
        transfer.match_console(items, {})
        self.assertFalse(items[0].installed)

    def test_the_estimate_offers_the_total_with_and_without_them(self):
        here = transfer.QueueItem(platform=transfer.PS3, wanted=True,
                                  installed=True, title_id=self.INSTALLED,
                                  name="A Game.iso", size=100 * 1024 ** 3)
        rest = transfer.QueueItem(platform=transfer.PS3, wanted=True,
                                  name="B Game.iso", size=20 * 1024 ** 3)
        text = transfer.time_estimate([here, rest])
        self.assertIn("120.0 GB", text)
        self.assertIn("20.0 GB", text)
        self.assertIn("already has installed", text)
        self.assertIn("Without it", text)
        self.assertTrue(here.wanted)

    def test_a_queue_with_none_installed_is_costed_in_one_figure(self):
        items = [transfer.QueueItem(platform=transfer.PS3, wanted=True,
                                    size=20 * 1024 ** 3)]
        text = transfer.time_estimate(items)
        self.assertEqual(transfer.without_installed_estimate(items), "")
        self.assertNotIn("Without", text)


class RecognisingWhatIsAlreadyThere(ImageCase):
    def item(self, size=8192, name="A Game.iso", **kwargs):
        return transfer.QueueItem(path="x", filename=name, size=size,
                                  platform=transfer.PS3, name=name, **kwargs)

    def test_a_finished_transfer_leaves_the_queue_saying_it_is_there_now(self):
        item = self.item(status=transfer.DONE, wanted=True)
        transfer.settle_after_run([item])
        self.assertEqual(item.present, "same")
        self.assertEqual(item.present_bytes, item.size)
        self.assertFalse(item.wanted)
        self.assertIn("on the console", item.plan_text)

    def test_a_stopped_transfer_leaves_it_marked_as_part_copied(self):
        item = self.item(status=transfer.PARTIAL, resume_from=3000)
        transfer.settle_after_run([item])
        self.assertEqual(item.present, "shorter")
        self.assertEqual(item.present_bytes, 3000)

    def test_a_tick_survives_the_console_being_read_again(self):
        item = self.item(present="same", wanted=True, overwrite=True)
        transfer.match_console([item], {PS3_DIR: {"a game.iso": 8192}})
        self.assertTrue(item.wanted)
        self.assertTrue(item.overwrite)
        self.assertIn("copied over again", item.plan_text)

    def test_permission_to_copy_over_the_top_does_not_outlive_its_file(self):
        item = self.item(present="same", wanted=True, overwrite=True)
        transfer.match_console([item], {PS3_DIR: {}})
        self.assertFalse(item.overwrite)
        transfer.plan([item], {PS3_DIR: {"a game.iso": 8192}})
        self.assertEqual(item.status, transfer.ALREADY)

    def test_the_same_name_at_a_different_size_is_still_offered(self):
        part = self.item()
        transfer.match_console([part], {PS3_DIR: {"a game.iso": 3000}})
        self.assertTrue(part.wanted)
        self.assertIn("Part copied already", part.plan_text)
        other = self.item()
        transfer.match_console([other], {PS3_DIR: {"a game.iso": 90000}})
        self.assertTrue(other.wanted)
        self.assertIn("different file", other.plan_text)

    def test_the_notes_name_every_file_the_console_already_has(self):
        same = self.item(name="Same.iso", present="same", wanted=False)
        part = self.item(name="Part.iso", present="shorter", wanted=True)
        other = self.item(name="Other.iso", present="different", wanted=True)
        again = self.item(name="Again.iso", present="same", wanted=True,
                          overwrite=True)
        notes = "\n".join(transfer.console_notes([same, part, other, again]))
        self.assertIn(transfer.ALREADY_LEAD, notes)
        self.assertIn("Same.iso", notes)
        self.assertIn("Part.iso", notes)
        self.assertIn("Other.iso", notes)
        self.assertIn(transfer.OVERWRITE_LEAD, notes)
        self.assertIn("Again.iso", notes)

    def test_a_queue_the_console_has_nothing_of_is_given_no_notes(self):
        self.assertEqual(transfer.console_notes([self.item()]), [])

    def test_a_row_ticked_again_after_the_run_stops_saying_copied(self):
        item = self.item(status=transfer.DONE, present="same", wanted=True,
                         overwrite=True)
        self.assertIn("copied over again", item.plan_text)


class FreeSpace(unittest.TestCase):
    def test_a_queue_that_does_not_fit_is_refused_before_anything_starts(self):
        with self.assertRaises(transfer.NotEnoughSpace) as caught:
            transfer.check_space(4 * 1024 ** 3, 40 * 1024 ** 3)
        self.assertIn("not enough room", str(caught.exception))
        self.assertIn("Nothing has been copied", str(caught.exception))

    def test_a_margin_is_left_rather_than_filling_it_to_the_last_byte(self):
        needed = 10 * 1024 ** 3
        self.assertRaises(transfer.NotEnoughSpace, transfer.check_space,
                          needed + 1, needed)
        self.assertIsNone(transfer.check_space(
            needed + transfer.SPACE_MARGIN, needed))

    def test_a_console_that_did_not_say_is_not_treated_as_having_no_room(self):
        self.assertIsNone(transfer.check_space(None, 40 * 1024 ** 3))

    def test_the_figure_comes_from_the_storage_collector(self):
        devices = parsers.parse_storage("dev_hdd0: 120.5GB free of 465.7GB")
        self.assertIsInstance(transfer.free_for(devices), int)

    def test_the_devices_offered_are_the_ones_that_can_hold_a_game(self):
        devices = [{"device": "dev_hdd0"}, {"device": "dev_usb000"},
                   {"device": "dev_flash"}]
        names = transfer.storage_devices(devices)
        self.assertIn("dev_hdd0", names)
        self.assertIn("dev_usb000", names)
        self.assertNotIn("dev_flash", names)


class HonestAboutTheTime(ImageCase):
    def test_hours_are_said_as_hours(self):
        self.assertEqual(transfer.format_duration(3600), "about 1 hour")
        self.assertEqual(transfer.format_duration(45), "less than a minute")
        self.assertEqual(transfer.format_duration(600), "about 10 minutes")

    def test_a_thirteen_hour_job_says_so_before_it_starts(self):
        items = [transfer.QueueItem(platform=transfer.PS3, wanted=True,
                                    size=180 * 1024 ** 3)]
        text = transfer.time_estimate(items)
        self.assertIn("hour", text)
        self.assertIn("180.0 GB", text)

    def test_the_wording_does_not_promise_to_make_it_faster(self):
        self.assertIn("cannot make it faster", transfer.HONEST_SPEED)
        for tip in transfer.TIPS:
            self.assertNotIn("much faster", tip)
        self.assertTrue(any("network cable" in tip for tip in transfer.TIPS))
        self.assertTrue(any("SSD" in tip for tip in transfer.TIPS))


class Planning(ImageCase):
    def item(self, size=8192, name="A Game.iso", **kwargs):
        return transfer.QueueItem(path="x", filename=name, size=size,
                                  platform=transfer.PS3, name=name, **kwargs)

    def test_the_same_size_under_the_same_name_is_not_sent_again(self):
        item = self.item(wanted=False)
        transfer.plan([item], {PS3_DIR: {"a game.iso": 8192}})
        self.assertEqual(item.status, transfer.ALREADY)

    def test_a_file_never_checked_against_the_console_is_not_copied_over(self):
        item = self.item(wanted=True)
        transfer.plan([item], {PS3_DIR: {"a game.iso": 8192}})
        self.assertEqual(item.status, transfer.ALREADY)

    def test_a_ticked_file_that_is_already_there_is_copied_over(self):
        item = self.item(wanted=True, overwrite=True)
        transfer.plan([item], {PS3_DIR: {"a game.iso": 8192}})
        self.assertEqual(item.resume_from, 0)
        self.assertNotEqual(item.status, transfer.ALREADY)

    def test_a_shorter_file_is_carried_on_from(self):
        item = self.item()
        transfer.plan([item], {PS3_DIR: {"a game.iso": 3000}})
        self.assertEqual(item.status, transfer.RESUMING)
        self.assertEqual(item.resume_from, 3000)
        self.assertEqual(item.remaining, 8192 - 3000)

    def test_a_longer_file_of_that_name_is_given_a_new_name(self):
        item = self.item()
        report = transfer.plan([item], {PS3_DIR: {"a game.iso": 90000}})
        self.assertEqual(item.name, "A Game 2.iso")
        self.assertEqual(report.renamed, [("A Game.iso", "A Game 2.iso")])


class RunningIt(ImageCase):
    def run_transfer(self, items, writer, **kwargs):
        job = transfer.Transfer(items, writer, **kwargs)
        self.progress = []
        return job.run(on_progress=self.progress.append)

    def test_the_files_land_in_the_folder_their_contents_chose(self):
        items = transfer.build_queue([self.ps3("A [BLES01428].iso", 8192),
                                      self.ps2("B.iso", 4096)])
        writer = FakeWriter()
        report = self.run_transfer(items, writer)
        self.assertEqual(len(report.sent), 2)
        self.assertIn("/dev_hdd0/PS3ISO/A.iso", writer.files)
        self.assertIn("/dev_hdd0/PS2ISO/B.iso", writer.files)
        self.assertTrue(report.checked)

    def test_the_destination_folders_are_created_first(self):
        items = transfer.build_queue([self.ps3(pad_to=4096)])
        writer = FakeWriter(folders=())
        self.run_transfer(items, writer)
        self.assertIn(PS3_DIR, writer.made)

    def test_progress_is_bytes_a_rate_and_a_file_of_how_many(self):
        path = self.ps3("A.iso", 40960)
        items = transfer.build_queue([path])
        clock = iter([float(tick) for tick in range(0, 400)])
        self.run_transfer(items, FakeWriter(chunk=4096),
                          clock=lambda: next(clock))
        sending = [item for item in self.progress
                   if item.stage == transfer.SENDING]
        self.assertTrue(sending)
        last = sending[-1]
        self.assertEqual((last.index, last.count), (1, 1))
        self.assertEqual(last.file_total, self.size(path))
        self.assertGreater(last.rate, 0)
        self.assertIn("File 1 of 1", last.detail())
        self.assertIn("a second", last.detail())
        self.assertIn("left", last.detail())

    def test_what_arrived_is_checked_against_a_fresh_listing(self):
        items = transfer.build_queue([self.ps3("A.iso", 4096)])
        writer = FakeWriter()
        self.run_transfer(items, writer)
        self.assertGreaterEqual(writer.listed.count(PS3_DIR), 2)

    def test_a_file_that_did_not_land_is_reported_rather_than_claimed(self):
        items = transfer.build_queue([self.ps3("A.iso", 4096)])

        class Vanishing(FakeWriter):
            def store_resumable(self, source, path, **kwargs):
                result = FakeWriter.store_resumable(self, source, path,
                                                    **kwargs)
                self.files.pop(path, None)
                return result

        report = self.run_transfer(items, Vanishing())
        self.assertEqual(len(report.missing), 1)
        self.assertEqual(report.sent, [])
        self.assertIn("does not have this file", report.missing[0].detail)

    def test_an_unidentified_file_is_reported_and_never_sent(self):
        items = transfer.build_queue(
            [make_transfer.not_an_image(self.folder), self.ps3("A.iso", 4096)])
        writer = FakeWriter()
        report = self.run_transfer(items, writer)
        self.assertEqual(len(report.skipped), 1)
        self.assertEqual(len(writer.stores), 1)

    def test_an_unticked_file_is_reported_not_quietly_dropped(self):
        items = transfer.build_queue([self.ps3("A.iso", 4096)])
        items[0].wanted = False
        report = self.run_transfer(items, FakeWriter())
        self.assertEqual(len(report.skipped), 1)
        self.assertTrue(report.skipped[0].detail)


class Resuming(ImageCase):
    def test_a_partial_from_a_previous_run_is_carried_on_from(self):
        path = self.ps3("A.iso", 8192)
        whole = self.size(path)
        with open(path, "rb") as handle:
            head = handle.read(3000)
        writer = FakeWriter(files={f"{PS3_DIR}/A.iso": head})
        items = transfer.build_queue([path])
        transfer.match_console(items, {PS3_DIR: {"a.iso": 3000}})
        report = transfer.Transfer(items, writer).run()
        self.assertEqual(writer.stores[0][1], 3000)
        self.assertEqual(writer.stores[0][2], whole - 3000)
        self.assertEqual(len(writer.files[f"{PS3_DIR}/A.iso"]), whole)
        self.assertEqual(len(report.sent), 1)

    def test_cancelling_mid_file_leaves_a_partial_and_not_a_finished_game(self):
        path = self.ps3("A.iso", 40960)
        writer = FakeWriter(chunk=4096)
        control = transfer.Controller()
        calls = {"n": 0}

        def should_continue():
            calls["n"] += 1
            if calls["n"] > 3:
                control.cancel()
            return not control.cancelled

        control.should_continue = should_continue
        items = transfer.build_queue([path])
        report = transfer.Transfer(items, writer, control=control).run()
        landed = writer.files[f"{PS3_DIR}/A.iso"]
        self.assertGreater(len(landed), 0)
        self.assertLess(len(landed), self.size(path))
        self.assertEqual(len(report.partial), 1)
        self.assertEqual(report.sent, [])
        self.assertIn("carries on from there", report.partial[0].detail)
        self.assertIn("will not play it", report.partial[0].detail)

    def test_the_partial_left_by_a_cancel_resumes_and_completes(self):
        path = self.ps3("A.iso", 40960)
        writer = FakeWriter(chunk=4096)
        control = transfer.Controller()
        calls = {"n": 0}

        def should_continue():
            calls["n"] += 1
            if calls["n"] > 3:
                control.cancel()
            return not control.cancelled

        control.should_continue = should_continue
        first = transfer.build_queue([path])
        transfer.Transfer(first, writer, control=control).run()
        stopped_at = len(writer.files[f"{PS3_DIR}/A.iso"])

        second = transfer.build_queue([path])
        listings = {PS3_DIR: {"a.iso": stopped_at}}
        transfer.match_console(second, listings)
        self.assertEqual(second[0].present, "shorter")
        report = transfer.Transfer(second, writer).run()
        self.assertEqual(writer.stores[-1][1], stopped_at)
        self.assertEqual(len(report.sent), 1)
        with open(path, "rb") as handle:
            self.assertEqual(writer.files[f"{PS3_DIR}/A.iso"], handle.read())

    def test_a_file_already_there_in_full_costs_no_transfer(self):
        path = self.ps3("A.iso", 8192)
        with open(path, "rb") as handle:
            whole = handle.read()
        writer = FakeWriter(files={f"{PS3_DIR}/A.iso": whole})
        items = transfer.build_queue([path])
        transfer.match_console(items, {PS3_DIR: {"a.iso": len(whole)}})
        report = transfer.Transfer(items, writer).run()
        self.assertEqual(writer.stores, [])
        self.assertEqual(len(report.skipped), 1)

    def test_pause_blocks_and_carries_on(self):
        ticks = []
        control = transfer.Controller(sleep=lambda seconds: ticks.append(
            control.resume()))
        control.pause()
        self.assertTrue(control.should_continue())
        self.assertTrue(ticks)
        self.assertFalse(control.paused)

    def test_cancel_releases_a_pause(self):
        control = transfer.Controller(sleep=lambda seconds: control.cancel())
        control.pause()
        self.assertFalse(control.should_continue())


class WhenThingsGoWrong(ImageCase):
    def test_a_file_removed_between_the_queue_and_the_upload(self):
        path = self.ps3("A.iso", 4096)
        items = transfer.build_queue([path, self.ps3("B.iso", 4096)])
        os.remove(path)
        writer = FakeWriter()
        report = transfer.Transfer(items, writer).run()
        self.assertEqual(len(report.failed), 1)
        self.assertIn("no longer on your computer", report.failed[0].detail)

    def test_the_console_disappearing_mid_transfer_leaves_a_resumable_partial(self):
        path = self.ps3("A.iso", 40960)
        writer = FakeWriter(chunk=4096, fail_after=8192)
        items = transfer.build_queue([path])
        report = transfer.Transfer(items, writer).run()
        self.assertEqual(len(report.failed), 1)
        self.assertIn("carries on from where it got to",
                      report.failed[0].detail)
        landed = len(writer.files[f"{PS3_DIR}/A.iso"])
        self.assertEqual(landed, 8192)

        writer.fail_after = None
        again = transfer.build_queue([path])
        transfer.match_console(again, {PS3_DIR: {"a.iso": landed}})
        report = transfer.Transfer(again, writer).run()
        self.assertEqual(writer.stores[-1][1], landed)
        self.assertEqual(len(report.sent), 1)
        with open(path, "rb") as handle:
            self.assertEqual(writer.files[f"{PS3_DIR}/A.iso"], handle.read())

    def test_a_console_that_has_gone_does_not_cost_ten_more_failures(self):
        items = transfer.build_queue([self.ps3("A.iso", 40960),
                                      self.ps3("B.iso", 40960),
                                      self.ps3("C.iso", 40960)])
        writer = FakeWriter(chunk=4096, fail_after=4096)
        report = transfer.Transfer(items, writer).run()
        self.assertEqual(len(report.failed), 1)
        self.assertEqual(len(report.skipped), 2)

    def test_no_room_refuses_before_a_single_byte_is_sent(self):
        items = transfer.build_queue([self.ps3("A.iso", 8192)])
        writer = FakeWriter()
        job = transfer.Transfer(items, writer, free_bytes=1024)
        with self.assertRaises(transfer.NotEnoughSpace):
            job.run()
        self.assertEqual(writer.stores, [])

    def test_a_destination_folder_that_cannot_be_made_or_read_says_so(self):
        items = transfer.build_queue([self.ps3("A.iso", 4096)])
        writer = FakeWriter(folders=(), refuse_mkd=True)
        with self.assertRaises(transfer.TransferError) as caught:
            transfer.Transfer(items, writer).run()
        self.assertIn("could not be read", str(caught.exception))
        self.assertEqual(writer.stores, [])

    def test_a_collision_after_renaming_takes_a_name_of_its_own(self):
        path = self.ps3("A Game [BLES01428].iso", 4096)
        writer = FakeWriter(files={f"{PS3_DIR}/A Game.iso": b"x" * 900000})
        items = transfer.build_queue([path])
        report = transfer.Transfer(items, writer).run()
        self.assertEqual(items[0].name, "A Game 2.iso")
        self.assertEqual(report.renamed, [("A Game.iso", "A Game 2.iso")])
        self.assertEqual(len(writer.files[f"{PS3_DIR}/A Game.iso"]), 900000)
        self.assertIn(f"{PS3_DIR}/A Game 2.iso", writer.files)


def factory_for(server):
    def factory():
        ftp = ftplib.FTP()
        ftp.connect("127.0.0.1", server.port, timeout=10)
        ftp.login("anonymous", "anonymous@")
        return ftp
    return factory


class ResumeOverRealFtp(ImageCase):
    def start(self, files=None):
        server = MockWebmanFtp(listings={}, files=files or {}, writable=True)
        server.start()
        self.addCleanup(server.stop)
        return server

    def writer_for(self, server):
        writer = FtpWriter("127.0.0.1", timeout=10,
                           factory=factory_for(server))
        self.addCleanup(writer.close)
        return writer

    def test_a_whole_file_goes_up(self):
        path = self.ps3("A.iso", 20000)
        server = self.start()
        result = self.writer_for(server).store_resumable(
            path, "/dev_hdd0/PS3ISO/A.iso")
        self.assertTrue(result["complete"])
        with open(path, "rb") as handle:
            self.assertEqual(server.files["/dev_hdd0/PS3ISO/A.iso"],
                             handle.read())

    def test_a_partial_is_continued_from_where_it_stopped(self):
        path = self.ps3("A.iso", 20000)
        with open(path, "rb") as handle:
            whole = handle.read()
        server = self.start({"/dev_hdd0/PS3ISO/A.iso": whole[:12000]})
        result = self.writer_for(server).store_resumable(
            path, "/dev_hdd0/PS3ISO/A.iso")
        self.assertEqual(result["offset"], 12000)
        self.assertEqual(result["sent"], len(whole) - 12000)
        self.assertIn("REST 12000", server.commands)
        self.assertEqual(server.files["/dev_hdd0/PS3ISO/A.iso"], whole)

    def test_a_fresh_upload_does_not_bother_with_rest(self):
        server = self.start()
        self.writer_for(server).store_resumable(self.ps3("A.iso", 4096),
                                                "/dev_hdd0/PS3ISO/A.iso")
        self.assertEqual([line for line in server.commands
                          if line.startswith("REST")], [])

    def test_stopping_between_blocks_leaves_a_short_file(self):
        path = self.ps3("A.iso", 40960)
        server = self.start()
        blocks = {"n": 0}

        def should_continue():
            blocks["n"] += 1
            return blocks["n"] <= 2

        result = self.writer_for(server).store_resumable(
            path, "/dev_hdd0/PS3ISO/A.iso", should_continue=should_continue,
            blocksize=4096)
        self.assertFalse(result["complete"])
        landed = server.files["/dev_hdd0/PS3ISO/A.iso"]
        self.assertEqual(len(landed), 8192)
        self.assertLess(len(landed), self.size(path))

    def test_something_longer_than_the_local_file_is_not_appended_to(self):
        path = self.ps3("A.iso", 4096)
        server = self.start({"/dev_hdd0/PS3ISO/A.iso": b"x" * 999999})
        result = self.writer_for(server).store_resumable(
            path, "/dev_hdd0/PS3ISO/A.iso")
        self.assertEqual(result["offset"], 0)
        with open(path, "rb") as handle:
            self.assertEqual(server.files["/dev_hdd0/PS3ISO/A.iso"],
                             handle.read())

    def test_the_existing_methods_still_behave(self):
        path = self.ps3("A.iso", 4096)
        server = self.start()
        writer = self.writer_for(server)
        whole = self.size(path)
        self.assertEqual(writer.store(path, "/dev_hdd0/packages/x.pkg"), whole)
        self.assertEqual(writer.size("/dev_hdd0/packages/x.pkg"), whole)


class ScreenCase(ImageCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("ps3tools.crashreport.handle",
                             lambda *args, **kwargs: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, listings=None, writer=None, devices=None,
              host="127.0.0.1"):
        connection = ConnectionState(host)
        services = Services(connection, StubTheme(), {})
        self.addCleanup(services.wait)
        self.services = services

        self.lister = FakeLister(listings if listings is not None
                                 else {PS3_DIR: [], PS2_DIR: []})
        self.writer = writer if writer is not None else FakeWriter()
        self.devices = devices if devices is not None else [
            {"device": "dev_hdd0", "free_bytes": 400 * 1024 ** 3}]

        screen = transfer_screen.TransferGamesScreen(services)
        screen._lister = lambda host: self.lister
        screen._writer = lambda host: self.writer
        screen._storage = lambda host: self.devices
        screen.confirm = lambda queue: True
        self.addCleanup(screen.deleteLater)
        self.addCleanup(APP.processEvents)
        self.screen = screen
        return screen

    def settle(self, screen=None):
        deadline = time.monotonic() + 10.0
        quiet = 0
        while time.monotonic() < deadline:
            APP.processEvents()
            quiet = quiet + 1 if self.services.wait(50) else 0
            if quiet >= 3:
                return
        raise AssertionError("work did not settle within ten seconds")

    def rows(self):
        table = self.screen._table
        return [table.topLevelItem(index)
                for index in range(table.topLevelItemCount())]

    def console_rows(self):
        table = self.screen._console_table
        return [table.topLevelItem(index)
                for index in range(table.topLevelItemCount())]


class TheScreen(ScreenCase):
    def test_the_queue_is_shown_before_anything_starts(self):
        screen = self.build()
        screen.add_files([self.ps3("A Game & Friends [BLES01428].iso", 8192)])
        row = self.rows()[0]
        self.assertEqual(row.text(0), "A Game & Friends [BLES01428].iso")
        self.assertEqual(row.text(3), PS3_DIR)
        self.assertEqual(row.text(4), "A Game Friends.iso")
        self.assertIn("PlayStation 3", row.text(2))
        self.assertEqual(self.writer.stores, [])

    def test_the_time_it_will_take_is_on_screen_before_the_button(self):
        screen = self.build()
        screen.add_files([self.ps3("A.iso", 8192)])
        self.assertIn("copy", screen._estimate.text())
        self.assertIn("cannot make it faster", screen._notice_text.text())

    def test_the_games_already_on_the_console_are_listed_on_entry(self):
        screen = self.build(listings={PS3_DIR: [("Old Game.iso", 4096)],
                                      PS2_DIR: [("Ico.iso", 2048)]})
        screen.on_enter()
        self.settle(screen)
        names = [row.text(1) for row in self.console_rows()]
        self.assertEqual(sorted(names), ["Ico.iso", "Old Game.iso"])
        self.assertIn("Already on the console",
                      screen._console_heading.text())

    def test_the_dot_entries_are_not_games_and_are_not_counted(self):
        screen = self.build(listings={PS3_DIR: [("Old Game.iso", 4096)],
                                      PS2_DIR: [("Ico.iso", 2048)]})
        screen.on_enter()
        self.settle(screen)
        names = [row.text(1) for row in self.console_rows()]
        self.assertNotIn(".", names)
        self.assertNotIn("..", names)
        self.assertIn("2 items", screen._console_heading.text())

    def test_a_file_the_console_already_has_arrives_unticked_and_marked(self):
        path = self.ps3("A Game.iso", 8192)
        screen = self.build(
            listings={PS3_DIR: [("A Game.iso", self.size(path))],
                      PS2_DIR: []})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        row = self.rows()[0]
        self.assertEqual(row.checkState(0), Qt.Unchecked)
        self.assertIn("Already on the console", row.text(5))

    def test_ticking_it_again_copies_over_the_top(self):
        path = self.ps3("A Game.iso", 8192)
        with open(path, "rb") as handle:
            whole = handle.read()
        writer = FakeWriter(files={f"{PS3_DIR}/A Game.iso": whole})
        screen = self.build(
            listings={PS3_DIR: [("A Game.iso", len(whole))], PS2_DIR: []},
            writer=writer)
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        self.rows()[0].setCheckState(0, Qt.Checked)
        APP.processEvents()
        self.assertIn("copied over again", self.rows()[0].text(5))
        screen.start_run()
        self.settle(screen)
        self.assertEqual(len(writer.stores), 1)
        self.assertEqual(writer.stores[0][1], 0)

    def test_a_part_copied_file_says_it_will_carry_on(self):
        path = self.ps3("A Game.iso", 8192)
        screen = self.build(listings={PS3_DIR: [("A Game.iso", 3000)],
                                      PS2_DIR: []})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        row = self.rows()[0]
        self.assertEqual(row.checkState(0), Qt.Checked)
        self.assertIn("carry on", row.text(5))

    def test_something_unrecognised_is_named_with_its_reason(self):
        screen = self.build()
        screen.add_files([make_transfer.not_an_image(self.folder)])
        self.assertIn("holiday.iso", screen._detail.text())
        self.assertIn("not recognised", screen._detail.text().lower())
        self.assertFalse(screen._go.isEnabled())

    def test_the_whole_thing_runs_and_reports_what_landed(self):
        screen = self.build()
        screen.on_enter()
        self.settle(screen)
        screen.add_files([self.ps3("A [BLES01428].iso", 8192),
                          self.ps2("B & C.iso", 4096)])
        screen.start_run()
        self.settle(screen)
        self.assertIn(f"{PS3_DIR}/A.iso", self.writer.files)
        self.assertIn(f"{PS2_DIR}/B C.iso", self.writer.files)
        self.assertIn("Finished", screen._panel_heading.text())
        self.assertIn("A.iso", screen._panel_body.text())
        self.assertFalse(screen._working)
        asked = [path.rstrip("/") for path in self.lister.asked]
        self.assertGreaterEqual(asked.count(PS3_DIR), 2)
        self.assertIn("Finished", screen._panel_heading.text())

    def test_the_free_space_check_refuses_rather_than_filling_the_drive(self):
        screen = self.build(devices=[{"device": "dev_hdd0",
                                      "free_bytes": 1024}])
        screen.add_files([self.ps3("A.iso", 8192)])
        screen.start_run()
        self.settle(screen)
        self.assertEqual(self.writer.stores, [])
        self.assertIn("did not finish", screen._panel_heading.text())
        self.assertIn("not enough room", screen._panel_body.text())

    def test_stopping_mid_file_is_reported_as_resumable(self):
        screen = self.build(writer=FakeWriter(chunk=1024))
        screen.add_files([self.ps3("A.iso", 40960)])
        task = screen.start_run()
        self.assertIsNotNone(task)
        screen._on_stop()
        self.settle(screen)
        self.assertIn("Stopped", screen._panel_heading.text())

    def test_it_will_not_be_navigated_away_from_mid_transfer(self):
        screen = self.build()
        screen._working = True
        self.assertFalse(screen.can_leave())
        self.assertIn("carries on from there", screen.leave_blocked_reason())
        screen._working = False

    def test_no_address_says_where_to_type_one(self):
        screen = self.build(host="")
        screen.on_enter()
        self.assertIn("No console address", screen._panel_heading.text())


class TheGameItAlreadyHas(ScreenCase):
    def console_from(self, writer):
        self.lister = WriterBackedLister(writer)
        return lambda host: self.lister

    def test_a_game_that_has_just_been_copied_is_not_offered_again(self):
        path = self.ps3("Minecraft [BLES01976].iso", 8192)
        writer = FakeWriter()
        screen = self.build(writer=writer)
        screen._lister = self.console_from(writer)
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        self.assertIn("It will be copied", self.rows()[0].text(5))
        screen._on_go()
        self.settle(screen)
        self.assertEqual(len(writer.stores), 1)

        row = self.rows()[0]
        self.assertEqual(row.checkState(0), Qt.Unchecked)
        self.assertIn("on the console", row.text(5))
        self.assertFalse(screen._go.isEnabled())
        writer.stores.clear()
        screen._on_go()
        self.settle(screen)
        self.assertEqual(writer.stores, [])

    def test_the_console_is_asked_again_when_the_button_is_pressed(self):
        path = self.ps3("A Game.iso", 8192)
        screen = self.build(listings={PS3_DIR: [], PS2_DIR: []})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        self.assertIn("It will be copied", self.rows()[0].text(5))

        size = self.size(path)
        self.lister.listings[PS3_DIR] = [("A Game.iso", size)]
        self.writer.files[f"{PS3_DIR}/A Game.iso"] = b"x" * size
        screen._on_go()
        self.settle(screen)
        self.assertEqual(self.writer.stores, [])
        self.assertIn("already on the console",
                      screen._panel_heading.text().lower())
        self.assertIn("A Game.iso", screen._panel_body.text())
        row = self.rows()[0]
        self.assertEqual(row.checkState(0), Qt.Unchecked)
        self.assertIn("Already on the console", row.text(5))

    def test_the_confirmation_describes_the_queue_and_nothing_else(self):
        path = self.ps3("A Game.iso", 8192)
        screen = self.build(
            listings={PS3_DIR: [("A Game.iso", self.size(path))],
                      PS2_DIR: []})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path, self.ps3("B Game.iso", 4096)])
        text = screen.confirm_text(transfer.chosen(screen._items))
        self.assertNotIn(transfer.ALREADY_LEAD, text)
        self.assertNotIn("A Game.iso", text)
        self.assertIn("1 file", text)

    def test_ticking_a_duplicate_puts_it_back_in_the_box(self):
        path = self.ps3("A Game.iso", 8192)
        screen = self.build(
            listings={PS3_DIR: [("A Game.iso", self.size(path))],
                      PS2_DIR: []})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        self.rows()[0].setCheckState(0, Qt.Checked)
        APP.processEvents()
        text = screen.confirm_text(transfer.chosen(screen._items))
        self.assertIn(transfer.OVERWRITE_LEAD, text)
        self.assertIn("A Game.iso", text)

    def test_a_game_installed_on_the_console_arrives_unticked(self):
        path = self.ps3("A Game.iso", 8192)
        screen = self.build(listings={
            PS3_DIR: [], PS2_DIR: [],
            "/dev_hdd0/game/": [("BLES01428", 0, True)]})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        row = self.rows()[0]
        self.assertEqual(row.checkState(0), Qt.Unchecked)
        self.assertIn("already installed on this console", row.text(5))
        self.assertIn("Tick it", row.text(5))
        text = screen.confirm_text(transfer.chosen(screen._items))
        self.assertNotIn(transfer.INSTALLED_LEAD, text)

    def test_ticking_it_puts_it_in_the_box_as_something_going(self):
        path = self.ps3("A Game.iso", 8192)
        screen = self.build(listings={
            PS3_DIR: [], PS2_DIR: [],
            "/dev_hdd0/game/": [("BLES01428", 0, True)]})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        self.rows()[0].setCheckState(0, Qt.Checked)
        APP.processEvents()
        text = screen.confirm_text(transfer.chosen(screen._items))
        self.assertIn(transfer.INSTALLED_LEAD, text)
        self.assertIn("BLES01428", text)

    def test_a_part_copied_file_is_still_offered_and_says_which_it_is(self):
        path = self.ps3("A Game.iso", 8192)
        with open(path, "rb") as handle:
            head = handle.read(3000)
        writer = FakeWriter(files={f"{PS3_DIR}/A Game.iso": head})
        screen = self.build(listings={PS3_DIR: [("A Game.iso", 3000)],
                                      PS2_DIR: []}, writer=writer)
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        row = self.rows()[0]
        self.assertEqual(row.checkState(0), Qt.Checked)
        self.assertIn("Part copied already", row.text(5))
        self.assertIn(transfer.PART_LEAD,
                      screen.confirm_text(transfer.chosen(screen._items)))
        screen._on_go()
        self.settle(screen)
        self.assertEqual(len(writer.stores), 1)
        self.assertEqual(writer.stores[0][1], 3000)

    def test_a_console_that_cannot_be_read_again_says_so_in_the_box(self):
        path = self.ps3("A Game.iso", 8192)
        with open(path, "rb") as handle:
            whole = handle.read()
        writer = FakeWriter(files={f"{PS3_DIR}/A Game.iso": whole})
        screen = self.build(writer=writer)
        screen.add_files([path])
        seen = []
        screen.confirm = lambda queue: (seen.append(screen.confirm_text(queue))
                                        or True)
        screen._lister = lambda host: UnreachableLister()
        screen._on_go()
        self.settle(screen)
        self.assertTrue(seen)
        self.assertIn(transfer_screen.CHECK_FAILED, seen[0])
        self.assertEqual(writer.stores, [])
        self.assertIn("Already on the console", screen._panel_body.text())

    def test_ticking_it_again_survives_the_check_the_button_makes(self):
        path = self.ps3("A Game.iso", 8192)
        with open(path, "rb") as handle:
            whole = handle.read()
        writer = FakeWriter(files={f"{PS3_DIR}/A Game.iso": whole})
        screen = self.build(
            listings={PS3_DIR: [("A Game.iso", len(whole))], PS2_DIR: []},
            writer=writer)
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        self.rows()[0].setCheckState(0, Qt.Checked)
        APP.processEvents()
        screen._on_go()
        self.settle(screen)
        self.assertEqual(len(writer.stores), 1)
        self.assertEqual(writer.stores[0][1], 0)


class TheWarningWhereItWillBeRead(ScreenCase):
    INSTALLED = "BLES01428"

    def installed_screen(self):
        screen = self.build(listings={
            PS3_DIR: [], PS2_DIR: [],
            "/dev_hdd0/game/": [(self.INSTALLED, 0, True)]})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([self.ps3("A Game.iso", 8192)])
        return screen

    def test_the_installed_titles_are_named_above_the_queue(self):
        screen = self.installed_screen()
        self.assertFalse(screen._installed_panel.isHidden())
        self.assertIn(self.INSTALLED, screen._installed_panel.text())
        self.assertIn("installed on this console",
                      screen._installed_panel.summary())
        layout = screen.layout()
        self.assertLess(layout.indexOf(screen._installed_panel),
                        layout.indexOf(screen._table))

    def test_it_starts_closed_so_the_file_list_keeps_the_room(self):
        screen = self.installed_screen()
        self.assertFalse(screen._installed_panel.is_open())
        self.assertTrue(screen._installed_panel.summary())

    def test_the_block_stays_up_once_the_row_is_unticked(self):
        screen = self.installed_screen()
        self.assertFalse(self.rows()[0].checkState(0) == Qt.Checked)
        self.assertFalse(screen._installed_panel.isHidden())

    def test_a_queue_with_nothing_installed_shows_no_block(self):
        screen = self.build(listings={PS3_DIR: [], PS2_DIR: []})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([self.ps3("A Game.iso", 8192)])
        self.assertTrue(screen._installed_panel.isHidden())
        self.assertEqual(screen._installed_panel.text(), "")

    def test_clearing_the_queue_takes_the_block_away(self):
        screen = self.installed_screen()
        screen._on_clear()
        APP.processEvents()
        self.assertTrue(screen._installed_panel.isHidden())


class TheButtonKeepsTheTicksTheUserSet(ScreenCase):
    def test_an_unticked_row_is_not_copied_when_the_button_is_pressed(self):
        screen = self.build(listings={
            PS3_DIR: [], PS2_DIR: [],
            "/dev_hdd0/game/": [("BLES01428", 0, True)]})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([self.ps3("A Game.iso", 8192),
                          self.ps2("B Game.iso", 4096)])
        self.rows()[0].setCheckState(0, Qt.Unchecked)
        APP.processEvents()
        screen._on_go()
        self.settle(screen)
        self.assertEqual([path for path, *_ in self.writer.stores],
                         [f"{PS2_DIR}/B Game.iso"])
        self.assertEqual(self.rows()[0].checkState(0), Qt.Unchecked)


class NothingReachesTheNetwork(ScreenCase):
    def test_the_whole_flow_runs_with_every_real_client_replaced(self):
        with mock.patch.object(transfer_screen, "FtpWriter", ExplodingClient), \
                mock.patch.object(real_ftpwrite, "FtpWriter",
                                  ExplodingClient), \
                mock.patch.object(real_transport, "FtpLister",
                                  ExplodingClient), \
                mock.patch.object(real_transport, "HttpProbe",
                                  ExplodingClient), \
                mock.patch.object(transfer_screen.transport, "FtpLister",
                                  ExplodingClient), \
                mock.patch.object(transfer_screen.transport, "HttpProbe",
                                  ExplodingClient):
            screen = self.build(listings={PS3_DIR: [("Old.iso", 512)],
                                          PS2_DIR: []})
            screen.on_enter()
            self.settle(screen)
            screen.add_files([self.ps3("A [BLES01428].iso", 8192),
                              self.ps2("B & C.iso", 4096),
                              make_transfer.not_an_image(self.folder)])
            screen.start_run()
            self.settle(screen)
        self.assertIn(f"{PS3_DIR}/A.iso", self.writer.files)
        self.assertIn("Finished", screen._panel_heading.text())

    def test_the_button_itself_reaches_nothing_real_either(self):
        with mock.patch.object(transfer_screen, "FtpWriter",
                               ExplodingClient), \
                mock.patch.object(real_ftpwrite, "FtpWriter",
                                  ExplodingClient), \
                mock.patch.object(real_transport, "FtpLister",
                                  ExplodingClient), \
                mock.patch.object(real_transport, "HttpProbe",
                                  ExplodingClient), \
                mock.patch.object(transfer_screen.transport, "FtpLister",
                                  ExplodingClient), \
                mock.patch.object(transfer_screen.transport, "HttpProbe",
                                  ExplodingClient):
            screen = self.build(listings={PS3_DIR: [("Old.iso", 512)],
                                          PS2_DIR: []})
            screen.on_enter()
            self.settle(screen)
            screen.add_files([self.ps3("A [BLES01428].iso", 8192)])
            screen._on_go()
            self.settle(screen)
        self.assertIn(f"{PS3_DIR}/A.iso", self.writer.files)
        self.assertIn("Finished", screen._panel_heading.text())

    def test_the_domain_has_no_way_to_build_a_client_of_its_own(self):
        with open(transfer.__file__, encoding="utf-8") as handle:
            source = handle.read()
        imported = [line for line in source.splitlines()
                    if line.startswith(("import ", "from "))]
        for name in ("FtpWriter", "FtpLister", "HttpProbe", "ftplib",
                     "socket", "urllib", "http"):
            self.assertFalse([line for line in imported if name in line],
                             f"transfer.py imports {name}")
        self.assertNotIn("ps3tools.patching", source)

    def test_the_exploding_client_really_does_explode(self):
        with self.assertRaises(NetworkAttempted):
            ExplodingClient("192.168.1.10")


class WhatTheScreenSays(unittest.TestCase):
    def setUp(self):
        with open(transfer_screen.__file__, encoding="utf-8") as handle:
            self.body = handle.read()
        with open(transfer.__file__, encoding="utf-8") as handle:
            self.domain = handle.read()

    def test_it_does_not_claim_to_speed_anything_up(self):
        for phrase in ("much faster", "speeds up", "faster transfer",
                       "turbo", "accelerate"):
            self.assertNotIn(phrase, self.body + self.domain)

    def test_the_tips_are_on_the_screen(self):
        self.assertIn("TIPS", self.body)
        self.assertIn("network cable", self.domain)

    def test_there_are_no_emoji_anywhere_in_it(self):
        for character in self.body + self.domain:
            self.assertLess(ord(character), 0x2190,
                            f"{character!r} is not plain text")

    def test_it_is_registered_where_the_launcher_will_find_it(self):
        self.assertEqual(transfer_screen.TransferGamesScreen.key, "transfer")
        self.assertEqual(transfer_screen.TransferGamesScreen.order, 60)
        self.assertTrue(transfer_screen.TransferGamesScreen.tile)


class TickingARowDoesNotDeleteItUnderQt(ScreenCase):
    def ticked_screen(self):
        path = self.ps3("A Game.iso", 8192)
        screen = self.build(listings={PS3_DIR: [], PS2_DIR: []})
        screen.on_enter()
        self.settle(screen)
        screen.add_files([path])
        return screen

    def test_the_item_survives_the_call_that_ticked_it(self):
        screen = self.ticked_screen()
        row = self.rows()[0]
        row.setCheckState(0, Qt.Checked)
        self.assertEqual(row.checkState(0), Qt.Checked)
        self.assertTrue(row.text(0))

    def test_the_table_is_redrawn_once_qt_has_finished(self):
        screen = self.ticked_screen()
        self.rows()[0].setCheckState(0, Qt.Checked)
        APP.processEvents()
        self.assertIn("copied", self.rows()[0].text(5).lower())

    def test_the_tick_is_recorded_straight_away(self):
        screen = self.ticked_screen()
        self.rows()[0].setCheckState(0, Qt.Checked)
        self.assertTrue([item for item in screen._items if item.wanted])

    def test_the_redraw_timer_belongs_to_the_screen(self):
        screen = self.ticked_screen()
        self.assertIs(screen._redraw.parent(), screen)
        self.assertTrue(screen._redraw.isSingleShot())


if __name__ == "__main__":
    unittest.main()
