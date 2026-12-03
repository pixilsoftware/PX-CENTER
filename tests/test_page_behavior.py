"""Behavior tests: feed each page known data and check what it shows, instead of searching its source text."""
from datetime import date, datetime
from pathlib import Path
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

GB = 1024 ** 3


def children(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        child = child.get_next_sibling()


def walk(widget):
    """Every widget under a widget, depth first."""
    for child in children(widget):
        yield child
        yield from walk(child)


def labels(widget):
    """All label texts under a widget, depth first."""
    found = []
    for child in children(widget):
        if isinstance(child, Gtk.Label): found.append(child.get_label())
        found.extend(labels(child))
    return found


def meter_rows(meter_list):
    """Rows of a MeterList grid: (name, figure)."""
    rows = {}
    for child in children(meter_list):
        column, row, _w, _h = meter_list.query_child(child)
        if isinstance(child, Gtk.Label): rows.setdefault(row, {})[column] = child.get_label()
    return [(cells.get(0), cells.get(2)) for _row, cells in sorted(rows.items())]


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class PageBehaviorTests(unittest.TestCase):
    def setUp(self):
        Adw.init()

    def test_disk_health_stays_on_the_chosen_drive_and_shows_an_administrator_reading(self):
        from dataclasses import replace
        from px_center.disk_health import GOOD, NO_REPORT_NOTE, DiskHealthCollector, HealthScan
        from px_center.disk_health_view import DiskHealthView
        blank = lambda name, serial: replace(DiskHealthCollector._no_smart(dict(object_path=f"/drives/{name}", model=name, serial=serial, firmware="", size=1000, removable=False, rotational=None), "USB", NO_REPORT_NOTE), device="/dev/sda")
        scan = HealthScan(datetime(2026, 11, 17, 16, 19), (blank("Inside", "A"), blank("Outside", "B")))
        view = DiskHealthView(); view._show(scan)
        view.drive_strip.select_child(view.drive_strip.get_child_at_index(1)); self.assertEqual(view._selected, "/drives/Outside")
        view._show(scan); self.assertEqual(view._selected, "/drives/Outside")                       # a refresh does not jump back to the first drive
        view._admin_read_done(scan.drives[1], replace(scan.drives[1], status=GOOD, health_percent=93), None)
        self.assertEqual(view._selected, "/drives/Outside"); self.assertEqual(view._scan.drives[1].health_percent, 93)
        self.assertIn("Good (93%)", labels(view.detail))                                             # the reading is what is shown, on the drive that was read
        from unittest import mock
        from px_center import disk_health_view
        with mock.patch.object(disk_health_view, "admin_read_reason", return_value=None):
            view._show(scan)
            buttons = [widget.get_label() for widget in walk(view.detail) if isinstance(widget, Gtk.Button)]
        self.assertIn("Read Again", buttons)                                                         # a reading can be repeated: the button does not vanish once the drive reads Good
        view._show(scan); self.assertEqual(view._scan.drives[1].health_percent, 93)                 # kept while the drive stays connected
        view._show(HealthScan(scan.checked_at, (scan.drives[0], replace(scan.drives[1], serial="C")))); self.assertIsNone(view._scan.drives[1].health_percent)   # another drive in its place: not reused

    def test_a_notification_with_an_ampersand_keeps_its_text(self):
        import tempfile
        from pathlib import Path
        from px_center.external_drives import connected_condition
        from px_center.notifications import NotificationCenter
        from px_center.notifications_view import NotificationsView
        with tempfile.TemporaryDirectory() as folder:
            center = NotificationCenter(Path(folder) / "notifications.json")
            center.record(connected_condition("Photos & Videos <1>"), datetime(2026, 11, 17, 19, 0))
            view = NotificationsView(center)
            row = view.list.get_first_child()
            self.assertEqual(row.get_title(), "Photos &amp; Videos &lt;1&gt; was connected")   # escaped for the row, so it is drawn as typed
            self.assertIn("Storage &amp; Cleanup", row.get_subtitle())

    def test_installing_shows_its_progress_beside_the_search_and_holds_the_other_buttons(self):
        from unittest import mock
        from px_center import software_view
        from px_center.software_install import Candidate, InstallPreview, SearchResult
        from px_center.software_view import SoftwareView
        view = SoftwareView()
        first, second = Candidate("flatpak", "org.a.App", "Alpha", "First", remote="flathub", scope="user"), Candidate("rpm", "beta", "Beta & Co", "Second")
        view._show_found("a", SearchResult((first, second, Candidate("rpm", "gamma", "Gamma", "Third", installed=True))))
        rows = list(children(view.find_results)); buttons = [row.install_buttons[0] for row in rows[:2]]
        self.assertEqual(rows[1].get_title(), "Beta &amp; Co"); self.assertFalse(hasattr(rows[2], "install_buttons"))   # an installed app has no Install button
        self.assertIs(view.install_task.get_parent(), view.find_results.get_parent())      # the progress is in the same card as the search, not below the long list
        started = []
        with mock.patch.object(software_view, "confirm", lambda _parent, _heading, _body, _action, on_yes, **_more: on_yes()), \
             mock.patch.object(view.install_task, "run", lambda title, steps, done, log, note=None: started.append((title, steps[0].command, note)) or True):
            view._confirm_install(buttons[0], first, InstallPreview(("Install Alpha 1.0",), "1 MB to download"))
        self.assertEqual(started[0][:2], ("Installing Alpha", ("flatpak", "install", "--user", "--noninteractive", "--assumeyes", "flathub", "org.a.App")))
        self.assertIn("keep using the computer", started[0][2]); self.assertNotIn("damage", started[0][2])   # a Flatpak app does not get the warning meant for system packages
        self.assertEqual((buttons[0].get_label(), buttons[0].get_sensitive(), buttons[1].get_sensitive()), ("Installing…", False, False))   # it visibly started, and one install runs at a time

    def test_security_page_lists_checks_and_offers_only_real_firewall_choices(self):
        from unittest import mock
        from px_center import security_view
        from px_center.security import Account, Firewall, Snapshot, checks_from
        from px_center.security_view import SecurityView
        firewall = Firewall(True, True, True, "FedoraWorkstation", ("dhcpv6-client", "ssh"), ("1025-65535/tcp", "1025-65535/udp"))
        accounts = (Account("sam", "Sam & Co", True, True),)
        snapshot = Snapshot(checks_from(firewall, "Enforcing", False, False, (True, 300), (2, "today"), accounts), firewall, accounts)
        ports = {"ssh": ("22/tcp",), "samba": ("445/tcp",), "kdeconnect": ("1714-1764/tcp", "1714-1764/udp")}
        view = SecurityView(read=lambda: snapshot); opened = []; view.navigate = opened.append
        with mock.patch.object(security_view, "service_ports", lambda name: ports.get(name, ())):
            view._show(snapshot, None)
        self.assertEqual(view.status.get_label(), "1 thing to look at: Security updates.")
        rows = {row.get_title(): row for row in children(view.firewall_list)}
        buttons = lambda row: [widget.get_label() for widget in walk(row) if isinstance(widget, Gtk.Button)]
        self.assertEqual(buttons(rows["Remote login (SSH)"]), ["Block…"]); self.assertEqual(buttons(rows["Sharing folders with other computers"]), ["Allow…"])
        self.assertEqual(buttons(rows["Phone link (KDE Connect, GSConnect)"]), [])            # inside the open range: allowing or blocking it would change nothing, so no button
        self.assertEqual(buttons(rows["Getting a network address (needed to stay online)"]), [])   # never offered for blocking
        self.assertNotIn("A website on this computer (HTTP)", rows)                           # the firewall here does not know that service: not offered
        self.assertEqual([row.get_title() for row in children(view.account_list)], ["Sam &amp; Co (you)"])
        updates = next(row for row in children(view.check_list) if row.get_title().startswith("Security updates"))
        next(widget for widget in walk(updates) if isinstance(widget, Gtk.Button)).emit("clicked"); self.assertEqual(opened, ["updates"])
        view._show(None, "TimeoutError"); self.assertIn("could not be read", view.status.get_label())

    def test_drivers_page_marks_a_part_without_a_driver_and_a_waiting_kernel(self):
        from px_center.drivers import DriverReport, Kernels, Part
        from px_center.drivers_view import DriversView
        report = DriverReport((Part("Graphics", "Intel UHD 620", "i915", "Intel's driver, built into the system. Nothing to install."), Part("Wi-Fi", "Odd & New Card", "")),
                              Kernels("7.2.13-200.fc44.x86_64", ("7.3.3-200.fc44.x86_64", "7.2.13-200.fc44.x86_64")), ("vboxdrv",), True)
        view = DriversView(read=lambda: report); opened = []; view.navigate = opened.append
        view._show(report, None)
        self.assertEqual(view.status.get_label(), "1 part has no driver and so does not work: wi-fi (Odd & New Card).")
        rows = list(children(view.parts_list))
        self.assertEqual([row.get_title() for row in rows], ["Graphics: Intel UHD 620", "Wi-Fi: Odd &amp; New Card"]); self.assertIn("does not work", rows[1].get_subtitle())
        self.assertIn("takes over the next time the computer restarts", view.kernel_headline.get_label())
        self.assertEqual([row.get_subtitle() for row in children(view.kernel_list)], ["Newest: starts at the next restart", "In use now"])
        self.assertIn("vboxdrv", view.outside_text.get_label()); self.assertIn("Secure Boot is on", view.secure_text.get_label())
        view.maintenance_button.emit("clicked"); self.assertEqual(opened, ["maintenance"])
        view._show(None, "OSError"); self.assertIn("could not be read", view.status.get_label())

    def test_updates_list_one_line_per_update_and_fold_the_rest(self):
        from px_center.updates import UpdateCheck, UpdateItem, UpdateSourceResult
        from px_center.updates_view import VISIBLE_ROWS, UpdatesView
        items = tuple(UpdateItem(f"package-{index}", "Installed version unavailable", f"1.{index}", "updates") for index in range(20))
        view = UpdatesView()
        view._show(UpdateCheck(datetime(2026, 11, 15, 19, 37), False, (UpdateSourceResult("Fedora packages", "updates_available", "20 package update(s) available.", items),)))
        self.assertTrue(view.summary.get_visible())
        self.assertEqual(view.summary_count.get_label(), "20 updates")
        self.assertFalse(view.status.get_visible())  # the summary already states count and freshness
        card = next(children(view.results))
        listing = next(child for child in children(card) if isinstance(child, Gtk.ListBox))
        self.assertEqual(len(list(children(listing))), VISIBLE_ROWS)
        more = next(child for child in children(card) if isinstance(child, Gtk.Expander))
        self.assertEqual(more.get_label(), f"Show {20 - VISIBLE_ROWS} more")
        self.assertNotIn("20 package update(s) available.", labels(card))  # no duplicate of the header count
        self.assertNotIn("Not reported by the update source. → 1.0", labels(card))  # unknown installed version is not shown

    def test_updates_with_none_keep_the_cached_caveat_visible(self):
        from px_center.updates import UpdateCheck, UpdateSourceResult
        from px_center.updates_view import UpdatesView
        view = UpdatesView()
        view._show(UpdateCheck(datetime(2026, 11, 15, 19, 37), False, (UpdateSourceResult("Fedora packages", "no_updates", "No updates in cached metadata."),)))
        self.assertTrue(view.status.get_visible())
        self.assertIn("does not confirm that the computer is up to date", view.status.get_label())

    def test_startup_phases_become_one_bar_with_a_figure_per_phase(self):
        from px_center.startup_check import StartupPhase, StartupResult, StartupService
        from px_center.startup_view import StartupView
        phases = (StartupPhase("Firmware", 14.5), StartupPhase("Boot loader", 10.4), StartupPhase("Linux kernel", 1.3), StartupPhase("Desktop and services", 22.5))
        services = tuple(StartupService(f"unit-{index}.service", 9.0 - index / 10) for index in range(10))
        view = StartupView()
        view._show(StartupResult("ok", "Startup completed in 48.7 seconds.", 48.7, phases, services, "raw"))
        self.assertFalse(view.status.get_visible())  # the hero number carries a successful result
        self.assertEqual(view.duration.get_label(), "48.7 seconds")
        legend = [label for label in labels(view.phase_legend)]
        self.assertIn("14.5 s · 30%", legend)
        self.assertEqual(len(meter_rows(view.units)), 10)
        self.assertIn("51%", view.phase_caption.get_label())

    def test_storage_share_card_and_review_buttons_only_where_review_exists(self):
        from px_center.storage_cleanup import DirectoryScan, StorageSpace
        from px_center.storage_view import StorageView
        view = StorageView()
        space = StorageSpace(68 * GB, 62 * GB, 6 * GB, 91.2)
        results = (DirectoryScan("Downloads", "User files", Path("/tmp/d"), 5 * GB, "complete", "Files you chose to download."),
                   DirectoryScan("User cache", "Cache", Path("/tmp/c"), 7 * GB, "partial", "Caches."),
                   DirectoryScan("Trash", "Trash", Path("/tmp/t"), 100 * 1024 ** 2, "complete", "Trash."))
        view._show_scan(space, results)
        self.assertTrue(view.share_card.get_visible())
        self.assertEqual([name for name, _figure in meter_rows(view.share_rows)], ["User cache", "Downloads", "Trash"])
        self.assertEqual(meter_rows(view.share_rows)[2][1], "104.9 MB · <1%")
        self.assertIn("partial", view.share_caption.get_label())
        rows = list(children(view.results))
        buttons = [any(isinstance(widget, Gtk.Button) for widget in self._descendants(row)) for row in rows]
        self.assertEqual(buttons, [False, True, True])
        self.assertIn("Less than 10% of the drive is free", view.space_caption.get_label())
        # The whole drive as one bar: everything else in use first, the measured folders by size, free space last; parts sum to the drive.
        parts = view.fill_bar.parts
        self.assertEqual([name for name, _value, _role in parts], ["System, apps and other files", "App cache", "Downloads", "Trash", "Free"])
        self.assertEqual(sum(value for _name, value, _role in parts), 68 * GB)
        self.assertEqual(parts[-1][1:], (6 * GB, None)); self.assertTrue(view.fill_bar.get_visible()); self.assertFalse(view.space_meter.get_visible())

    def test_trash_review_selects_without_deleting(self):
        from px_center.storage_cleanup import DetailItem, DetailReview
        from px_center.storage_view import StorageView
        view = StorageView()
        trash = view._collector.locations()[2][2]  # the real Trash path; items below are fake and never touched
        items = (DetailItem("big.zip", trash / "big.zip", "File", 5 * 1024 ** 2, "ready", device=1, inode=11),
                 DetailItem("small.png", trash / "small.png", "File", 300 * 1024, "ready", device=1, inode=12),
                 DetailItem("tiny.txt", trash / "tiny.txt", "File", 10, "ready", device=1, inode=13))
        view._show_review(DetailReview("Trash", trash, 5 * 1024 ** 2 + 300 * 1024 + 10, "ready", "Trash.", items), None)
        rows = [row for row in children(view.detail_rows) if row.has_css_class("storage-line")]
        self.assertEqual(len(rows), 2)  # items under 1 KB wait behind "Show more"
        self.assertFalse(view.review_delete_button.get_sensitive())
        next(widget for widget in self._descendants(rows[0]) if isinstance(widget, Gtk.CheckButton)).set_active(True)
        self.assertTrue(view.review_delete_button.get_sensitive())
        self.assertIn("1 file selected", view.selection_status.get_label())

    def test_diagnostics_overview_counts_severities_in_the_sample(self):
        from px_center.diagnostics import JournalEvent, JournalScan, JournalSource
        from px_center.diagnostics_view import DiagnosticsView
        events = tuple(JournalEvent(datetime(2026, 11, 15, 19, 0), severity, "System journal", "message", name, None, None, None, ())
                       for severity, name in ((3, "kernel"), (4, "gnome-shell"), (4, "gnome-shell"), (6, "systemd")))
        view = DiagnosticsView()
        view._scan = JournalScan(datetime(2026, 11, 15, 19, 0), (JournalSource("System journal", "ready", "ok", events),), "boot", "all", 100)
        view._render()
        self.assertTrue(view.summary.get_visible())
        self.assertEqual(meter_rows(view.severity_rows), [("Errors and critical", "1"), ("Warnings", "2"), ("Notices and info", "1")])
        self.assertEqual(meter_rows(view.source_rows)[0], ("gnome-shell", "2"))

    def test_battery_values_use_the_shared_meter(self):
        from px_center.charts import MeterBar
        from px_center.hardware_view import HardwareView
        panel = HardwareView._battery_visual(HardwareView.__new__(HardwareView), "Capacity health", 32.4, "Explanation")
        self.assertIn("32%", labels(panel))
        self.assertTrue(any(isinstance(child, MeterBar) for child in children(panel)))

    def test_dashboard_layouts_place_attention_first_when_narrow(self):
        from px_center.dashboard_view import DashboardView
        view = DashboardView()
        self.assertFalse(any(isinstance(widget, Adw.Clamp) for widget in self._descendants(view)))  # full width
        view.set_layout("narrow")
        self.assertEqual(view.grid.query_child(view.cards["panel"])[:2], (0, 0))
        last = view.tiles["network"].get_parent()   # the last tile has a row of its own and fills it, no orphan
        self.assertEqual((last.get_first_child(), last.get_last_child()), (view.tiles["network"], view.tiles["network"]))
        view.set_layout("wide")
        self.assertEqual(view.grid.query_child(view.cards["panel"]), (2, 0, 1, 5))  # a column beside all other cards
        self.assertEqual(view.grid.query_child(view.cards["activity"])[2], 2)

    def test_customizing_hides_and_reorders_without_leaving_holes(self):
        from px_center.dashboard_view import DashboardView
        view = DashboardView(); view.set_layout("wide")
        view.set_choices(("battery", "cpu"), ("wifi", "memory"))
        self.assertIsNone(view.tiles["memory"].get_parent()); self.assertIsNone(view.cards["panel"].get_parent())
        self.assertIs(view.tile_grid.get_first_child().get_first_child(), view.tiles["battery"])
        self.assertEqual([view.grid.query_child(view.cards[name]) for name in ("wifi", "memory")], [(0, 0, 2, 1), (2, 0, 1, 1)])
        view.set_choices((), ()); self.assertFalse(view.tile_grid.get_visible()); self.assertFalse(view.grid.get_visible())

    @staticmethod
    def _descendants(widget):
        for child in children(widget):
            yield child
            yield from PageBehaviorTests._descendants(child)


# These tests are about the pages themselves. Package work that happens to be running on the computer the tests run on
# (someone updating in a terminal) must not decide whether they pass, so nothing is looked for outside.
def setUpModule():
    from px_center import outside_changes, task_panel
    global _real_find, _real_holder
    _real_find = outside_changes.find; _real_holder = outside_changes.lock_holder
    outside_changes.find = lambda *_args, **_kwargs: None; outside_changes.lock_holder = lambda *_args, **_kwargs: None
    task_panel.CHANGES.stop_watching()


def tearDownModule():
    from px_center import outside_changes
    outside_changes.find = _real_find; outside_changes.lock_holder = _real_holder


if __name__ == "__main__":
    unittest.main()


class RowBindingTests(unittest.TestCase):
    def test_reused_row_drops_its_old_binding_whatever_wrapper_python_hands_out(self):
        from types import SimpleNamespace
        from px_center.design_system import hold, release
        child = SimpleNamespace(); events = []
        binding = lambda name: SimpleNamespace(unbind=lambda: events.append(name))
        item = lambda: SimpleNamespace(get_child=lambda: child)  # a new wrapper object each time, as PyGObject may give
        hold(item(), binding("old"))
        hold(item(), binding("new"))  # bind without a matching unbind: the old one must still go
        self.assertEqual(events, ["old"])
        release(item()); self.assertEqual(events, ["old", "new"])
        release(item()); self.assertEqual(events, ["old", "new"])


class CodecConfirmationTests(unittest.TestCase):
    def test_codecs_are_offered_only_after_a_clean_check_and_the_dialog_says_what_changes(self):
        from unittest import mock
        from px_center.maintenance import CodecPreview, SoftwareSources
        from px_center.maintenance_view import MaintenanceView
        Adw.init(); view = MaintenanceView(); sources = SoftwareSources(gpu_vendors=("intel",))
        with mock.patch("px_center.maintenance_view.confirm") as asked:
            view._confirm_codecs(sources, CodecPreview(problem="Installing the codecs would also remove vlc, which is not one of the media packages RPM Fusion replaces. Nothing was changed."))
            asked.assert_not_called(); self.assertTrue(view.sources_note.get_visible()); self.assertTrue(view.sources_note.get_label().startswith("Not installed: Installing the codecs would also remove vlc"))
            view._confirm_codecs(sources, CodecPreview(("ffmpeg", "x264-libs"), ("ffmpeg-free",), "46 MiB to download", "A Fedora upgrade or update that is prepared and waiting for a restart would be cancelled by this.",
                                                    plan=(("install", "ffmpeg"), ("install", "x264-libs"), ("remove", "ffmpeg-free"))))
            asked.assert_called_once(); body = asked.call_args[0][2]
            self.assertIn("2 packages will be installed or updated (46 MiB to download).", body); self.assertIn("ffmpeg-free", body); self.assertIn("would be cancelled", body); self.assertIn("password", body)
            self.assertFalse(view.sources_note.get_visible()); self.assertFalse(view._codec_checking)
            with mock.patch.object(view.task, "run") as ran:   # what runs is held to the plan that was shown
                asked.call_args[0][4](); steps = ran.call_args[0][1]
            from px_center.exact_change import GUARD
            self.assertEqual(steps[0].command[4], GUARD); self.assertIn('["remove", "ffmpeg-free"]', steps[0].command[5])
