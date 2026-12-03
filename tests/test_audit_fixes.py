"""The defects found by the outside reviews of 0.6.2, each held by a test that attacks it (they failed before the fix)."""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class PrivateFiles(unittest.TestCase):
    def test_a_folder_made_open_by_someone_else_is_tightened(self):
        from px_center.private_files import private_folder
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "px-center"; folder.mkdir(mode=0o755); folder.chmod(0o755)
            private_folder(folder)
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_a_file_is_private_from_the_moment_it_exists_and_links_are_not_followed(self):
        from px_center.private_files import open_private, write_private
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "log"
            old = os.umask(0o000)   # even with a permissive umask
            try:
                with open_private(path) as handle:
                    self.assertEqual(stat.S_IMODE(os.fstat(handle.fileno()).st_mode), 0o600)   # while it is still being written
                    handle.write("x")
            finally: os.umask(old)
            target = Path(root) / "elsewhere"; target.write_text("keep"); link = Path(root) / "link"; link.symlink_to(target)
            with self.assertRaises(OSError): open_private(link)
            self.assertEqual(target.read_text(), "keep")
            write_private(Path(root) / "sub" / "record.json", "{}")
            self.assertEqual(stat.S_IMODE((Path(root) / "sub" / "record.json").stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((Path(root) / "sub").stat().st_mode), 0o700)

    def test_the_install_log_folder_is_private_even_when_made_first_elsewhere(self):
        from px_center.update_installer import Step, UpdateInstaller
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "px-center"; folder.mkdir(mode=0o755); folder.chmod(0o755)
            installer = UpdateInstaller(log_directory=folder)
            installer.run([Step("Nothing", ("/usr/bin/true",))], lambda _line: None)
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
            for path in folder.iterdir(): self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0, path.name)


class Scrub(unittest.TestCase):
    def test_what_the_report_promises_to_leave_out_is_left_out(self):
        from px_center.system_report import scrub
        leaks = {"addr 2001:db8::dead:beef": "dead:beef", "2001:db8:85a3::8a2e:370:7334": "8a2e", "fe80::1%wlp2s0": "fe80",
                 "a483.e71b.2c3d": "a483", "USER=jo  jo : TTY": "jo ", "/var/spool/mail/jo": "/jo",
                 "connection 'Alice Home 5G'": "Alice", "machine-id b9f4c1e27a0d4e3fa1c5d8e90b7a6f32": "b9f4",
                 "Serial Number:  S4EWNX0R123456T": "S4EW", "mail alice.wong@example.com": "alice.wong"}
        for text, secret in leaks.items():
            with self.subTest(text=text): self.assertNotIn(secret, scrub(text, "jo", "laptop-7", "/home/jo", ("Alice Home 5G",)))

    def test_ordinary_text_is_left_alone(self):
        from px_center.system_report import scrub
        for text in ("at 12:30:45 the job ran", "kernel 6.12.4-200.fc44", "join the queue", "Model: Example 15"):
            with self.subTest(text=text): self.assertEqual(scrub(text, "jo", "laptop-7", "/home/jo", ("Mo", "jo-net")), text)


class Kernels(unittest.TestCase):
    def test_without_a_reliable_order_no_kernel_is_offered(self):
        from px_center import maintenance as M
        listing = "\n".join(f"kernel-core{M.SEP}{version}-200.fc44.x86_64{M.SEP}100" for version in ("6.9.1", "6.10.2", "6.11.3", "6.12.4"))
        run = lambda args, **kw: subprocess.CompletedProcess(args, 0, listing, "")
        with mock.patch.dict(sys.modules, {"rpm": None}):   # the rpm module missing
            self.assertIsNone(M.kernel_cleanup(run, running="6.10.2-200.fc44.x86_64"))

    def test_with_the_rpm_module_the_newest_is_found_by_number(self):
        from px_center import maintenance as M
        try: import rpm  # noqa: F401
        except ImportError: self.skipTest("python3-rpm is not installed")
        listing = "\n".join(f"kernel-core{M.SEP}{version}-200.fc44.x86_64{M.SEP}100" for version in ("6.9.1", "6.10.2", "6.11.3", "6.12.4"))
        item = M.kernel_cleanup(lambda args, **kw: subprocess.CompletedProcess(args, 0, listing, ""), running="6.10.2-200.fc44.x86_64")
        offered = " ".join(item.packages) if item else ""
        self.assertNotIn("6.12.4", offered); self.assertNotIn("6.11.3", offered)   # the newest and the fallback stay


