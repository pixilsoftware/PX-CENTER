from datetime import datetime, timedelta
from pathlib import Path
import stat
import sqlite3
import subprocess
import tempfile
import unittest

from my_fedora_center.network import NetworkInterface, NetworkSnapshot
from my_fedora_center.network_usage import BudgetSettings, PassiveUsageTracker, UsageServiceManager, UsageStore, active_identity, billing_cycle_bounds, bytes_from_unit, format_usage_bytes


def snapshot(when, *, ssid="Home", profile="uuid-home", interface="wlan0", rx=100, tx=50, connected=True):
    item = NetworkInterface(interface, "Wi-Fi", "up" if connected else "down", "connected" if connected else "disconnected", ssid, "wifi", ssid, 75, None, (), (), rx, tx, profile)
    return NetworkSnapshot(when, (item,), None, interface if connected else None, (), "ready", "local")


class PassiveUsageTests(unittest.TestCase):
    def test_first_sample_then_distinct_download_upload_totals(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "state" / "usage.sqlite3")
            tracker = PassiveUsageTracker(store); start = datetime(2026, 10, 15, 9)
            self.assertEqual(tracker.observe(snapshot(start)), "tracking")
            self.assertEqual(tracker.observe(snapshot(start + timedelta(seconds=8), rx=300, tx=125)), "tracking")
            identity = active_identity(snapshot(start))
            usage = store.usage(identity, start + timedelta(seconds=8))
            self.assertEqual((usage.current.amounts.download_bytes, usage.current.amounts.upload_bytes, usage.current.amounts.total_bytes), (200, 75, 275))
            self.assertEqual((usage.today.total_bytes, usage.month.total_bytes, usage.all_time.total_bytes), (275, 275, 275))
            store.close()

    def test_disconnect_reconnect_switch_and_restart_do_not_double_count(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "usage.sqlite3"; start = datetime(2026, 10, 15, 9)
            store = UsageStore(path); tracker = PassiveUsageTracker(store)
            tracker.observe(snapshot(start)); tracker.observe(snapshot(start + timedelta(seconds=8), rx=200, tx=70))
            self.assertEqual(tracker.observe(snapshot(start + timedelta(seconds=16), connected=False)), "paused")
            tracker.observe(snapshot(start + timedelta(seconds=24), rx=400, tx=200))
            tracker.observe(snapshot(start + timedelta(seconds=32), ssid="Office", profile="uuid-office", rx=20, tx=5))
            store.close()
            restarted = UsageStore(path); PassiveUsageTracker(restarted)
            home = active_identity(snapshot(start)); office = active_identity(snapshot(start, ssid="Office", profile="uuid-office"))
            self.assertEqual(restarted.usage(home, start).all_time.total_bytes, 120)
            self.assertEqual(restarted.usage(office, start).all_time.total_bytes, 0)
            self.assertTrue(any(session.state == "partial" for session in restarted.usage(office, start).recent_sessions))
            restarted.close()

    def test_resets_gaps_missing_identity_and_day_boundaries_are_partial_not_attributed(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); tracker = PassiveUsageTracker(store, gap_seconds=20)
            start = datetime(2026, 10, 31, 23, 59, 50)
            tracker.observe(snapshot(start)); tracker.observe(snapshot(start + timedelta(seconds=8), rx=200, tx=100))
            self.assertEqual(tracker.observe(snapshot(start + timedelta(seconds=30), rx=900, tx=900)), "partial")
            self.assertEqual(tracker.observe(snapshot(start + timedelta(minutes=1), rx=10, tx=1)), "partial")
            identity = active_identity(snapshot(start)); usage = store.usage(identity, start + timedelta(minutes=1))
            self.assertEqual(usage.all_time.total_bytes, 150)
            self.assertTrue(usage.today.partial or usage.month.partial)
            store.close()

    def test_a_sample_across_midnight_counts_toward_the_new_day(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); tracker = PassiveUsageTracker(store, gap_seconds=20)
            start = datetime(2026, 11, 15, 23, 59, 55)
            tracker.observe(snapshot(start))
            self.assertEqual(tracker.observe(snapshot(start + timedelta(seconds=8), rx=400, tx=150)), "tracking")
            identity = active_identity(snapshot(start)); usage = store.usage(identity, start + timedelta(seconds=8))
            self.assertEqual((usage.today.total_bytes, usage.today.partial), (400, False))
            store.close()

    def test_old_sessions_are_merged_without_changing_totals(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); tracker = PassiveUsageTracker(store, gap_seconds=20)
            old = datetime(2024, 1, 1, 12)
            for day in range(3):
                start = old + timedelta(days=day)
                tracker.observe(snapshot(start)); tracker.observe(snapshot(start + timedelta(seconds=8), rx=300, tx=100)); tracker.stop(start + timedelta(seconds=9))
            identity = active_identity(snapshot(old)); now = datetime(2026, 11, 16)
            before = store.usage(identity, now).all_time.total_bytes
            store.recover_open_sessions(now)
            self.assertEqual(store.usage(identity, now).all_time.total_bytes, before)
            self.assertEqual(store.connection.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)
            store.close()

    def test_an_unopenable_store_gives_an_empty_one_and_the_reason(self):
        with tempfile.TemporaryDirectory() as temporary:
            import os
            from unittest import mock
            blocked = Path(temporary) / "file"; blocked.write_text("x")
            with mock.patch("my_fedora_center.network_usage.state_directory", return_value=blocked / "inside"):
                store, problem = UsageStore.open_or_empty()
            self.assertIsNotNone(problem); self.assertEqual(list(store.networks()), [])
            store.close()

    def test_tracker_reads_counters_between_full_readings(self):
        from my_fedora_center import usage_tracker
        class Collector:
            def __init__(self): self.full = 0
            def collect(self): self.full += 1; return snapshot(datetime(2026, 11, 16, 10), rx=100, tx=50)
            def counters(self, names): return {name: (500, 70) for name in names}
        collector = Collector(); first = usage_tracker.next_snapshot(collector, None, 0)
        light = usage_tracker.next_snapshot(collector, first, 1)
        self.assertEqual(collector.full, 1)
        self.assertEqual([(item.rx_bytes, item.tx_bytes) for item in light.interfaces if item.name == "wlan0"], [(500, 70)])
        usage_tracker.next_snapshot(collector, light, usage_tracker.FULL_EVERY); self.assertEqual(collector.full, 2)

    def test_identity_requires_connected_wifi_ssid_and_profile_uuid(self):
        when = datetime(2026, 10, 15)
        self.assertIsNone(active_identity(snapshot(when, profile=None)))
        self.assertIsNone(active_identity(snapshot(when, ssid="", profile="uuid")))
        self.assertIsNone(active_identity(snapshot(when, connected=False)))

    def test_missing_counter_recovers_with_a_new_baseline_without_counting_other_interfaces(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); tracker = PassiveUsageTracker(store)
            start = datetime(2026, 10, 15, 9); tracker.observe(snapshot(start))
            missing = snapshot(start + timedelta(seconds=8), rx=None, tx=None)
            self.assertEqual(tracker.observe(missing), "partial")
            tracker.observe(snapshot(start + timedelta(seconds=16), rx=500, tx=500))
            tracker.observe(snapshot(start + timedelta(seconds=24), rx=560, tx=530))
            identity = active_identity(snapshot(start)); self.assertEqual(store.usage(identity, start).all_time.total_bytes, 90)
            store.close()

    def test_private_storage_and_user_service_commands_are_local_and_scoped(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); database = root / "state" / "usage.sqlite3"; store = UsageStore(database)
            self.assertEqual(stat.S_IMODE(database.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(database.parent.stat().st_mode), 0o700)
            store.close(); commands = []
            def runner(args):
                commands.append(args); return subprocess.CompletedProcess(args, 0, "active\n" if "is-active" in args else "", "")
            manager = UsageServiceManager(project_root=root / "project", config_home=root / "config", runner=runner)
            self.assertTrue(manager.enable()); self.assertEqual(manager.state(), "tracking"); self.assertTrue(manager.stop())
            self.assertTrue(manager.unit_path.exists())
            self.assertTrue(all(command[:2] == ["systemctl", "--user"] for command in commands))
            self.assertNotIn("http", manager.unit_path.read_text(encoding="utf-8").lower())

    def test_budget_settings_persist_without_changing_existing_usage_and_billing_cycles_clamp(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); when = datetime(2026, 2, 28, 12)
            identity = active_identity(snapshot(when)); session = store.begin_session(identity, when)
            store.add_delta(identity, session, when, 700_000_000, 300_000_000)
            settings = BudgetSettings(1_000_000_000, 5_000_000_000, 31, (50, 100)); store.save_budget_settings(identity.profile_id, settings)
            self.assertEqual(store.budget_settings(identity.profile_id), settings)
            billing = store.billing_usage(identity.profile_id, when)
            self.assertEqual((billing.used.total_bytes, billing.limit_bytes, billing.remaining_bytes), (1_000_000_000, 5_000_000_000, 4_000_000_000))
            self.assertEqual(billing_cycle_bounds(datetime(2026, 2, 27), 31), (datetime(2026, 1, 31).date(), datetime(2026, 2, 27).date()))
            self.assertEqual(billing_cycle_bounds(datetime(2026, 3, 1), 31), (datetime(2026, 2, 28).date(), datetime(2026, 3, 30).date()))
            self.assertEqual((bytes_from_unit("1.5", "GB"), bytes_from_unit("2", "MB"), bytes_from_unit("bad", "GB")), (1_500_000_000, 2_000_000, None))
            self.assertEqual(format_usage_bytes(1_500_000_000), "1.5 GB")
            store.close()

    def test_budget_save_is_verified_across_restart_and_profiles_without_overwriting_usage(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "usage.sqlite3"; when = datetime(2026, 10, 16, 9)
            first = active_identity(snapshot(when, ssid="Cafe Net", profile="stable-uuid-cafe"))
            second = active_identity(snapshot(when, ssid="Elsewhere", profile="stable-uuid-elsewhere"))
            store = UsageStore(path)
            session = store.begin_session(first, when)
            store.add_delta(first, session, when, 300, 200)
            store.register(second, when)
            requested = BudgetSettings(None, 15_000_000_000, 16, (50, 80, 100))
            saved = store.save_budget_settings(first.profile_id, requested)
            self.assertTrue(saved.changed)
            self.assertEqual(saved.settings, requested)
            self.assertFalse(store.save_budget_settings(first.profile_id, requested).changed)
            self.assertEqual(store.usage(first, when).all_time.total_bytes, 500)
            self.assertEqual(store.budget_settings(second.profile_id), BudgetSettings())
            store.close()
            restarted = UsageStore(path)
            PassiveUsageTracker(restarted)
            self.assertEqual(restarted.budget_settings(first.profile_id), requested)
            self.assertEqual(restarted.budget_settings(second.profile_id), BudgetSettings())
            self.assertEqual(format_usage_bytes(restarted.budget_settings(first.profile_id).cycle_limit_bytes), "15.0 GB")
            restarted.close()

    def test_budget_settings_reject_invalid_values_without_writing(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); when = datetime(2026, 10, 16, 9)
            identity = active_identity(snapshot(when)); store.register(identity, when)
            with self.assertRaisesRegex(ValueError, "non-negative"):
                store.save_budget_settings(identity.profile_id, BudgetSettings(-1, None, 1, (50,)))
            self.assertEqual(store.budget_settings(identity.profile_id), BudgetSettings())
            self.assertEqual(bytes_from_unit("NaN", "GB"), None)
            self.assertEqual(bytes_from_unit("1", "unknown"), None)
            with self.assertRaisesRegex(ValueError, "no longer tracked"):
                store.save_budget_settings("not-a-network-manager-uuid", BudgetSettings())
            store.close()

    def test_budget_save_failure_rolls_back_without_reporting_a_change(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); when = datetime(2026, 10, 16, 9)
            identity = active_identity(snapshot(when)); store.register(identity, when)
            store.connection.execute("DROP TABLE budgets")
            with self.assertRaises(sqlite3.Error):
                store.save_budget_settings(identity.profile_id, BudgetSettings(None, 1_000_000_000, 16, (50, 80, 100)))
            store.close()

    def test_session_history_is_profile_scoped_bounded_and_preserves_partial_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); start = datetime(2026, 10, 16, 9)
            home = active_identity(snapshot(start, profile="stable-home")); office = active_identity(snapshot(start, ssid="Office", profile="stable-office"))
            first = store.begin_session(home, start); store.add_delta(home, first, start, 20, 10); store.finish_session(first, start + timedelta(minutes=5), "partial")
            second = store.begin_session(home, start + timedelta(hours=1)); store.add_delta(home, second, start, 4, 6)
            other = store.begin_session(office, start); store.add_delta(office, other, start, 100, 100)
            history = store.session_history(home.profile_id, limit=1)
            self.assertEqual(len(history), 1)
            self.assertEqual(history[0].amounts.total_bytes, 10)
            full_history = store.session_history(home.profile_id)
            self.assertEqual((len(full_history), full_history[-1].amounts.partial), (2, True))
            self.assertEqual(store.session_history(office.profile_id)[0].amounts.total_bytes, 200)
            store.close()

    def test_threshold_alerts_are_deduplicated_across_tracker_restart(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "usage.sqlite3"; start = datetime(2026, 10, 15, 9)
            notifications = []; store = UsageStore(path); identity = active_identity(snapshot(start))
            store.register(identity, start); store.save_budget_settings(identity.profile_id, BudgetSettings(100, None, 1, (50, 80, 100)))
            tracker = PassiveUsageTracker(store, notifier=lambda title, body: notifications.append((title, body)) or True)
            tracker.observe(snapshot(start)); tracker.observe(snapshot(start + timedelta(seconds=8), rx=160, tx=50))
            tracker.observe(snapshot(start + timedelta(seconds=16), rx=190, tx=50))
            self.assertEqual(len(notifications), 2)
            store.close()
            restarted = UsageStore(path); tracker = PassiveUsageTracker(restarted, notifier=lambda title, body: notifications.append((title, body)) or True)
            tracker.observe(snapshot(start + timedelta(seconds=24), rx=300, tx=100)); tracker.observe(snapshot(start + timedelta(seconds=32), rx=360, tx=100))
            self.assertEqual(len(notifications), 3)
            self.assertTrue(all("Home" in title and "measured usage" in body for title, body in notifications))
            restarted.close()


def cable_snapshot(when, *, name="Wired connection 1", profile="uuid-cable", interface="enp0s31f6", rx=100, tx=50, wifi=None, default=None):
    cable = NetworkInterface(interface, "Ethernet", "up", "connected", name, "ethernet", None, None, 1000, (), (), rx, tx, profile)
    return NetworkSnapshot(when, (cable,) + ((wifi,) if wifi else ()), None, default or interface, (), "ready", "local")


class CableUsageTests(unittest.TestCase):
    """Data is counted on a cable connection exactly as on Wi-Fi."""
    WIFI = NetworkInterface("wlan0", "Wi-Fi", "up", "connected", "Home", "wifi", "Home", 75, None, (), (), 900, 900, "uuid-home")

    def test_a_cable_is_a_network_of_its_own_and_its_data_is_counted(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); tracker = PassiveUsageTracker(store); start = datetime(2026, 11, 18, 9)
            self.assertEqual(tracker.observe(cable_snapshot(start)), "tracking")
            self.assertEqual(tracker.observe(cable_snapshot(start + timedelta(seconds=8), rx=1100, tx=250)), "tracking")
            identity = active_identity(cable_snapshot(start))
            self.assertEqual((identity.kind, identity.ssid, identity.label), ("cable", "Wired connection 1", "Wired connection 1 · cable"))
            usage = store.usage(identity, start + timedelta(seconds=9))
            self.assertEqual((usage.today.download_bytes, usage.today.upload_bytes), (1000, 200))
            self.assertEqual([(network.kind, network.label) for network in store.networks()], [("cable", "Wired connection 1 · cable")])

    def test_the_network_the_internet_uses_is_the_one_counted(self):
        when = datetime(2026, 11, 18, 9)
        self.assertEqual(active_identity(cable_snapshot(when, wifi=self.WIFI)).kind, "cable")
        self.assertEqual(active_identity(cable_snapshot(when, wifi=self.WIFI, default="wlan0")).ssid, "Home")
        vpn = NetworkInterface("tun0", "VPN or tunnel", "up", "connected", "Work", "tun", None, None, None, (), (), 1, 1, "uuid-vpn")
        under_vpn = NetworkSnapshot(when, (vpn,) + cable_snapshot(when).interfaces, None, "tun0", (), "ready", "local")
        self.assertEqual(active_identity(under_vpn).kind, "cable")

    def test_moving_from_wifi_to_cable_ends_one_session_and_starts_another(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = UsageStore(Path(temporary) / "usage.sqlite3"); tracker = PassiveUsageTracker(store); start = datetime(2026, 11, 18, 9)
            tracker.observe(snapshot(start)); tracker.observe(snapshot(start + timedelta(seconds=8), rx=600, tx=150))
            tracker.observe(cable_snapshot(start + timedelta(seconds=16), rx=5000, tx=5000))   # the first cable sample is only a starting point
            tracker.observe(cable_snapshot(start + timedelta(seconds=24), rx=5300, tx=5040))
            wifi = store.usage(active_identity(snapshot(start)), start + timedelta(seconds=30)); cable = store.usage(active_identity(cable_snapshot(start)), start + timedelta(seconds=30))
            self.assertEqual((wifi.all_time.total_bytes, wifi.current), (600, None))
            self.assertEqual((cable.all_time.download_bytes, cable.all_time.upload_bytes), (300, 40)); self.assertIsNotNone(cable.current)

    def test_a_cable_without_a_confirmed_profile_is_not_counted(self):
        when = datetime(2026, 11, 18)
        self.assertIsNone(active_identity(cable_snapshot(when, profile=None)))
        modem = NetworkInterface("wwan0", "Ethernet", "up", "connected", "Mobile", "gsm", None, None, None, (), (), 1, 1, "uuid-gsm")
        self.assertIsNone(active_identity(NetworkSnapshot(when, (modem,), None, "wwan0", (), "ready", "local")))

    def test_a_store_made_before_cables_keeps_its_networks_as_wifi(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "usage.sqlite3"; old = sqlite3.connect(path)
            old.execute("CREATE TABLE networks (profile_id TEXT PRIMARY KEY, ssid TEXT NOT NULL, profile_name TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL)")
            old.execute("INSERT INTO networks VALUES ('uuid-home', 'Home', 'Home', '2026-10-01T10:00:00', '2026-10-01T10:00:00')"); old.commit(); old.close()
            store = UsageStore(path)
            self.assertEqual([(network.kind, network.label) for network in store.networks()], [("wifi", "Home · Wi-Fi")])
            store.register(active_identity(cable_snapshot(datetime(2026, 11, 18))), datetime(2026, 11, 18))
            self.assertEqual([network.kind for network in UsageStore(path).networks()], ["cable", "wifi"])

    def test_a_changed_link_makes_the_tracker_read_everything_again_until_it_settles(self):
        from my_fedora_center import usage_tracker
        self.assertEqual(usage_tracker.settle_after(None, {"eth0": "2"}, 0), 0)                 # the first look is not a change
        self.assertEqual(usage_tracker.settle_after({"eth0": "2"}, {"eth0": "3"}, 0), usage_tracker.SETTLE)
        self.assertEqual(usage_tracker.settle_after({"eth0": "3"}, {"eth0": "3", "usb0": "1"}, 1), usage_tracker.SETTLE)   # a phone was plugged in
        self.assertEqual(usage_tracker.settle_after({"eth0": "3"}, {"eth0": "3"}, 2), 1)
        class Collector:
            full = 0
            def collect(self): self.full += 1; return cable_snapshot(datetime(2026, 11, 18))
            def counters(self, names): return {name: (1, 1) for name in names}
        collector = Collector(); first = usage_tracker.next_snapshot(collector, None, 0)
        usage_tracker.next_snapshot(collector, first, 1); self.assertEqual(collector.full, 1)
        usage_tracker.next_snapshot(collector, first, 1, changed=True); self.assertEqual(collector.full, 2)

    def test_the_note_under_the_button_says_where_data_is_counted(self):
        from my_fedora_center.network_view_helpers import tracking_note
        when = datetime(2026, 11, 18); home = active_identity(snapshot(when)); cable = active_identity(cable_snapshot(when))
        self.assertEqual(tracking_note("Tracking", cable, cable), "Counting on Wired connection 1 now")
        self.assertEqual(tracking_note("Tracking", home, cable), "Counting on Wired connection 1 now · showing Home")
        self.assertEqual(tracking_note("Paused", home, None), "Not counting now: no Wi-Fi or cable connection · showing Home")
        self.assertEqual(tracking_note("Off", home, cable), "Counting is off · showing Home")
