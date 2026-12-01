"""The Dashboard's restart, firmware and new-Fedora reminders, power and change summaries."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from my_fedora_center.dashboard_insights import (attention_items, change_rows, cleanup_summary, disk_summary, firmware_summary,
                                                 power_caption, power_duration, sensors_summary)
from my_fedora_center.disk_health import HealthScan
from my_fedora_center.hardware import BatteryPower, ThermalReading, battery_power
from my_fedora_center.maintenance import CleanupItem, FirmwareUpdate
from my_fedora_center.settings import load_settings
from my_fedora_center.update_installer import HistoryEntry


def drive(status, percent=None, temperature=None):
    return SimpleNamespace(status=status, health_percent=percent, temperature=temperature)


class AttentionTests(unittest.TestCase):
    def test_restart_needed_names_the_packages(self):
        item = attention_items(restart_packages=("kernel", "glibc"))[0]
        self.assertEqual((item.page, item.title), ("updates", "Restart to finish updating"))
        self.assertIn("kernel, glibc were updated", item.detail)
        self.assertIn("and more", attention_items(restart_packages=("a", "b", "c", "d"))[0].detail)

    def test_prepared_offline_updates_replace_the_restart_note(self):
        items = attention_items(restart_packages=("kernel",), offline_pending=True)
        self.assertEqual([item.title for item in items], ["Updates are waiting for a restart"])

    def test_firmware_and_new_fedora(self):
        update = FirmwareUpdate("id", "UEFI dbx", "Linux Foundation", "1", "2", "", "", None, True)
        items = attention_items(firmware=[update], new_fedora=46)
        self.assertEqual([(item.page, item.title) for item in items],
                         [("maintenance", "1 firmware update available"), ("maintenance", "Fedora 46 is available")])
        self.assertEqual(attention_items(firmware=[], new_fedora=None), ())


class SummaryTests(unittest.TestCase):
    def test_disk_summary_reports_the_worst_drive(self):
        self.assertEqual(disk_summary(None), "Not checked yet")
        scan = HealthScan(datetime.now(), (drive("Good", 98, 35.0), drive("Caution", 80, 41.2)))
        self.assertEqual(disk_summary(scan), "Caution (80%) · 41 °C · 2 drives")
        self.assertEqual(disk_summary(HealthScan(datetime.now(), (drive("Unknown"),))), "No drive shares health data")

    def test_firmware_and_cleanup(self):
        self.assertEqual(firmware_summary(([], "")), "Up to date in the downloaded information")
        self.assertEqual(cleanup_summary(None), "Not measured yet")
        self.assertEqual(cleanup_summary([]), "Nothing to clean up")
        items = [CleanupItem("a", "A", "", 1_500_000_000, (), ()), CleanupItem("b", "B", "", None, (), ())]
        self.assertEqual(cleanup_summary(items), "About 1.5 GB can be freed")

    def test_sensors(self):
        self.assertEqual(sensors_summary(None), "Reading…")
        self.assertEqual(sensors_summary(()), "No temperature sensor")
        self.assertTrue(sensors_summary((ThermalReading("acpitz", 40.0), ThermalReading("coretemp", 61.0))).endswith("61 °C"))

    def test_power_caption(self):
        self.assertEqual(power_duration(2.5), "2 h 30 min")
        self.assertEqual(power_duration(0.5), "30 min")
        text = power_caption(4.2, BatteryPower(9.0, 3.0, "Discharging", 70))
        self.assertEqual(text, "The battery is supplying 9.0 W, enough for about 3 h 0 min at this rate; the processor package uses 4.2 W of it.")
        self.assertEqual(power_caption(2.0, BatteryPower(None, None, "Full", 100)),
                         "The battery is full and the computer runs from the charger; the processor package uses 2.0 W.")
        self.assertEqual(power_caption(None, None), "This computer does not report its power use.")

    def test_change_rows(self):
        now = datetime(2026, 11, 16, 12, 0)
        rows = change_rows([HistoryEntry(datetime(2026, 11, 16, 9, 5), "Updated bind-libs", 2, True),
                            HistoryEntry(datetime(2026, 11, 15, 22, 0), "Installed vlc", 1, False)], now)
        self.assertEqual(rows, [("Updated bind-libs", "Today at 09:05 · 2 packages", True),
                                ("Installed vlc", "Yesterday at 22:00 · 1 package · did not finish", False)])


class BatteryPowerTests(unittest.TestCase):
    def supply(self, root, **files):
        folder = Path(root, "BAT0"); folder.mkdir()
        for name, value in dict(type="Battery", **files).items(): (folder / name).write_text(f"{value}\n")

    def test_energy_form(self):
        with tempfile.TemporaryDirectory() as root:
            self.supply(root, status="Discharging", power_now=10_000_000, energy_now=30_000_000, energy_full=50_000_000, capacity=60)
            self.assertEqual(battery_power(Path(root)), BatteryPower(10.0, 3.0, "Discharging", 60))

    def test_charge_form_with_negative_current(self):
        with tempfile.TemporaryDirectory() as root:
            self.supply(root, status="Charging", current_now=-2_000_000, voltage_now=12_000_000, charge_now=1_000_000, charge_full=4_000_000)
            power = battery_power(Path(root))
            self.assertAlmostEqual(power.watts, 24.0); self.assertAlmostEqual(power.hours, 1.5)

    def test_no_battery(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(battery_power(Path(root)))


class SettingsMigrationTests(unittest.TestCase):
    def load(self, raw):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "settings.json"); path.write_text(json.dumps(raw)); return load_settings(path)

    def test_new_cards_reach_people_who_customised_before(self):
        settings = self.load({"dashboard_cards": ["panel", "activity"]})
        self.assertEqual(settings.dashboard_cards, ("panel", "activity", "power", "changes", "week"))
        self.assertFalse(settings.check_new_fedora)

    def test_hidden_new_cards_stay_hidden(self):
        known = ["activity", "panel", "memory", "temperatures", "processes", "wifi", "power", "changes", "week"]
        settings = self.load({"dashboard_cards": ["panel"], "dashboard_cards_known": known})
        self.assertEqual(settings.dashboard_cards, ("panel",))


if __name__ == "__main__":
    unittest.main()


class SmallFixesTests(unittest.TestCase):
    def test_percent_axis_labels_stay_distinct_on_small_scales(self):
        from my_fedora_center.charts import format_percent
        self.assertEqual([format_percent(v) for v in (1.15, 0.575, 0.0, 50.0, 100.0)], ["1.1%", "0.6%", "0%", "50%", "100%"])


class TransactionWordingTests(unittest.TestCase):
    def test_removal_says_removing_and_upgrades_say_old_version(self):
        from my_fedora_center.update_installer import ProgressTracker
        removal = ProgressTracker(); removal.phase = "transaction"; removal.feed("[3/40] Removing zenity-0:4.2.2-1.fc44.x86_64 100% |")
        self.assertTrue(removal.text.startswith("Removing — 3 of 40: zenity"), removal.text)
        upgrade = ProgressTracker(); upgrade.phase = "transaction"
        upgrade.feed("[1/4] Upgrading bind-libs-32:9.18 100% |"); upgrade.feed("[3/4] Removing bind-libs-32:9.17 100% |")
        self.assertTrue(upgrade.text.startswith("Removing old version"), upgrade.text)

    def test_offline_note_only_for_package_changes_while_updates_wait(self):
        from my_fedora_center.maintenance import offline_note
        from my_fedora_center.update_installer import Step
        remove = [Step("x", ("pkexec", "dnf5", "autoremove", "--assumeyes"))]
        clean = [Step("x", ("pkexec", "dnf5", "clean", "packages"))]
        self.assertIn("cancels them", offline_note(remove, pending=True))
        self.assertEqual(offline_note(remove, pending=False), "")
        self.assertEqual(offline_note(clean, pending=True), "")
        self.assertIn("already cancelled", offline_note(remove, pending="stale"))


class OfflinePendingTests(unittest.TestCase):
    def test_prepared_download_counts_until_the_package_database_changes(self):
        import os
        from my_fedora_center.maintenance import offline_pending
        with tempfile.TemporaryDirectory() as folder:
            marker, state, rpmdb = Path(folder, "system-update"), Path(folder, "state.toml"), Path(folder, "rpmdb.sqlite")
            rpmdb.write_text(""); os.utime(rpmdb, (1000, 1000))
            self.assertFalse(offline_pending(marker, state, rpmdb))
            state.write_text('[offline-transaction-state]\nstatus = "download-complete"\n'); os.utime(state, (2000, 2000))
            self.assertTrue(offline_pending(marker, state, rpmdb))
            os.utime(rpmdb, (3000, 3000))  # something changed packages since: dnf has dropped it
            self.assertFalse(offline_pending(marker, state, rpmdb))
            from my_fedora_center.maintenance import offline_state
            self.assertEqual(offline_state(marker, state, rpmdb), "stale")
            marker.write_text(""); self.assertTrue(offline_pending(marker, state, rpmdb))
