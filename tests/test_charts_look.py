import unittest

from px_center import charts


class ToneTests(unittest.TestCase):
    def test_something_that_fills_up_turns_orange_then_red_as_it_nears_full(self):
        self.assertEqual([charts.tone_for(value) for value in (0, 42, 74.9, 75, 89.9, 90, 100)], ["good", "good", "good", "warn", "warn", "bad", "bad"])
        self.assertIsNone(charts.tone_for(None))

    def test_something_that_runs_out_is_read_the_other_way_round(self):
        # a battery: full is good news, nearly empty is the warning
        self.assertEqual([charts.tone_for(value, warn=30, bad=15, low_is_bad=True) for value in (100, 31, 30, 16, 15, 0)], ["good", "good", "warn", "warn", "bad", "bad"])

    def test_three_colours_for_a_judgement_and_one_calm_colour_for_a_plain_figure(self):
        good, warn, bad = (charts.tone_color(tone) for tone in ("good", "warn", "bad"))
        plain = charts.tone_color(None)
        self.assertEqual(len({good, warn, bad, plain}), 4)               # green is never used for a figure nobody judged
        self.assertEqual(charts.tone_color("nonsense"), plain)

    def test_the_old_role_names_reach_the_calm_colour_or_grey(self):
        plain = charts.tone_color(None)
        self.assertEqual(charts.series_color("series1"), plain); self.assertEqual(charts.series_color("series2"), plain)
        self.assertEqual(charts.series_color("bad"), charts.tone_color("bad"))
        greys = {charts.series_color(role) for role in ("series3", "series4", "series5", "muted1", "muted2", "muted3")}
        self.assertFalse(greys & {charts.tone_color(tone) for tone in ("good", "warn", "bad")})   # a part with no meaning never looks like a state


class RingTests(unittest.TestCase):
    def test_a_ring_keeps_its_fraction_within_the_whole_and_says_what_it_shows(self):
        ring = charts.RingGauge()
        ring.set_fraction(1.4, "140% is not shown as more than all", "bad"); self.assertEqual((ring.fraction, ring.tone), (1.0, "bad"))
        ring.set_fraction(-0.2); self.assertEqual(ring.fraction, 0.0)
        ring.set_fraction(None); self.assertIsNone(ring.fraction); self.assertIsNone(ring.tooltip_at(1, 1, 64, 64))
        ring.set_fraction(0.49, "49% of the main drive is used", "good"); self.assertEqual(ring.tooltip_at(1, 1, 64, 64), "49% of the main drive is used")


class CurveTests(unittest.TestCase):
    def test_the_smooth_line_passes_through_every_reading_and_never_leaves_the_range_between_neighbours(self):
        import cairo
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 200, 100); cr = cairo.Context(surface)
        spots = [(0, 90), (40, 90), (80, 10), (120, 10), (160, 60), (200, 60)]
        charts.trace(cr, spots)
        left, top, right, bottom = cr.path_extents()
        self.assertAlmostEqual(top, 10, delta=0.01); self.assertAlmostEqual(bottom, 90, delta=0.01)   # no overshoot above the highest or below the lowest reading
        ends = [tuple(points[-2:]) for kind, points in cr.copy_path() if points]
        self.assertEqual(ends, spots)



