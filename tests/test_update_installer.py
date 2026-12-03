from pathlib import Path
import subprocess
import tempfile
import unittest
import unittest.mock

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from px_center.update_installer import (InstallPlan, Step, ProgressTracker, UpdateInstaller, describe_command, explain, package_name, parse_history,
                                               parse_transaction, plain_error, steps_for, updated_since_boot)


class FakeProcess:
    def __init__(self, stdout, lines, code):
        stdout.write("".join(line + "\n" for line in lines)); stdout.flush(); self.returncode = code
    def poll(self): return self.returncode


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(); self.commands = []; self.codes = {}

    def tearDown(self): self.directory.cleanup()

    def spawn(self, command, stdout, **kwargs):
        self.commands.append(command); self.assertTrue(kwargs["start_new_session"])  # survives the window closing
        return FakeProcess(stdout, [f"output of {command[0]}", "Complete!"], self.codes.get(command[0], 0))

    def installer(self, restart=False):
        return UpdateInstaller(Path(self.directory.name), self.spawn, restart_check=lambda: ("kernel-core",) if restart else (), poll_seconds=0)

    def test_commands_for_all_and_for_chosen_updates(self):
        self.assertEqual([step.command for step in steps_for(InstallPlan(None, None))],
                         [("pkexec", "dnf5", "upgrade", "--assumeyes"), ("flatpak", "update", "--noninteractive", "--assumeyes")])
        chosen = steps_for(InstallPlan(("glibc", "glibc", "bash"), ()))
        self.assertEqual(chosen[0].command, ("pkexec", "dnf5", "upgrade", "--assumeyes", "glibc", "bash"))  # each name once
        self.assertEqual(steps_for(InstallPlan((), ("org.gnome.Maps",)))[0].command[-1], "org.gnome.Maps")
        self.assertTrue(InstallPlan((), ()).empty)

    def test_option_like_names_never_reach_the_command_and_never_mean_everything(self):
        """A name from repository metadata that looks like an option is dropped; if none is left, nothing is installed (not "all")."""
        self.assertEqual(steps_for(InstallPlan(("vim", "--installroot=/tmp/x", "-y"), ()))[0].command, ("pkexec", "dnf5", "upgrade", "--assumeyes", "vim"))
        self.assertEqual(steps_for(InstallPlan(("--nogpgcheck",), ())), [])
        self.assertEqual(steps_for(InstallPlan((), ("--user", "; rm"))), [])

    def test_steps_look_for_programs_only_in_the_system_folders(self):
        """pkexec resolves "dnf5" along PATH; ~/.local/bin must never be able to supply the program that runs as administrator."""
        seen = {}
        def spawn(command, stdout, **kwargs):
            seen.update(kwargs["env"]); return FakeProcess(stdout, ["Complete!"], 0)
        UpdateInstaller(Path(self.directory.name), spawn, restart_check=lambda: (), poll_seconds=0).install(InstallPlan(None, ()), lambda line: None)
        self.assertEqual(seen["PATH"], "/usr/sbin:/usr/bin:/sbin:/bin")

    def test_install_streams_output_and_reports_each_step(self):
        lines = []
        result = self.installer(restart=True).install(InstallPlan(("bash",), ("org.gnome.Maps",)), lines.append)
        self.assertTrue(result.ok); self.assertTrue(result.restart_recommended); self.assertEqual(result.restart_packages, ("kernel-core",))
        self.assertIn("output of pkexec", lines); self.assertIn("output of flatpak", lines)
        self.assertEqual(oct(result.log_path.stat().st_mode & 0o777), "0o600")
        self.assertIn("Complete!", result.log_path.read_text())

    def test_closing_the_password_dialog_asks_only_once_and_flatpak_still_updates(self):
        self.codes["pkexec"] = 126
        steps = [Step("A", ("pkexec", "dnf5", "remove", "x")), Step("B", ("pkexec", "dnf5", "remove", "y")), Step("Flatpak", ("flatpak", "update"))]
        result = self.installer().run(steps, lambda _line: None)
        self.assertEqual([command[0] for command in self.commands], ["pkexec", "flatpak"])  # the password is asked for once; Flatpak needs none
        self.assertIn("password dialog was closed", result.steps[0].message)
        self.assertIn("Skipped", result.steps[1].message); self.assertTrue(result.steps[2].ok)
        self.assertFalse(result.ok); self.assertFalse(result.restart_recommended)

    def test_errors_quote_the_last_line(self):
        step = steps_for(InstallPlan(None, ()))[0]
        self.assertIn("No space left", explain(step, 1, "Downloading…\nError: No space left on device\n").message)

    def test_restart_only_for_core_packages_installed_since_boot(self):
        def rpm(_args): return subprocess.CompletedProcess(_args, 0, "kernel-core 1000\nglibc 3000\nsystemd 2500\npackage dbus is not installed\n", "")
        self.assertEqual(updated_since_boot(2000.0, rpm), ("glibc", "systemd"))
        self.assertEqual(updated_since_boot(5000.0, rpm), ())  # e.g. a DNS library update: nothing core changed
        def broken(_args): raise OSError("no rpm")
        self.assertEqual(updated_since_boot(2000.0, broken), ())


