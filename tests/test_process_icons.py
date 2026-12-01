import unittest

from my_fedora_center.process_icons import ProcessIconResolver, fallback_icon_name


class FakeAppInfo:
    def __init__(self, executable, icon, app_id=None):
        self._executable = executable
        self._icon = icon
        self._app_id = app_id

    def get_executable(self):
        return self._executable

    def get_icon(self):
        return self._icon

    def get_id(self):
        return self._app_id


class ProcessIconTests(unittest.TestCase):
    def test_exact_desktop_executable_match_uses_installed_app_icon(self):
        icon = object()
        resolver = ProcessIconResolver([FakeAppInfo("/usr/bin/example-app", icon)])
        self.assertIs(resolver.icon_for("example-app"), icon)

    def test_unmatched_and_kernel_processes_use_neutral_fallbacks(self):
        resolver = ProcessIconResolver([])
        self.assertIn("application-x-executable", resolver.icon_for("unknown-process").get_names())
        self.assertIn("system-run", resolver.icon_for("kworker/0:1").get_names())
        self.assertEqual(fallback_icon_name("unknown-process"), "application-x-executable-symbolic")

    def test_unambiguous_desktop_id_component_matches_flatpak_style_process_name(self):
        icon = object()
        resolver = ProcessIconResolver([FakeAppInfo("/usr/bin/flatpak", icon, "com.google.Chrome.desktop")])
        self.assertIs(resolver.icon_for("chrome"), icon)

    def test_ambiguous_desktop_id_component_uses_fallback(self):
        resolver = ProcessIconResolver([
            FakeAppInfo("/usr/bin/first", object(), "org.example.Viewer.desktop"),
            FakeAppInfo("/usr/bin/second", object(), "com.other.Viewer.desktop"),
        ])
        self.assertIn("application-x-executable", resolver.icon_for("viewer").get_names())