class QuickLookToneTests(unittest.TestCase):
    def test_each_row_is_judged_by_what_it_is_about(self):
        from types import SimpleNamespace as N
        from datetime import datetime
        from px_center import dashboard_insights as I
        self.assertEqual([I.services_tone(None), I.services_tone({"running": 3, "failed": 0}), I.services_tone({"failed": 1})], [None, "good", "bad"])
        source = lambda *items: N(state="updates_available", updates=list(items))
        check = lambda *items: N(sources=[source(*items)])
        self.assertEqual(I.updates_tone(check()), "good"); self.assertEqual(I.updates_tone(check(N(kind="bugfix", severity=""))), "good")
        self.assertEqual(I.updates_tone(check(N(kind="security", severity="Moderate"))), "warn")
        self.assertEqual(I.updates_tone(check(N(kind="security", severity="Important"))), "bad")
        self.assertIsNone(I.updates_tone(N(sources=[N(state="failed", updates=[])])))
        self.assertEqual([I.startup_tone(N(total_seconds=s)) for s in (20, 45.9, 91)], ["good", "warn", "bad"]); self.assertIsNone(I.startup_tone(N(total_seconds=None)))
        scan = lambda *severities: N(events=[N(severity=value) for value in severities], checked_at=datetime.now())
        self.assertEqual([I.journal_tone(scan()), I.journal_tone(scan(6, 4)), I.journal_tone(scan(6, 3)), I.journal_tone(scan(2))], ["good", "good", "warn", "bad"])
        drives = lambda *statuses: N(drives=[N(status=value) for value in statuses])
        self.assertEqual([I.disk_tone(drives("Good")), I.disk_tone(drives("Good", "Caution")), I.disk_tone(drives("Bad")), I.disk_tone(drives())], ["good", "warn", "bad", None])
        self.assertEqual([I.firmware_tone(None), I.firmware_tone([]), I.firmware_tone(["x"])], [None, "good", "warn"])
        self.assertEqual([I.cleanup_tone(None, 50), I.cleanup_tone([], 49), I.cleanup_tone([], 80), I.cleanup_tone([], 95), I.cleanup_tone([], None)], [None, "good", "warn", "bad", "good"])
        self.assertEqual([I.sensors_tone(()), I.sensors_tone((("CPU", 60, 100),)), I.sensors_tone((("CPU", 80, 100),)), I.sensors_tone((("GPU", 85, 94),))], [None, "good", "warn", "bad"])


class AxisTests(unittest.TestCase):
    def test_the_axis_top_is_a_round_figure_at_or_above_the_tallest_column(self):
        for value, expected in ((1271688101, 1.5e9), (4618437280, 5e9), (0.9, 1.0), (101, 150), (3, 3), (0, 1.0)):
            self.assertEqual(charts.nice_ceiling(value), expected)


class BatteryDrawTests(unittest.TestCase):
    def test_battery_draw_says_where_the_power_comes_from_when_the_battery_is_not_used(self):
        from types import SimpleNamespace as N
        from px_center.dashboard_view import battery_draw_words
        self.assertEqual([battery_draw_words(None), battery_draw_words(N(status="Full")), battery_draw_words(N(status="Not charging")), battery_draw_words(N(status="Charging"))],
                         ["No battery", "On charger", "On charger", "Charging"])



class SecondComputerReportTests(unittest.TestCase):
    """What the first report from another computer (a Dell Latitude with Docker) showed wrong."""

    def test_software_network_interfaces_are_not_listed_as_cables(self):
        import tempfile
        from pathlib import Path
        from px_center import resources
        with tempfile.TemporaryDirectory() as temporary:
            net = Path(temporary) / "sys/class/net"
            for name, physical in (("wlo1", True), ("enp0s31f6", True), ("docker0", False), ("br-bc060f0cb54d", False), ("veth1a2b", False), ("tailscale0", False)):
                folder = net / name; folder.mkdir(parents=True); (folder / "type").write_text("1\n"); (folder / "operstate").write_text("up\n")
                if physical: (folder / "device").mkdir()
            sampler = resources.ResourceSampler.__new__(resources.ResourceSampler); sampler.root = Path(temporary)
            listed = [item.name for item in sampler._interfaces({name: (1, 1) for name in ("wlo1", "enp0s31f6", "docker0", "br-bc060f0cb54d", "veth1a2b", "tailscale0")}, None, 0)]
            self.assertEqual(listed, ["enp0s31f6", "wlo1"])

    def test_a_fan_from_a_driver_with_a_technical_name_is_called_by_its_label(self):
        import tempfile
        from pathlib import Path
        from px_center.sensors import SensorCollector, organize
        with tempfile.TemporaryDirectory() as temporary:
            hwmon = Path(temporary) / "hwmon"
            for index, (driver, rpm) in enumerate((("dell_smm", "0"), ("Fancy Fan Board", "2400"))):
                folder = hwmon / f"hwmon{index}"; folder.mkdir(parents=True); (folder / "name").write_text(driver + "\n"); (folder / "fan1_input").write_text(rpm + "\n")
            fans = sorted((name, reading.value) for name, reading in organize(SensorCollector(hwmon=hwmon, powercap=Path(temporary) / "none", cpu=Path(temporary) / "none").sample()).fans)
            self.assertIn(("Fan 1", 0.0), fans); self.assertTrue(any(name.startswith("Fancy Fan Board") for name, _value in fans))