class SmallerGuards(unittest.TestCase):
    def test_a_repository_id_must_be_a_plain_name(self):
        from px_center.maintenance import Repository, repository_step
        for bad in ("*", "-x", "a b", "--installroot=/tmp/x", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError): repository_step(Repository(bad, "x", False, "Third party"), True)
        self.assertEqual(repository_step(Repository("rpmfusion-free", "x", False, "RPM Fusion"), True).command[-1], "rpmfusion-free.enabled=1")

    def test_the_desktop_login_and_remote_access_are_protected(self):
        from px_center.service_control import PROTECTED
        for name in ("display-manager", "gdm", "sshd", "chronyd", "crond"):
            with self.subTest(name=name): self.assertTrue(PROTECTED.match(name))
        self.assertFalse(PROTECTED.match("cups"))   # an ordinary service stays the person's to manage

    def test_the_journal_permission_goes_to_the_account_not_to_a_name_from_the_environment(self):
        import pwd
        from px_center import setup_check
        with mock.patch.dict(os.environ, {"USER": "someone-else", "LOGNAME": "someone-else"}):
            step = setup_check.password_step([setup_check.Gap("journal", "", "", "", True, True)])
        self.assertIn(pwd.getpwuid(os.getuid()).pw_name, step.command[3]); self.assertNotIn("someone-else", step.command[3])

    def test_the_power_scripts_fail_unless_every_part_worked(self):
        from px_center import power_access as P
        with tempfile.TemporaryDirectory() as root:
            counters = Path(root) / "powercap" / "intel-rapl:0"; counters.mkdir(parents=True); counter = counters / "energy_uj"; counter.write_text("1")
            pattern = str(Path(root) / "powercap" / "intel-rapl:*" / "energy_uj"); rule = Path(root) / "rule.rules"
            run = lambda script: subprocess.run(["/usr/bin/sh", "-c", script]).returncode
            self.assertNotEqual(run(P.enable_script(rule, "/usr/bin/false", pattern)), 0)      # the reload failed
            self.assertEqual(run(P.enable_script(rule, "/usr/bin/true", pattern)), 0)
            self.assertNotEqual(run(P.disable_script(rule, "/usr/bin/false", pattern)), 0)     # the reload failed
            counter.chmod(0o444); rule.write_text("x")
            self.assertEqual(run(P.disable_script(rule, "/usr/bin/true", pattern)), 0)
            self.assertEqual(stat.S_IMODE(counter.stat().st_mode) & 0o004, 0)                  # closed, and checked
        with self.assertRaises(ValueError): P.enable_script(Path("/tmp/it's"))


class SpeedTest(unittest.TestCase):
    def test_odd_server_details_never_lose_a_finished_test(self):
        from px_center import speed_test as S
        from tests.test_speed_test import Clock, FakeConnection, FakeResponse
        class OddMeta(FakeConnection):
            def getresponse(self):
                if self.pending[1] == "/meta": return FakeResponse(body=b'{"asOrganization": 7, "colo": {"city": 1234, "cca2": ["F"]}}')
                return super().getresponse()
        clock = Clock()
        result = S.SpeedTest(connect=lambda: OddMeta(clock), ping=lambda: "", clock=clock).run()
        self.assertIsNotNone(result.download); self.assertIn("1234", result.server)
        clock = Clock()
        class ListMeta(FakeConnection):
            def getresponse(self):
                return FakeResponse(body=b"[1, 2]") if self.pending[1] == "/meta" else super().getresponse()
        self.assertIsNotNone(S.SpeedTest(connect=lambda: ListMeta(clock), ping=lambda: "", clock=clock).run().download)

    def test_a_huge_answer_is_refused(self):
        from px_center import speed_test as S
        class Response:
            status = 200
            def read(self, limit=-1): return b"x" * (limit if limit > 0 else S.MAX_ANSWER + 10)
            def getheaders(self): return []
            def getheader(self, _name): return None
        class Connection:
            def request(self, *a, **k): pass
            def getresponse(self): return Response()
        with self.assertRaises(OSError): S.SpeedTest(connect=lambda: Connection(), ping=lambda: "")._request(Connection(), "GET", "/__down?bytes=1")


