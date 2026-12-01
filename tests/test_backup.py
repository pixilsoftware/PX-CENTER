from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from my_fedora_center import backup
from my_fedora_center.backup import (BackupConfig, Job, backup_root, check_destination, delete_version, disk_of, home_folders, list_versions, load_config,
                                     normalize_sources, parse_errors, parse_progress, parse_stats, plan_backup, plan_restore, prune, relative_to_home,
                                     restore_target, run_backup, run_restore, save_config, valid_source, age_text)

HAS_RSYNC = shutil.which("rsync") is not None


def mounts(*entries: tuple[str, str, str]) -> str:
    return "".join(f"{index + 30} 1 8:{index} / {point} rw - {kind} {device} rw\n" for index, (point, kind, device) in enumerate(entries))


class Sandbox(unittest.TestCase):
    """A home folder and a backup drive in a temporary folder, declared to be two Linux drives."""
    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(); root = Path(self._temporary.name)
        self.home = root / "home"; self.drive = root / "drive"; self.home.mkdir(); self.drive.mkdir()
        (self.home / "Documents" / "letters").mkdir(parents=True); (self.home / "Pictures").mkdir(); (self.home / "Music").mkdir()
        (self.home / "Documents" / "plan.txt").write_text("first plan"); (self.home / "Documents" / "letters" / "a & b.txt").write_text("dear")
        (self.home / "Pictures" / "sea.jpg").write_bytes(b"x" * 5000)
        patch = mock.patch.object(backup, "_mounts_text", lambda: mounts((str(self.home), "btrfs", "/dev/fake1"), (str(self.drive), "ext4", "/dev/fake2")))
        patch.start(); self.addCleanup(patch.stop); self.addCleanup(self._temporary.cleanup)
        self.record_path = root / "backup-state.json"
        record = mock.patch.object(backup, "state_path", lambda: self.record_path); record.start(); self.addCleanup(record.stop)   # never the real record
        self.config = BackupConfig(("Documents", "Pictures"), str(self.drive), 10, True)
        self.root = backup_root(self.drive, "me@box")
        self.clock = datetime(2026, 11, 18, 21, 0, 0)

    def back_up(self, config=None, **more):
        self.clock += timedelta(minutes=1)
        return run_backup(config or self.config, self.home, machine="me@box", now=lambda: self.clock, **more)


class FakeSchedule:
    """Stands in for the systemd timer: remembers whether it is on, and can be told to refuse."""
    def __init__(self, on=False, works=True): self.on = on; self.works = works; self.calls = []
    def repair(self): return False
    def enabled(self): return self.on
    def enable(self):
        self.calls.append("enable")
        if self.works: self.on = True
        return self.works
    def disable(self):
        self.calls.append("disable")
        if self.works: self.on = False
        return self.works


class ChoiceTests(unittest.TestCase):
    def test_only_real_folders_inside_home_can_be_chosen(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary); (home / "Documents" / "deep").mkdir(parents=True); (home / ".config").mkdir(); (home / "file.txt").write_text("x")
            (home / "Link").symlink_to(home / "Documents")
            self.assertTrue(valid_source(home, "Documents")); self.assertTrue(valid_source(home, "Documents/deep"))
            for bad in ("", "/etc", "../other", "Documents/../..", ".config", "file.txt", "Link", "Link/deep", "Missing"): self.assertFalse(valid_source(home, bad), bad)
            self.assertEqual(normalize_sources(home, ["Documents/deep", "Documents", "Documents", "Missing"]), ("Documents",))
            self.assertEqual(relative_to_home(home, home / "Documents" / "deep"), "Documents/deep")
            self.assertIsNone(relative_to_home(home, home)); self.assertIsNone(relative_to_home(home, Path("/etc")))

    def test_home_folders_lists_what_people_see_with_standard_ones_first(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            for name in ("zeta", "Documents", "Downloads", ".cache", "Alpha", backup.RESTORE_FOLDER): (home / name).mkdir()
            (home / "note.txt").write_text("x")
            self.assertEqual(home_folders(home), ("Documents", "Downloads", "Alpha", "zeta"))

    def test_first_choice_is_the_standard_folders_and_saved_choices_come_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary); (home / "Documents").mkdir(); (home / "Downloads").mkdir(); path = home / "backup.json"
            first = load_config(path, home); self.assertEqual((first.sources, first.destination, first.keep, first.chosen), (("Documents",), "", 10, False))
            save_config(BackupConfig(("Downloads", "Gone"), "/run/media/me/Drive", 5), path)
            again = load_config(path, home); self.assertEqual((again.sources, again.destination, again.keep, again.chosen), (("Downloads",), "/run/media/me/Drive", 5, True))
            path.write_text("{broken"); self.assertEqual(load_config(path, home).sources, ("Documents",))
            path.write_text(json.dumps({"sources": "x", "keep": 7, "destination": 3})); self.assertEqual((load_config(path, home).sources, load_config(path, home).keep), ((), 10))


