from pathlib import Path
import subprocess
import tempfile
import unittest

from my_fedora_center import container_apps
from my_fedora_center.container_apps import Launcher, check, launchers, split_key, upgrade_commands


def answer(text="", code=0): return subprocess.CompletedProcess([], code, text, "")


class Fake:
    """Stands in for podman: answers by what is asked inside which container."""
    def __init__(self, running=True, apt=True, installed="5.1", candidate="6.2", owner="claude-desktop: /usr/bin/claude-desktop\n", update_ok=True):
        self.running, self.apt, self.installed, self.candidate, self.owner, self.update_ok = running, apt, installed, candidate, owner, update_ok; self.calls = []

    def __call__(self, arguments, timeout=30):
        self.calls.append(arguments)
        if arguments[1] == "inspect": return answer("true\n" if self.running else "false\n")
        inner = [part for part in arguments[2:] if part not in ("--user", "root")][1:]
        if inner[:2] == ["sh", "-c"] and "apt-get" in inner[2]: return answer("/usr/bin/apt-get\n", 0 if self.apt else 1)
        if inner[:2] == ["apt-get", "update"]: return answer("", 0 if self.update_ok else 100)
        if inner[:2] == ["sh", "-c"] and "dpkg -S" in inner[2]: return answer(self.owner, 0 if self.owner else 1)
        if inner[:2] == ["apt-cache", "policy"]: return answer(f"{inner[2]}:\n  Installed: {self.installed}\n  Candidate: {self.candidate}\n")
        if inner[:2] == ["apt-cache", "show"]: return answer("Package: x\nSize: 191801640\n")
        return answer("", 1)


CLAUDE = (Launcher("claude-desktop", "claude-desktop", "Claude", "claude-desktop"),)


