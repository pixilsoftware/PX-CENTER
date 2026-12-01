from datetime import date, datetime, timedelta
import unittest

from my_fedora_center.collectors import Metric
from my_fedora_center.dashboard_insights import (
    ActivityHistory, Sample, activity_caption, history_caption, ranked_sensor_rows, split_on_gaps, journal_breakdown, journal_caption, load_caption, attention_items, daily_series, journal_summary, memory_breakdown,
    memory_caption, process_caption, startup_summary, temperature_caption, updates_summary, usage_percentage, wifi_caption,
)
from my_fedora_center.performance import ProcessUse
from my_fedora_center.diagnostics import JournalEvent, JournalScan, JournalSource
from my_fedora_center.hardware import BatteryInfo
from my_fedora_center.network_usage import BudgetUsage, UsageAmounts
from my_fedora_center.startup_check import StartupResult
from my_fedora_center.storage_cleanup import StorageSpace
from my_fedora_center.updates import UpdateCheck, UpdateItem, UpdateSourceResult

GB = 1024 ** 3


def storage(percent):
    return StorageSpace(100 * GB, int(percent * GB), int((100 - percent) * GB), percent)


def battery(health):
    return BatteryInfo("BAT0", 100, "Full", 1000, int(health * 10), health, None, "mWh")


def budget(used_gb, limit_gb):
    return BudgetUsage(UsageAmounts(used_gb * GB, 0), limit_gb * GB if limit_gb else None, date(2026, 10, 16), date(2026, 11, 15))


def event(severity):
    return JournalEvent(None, severity, "system", "message", None, None, None, None, ())


class AttentionRuleTests(unittest.TestCase):
    def test_healthy_readings_need_no_attention(self):
        self.assertEqual(attention_items(storage(60), (battery(90),), budget(5, 15), "Home", 0), ())

    def test_each_threshold_produces_one_linked_item(self):
        items = attention_items(storage(91), (battery(32.4),), budget(23, 15), "Cafe Net", 2)
        self.assertEqual([item.page for item in items], ["storage", "hardware", "network", "services"])
        self.assertEqual(items[0].title, "Main drive is 91% full")
        self.assertEqual(items[1].title, "Battery holds 32% of its design capacity")
        self.assertEqual(items[2].title, "Data allowance exceeded on Cafe Net")
        self.assertIn("not a carrier balance", items[2].detail)
        self.assertEqual(items[3].title, "2 services reported a failure")
        away = attention_items(budget=budget(23, 15), network_name="Cafe Net", network_connected=False)[0]
        self.assertEqual(away.title, "Data allowance exceeded on Cafe Net")
        self.assertTrue(away.detail.endswith("Not connected to it right now."))

    def test_thresholds_are_inclusive_where_documented(self):
        self.assertEqual(len(attention_items(storage(90))), 1)
        self.assertEqual(attention_items(storage(89.9)), ())
        self.assertEqual(attention_items(batteries=(battery(50),)), ())
        self.assertEqual(attention_items(budget=budget(12, 15))[0].title, "Data allowance nearly used")

    def test_user_thresholds_replace_the_defaults(self):
        from my_fedora_center.settings import Settings
        self.assertEqual(attention_items(storage(85)), ())
        self.assertEqual(len(attention_items(storage(85), settings=Settings(storage_attention_percent=80))), 1)
        self.assertEqual(len(attention_items(batteries=(battery(60),), settings=Settings(battery_health_attention_percent=70))), 1)

    def test_missing_data_never_becomes_an_alert(self):
        unknown_battery = BatteryInfo("BAT0", None, None, None, None, None, None, None)
        self.assertEqual(attention_items(StorageSpace(None, None, None, None, "failed"), (unknown_battery,), budget(30, None), None, None), ())

    def test_usage_percentage_reads_real_values_only(self):
        self.assertIsNone(usage_percentage(Metric("CPU", None, "Could not read")))
        self.assertEqual(usage_percentage(Metric("Memory", "61% used", "9.8 GB of 16.0 GB is in use")), 61.0)
        self.assertEqual(usage_percentage(Metric("Available storage", "240.0 GB", "36% of the main drive is in use")), 36.0)