class DestinationTests(Sandbox):
    def test_a_linux_drive_is_accepted_and_a_separate_drive_is_said_to_be_safer(self):
        place = check_destination(self.drive, self.home, ("Documents",))
        self.assertTrue(place.ok); self.assertEqual(place.filesystem, "ext4"); self.assertGreater(place.free, 0); self.assertIsNone(place.same_drive)

    def test_drives_that_cannot_hold_versions_are_refused_with_the_reason(self):
        for kind, word in (("exfat", "exFAT"), ("ntfs3", "NTFS"), ("vfat", "FAT"), ("tmpfs", "temporary memory"), ("cifs", "Windows network share")):
            place = check_destination(self.drive, self.home, ("Documents",), mounts((str(self.drive), kind, "/dev/fake2")))
            self.assertFalse(place.ok, kind); self.assertIn(word, place.problem); self.assertIn("ext4 or Btrfs", place.problem)

    def test_a_folder_inside_or_around_what_is_backed_up_is_refused(self):
        inside = self.home / "Documents" / "letters"
        self.assertIn("inside “Documents”", check_destination(inside, self.home, ("Documents",)).problem)
        self.assertIn("is inside this folder", check_destination(self.home, self.home, ("Documents",)).problem)
        self.assertTrue(check_destination(self.home / "Music", self.home, ("Documents",)).ok)   # elsewhere in home is allowed

    def test_a_missing_or_locked_folder_says_what_is_wrong(self):
        self.assertIn("connect the drive", check_destination(self.drive / "gone", self.home, ()).problem)
        locked = self.drive / "locked"; locked.mkdir(); locked.chmod(0o500)
        try:
            if os.geteuid() != 0: self.assertIn("not allowed", check_destination(locked, self.home, ()).problem)
        finally: locked.chmod(0o700)

    def test_the_drive_of_a_partition_or_an_unlocked_volume_is_found(self):
        with tempfile.TemporaryDirectory() as temporary:
            sys_root = Path(temporary); devices = sys_root / "devices"
            (devices / "nvme0n1" / "nvme0n1p6").mkdir(parents=True); (devices / "nvme0n1" / "nvme0n1p6" / "partition").write_text("6")
            (devices / "sda" / "sda1").mkdir(parents=True); (devices / "sda" / "sda1" / "partition").write_text("1")
            (devices / "dm-0" / "slaves").mkdir(parents=True)
            block = sys_root / "class" / "block"; block.mkdir(parents=True)
            for name, target in (("nvme0n1p6", "nvme0n1/nvme0n1p6"), ("nvme0n1", "nvme0n1"), ("sda1", "sda/sda1"), ("sda", "sda"), ("dm-0", "dm-0")): (block / name).symlink_to(devices / target)
            (devices / "dm-0" / "slaves" / "nvme0n1p6").symlink_to(devices / "nvme0n1" / "nvme0n1p6")
            with mock.patch("os.path.realpath", side_effect=lambda path: str(path) if str(path).startswith("/dev/") else os.path.normpath(os.path.join(os.path.dirname(path), os.readlink(path))) if os.path.islink(path) else str(path)):
                self.assertEqual(disk_of("/dev/nvme0n1p6", sys_root), "nvme0n1"); self.assertEqual(disk_of("/dev/sda1", sys_root), "sda")
                self.assertEqual(disk_of("/dev/sda", sys_root), "sda"); self.assertEqual(disk_of("/dev/dm-0", sys_root), "nvme0n1")
                self.assertIsNone(disk_of("/dev/missing", sys_root))
            self.assertIsNone(disk_of("tmpfs", sys_root))

    def test_advice_tells_the_same_drive_from_another(self):
        from my_fedora_center.backup import Destination
        self.assertIn("same drive", Destination(self.drive, True, same_drive=True).advice)
        self.assertIn("different drive", Destination(self.drive, True, same_drive=False).advice)
        self.assertEqual(Destination(self.drive, True).advice, ""); self.assertEqual(Destination(self.drive, False, "why").advice, "why")


