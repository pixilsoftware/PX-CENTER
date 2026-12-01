import signal
import subprocess
import unittest

from my_fedora_center.app_control import (
    BLOCK_SELF, BLOCK_SESSION, BLOCK_SYSTEM, Controller, SELF_APP_ID, block_reason, scope_unit, target_for_app, target_for_process,
)
from my_fedora_center.app_processes import AppGroup, ProcessReading

ME, MY_PID = 1000, 4242
SHELL = "/user.slice/user-1000.slice/user@1000.service/session.slice/org.gnome.Shell@user.service"
BRAVE_SCOPE = "/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-brave\\x2dbrowser-8830.scope"


def reading(pid, name, cgroup, uid=ME, app=None):
    return ProcessReading(pid, name, app, 1, 0.0, 0, 0, None, None, uid, cgroup, "S", 1, 0)


class FakeSystem:
    def __init__(self, refuse=()):
        self.signals = []; self.commands = []; self.priorities = {}; self.refuse = set(refuse)
    def send(self, pid, number):
        if pid in self.refuse: raise PermissionError
        self.signals.append((pid, number))
    def run(self, arguments):
        self.commands.append(arguments)
        stdout = "CPUQuotaPerSecUSec=2s\nMemoryHigh=2147483648\n" if arguments[0] == "show" else ""
        return subprocess.CompletedProcess(arguments, 0, stdout, "")
    def get(self, which, pid): return self.priorities.get(pid, 0)
    def set(self, which, pid, value): self.priorities[pid] = value


class SafetyRuleTests(unittest.TestCase):
    def test_system_session_and_self_are_refused(self):
        self.assertEqual(block_reason(reading(1, "cupsd", "/system.slice/cups.service", uid=0), None, ME, MY_PID), BLOCK_SYSTEM)
        self.assertEqual(block_reason(reading(3199, "gnome-shell", SHELL), None, ME, MY_PID), BLOCK_SESSION)
        self.assertEqual(block_reason(reading(900, "gsd-power", "/user.slice/x/app.slice/app-gnome-x-1.scope"), None, ME, MY_PID), BLOCK_SESSION)
        self.assertEqual(block_reason(reading(MY_PID, "python3", BRAVE_SCOPE), None, ME, MY_PID), BLOCK_SELF)
        self.assertEqual(block_reason(reading(77, "python3", BRAVE_SCOPE), SELF_APP_ID, ME, MY_PID), BLOCK_SELF)

    def test_session_processes_are_refused_by_their_15_character_names_and_by_where_they_run(self):
        # Seen on Fedora 44: the kernel cuts process names to 15 characters.
        user = "/user.slice/user-1000.slice/user@1000.service"
        for name, cgroup in (("gdm-wayland-ses", "/user.slice/user-1000.slice/session-2.scope"),
                             ("gnome-session-s", user + "/app.slice/app-gnome\\x2dsession\\x2dmanager.slice/gnome-session-manager@gnome.service"),
                             ("gnome-keyring-d", "/user.slice/user-1000.slice/session-2.scope"),
                             ("at-spi2-registr", user + "/app.slice/dbus-:1.2-org.a11y.atspi.Registry@0.service"),
                             ("xdg-desktop-por", user + "/app.slice/xdg-desktop-portal.service"),
                             ("some-new-helper", "/user.slice/user-1000.slice/session-3.scope")):
            with self.subTest(name=name):
                self.assertEqual(block_reason(reading(5000, name, cgroup), None, ME, MY_PID), BLOCK_SESSION)
        self.assertIsNone(block_reason(reading(5001, "gnome-calculato", user + "/app.slice/app-gnome-org.gnome.Calculator-1.scope"), None, ME, MY_PID))

    def test_app_helpers_in_the_shell_cgroup_stay_controllable_as_part_of_their_app(self):
        # Brave helpers live in gnome-shell's cgroup but belong to Brave by ancestry.
        self.assertIsNone(block_reason(reading(8857, "brave", SHELL), "brave-browser", ME, MY_PID))

    def test_app_target_collects_scopes_and_reports_coverage(self):
        group = AppGroup("brave-browser", "Brave", [reading(8830, "brave-browser", BRAVE_SCOPE), reading(8857, "brave", SHELL), reading(8858, "brave", SHELL)])
        target = target_for_app(group, ME, MY_PID)
        self.assertEqual(target.pids, (8830, 8857, 8858))
        self.assertEqual(target.scopes, ("app-gnome-brave\\x2dbrowser-8830.scope",))
        self.assertIn("2 helper processes are not limited", target.limit_note)
        self.assertEqual(scope_unit(SHELL), None)

    def test_a_group_of_only_protected_processes_is_blocked(self):
        target = target_for_app(AppGroup(SELF_APP_ID, "My Fedora Center", [reading(MY_PID, "python3", BRAVE_SCOPE)]), ME, MY_PID)
        self.assertEqual(target.blocked, BLOCK_SELF)
        self.assertEqual(target.pids, ())


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.system = FakeSystem()
        self.controller = Controller(self.system.run, self.system.send, self.system.get, self.system.set, cpu_count=8)
        self.brave = target_for_app(AppGroup("brave-browser", "Brave", [reading(8830, "brave-browser", BRAVE_SCOPE), reading(8857, "brave", SHELL)]), ME, MY_PID)

    def test_signals_reach_every_allowed_process(self):
        self.assertTrue(self.controller.stop(self.brave).ok)
        self.assertEqual(self.system.signals, [(8830, signal.SIGTERM), (8857, signal.SIGTERM)])
        self.controller.pause(self.brave); self.controller.resume(self.brave); self.controller.force_stop(self.brave)
        self.assertEqual([number for _pid, number in self.system.signals[2:]], [signal.SIGSTOP, signal.SIGSTOP, signal.SIGCONT, signal.SIGCONT, signal.SIGKILL, signal.SIGKILL])

    def test_blocked_targets_never_send_anything(self):
        shell = target_for_process(reading(3199, "gnome-shell", SHELL), None, ME, MY_PID)
        result = self.controller.force_stop(shell)
        self.assertFalse(result.ok); self.assertEqual(result.message, BLOCK_SESSION)
        self.assertEqual(self.system.signals, [])

    def test_limits_are_runtime_only_and_scaled_to_the_whole_processor(self):
        self.controller.limit_cpu(self.brave, 25)
        self.assertEqual(self.system.commands[-1], ["set-property", "--runtime", "app-gnome-brave\\x2dbrowser-8830.scope", "CPUQuota=200%"])
        self.controller.limit_cpu(self.brave, None)
        self.assertEqual(self.system.commands[-1][-1], "CPUQuota=")
        self.controller.limit_memory(self.brave, 2 * 1024 ** 3)
        self.assertEqual(self.system.commands[-1][-1], "MemoryHigh=2147483648")
        self.controller.limit_memory(self.brave, None)
        self.assertEqual(self.system.commands[-1][-1], "MemoryHigh=infinity")
        self.assertEqual(self.controller.current_limits(self.brave), (25, 2 * 1024 ** 3))

    def test_lower_priority_raises_niceness_up_to_the_ceiling(self):
        self.system.priorities = {8830: 17, 8857: 0}
        self.controller.lower_priority(self.brave)
        self.assertEqual(self.system.priorities, {8830: 19, 8857: 5})

    def test_partial_permission_failures_are_reported(self):
        system = FakeSystem(refuse={8857})
        result = Controller(system.run, system.send, system.get, system.set, cpu_count=8).stop(self.brave)
        self.assertTrue(result.ok); self.assertIn("1 process refused", result.message)


if __name__ == "__main__":
    unittest.main()