class SensorNamesTests(unittest.TestCase):
    def test_drivers_with_technical_names_get_plain_titles(self):
        from pathlib import Path
        from px_center.sensors import SensorCollector
        describe = SensorCollector._describe_device
        self.assertEqual(describe(Path("/nonexistent"), "dell_smm")[0], "Dell fan and sensors")
        self.assertEqual(describe(Path("/nonexistent"), "ucsi_source_psy_USBC000:001")[0], "USB-C power")
        self.assertEqual(describe(Path("/nonexistent"), "acpitz")[0], "ACPI thermal zone")



class SetupCheckTests(unittest.TestCase):
    def _extension(self, installed=True, up_to_date=True, can_start=True, extensions_off=False):
        from types import SimpleNamespace
        status = SimpleNamespace(installed=installed, up_to_date=up_to_date, can_start=can_start, extensions_off=extensions_off)
        return SimpleNamespace(status=lambda: status, install=lambda: True, turn_extensions_on=lambda: True)

    def test_nothing_missing_means_no_window(self):
        from unittest import mock
        from px_center import setup_check
        with mock.patch.object(setup_check.power_access, "rule_installed", return_value=False):
            self.assertEqual(setup_check.find_gaps(leftovers=lambda: {'extension': None, 'units': []}, power_locked=lambda: False, journal=lambda: False, extension=self._extension()), [])

    def test_each_gap_is_found_and_in_order(self):
        from unittest import mock
        from px_center import setup_check
        with mock.patch.object(setup_check.power_access, "rule_installed", return_value=False):
            gaps = setup_check.find_gaps(leftovers=lambda: {'extension': None, 'units': []}, power_locked=lambda: True, journal=lambda: True, extension=self._extension(up_to_date=False, extensions_off=True))
        self.assertEqual([gap.key for gap in gaps], ["power", "journal", "extension", "extensions_off"])
        leftover = setup_check.find_gaps(leftovers=lambda: {"extension": "/x", "units": []}, power_locked=lambda: False, journal=lambda: False, extension=self._extension())
        self.assertEqual([(gap.key, gap.password) for gap in leftover], [("old_install", False)])   # the old name's pieces, removed without a password
        self.assertEqual([gap.password for gap in gaps], [True, True, False, False])
        with mock.patch.object(setup_check.power_access, "rule_installed", return_value=True):   # already opened by our rule: nothing to ask
            self.assertEqual(setup_check.find_gaps(leftovers=lambda: {'extension': None, 'units': []}, power_locked=lambda: True, journal=lambda: False, extension=self._extension()), [])
        self.assertEqual(setup_check.find_gaps(leftovers=lambda: {'extension': None, 'units': []}, power_locked=lambda: False, journal=lambda: False, extension=self._extension(can_start=False, installed=False)), [])   # not GNOME: nothing to offer

    def test_one_password_for_everything_that_needs_it_and_only_a_plain_user_name(self):
        from px_center import setup_check
        gaps = setup_check.find_gaps(leftovers=lambda: {'extension': None, 'units': []}, power_locked=lambda: False, journal=lambda: True, extension=self._extension())
        step = setup_check.password_step([setup_check.Gap("power", "", "", "", True, False)] + gaps, user="sam.k")
        self.assertEqual(step.command[:3], ("pkexec", "/usr/bin/sh", "-c"))
        self.assertIn("70-px-center-processor-power.rules", step.command[3]); self.assertIn("usermod -aG systemd-journal sam.k", step.command[3])
        self.assertIsNone(setup_check.password_step(gaps, user="x; rm -rf /"))
        self.assertIsNone(setup_check.password_step([setup_check.Gap("extension", "", "", "", False, True)], user="a"))

    def test_journal_access_by_group(self):
        from px_center import setup_check
        names = {1: "wheel", 2: "users", 3: "systemd-journal"}
        self.assertFalse(setup_check.journal_closed(lambda: [1], names.get)); self.assertFalse(setup_check.journal_closed(lambda: [3], names.get))
        self.assertTrue(setup_check.journal_closed(lambda: [2], names.get))