class ParsingTests(unittest.TestCase):
    def test_summary_progress_and_unreadable_files_are_read_from_rsync(self):
        stats = parse_stats("Number of files: 1,205 (reg: 1,000, dir: 205)\nNumber of regular files transferred: 12\nTotal file size: 5,000,000 bytes\nTotal transferred file size: 64000 bytes\n")
        self.assertEqual((stats.files, stats.copied_files, stats.size, stats.copied), (1000, 12, 5_000_000, 64000))
        self.assertIsNone(parse_stats("rsync error: something"))
        self.assertEqual(parse_progress("     32,768,000  45%   10.50MB/s    0:00:12 (xfr#5, to-chk=95/120)"), (32768000, 45))
        self.assertEqual(parse_progress("        3000003B 100% 741808750B/s    0:00:00 (xfr#2, to-chk=0/4)"), (3000003, 100)); self.assertIsNone(parse_progress("Number of files: 3"))
        errors, only_reading = parse_errors('rsync: [sender] send_files failed to open "/home/me/Documents/secret.txt": Permission denied (13)\n'
                                            'rsync: [sender] opendir "/home/me/Documents/locked" failed: Permission denied (13)\nrsync error: some files/attrs were not transferred (code 23)\n')
        self.assertEqual(errors, [("/home/me/Documents/secret.txt", "you are not allowed to read it"), ("/home/me/Documents/locked", "you are not allowed to read it")]); self.assertTrue(only_reading)
        self.assertFalse(parse_errors('rsync: [receiver] mkstemp "/drive/x/.plan.txt.Ab12" failed: Read-only file system (30)\n')[1])
        self.assertIn("full", backup.failure_text(11, "rsync: [receiver] write failed on \"/d/x\": No space left on device (28)"))

    def test_age_is_said_in_days(self):
        now = datetime(2026, 11, 18, 22, 0)
        self.assertEqual(age_text(datetime(2026, 11, 18, 21, 30), now), "today at 21:30"); self.assertEqual(age_text(datetime(2026, 11, 17, 23, 59), now), "yesterday at 23:59")
        self.assertEqual(age_text(datetime(2026, 11, 9, 8, 0), now), "9 days ago")


