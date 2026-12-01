from pathlib import Path
import tempfile
import threading
import unittest

from my_fedora_center.startup_apps import StartupCollector


def desktop(name: str, extra: str = "") -> str:
    return f"[Desktop Entry]\nType=Application\nName={name}\nExec=/usr/bin/example\n{extra}"


class StartupAppTests(unittest.TestCase):
    def _collector(self, root: Path) -> tuple[StartupCollector, Path, Path]:
        user = root / "user"; system = root / "system"
        (user / "autostart").mkdir(parents=True); (system / "autostart").mkdir(parents=True)
        return StartupCollector(home=root, config_home=user, config_dirs=(system,), desktop="GNOME"), user / "autostart", system / "autostart"

    def test_user_entry_overrides_same_system_filename_and_hidden_disables_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            collector, user, system = self._collector(Path(temporary))
            (system / "demo.desktop").write_text(desktop("System Demo"))
            (user / "demo.desktop").write_text(desktop("User Override", "Hidden=true\n"))
            scan = collector.scan()
            self.assertEqual(len(scan.entries), 1)
            self.assertEqual((scan.entries[0].name, scan.entries[0].source, scan.entries[0].state), ("User Override", "Added by you or one of your apps", "Disabled"))

    def test_gnome_visibility_conditions_delay_tryexec_and_nodisplay_are_classified_honestly(self):
        with tempfile.TemporaryDirectory() as temporary:
            collector, user, _system = self._collector(Path(temporary))
            (user / "kde.desktop").write_text(desktop("KDE only", "OnlyShowIn=KDE;\n"))
            (user / "condition.desktop").write_text(desktop("Conditional", "AutostartCondition=GSettings org.example enabled\nX-GNOME-Autostart-Delay=8\n"))
            (user / "try.desktop").write_text(desktop("Try only", "TryExec=missing-command\nNoDisplay=true\n"))
            entries = {entry.filename: entry for entry in collector.scan().entries}
            self.assertEqual(entries["kde.desktop"].state, "Not applicable to this desktop")
            self.assertEqual((entries["condition.desktop"].state, entries["condition.desktop"].delay_seconds), ("Condition not verified", 8))
            self.assertEqual(entries["try.desktop"].state, "Condition not verified")
            self.assertEqual(entries["try.desktop"].try_exec, "missing-command")

    def test_disabled_gnome_setting_invalid_files_and_symlinks_do_not_execute_or_escape_roots(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector, user, _system = self._collector(root)
            (user / "off.desktop").write_text(desktop("Off", "X-GNOME-Autostart-enabled=false\n"))
            (user / "invalid.desktop").write_text("not a desktop entry")
            outside = root / "outside.desktop"; outside.write_text(desktop("Outside"))
            (user / "link.desktop").symlink_to(outside)
            entries = {entry.filename: entry for entry in collector.scan().entries}
            self.assertEqual(entries["off.desktop"].state, "Disabled")
            self.assertEqual(entries["invalid.desktop"].state, "Invalid or unavailable")
            self.assertEqual(entries["link.desktop"].state, "Invalid or unavailable")

    def test_missing_directories_and_cancelled_scan_are_safe_empty_states(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector = StartupCollector(home=root, config_home=root / "missing", config_dirs=(), desktop="GNOME")
            self.assertEqual(collector.scan().entries, ())
            cancelled = threading.Event(); cancelled.set()
            self.assertIn("cancelled", collector.scan(cancelled).messages[0])


class DescribedTests(unittest.TestCase):
    def test_a_description_without_a_full_stop_does_not_run_into_the_next_sentence(self):
        from my_fedora_center.startup_apps_view import described
        self.assertEqual(described("Event and task notifications", "Starts when you log in."), "Event and task notifications. Starts when you log in.")
        self.assertEqual(described("Keeps files in step.", "Starts when you log in."), "Keeps files in step. Starts when you log in.")
        self.assertEqual(described(None, "Starts when you log in."), "No description available. Starts when you log in.")
        self.assertEqual(described("  ", "x"), "No description available. x")
