import fcntl
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from px_center import outside_changes as O


def _process(proc: Path, pid: int, argv: list[str], parent: int = 1, start: int = 5000, comm: str | None = None, uid: int = 0, mounts: str = "mnt:[4026531841]", group: str = "0::/system.slice/x.service") -> None:
    folder = proc / str(pid); folder.mkdir(parents=True)
    (folder / "cmdline").write_bytes("\0".join(argv).encode() + b"\0")
    name = comm or os.path.basename(argv[0])
    (folder / "comm").write_text(name + "\n")
    (folder / "stat").write_text(f"{pid} ({name}) S {parent} " + " ".join(["0"] * 17) + f" {start} 0 0\n")
    (folder / "status").write_text(f"Name:\t{name}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    (folder / "cgroup").write_text(group + "\n"); (folder / "ns").mkdir(); os.symlink(mounts, folder / "ns" / "mnt")
    if not (proc / "self").exists(): (proc / "self" / "ns").mkdir(parents=True); os.symlink("mnt:[4026531841]", proc / "self" / "ns" / "mnt")


def _idle(*_args, **_kwargs):
    raise FileNotFoundError("gdbus")


class ClassifyTests(unittest.TestCase):
    def test_commands_that_change_packages(self):
        for line, expected in (("dnf5 upgrade -y --refresh", ("dnf5", "updating packages")), ("/usr/bin/dnf5 install vlc", ("dnf5", "installing packages")),
                               ("sudo dnf remove foo", ("dnf", "removing packages")), ("/usr/bin/python3 /usr/bin/dnf-3 distro-sync", ("dnf-3", "updating packages")),
                               ("pkexec dnf5 upgrade --offline --assumeyes a b", ("dnf5", "updating packages")), ("dnf5 history undo 12 --assumeyes", ("dnf5", "changing packages")),
                               ("dnf5 system-upgrade download --releasever=46", ("dnf5", "preparing a new Fedora version")), ("rpm -Uvh x.rpm", ("rpm", "updating packages")),
                               ("rpm --erase foo", ("rpm", "removing packages")), ("flatpak update -y", ("flatpak", "updating Flatpak apps")),
                               ("flatpak --user install flathub org.x.Y", ("flatpak", "installing a Flatpak app")), ("pkcon update", ("pkcon", "updating packages")),
                               ("sudo -E env LANG=C dnf5 upgrade", ("dnf5", "updating packages")), ("dnf5 --releasever 46 upgrade", ("dnf5", "updating packages")),
                               ("dnf5 --repo updates-testing install kernel", ("dnf5", "installing packages")), ("dnf5 -y --setopt=x=1 group install core", ("dnf5", "changing packages"))):
            self.assertEqual(O.classify(line.split()), expected, line)

    def test_commands_that_only_read_are_not_package_work(self):
        for line in ("dnf5 check-upgrade", "dnf5 repoquery --installed", "dnf5 upgrade --assumeno --refresh", "dnf5 history list", "dnf5 list --upgrades", "dnf5 makecache",
                     "dnf5 search vlc", "dnf5 search install", "dnf5 --repo x list upgrade", "dnf5 info remove", "dnf5 clean packages", "dnf5 offline status", "dnf5 system-upgrade log", "dnf5 --version", "rpm -qa", "rpm -qi bash", "rpm -V bash", "rpm -qf /usr/bin/ls",
                     "flatpak list", "flatpak remote-ls --updates", "flatpak update --appstream", "flatpak install --no-deploy x", "pkcon get-updates", "sudo -v",
                     "/usr/bin/python3 -m px_center.app", "vim upgrade-notes.txt", "packagekitd", "dnf5daemon-server", ""):
            self.assertIsNone(O.classify(line.split()), line)


class FindTests(unittest.TestCase):
    def _proc(self, root: Path) -> Path:
        proc = root / "proc"; proc.mkdir(); (proc / "stat").write_text("cpu 0\nbtime 1700000000\n"); return proc

    def test_a_package_change_started_elsewhere_is_found_with_when_it_started(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc = self._proc(Path(temporary))
            _process(proc, 50, ["bash"]); _process(proc, 60, ["sudo", "dnf5", "upgrade", "-y"], 50); _process(proc, 61, ["dnf5", "upgrade", "-y", "--refresh"], 60, start=6000)
            found = O.find(proc, own={999}, locks=(), run=_idle)
            self.assertEqual((found.tool, found.what, found.pid), ("dnf5", "updating packages", 61))
            self.assertEqual(found.started.timestamp(), 1700000000 + 6000 / os.sysconf("SC_CLK_TCK"))
            self.assertIn("dnf5 is updating packages, started at", found.text); self.assertTrue(found.text.endswith("outside this app"))
            self.assertTrue(found.sentence.startswith("Package work is running outside this app: dnf5 is updating packages, started at"))
            self.assertEqual(found.short, "Outside the app: dnf5 is updating packages")

    def test_a_package_manager_inside_a_container_is_not_this_computers_package_work(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc = self._proc(Path(temporary))
            # the container's "administrator" is the person outside it (distrobox, toolbox, podman exec without root)
            _process(proc, 70, ["dnf5", "install", "-y", "python3-gobject"], uid=1000, group="0::/user.slice/app.slice/app-x.scope")
            # a container's own process tree
            _process(proc, 71, ["dnf5", "upgrade"], uid=0, group="0::/machine.slice/libpod-0123abcd.scope/container")
            # a person's own program that sees a container's folders, started into it from outside (its group says nothing)
            _process(proc, 72, ["flatpak", "install", "x"], uid=1000, mounts="mnt:[4026532999]", group="0::/user.slice/app.slice/app-x.scope")
            self.assertIsNone(O.find(proc, locks=(), run=_idle))
            _process(proc, 73, ["flatpak", "update", "-y"], uid=1000)        # the same on the computer itself is package work
            self.assertEqual(O.find(proc, locks=(), run=_idle).pid, 73)

    def test_the_apps_own_step_and_its_read_only_calls_are_not_strangers(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc = self._proc(Path(temporary))
            _process(proc, 100, ["/usr/bin/python3", "-m", "px_center.app"])
            _process(proc, 110, ["dnf5", "check-upgrade"], 100); _process(proc, 111, ["dnf5", "upgrade", "--assumeno"], 100)
            _process(proc, 120, ["pkexec", "dnf5", "upgrade", "--assumeyes"], 1); _process(proc, 121, ["dnf5", "upgrade", "--assumeyes"], 120)   # the app's recorded step, after a restart
            self.assertIsNone(O.find(proc, own={100, 120}, locks=(), run=_idle))
            self.assertEqual(O.find(proc, own={100}, locks=(), run=_idle).pid, 121)   # without the record it would be a stranger

    def test_the_apps_step_running_as_a_service_after_a_restart_is_not_a_stranger(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc = self._proc(Path(temporary))
            _process(proc, 130, ["dnf5", "upgrade", "--assumeyes"], 1, group="0::/system.slice/px-center-step-20261202-5-0.service")
            self.assertIsNone(O.find(proc, own={100}, locks=(), run=_idle))
            _process(proc, 131, ["dnf5", "upgrade", "--assumeyes"], 1, group="0::/system.slice/run-r1234.service")   # someone's own systemd-run
            self.assertEqual(O.find(proc, own={100}, locks=(), run=_idle).pid, 131)

    def test_nothing_running_and_an_unreadable_proc_are_quiet(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc = self._proc(Path(temporary)); _process(proc, 5, ["bash"]); _process(proc, 6, ["packagekitd"])
            self.assertIsNone(O.find(proc, locks=(), run=_idle))
            self.assertIsNone(O.find(Path(temporary) / "none", locks=(), run=_idle))

    def test_the_software_centre_counts_only_while_it_changes_something(self):
        with tempfile.TemporaryDirectory() as temporary:
            proc = self._proc(Path(temporary)); _process(proc, 6, ["/usr/libexec/packagekitd"], comm="packagekitd")
            def bus(role):
                def run(command, **_kwargs):
                    if "GetTransactionList" in command[-1]: return SimpleNamespace(returncode=0, stdout="(['/45_abcdef'],)\n")
                    return SimpleNamespace(returncode=0, stdout=f"(<uint32 {role}>,)\n")
                return run
            found = O.find(proc, locks=(), run=bus(22))
            self.assertEqual((found.tool, found.what), ("The software centre (PackageKit)", "updating packages"))
            self.assertIsNone(O.find(proc, locks=(), run=bus(9)))    # only asking which updates there are

    def test_a_running_rpm_transaction_is_found_by_its_lock_whoever_holds_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            lock = Path(temporary) / ".rpm.lock"; lock.write_text("")
            self.assertIsNone(O.lock_holder((lock,)))
            holder = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'r+')\nfcntl.lockf(f,fcntl.LOCK_EX)\nprint('held',flush=True)\ntime.sleep(30)", str(lock)], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(holder.stdout.readline().strip(), "held")
                self.assertEqual(O.lock_holder((lock,)), holder.pid)
                proc = Path(temporary) / "proc"; proc.mkdir(); (proc / "stat").write_text("btime 1700000000\n")
                _process(proc, holder.pid, ["/usr/libexec/packagekitd"], comm="packagekitd"); _process(proc, 4, ["bash"])
                found = O.find(proc, own={4}, locks=(lock,), run=_idle)
                self.assertEqual((found.tool, found.what, found.pid, found.started), ("The software centre (PackageKit)", "changing packages", holder.pid, None))
                self.assertIsNone(O.find(proc, own={holder.pid}, locks=(lock,), run=_idle))   # our own step holding it is not a stranger
            finally:
                holder.kill(); holder.wait(); holder.stdout.close()
            self.assertIsNone(O.lock_holder((lock,)))

    def test_reading_the_package_list_does_not_look_like_a_transaction(self):
        with tempfile.TemporaryDirectory() as temporary:
            lock = Path(temporary) / ".rpm.lock"; lock.write_text("")
            reader = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'r')\nfcntl.lockf(f,fcntl.LOCK_SH)\nprint('held',flush=True)\ntime.sleep(30)", str(lock)], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(reader.stdout.readline().strip(), "held"); self.assertIsNone(O.lock_holder((lock,)))
            finally:
                reader.kill(); reader.wait(); reader.stdout.close()


class ChangeLockTests(unittest.TestCase):
    def test_no_change_starts_on_top_of_package_work_from_elsewhere(self):
        from px_center.task_panel import ChangeLock
        with tempfile.TemporaryDirectory() as temporary:
            running = [O.OutsideChange("dnf5", "updating packages", 61, None)]; asked = []
            lock = ChangeLock(Path(temporary), finder=lambda own: (asked.append(own), running[0] if running else None)[1])
            self.assertFalse(lock.begin("Installing updates")); self.assertIsNone(lock.current)
            self.assertEqual(lock.refused, "dnf5 is updating packages, outside this app")   # the reason is the one it refused on, not a second look
            self.assertEqual(lock.holder, "dnf5 is updating packages, outside this app"); self.assertIn(os.getpid(), asked[0])
            running.clear()
            self.assertTrue(lock.begin("Installing updates")); self.assertEqual(lock.refused, ""); asked.clear()
            running.append(O.OutsideChange("dnf5", "updating packages", 61, None))
            self.assertIsNone(lock.outside()); self.assertEqual(asked, [])   # our own change is at work: its programs are not looked at as strangers
            self.assertEqual(lock.holder, "Installing updates"); lock.end()



class WatchTests(unittest.TestCase):
    def test_listeners_hear_when_outside_work_starts_and_when_it_ends(self):
        from px_center.task_panel import ChangeLock
        with tempfile.TemporaryDirectory() as temporary:
            state = {"now": None}; heard = []
            lock = ChangeLock(Path(temporary), finder=lambda own: state["now"]); lock.WATCH_SECONDS = 0.05
            lock.watch(lambda found, before: heard.append((found, before)), lambda call: call())
            time.sleep(0.2); self.assertEqual(heard, [])                       # nothing running: nothing to say
            work = O.OutsideChange("dnf5", "updating packages", 61, None); state["now"] = work
            time.sleep(0.3); self.assertEqual(heard, [(work, None)]); self.assertIs(lock.outside(), work); self.assertFalse(lock.begin("x"))
            late = []; lock.watch(lambda found, before: late.append((found, before)), lambda call: call())
            self.assertEqual(late, [(work, None)])                             # a listener that joins while it runs is told at once
            state["now"] = None
            time.sleep(0.3); self.assertEqual(heard, [(work, None), (None, work)]); self.assertTrue(lock.begin("x")); lock.end()
            self.assertEqual(late, [(work, None), (None, work)])
            lock.stop_watching(); state["now"] = work; time.sleep(0.2); self.assertEqual(len(heard), 2)   # stopped: nothing more is said


if __name__ == "__main__":
    unittest.main()


class HoldBackTests(unittest.TestCase):
    def test_only_reads_of_the_package_list_are_held_and_only_while_it_is_held_for_writing(self):
        busy, free = (lambda: 4321), (lambda: None)
        for line in ("dnf5 --cacheonly -q repoquery --unneeded", "dnf5 -q --cacheonly search vlc", "dnf5 remove --assumeno foo", "dnf5 --cacheonly -q advisory list --updates --json",
                     "dnf5 --refresh -q repoquery --upgrades"):
            self.assertTrue(O.read_would_wait(line.split(), busy), line); self.assertFalse(O.read_would_wait(line.split(), free), line)
        for line in ("dnf5 -q repolist --all --json", "dnf5 -q history list --json", "rpm -qa", "flatpak list", "fwupdmgr get-updates", ""):
            self.assertFalse(O.read_would_wait(line.split(), busy), line)   # these never wait behind it

    def test_the_lock_dnf_holds_for_its_whole_run_is_seen_and_a_reader_is_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            dnf = Path(temporary) / "system-repo.lock"; dnf.write_text(""); rpm = Path(temporary) / ".rpm.lock"; rpm.write_text("")
            hold = "import fcntl,sys,time\nf=open(sys.argv[1],sys.argv[2])\nfcntl.lockf(f,fcntl.LOCK_EX if sys.argv[2]=='r+' else fcntl.LOCK_SH)\nprint('held',flush=True)\ntime.sleep(30)"
            reader = subprocess.Popen([sys.executable, "-c", hold, str(dnf), "r"], stdout=subprocess.PIPE, text=True)
            writer = None
            try:
                self.assertEqual(reader.stdout.readline().strip(), "held")
                self.assertIsNone(O.lock_holder((Path(temporary) / "missing", dnf, rpm)))        # another reader: nothing waits
                writer = subprocess.Popen([sys.executable, "-c", hold, str(rpm), "r+"], stdout=subprocess.PIPE, text=True)
                self.assertEqual(writer.stdout.readline().strip(), "held")
                self.assertEqual(O.lock_holder((Path(temporary) / "missing", dnf, rpm)), writer.pid)   # found on the second file, past a missing one
            finally:
                for process in (reader, writer):
                    if process is not None: process.kill(); process.wait(); process.stdout.close()

    def test_the_real_runners_do_not_start_a_read_that_would_wait(self):
        from unittest import mock
        from px_center import maintenance, software_install, updates
        with mock.patch.object(O, "lock_holder", return_value=4321), mock.patch("subprocess.run") as run, mock.patch("subprocess.Popen") as popen:
            for start in (lambda: maintenance._run(["dnf5", "--cacheonly", "-q", "repoquery", "--unneeded"]), lambda: software_install._run(["dnf5", "-q", "search", "vlc"]),
                          lambda: updates._run(["dnf5", "--cacheonly", "-q", "repoquery", "--upgrades"], None)):
                with self.assertRaises(O.PackagesBusy): start()
            self.assertIsNone(maintenance._safe(maintenance._run, ["dnf5", "remove", "--assumeno", "x"]))   # callers that cope with a slow read cope with this
            # Only dnf calls count: another test's background thread may run something else while subprocess is patched.
            dnf_calls = lambda mocked: [c for c in mocked.call_args_list if c.args and list(c.args[0])[:1] == ["dnf5"]]
            self.assertEqual(dnf_calls(run), []); self.assertEqual(dnf_calls(popen), [])
            maintenance._run(["dnf5", "-q", "repolist", "--all", "--json"]); self.assertEqual(len(dnf_calls(run)), 1)   # a command that never waits is still run
