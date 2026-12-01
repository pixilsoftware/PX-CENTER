import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from my_fedora_center import power_access as P


class PowerAccessTests(unittest.TestCase):
    def _counters(self, root: Path) -> list[Path]:
        made = []
        for name in ("intel-rapl:0", "intel-rapl:1"):
            zone = root / "powercap" / name; zone.mkdir(parents=True)
            counter = zone / "energy_uj"; counter.write_text("1\n"); counter.chmod(0o400); made.append(counter)
        return made

    def test_turning_on_writes_exactly_the_rule_and_opens_the_counters_that_exist(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); rule = root / "rules.d" / "power.rules"; rule.parent.mkdir(); counters = self._counters(root)
            script = P.enable_script(rule, "/usr/bin/true", str(root / "powercap" / "intel-rapl:*" / "energy_uj"))
            done = subprocess.run(["/usr/bin/sh", "-c", script], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(rule.read_text(), P.RULE_TEXT + "\n")           # %p and the quotes arrive untouched
            self.assertEqual(stat.S_IMODE(rule.stat().st_mode), 0o644)
            self.assertTrue(P.rule_installed(rule))
            for counter in counters: self.assertEqual(stat.S_IMODE(counter.stat().st_mode), 0o444)

    def test_turning_off_removes_the_rule_and_closes_the_counters(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); rule = root / "power.rules"; rule.write_text("x\n"); counters = self._counters(root)
            for counter in counters: counter.chmod(0o444)
            script = P.disable_script(rule, "/usr/bin/true", str(root / "powercap" / "intel-rapl:*" / "energy_uj"))
            done = subprocess.run(["/usr/bin/sh", "-c", script], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertFalse(rule.exists()); self.assertFalse(P.rule_installed(rule))
            for counter in counters: self.assertEqual(stat.S_IMODE(counter.stat().st_mode), 0o400)

    def test_a_computer_without_power_counters_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); rule = root / "power.rules"
            pattern = str(root / "powercap" / "intel-rapl:*" / "energy_uj")
            self.assertEqual(subprocess.run(["/usr/bin/sh", "-c", P.enable_script(rule, "/usr/bin/true", pattern)]).returncode, 0)
            self.assertEqual(subprocess.run(["/usr/bin/sh", "-c", P.disable_script(rule, "/usr/bin/true", pattern)]).returncode, 0)

    def test_a_rule_that_could_not_be_written_is_reported_as_a_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            rule = Path(temporary) / "no-such-folder" / "power.rules"
            done = subprocess.run(["/usr/bin/sh", "-c", P.enable_script(rule, "/usr/bin/true", "/nonexistent/*")], capture_output=True)
            self.assertNotEqual(done.returncode, 0)

    def test_the_steps_ask_for_the_password_and_run_only_the_fixed_text(self):
        for step, script in ((P.enable_step(), P.enable_script()), (P.disable_step(), P.disable_script())):
            self.assertEqual(step.command, ("pkexec", "/usr/bin/sh", "-c", script))
        self.assertIn(str(P.RULE_PATH), P.enable_script()); self.assertIn(str(P.RULE_PATH), P.ENABLE_QUESTION)
        self.assertEqual(P.RULE_PATH.parent, Path("/etc/udev/rules.d"))
        # The rule opens the energy counter for reading and nothing else.
        rule_line = P.RULE_TEXT.splitlines()[-1]
        self.assertEqual(rule_line, 'SUBSYSTEM=="powercap", KERNEL=="intel-rapl:*", RUN+="/usr/bin/chmod a+r /sys/%p/energy_uj"')

    def test_a_rule_made_by_hand_under_another_name_is_not_taken_for_ours(self):
        with tempfile.TemporaryDirectory() as temporary:
            (Path(temporary) / "99-powercap.rules").write_text("x\n")
            self.assertFalse(P.rule_installed(Path(temporary) / P.RULE_PATH.name))


if __name__ == "__main__":
    unittest.main()
