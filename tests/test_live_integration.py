"""Window-level behavior and the text the app promises its users.

Behavior tests build the real window and replace each page's timers and activity hooks with
recorders, so nothing touches the system. The user-facing contracts at the end are the few
sentences whose wording is itself the requirement (privacy, honesty, safety); they are checked
as text on purpose.
"""
from pathlib import Path
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

ROOT = Path(__file__).resolve().parents[1]  # tests run from any folder

NETWORK_PAGE_MODULES = ("network_view", "network_view_helpers", "network_widgets", "network_budget", "network_tracking", "network_history", "network_details")


def network_page_source() -> str:
    """The Network page is split across mixin modules; its contracts apply to all of them together."""
    return "\n".join((ROOT / f"my_fedora_center/{name}.py").read_text(encoding="utf-8") for name in NETWORK_PAGE_MODULES)


class FakeTimer:
    def __init__(self): self.started = []; self.stopped = 0
    def start(self, seconds, callback): self.started.append(seconds)
    def stop(self): self.stopped += 1


_application = None


def make_window():
    global _application
    from my_fedora_center import app as mfc
    if _application is None:
        # NON_UNIQUE: if the real app is open, a unique test instance would become its remote
        # proxy, and GTK crashes when a window is added to a remote application.
        _application = mfc.MyFedoraCenter(); _application.set_flags(Gio.ApplicationFlags.NON_UNIQUE); _application.register(None)
    return mfc.MainWindow(_application)


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class WindowLifecycleTests(unittest.TestCase):
    PAGES_WITH_SET_ACTIVE = ("storage", "updates", "services", "hardware", "network", "diagnostics", "startup_apps", "software", "settings", "disk_health", "sensors")

    def setUp(self):
        Adw.init()
        self.window = make_window(); self.calls = []
        for name in self.PAGES_WITH_SET_ACTIVE:
            view = getattr(self.window, name)
            view.set_active = lambda active, name=name: self.calls.append((name, active))
        for name in ("dashboard", "performance"):
            getattr(self.window, name).set_monitoring = lambda active, name=name: self.calls.append((name, active))

    def tearDown(self):
        # Detach each window from the shared application; leftover windows made GTK crash
        # when the next test added another one.
        self.window.destroy()
        while GLib.MainContext.default().iteration(False): pass

    def active_pages(self):
        latest = {}
        for name, active in self.calls: latest[name] = active
        return sorted(name for name, active in latest.items() if active)

    def test_only_the_visible_page_is_active(self):
        for page in ("performance", "hardware", "network", "storage", "sensors", "disk_health", "dashboard"):
            self.calls.clear()
            self.window.stack.set_visible_child_name(page)
            self.assertEqual(self.active_pages(), [page])

    def test_closing_the_window_stops_every_live_page(self):
        self.window.network.shutdown = lambda: self.calls.append(("network", False))
        self.window.stack.set_visible_child_name("hardware"); self.calls.clear()
        self.window.emit("close-request")
        self.assertEqual(self.active_pages(), [])
        self.assertTrue({"dashboard", "performance", "hardware", "network"} <= {name for name, _active in self.calls})

    def test_every_sidebar_entry_opens_its_page_and_every_page_has_an_entry(self):
        from my_fedora_center.app import NAVIGATION_GROUPS
        sidebar = [name for _group, entries in NAVIGATION_GROUPS for name, _icon in entries]
        pages = [name for name, _title, _child in self.window._pages]
        self.assertEqual(sorted(sidebar), sorted(pages))
        self.assertEqual(len(sidebar), len(set(sidebar)))
        for name in sidebar:
            self.window.sidebar_list.select_row(self.window._rows[name])
            self.assertEqual(self.window.stack.get_visible_child_name(), name)

    def test_each_page_shows_only_its_own_header_action(self):
        for name in ("storage", "startup", "diagnostics"):
            self.window.stack.set_visible_child_name(name)
            visible = [page for page, action in self.window._header_actions.items() if action.get_visible()]
            self.assertEqual(visible, [name])


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class StartupCheckTests(unittest.TestCase):
    """The app's own check at opening fills the Dashboard's Quick look, using local data only."""

    def setUp(self):
        Adw.init(); self.window = make_window(); self.window._cancel_startup_checks()

    def tearDown(self):
        self.window.destroy()
        while GLib.MainContext.default().iteration(False): pass

    def test_quick_look_says_checking_then_shows_each_result_as_it_arrives(self):
        w = self.window; calls = []
        w.updates.check = lambda fresh: calls.append(("updates", fresh))
        w.startup_check._start = lambda *_a: calls.append(("startup",))
        w.diagnostics.load = lambda *_a: calls.append(("journal", w.diagnostics._choice(w.diagnostics.severity)))
        w.run_startup_checks()
        self.assertEqual(calls, [("updates", False), ("startup",), ("journal", "Errors and critical")])  # cached updates only
        self.assertEqual(w.dashboard.quick_rows["updates"].get_subtitle(), "Checking…")
        self.assertIn("nothing is downloaded", w.dashboard.checks_note.get_label())
        class Result: total_seconds = 12.5
        w.startup_check.last_result = Result(); w.dashboard._show_checks()
        self.assertEqual(w.dashboard.quick_rows["startup"].get_subtitle(), "Last startup took 12.5 s")
        self.assertEqual(w.dashboard.quick_rows["diagnostics"].get_subtitle(), "Checking…")

    def test_background_checks_survive_leaving_their_pages(self):
        w = self.window
        import threading
        w.updates._background = True; w.updates._cancel = threading.Event()
        w.updates.set_active(False); self.assertFalse(w.updates._cancel.is_set())
        w.diagnostics._background = True; w.diagnostics._cancel = threading.Event()
        w.diagnostics.set_active(False); self.assertFalse(w.diagnostics._cancel.is_set())


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class LiveSamplingTests(unittest.TestCase):
    def setUp(self):
        Adw.init()

    def check_interval(self, view, method, seconds):
        timer = FakeTimer(); view._monitor = timer
        getattr(view, method)(True)
        self.assertEqual(timer.started[:1], [seconds])
        getattr(view, method)(False)
        self.assertGreaterEqual(timer.stopped, 1)

    def test_live_pages_sample_at_their_documented_rates_and_stop(self):
        from my_fedora_center.apps_view import AppsView
        from my_fedora_center.dashboard_view import DashboardView
        from my_fedora_center.hardware_view import HardwareView
        from my_fedora_center.network_view import NetworkView
        from my_fedora_center.resources_view import ResourcesView
        for view, method, seconds in ((DashboardView(), "set_monitoring", 2), (ResourcesView(), "set_monitoring", 1),
                                      (AppsView(), "set_monitoring", 2), (HardwareView(), "set_active", 10), (NetworkView(), "set_active", 3)):
            with self.subTest(view=type(view).__name__):
                view.refresh = lambda *_args, **_kwargs: None
                for name in ("_refresh_dynamic", "_refresh_traffic"):
                    if hasattr(view, name): setattr(view, name, lambda *_args, **_kwargs: None)
                self.check_interval(view, method, seconds)

    def test_manual_pages_do_nothing_until_asked(self):
        from my_fedora_center.diagnostics_view import DiagnosticsView
        from my_fedora_center.startup_view import StartupView
        from my_fedora_center.updates_view import UpdatesView
        updates = UpdatesView(); diagnostics = DiagnosticsView(); started = []
        updates._collector.check = lambda *args: started.append("updates")
        diagnostics._collector.scan = lambda *args: started.append("journal")
        updates.set_active(True); diagnostics.set_active(True); StartupView()
        self.assertEqual(started, [])
        self.assertFalse(updates._busy); self.assertFalse(diagnostics._busy)