REAL_LOG = """Updating and loading repositories:
Repositories loaded.
Package                 Arch   Version                                Repository      Size
Upgrading:
 bind-libs              x86_64 32:9.18.51^git20261102.973d8646-3.fc44 updates      3.7 MiB
   replacing bind-libs  x86_64 32:9.18.51^git20261003.d0a87358-2.fc44 updates      3.7 MiB
 bind-utils             x86_64 32:9.18.51^git20261102.973d8646-3.fc44 updates    660.4 KiB
   replacing bind-utils x86_64 32:9.18.51^git20261003.d0a87358-2.fc44 updates    660.4 KiB

Transaction Summary:
 Upgrading:          2 packages
 Replacing:          2 packages

Total size of inbound packages is 2 MiB. Need to download 2 MiB.
After this operation, 4 KiB extra will be used (install 4 MiB, remove 4 MiB).
[1/2] bind-utils-32:9.18.51^git20261102 100% | 202.4 KiB/s | 225.9 KiB |  00m01s
[2/2] bind-libs-32:9.18.51^git20261102. 100% |   1.1 MiB/s |   1.3 MiB |  00m01s
--------------------------------------------------------------------------------
[2/2] Total                             100% | 262.7 KiB/s |   1.5 MiB |  00m06s
Running transaction
[1/6] Verify package files              100% |  17.0   B/s |   2.0   B |  00m00s
[2/6] Prepare transaction               100% |   8.0   B/s |   4.0   B |  00m00s
[3/6] Upgrading bind-libs-32:9.18.51^gi 100% |  34.7 MiB/s |   3.7 MiB |  00m00s
[4/6] Upgrading bind-utils-32:9.18.51^g 100% |   3.8 MiB/s | 668.0 KiB |  00m00s
[5/6] Removing bind-utils-32:9.18.51^gi 100% |   1.0 KiB/s |  51.0   B |  00m00s
[6/6] Removing bind-libs-32:9.18.51^git 100% |  20.0   B/s |  24.0   B |  00m01s
Complete!"""