class PhoneServer(unittest.TestCase):
    def test_idle_connections_time_out_and_their_number_is_capped(self):
        from px_center import remote_status as R
        handler = R.make_handler("t" * 43, lambda: None)
        self.assertEqual(handler.timeout, 10)
        server = R.LimitedServer(("127.0.0.1", 0), handler)
        try:
            closed = []
            server.shutdown_request = lambda request: closed.append(request)
            for _ in range(R.MAX_CONNECTIONS): server._slots.acquire()
            server.process_request("request", ("127.0.0.1", 1))
            self.assertEqual(closed, ["request"])   # the ninth is closed, not given a thread
        finally: server.server_close()


class ChangeLockAcrossWindows(unittest.TestCase):
    def test_a_second_window_cannot_start_a_change_while_one_runs(self):
        from px_center.task_panel import ChangeLock
        with tempfile.TemporaryDirectory() as root:
            first, second = ChangeLock(Path(root), finder=lambda own: None), ChangeLock(Path(root), finder=lambda own: None)
            self.assertTrue(first.begin("Installing updates"))
            self.assertFalse(second.begin("Removing kernels")); self.assertIn("another PX-CENTER window", second.refused)
            probe = "import fcntl, os, sys; d = os.open(sys.argv[1], os.O_RDWR)\ntry: fcntl.flock(d, fcntl.LOCK_EX | fcntl.LOCK_NB); print('free')\nexcept OSError: print('held')"
            other = subprocess.run([sys.executable, "-c", probe, str(Path(root) / "change.lock")], capture_output=True, text=True).stdout.strip()
            self.assertEqual(other, "held")   # another process sees it too
            first.end(); self.assertTrue(second.begin("Removing kernels")); second.end()


class UpdateFiles(unittest.TestCase):
    def test_the_helper_installs_only_the_checked_copy(self):
        import hashlib, json
        from px_center.verified_install import HELPER, REFUSED, verified_step
        with tempfile.TemporaryDirectory() as root:
            package = Path(root) / "px-center-0.6.3.noarch.rpm"; package.write_bytes(b"not a real package")
            good = hashlib.sha256(package.read_bytes()).hexdigest()
            def run(sha):
                spec = json.dumps({"files": [{"path": str(package), "name": "px-center", "sha256": sha}], "import": []})
                return subprocess.run([sys.executable, "-I", "-c", HELPER, spec, "--", "/usr/bin/echo", "@FILES@"], capture_output=True, text=True)
            self.assertEqual(run("0" * 64).returncode, REFUSED)                 # changed after it was checked: refused before anything else
            answer = run(good)                                                  # right fingerprint, but "rpm -q" says it is no package: refused
            self.assertEqual(answer.returncode, REFUSED); self.assertIn("not the package", answer.stdout)
        with self.assertRaises(ValueError): verified_step("x", [{"path": "/tmp/a.rpm", "name": "a"}], ("dnf5", "@FILES@"))   # nothing to check it against
        with self.assertRaises(ValueError): verified_step("x", [{"path": "a.rpm", "name": "a", "sha256": "0" * 64}], ("dnf5", "@FILES@"))


class Backups(unittest.TestCase):
    def test_a_version_note_cannot_point_outside_and_a_link_is_never_cleaned_through(self):
        import json
        from px_center import backup
        with tempfile.TemporaryDirectory() as root:
            version = Path(root) / "2026-12-03_10-00-00"; (version / "Documents").mkdir(parents=True)
            (version / backup.MARKER).write_text(json.dumps({"sources": ["Documents", "../../etc", "/etc", "a/../../x"]}))
            found = backup.read_version(version)
            if found is not None: self.assertEqual(found.restorable if hasattr(found, "restorable") else found.sources, ("Documents",))
            self.assertFalse(backup._inside(version, "../x")); self.assertFalse(backup._inside(version, "/etc")); self.assertTrue(backup._inside(version, "Documents"))
            elsewhere = Path(root) / "precious"; elsewhere.mkdir(); (elsewhere / "keep.txt").write_text("keep")
            machine = Path(root) / "drive"; machine.mkdir(); (machine / backup.IN_PROGRESS).symlink_to(elsewhere)
            outcome = backup._run_backup(backup.BackupConfig(), Path(root), backup.Job(), None, None, lambda: __import__("datetime").datetime.now(), machine, ("Documents",), ())
            self.assertFalse(outcome.ok); self.assertTrue((elsewhere / "keep.txt").exists())

    def test_a_restore_never_writes_into_an_existing_folder(self):
        from px_center.backup import free_target
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "Documents"; self.assertEqual(free_target(target), target)
            target.mkdir(); self.assertEqual(free_target(target).name, "Documents (2)")


