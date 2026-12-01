from pathlib import Path
from datetime import datetime
import subprocess
import tempfile
import unittest

from my_fedora_center.software import SoftwareCollector, SoftwareItem, filter_items, format_size, sort_items

ROOT = Path(__file__).resolve().parents[1]  # tests run from any folder


def rpm_record(name="demo", epoch="0", version="1.2", release="3", arch="x86_64", size="1024", installed="1700000000", vendor="Fedora", summary="Demo package"):
    return "\x1f".join((name, epoch, version, release, arch, size, installed, vendor, summary)) + "\x1e"


class SoftwareCollectorTests(unittest.TestCase):

    def test_a_launcher_takes_its_version_from_the_package_that_installed_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            apps = Path(temporary) / "share" / "applications"; apps.mkdir(parents=True)
            for name in ("alpha", "byhand", "gamma"):
                (apps / f"{name}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={name.title()}\nExec={name}\n")
            asked = []
            def runner(args, _cancelled):
                if args[:2] != ["rpm", "-qf"]: return subprocess.CompletedProcess(args, 0, "", "")
                asked.extend(args[args.index("--") + 1:])
                # rpm answers in the order asked; the middle file belongs to no package, and rpm then ends with an error code
                return subprocess.CompletedProcess(args, 1, "alpha-pkg\x1f1.4.2\x1fx86_64\x1efile " + asked[1] + " is not owned by any package\ngamma-pkg\x1f48.0\x1fnoarch\x1e", "")
            source = SoftwareCollector(runner=runner, data_home=Path(temporary) / "none", data_dirs=(Path(temporary) / "share",)).desktop_apps()
            self.assertEqual(len(asked), 3)
            found = {item.name: (item.version, item.architecture) for item in source.items if item.name in ("Alpha", "Byhand", "Gamma")}   # the real system's Flatpak launchers are read too
            self.assertEqual(found, {"Alpha": ("1.4.2", "x86_64"), "Byhand": (None, None), "Gamma": ("48.0", "noarch")})

    def test_no_package_database_leaves_launchers_listed_without_a_version(self):
        with tempfile.TemporaryDirectory() as temporary:
            apps = Path(temporary) / "share" / "applications"; apps.mkdir(parents=True)
            (apps / "solo.desktop").write_text("[Desktop Entry]\nType=Application\nName=Solo\nExec=solo\n")
            def runner(args, _cancelled): raise FileNotFoundError()
            source = SoftwareCollector(runner=runner, data_home=Path(temporary) / "none", data_dirs=(Path(temporary) / "share",)).desktop_apps()
            self.assertIn(("Solo", None), [(item.name, item.version) for item in source.items])
    def test_rpm_parsing_preserves_epoch_architecture_metadata_and_size_meaning(self):
        collector = SoftwareCollector(runner=lambda args, cancelled: subprocess.CompletedProcess(args, 0, rpm_record(epoch="2"), ""))
        source = collector.rpm()
        item = source.items[0]
        self.assertEqual((source.state, item.identifier, item.version, item.architecture, item.size_bytes), ("ready", "demo-2:1.2-3.x86_64", "2:1.2-3", "x86_64", 1024))
        self.assertEqual(format_size(item.size_bytes), "1.0 KB")

    def test_rpm_malformed_and_large_lists_are_reported_without_silent_truncation(self):
        output = "".join(rpm_record(name=f"pkg{index}") for index in range(250)) + "bad\x1e"
        source = SoftwareCollector(runner=lambda args, cancelled: subprocess.CompletedProcess(args, 0, output, "")).rpm()
        self.assertEqual((source.state, len(source.items)), ("partial", 250))

    def test_flatpak_user_and_system_applications_remain_distinct_and_missing_tool_is_honest(self):
        row = "org.example.App\tExample App\tExample description\t2.0\tstable\tx86_64\tflathub\tuser\t2048\n"
        def runner(args, cancelled): return subprocess.CompletedProcess(args, 0, row.replace("user", "system") if "--system" in args else row, "")
        collector = SoftwareCollector(runner=runner)
        self.assertEqual((collector.flatpak("User").items[0].scope, collector.flatpak("System").items[0].scope), ("user", "system"))
        missing = SoftwareCollector(runner=lambda args, cancelled: (_ for _ in ()).throw(FileNotFoundError())).flatpak("User")
        self.assertEqual(missing.state, "unavailable")

    def test_desktop_launchers_are_identified_without_claiming_rpm_ownership(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); apps = root / "data" / "applications"; apps.mkdir(parents=True)
            (apps / "demo.desktop").write_text("[Desktop Entry]\nType=Application\nName=Demo\nExec=/usr/bin/demo\nComment=A demo\nIcon=demo-icon\n")
            (apps / "invalid.desktop").write_text("not valid")
            source = SoftwareCollector(runner=lambda args, cancelled: subprocess.CompletedProcess(args, 0, "", ""), data_home=root / "data", data_dirs=()).desktop_apps()
            self.assertEqual((source.state, source.items[0].kind, source.items[0].source), ("partial", "desktop_application", "Desktop entry"))

    def test_exact_trusted_flatpak_desktop_entry_supplies_local_icon(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); data_home = root / "data"
            target = data_home / "flatpak" / "app" / "org.example.App" / "active" / "export" / "share" / "applications" / "org.example.App.desktop"
            target.parent.mkdir(parents=True)
            target.write_text("[Desktop Entry]\nType=Application\nName=Example\nExec=flatpak run org.example.App\nIcon=org.example.App\n")
            exported = data_home / "flatpak" / "exports" / "share" / "applications"; exported.mkdir(parents=True)
            (exported / "org.example.App.desktop").symlink_to(target)
            flatpak = "org.example.App\tExample\tExample application\t1.0\tstable\tx86_64\torigin\tuser\t1024\n"
            def runner(args, _cancelled):
                return subprocess.CompletedProcess(args, 0, flatpak if args[0] == "flatpak" and "--user" in args else "", "")
            scan = SoftwareCollector(runner=runner, data_home=data_home, data_dirs=()).scan()
            app = next(item for item in scan.items if item.kind == "flatpak_application")
            self.assertEqual(app.icon_name, "org.example.App")

    def test_untrusted_flatpak_export_link_keeps_the_generic_icon(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); data_home = root / "data"; outside = root / "outside.desktop"
            outside.write_text("[Desktop Entry]\nType=Application\nName=Example\nExec=outside\nIcon=not-trusted\n")
            exported = data_home / "flatpak" / "exports" / "share" / "applications"; exported.mkdir(parents=True)
            (exported / "org.example.App.desktop").symlink_to(outside)
            flatpak = "org.example.App\tExample\tExample application\t1.0\tstable\tx86_64\torigin\tuser\t1024\n"
            def runner(args, _cancelled):
                return subprocess.CompletedProcess(args, 0, flatpak if args[0] == "flatpak" and "--user" in args else "", "")
            scan = SoftwareCollector(runner=runner, data_home=data_home, data_dirs=()).scan()
            app = next(item for item in scan.items if item.kind == "flatpak_application")
            self.assertEqual(app.icon_name, "application-x-executable-symbolic")

    def test_filtering_and_sorting_are_responsive_for_technical_and_application_items(self):
        items = tuple(SoftwareItem("rpm_package", f"pkg{index}", f"Package {index}", None, None, None, "RPM", index, None, None, None, "package-x-generic-symbolic") for index in range(500))
        items += (SoftwareItem("flatpak_application", "org.example.App", "Example App", "1", None, "Desktop app", "Flatpak", None, None, None, "user", "application-x-executable-symbolic"),)
        self.assertEqual(len(filter_items(items, "package 4", ("rpm_package",))), 111)
        self.assertEqual(sort_items(items, "size")[0].identifier, "pkg499")
        dated = SoftwareItem("rpm_package", "dated", "Dated", None, None, None, "RPM", None, datetime(2025, 1, 1), None, None, "package-x-generic-symbolic")
        self.assertEqual(sort_items((items[0], dated), "date")[0].identifier, "dated")

    def test_software_view_keeps_application_icons_and_package_metadata_columns(self):
        source = (ROOT / "my_fedora_center/software_view.py").read_text(encoding="utf-8")
        self.assertIn("Gio.ThemedIcon.new", source)
        self.assertIn("def _application_factory", source)
        self.assertIn('"Architecture", "architecture"', source)
        self.assertIn('"Type", "source"', source)
        self.assertIn("Incomplete: some could not be read", source)
        self.assertIn("def setup(_factory, item):", source)
        self.assertIn("image = item.get_child().get_first_child()", source)
        factory_source = source[source.index("def _application_factory"):]
        bind_source = factory_source[factory_source.index("def bind(_factory, item):"):]
        self.assertNotIn("box.append(image)", bind_source)
