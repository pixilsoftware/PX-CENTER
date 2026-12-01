from pathlib import Path
import os
import tempfile
import threading
from types import SimpleNamespace
import stat
from unittest.mock import patch
import unittest

from my_fedora_center.storage_cleanup import StorageCollector, format_bytes


class StorageCollectorTests(unittest.TestCase):
    def test_main_filesystem_measurement_uses_used_and_available_blocks(self):
        values = os.statvfs_result((4096, 4096, 100, 25, 20, 0, 0, 0, 0, 255))
        space = StorageCollector(statvfs=lambda _path: values).main_storage()
        self.assertEqual((space.total_bytes, space.used_bytes, space.available_bytes), (409600, 327680, 81920))
        self.assertEqual(space.used_percent, 80)
        self.assertEqual(format_bytes(space.available_bytes), "81.9 kB")

    def test_directory_scan_counts_metadata_without_following_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "one").write_bytes(b"1234")
            (root / "nested").mkdir()
            (root / "nested" / "two").write_bytes(b"123456")
            outside = root.parent / "outside-storage-test"
            outside.write_bytes(b"x" * 100)
            (root / "linked-outside").symlink_to(outside)
            result = StorageCollector(home=root)._scan_location("Test", "User files", root, "Test location.", None)
            self.assertEqual(result.state, "ready")
            self.assertEqual(result.bytes_used, 10)
            outside.unlink()

    def test_permission_and_bounded_scans_report_non_exact_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "one").write_bytes(b"1")
            (root / "two").write_bytes(b"2")
            partial = StorageCollector(home=root, max_entries=1)._scan_location("Test", "User files", root, "Test.", None)
            self.assertEqual(partial.state, "partial")
            denied = StorageCollector(home=root, lstat=lambda _path: (_ for _ in ()).throw(PermissionError()))._scan_location("Test", "User files", root, "Test.", None)
            self.assertEqual(denied.state, "permission_denied")

    def test_cancelled_scan_is_marked_partial_not_exact(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "one").write_bytes(b"1")
            cancelled = threading.Event(); cancelled.set()
            result = StorageCollector(home=root)._scan_location("Test", "User files", root, "Test.", cancelled)
            self.assertEqual(result.state, "partial")
            self.assertIn("stopped", result.detail)

    def test_cache_review_measures_and_sorts_immediate_folders_without_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            cache = home / ".cache"; cache.mkdir()
            (cache / "small").mkdir(); (cache / "small" / "data").write_bytes(b"123")
            (cache / "large").mkdir(); (cache / "large" / "data").write_bytes(b"123456789")
            outside = home / "outside"; outside.write_bytes(b"x" * 100)
            (cache / "outside-link").symlink_to(outside)
            review = StorageCollector(home=home).review_cache()
            self.assertEqual([item.name for item in review.items], ["large", "small", "outside-link"])
            self.assertEqual(review.total_bytes, 12)
            self.assertEqual(review.state, "partial")
            self.assertEqual(review.items[-1].item_type, "Symbolic link")

    def test_cache_drilldown_stays_inside_selected_cache_and_trash_lists_items(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            cache = home / ".cache"; cache.mkdir()
            child = cache / "app"; child.mkdir(); (child / "asset").write_bytes(b"1234")
            trash = home / ".local" / "share" / "Trash" / "files"; trash.mkdir(parents=True)
            (trash / "old-file").write_bytes(b"12345")
            collector = StorageCollector(home=home)
            drill = collector.review_children(child, "User Cache · app", allowed_root=cache)
            self.assertEqual(drill.state, "ready")
            self.assertEqual(drill.items[0].name, "asset")
            self.assertEqual(drill.total_bytes, 4)
            outside = collector.review_children(home, "Outside", allowed_root=cache)
            self.assertEqual(outside.state, "unavailable")
            trash_review = collector.review_trash()
            self.assertEqual(trash_review.items[0].name, "old-file")
            self.assertEqual(trash_review.items[0].item_type, "File")
            self.assertEqual(trash_review.total_bytes, 5)

    def test_cross_filesystem_folder_is_not_traversed(self):
        class Entry:
            name = "mounted"
            path = "/safe/mounted"

            def stat(self, follow_symlinks=False):
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=2, st_size=0, st_ino=1)

        class Entries:
            def __enter__(self):
                return iter([Entry()])

            def __exit__(self, *_args):
                return False

        collector = StorageCollector(
            lstat=lambda _path: SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=1),
            scandir=lambda _path: Entries(),
        )
        review = collector.review_children(Path("/safe"), "Test")
        self.assertEqual(review.state, "partial")
        self.assertIsNone(review.items[0].bytes_used)
        self.assertIn("On another drive", review.items[0].detail)

    def test_only_explicit_regular_local_trash_files_are_eligible_and_deleted(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(temporary) / ".local" / "share")}):
            home = Path(temporary)
            files = home / ".local" / "share" / "Trash" / "files"; info = files.parent / "info"
            files.mkdir(parents=True); info.mkdir()
            (files / "one").write_bytes(b"123")
            (files / "folder").mkdir()
            (files / "linked").symlink_to(files / "one")
            (info / "one.trashinfo").write_text("[Trash Info]\n")
            collector = StorageCollector(home=home)
            targets = collector.trash_targets(collector.review_trash())
            self.assertEqual([target.name for target in targets], ["one"])
            result = collector.delete_trash_targets(targets)
            self.assertEqual(result[0].state, "deleted")
            self.assertFalse((files / "one").exists())
            self.assertFalse((info / "one.trashinfo").exists())
            self.assertTrue((files / "folder").is_dir())
            self.assertTrue((files / "linked").is_symlink())

    def test_stale_or_invalid_targets_are_skipped_and_failures_are_reported(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(temporary) / ".local" / "share")}):
            home = Path(temporary)
            files = home / ".local" / "share" / "Trash" / "files"; files.mkdir(parents=True)
            (files / "stale").write_bytes(b"old")
            collector = StorageCollector(home=home)
            target = collector.trash_targets(collector.review_trash())[0]
            (files / "stale").unlink(); (files / "stale").write_bytes(b"replacement")
            self.assertEqual(collector.delete_trash_targets((target,))[0].state, "skipped")
            invalid = type(target)("../outside", target.device, target.inode, target.size_bytes)
            self.assertEqual(collector.delete_trash_targets((invalid,))[0].state, "skipped")
            fresh = collector.trash_targets(collector.review_trash())[0]
            with patch("my_fedora_center.storage_cleanup.os.unlink", side_effect=PermissionError("denied")):
                self.assertEqual(collector.delete_trash_targets((fresh,))[0].state, "failed")

    def test_empty_and_multiple_trash_selections_do_not_touch_unselected_files(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(temporary) / ".local" / "share")}):
            home = Path(temporary)
            files = home / ".local" / "share" / "Trash" / "files"; files.mkdir(parents=True)
            (files / "first").write_bytes(b"1"); (files / "second").write_bytes(b"22"); (files / "keep").write_bytes(b"333")
            collector = StorageCollector(home=home)
            self.assertEqual(collector.delete_trash_targets(()), ())
            targets = collector.trash_targets(collector.review_trash())
            chosen = tuple(target for target in targets if target.name != "keep")
            results = collector.delete_trash_targets(chosen)
            self.assertEqual([result.state for result in results], ["deleted", "deleted"])
            self.assertTrue((files / "keep").exists())

    def test_partial_deletion_and_missing_metadata_are_reported(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(temporary) / ".local" / "share")}):
            home = Path(temporary)
            files = home / ".local" / "share" / "Trash" / "files"; files.mkdir(parents=True)
            (files / "changed").write_bytes(b"old"); (files / "valid").write_bytes(b"ok")
            collector = StorageCollector(home=home)
            targets = collector.trash_targets(collector.review_trash())
            (files / "changed").unlink(); (files / "changed").write_bytes(b"new")
            results = collector.delete_trash_targets(targets)
            self.assertEqual({result.state for result in results}, {"deleted", "skipped"})
            self.assertTrue(any("metadata directory was unavailable" in result.detail for result in results))