class CheckSummaryTests(unittest.TestCase):
    def test_manual_checks_report_not_run_until_the_user_runs_them(self):
        self.assertEqual(updates_summary(None), "Not checked this session")
        self.assertEqual(startup_summary(None), "Not measured this session")
        self.assertEqual(journal_summary(None), "Not loaded this session")

    def test_summaries_use_the_last_result(self):
        at = datetime(2026, 11, 15, 18, 20)
        item = UpdateItem("kernel", "1", "2", "dnf")
        check = UpdateCheck(at, False, (UpdateSourceResult("dnf", "updates_available", "", (item, item)), UpdateSourceResult("flatpak", "failed", "")))
        self.assertEqual(updates_summary(check), "2 updates available · cached check at 18:20")
        self.assertEqual(updates_summary(UpdateCheck(at, True, (UpdateSourceResult("dnf", "failed", ""),))), "Last check at 18:20 did not return usable data")
        self.assertEqual(startup_summary(StartupResult("ok", "", 23.456)), "Last startup took 23.5 s")
        scan = JournalScan(at, (JournalSource("system", "ok", "", (event(3), event(2), event(4), event(None))),), "boot", "all", 200)
        self.assertEqual(journal_summary(scan), "2 errors in the loaded sample · 18:20")



MEMINFO = """MemTotal:       32000000 kB
MemFree:         8000000 kB
MemAvailable:   20000000 kB
Buffers:          500000 kB
Cached:          9000000 kB
SReclaimable:     500000 kB
"""


class ChartDataTests(unittest.TestCase):
    def test_memory_parts_sum_to_the_total(self):
        memory = memory_breakdown(MEMINFO)
        self.assertEqual(memory.apps + memory.cache + memory.free, memory.total)
        self.assertEqual(memory.apps, 12000000 * 1024)
        self.assertEqual(memory.cache, 12000000 * 1024)  # available minus truly free
        self.assertEqual(memory.free, 8000000 * 1024)
        self.assertIn("effectively available", memory_caption(memory))
        self.assertIsNone(memory_breakdown("MemTotal: 100 kB"))

    def test_days_without_records_stay_missing_not_zero(self):
        today = date(2026, 11, 15)
        series = daily_series({today: 2 * GB, date(2026, 11, 11): 3 * GB}, today, days=7)
        self.assertEqual(len(series), 7)
        self.assertEqual(series[0][0], date(2026, 11, 9))
        self.assertIsNone(series[0][1])
        self.assertEqual(series[-1], (today, 2 * GB))
        caption = wifi_caption(series, "Home")
        self.assertIn("today on Home", caption)
        self.assertIn("over 2 recorded days", caption)
        self.assertIn("busiest Nov 11", caption)
        self.assertEqual(wifi_caption(daily_series({}, today), None), "No data usage has been recorded in the last 30 days.")

    def test_activity_caption_waits_for_real_samples(self):
        history = ActivityHistory()
        self.assertIn("Collecting", activity_caption(history))
        for minute, cpu in enumerate((5, 34, 6, 3)):
            history.add(Sample(datetime(2026, 11, 15, 19, minute), cpu, 37, None, None))
        self.assertEqual(activity_caption(history), "CPU averaged 12% and peaked at 34% at 19:01; memory held steady at 37%.")
        self.assertEqual(history.window_label(), "Since 19:00")

    def test_history_keeps_only_the_window(self):
        history = ActivityHistory(seconds=6, interval=2)
        for second in range(5):
            history.add(Sample(datetime(2026, 11, 15, 19, 0, second), 1, 1, None, None))
        self.assertEqual(len(history.samples), 3)
        self.assertEqual(history.window_label(), "Last 10 minutes")

    def test_temperature_and_process_captions_name_the_leader(self):
        self.assertEqual(temperature_caption([("acpitz", 30.0), ("x86_pkg_temp", 82.0)]), "CPU package is the warmest of 2 sensors at 82 °C.")
        self.assertIn("No temperature", temperature_caption([]))
        processes = [ProcessUse(1, "idle", 0.2, 1), ProcessUse(2, "claude", 26.4, 1)]
        self.assertEqual(process_caption(processes), "claude is using the most CPU right now (26% of one core).")
        self.assertEqual(process_caption([ProcessUse(1, "idle", 0.2, 1)]), "No process is using noticeable CPU right now.")



