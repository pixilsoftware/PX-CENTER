from datetime import datetime
import os
from pathlib import Path
import tempfile
import unittest

from my_fedora_center.app_processes import ProcessSampler, app_id_from_cgroup, group_by_app
from my_fedora_center.resources import ResourceSampler


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)


class FakeClock:
    def __init__(self): self.now = 100.0
    def __call__(self): return self.now


class ResourceSamplerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(); self.root = Path(self.directory.name); self.clock = FakeClock()
        write(self.root, "proc/stat", "cpu  100 0 100 800 0 0 0 0\ncpu0 50 0 50 400 0 0 0 0\ncpu1 50 0 50 400 0 0 0 0\n")
        write(self.root, "proc/cpuinfo", "model name\t: Test CPU\n")
        write(self.root, "proc/meminfo", "MemTotal: 1000 kB\nMemFree: 400 kB\nMemAvailable: 600 kB\nCached: 900 kB\nSwapTotal: 500 kB\nSwapFree: 400 kB\n")
        write(self.root, "proc/diskstats", " 259 0 nvme0n1 1 0 1000 0 1 0 2000 0 0 100 0\n")
        write(self.root, "sys/block/nvme0n1/device/model", "Fast Disk  \n")
        write(self.root, "sys/class/net/wlp2s0/statistics/rx_bytes", "1000\n"); write(self.root, "sys/class/net/wlp2s0/statistics/tx_bytes", "500\n")
        write(self.root, "sys/class/net/wlp2s0/type", "1\n"); write(self.root, "sys/class/net/wlp2s0/operstate", "up\n")
        (self.root / "sys/class/net/wlp2s0/wireless").mkdir(); (self.root / "sys/class/net/wlp2s0/device").mkdir()   # a real adapter has a device behind it
        write(self.root, "sys/class/hwmon/hwmon0/name", "coretemp\n"); write(self.root, "sys/class/hwmon/hwmon0/temp1_input", "77000\n")
        write(self.root, "sys/class/hwmon/hwmon1/name", "nvme\n"); write(self.root, "sys/class/hwmon/hwmon1/temp1_input", "41850\n")
        self.sampler = ResourceSampler(self.root, clock=self.clock, gpu_model=lambda slot: "Test GPU")

    def tearDown(self): self.directory.cleanup()

    def test_first_sample_reports_rates_as_unknown_not_zero(self):
        snapshot = self.sampler.sample()
        self.assertIsNone(snapshot.cpu.usage)
        self.assertIsNone(snapshot.disks[0].read_rate)
        self.assertIsNone(snapshot.interfaces[0].receive_rate)
        self.assertEqual(snapshot.cpu.temperature, 77.0)
        self.assertEqual(snapshot.disks[0].model, "Fast Disk")
        self.assertEqual(snapshot.interfaces[0].kind, "Wireless")
        self.assertEqual((snapshot.memory.apps, snapshot.memory.cache, snapshot.memory.free, snapshot.memory.swap_used), (400 * 1024, 200 * 1024, 400 * 1024, 100 * 1024))

    def test_second_sample_turns_counters_into_rates(self):
        self.sampler.sample()
        write(self.root, "proc/stat", "cpu  200 0 200 900 0 0 0 0\ncpu0 150 0 50 400 0 0 0 0\ncpu1 50 0 150 500 0 0 0 0\n")
        write(self.root, "proc/diskstats", " 259 0 nvme0n1 1 0 3000 0 1 0 2000 0 0 600 0\n")
        write(self.root, "sys/class/net/wlp2s0/statistics/rx_bytes", "3000\n")
        self.clock.now += 1.0
        snapshot = self.sampler.sample()
        self.assertAlmostEqual(snapshot.cpu.usage, 200 / 300 * 100)
        self.assertEqual(snapshot.cpu.per_core, (100.0, 50.0))
        self.assertEqual(snapshot.disks[0].read_rate, 2000 * 512)
        self.assertEqual(snapshot.disks[0].write_rate, 0)
        self.assertAlmostEqual(snapshot.disks[0].active_percent, 50.0)
        self.assertEqual(snapshot.interfaces[0].receive_rate, 2000)