class OutputReadingTests(unittest.TestCase):
    """Checked against the output of a real install on this project's Fedora 44 machine."""

    def test_progress_moves_forward_through_download_and_transaction(self):
        tracker = ProgressTracker(); seen = []
        for line in REAL_LOG.splitlines():
            tracker.feed(line); seen.append((round(tracker.fraction, 2), tracker.text))
        fractions = [fraction for fraction, _text in seen]
        self.assertEqual(fractions, sorted(fractions)); self.assertEqual(fractions[-1], 1.0)
        texts = [text for _fraction, text in seen]
        self.assertIn("Downloading 2 MiB…", texts)
        self.assertIn("Downloading 1 of 2: bind-utils", texts)
        self.assertIn("Installing update — 3 of 6: bind-libs", texts)
        self.assertIn("Removing old version — 5 of 6: bind-utils", texts)

    def test_two_steps_share_the_bar(self):
        tracker = ProgressTracker(steps=2); tracker.start_step(1); tracker.feed("Updating 1/2…")
        self.assertAlmostEqual(tracker.fraction, 0.75)

    def test_installed_packages_are_read_from_the_table(self):
        self.assertEqual(parse_transaction(REAL_LOG), [("Upgrading", "bind-libs", "9.18.51^git20261102.973d8646-3.fc44"),
                                                       ("Upgrading", "bind-utils", "9.18.51^git20261102.973d8646-3.fc44")])
        self.assertEqual(package_name("kernel-core-7.3.3-200.fc44"), "kernel-core")

    def test_common_failures_are_explained(self):
        self.assertIn("free disk space", plain_error("Error: No space left on device"))
        self.assertIn("Another package manager", plain_error("Waiting for process with pid 1234 to finish."))
        self.assertIn("could not be reached", plain_error("Curl error (6): Couldn't resolve host name: Could not resolve host: mirrors"))
        self.assertIsNone(plain_error("Complete!"))

    def test_history(self):
        self.assertEqual(describe_command("/usr/bin/dnf5 upgrade --assumeyes bind-libs"), "Updated bind-libs")
        self.assertEqual(describe_command("dnf upgrade --refresh"), "Updated everything")
        self.assertEqual(describe_command("dnf install ./figma-linux-next_0.24.1_linux_x86_64.rpm"), "Installed figma-linux-next_0.24.1_linux_x86_64.rpm")
        self.assertEqual(describe_command("dnf5daemon-server"), "Software app or automatic update")
        entries = parse_history('[{"id":39,"command_line":"dnf install -y f3","start_time":1794786170,"altered_count":1,"status":"Ok"},'
                                '{"id":40,"command_line":"/usr/bin/dnf5 upgrade --assumeyes bind-libs","start_time":1794789661,"altered_count":4,"status":"Ok"}]')
        self.assertEqual([entry.summary for entry in entries], ["Updated bind-libs", "Installed f3"])  # newest first
        self.assertEqual(parse_history("not json"), [])


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class UpdatesSelectionTests(unittest.TestCase):
    def test_choosing_updates_builds_the_plan_and_enables_the_buttons(self):
        Adw.init()
        from datetime import datetime
        from px_center.updates import UpdateCheck, UpdateItem, UpdateSourceResult
        from px_center.updates_view import UpdatesView
        view = UpdatesView()
        fedora = UpdateSourceResult("Fedora packages", "updates_available", "", tuple(UpdateItem(f"pkg{i}", "1", "2", "updates") for i in range(15)))
        flatpak = UpdateSourceResult("Flatpak applications", "updates_available", "", (UpdateItem("org.gnome.Maps", "", "2", "flathub"),))
        view._show(UpdateCheck(datetime.now(), False, (fedora, flatpak)))
        self.assertTrue(view.install_all_button.get_label().startswith("Install All (16"))
        self.assertFalse(view.install_selected_button.get_sensitive())
        view._checks[("Fedora packages", "pkg3")].set_active(True); view._checks[("Flatpak applications", "org.gnome.Maps")].set_active(True)
        self.assertTrue(view.install_selected_button.get_label().startswith("Install Selected (2"))
        self.assertEqual(view.plan(False), InstallPlan(("pkg3",), ("org.gnome.Maps",)))
        self.assertEqual(view.plan(True), InstallPlan(tuple(f"pkg{i}" for i in range(15)), ("org.gnome.Maps",)))   # every shown update by name, never "everything"
        view._select_items(Gtk.CheckButton(active=True), "Fedora packages", list(fedora.updates))  # "Select all" includes the folded rows
        self.assertEqual(len(view.plan(False).fedora), 15)
        started = []; view.installer.run = lambda steps, *_a: started.append(steps)
        view.installing = True; view.install(view.plan(True), (("upgrade", "pkg1"),)); self.assertEqual(started, [])  # never two installs at once

    def test_fedora_updates_are_held_to_what_was_shown(self):
        from px_center.updates_view import held_steps
        from px_center.exact_change import GUARD
        plan = InstallPlan(("firefox",), ("org.gnome.Maps",))
        with self.assertRaises(ValueError): held_steps(plan, ())          # not checked first: nothing is installed
        steps = held_steps(plan, (("upgrade", "firefox"),))
        self.assertIn(GUARD, steps[0].command); self.assertEqual(steps[0].command[-3:], ("upgrade", "--assumeyes", "firefox"))
        self.assertEqual(steps[1].command[0], "flatpak")                  # Flatpak needs no administrator, nothing to hold
        offline = held_steps(InstallPlan(("firefox",), offline=True), (("upgrade", "firefox"),))
        self.assertIn(GUARD, offline[0].command); self.assertIn("--offline", offline[0].command)

    def test_the_preview_asks_without_a_password_and_reads_the_table(self):
        from px_center.update_installer import upgrade_preview
        table = """Package  Arch  Version  Repository  Size
Upgrading:
 firefox  x86_64  147.0-1.fc44  updates  80 MiB
   replacing firefox x86_64 146.0-1.fc44 @System 79 MiB
Installing dependencies:
 libfoo   x86_64  1.0-1.fc44    updates  1 MiB
Removing:
 oldthing x86_64  1.0-1.fc44    @System  1 MiB

Transaction Summary:
"""
        asked = []
        preview = upgrade_preview(("firefox", "-x", "firefox"), run=lambda args, **kw: asked.append(args) or subprocess.CompletedProcess(args, 1, table, ""))
        self.assertEqual(asked, [["dnf5", "upgrade", "--refresh", "--assumeno", "firefox"]])   # no pkexec, no option-like name
        self.assertEqual(preview.plan, (("install", "libfoo"), ("remove", "oldthing"), ("upgrade", "firefox")))
        self.assertEqual(preview.taken_away, ("oldthing",)); self.assertIn("Update firefox 147.0-1.fc44", preview.lines)
        self.assertTrue(upgrade_preview(("firefox",), run=lambda args, **kw: subprocess.CompletedProcess(args, 0, "Nothing to do.", "")).problem)