class JournalInsightTests(unittest.TestCase):
    def test_breakdown_groups_by_severity_and_ranks_sources(self):
        events = [JournalEvent(None, severity, "system", "m", name, None, None, None, ()) for severity, name in
                  ((3, "kernel"), (2, "kernel"), (4, "gnome-shell"), (4, "gnome-shell"), (4, "gnome-shell"), (6, "systemd"))]
        severity, busiest = journal_breakdown(events)
        self.assertEqual(severity, [("Errors and critical", 2), ("Warnings", 3), ("Notices and info", 1)])
        self.assertEqual(busiest[0], ("gnome-shell", 3))
        self.assertEqual(journal_caption(events), "2 errors and 3 warnings among 6 events. gnome-shell wrote the most (3); a busy source is not necessarily a problem.")
        self.assertEqual(journal_caption([]), "No events were retrieved for this sample.")



class LoadCaptionTests(unittest.TestCase):
    def test_load_is_compared_with_cpu_count(self):
        self.assertEqual(load_caption((1.55, 0.99, 0.71), 8), "About 1.6 tasks were running or waiting for 8 logical CPUs (19%): the system has plenty of headroom. Load is rising compared with 15 minutes ago.")
        self.assertIn("busy but keeping up", load_caption((7.0, 7.0, 7.0), 8))
        self.assertIn("more work is waiting", load_caption((12.0, 9.0, 12.0), 8))
        self.assertEqual(load_caption(None, 8), "Load average is unavailable.")



class GapTests(unittest.TestCase):
    def test_series_breaks_where_readings_stopped(self):
        at = lambda second: datetime(2026, 11, 15, 19, 0, 0) + timedelta(seconds=second)
        points = [(at(0), 1), (at(2), 2), (at(4), 3), (at(60), 4), (at(62), 5)]
        segments = split_on_gaps(points, 6)
        self.assertEqual([len(segment) for segment in segments], [3, 2])
        self.assertEqual(split_on_gaps([], 6), [])



class SensorRowTests(unittest.TestCase):
    def test_duplicates_are_numbered_and_zero_is_flagged(self):
        rows = ranked_sensor_rows([("acpitz", 30.0), ("x86_pkg_temp", 82.0), ("acpitz", 0.0), ("acpitz", 65.0)])
        self.assertEqual([label for label, _value, _name in rows], ["CPU package", "ACPI zone 1", "ACPI zone 2", "ACPI zone 3 · likely off"])
        self.assertIn("1 reports 0 °C", temperature_caption([("acpitz", 30.0), ("acpitz", 0.0)]))



class HistoryCaptionTests(unittest.TestCase):
    def test_caption_states_how_much_was_recorded(self):
        from my_fedora_center.activity_store import MinuteActivity
        minutes = [MinuteActivity(datetime(2026, 11, 15, 18, 0) + timedelta(minutes=index), 10.0, 50.0 if index == 5 else 20.0, 40.0, 30) for index in range(90)]
        caption = history_caption(minutes, 24)
        self.assertTrue(caption.startswith("1.5 of the last 24 hours were recorded."))
        self.assertIn("peaked at 50% at 18:05", caption)
        self.assertIn("background recording on in Settings", history_caption([], 24))


class NewAttentionTests(unittest.TestCase):
    def test_drive_health_and_important_security_updates_need_attention(self):
        from datetime import datetime
        from types import SimpleNamespace
        from my_fedora_center.dashboard_insights import attention_items
        drives = SimpleNamespace(drives=(SimpleNamespace(model="SSD", status="Caution", reasons=("3 media errors were recorded",)),
                                         SimpleNamespace(model="USB", status="Unknown", reasons=())))
        item = lambda name, kind, severity: UpdateItem(name, "1", "2", "updates", kind=kind, severity=severity, advisory="FEDORA-1")
        check = UpdateCheck(datetime.now(), False, (UpdateSourceResult("Fedora packages", "updates_available", "",
                                                                      (item("chromium", "security", "Critical"), item("bind", "security", "Important"), item("x", "security", "Low"), item("y", "bugfix", ""))),))
        items = attention_items(update_check=check, disk_scan=drives)
        self.assertEqual([(entry.page, entry.title) for entry in items], [("disk_health", "SSD reports something to watch"), ("updates", "2 important security updates, 1 critical")])
        self.assertIn("3 media errors were recorded", items[0].detail)



if __name__ == "__main__":
    unittest.main()