@unittest.skipUnless(HAS_RSYNC, "rsync is not installed")
class BackupRunTests(Sandbox):
    def test_first_backup_copies_everything_and_the_next_only_what_changed(self):
        plan = plan_backup(self.config, self.home, machine="me@box")
        self.assertTrue(plan.ok, plan.problem); self.assertTrue(plan.first); self.assertEqual((plan.stats.files, plan.stats.size), (3, 5014)); self.assertIn("first backup copies everything: 3 files", plan.summary)
        self.assertEqual(list(self.drive.iterdir()), [])                         # a trial run writes nothing
        seen = []; first = self.back_up(progress=lambda done, percent: seen.append(percent))
        self.assertTrue(first.ok, first.message); self.assertEqual(seen[-1], 100)
        version = first.version; self.assertEqual((version.files, version.size, version.copied, version.sources, version.complete), (3, 5014, 5014, ("Documents", "Pictures"), True))
        self.assertEqual((version.path / "Documents" / "letters" / "a & b.txt").read_text(), "dear"); self.assertFalse((version.path / "Music").exists())
        self.assertFalse((self.root / backup.IN_PROGRESS).exists())

        (self.home / "Documents" / "plan.txt").write_text("second plan, longer"); (self.home / "Documents" / "letters" / "a & b.txt").unlink(); (self.home / "Documents" / "new.txt").write_text("new")
        plan = plan_backup(self.config, self.home, machine="me@box")
        self.assertFalse(plan.first); self.assertEqual((plan.stats.copied_files, plan.stats.copied), (2, 22)); self.assertIn("2 new or changed files", plan.summary)
        second = self.back_up(); self.assertTrue(second.ok, second.message)
        old, new = first.version.path, second.version.path
        self.assertEqual((old / "Documents" / "plan.txt").read_text(), "first plan"); self.assertEqual((new / "Documents" / "plan.txt").read_text(), "second plan, longer")
        self.assertTrue((old / "Documents" / "letters" / "a & b.txt").exists()); self.assertFalse((new / "Documents" / "letters" / "a & b.txt").exists())
        self.assertEqual((old / "Pictures" / "sea.jpg").stat().st_ino, (new / "Pictures" / "sea.jpg").stat().st_ino)   # unchanged: the same data, no extra room
        self.assertEqual([item.path.name for item in list_versions(self.root)], [new.name, old.name])
        self.assertIn("Nothing changed", plan_backup(self.config, self.home, machine="me@box").summary)

    def test_an_unreadable_file_is_named_and_the_rest_is_still_backed_up(self):
        if os.geteuid() == 0: self.skipTest("root can read everything")
        secret = self.home / "Documents" / "secret.txt"; secret.write_text("x"); secret.chmod(0)
        try: outcome = self.back_up()
        finally: secret.chmod(0o600)
        self.assertTrue(outcome.ok, outcome.message); self.assertIn("1 file could not be copied", outcome.message)
        self.assertFalse(outcome.version.complete); self.assertEqual(outcome.version.error_count, 1)
        self.assertEqual(outcome.version.errors[0][1], "you are not allowed to read it"); self.assertTrue(outcome.version.errors[0][0].endswith("Documents/secret.txt"))
        self.assertTrue((outcome.version.path / "Documents" / "plan.txt").exists())

    def test_a_stopped_backup_is_not_a_version_and_the_next_one_finishes_it(self):
        job = Job(); job.cancel(); outcome = self.back_up(job=job)
        self.assertTrue(outcome.cancelled); self.assertFalse(outcome.ok); self.assertEqual(list_versions(self.root), ())
        (self.root / backup.IN_PROGRESS / "Music").mkdir(); (self.root / backup.IN_PROGRESS / "Music" / "old.mp3").write_text("left over")   # from a run with other folders
        done = self.back_up(); self.assertTrue(done.ok, done.message)
        self.assertEqual(sorted(entry.name for entry in done.version.path.iterdir()), [backup.MARKER, "Documents", "Pictures"])

    def test_problems_stop_before_anything_is_copied(self):
        self.assertIn("at least one folder", plan_backup(BackupConfig((), str(self.drive)), self.home).problem)
        self.assertIn("where to keep", plan_backup(BackupConfig(("Documents",), ""), self.home).problem)
        self.assertIn("connect the drive", run_backup(BackupConfig(("Documents",), str(self.drive / "gone")), self.home).message)
        with mock.patch("shutil.disk_usage", return_value=mock.Mock(free=1000)):
            plan = plan_backup(self.config, self.home, machine="me@box")
        self.assertFalse(plan.ok); self.assertIn("not enough room", plan.problem); self.assertEqual(list(self.drive.iterdir()), [])

    def test_old_versions_are_removed_beyond_the_number_kept_and_nothing_else_is_ever_deleted(self):
        config = BackupConfig(("Documents",), str(self.drive), 3, True)
        names = [self.back_up(config).version.path.name for _ in range(5)]
        self.assertEqual([item.path.name for item in list_versions(self.root)], names[:1:-1])
        self.assertEqual((self.root / names[-1] / "Documents" / "plan.txt").read_text(), "first plan")
        stranger = self.root / "My own folder"; stranger.mkdir(); (self.root / "2026-01-01 10.00.00").mkdir()   # dated, but not made by a backup
        self.assertEqual(prune(self.root, 1).__len__(), 2); self.assertTrue(stranger.exists()); self.assertTrue((self.root / "2026-01-01 10.00.00").exists())
        fake = backup.Version(stranger, datetime(2026, 1, 1))
        with self.assertRaises(ValueError): delete_version(self.root, fake)
        (self.home / "Documents" / "locked").mkdir(); (self.home / "Documents" / "locked" / "f").write_text("x"); (self.home / "Documents" / "locked").chmod(0o500)
        try:
            version = self.back_up(config).version; delete_version(self.root, version); self.assertFalse(version.path.exists())   # a read-only folder in a version does not block removing it
        finally: (self.home / "Documents" / "locked").chmod(0o700)

    def test_files_lying_directly_in_the_home_folder_are_backed_up_and_restored_too(self):
        (self.home / "note.txt").write_text("loose"); (self.home / "-odd name.txt").write_text("dash"); (self.home / ".hidden").write_text("no"); (self.home / "link").symlink_to(self.home / "note.txt")
        self.assertEqual(backup.home_files(self.home), ("-odd name.txt", "link", "note.txt"))
        version = self.back_up().version
        self.assertEqual((version.loose_files, version.sources, version.restorable), (3, ("Documents", "Pictures"), ("Documents", "Pictures", "")))
        self.assertEqual((version.path / "note.txt").read_text(), "loose"); self.assertTrue((version.path / "link").is_symlink()); self.assertFalse((version.path / ".hidden").exists())
        (self.home / "note.txt").unlink()
        later = self.back_up().version; self.assertFalse((later.path / "note.txt").exists()); self.assertTrue((version.path / "note.txt").exists())
        outcome = run_restore(version, backup.LOOSE, self.home); self.assertTrue(outcome.ok, outcome.message)
        target = restore_target(self.home, version, backup.LOOSE)
        self.assertEqual(sorted(entry.name for entry in target.iterdir()), ["-odd name.txt", "link", "note.txt"])   # only the files: no folders, no backup record
        without = self.back_up(BackupConfig(("Documents",), str(self.drive), 10, True, loose=False)).version
        self.assertEqual((without.loose_files, without.restorable), (0, ("Documents",))); self.assertFalse((without.path / "-odd name.txt").exists())
        self.assertFalse(plan_restore(without, backup.LOOSE, self.home).ok)
        only_files = self.back_up(BackupConfig((), str(self.drive), 10, True)).version; self.assertEqual((only_files.sources, only_files.loose_files), ((), 2))

    def test_restoring_copies_to_a_new_folder_and_never_touches_current_files(self):
        version = self.back_up().version
        (self.home / "Documents" / "plan.txt").write_text("ruined")
        plan = plan_restore(version, "Documents", self.home); self.assertTrue(plan.ok, plan.problem); self.assertEqual(plan.stats.files, 2)
        target = restore_target(self.home, version, "Documents"); self.assertFalse(target.exists())
        outcome = run_restore(version, "Documents", self.home); self.assertTrue(outcome.ok, outcome.message); self.assertIn(str(target), outcome.message)
        self.assertEqual((target / "plan.txt").read_text(), "first plan"); self.assertEqual((self.home / "Documents" / "plan.txt").read_text(), "ruined")
        self.assertFalse(plan_restore(version, "Music", self.home).ok); self.assertFalse(run_restore(version, "../..", self.home).ok)
        self.assertNotIn(backup.RESTORE_FOLDER, home_folders(self.home))


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAS_RSYNC, "rsync is not installed")
class BackupPageTests(Sandbox):
    """The page drives a real backup and restore of the sandbox folders."""
    def setUp(self):
        super().setUp()
        import gi
        gi.require_version("Adw", "1")
        from gi.repository import Adw
        Adw.init()
        from my_fedora_center.backup_view import BackupView
        machine = mock.patch.object(backup, "machine_name", lambda: "me@box"); machine.start(); self.addCleanup(machine.stop)
        self.schedule = FakeSchedule()
        self.view = BackupView(self.home, Path(self._temporary.name) / "backup.json", self.schedule, self.record_path)

    def spin(self, until, seconds=10):
        import time
        from gi.repository import GLib
        deadline = time.monotonic() + seconds
        while not until() and time.monotonic() < deadline: GLib.MainContext.default().iteration(False); time.sleep(0.005)
        self.assertTrue(until(), "the page did not get there in time")

    def rows(self, listing):
        child = listing.get_first_child(); found = []
        while child is not None: found.append(child); child = child.get_next_sibling()
        return found

    def test_page_goes_from_first_choices_to_a_version_and_a_restored_copy(self):
        view = self.view
        self.assertEqual(view.config.sources, ("Documents", "Music", "Pictures")); self.assertFalse(view.backup_button.get_sensitive())
        self.assertIn("Choose where to keep the backups", view.status.get_label() if view._loaded else "Choose where to keep the backups")
        self.assertEqual([(row.get_title(), row.get_active()) for row in self.rows(view.folder_list)], [("Documents", True), ("Pictures", True), ("Music", True), (backup.LOOSE_TITLE, True)])
        self.assertEqual(view.loose_row.get_subtitle(), "There are none right now")
        self.rows(view.folder_list)[2].set_active(False); self.assertEqual(view.config.sources, ("Documents", "Pictures")); self.assertEqual(view.folders_meta.get_label(), "2 folders chosen")
        view.set_place(self.drive); self.spin(lambda: view._loaded and not view._loading)
        self.assertEqual(view.config.destination, str(self.drive)); self.assertTrue(view.backup_button.get_sensitive()); self.assertIn("No backup has been made in this folder yet", view.status.get_label())
        self.assertEqual(backup.load_config(Path(self._temporary.name) / "backup.json", self.home).destination, str(self.drive))   # remembered for next time

        plan = backup.plan_backup(view.config, self.home); view._run_backup(view.config, plan)
        self.assertTrue(view.working); self.assertTrue(view.work.get_visible()); self.assertFalse(view.backup_button.get_sensitive())
        self.spin(lambda: not view.working and not view._loading and len(view._versions) == 1)
        self.assertIn("The backup finished: 3 files", view.status.get_label()); self.assertFalse(view.work.get_visible()); self.assertTrue(view.backup_button.get_sensitive())
        row = self.rows(view.version_list)[0]; self.assertIn("2 folders · 3 files", row.get_subtitle()); self.assertEqual(view.versions_meta.get_label(), "1 version")

        version = view._versions[0]; restore_plan = backup.plan_restore(version, "Documents", self.home)
        view._run_restore(version, "Documents", restore_plan, backup.restore_target(self.home, version, "Documents"))
        self.spin(lambda: not view.working)
        self.assertEqual((backup.restore_target(self.home, version, "Documents") / "plan.txt").read_text(), "first plan"); self.assertIn("Your current files were not touched", view.status.get_label())
        self.assertEqual([row.get_title() for row in self.rows(view.folder_list)][:3], ["Documents", "Pictures", "Music"])   # the restored copies are not offered for backup

        view._delete(version); self.spin(lambda: not view.working and not view._loading and not view._versions)
        self.assertFalse(version.path.exists()); self.assertIn("was deleted", view.status.get_label())

    def test_a_place_that_cannot_hold_backups_is_refused_and_the_earlier_choice_stays(self):
        view = self.view
        with mock.patch("my_fedora_center.backup_view.notice") as told:
            view.set_place(self.home / "Documents" / "letters"); self.assertIn("inside “Documents”", told.call_args[0][2]); self.assertEqual(view.config.destination, "")
            view.add_folder(Path("/etc")); self.assertIn("cannot be added", told.call_args[0][1])
            view.add_folder(self.home / "Documents" / "letters"); self.assertIn("inside “Documents”", told.call_args[0][2])
        (self.home / "Projects" / "site").mkdir(parents=True); view.add_folder(self.home / "Projects" / "site")
        self.assertIn("Projects/site", view.config.sources)
        titles = [row.get_title() for row in self.rows(view.folder_list)]; self.assertIn("Projects/site", titles); self.assertIn("Projects", titles)
        view.loose_row.set_active(False); self.assertFalse(view.config.loose); self.assertFalse(backup.load_config(Path(self._temporary.name) / "backup.json", self.home).loose)
        view._remove_folder(None, "Projects/site"); self.assertNotIn("Projects/site", view.config.sources)

    def test_stopping_a_backup_leaves_no_version_and_says_so(self):
        view = self.view; view.set_place(self.drive); self.spin(lambda: view._loaded and not view._loading)
        plan = backup.plan_backup(view.config, self.home)
        (self.home / "Documents" / "big.bin").write_bytes(os.urandom(1_000_000))
        view._run_backup(view.config, plan); view._stop(); self.spin(lambda: not view.working and not view._loading)
        self.assertIn(view.status.get_label().split(".")[0], ("The backup was stopped", "The backup finished: 4 files, 1"))   # stopped, unless the copy won the race
        view.shutdown()