class DriveSizeTests(unittest.TestCase):
    def test_a_drive_whose_size_udisks_reports_as_zero_is_measured_by_the_kernel(self):
        import tempfile
        from pathlib import Path
        from px_center.disk_health import kernel_size
        with tempfile.TemporaryDirectory() as temporary:
            block = Path(temporary) / "nvme0n1"; block.mkdir(); (block / "size").write_text("1953525168\n")
            self.assertEqual(kernel_size("/dev/nvme0n1", Path(temporary)), 1953525168 * 512)   # a 1 TB drive
            self.assertEqual(kernel_size("/dev/sdz", Path(temporary)), 0)



class MigrationTests(unittest.TestCase):
    def test_settings_and_history_come_over_once_and_the_old_ones_stay(self):
        import tempfile
        from pathlib import Path
        from px_center import migration
        with tempfile.TemporaryDirectory() as temporary:
            config, state = Path(temporary) / "config", Path(temporary) / "state"
            (config / "my-fedora-center").mkdir(parents=True); (config / "my-fedora-center" / "settings.json").write_text('{"x": 1}')
            (state / "my-fedora-center").mkdir(parents=True); (state / "my-fedora-center" / "activity.sqlite3").write_text("db")
            moved = migration.move_old_data(config, state)
            self.assertEqual(len(moved), 2)
            self.assertEqual((config / "px-center" / "settings.json").read_text(), '{"x": 1}'); self.assertTrue((state / "px-center" / "activity.sqlite3").exists())
            self.assertTrue((config / "my-fedora-center" / "settings.json").exists())          # copied, not moved
            (config / "px-center" / "settings.json").write_text('{"x": 2}')
            self.assertEqual(migration.move_old_data(config, state), [])                          # once only: newer settings are never overwritten
            self.assertEqual((config / "px-center" / "settings.json").read_text(), '{"x": 2}')

    def test_a_new_folder_made_before_the_move_still_gets_what_it_lacks(self):
        import tempfile
        from pathlib import Path
        from px_center import migration
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"; old, new = state / "my-fedora-center", state / "px-center"
            old.mkdir(parents=True); (old / "remote-key").write_text("k"); (old / "updates.json").write_text("old")
            new.mkdir(); (new / "updates.json").write_text("new")       # already written under the new name: kept
            self.assertEqual(migration.move_old_data(Path(temporary) / "config", state), [str(new)])
            self.assertEqual((new / "remote-key").read_text(), "k"); self.assertEqual((new / "updates.json").read_text(), "new")
            (new / "remote-key").unlink()
            self.assertEqual(migration.move_old_data(Path(temporary) / "config", state), [])   # once only, even then
            self.assertFalse((new / "remote-key").exists())

    def test_the_old_install_is_found_and_services_that_were_on_come_back_under_the_new_name(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from px_center import migration
        with tempfile.TemporaryDirectory() as temporary:
            data, config = Path(temporary) / "data", Path(temporary) / "config"
            (data / "gnome-shell/extensions" / migration.OLD_EXTENSION).mkdir(parents=True)
            units = config / "systemd/user"; units.mkdir(parents=True)
            for name in ("my-fedora-center-remote.service", "my-fedora-center-usage-tracker.service"): (units / name).write_text("[Unit]\n")
            found = migration.old_install(data, config)
            self.assertIsNotNone(found["extension"]); self.assertEqual(sorted(unit.name for unit in found["units"]), ["my-fedora-center-remote.service", "my-fedora-center-usage-tracker.service"])
            calls, restarted = [], []
            def run(arguments):
                calls.append(arguments)
                if arguments[:3] == ["systemctl", "--user", "is-enabled"]: return SimpleNamespace(stdout="enabled\n" if "remote" in arguments[3] else "disabled\n")
                if arguments[0] == "gio": Path(arguments[2]).rename(Path(temporary) / Path(arguments[2]).name)   # the trash, here
                return SimpleNamespace(stdout="")
            migration.remove_old(found, run=run, restart=restarted.extend)
            self.assertEqual(restarted, ["my-fedora-center-remote.service"])                      # only what was on
            self.assertEqual(migration.old_install(data, config), {"extension": None, "units": []})
            self.assertIn(["gnome-extensions", "disable", migration.OLD_EXTENSION], calls)


if __name__ == "__main__":
    unittest.main()
