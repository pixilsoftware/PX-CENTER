from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "bin" / "install-launcher"
LAUNCHER = ROOT / "bin" / "px-center"


class LauncherTests(unittest.TestCase):
    def test_project_launcher_uses_its_own_directory(self):
        source = LAUNCHER.read_text(encoding="utf-8")
        self.assertIn('cd -- "$project_dir"', source)
        self.assertIn("/usr/bin/python3 -m px_center.app", source)

    def test_install_is_repeatable_and_uninstall_removes_only_the_launcher(self):
        with tempfile.TemporaryDirectory() as data_home:
            env = {"XDG_DATA_HOME": data_home, "HOME": data_home}
            for _ in range(2):
                result = subprocess.run([INSTALLER], text=True, capture_output=True, check=False, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
            desktop = Path(data_home) / "applications" / "io.github.pixilsoftware.PXCenter.desktop"
            self.assertTrue(desktop.is_file())
            entry = desktop.read_text(encoding="utf-8")
            self.assertIn("Name=PX-CENTER", entry)
            self.assertIn(f'Exec="{ROOT}/bin/px-center"', entry)
            self.assertIn("Icon=io.github.pixilsoftware.PXCenter", entry)
            icon = Path(data_home) / "icons" / "hicolor" / "scalable" / "apps" / "io.github.pixilsoftware.PXCenter.svg"
            self.assertEqual(icon.read_bytes(), (ROOT / "data" / "icons" / icon.name).read_bytes())
            result = subprocess.run([INSTALLER, "uninstall"], text=True, capture_output=True, check=False, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(desktop.exists())
            self.assertFalse(icon.exists())