class ExploreBySizeTests(unittest.TestCase):
    """Exploring every folder by size: parts of the same partition count, system-made folders are not a gap."""

    MOUNTS = ("45 1 0:37 /root / rw shared:1 - btrfs /dev/nvme0n1p6 rw\n54 45 0:27 / /proc rw shared:13 - proc proc rw\n"
              "64 45 0:37 /home /home rw shared:167 - btrfs /dev/nvme0n1p6 rw\n59 45 259:3 / /boot rw shared:157 - ext4 /dev/nvme0n1p5 rw\n"
              "366 55 8:1 / /run/media/sam/META\\040Storage rw shared:678 - fuseblk /dev/sda1 rw\nbroken line\n")

    def test_where_a_folder_really_is(self):
        from my_fedora_center.storage_cleanup import drive_kind, mount_of, parse_mounts
        mounts = parse_mounts(self.MOUNTS)
        self.assertEqual(len(mounts), 5); self.assertIn(("/run/media/sam/META Storage", "fuseblk", "/dev/sda1"), mounts)
        self.assertEqual(mount_of(Path("/home/sam/Documents"), mounts)[0], "/home"); self.assertEqual(mount_of(Path("/homework"), mounts)[0], "/")
        root = Path("/")
        self.assertEqual([drive_kind(Path(place), root, mounts) for place in ("/home", "/home/sam", "/proc", "/boot", "/run/media/sam/META Storage")],
                         ["same", "same", "none", "other", "other"])
        self.assertEqual(drive_kind(Path("/home"), root, ()), "other")   # nothing known: never counted by guesswork

    def test_the_trail_and_real_folders_are_measured_one_level_at_a_time(self):
        from my_fedora_center.storage_cleanup import StorageCollector
        from my_fedora_center.storage_view import explore_title
        self.assertEqual(explore_title(Path("/home/sam/Projects/site"), Path("/home/sam"), "Home folder"), "Home folder › Projects › site")
        self.assertEqual(explore_title(Path("/"), Path("/"), "Whole drive"), "Whole drive")
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "Videos" / "trip").mkdir(parents=True); (home / "Videos" / "trip" / "a.mp4").write_bytes(b"x" * 5000); (home / "Videos" / "b.mp4").write_bytes(b"x" * 3000)
            (home / ".cache").mkdir(); (home / ".cache" / "c").write_bytes(b"x" * 2000); (home / "notes.txt").write_bytes(b"x" * 100)
            collector = StorageCollector(home, max_entries=1000)
            top = collector.review_children(home, "Home folder", allowed_root=home, kind_of=lambda path: "other")
            self.assertEqual([(item.name, item.bytes_used) for item in top.items], [("Videos", 8000), (".cache", 2000), ("notes.txt", 100)]); self.assertEqual(top.total_bytes, 10100)
            inside = collector.review_children(home / "Videos", "Home folder › Videos", allowed_root=home)
            self.assertEqual([(item.name, item.bytes_used) for item in inside.items], [("trip", 5000), ("b.mp4", 3000)])
            self.assertEqual(collector.review_children(home.parent, "Outside", allowed_root=home).state, "unavailable")   # never above where exploring began