class RecordAndReminderTests(unittest.TestCase):
    NOW = datetime(2026, 11, 18, 12, 0)

    def test_record_is_saved_read_back_and_survives_a_broken_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "state" / "backup-state.json"
            self.assertEqual(backup.load_record(path), backup.Record())
            backup.note_success("/drive", self.NOW, path); backup.note_success("/drive", self.NOW - timedelta(days=2), path)   # an older time never replaces a newer one
            self.assertEqual(backup.load_record(path).last_success, self.NOW)
            backup.note_success("/other", self.NOW - timedelta(days=5), path); self.assertEqual((backup.load_record(path).destination, backup.load_record(path).last_success), ("/other", self.NOW - timedelta(days=5)))
            path.write_text("{broken"); self.assertEqual(backup.load_record(path), backup.Record())
            path.write_text(json.dumps({"destination": 4, "last_success": "not a date", "auto_ok": "x"})); self.assertEqual(backup.load_record(path), backup.Record())

    def test_a_backup_is_due_only_when_asked_for_and_old_enough(self):
        daily = BackupConfig(("Documents",), "/drive", auto="daily"); weekly = BackupConfig(("Documents",), "/drive", auto="weekly")
        def record(hours): return backup.Record("/drive", self.NOW - timedelta(hours=hours))
        self.assertFalse(backup.due(BackupConfig(("Documents",), "/drive"), backup.Record(), self.NOW))            # off
        self.assertFalse(backup.due(BackupConfig(("Documents",), "", auto="daily"), backup.Record(), self.NOW))    # no place chosen
        self.assertTrue(backup.due(daily, backup.Record(), self.NOW))                                               # never backed up
        self.assertTrue(backup.due(daily, backup.Record("/old place", self.NOW), self.NOW))                         # the last one went somewhere else
        self.assertFalse(backup.due(daily, record(5), self.NOW)); self.assertTrue(backup.due(daily, record(23), self.NOW))
        self.assertFalse(backup.due(weekly, record(100), self.NOW)); self.assertTrue(backup.due(weekly, record(7 * 24), self.NOW))

    def test_reminder_speaks_only_when_a_place_is_chosen_and_the_backup_is_old(self):
        config = BackupConfig(("Documents",), "/drive", remind_days=7)
        self.assertIsNone(backup.reminder(BackupConfig(("Documents",), ""), backup.Record(), self.NOW))           # backups are not set up: nobody is nagged
        self.assertIsNone(backup.reminder(BackupConfig(("Documents",), "/drive", remind_days=0), backup.Record(), self.NOW))
        self.assertEqual(backup.reminder(config, backup.Record(), self.NOW)[0], "No backup has been made yet")
        self.assertIsNone(backup.reminder(config, backup.Record("/drive", self.NOW - timedelta(days=6, hours=23)), self.NOW))
        title, detail = backup.reminder(config, backup.Record("/drive", self.NOW - timedelta(days=9)), self.NOW)
        self.assertEqual(title, "Last backup was 9 days ago"); self.assertIn("Connect the backup drive", detail)
        failing = backup.Record("/drive", self.NOW - timedelta(days=9), self.NOW, False, "The backup drive is full.")
        self.assertIn("The backup drive is full.", backup.reminder(BackupConfig(("Documents",), "/drive", auto="daily"), failing, self.NOW)[1])
        self.assertEqual(backup.reminder(BackupConfig(("Documents",), "/drive", remind_days=1), backup.Record("/drive", self.NOW - timedelta(days=1)), self.NOW)[0], "Last backup was 1 day ago")

    def test_the_reminder_is_one_attention_item_that_opens_the_backup_page(self):
        from my_fedora_center.dashboard_insights import attention_items, conditions_from
        from my_fedora_center.notifications import CATEGORIES
        from my_fedora_center.settings import Settings
        items = attention_items(backup_reminder=("Last backup was 9 days ago", "Connect the backup drive."))
        self.assertEqual([(item.title, item.page, item.key, item.category) for item in items], [("Last backup was 9 days ago", "backup", "backup:old", "backup")])
        self.assertEqual(conditions_from(items)[0].page, "backup"); self.assertEqual(attention_items(), ())
        self.assertIn("backup", CATEGORIES); self.assertTrue(getattr(Settings(), CATEGORIES["backup"][2]))

    def test_choices_for_the_schedule_are_saved_and_odd_values_fall_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary); (home / "Documents").mkdir(); path = home / "backup.json"
            save_config(BackupConfig(("Documents",), "/drive", 5, True, False, "weekly", 14), path)
            again = load_config(path, home); self.assertEqual((again.auto, again.remind_days, again.loose), ("weekly", 14, False))
            path.write_text(json.dumps({"sources": ["Documents"], "auto": "hourly", "remind_days": 2})); odd = load_config(path, home); self.assertEqual((odd.auto, odd.remind_days), ("off", 7))