class ContainerAppTests(unittest.TestCase):
    def test_launchers_are_found_from_the_apps_menu_and_odd_names_are_left_out(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "claude.desktop").write_text("[Desktop Entry]\nName=Claude\nExec=distrobox enter -n claude-desktop -- claude-desktop\nIcon=claude-desktop\n")
            (folder / "gimp.desktop").write_text("[Desktop Entry]\nName=GIMP (on ubuntu)\nExec=/usr/bin/distrobox-enter -n ubuntu -- /usr/bin/gimp %U\n[Desktop Action new]\nExec=distrobox-enter -n ubuntu -- other\n")
            (folder / "plain.desktop").write_text("[Desktop Entry]\nName=Files\nExec=nautilus\n")
            (folder / "bad.desktop").write_text("[Desktop Entry]\nName=Bad\nExec=distrobox enter -n --rm -- ;rm\n")
            (folder / "hidden.desktop").write_text("[Desktop Entry]\nName=Hidden\nNoDisplay=true\nExec=distrobox enter -n box -- tool\n")
            self.assertEqual(launchers(folder), (Launcher("claude-desktop", "claude-desktop", "Claude", "claude-desktop"), Launcher("ubuntu", "gimp", "GIMP", "")))
        self.assertEqual(launchers(Path("/nonexistent/applications")), ()); self.assertIsNone(check(found=()))   # no container apps: nothing to show

    def test_an_update_is_found_with_its_versions_and_size_and_only_an_online_check_refreshes_the_lists(self):
        run = Fake(); found = check(False, run, CLAUDE)
        self.assertEqual([(u.key, u.title, u.installed, u.available, u.size) for u in found.updates], [("claude-desktop:claude-desktop", "Claude", "5.1", "6.2", 191801640)])
        self.assertEqual((found.checked, found.notes), (1, ())); self.assertFalse(any("update" in call for call in run.calls))
        online = Fake(); check(True, online, CLAUDE)
        self.assertIn(["podman", "exec", "--user", "root", "claude-desktop", "apt-get", "update", "-q"], online.calls)
        same = check(False, Fake(candidate="5.1"), CLAUDE); self.assertEqual((same.updates, same.checked), ((), 1))

    def test_what_cannot_be_checked_is_said_and_a_stopped_container_is_never_started(self):
        stopped = Fake(running=False); found = check(True, stopped, CLAUDE)
        self.assertEqual(found.checked, 0); self.assertIn("is not running", found.notes[0]); self.assertEqual(len(stopped.calls), 1)   # only asked whether it runs
        self.assertIn("does not support yet", check(False, Fake(apt=False), CLAUDE).notes[0])
        self.assertIn("not installed by the container's package tool", check(False, Fake(owner=""), CLAUDE).notes[0])
        self.assertIn("could not reach its software sources", check(True, Fake(update_ok=False), CLAUDE).notes[0])
        def missing(arguments, timeout=30): raise FileNotFoundError("podman")
        self.assertIn("podman", check(False, missing, CLAUDE).notes[0])

    def test_only_the_named_apps_are_upgraded_and_odd_names_never_reach_the_command(self):
        commands = upgrade_commands(("claude-desktop:claude-desktop", "ubuntu:gimp", "ubuntu:inkscape", "ubuntu:--purge", "bad name:x", "nocolon"))
        self.assertEqual(commands[0], ("claude-desktop", ("podman", "exec", "--user", "root", "--env", "DEBIAN_FRONTEND=noninteractive", "claude-desktop", "apt-get", "install", "--only-upgrade", "--assume-yes", "--", "claude-desktop")))
        self.assertEqual(commands[1][1][-3:], ("--", "gimp", "inkscape")); self.assertEqual(len(commands), 2)
        self.assertIsNone(split_key("box:--option")); self.assertEqual(split_key("box:pkg"), ("box", "pkg"))

    def test_the_updates_page_gets_a_source_only_when_container_apps_exist_and_can_install_them(self):
        from my_fedora_center.update_installer import InstallPlan, steps_for, stoppable
        from my_fedora_center.updates import UpdateCollector
        def runner(arguments, cancelled): return answer("")
        none = UpdateCollector(runner, lambda: {}, lambda fresh: None).check(False)
        self.assertNotIn(container_apps.SOURCE, [source.source for source in none.sources])
        some = UpdateCollector(runner, lambda: {}, lambda fresh: check(fresh, Fake(), CLAUDE)).check(False)
        source = next(source for source in some.sources if source.source == container_apps.SOURCE)
        self.assertEqual((source.state, source.updates[0].display_name, source.updates[0].name, source.updates[0].source), ("updates_available", "Claude", "claude-desktop:claude-desktop", "claude-desktop"))
        unchecked = UpdateCollector(runner, lambda: {}, lambda fresh: check(fresh, Fake(running=False), CLAUDE)).check(False)
        source = next(source for source in unchecked.sources if source.source == container_apps.SOURCE); self.assertEqual(source.state, "failed"); self.assertIn("not running", source.message)
        plan = InstallPlan((), (), containers=("claude-desktop:claude-desktop",)); self.assertFalse(plan.empty); self.assertTrue(InstallPlan((), ()).empty)
        step = steps_for(plan)[0]; self.assertEqual(step.label, "Apps in the container claude-desktop"); self.assertEqual(step.command[:4], ("podman", "exec", "--user", "root")); self.assertFalse(stoppable(step))

    def test_programs_put_in_place_by_hand_are_named_as_not_covered(self):
        from my_fedora_center.container_apps import untracked_apps, untracked_text
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory); bin_folder = home / ".local" / "bin"; bin_folder.mkdir(parents=True); (home / "Applications").mkdir()
            for name in ("claude", "codex", "codex.standalone.20261103.bak", ".hidden", "notes.txt"):
                (bin_folder / name).write_text("#!/bin/sh\n"); (bin_folder / name).chmod(0o644 if name == "notes.txt" else 0o755)
            (home / "Applications" / "Krita.AppImage").write_text("x"); (home / "Applications" / "readme.md").write_text("x"); (home / "tool.appimage").write_text("x"); (home / "photo.png").write_text("x")
            self.assertEqual(untracked_apps(home), ("claude", "codex", "Krita.AppImage", "tool.appimage"))
        self.assertEqual(untracked_apps(Path("/nonexistent/home")), ()); self.assertEqual(untracked_text(()), "")
        self.assertTrue(untracked_text(("claude", "codex")).startswith("Not covered here: claude, codex. These programs were put on this computer by hand"))
        self.assertIn("It updates itself or from where you got it.", untracked_text(("blip",))); self.assertIn("and 2 more", untracked_text(tuple(f"p{n}" for n in range(10))))


if __name__ == "__main__":
    unittest.main()
