import subprocess
import threading
import unittest

from my_fedora_center.updates import (SEP, UpdateCollector, UpdateItem, category_for, display_version, parse_advisories, parse_flatpak_size,
                                      parse_installed, parse_repoquery, total_download)

REPOQUERY = "\n".join(SEP.join(fields) for fields in (
    ("kernel", "x86_64", "6.18.2-200.fc44", "84000000", "120000000", "updates", "The Linux kernel", "https://kernel.org"),
    ("bind-libs", "x86_64", "32:9.18.51-3.fc44", "1300000", "4000000", "updates", "Libraries used by BIND", ""),
    ("firefox", "x86_64", "150.0-1.fc44", "70000000", "250000000", "updates", "Mozilla Firefox Web browser", ""))) + "\n"
INSTALLED = "\n".join(SEP.join(fields) for fields in (("kernel", "x86_64", "0:6.18.1-200.fc44"), ("bind-libs", "x86_64", "32:9.18.50-2.fc44"), ("firefox", "x86_64", "0:149.0-1.fc44"))) + "\n"
ADVISORIES = '[{"name":"FEDORA-2026-1","type":"security","severity":"Important","nevra":"bind-libs-32:9.18.51-3.fc44.x86_64"},' \
             '{"name":"FEDORA-2026-2","type":"bugfix","severity":"None","nevra":"firefox-150.0-1.fc44.x86_64"}]'


def runner_for(calls):
    def runner(args, _cancelled):
        calls.append(args)
        if args[:1] == ["rpm"]: return subprocess.CompletedProcess(args, 0, INSTALLED, "")
        if "advisory" in args: return subprocess.CompletedProcess(args, 0, ADVISORIES, "")
        if "repoquery" in args: return subprocess.CompletedProcess(args, 0, REPOQUERY, "")
        if args[:2] == ["flatpak", "list"]: return subprocess.CompletedProcess(args, 0, "org.gnome.Maps\t49.0\n", "")
        return subprocess.CompletedProcess(args, 0, "org.gnome.Maps\t50.0\tflathub\t12.5 MB\t40 MB\tMaps\tapp/org.gnome.Maps/x86_64/stable\n"
                                                    "org.gnome.Platform\t50\tflathub\t300 MB\t900 MB\tGNOME Platform\truntime/org.gnome.Platform/x86_64/50\n", "")
    return runner


class UpdateCollectorTests(unittest.TestCase):
    def test_versions_sizes_types_icons_and_restart_are_gathered_from_local_data(self):
        calls = []
        check = UpdateCollector(runner_for(calls), apps=lambda: {"firefox": ("org.mozilla.firefox", "Firefox")}).check()
        dnf, flatpak = check.sources
        items = {item.name: item for item in dnf.updates}
        self.assertEqual((items["kernel"].installed_version, items["kernel"].available_version), ("6.18.1-200.fc44", "6.18.2-200.fc44"))
        self.assertEqual((items["kernel"].download_size, items["kernel"].install_size, items["kernel"].restart, items["kernel"].category), (84000000, 120000000, True, "Kernel and boot"))
        self.assertEqual((items["bind-libs"].kind, items["bind-libs"].severity, items["bind-libs"].advisory), ("security", "Important", "FEDORA-2026-1"))
        self.assertEqual((items["firefox"].kind, items["firefox"].severity, items["firefox"].display_name, items["firefox"].icon), ("bugfix", "", "Firefox", "org.mozilla.firefox"))
        self.assertEqual(total_download(dnf.updates), 155300000)
        maps, platform = flatpak.updates
        self.assertEqual((maps.installed_version, maps.available_version, maps.download_size, maps.icon, maps.title), ("49.0", "50.0", 12500000, "org.gnome.Maps", "Maps"))
        self.assertEqual((platform.category, platform.icon), ("Runtime", ""))
        commands = [" ".join(args) for args in calls]
        self.assertTrue(all("--refresh" not in command for command in commands))  # a cached check stays offline
        self.assertTrue(any("--cacheonly -q repoquery --upgrades" in command for command in commands))
        self.assertTrue(any("--cached" in command for command in commands if command.startswith("flatpak remote-ls")))

    def test_no_updates_and_failed_or_missing_tools_are_distinguished(self):
        def no_updates(args, _cancelled): return subprocess.CompletedProcess(args, 0, "", "")
        self.assertEqual([source.state for source in UpdateCollector(no_updates, apps=dict).check().sources], ["no_updates", "no_updates"])
        def missing(_args, _cancelled): raise FileNotFoundError()
        self.assertEqual([source.state for source in UpdateCollector(missing, apps=dict).check().sources], ["tool_missing", "tool_missing"])
        def failed(args, _cancelled): return subprocess.CompletedProcess(args, 1, "", "cached metadata is unavailable")
        self.assertEqual([source.state for source in UpdateCollector(failed, apps=dict).check().sources], ["failed", "failed"])

    def test_fresh_and_cancelled_checks_are_explicit(self):
        calls = []
        UpdateCollector(runner_for(calls), apps=dict).check(fresh=True)
        self.assertTrue(any("--refresh" in args and "repoquery" in args for args in calls))
        self.assertTrue(any(args[:2] == ["flatpak", "remote-ls"] and "--cached" not in args for args in calls))
        cancelled = threading.Event(); cancelled.set()
        check = UpdateCollector(lambda args, _c: subprocess.CompletedProcess(args, 0, "", ""), apps=dict).check(cancelled=cancelled)
        self.assertEqual([source.state for source in check.sources], ["cancelled", "cancelled"])