class ProcessSamplerTests(unittest.TestCase):
    def test_cgroup_scope_names_the_app(self):
        self.assertEqual(app_id_from_cgroup("0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-gnome-brave\\x2dbrowser-8830.scope"), "brave-browser")
        self.assertEqual(app_id_from_cgroup("0::/user.slice/user@1000.service/app.slice/app-flatpak-com.figma.Desktop-1234.scope"), "com.figma.Desktop")
        self.assertIsNone(app_id_from_cgroup("0::/user.slice/user@1000.service/session.slice/org.gnome.Shell@user.service"))
        self.assertIsNone(app_id_from_cgroup("0::/system.slice/cupsd.service"))
        self.assertEqual(app_id_from_cgroup("0::/user.slice/user@1000.service/app.slice/app-com.anthropic.Claude-179869.scope"), "com.anthropic.Claude")

    def test_helpers_outside_any_scope_belong_to_their_app_ancestor(self):
        from my_fedora_center.app_processes import ProcessReading, resolve_apps
        def reading(pid, parent, app_id): return ProcessReading(pid, "p", app_id, parent, 0.0, 0, 0, None, None)
        readings = [reading(3199, 2865, None),                         # gnome-shell: no app
                    reading(8830, 3199, "brave-browser"),              # launcher in the Brave scope
                    reading(8837, 8830, "org.chromium.Chromium"),      # main process in a scope with no app entry
                    reading(8857, 8837, None),                         # helper left in the shell's cgroup
                    reading(5000, 3199, None)]                         # unrelated process started by the shell
        owners = resolve_apps(readings, lambda app_id: {"brave-browser": "Brave"}.get(app_id))
        self.assertEqual(owners, {8830: "brave-browser", 8837: "brave-browser", 8857: "brave-browser"})

    def test_a_program_named_like_an_installed_app_belongs_to_it(self):
        """An app that moves itself into a scope under another id (Electron) is still one app, not loose processes."""
        from my_fedora_center.app_processes import ProcessReading, resolve_apps
        def reading(pid, name, parent, app_id): return ProcessReading(pid, name, app_id, parent, 0.0, 0, 0, None, None)
        readings = [reading(5906, "claude-desktop", 1, "com.anthropic.Claude"),   # its own scope id has no app entry
                    reading(5921, "claude-desktop", 5906, None),                   # a helper in a container cgroup
                    reading(6000, "python3", 1, None)]                             # not named after any app
        owners = resolve_apps(readings, lambda app_id: {"claude-desktop": "Claude"}.get(app_id))
        self.assertEqual(owners, {5906: "claude-desktop", 5921: "claude-desktop"})

    def test_processes_group_under_apps_and_io_stays_unknown_when_unreadable(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory); clock = FakeClock()
            def process(pid, name, ticks, cgroup, io=None):
                write(proc, f"{pid}/stat", f"{pid} ({name}) S 1 " + " ".join(["0"] * 9) + f" {ticks} 0 " + " ".join(["0"] * 8) + " 100 0")
                write(proc, f"{pid}/status", "VmSwap:\t       8 kB\n"); write(proc, f"{pid}/cgroup", cgroup)
                if io is not None: write(proc, f"{pid}/io", f"read_bytes: {io}\nwrite_bytes: 0\n")
            process(10, "brave", 0, "0::/app.slice/app-gnome-brave\\x2dbrowser-1.scope", io=0)
            process(11, "brave", 0, "0::/app.slice/app-gnome-brave\\x2dbrowser-1.scope", io=0)
            process(20, "cupsd", 0, "0::/system.slice/cupsd.service")
            process(30, "gsd-power", 0, "0::/app.slice/app-gnome-org.gnome.SettingsDaemon.Power-5.scope")  # no app entry: a process
            sampler = ProcessSampler(proc, clock=clock); sampler.sample()
            process(10, "brave", os.sysconf("SC_CLK_TCK"), "0::/app.slice/app-gnome-brave\\x2dbrowser-1.scope", io=4096)
            clock.now += 1.0
            readings = sampler.sample()
            apps, others = group_by_app(readings, lambda app_id: {"brave-browser": "Brave"}.get(app_id))
            self.assertEqual([(app.name, len(app.processes)) for app in apps], [("Brave", 2)])
            self.assertAlmostEqual(apps[0].cpu_percent, 100.0)
            self.assertEqual(apps[0].disk_rate, 4096)
            self.assertEqual(apps[0].swap_bytes, 16 * 1024)
            self.assertEqual(sorted(item.name for item in others), ["cupsd", "gsd-power"])
            self.assertIsNone(next(item for item in others if item.name == "cupsd").disk_read_rate)  # not readable: unknown, never zero


if __name__ == "__main__":
    unittest.main()
