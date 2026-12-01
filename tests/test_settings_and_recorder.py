from datetime import date
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

from my_fedora_center import activity_recorder
from my_fedora_center.activity_recorder import SERVICE_NAME, ActivityServiceManager, AlertState, alerts_due, health_alerts_due, unit_text
from my_fedora_center.settings import Settings, load_settings, save_settings, update_settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(); self.path = Path(self.directory.name) / "cfg" / "settings.json"

    def tearDown(self): self.directory.cleanup()

    def test_missing_or_damaged_file_gives_defaults(self):
        self.assertEqual(load_settings(self.path), Settings())
        self.path.parent.mkdir(parents=True); self.path.write_text("{not json")
        self.assertEqual(load_settings(self.path), Settings())

    def test_values_are_clamped_and_saved_privately(self):
        saved = save_settings(Settings(storage_attention_percent=150, battery_health_attention_percent=2), self.path)
        self.assertEqual((saved.storage_attention_percent, saved.battery_health_attention_percent), (99, 10))
        self.assertEqual(load_settings(self.path), saved)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.path.write_text(json.dumps({"storage_attention_percent": "x", "notify_drive_full": "yes"}))
        self.assertEqual(load_settings(self.path), Settings())  # wrong types fall back, never crash

    def test_update_changes_only_what_is_asked(self):
        update_settings(self.path, wifi_near_percent=70)
        self.assertEqual(load_settings(self.path), Settings(wifi_near_percent=70))

    def test_list_settings_keep_order_drop_unknown_names_and_duplicates(self):
        update_settings(self.path, dashboard_cards=("wifi", "bogus", "activity", "wifi"), desktop_widgets=())
        saved = load_settings(self.path)
        self.assertEqual(saved.dashboard_cards, ("wifi", "activity"))
        self.assertEqual(saved.desktop_widgets, ())  # empty is a valid choice: no widgets
        self.path.write_text(json.dumps({"dashboard_tiles": "cpu"}))
        self.assertEqual(load_settings(self.path).dashboard_tiles, Settings().dashboard_tiles)


class AlertTests(unittest.TestCase):
    def test_drive_alert_once_per_day_and_again_after_recovering(self):
        settings = Settings(storage_attention_percent=90); today = date(2026, 11, 15)
        messages, state = alerts_due(91.0, 5 * 1024 ** 3, [], settings, AlertState(), today)
        self.assertEqual(len(messages), 1); self.assertIn("nearly full", messages[0][0])
        messages, state = alerts_due(92.0, 4 * 1024 ** 3, [], settings, state, today)
        self.assertEqual(messages, [])  # same day: silent
        messages, state = alerts_due(80.0, 20 * 1024 ** 3, [], settings, state, today)
        self.assertIsNone(state.drive_notified_on)
        messages, _state = alerts_due(95.0, 1024 ** 3, [], settings, state, today)
        self.assertEqual(len(messages), 1)  # crossed again after recovering

    def test_failed_services_notify_only_for_new_failures(self):
        settings = Settings()
        messages, state = alerts_due(50.0, None, ["a.service"], settings, AlertState(), date(2026, 11, 15))
        self.assertEqual(messages[0][0], "A service reported a failure")
        messages, state = alerts_due(50.0, None, ["a.service"], settings, state, date(2026, 11, 15))
        self.assertEqual(messages, [])
        messages, state = alerts_due(50.0, None, ["a.service", "b.service", "c.service"], settings, state, date(2026, 11, 15))
        self.assertEqual(messages[0][0], "2 services reported a failure")

    def test_disabled_notifications_stay_silent(self):
        settings = Settings(notify_drive_full=False, notify_failed_services=False)
        messages, _state = alerts_due(99.0, 1, ["a.service"], settings, AlertState(), date(2026, 11, 15))
        self.assertEqual(messages, [])


