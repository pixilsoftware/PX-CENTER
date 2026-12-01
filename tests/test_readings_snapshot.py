import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

from my_fedora_center import readings_snapshot as R


def _write(root: Path, name: str, text: str, mode: int | None = None) -> Path:
    path = root / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)
    if mode is not None: path.chmod(mode)
    return path


def _no_commands(*_args, **_kwargs):
    raise FileNotFoundError("lspci")


class ReadingsSnapshotTests(unittest.TestCase):
    def _computer(self, root: Path) -> None:
        _write(root, "proc/cpuinfo", "processor\t: 0\nmodel name\t: Test CPU\nphysical id\t: 0\ncore id\t: 0\n\nprocessor\t: 1\nmodel name\t: Test CPU\nphysical id\t: 0\ncore id\t: 1\n")
        _write(root, "proc/meminfo", "MemTotal:       8000000 kB\n")
        _write(root, "sys/class/dmi/id/product_name", "Test Book\n"); _write(root, "sys/class/dmi/id/product_serial", "SECRET-SERIAL\n")
        _write(root, "sys/class/drm/card1/device/vendor", "0x8086\n"); _write(root, "sys/class/drm/card1/device/device", "0x7d45\n")
        _write(root, "sys/class/drm/card1/device/uevent", "DRIVER=xe\nPCI_SLOT_NAME=0000:00:02.0\n")
        _write(root, "sys/class/drm/card1-eDP-1/status", "connected\n")
        _write(root, "sys/class/power_supply/BAT0/type", "Battery\n"); _write(root, "sys/class/power_supply/BAT0/capacity", "55\n")
        _write(root, "sys/class/power_supply/BAT0/status", "Discharging\n"); _write(root, "sys/class/power_supply/BAT0/serial_number", "SECRET-BATTERY\n")
        _write(root, "sys/class/power_supply/mouse/type", "Battery\n"); _write(root, "sys/class/power_supply/mouse/scope", "Device\n")
        _write(root, "sys/class/powercap/intel-rapl:0/name", "package-0\n")
        _write(root, "sys/class/net/wlan0/address", "aa:bb:cc:dd:ee:ff\n")

    def test_only_the_listed_files_are_copied_and_nothing_that_identifies_the_computer(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); self._computer(root)
            files, locked = R.gather(root, run=_no_commands)
            self.assertEqual(files["sys/class/drm/card1/device/device"], "0x7d45\n")
            self.assertIn("sys/class/power_supply/mouse/scope", files)
            self.assertFalse([name for name in files if "serial" in name or "address" in name or "card1-eDP" in name])
            self.assertNotIn("SECRET", "".join(files.values())); self.assertEqual(locked, [])

    @unittest.skipIf(os.geteuid() == 0, "an administrator can read every file")
    def test_a_file_that_may_not_be_read_is_recorded_as_such_and_replays_as_such(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "from"; self._computer(root)
            counter = _write(root, "sys/class/powercap/intel-rapl:0/energy_uj", "1\n", 0)
            try:
                files, locked = R.gather(root, run=_no_commands)
                self.assertEqual(locked, ["sys/class/powercap/intel-rapl:0/energy_uj"]); self.assertNotIn(locked[0], files)
                report = Path(temporary) / "report.zip"
                with zipfile.ZipFile(report, "w") as bundle: R.add_to_bundle(bundle, files, locked)
                back = R.restore(report, Path(temporary) / "to")
                self.assertEqual(stat.S_IMODE((back / locked[0]).stat().st_mode), 0)
                self.assertIn("processor power closed to this user: True", R.describe(back))
            finally:
                counter.chmod(0o600)
                for path in (Path(temporary) / "to").rglob("energy_uj"): path.chmod(0o600)

    def test_a_report_replays_through_the_apps_own_readers(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "from"; self._computer(root)
            lspci = lambda *_a, **_k: SimpleNamespace(returncode=0, stdout='00:02.0 "VGA compatible controller [0300]" "Intel Corporation [8086]" "Meteor Lake-P [Intel Arc Graphics] [7d45]" -r08 "Dell [1028]" "Device [0c4f]"\n')
            files, locked = R.gather(root, run=lspci)
            report = Path(temporary) / "report.zip"
            with zipfile.ZipFile(report, "w") as bundle: R.add_to_bundle(bundle, files, locked, lambda text: text.replace("Test Book", "[computer]"))
            back = R.restore(report, Path(temporary) / "to")
            self.assertEqual((back / "sys/class/dmi/id/product_name").read_text(), "[computer]\n")   # cleaned on the way in
            text = R.describe(back)
            self.assertIn("Intel Arc Graphics", text); self.assertIn("driver='xe'", text)
            self.assertIn("Test CPU", text); self.assertIn("BAT0", text); self.assertNotIn("name='mouse'", text)

    def test_an_older_report_and_a_path_that_climbs_out_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            old = Path(temporary) / "old.zip"
            with zipfile.ZipFile(old, "w") as bundle: bundle.writestr("report.txt", "x")
            with self.assertRaises(ValueError): R.restore(old, Path(temporary) / "a")
            bad = Path(temporary) / "bad.zip"
            with zipfile.ZipFile(bad, "w") as bundle:
                bundle.writestr("readings/../../escaped.txt", "x"); bundle.writestr("readings/proc/meminfo", "MemTotal: 1 kB\n")
            R.restore(bad, Path(temporary) / "inner" / "b")
            self.assertFalse((Path(temporary) / "escaped.txt").exists()); self.assertFalse((Path(temporary) / "inner" / "escaped.txt").exists())

    def test_the_command_line_says_so_when_the_file_is_not_a_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            wrong = Path(temporary) / "notes.zip"; wrong.write_text("not a zip")
            self.assertEqual(R.main([str(wrong), str(Path(temporary) / "out")]), 1)
            self.assertEqual(R.main([]), 2)


if __name__ == "__main__":
    unittest.main()