class UserFacingContractTests(unittest.TestCase):
    """Sentences whose wording is the requirement: they keep the app honest about what it knows."""

    CONTRACTS = {
        "startup_view.py": ["They do not establish a cause and should not be added together.", "Total time reported by systemd-analyze"],
        "updates_view.py": ["Uses the update list already saved on this computer", "from your update servers",
                            "No updates in the saved list does not confirm", "This check did not return usable update data",
                            "Other source results are unavailable or incomplete", "Checking never installs anything",
                            "installing asks for your password first", "there is no Cancel button"],
        "services_view.py": ["Services the computer needs are protected and cannot be changed here.", "they are not assumed to be completed or inactive"],
        "diagnostics_view.py": ["on their own they do not identify a cause", "older errors may not appear"],
        "storage_view.py": ["Nothing is deleted unless you tick files in the Trash and confirm. App cache can only be viewed here, never deleted.",
                            "Some sizes are partial, so the real figures can be larger."],
        "software_view.py": ["not space you would get back by removing them", "not the space you would get back by removing it"],
        "hardware_view.py": ["Their names alone do not establish a universal safe temperature range."],
        "dashboard_view.py": ["Reminders based on local readings. They are not a diagnosis.",
                              "Updates, startup time and errors are checked only when you run them on their pages."],
        "dashboard_insights.py": ["Local estimate, not a carrier balance.", "a busy source is not necessarily a problem",
                                  "History is saved while the Dashboard is open, or all the time with background recording on in Settings."],
        "resources_view.py": ["but it is not a utilization figure."],
        "app_controls_view.py": ["Anything not saved is lost.", "this cannot be undone until the app restarts",
                                 "if it does not close in time, it is not reopened."],
        "settings_view.py": ["Off by default.", "never contacts a network.", "nothing is downloaded or installed."],
        "apps_view.py": ["others show “—”"],
        "disk_health_view.py": ["A Good status cannot predict a sudden failure, so keep backups.", "your files are not changed"],
        "sensors.py": ["reading its sensors would wake it"],
    }

    def test_honesty_privacy_and_safety_wording_stays(self):
        for module, phrases in self.CONTRACTS.items():
            source = (ROOT / "my_fedora_center" / module).read_text(encoding="utf-8")
            for phrase in phrases:
                with self.subTest(module=module, phrase=phrase):
                    self.assertIn(phrase, source)

    def test_network_page_promises(self):
        source = network_page_source()
        for phrase in ("does not confirm internet access", "remaining data is not a guaranteed carrier balance", "Start Tracking", "Stop Tracking"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, source)


# These tests are about the pages themselves. Package work that happens to be running on the computer the tests run on
# (someone updating in a terminal) must not decide whether they pass, so nothing is looked for outside.
def setUpModule():
    from my_fedora_center import outside_changes, task_panel
    global _real_find, _real_holder
    _real_find = outside_changes.find; _real_holder = outside_changes.lock_holder
    outside_changes.find = lambda *_args, **_kwargs: None; outside_changes.lock_holder = lambda *_args, **_kwargs: None
    task_panel.CHANGES.stop_watching()


def tearDownModule():
    from my_fedora_center import outside_changes
    outside_changes.find = _real_find; outside_changes.lock_holder = _real_holder


if __name__ == "__main__":
    unittest.main()