# These tests are about this app's own changes. Package work that happens to be running on the computer the tests run on
# (someone updating in a terminal) must not decide whether they pass, so nothing is looked for outside.
def setUpModule():
    from px_center import outside_changes
    global _real_find
    _real_find = outside_changes.find; outside_changes.find = lambda *_args, **_kwargs: None
    from px_center import task_panel
    task_panel.CHANGES.stop_watching()   # a page built by an earlier test may have left the app-wide watcher running


def tearDownModule():
    from px_center import outside_changes
    outside_changes.find = _real_find


if __name__ == "__main__":
    unittest.main()


class StoppingTests(unittest.TestCase):
    """Only a Flatpak step can be stopped; a real process is started and really ended here."""
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(); self.addCleanup(self.directory.cleanup)

    def real(self, script):
        """Runs a small shell script in place of whatever the step names, in its own session as the installer asks."""
        def spawn(command, **kwargs): return subprocess.Popen(["sh", "-c", script], **kwargs)
        return UpdateInstaller(Path(self.directory.name), spawn, restart_check=lambda: (), poll_seconds=0.02)

    def run_and_stop(self, installer, steps, expect):
        import threading, time
        from px_center.update_installer import InstallResult
        box = {}; lines = []
        worker = threading.Thread(target=lambda: box.update(result=installer.run(steps, lines.append))); worker.start()
        deadline = time.monotonic() + 5
        while "started" not in lines and time.monotonic() < deadline: time.sleep(0.02)
        self.assertIn("started", lines); self.assertEqual(installer.stop(), expect)
        return worker, box, lines

    def test_a_flatpak_step_is_stopped_with_everything_it_started_and_later_steps_are_skipped(self):
        import time
        from px_center.update_installer import STOPPED_MESSAGE
        installer = self.real("echo started; sleep 30 & wait")
        steps = [Step("Install Maps", ("flatpak", "install", "x")), Step("Install Notes", ("flatpak", "install", "y"))]
        began = time.monotonic(); worker, box, _lines = self.run_and_stop(installer, steps, True); worker.join(timeout=8)
        self.assertFalse(worker.is_alive()); self.assertLess(time.monotonic() - began, 8)   # ended at once, not after the 30 seconds
        result = box["result"]; self.assertTrue(result.stopped); self.assertFalse(result.ok)
        self.assertEqual([step.message for step in result.steps], [STOPPED_MESSAGE, "Skipped: you stopped the task."])
        self.assertFalse(installer.stop())                                                    # nothing is running any more

    def test_a_step_that_ignores_the_request_is_ended_for_good(self):
        from unittest import mock
        installer = self.real("trap '' TERM; echo started; sleep 30 & wait; sleep 30")
        with mock.patch("px_center.update_installer.KILL_AFTER_SECONDS", 0.3):
            worker, box, _lines = self.run_and_stop(installer, [Step("Update apps", ("flatpak", "update"))], True); worker.join(timeout=8)
        self.assertFalse(worker.is_alive()); self.assertTrue(box["result"].stopped)

    def test_an_administrator_step_is_never_stopped(self):
        from px_center.update_installer import stoppable
        self.assertFalse(stoppable(Step("Fedora packages", ("pkexec", "dnf5", "upgrade")))); self.assertFalse(stoppable(Step("Firewall", ("firewall-cmd", "--reload")))); self.assertFalse(stoppable(None))
        self.assertTrue(stoppable(Step("Flatpak applications", ("flatpak", "update"))))
        installer = self.real("echo started; sleep 1")
        worker, box, _lines = self.run_and_stop(installer, [Step("Fedora packages", ("pkexec", "dnf5", "upgrade"))], False); worker.join(timeout=8)
        self.assertTrue(box["result"].ok); self.assertFalse(box["result"].stopped)             # it ran to its end

    def test_a_step_that_finished_well_before_the_stop_landed_counts_as_done(self):
        installer = self.real("echo started; exit 0"); result = installer.run([Step("Update apps", ("flatpak", "update"))], lambda line: None)
        self.assertTrue(result.ok); self.assertFalse(result.stopped); self.assertFalse(installer.stop())

    def test_a_quiet_step_is_explained_and_never_ended(self):
        from px_center.update_installer import stall_text
        root = Step("Fedora packages", ("pkexec", "dnf5", "upgrade")); app = Step("Flatpak applications", ("flatpak", "update"))
        self.assertIsNone(stall_text(10, root, False)); self.assertIn("Waiting for your password", stall_text(50, root, False))
        self.assertIsNone(stall_text(200, root, True)); self.assertIsNone(stall_text(10_000, None, True))
        slow = stall_text(400, root, True); self.assertTrue(slow.startswith("Nothing new for 6 minutes.")); self.assertIn("cannot be stopped safely", slow); self.assertIn("slow server", slow)
        self.assertIn("Another package manager", stall_text(400, root, True, waiting_for_lock=True)); self.assertIn("new kernel", stall_text(400, root, True, in_transaction=True))
        self.assertIsNone(stall_text(50, app, False)); self.assertIn("You can stop it with the Stop button.", stall_text(301, app, False))