class ParsingTests(unittest.TestCase):
    def test_parsers(self):
        self.assertEqual(parse_repoquery(REPOQUERY)[1]["download"], 1300000)
        self.assertEqual(parse_installed(INSTALLED)[("kernel", "x86_64")], "6.18.1-200.fc44")
        self.assertEqual(parse_advisories("not json"), {})
        self.assertEqual([parse_flatpak_size("12.5 MB"), parse_flatpak_size("1.2 GB"), parse_flatpak_size("?")], [12500000, 1200000000, None])
        self.assertEqual(display_version("1:26.2.7.3-1.fc44"), "26.2.7.3-1.fc44")

    def test_categories(self):
        self.assertEqual([category_for(name, False) for name in ("kernel-core", "linux-firmware", "mesa-dri-drivers", "google-noto-sans-fonts", "glibc-devel",
                                                                 "python3-requests", "NetworkManager", "libX11", "gnome-shell", "curl")],
                         ["Kernel and boot", "Firmware", "Graphics and drivers", "Font", "Developer files", "Programming language", "System service", "Library", "Desktop",
                          "Command-line tool or component"])
        self.assertEqual(category_for("firefox", True), "Application")

    def test_restart_badge_skips_kernel_headers_and_tools(self):
        from my_fedora_center.updates import needs_restart
        self.assertEqual([needs_restart(name) for name in ("kernel-core", "kernel-modules", "kernel-headers", "kernel-devel", "glibc", "bind-libs")],
                         [True, True, False, False, True, False])


if __name__ == "__main__":
    unittest.main()


class CheckWordingTests(unittest.TestCase):
    def test_a_running_check_says_which_kind_and_for_how_long(self):
        from my_fedora_center.updates_view import checking_text
        self.assertEqual(checking_text(False, 2.7), "Reading the saved update list… 2 s")
        self.assertEqual(checking_text(True, 5), "Checking online: downloading the latest update list… 5 s")
        self.assertIn("1 min 05 s", checking_text(True, 65)); self.assertIn("several minutes", checking_text(True, 65))

    def test_a_finished_check_always_says_that_it_ended_and_what_it_found(self):
        from datetime import datetime
        from my_fedora_center.updates_view import check_result_text
        at = datetime(2026, 11, 25, 22, 1)
        self.assertEqual(check_result_text(True, at, True, 2, 48.2), ("Online check finished at 22:01 (took 48 s): 2 updates.", True))
        self.assertEqual(check_result_text(True, at, True, 0, 1.0), ("Online check finished at 22:01: no updates.", True))
        text, good = check_result_text(False, at, True, 1)
        self.assertTrue(good); self.assertIn("Saved list read at 22:01: 1 update.", text); self.assertIn("Check Online", text)
        text, good = check_result_text(True, at, False, 0, 30)
        self.assertFalse(good); self.assertIn("ended at 22:01 (took 30 s) without a usable result", text)