class HealthAlertTests(unittest.TestCase):
    def test_drive_problems_are_reported_once_and_again_after_recovering(self):
        settings = Settings(); disks = [("/d/1", "Fast SSD", "Caution")]
        messages, state = health_alerts_due(disks, None, settings, AlertState())
        self.assertEqual(len(messages), 1); self.assertIn("something to watch", messages[0][0])
        messages, state = health_alerts_due(disks, None, settings, state); self.assertEqual(messages, [])
        messages, state = health_alerts_due([("/d/1", "Fast SSD", "Bad")], None, settings, state); self.assertIn("serious problem", messages[0][0])
        _messages, state = health_alerts_due([("/d/1", "Fast SSD", "Good")], None, settings, state); self.assertEqual(state.disks_notified, ())
        messages, _state = health_alerts_due(None, None, settings, state); self.assertEqual(messages, [])  # not read this time: nothing changes

    def test_security_advisories_are_reported_once_each(self):
        settings = Settings(); urgent = [("FEDORA-1", "Chromium", "Critical"), ("FEDORA-2", "bind-libs", "Important")]
        messages, state = health_alerts_due(None, urgent, settings, AlertState())
        self.assertEqual(messages[0][0], "Critical security updates are available"); self.assertIn("Chromium", messages[0][1])
        messages, state = health_alerts_due(None, urgent, settings, state); self.assertEqual(messages, [])
        messages, _state = health_alerts_due(None, urgent + [("FEDORA-3", "glibc", "Important")], settings, state)
        self.assertEqual(messages[0][0], "Important security updates are available"); self.assertIn("glibc", messages[0][1])

    def test_switched_off_alerts_stay_silent(self):
        settings = Settings(notify_disk_health=False, notify_security_updates=False)
        messages, _state = health_alerts_due([("/d/1", "SSD", "Bad")], [("FEDORA-1", "x", "Critical")], settings, AlertState())
        self.assertEqual(messages, [])


class RecorderRobustnessTests(unittest.TestCase):
    def test_services_that_could_not_be_read_keep_what_was_already_reported(self):
        state = AlertState(failed_notified=("a.service",))
        messages, new = alerts_due(50.0, None, None, Settings(), state, date(2026, 11, 16))
        self.assertEqual((messages, new.failed_notified), ([], ("a.service",)))

    def test_state_is_saved_before_notifying_and_nothing_repeats_when_saving_fails(self):
        from datetime import datetime
        from types import SimpleNamespace
        shown = []; saved = []
        patches = {"load_settings": lambda: Settings(), "load_alert_state": lambda: AlertState(),
                   "StorageCollector": lambda: SimpleNamespace(main_storage=lambda: SimpleNamespace(used_percent=99.0, available_bytes=1)),
                   "ServiceCollector": lambda: SimpleNamespace(check=lambda: SimpleNamespace(sources=())),
                   "DiskHealthCollector": lambda: SimpleNamespace(scan=lambda: SimpleNamespace(message="no UDisks", drives=())),
                   "UpdateCollector": lambda: self.fail("no update check on this round")}
        originals = {name: getattr(activity_recorder, name) for name in list(patches) + ["save_alert_state"]}
        try:
            for name, value in patches.items(): setattr(activity_recorder, name, value)
            activity_recorder.save_alert_state = lambda state: saved.append(state)
            activity_recorder.run_checks(2, datetime(2026, 11, 16, 3), notify_with=lambda title, body: shown.append((title, saved[:])))
            self.assertEqual(len(shown), 1); self.assertEqual(len(shown[0][1]), 1)  # the state was already saved when it was shown
            def full(_state): raise OSError(28, "No space left on device")
            activity_recorder.save_alert_state = full; shown.clear()
            activity_recorder.run_checks(2, datetime(2026, 11, 16, 3), notify_with=lambda title, body: shown.append(title))
            self.assertEqual(shown, [])  # could not remember it: silent rather than repeating every ten minutes
        finally:
            for name, value in originals.items(): setattr(activity_recorder, name, value)

    def test_damaged_alert_file_starts_afresh(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "alerts.json"; path.write_text('{"failed_notified": 5}')
            self.assertEqual(activity_recorder.load_alert_state(path), AlertState())

    def test_units_use_python3_and_give_up_after_repeated_failures(self):
        text = unit_text("x", Path("/usr/share/my-fedora-center"), "my_fedora_center.activity_recorder", 30)
        self.assertIn("ExecStart=/usr/bin/python3 -m my_fedora_center.activity_recorder", text)
        self.assertIn("StartLimitBurst=3", text); self.assertIn("StartLimitIntervalSec=10min", text)


class RecorderServiceTests(unittest.TestCase):
    def test_install_writes_a_private_user_unit_and_enable_uses_systemctl_user(self):
        calls = []
        def runner(arguments):
            calls.append(arguments); return subprocess.CompletedProcess(arguments, 0, "active\n", "")
        with tempfile.TemporaryDirectory() as directory:
            manager = ActivityServiceManager(Path("/project"), Path(directory), runner)
            self.assertTrue(manager.enable())
            unit = manager.unit_path.read_text()
            self.assertIn("-m my_fedora_center.activity_recorder", unit)
            self.assertIn("WorkingDirectory=/project", unit)
            self.assertEqual(stat.S_IMODE(manager.unit_path.stat().st_mode), 0o600)
            self.assertEqual(calls[-1], ["systemctl", "--user", "enable", "--now", SERVICE_NAME])
            self.assertTrue(manager.active())
            manager.disable(); self.assertEqual(calls[-1], ["systemctl", "--user", "disable", "--now", SERVICE_NAME])


if __name__ == "__main__":
    unittest.main()