class RunningRecordTests(unittest.TestCase):
    """A step outlives the window; the record it leaves keeps a reopened app from starting another change on top of it."""
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(); self.addCleanup(self.directory.cleanup); self.folder = Path(self.directory.name)

    def test_a_running_process_is_named_by_number_and_start_and_a_finished_one_is_forgotten(self):
        import os
        from px_center.update_installer import RECORD_NAME, process_start, running_change, write_running
        process = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            self.assertIsNotNone(process_start(process.pid)); self.assertEqual(process_start(process.pid), process_start(process.pid))
            write_running(self.folder, "Installing updates", "Fedora packages", process.pid)
            change = running_change(self.folder); self.assertEqual((change.title, change.step, change.pid), ("Installing updates", "Fedora packages", process.pid))
            self.assertRegex(change.text, r"^Installing updates \(Fedora packages\), started at \d\d:\d\d and still running$")
        finally:
            process.kill(); process.wait()
        self.assertIsNone(process_start(process.pid)); self.assertIsNone(running_change(self.folder)); self.assertFalse((self.folder / RECORD_NAME).exists())
        self.assertIsNone(process_start(os.getpid(), Path(self.directory.name)))    # no such folder: no such process

    def test_a_number_that_now_belongs_to_another_process_does_not_count(self):
        import json, os
        from px_center.update_installer import RECORD_NAME, running_change
        (self.folder / RECORD_NAME).write_text(json.dumps({"title": "Installing updates", "step": "Fedora packages", "pid": os.getpid(), "start": "1", "at": "2026-11-18T10:00:00"}))
        self.assertIsNone(running_change(self.folder)); self.assertFalse((self.folder / RECORD_NAME).exists())
        for broken in ("{not json", json.dumps({"pid": "x"}), json.dumps({"title": "t", "step": "s", "pid": True, "start": "1", "at": "2026-11-18T10:00:00"}), json.dumps([1, 2])):
            (self.folder / RECORD_NAME).write_text(broken); self.assertIsNone(running_change(self.folder)); self.assertFalse((self.folder / RECORD_NAME).exists())

    def test_a_process_name_with_spaces_and_brackets_is_read_and_a_finished_one_waiting_is_not_running(self):
        from px_center.update_installer import process_start
        proc = self.folder / "proc"; (proc / "42").mkdir(parents=True); fields = ["S"] + ["0"] * 18 + ["987654"] + ["0"] * 10
        (proc / "42" / "stat").write_text("42 (odd) name (x)) " + " ".join(fields)); self.assertEqual(process_start(42, proc), "987654")
        (proc / "42" / "stat").write_text("42 (gone) " + " ".join(["Z"] + fields[1:])); self.assertIsNone(process_start(42, proc))

    def test_the_installer_writes_the_record_while_a_step_runs_and_removes_it_after(self):
        import threading, time
        from px_center.update_installer import running_change
        installer = UpdateInstaller(self.folder, lambda command, **kwargs: subprocess.Popen(["sh", "-c", "echo started; sleep 1"], **kwargs), restart_check=lambda: (), poll_seconds=0.02)
        lines = []; worker = threading.Thread(target=lambda: installer.run([Step("Fedora packages", ("pkexec", "dnf5", "upgrade"))], lines.append, title="update install")); worker.start()
        deadline = time.monotonic() + 5
        while "started" not in lines and time.monotonic() < deadline: time.sleep(0.02)
        during = running_change(self.folder); worker.join(timeout=8)
        self.assertEqual((during.title, during.step), ("Installing updates", "Fedora packages")); self.assertIsNone(running_change(self.folder))

    def test_an_administrator_step_runs_as_a_system_service_outside_the_session(self):
        from px_center.update_installer import SYSTEM_PATH, outside_session
        wrapped = outside_session(("pkexec", "dnf5", "remove", "--assumeyes", "x"), "px-center-step-1-2-0")
        self.assertEqual(wrapped[:3], ("pkexec", "/usr/bin/systemd-run", "--unit=px-center-step-1-2-0"))
        self.assertTrue({"--wait", "--pipe", "--collect", "--service-type=exec", f"--setenv=PATH={SYSTEM_PATH}"} <= set(wrapped))
        self.assertEqual(wrapped[wrapped.index("--") + 1:], ("dnf5", "remove", "--assumeyes", "x"))   # the step itself, word for word
        self.assertEqual(outside_session(("flatpak", "update", "-y"), "u"), ("flatpak", "update", "-y"))   # the person's own steps stay theirs

    def test_the_installer_starts_the_service_and_records_it(self):
        import json
        from px_center.update_installer import RECORD_NAME
        commands, records = [], []
        def spawn(command, **kwargs):
            commands.append(command); return subprocess.Popen(["sleep", "0.3"], **kwargs)
        installer = UpdateInstaller(self.folder, spawn, restart_check=lambda: (), poll_seconds=0.01)
        import px_center.update_installer as U
        real_write = U.write_running
        def remember(*args, **kwargs): real_write(*args, **kwargs); records.append(json.loads((self.folder / RECORD_NAME).read_text()))
        with unittest.mock.patch.object(U, "write_running", remember):
            installer.run([Step("Remove x", ("pkexec", "dnf5", "remove", "--assumeyes", "x")), Step("Apps", ("flatpak", "update", "-y"))], lambda _line: None)
        self.assertEqual(commands[0][:2], ["pkexec", "/usr/bin/systemd-run"]); self.assertRegex(commands[0][2], r"^--unit=px-center-step-[0-9-]+$")
        self.assertEqual(records[0]["unit"], commands[0][2].partition("=")[2])
        self.assertEqual(commands[1], ["flatpak", "update", "-y"]); self.assertEqual(records[1]["unit"], "")
        self.assertIn(f"$ {' '.join(commands[0])}", (self.folder / "task.log").read_text())   # the log shows what really ran

    def test_a_step_whose_starter_is_gone_counts_while_its_service_runs(self):
        import json
        from px_center.update_installer import RECORD_NAME, running_change
        record = {"title": "Installing updates", "step": "Fedora packages", "pid": 999999, "start": "1", "at": "2026-12-02T10:00:00", "unit": "px-center-step-20261202100000-5-0"}
        (self.folder / RECORD_NAME).write_text(json.dumps(record))
        asked = []
        change = running_change(self.folder, active=lambda unit: (asked.append(unit), True)[1])
        self.assertEqual((change.step, change.unit), ("Fedora packages", record["unit"])); self.assertEqual(asked, [record["unit"]])
        self.assertIsNone(running_change(self.folder, active=lambda unit: False)); self.assertFalse((self.folder / RECORD_NAME).exists())
        (self.folder / RECORD_NAME).write_text(json.dumps({**record, "unit": "sshd; rm"}))   # never a name of another service
        self.assertIsNone(running_change(self.folder, active=lambda unit: True)); self.assertFalse((self.folder / RECORD_NAME).exists())

    def test_the_service_state_is_read_from_systemd(self):
        from types import SimpleNamespace
        from px_center.update_installer import unit_active
        asked = []
        for state, expected in (("active", True), ("activating", True), ("inactive", False), ("failed", False), ("", False)):
            self.assertEqual(unit_active("px-center-step-1", run=lambda arguments: (asked.append(arguments), SimpleNamespace(stdout=state + "\n"))[1]), expected, state)
        self.assertEqual(asked[0], ["systemctl", "is-active", "--", "px-center-step-1.service"])
        self.assertFalse(unit_active("px-center-step-1", run=lambda arguments: (_ for _ in ()).throw(OSError())))

    def test_the_lock_refuses_while_an_earlier_change_still_runs_and_opens_when_it_ends(self):
        from px_center.task_panel import ChangeLock
        from px_center.update_installer import write_running
        lock = ChangeLock(self.folder); self.assertIsNone(lock.holder)
        process = subprocess.Popen(["sleep", "30"], start_new_session=True)   # stands for a step left running by a closed window
        try:
            write_running(self.folder, "Installing updates", "Fedora packages", process.pid)
            self.assertFalse(lock.begin("Removing old kernels")); self.assertIsNone(lock.current)
            self.assertIn("Installing updates (Fedora packages), started at", lock.holder); self.assertIn("still running", lock.holder)
        finally:
            process.kill(); process.wait()
        self.assertIsNone(lock.holder); self.assertTrue(lock.begin("Removing old kernels")); self.assertEqual(lock.holder, "Removing old kernels")
        self.assertFalse(lock.begin("Something else")); lock.end(); self.assertIsNone(lock.holder)
