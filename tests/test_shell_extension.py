"""The GNOME Shell extension: metadata, its readings logic (run under gjs) and a load check."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "shell-extension" / "px-center@pixilsoftware.github.io"
GJS = shutil.which("gjs")

STUB = """const _stub = () => new Proxy(function () {}, {
  get: (_t, key) => key === 'prototype' ? {} : key === Symbol.toPrimitive ? () => '' : _stub(),
  apply: () => _stub(), construct: () => _stub()});
"""


def stubbed_source(source: str) -> str:
    """Replace Shell-only imports (gi:// and resource://) with inert stand-ins; keep local ones."""
    lines = []
    for line in source.splitlines():
        match = re.match(r"import (.+) from '((?:gi|resource):.+)';$", line)
        if not match:
            lines.append(line); continue
        names = match.group(1).strip()
        if names.startswith("* as "): lines.append(f"const {names[5:]} = _stub();")
        elif names.startswith("{"): lines.extend(f"const {name.strip()} = _stub();" for name in names.strip("{}").split(","))
        else: lines.append(f"const {names} = _stub();")
    return STUB + "\n".join(lines)


class ExtensionTests(unittest.TestCase):
    def test_metadata_matches_the_folder_and_this_shell(self):
        metadata = json.loads((EXTENSION / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["uuid"], EXTENSION.name)
        shell = shutil.which("gnome-shell")
        if shell:
            version = subprocess.run([shell, "--version"], capture_output=True, text=True).stdout.split()[-1].split(".")[0]
            self.assertIn(version, metadata["shell-version"])

    def test_extension_reads_the_same_settings_the_app_writes(self):
        from px_center.settings import CHOICES, Settings
        source = (EXTENSION / "extension.js").read_text(encoding="utf-8")
        def js_list(pattern):
            return tuple(json.loads(re.search(pattern, source).group(1).replace("'", '"')))
        self.assertEqual(js_list(r"const ORDER = (\[[^\]]*\])"), CHOICES["desktop_widgets"])
        self.assertEqual(js_list(r"desktop_widgets: (\[[^\]]*\])"), Settings().desktop_widgets)
        self.assertEqual(js_list(r"const PANEL_ORDER = (\[[^\]]*\])"), CHOICES["panel_items"])
        self.assertEqual(js_list(r"panel_items: (\[[^\]]*\])"), Settings().panel_items)
        for name in CHOICES["panel_items"]: self.assertRegex(source, rf"\n    {name}: \{{title: '[^']+', label: (null|'[A-Z]{{3,4}}'), icon: (null|'[a-z-]+'), needs: '[a-z-]+'\}}")

    def test_place_pace_and_units_are_saved_safely_and_read_by_the_extension(self):
        from px_center.settings import Settings, load_settings, update_settings
        from px_center.settings_view import SHELL_PACES, SHELL_PACES_TITLES
        source = (EXTENSION / "extension.js").read_text(encoding="utf-8")
        defaults = Settings()
        self.assertEqual((defaults.panel_position, defaults.shell_interval, defaults.shell_fahrenheit, defaults.shell_bits), (2, 2, False, False))
        self.assertRegex(source, r"panel_position: 2, shell_interval: 2, shell_fahrenheit: false, shell_bits: false")
        for name in ("raw.panel_position", "raw.shell_interval", "raw.shell_fahrenheit", "raw.shell_bits"): self.assertIn(name, source)
        self.assertEqual(tuple(json.loads(re.search(r"const POSITIONS = (\[[^\]]*\])", source).group(1).replace("'", '"'))), ("left", "center", "right"))
        self.assertEqual(len(SHELL_PACES), len(SHELL_PACES_TITLES)); self.assertIn(defaults.shell_interval, SHELL_PACES)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            saved = update_settings(path, panel_position=0, shell_interval=5, shell_fahrenheit=True, shell_bits=True)
            self.assertEqual((saved.panel_position, saved.shell_interval, saved.shell_fahrenheit, saved.shell_bits), (0, 5, True, True))
            path.write_text(json.dumps({"panel_position": 9, "shell_interval": 0, "shell_fahrenheit": "yes", "shell_bits": 1}), encoding="utf-8")
            odd = load_settings(path)
            self.assertEqual((odd.panel_position, odd.shell_interval, odd.shell_fahrenheit, odd.shell_bits), (2, 1, False, False))   # out of range is pulled back in

    def test_each_widget_is_hidden_small_or_large_and_the_others_are_left_alone(self):
        from px_center.settings import CHOICES, Settings
        from px_center.settings_view import WIDGET_SIZES, WIDGET_TITLES, widget_choice, widget_size
        self.assertEqual(WIDGET_SIZES, ("Hidden", "Small", "Large")); self.assertEqual(tuple(WIDGET_TITLES), CHOICES["desktop_widgets"])
        self.assertEqual(CHOICES["desktop_widgets_small"], CHOICES["desktop_widgets"]); self.assertEqual(Settings().desktop_widgets_small, ())
        start = Settings(desktop_widgets=("cpu", "memory", "network"), desktop_widgets_small=("memory",))
        self.assertEqual([widget_size(start, name) for name in ("cpu", "memory", "battery")], [2, 1, 0])
        self.assertEqual(widget_choice(start, "battery", 1), {"desktop_widgets": ("cpu", "memory", "network", "battery"), "desktop_widgets_small": ("memory", "battery")})
        self.assertEqual(widget_choice(start, "memory", 2), {"desktop_widgets": ("cpu", "memory", "network"), "desktop_widgets_small": ()})
        self.assertEqual(widget_choice(start, "memory", 0), {"desktop_widgets": ("cpu", "network"), "desktop_widgets_small": ()})
        source = (EXTENSION / "extension.js").read_text(encoding="utf-8")
        self.assertIn("raw.desktop_widgets_small", source); self.assertIn("desktop_widgets_small: []", source)

    def test_every_top_bar_figure_has_its_room_set_aside(self):
        """A figure missing from WIDEST gave its label no text, and GNOME Shell stopped (seen headless on 2026-12-03)."""
        import re
        code = (EXTENSION / "extension.js").read_text(encoding="utf-8")
        order = re.findall(r"'([a-z]+)'", re.search(r"const PANEL_ORDER = \[([^\]]*)\]", code).group(1))
        widest = set(re.findall(r"([a-z]+): '", re.search(r"const WIDEST = \{([^}]*)\}", code).group(1)))
        panel = set(re.findall(r"^    ([a-z]+): \{title:", re.search(r"const PANEL = \{(.*?)\n\};", code, re.S).group(1), re.M))
        self.assertEqual(set(order) - widest, set()); self.assertEqual(set(order) - panel, set())

    def test_settings_page_offers_every_top_bar_figure(self):
        from px_center.settings import CHOICES
        from px_center.settings_view import PANEL_TITLES
        self.assertEqual(tuple(PANEL_TITLES), CHOICES["panel_items"])
        for _title, sample in PANEL_TITLES.values(): self.assertLessEqual(len(sample), 8)   # the top bar is small: every figure stays very short

    @unittest.skipUnless(GJS, "gjs is not installed")
    def test_readings_logic(self):
        result = subprocess.run([GJS, "-m", str(ROOT / "tests" / "js" / "test_readings.js")], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.strip(), "ok", result.stderr)

    @unittest.skipUnless(GJS, "gjs is not installed")
    def test_extension_module_loads(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("readings.js",): shutil.copy(EXTENSION / name, Path(directory) / name)
            (Path(directory) / "extension.js").write_text(stubbed_source((EXTENSION / "extension.js").read_text(encoding="utf-8")), encoding="utf-8")
            result = subprocess.run([GJS, "-m", str(ROOT / "tests" / "js" / "check_extension.js"), str(Path(directory) / "extension.js")],
                                    capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.strip(), "ok", result.stderr)



class ManagerTests(unittest.TestCase):
    def runner(self, enabled_list="@as []", info_ok=False):
        calls = []
        def run(arguments):
            calls.append(arguments)
            if arguments[:2] == ["gnome-extensions", "info"]:
                return subprocess.CompletedProcess(arguments, 0 if info_ok else 2, "Enabled: Yes\nState: ACTIVE\n" if info_ok else "", "")
            if arguments[:2] == ["gnome-extensions", "enable"]:
                return subprocess.CompletedProcess(arguments, 2, "", "Extension does not exist")
            if arguments[:3] == ["gsettings", "get", "org.gnome.shell"]:
                return subprocess.CompletedProcess(arguments, 0, enabled_list + "\n", "")
            return subprocess.CompletedProcess(arguments, 0, "", "")
        return run, calls

    def test_install_copies_the_extension_and_adds_it_to_the_login_list_without_dropping_others(self):
        from px_center.shell_extension import UUID, ShellExtensionManager
        run, calls = self.runner("['dash-to-dock@micxgx.gmail.com']")
        with tempfile.TemporaryDirectory() as home:
            manager = ShellExtensionManager(EXTENSION, Path(home), run, Path(home) / "state", gnome=True)
            if not (Path("/usr/share/gnome-shell/extensions") / UUID).is_dir():
                self.assertFalse(manager.status().installed)
            self.assertTrue(manager.install())
            self.assertTrue((manager.user_directory / "extension.js").is_file())
            self.assertEqual(calls[-1], ["gsettings", "set", "org.gnome.shell", "enabled-extensions", f"['dash-to-dock@micxgx.gmail.com', '{UUID}']"])
            status = manager.status()
            self.assertTrue(status.installed and status.up_to_date)
            (manager.user_directory / "extension.js").write_text("// old copy")
            self.assertFalse(manager.status().up_to_date)

    def test_status_words(self):
        from px_center.shell_extension import ExtensionStatus
        self.assertIn("Log out", ExtensionStatus(True, True, True, False).summary)
        self.assertEqual(ExtensionStatus(True, True, True, True).summary, "Installed and running.")
        self.assertIn("Not installed", ExtensionStatus(False, True, False, False).summary)
        self.assertIn("Log out and back in to start using the new version", ExtensionStatus(True, True, True, True, True).summary)

    def test_the_status_line_says_the_real_reason_the_extension_is_not_running(self):
        from px_center.shell_extension import ExtensionStatus, version_range
        supported = ("47", "48", "49", "50")
        newer = ExtensionStatus(True, True, True, False, shell="51.1", supported=supported, state="OUT OF DATE", seen_since_install=True)
        self.assertEqual(newer.summary, "Installed, but it cannot start on this computer: it was made for GNOME 47 to 50, and this computer has GNOME 51. A newer version of PX-CENTER is needed.")
        self.assertFalse(newer.can_start); self.assertNotIn("Log out", newer.summary)
        before = ExtensionStatus(False, True, False, False, shell="51.1", supported=supported)
        self.assertTrue(before.summary.startswith("It cannot start on this computer")); self.assertFalse(before.can_start)   # said before anything is installed
        self.assertTrue(ExtensionStatus(False, True, False, False, shell="50.6", supported=supported).can_start)
        self.assertTrue(ExtensionStatus(False, True, False, False, shell="", supported=supported).can_start)                  # unknown: GNOME decides at login
        self.assertIn("need the GNOME desktop", ExtensionStatus(False, True, False, False, gnome=False).summary)
        self.assertIn("every extension is switched off", ExtensionStatus(True, True, True, False, extensions_off=True).summary)
        broken = ExtensionStatus(True, True, True, False, state="ERROR", error="TypeError: x is not a function").summary
        self.assertIn("could not start it because of an error", broken); self.assertIn("TypeError: x is not a function", broken); self.assertNotIn("Log out", broken)
        self.assertIn("not made for this version of GNOME", ExtensionStatus(True, True, True, False, state="OUT OF DATE").summary)
        waiting = ExtensionStatus(True, True, True, False, state="INITIALIZED", seen_since_install=True).summary
        self.assertIn("GNOME did not start it (it reports: initialized)", waiting)
        self.assertIn("Log out and back in to start it", ExtensionStatus(True, True, True, False, state="").summary)        # freshly installed, same login
        self.assertEqual((version_range(("50",)), version_range(("50", "51")), version_range(())), ("50", "50 to 51", "another version"))

    def test_status_reads_the_gnome_version_the_supported_versions_and_the_switch(self):
        from px_center.shell_extension import ShellExtensionManager, desktop_is_gnome, shell_started
        answers = {("gnome-shell", "--version"): "GNOME Shell 51.1\n", ("gsettings", "get", "org.gnome.shell", "disable-user-extensions"): "true\n",
                   ("gnome-extensions", "info"): "  Enabled: Yes\n  State: OUT OF DATE\n"}
        calls = []
        def runner(arguments):
            calls.append(arguments)
            text = next((value for key, value in answers.items() if tuple(arguments[:len(key)]) == key), "")
            return subprocess.CompletedProcess(arguments, 0, text, "")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); manager = ShellExtensionManager(EXTENSION, root / "data", runner, root / "state", gnome=True)
            status = manager.status()
            self.assertEqual((status.shell, status.extensions_off, status.state, status.installed), ("51.1", True, "OUT OF DATE", (Path("/usr/share/gnome-shell/extensions") / manager.user_directory.name).is_dir()))
            self.assertEqual(status.supported, tuple(json.loads((EXTENSION / "metadata.json").read_text())["shell-version"]))
            self.assertTrue(manager.install()); self.assertFalse(manager.status().seen_since_install)       # the same login: the shell started before the install
            note = root / "state" / "px-center" / "extension-installed.json"; note.write_text(json.dumps({"at": 1000.0}))
            self.assertEqual(manager.status().seen_since_install, shell_started() is not None)               # installed long ago: a running shell has seen it
            self.assertTrue(manager.turn_extensions_on()); self.assertEqual(calls[-1], ["gsettings", "set", "org.gnome.shell", "disable-user-extensions", "false"])
        self.assertTrue(desktop_is_gnome({"XDG_CURRENT_DESKTOP": "GNOME"}, lambda name: "/usr/bin/" + name)); self.assertTrue(desktop_is_gnome({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, lambda name: "/usr/bin/" + name))
        self.assertFalse(desktop_is_gnome({"XDG_CURRENT_DESKTOP": "KDE"}, lambda name: "/usr/bin/" + name)); self.assertFalse(desktop_is_gnome({"XDG_CURRENT_DESKTOP": "GNOME"}, lambda name: None))

    def test_the_shell_start_time_comes_from_the_kernels_own_figures(self):
        import os
        from px_center.shell_extension import shell_started
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory); (proc / "stat").write_text("cpu 1 2 3\nbtime 1000000\n"); ticks = os.sysconf("SC_CLK_TCK")
            def process(pid, name, start):
                (proc / str(pid)).mkdir(); (proc / str(pid) / "comm").write_text(name + "\n")
                (proc / str(pid) / "stat").write_text(f"{pid} ({name}) S " + " ".join(["0"] * 18) + f" {start * ticks} 0 0\n")
            process(10, "gnome-shell", 50); process(11, "gnome-shell", 900); process(12, "bash", 5); (proc / "self").mkdir()
            self.assertEqual(shell_started(proc), 1000050.0)                      # the session's shell, not a later helper copy
            self.assertIsNone(shell_started(proc, uid=os.getuid() + 12345)); self.assertIsNone(shell_started(proc / "missing"))

    def test_an_updated_copy_is_not_called_running_until_the_next_login(self):
        from px_center.shell_extension import FILES, ShellExtensionManager
        self.assertEqual(sorted(path.name for path in EXTENSION.iterdir()), sorted(FILES))   # the fingerprint covers every file
        source = (EXTENSION / "extension.js").read_text(encoding="utf-8")
        self.assertEqual(tuple(json.loads(re.search(r"const FILES = (\[[^\]]*\])", source).group(1).replace("'", '"'))), FILES)
        def runner(arguments):
            text = "  Enabled: Yes\n  State: ACTIVE\n" if arguments[:2] == ["gnome-extensions", "info"] else ""
            return subprocess.CompletedProcess(arguments, 0, text, "")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); manager = ShellExtensionManager(source=EXTENSION, data_home=root / "data", runner=runner, state_home=root / "state", gnome=True)
            self.assertTrue(manager.install())
            self.assertTrue(manager.status().restart_needed)   # the running shell never said which copy it loaded
            note = root / "state" / "px-center" / "extension.json"; note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text(json.dumps({"loaded": manager.fingerprint(manager.user_directory)}), encoding="utf-8")
            status = manager.status(); self.assertFalse(status.restart_needed); self.assertEqual(status.summary, "Installed and running.")
            (manager.user_directory / "stylesheet.css").write_text("/* changed since login */", encoding="utf-8")
            self.assertTrue(manager.status().restart_needed)

    def test_a_click_on_a_widget_opens_a_real_page(self):
        from px_center import app
        source = (EXTENSION / "extension.js").read_text(encoding="utf-8")
        pages = dict(re.findall(r"(\w+): '(\w+)'", re.search(r"const PAGES = \{([^}]*)\}", source).group(1)))
        from px_center.settings import CHOICES
        self.assertEqual(set(pages), set(CHOICES["desktop_widgets"]))
        app_source = Path(app.__file__).read_text(encoding="utf-8")
        for page in set(pages.values()) | {"notifications"}: self.assertIn(f'("{page}", "', app_source)
        self.assertIn('"--page="', app_source)

    def test_the_page_argument_opens_that_page_and_ignores_unknown_ones(self):
        import types
        from px_center.app import PXCenter
        opened = []
        window = types.SimpleNamespace(page_names=lambda: ("dashboard", "sensors", "updates"), _navigate_to=opened.append,
                                       updates=types.SimpleNamespace(check=lambda fresh: opened.append(f"check online={fresh}")))
        fake = types.SimpleNamespace(activate=lambda: opened.append("shown"), _main_window=lambda: window)
        line = lambda *arguments: types.SimpleNamespace(get_arguments=lambda: ["px-center", *arguments])
        PXCenter._on_command_line(fake, None, line("--page=sensors"))
        PXCenter._on_command_line(fake, None, line("--page=../../etc"))
        PXCenter._on_command_line(fake, None, line("--mini"))
        PXCenter._on_command_line(fake, None, line("--page=updates", "--check-updates"))
        self.assertEqual(opened, ["shown", "sensors", "shown", "shown", "shown", "updates", "check online=True"])

    def test_the_update_widget_gets_its_numbers_from_a_finished_check_only(self):
        from datetime import datetime
        from px_center.updates import UpdateCheck, UpdateItem, UpdateSourceResult, save_summary
        items = (UpdateItem("openssl", "3.0", "3.1", "updates", kind="security"), UpdateItem("gedit", "1", "2", "updates"), UpdateItem("org.app", "1", "2", "flathub"))
        good = UpdateCheck(datetime(2026, 11, 17, 16, 40), True, (UpdateSourceResult("Fedora packages", "updates_available", "", items[:2]), UpdateSourceResult("Flatpak applications", "updates_available", "", items[2:])))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "updates.json"
            self.assertTrue(save_summary(good, path))
            self.assertEqual(json.loads(path.read_text()), {"checked_at": "2026-11-17T16:40", "fresh": True, "total": 3, "security": 1})
            self.assertFalse(save_summary(UpdateCheck(datetime(2026, 11, 17, 17, 0), False, (UpdateSourceResult("Fedora packages", "failed", "No network."),)), path))
            self.assertEqual(json.loads(path.read_text())["total"], 3)   # a failed check does not erase the last good answer
            self.assertTrue(save_summary(UpdateCheck(datetime(2026, 11, 17, 18, 0), False, (UpdateSourceResult("Fedora packages", "no_updates", ""),)), path))
            self.assertEqual(json.loads(path.read_text())["total"], 0)


if __name__ == "__main__":
    unittest.main()
