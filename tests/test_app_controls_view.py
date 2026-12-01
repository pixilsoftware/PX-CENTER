"""The controls in the interface: blocked targets stay off, nothing happens before confirmation."""
import subprocess
import time
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from my_fedora_center.app_control import Controller, target_for_app, target_for_process
from my_fedora_center.app_processes import AppGroup, ProcessReading

SHELL = "/user.slice/user-1000.slice/user@1000.service/session.slice/org.gnome.Shell@user.service"
SCOPE = "/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-demo-1.scope"


def reading(pid, name, cgroup, state="S"):
    import os
    return ProcessReading(pid, name, None, 1, 0.0, 0, 0, None, None, os.getuid(), cgroup, state, 1, 0)


class FakeController(Controller):
    def __init__(self):
        self.sent = []
        super().__init__(lambda args: subprocess.CompletedProcess(args, 0, "CPUQuotaPerSecUSec=infinity\nMemoryHigh=infinity\n", ""),
                         lambda pid, number: self.sent.append((pid, number)), lambda *_a: 0, lambda *_a: None, cpu_count=8)


def settle(seconds=1.0):
    context = GLib.MainContext.default(); deadline = time.monotonic() + seconds
    while time.monotonic() < deadline: context.iteration(False); time.sleep(0.01)


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class ControlsViewTests(unittest.TestCase):
    def setUp(self):
        Adw.init()
        from my_fedora_center.app_controls_view import ControlsBox
        self.controller = FakeController(); self.messages = []
        self.box = ControlsBox(self.controller, self.messages.append, lambda: None)

    def test_session_process_shows_reason_and_disables_every_action(self):
        self.box.set_target(target_for_process(reading(3199, "gnome-shell", SHELL), None))
        self.assertTrue(self.box.blocked.get_visible())
        self.assertIn("Part of your desktop session.", self.box.blocked_label.get_label())
        for button in (self.box.stop_button, self.box.force_button, self.box.pause_button, self.box.priority_button):
            self.assertFalse(button.get_sensitive())
        self.assertFalse(self.box.limits.get_visible())

    def test_force_stop_waits_for_confirmation(self):
        target = target_for_app(AppGroup("demo", "Demo", [reading(501, "demo", SCOPE), reading(502, "demo-helper", SCOPE)]))
        self.box.set_target(target)
        dialog = self.box.confirm("Force stop Demo?", "", "Force Stop", lambda: self.box._run(self.controller.force_stop))
        settle(0.2)
        self.assertEqual(self.controller.sent, [])  # nothing before the answer
        dialog.emit("response", "cancel"); settle(0.3)
        self.assertEqual(self.controller.sent, [])
        dialog.emit("response", "confirm"); settle(0.5)
        self.assertEqual([pid for pid, _number in self.controller.sent], [501, 502])
        self.assertTrue(self.messages and "Demo" in self.messages[-1])

    def test_paused_app_offers_resume_and_limits_need_a_scope(self):
        paused = target_for_app(AppGroup("demo", "Demo", [reading(501, "demo", SCOPE, state="T")]))
        self.box.set_target(paused, paused=True)
        self.assertEqual(self.box.pause_button.get_child().get_label(), "Resume")
        self.assertTrue(self.box.cpu_apply.get_sensitive())
        unscoped = target_for_app(AppGroup("demo", "Demo", [reading(601, "demo", "/user.slice/user@1000.service/app.slice/other.service")]))
        self.box.set_target(unscoped)
        self.assertFalse(self.box.cpu_apply.get_sensitive())
        self.assertIn("because of the way it was started", self.box.limit_note.get_label())


if __name__ == "__main__":
    unittest.main()