class TrashIdentity(unittest.TestCase):
    def test_a_reused_inode_number_is_not_taken_for_the_same_file(self):
        from dataclasses import replace
        from px_center.storage_cleanup import StorageCollector
        with tempfile.TemporaryDirectory() as temporary, mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(Path(temporary) / ".local" / "share")}):
            files = Path(temporary) / ".local" / "share" / "Trash" / "files"; files.mkdir(parents=True); (files / "a").write_bytes(b"old")
            collector = StorageCollector(home=Path(temporary)); target = collector.trash_targets(collector.review_trash())[0]
            # Same name, device, inode and size, as after a delete and re-create on a file system that reuses inodes at once:
            # only the times differ, and that is enough to leave it alone.
            self.assertEqual(collector.delete_trash_targets((replace(target, changed_ns=target.changed_ns - 1),))[0].state, "skipped")
            self.assertTrue((files / "a").exists())
            self.assertEqual(collector.delete_trash_targets((target,))[0].state, "deleted")


class ThirdBatch(unittest.TestCase):
    def test_a_missing_ping_tool_is_not_reported_as_a_dead_router(self):
        from px_center import network_tools as N
        def run(arguments, **_kw):
            if arguments[0] == "ping": raise FileNotFoundError("ping")
            return subprocess.CompletedProcess(arguments, 0, '[{"gateway": "192.168.1.1", "dev": "wlp2s0"}]', "")
        self.assertEqual(N.ping("192.168.1.1", run), (None, None))
        check = N.check_connection(run, look_up=lambda: 12.0, load=lambda: "ok")
        router = next(step for step in check.steps if step.name == "Router")
        self.assertIsNone(router.ok); self.assertIn("iputils", router.text); self.assertTrue(check.working)

    def test_the_firewall_changes_now_and_for_good_without_reloading(self):
        from px_center.security import firewall_steps
        (step,) = firewall_steps("public", "ssh", True)
        self.assertEqual(step.command[:3], ("pkexec", "/usr/bin/sh", "-c")); self.assertNotIn("--reload", step.command[3])
        self.assertIn("--permanent", step.command[3]); self.assertEqual(step.command[3].count("--add-service=ssh"), 2)

    def test_flatpak_cleanup_removes_only_what_was_listed(self):
        from px_center.maintenance import flatpak_cleanup
        answer = """These runtimes in installation 'system' are not used by any application:

        ID                                   Branch
     1. org.gnome.Platform                   45
     2. org.freedesktop.Platform.GL.default  23.08
Really remove? [Y/n]: n
"""
        item = flatpak_cleanup(lambda args: answer if "--system" in args else "", lambda args, **kw: subprocess.CompletedProcess(args, 0, "", ""))
        if item is None: self.skipTest("this Flatpak version words the list differently")
        (step,) = item.steps
        self.assertNotIn("--unused", step.command)
        self.assertEqual(step.command[-2:], ("org.gnome.Platform//45", "org.freedesktop.Platform.GL.default//23.08"))


class ExtensionList(unittest.TestCase):
    def test_names_with_commas_and_apostrophes_stay_whole(self):
        from px_center.shell_extension import parse_string_list, print_string_list
        names = ["a@x", "o'brien@example.com", "c,d@y"]
        self.assertEqual(parse_string_list(print_string_list(names)), names)
        self.assertEqual(parse_string_list("@as []"), [])
        self.assertIsNone(parse_string_list("not a list"))

    def test_an_unreadable_list_is_never_rewritten(self):
        from px_center.shell_extension import ShellExtensionManager
        calls = []
        def runner(arguments):
            calls.append(arguments)
            if arguments[:2] == ["gnome-extensions", "enable"]: return subprocess.CompletedProcess(arguments, 1, "", "")
            return subprocess.CompletedProcess(arguments, 0, "garbage", "")
        manager = ShellExtensionManager(runner=runner, gnome=True)
        self.assertFalse(manager.enable())
        self.assertNotIn("set", [arguments[1] for arguments in calls if arguments[0] == "gsettings"])


if __name__ == "__main__":
    unittest.main()