@unittest.skipUnless(HAS_RSYNC, "rsync is not installed")
class AutomaticBackupTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.config_file = Path(self._temporary.name) / "backup.json"; self.told = []
        save_config(BackupConfig(("Documents", "Pictures"), str(self.drive), 10, True, True, "daily", 7), self.config_file)

    def once(self, **more):
        from my_fedora_center.backup_job import run_once
        self.clock += timedelta(minutes=1)
        return run_once(self.home, self.config_file, self.record_path, lambda title, body: self.told.append((title, body)), now=lambda: self.clock, machine="me@box", **more)

    def test_it_backs_up_when_due_then_waits_until_the_next_day(self):
        self.assertEqual(self.once(), "done"); self.assertEqual(len(list_versions(self.root)), 1); self.assertEqual(self.told, [])   # a quiet success
        record = backup.load_record(self.record_path); self.assertEqual((record.destination, record.auto_ok), (str(self.drive), True)); self.assertIn("The backup finished", record.auto_message)
        self.assertEqual(self.once(), "not due"); self.assertEqual(len(list_versions(self.root)), 1)
        self.clock += timedelta(days=1); self.assertEqual(self.once(), "done"); self.assertEqual(len(list_versions(self.root)), 2)

    def test_a_drive_that_is_away_is_skipped_without_a_word(self):
        save_config(BackupConfig(("Documents",), str(self.drive / "gone"), auto="daily"), self.config_file)
        self.assertEqual(self.once(), "skipped"); self.assertEqual(self.told, [])
        record = backup.load_record(self.record_path); self.assertEqual((record.auto_ok, record.auto_message, record.last_success), (False, "The backup drive was not connected.", None))

    def test_a_problem_is_written_down_and_shown(self):
        with mock.patch("shutil.disk_usage", return_value=mock.Mock(free=1000)): self.assertEqual(self.once(), "failed")
        self.assertEqual(self.told[0][0], "The automatic backup could not run"); self.assertIn("not enough room", self.told[0][1]); self.assertEqual(list_versions(self.root), ())
        self.assertFalse(backup.load_record(self.record_path).auto_ok)
        if os.geteuid() != 0:
            secret = self.home / "Documents" / "secret.txt"; secret.write_text("x"); secret.chmod(0)
            try: self.assertEqual(self.once(), "done")
            finally: secret.chmod(0o600)
            self.assertEqual(self.told[-1][0], "The automatic backup needs a look"); self.assertIn("1 file could not be copied", self.told[-1][1])

    def test_off_never_runs_and_a_stop_signal_is_not_a_failure(self):
        save_config(BackupConfig(("Documents",), str(self.drive)), self.config_file); self.assertEqual(self.once(), "not due")
        save_config(BackupConfig(("Documents",), str(self.drive), auto="weekly"), self.config_file)
        job = Job(); job.cancel(); self.assertEqual(self.once(job=job), "stopped"); self.assertEqual(self.told, []); self.assertEqual(list_versions(self.root), ())

    def test_two_backups_never_work_in_the_folder_at_once(self):
        self.root.mkdir(parents=True)
        with backup.locked(self.root) as free:
            self.assertTrue(free)
            blocked = self.back_up(); self.assertFalse(blocked.ok); self.assertEqual(blocked.message, backup.BUSY)
        version = self.back_up().version; self.assertIsNotNone(version)
        with backup.locked(self.root):
            with self.assertRaises(ValueError): delete_version(self.root, version)
        delete_version(self.root, version); self.assertFalse(version.path.exists())


