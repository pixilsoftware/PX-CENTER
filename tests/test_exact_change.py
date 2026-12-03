import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from px_center import exact_change as X
from px_center.update_installer import Step, explain

TABLE = """Package      Arch   Version        Repository      Size
Removing:
 gnome-chess x86_64 0:50.1-1.fc45  fedora       2.9 MiB
Removing unused dependencies:
 gnuchess    x86_64 0:6.3.0-3.fc45 fedora       4.8 MiB

Transaction Summary:
 Removing:           2 packages
"""
MORE = TABLE.replace("Transaction Summary:", " stockfish   x86_64 0:17-1.fc45    fedora       1.0 MiB\n\nTransaction Summary:")


class PlanTests(unittest.TestCase):
    def test_the_plan_is_each_package_with_its_kind_of_change(self):
        self.assertEqual(X.plan_of(TABLE), (("remove", "gnome-chess"), ("remove", "gnuchess")))
        self.assertEqual(X.plan_of(""), ())
        upgrade = "Upgrading:\n vim-enhanced x86_64 2:9.1-2 updates 2 MiB\n   replacing vim-enhanced x86_64 2:9.1-1 @System 2 MiB\nInstalling dependencies:\n x x86_64 1-1 fedora 1 KiB\n"
        self.assertEqual(X.plan_of(upgrade), (("install", "x"), ("upgrade", "vim-enhanced")))

    def test_only_an_administrator_dnf_change_with_a_plan_is_held(self):
        step = Step("Remove", ("pkexec", "dnf5", "remove", "--assumeyes", "gnome-chess"), done="Removed.")
        held = X.exact(step, X.plan_of(TABLE))
        self.assertEqual(held.command[:5], ("pkexec", "/usr/bin/python3", "-I", "-c", X.GUARD))
        self.assertEqual(json.loads(held.command[5]), [["remove", "gnome-chess"], ["remove", "gnuchess"]])
        self.assertEqual(held.command[6:], ("--", "dnf5", "remove", "--assumeyes", "gnome-chess"))   # the step itself, word for word
        self.assertEqual((held.label, held.done), ("Remove", "Removed."))
        for wrong in (Step("x", ("flatpak", "update", "-y")), Step("x", ("pkexec", "journalctl", "--vacuum-size=1G")), Step("x", ("pkexec", "dnf5", "offline", "clean"))):
            with self.assertRaises(ValueError): X.exact(wrong, (("remove", "a"),))
        with self.assertRaises(ValueError): X.exact(step, ())

    def test_the_log_names_the_guard_instead_of_printing_its_program(self):
        held = X.exact(Step("Remove", ("pkexec", "dnf5", "remove", "--assumeyes", "a")), (("remove", "a"),))
        shown = X.shown_command(held.command)
        self.assertNotIn("import", shown); self.assertIn(X.SHOWN, shown); self.assertTrue(shown.endswith("-- dnf5 remove --assumeyes a"))
        self.assertEqual(X.shown_command(("pkexec", "sh", "-c", "echo hi")), "pkexec sh -c echo hi")   # other programs as they are

    def test_a_refusal_reads_as_nothing_changed(self):
        held = X.exact(Step("Remove", ("pkexec", "dnf5", "remove", "--assumeyes", "a")), (("remove", "a"),))
        result = explain(held, X.CHANGED, "PX-CENTER: what this would change now is not what was shown")
        self.assertFalse(result.ok); self.assertTrue(result.untouched); self.assertTrue(result.message.startswith("Nothing was changed"))
        self.assertNotIn("Nothing was changed: what this", explain(Step("x", ("pkexec", "dnf5", "remove", "--assumeyes", "a")), X.CHANGED, "").message)


class GuardTests(unittest.TestCase):
    """The guard program itself, against a stand-in dnf5 that prints a table and records how it was run."""
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()); self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.folder)]))
        self.dnf = self.folder / "dnf5"; self.calls = self.folder / "calls"; self.table = self.folder / "table"
        self.dnf.write_text(f"#!/bin/sh\necho \"$*\" >> {self.calls}\ncase \"$*\" in *--assumeno*) cat {self.table}; exit 1;; esac\necho changed\n"); self.dnf.chmod(0o755)

    def _guard(self, shown, table):
        self.table.write_text(table)
        return subprocess.run([sys.executable, "-I", "-c", X.GUARD, json.dumps([list(row) for row in shown]), "--", str(self.dnf), "remove", "--assumeyes", "gnome-chess"],
                              capture_output=True, text=True, timeout=20)

    def test_the_same_change_runs_with_the_lists_dnf_just_used(self):
        done = self._guard(X.plan_of(TABLE), TABLE)
        self.assertEqual(done.returncode, 0, done.stderr); self.assertIn("changed", done.stdout)
        self.assertEqual(self.calls.read_text().splitlines(), ["remove --assumeno gnome-chess", "--setopt=metadata_expire=never remove --assumeyes gnome-chess"])

    def test_an_install_is_checked_against_fresh_lists_and_says_so_first(self):
        self.table.write_text("Installing:\n gnome-chess x86_64 1-1 fedora 1 KiB\n")
        done = subprocess.run([sys.executable, "-I", "-c", X.GUARD, json.dumps([["install", "gnome-chess"]]), "--", str(self.dnf), "install", "--assumeyes", "gnome-chess"],
                              capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 0, done.stderr); self.assertTrue(done.stdout.startswith("PX-CENTER: checking that this still does what was shown"))
        self.assertEqual(self.calls.read_text().splitlines(), ["--refresh install --assumeno gnome-chess", "--setopt=metadata_expire=never install --assumeyes gnome-chess"])

    def test_one_more_package_stops_it_before_anything_runs(self):
        done = self._guard(X.plan_of(TABLE), MORE)
        self.assertEqual(done.returncode, X.CHANGED); self.assertIn("now it would also remove stockfish", done.stdout)
        self.assertEqual(self.calls.read_text().splitlines(), ["remove --assumeno gnome-chess"])   # the change itself never ran

    def test_one_package_less_or_nothing_at_all_stops_it_too(self):
        done = self._guard(X.plan_of(MORE), TABLE)
        self.assertEqual(done.returncode, X.CHANGED); self.assertIn("it would no longer remove stockfish", done.stdout)
        done = self._guard(X.plan_of(TABLE), "No packages to remove.\n")
        self.assertEqual(done.returncode, X.CHANGED); self.assertIn("No packages to remove.", done.stdout)

    def test_a_shown_list_cannot_become_program_text(self):
        done = self._guard((("remove", "gnome-chess'); import os; os.system('touch /tmp/px-no"),), TABLE)
        self.assertEqual(done.returncode, X.CHANGED); self.assertFalse(Path("/tmp/px-no").exists())


class PreviewPlanTests(unittest.TestCase):
    def test_the_previews_keep_the_plan_they_showed(self):
        from px_center.maintenance import removal_preview
        preview = removal_preview("gnome-chess", run=lambda arguments, timeout=90: SimpleNamespace(stdout=TABLE + " 7.7 MiB will be freed\n", stderr="", returncode=1))
        self.assertEqual(preview.plan, (("remove", "gnome-chess"), ("remove", "gnuchess")))


if __name__ == "__main__":
    unittest.main()
