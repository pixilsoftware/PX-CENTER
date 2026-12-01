import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from my_fedora_center.task_panel import CHANGES, ChangeLock, TaskPanel
from my_fedora_center.update_installer import Step


class ChangeLockTests(unittest.TestCase):
    def test_one_change_at_a_time(self):
        lock = ChangeLock()
        self.assertTrue(lock.begin("Installing updates")); self.assertFalse(lock.begin("Removing kernels"))
        self.assertEqual(lock.current, "Installing updates"); lock.end(); self.assertTrue(lock.begin("Removing kernels"))


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class TaskPanelTests(unittest.TestCase):
    def test_a_second_change_is_refused_with_a_reason_and_a_failing_task_never_sticks(self):
        Adw.init()
        class Broken:
            def run(self, *_args, **_kwargs): raise PermissionError("state folder is read-only")
        panel = TaskPanel(Broken())
        self.assertTrue(CHANGES.begin("Installing updates"))
        try:
            self.assertFalse(panel.run("Remove kernels", [Step("x", ("true",))]))
            self.assertIn("Installing updates", panel.title.get_label()); self.assertFalse(panel.running)
        finally:
            CHANGES.end()
        from gi.repository import GLib
        import time
        self.assertTrue(panel.run("Remove kernels", [Step("x", ("true",))]))
        deadline = time.monotonic() + 5
        while panel.running and time.monotonic() < deadline: GLib.MainContext.default().iteration(False)
        self.assertFalse(panel.running); self.assertIsNone(CHANGES.current)  # the error was reported and the lock released
        self.assertIn("Stopped unexpectedly", panel.line.get_label())

    def test_stop_is_offered_only_for_a_flatpak_step_and_a_quiet_step_is_explained(self):
        import time
        Adw.init()
        class Installer:
            stopped = 0
            def stop(self): self.stopped += 1; return True
        panel = TaskPanel(Installer()); steps = [Step("Fedora packages", ("pkexec", "dnf5", "upgrade")), Step("Flatpak applications", ("flatpak", "update"))]
        from my_fedora_center.update_installer import InstallResult, ProgressTracker, StepResult
        panel.running = True; panel._steps = steps; panel.tracker = ProgressTracker(steps=2); panel._lines = 0
        panel._step(0, "Fedora packages", 2); self.assertFalse(panel.stop.get_visible())
        panel._say_if_quiet(time.monotonic() + 50); self.assertIn("Waiting for your password", panel.line.get_label())
        panel._log("Updating and loading repositories:"); self.assertEqual(panel.line.get_label(), "Reading package information…")   # news replaces the explanation
        panel._say_if_quiet(time.monotonic() + 400); self.assertIn("cannot be stopped safely", panel.line.get_label())
        panel._step(1, "Flatpak applications", 2); self.assertTrue(panel.stop.get_visible())
        panel._say_if_quiet(time.monotonic() + 400); self.assertIn("Stop button", panel.line.get_label())
        panel.stop.emit("clicked"); self.assertEqual(panel.installer.stopped, 1); self.assertEqual(panel.stop.get_label(), "Stopping…"); self.assertFalse(panel.stop.get_sensitive())
        self.assertTrue(CHANGES.begin("test")); panel._finished(InstallResult([StepResult("Flatpak applications", False, "Stopped.")], stopped=True), None, None)
        self.assertEqual(panel.title.get_label(), "Stopped."); self.assertFalse(panel.stop.get_visible()); self.assertIsNone(CHANGES.current)


# These tests are about this app's own changes. Package work that happens to be running on the computer the tests run on
# (someone updating in a terminal) must not decide whether they pass, so nothing is looked for outside.
def setUpModule():
    from my_fedora_center import outside_changes
    global _real_find
    _real_find = outside_changes.find; outside_changes.find = lambda *_args, **_kwargs: None
    from my_fedora_center import task_panel
    task_panel.CHANGES.stop_watching()   # a page built by an earlier test may have left the app-wide watcher running


def tearDownModule():
    from my_fedora_center import outside_changes
    outside_changes.find = _real_find


if __name__ == "__main__":
    unittest.main()


class FinishedTaskTests(unittest.TestCase):
    def test_a_finished_task_is_announced_only_when_the_person_is_elsewhere(self):
        from my_fedora_center.task_panel import should_announce
        self.assertTrue(should_announce(False, True)); self.assertFalse(should_announce(True, True))
        self.assertFalse(should_announce(False, False)); self.assertFalse(should_announce(None, True))   # no window to ask: say nothing

    def test_flatpak_parts_are_counted_and_named_without_inventing_a_percentage(self):
        from my_fedora_center.update_installer import ProgressTracker
        tracker = ProgressTracker(steps=1); tracker.start_step(0)
        tracker.feed("Installing runtime/com.ktechpit.whatsie.Locale/x86_64/stable"); self.assertEqual(tracker.text, "Installing part 1: translations (com.ktechpit.whatsie.Locale)")
        tracker.feed("Installing runtime/org.kde.Platform/x86_64/6.11"); self.assertEqual(tracker.text, "Installing part 2: a part it needs (org.kde.Platform)")
        tracker.feed("Installing app/com.ktechpit.whatsie/x86_64/stable"); self.assertEqual(tracker.text, "Installing part 3: the app itself (com.ktechpit.whatsie)")
        self.assertEqual(tracker.fraction, 0.0)                                   # the bar keeps moving to and fro: the total is not known
        tracker.start_step(0); tracker.feed("Uninstalling app/org.gnome.Maps/x86_64/stable"); self.assertEqual(tracker.text, "Uninstalling part 1: the app itself (org.gnome.Maps)")

    @unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
    def test_a_one_step_task_does_not_repeat_its_title(self):
        from my_fedora_center.update_installer import ProgressTracker
        Adw.init(); panel = TaskPanel(type("Idle", (), {"stop": lambda self: False})())
        panel.running = True; panel._steps = [Step("Install Whatsie", ("flatpak", "install", "x"))]; panel.tracker = ProgressTracker(steps=1); panel._lines = 0
        panel._step(0, "Install Whatsie", 1); self.assertEqual(panel.title.get_label(), "Starting…")
        panel._log("Installing app/com.ktechpit.whatsie/x86_64/stable")
        self.assertEqual(panel.title.get_label(), "Installing part 1: the app itself (com.ktechpit.whatsie)"); self.assertEqual(panel.line.get_label(), "Installing app/com.ktechpit.whatsie/x86_64/stable")
        panel._steps = [Step("A", ("pkexec", "x")), Step("B", ("flatpak", "x"))]; panel._step(1, "B", 2); self.assertEqual(panel.title.get_label(), "B (step 2 of 2)…")