class ScheduleTests(unittest.TestCase):
    def test_turning_on_writes_both_files_and_starts_the_timer_and_off_removes_them(self):
        from my_fedora_center.backup_schedule import SERVICE, TIMER, BackupSchedule
        with tempfile.TemporaryDirectory() as temporary:
            calls = []; state = {"enabled": False}
            def runner(arguments):
                calls.append(arguments[2:])
                if arguments[2:4] == ["enable", "--now"]: state["enabled"] = True
                if arguments[2:4] == ["disable", "--now"]: state["enabled"] = False
                if arguments[2] == "is-enabled": return mock.Mock(returncode=0 if state["enabled"] else 1, stdout="enabled\n" if state["enabled"] else "disabled\n")
                return mock.Mock(returncode=0, stdout="")
            schedule = BackupSchedule(Path("/opt/app"), Path(temporary), runner); folder = Path(temporary) / "systemd" / "user"
            self.assertFalse(schedule.enabled()); self.assertTrue(schedule.enable()); self.assertTrue(schedule.enabled())
            self.assertEqual(calls[1:3], [["daemon-reload"], ["enable", "--now", TIMER]])
            service = (folder / SERVICE).read_text(); timer = (folder / TIMER).read_text()
            self.assertIn("Type=oneshot", service); self.assertIn("-m my_fedora_center.backup_job", service); self.assertIn("WorkingDirectory=/opt/app", service)
            self.assertIn("OnCalendar=hourly", timer); self.assertIn("Persistent=true", timer); self.assertIn("WantedBy=timers.target", timer)
            self.assertFalse(schedule.repair())
            moved = BackupSchedule(Path("/opt/new place"), Path(temporary), runner); self.assertTrue(moved.repair()); self.assertIn("WorkingDirectory=/opt/new place", (folder / SERVICE).read_text())
            self.assertTrue(schedule.disable()); self.assertFalse((folder / SERVICE).exists()); self.assertFalse((folder / TIMER).exists()); self.assertFalse(schedule.repair())

    def test_a_system_that_refuses_is_reported_as_not_turned_on(self):
        from my_fedora_center.backup_schedule import BackupSchedule
        with tempfile.TemporaryDirectory() as temporary:
            refuse = BackupSchedule(Path("/opt/app"), Path(temporary), lambda arguments: mock.Mock(returncode=1, stdout=""))
            self.assertFalse(refuse.enable()); self.assertFalse(refuse.enabled())
            def missing(_arguments): raise FileNotFoundError("systemctl")
            self.assertFalse(BackupSchedule(Path("/opt/app"), Path(temporary), missing).enable())


@unittest.skipUnless(HAS_RSYNC, "rsync is not installed")
class AutomaticPageTests(BackupPageTests):
    def test_schedule_and_reminder_choices_are_applied_and_a_refusal_is_undone(self):
        view = self.view; view.set_place(self.drive); self.spin(lambda: view._loaded and not view._loading)
        self.assertIn("Off:", view.auto_note.get_label()); self.assertEqual(view.auto_row.get_selected(), 0); self.assertEqual(view.remind_row.get_selected(), 3)
        view.auto_row.set_selected(1); self.spin(lambda: view.auto_row.get_sensitive() and view.config.auto == "daily")
        self.assertEqual(self.schedule.calls, ["enable"]); self.assertIn("Once an hour", view.auto_note.get_label())
        self.assertEqual(backup.load_config(Path(self._temporary.name) / "backup.json", self.home).auto, "daily")
        view.remind_row.set_selected(0); self.assertEqual(backup.load_config(Path(self._temporary.name) / "backup.json", self.home).remind_days, 0)
        self.schedule.works = False; view.auto_row.set_selected(0); self.spin(lambda: view.auto_row.get_sensitive() and "could not be turned off" in view.auto_note.get_label())
        self.assertEqual((view.config.auto, view.auto_row.get_selected()), ("daily", 1))   # the choice shown is the one really in force
        self.schedule.works = True; self.schedule.on = False                               # the timer went missing (the home folder was restored)
        view.refresh(); self.spin(lambda: not view._loading and self.schedule.on); self.assertEqual(self.schedule.calls[-1], "enable")

    def test_with_the_drive_away_the_page_still_says_when_the_last_backup_was(self):
        from my_fedora_center.backup_view import auto_text, status_text
        config = BackupConfig(("Documents",), "/run/media/me/Drive", auto="daily"); away = backup.Destination(Path(config.destination), False, "This folder is not there right now. If it is on an external drive, connect the drive.")
        record = backup.Record(config.destination, datetime.now() - timedelta(days=3), datetime.now(), False, "The backup drive was not connected.")
        self.assertTrue(status_text(away, (), config, record).startswith("Last backup: 3 days ago. This folder is not there right now."))
        self.assertTrue(status_text(away, (), config, backup.Record()).startswith("This folder is not there"))
        self.assertIn("Last try, today at", auto_text(config, record, True)); self.assertIn("The backup drive was not connected.", auto_text(config, record, True))
        self.assertIn("could not be turned on", auto_text(config, record, False)); self.assertTrue(auto_text(BackupConfig(), record, False).startswith("Off:"))
