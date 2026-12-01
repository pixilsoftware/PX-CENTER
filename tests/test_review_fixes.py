"""Behaviour added in the November 2026 product review: identity of the computer, part temperatures and the
hot-part reminder, plain wording helpers and small safety checks."""
from pathlib import Path
import tempfile
import unittest

from my_fedora_center.dashboard_insights import HOT_MARGIN, attention_items, hot_parts, part_temperature_caption, part_temperatures
from my_fedora_center.hardware import HardwareCollector, gpu_model_name
from my_fedora_center.sensors import Device, Reading
from my_fedora_center.text import noun, plural


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text, encoding="utf-8")


class ComputerIdentityTests(unittest.TestCase):
    def test_maker_model_kind_and_firmware_without_placeholders(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, value in (("sys_vendor", "HP"), ("product_name", "HP EliteBook 840 G5"), ("chassis_type", "10"), ("bios_version", "Q78 Ver. 01.31.00"), ("bios_date", "03/10/2025")):
                write(root, f"class/dmi/id/{name}", value + "\n")
            computer = HardwareCollector(root / "proc", root).computer()
            self.assertEqual((computer.name, computer.kind, computer.firmware, computer.firmware_date), ("HP EliteBook 840 G5", "Laptop", "Q78 Ver. 01.31.00", "10 March 2025"))
            write(root, "class/dmi/id/sys_vendor", "LENOVO\n"); write(root, "class/dmi/id/product_name", "20XW\n")
            self.assertEqual(HardwareCollector(root / "proc", root).computer().name, "LENOVO 20XW")
            write(root, "class/dmi/id/product_name", "To Be Filled By O.E.M.\n"); write(root, "class/dmi/id/sys_vendor", "System manufacturer\n")
            self.assertIsNone(HardwareCollector(root / "proc", root).computer().name)  # a board that never had its name filled in
        self.assertIsNone(HardwareCollector(Path("/nonexistent"), Path("/nonexistent")).computer().name)

    def test_graphics_get_the_name_people_know(self):
        self.assertEqual(gpu_model_name("Intel", "Kaby Lake-R GT2 [UHD Graphics 620]"), "Intel UHD Graphics 620")
        self.assertEqual(gpu_model_name("AMD", "Lexa PRO [Radeon 540/540X/550/550X / RX 540X/550/550X]"), "AMD Radeon 540/540X/550/550X / RX 540X/550/550X")
        self.assertEqual(gpu_model_name("NVIDIA", "GP107M [GeForce GTX 1050 Mobile]"), "NVIDIA GeForce GTX 1050 Mobile")
        self.assertIsNone(gpu_model_name("Intel", "Device 5917")); self.assertIsNone(gpu_model_name("Intel", None))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); asked = []
            write(root, "class/drm/card1/device/vendor", "0x8086\n"); write(root, "class/drm/card1/device/device", "0x5917\n")
            write(root, "class/drm/card1/device/uevent", "DRIVER=i915\nPCI_SLOT_NAME=0000:00:02.0\n")
            collector = HardwareCollector(root / "proc", root, pci_device=lambda slot: asked.append(slot) or "Kaby Lake-R GT2 [UHD Graphics 620]")
            self.assertEqual(collector.gpus()[0].model, "Intel UHD Graphics 620"); collector.gpus()
            self.assertEqual(asked, ["0000:00:02.0"])  # the database is asked once per card, not on every refresh


class PartTemperatureTests(unittest.TestCase):
    def devices(self, package: float):
        return [Device("coretemp:hwmon1", "Processor", "", (Reading("hwmon1/temp1_input", "Package id 0", "temperature", "°C", package, 100.0, 100.0),
                                                              Reading("hwmon1/temp2_input", "Core 0", "temperature", "°C", package - 2, 100.0, 100.0))),
                Device("nvme:hwmon2", "NVMe drive", "", (Reading("hwmon2/temp1_input", "Composite", "temperature", "°C", 38.0, 81.85, 84.85),)),
                Device("pch_cannonlake:hwmon3", "Chipset", "", (Reading("hwmon3/temp1_input", "Temperature 1", "temperature", "°C", 50.0),))]

    def test_one_row_per_part_with_its_own_limit_and_no_per_core_rows(self):
        parts = part_temperatures(self.devices(60.0))
        self.assertEqual([name for name, _value, _limit in parts], ["Processor", "Chipset", "NVMe drive"])
        self.assertEqual(parts[0][1:], (60.0, 100.0)); self.assertIsNone(parts[1][2])
        self.assertEqual(hot_parts(parts), ()); self.assertIn("40 °C below its own limit", part_temperature_caption(parts))

    def test_a_part_near_its_limit_becomes_a_reminder(self):
        parts = part_temperatures(self.devices(100.0 - HOT_MARGIN + 3))
        hot = hot_parts(parts)
        self.assertEqual([name for name, _value, _limit in hot], ["Processor"])
        items = attention_items(hot=hot)
        self.assertEqual((items[0].page, items[0].title), ("sensors", "Processor is running very hot"))
        self.assertIn("its limit is 100 °C", items[0].detail)
        self.assertIn("within 10 °C of its limit", part_temperature_caption(parts))
        self.assertEqual(attention_items(hot=()), ())
        self.assertEqual(part_temperature_caption(()), "This computer reports no temperatures.")


class WordingTests(unittest.TestCase):
    def test_plurals_are_real_words(self):
        self.assertEqual((plural(1, "update"), plural(2, "update"), plural(0, "update")), ("1 update", "2 updates", "0 updates"))
        self.assertEqual((plural(1, "entry", "entries"), plural(3, "entry", "entries")), ("1 entry", "3 entries"))
        self.assertEqual((noun(1, "file"), noun(4, "file")), ("file", "files"))

    def test_no_user_facing_text_uses_bracketed_plurals(self):
        """"update(s)" and "entry(ies)" are never shown: every count picks its noun."""
        for path in sorted((Path(__file__).resolve().parents[1] / "my_fedora_center").glob("*.py")):
            source = path.read_text(encoding="utf-8")
            for bad in ("(s) ", "(s).", "(s),", "(ies)"):
                if path.name == "text.py": continue
                with self.subTest(module=path.name, text=bad): self.assertNotIn(bad, source)

    def test_startup_time_gets_a_verdict_and_tasks_are_named_for_what_they_do(self):
        from my_fedora_center.maintenance_view import running_title
        from my_fedora_center.startup_view import startup_verdict
        self.assertIn("fast", startup_verdict(12.0)); self.assertIn("typical", startup_verdict(30.0)); self.assertIn("slower than most", startup_verdict(49.0))
        self.assertEqual(running_title("Remove older kernels"), "Removing older kernels")
        self.assertEqual(running_title("Delete old system logs"), "Deleting old system logs")
        self.assertEqual(running_title("Add Flathub"), "Adding Flathub")

    def test_only_web_links_from_repository_metadata_are_offered(self):
        from my_fedora_center.updates_view import web_address
        self.assertTrue(web_address("https://example.org/project")); self.assertTrue(web_address("http://example.org"))
        for bad in (None, "", "file:///etc/passwd", "javascript:alert(1)", "smb://server/share"):
            self.assertFalse(web_address(bad), bad)


class BatteryAndMemoryChartTests(unittest.TestCase):
    def test_battery_bar_splits_the_design_capacity_three_ways(self):
        from my_fedora_center.hardware_view import battery_parts
        parts = battery_parts(4330000, 1561000, 95)
        self.assertEqual([name for name, _value, _role in parts], ["Charged now", "Room left to charge", "Lost to wear"])
        self.assertEqual(sum(value for _name, value, _role in parts), 4330000)   # the parts are the whole battery as it was new
        self.assertEqual(parts[2][1], 4330000 - 1561000)
        for missing in ((None, 1, 50), (100, None, 50), (100, 50, None), (100, 120, 50), (100, 0, 50)):
            self.assertEqual(battery_parts(*missing), [])   # unknown or implausible figures draw nothing rather than a guess

    def test_memory_users_group_an_app_and_never_count_twice(self):
        from my_fedora_center.app_processes import ProcessReading
        from my_fedora_center.dashboard_insights import memory_users
        def reading(pid, name, app_id, memory): return ProcessReading(pid, name, app_id, 1, 0.0, memory, 0, None, None)
        readings = [reading(10, "brave", "brave-browser", 600), reading(11, "brave", "brave-browser", 400), reading(20, "gnome-shell", None, 500),
                    reading(30, "helper", None, 100), reading(31, "helper", None, 150), reading(40, "idle", None, 0)]
        users = memory_users(readings, lambda app_id: {"brave-browser": "Brave"}.get(app_id), limit=3)
        self.assertEqual(users, [("Brave", 1000), ("gnome-shell", 500), ("helper", 250)])


class WeekHistoryTests(unittest.TestCase):
    def test_store_keeps_temperature_and_answers_per_day(self):
        from datetime import datetime
        from my_fedora_center.activity_store import ActivityStore
        with tempfile.TemporaryDirectory() as folder:
            store = ActivityStore(Path(folder) / "activity.sqlite3")
            store.add(datetime(2026, 11, 15, 10, 0, 5), 10.0, 30.0, 50.0); store.add(datetime(2026, 11, 15, 10, 0, 35), 30.0, 30.0, 70.0)
            store.add(datetime(2026, 11, 16, 9, 0), 40.0, 50.0)            # a minute without a temperature keeps none, not a zero
            minute = store.since(datetime(2026, 11, 15))[0]
            self.assertEqual((minute.cpu_average, minute.temperature_average, minute.temperature_peak), (20.0, 60.0, 70.0))
            days = store.daily(datetime(2026, 11, 15))
            self.assertEqual(sorted(day.isoformat() for day in days), ["2026-11-15", "2026-11-16"])
            self.assertIsNone(days[datetime(2026, 11, 16).date()].temperature_peak)
            self.assertEqual(days[datetime(2026, 11, 15).date()].temperature_peak, 70.0)
            store.close()

    def test_a_store_made_before_temperatures_is_upgraded_in_place(self):
        import sqlite3
        from datetime import datetime
        from my_fedora_center.activity_store import ActivityStore
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "activity.sqlite3"
            old = sqlite3.connect(path)
            old.execute("CREATE TABLE minutes (minute TEXT PRIMARY KEY, cpu_sum REAL NOT NULL, cpu_peak REAL NOT NULL, memory_sum REAL NOT NULL, samples INTEGER NOT NULL)")
            old.execute("INSERT INTO minutes VALUES ('2026-11-10T08:00', 12.0, 12.0, 40.0, 1)"); old.commit(); old.close()
            store = ActivityStore(path)
            kept = store.since(datetime(2026, 11, 10))
            self.assertEqual((len(kept), kept[0].cpu_average, kept[0].temperature_average), (1, 12.0, None))   # old rows survive
            store.add(datetime(2026, 11, 17, 8, 0), 5.0, 20.0, 45.0); store.close()

    def test_week_series_and_the_typical_day(self):
        from datetime import date
        from my_fedora_center.activity_store import DayActivity
        from my_fedora_center.dashboard_insights import week_caption, week_series
        today = date(2026, 11, 17)
        days = {date(2026, 11, 14): DayActivity(10, 50, 30, None, None, 100), date(2026, 11, 15): DayActivity(20, 60, 30, 55, 80, 100),
                date(2026, 11, 16): DayActivity(14, 40, 30, 50, 70, 100), today: DayActivity(40, 90, 35, 60, 95, 100)}
        series = week_series(days, today, "cpu_average")
        self.assertEqual(len(series), 7); self.assertEqual(series[-1], (today, 40)); self.assertIsNone(series[0][1])   # an unrecorded day stays empty
        caption, typical = week_caption(series, "Processor use", "%")
        self.assertEqual(typical, 14); self.assertIn("higher than a typical day", caption)
        self.assertIsNone(week_caption(week_series({}, today, "cpu_average"), "Processor use", "%")[1])
        self.assertIsNone(week_caption(week_series({today: days[today]}, today, "cpu_average"), "Processor use", "%")[1])   # one day: nothing to compare with


class NotificationCenterTests(unittest.TestCase):
    def center(self, folder):
        from my_fedora_center.notifications import NotificationCenter
        return NotificationCenter(Path(folder) / "notifications.json", limit=5)

    def test_announced_once_then_again_only_as_the_category_allows(self):
        from datetime import datetime, timedelta
        from my_fedora_center.notifications import Condition
        everything = {"storage", "temperature", "drives", "battery"}
        full = Condition("storage", "storage", "Main drive is 95% full", "5 GB free.", "storage")
        failing = Condition("drives:Disk:Bad", "drives", "Disk reports a serious problem", "Back up now.", "disk_health")
        start = datetime(2026, 11, 17, 9, 0)
        with tempfile.TemporaryDirectory() as folder:
            center = self.center(folder)
            self.assertEqual([item.title for item in center.consider([full, failing], everything, start)], [full.title, failing.title])
            self.assertEqual(center.consider([full, failing], everything, start + timedelta(hours=2)), [])            # still true: not repeated
            again = center.consider([full, failing], everything, start + timedelta(hours=25))
            self.assertEqual([item.category for item in again], ["storage"])                                          # the drive reminder repeats daily, the failing disk does not
            self.assertEqual(center.consider([full], everything, start + timedelta(hours=26)), [])
            self.assertEqual(center.consider([full], everything, start + timedelta(hours=26, minutes=20)), [])       # seen gone for a while: forgotten
            back = center.consider([full, failing], everything, start + timedelta(hours=27))
            self.assertEqual([item.category for item in back], ["drives"])                                            # it went away and came back: that is news
            self.assertEqual(center.consider([full, failing], {"temperature"}, start + timedelta(hours=27, minutes=30)), [])   # kinds turned off in Settings stay silent
            self.assertEqual(center.unread, 2); center.mark_read(); self.assertEqual(center.unread, 0)             # one entry per thing: the newest replaced the older one
            reopened = self.center(folder)                                                                             # survives a restart
            self.assertEqual(len(reopened.items), 2); self.assertEqual(reopened.consider([full, failing], everything, start + timedelta(hours=28)), [])

    def test_starting_the_app_does_not_announce_the_same_thing_again(self):
        from datetime import datetime, timedelta
        from my_fedora_center.notifications import Condition
        updates = Condition("updates:security", "updates", "2 important security updates, 2 critical", "Chromium.", "updates")
        start = datetime(2026, 11, 17, 15, 52)
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(len(self.center(folder).consider([updates], {"updates"}, start)), 1)
            restarted = self.center(folder)                                                                            # the app was closed and opened again
            self.assertEqual(restarted.consider([], {"updates"}, start + timedelta(minutes=4)), [])                   # the update list is not in yet…
            self.assertEqual(restarted.consider([updates], {"updates"}, start + timedelta(minutes=5)), [])            # …and when it arrives it is not news
            fewer = Condition("updates:security", "updates", "1 important security update", "Chromium.", "updates")
            restarted.announced.clear()
            self.assertEqual(len(restarted.consider([fewer], {"updates"}, start + timedelta(hours=3))), 1)
            self.assertEqual([item.title for item in restarted.items], ["1 important security update"])               # the newer news replaced the older entry

    def test_repeats_already_in_the_list_are_merged_when_it_is_opened(self):
        import json
        from my_fedora_center.notifications import NotificationCenter
        row = lambda number, minute, key, title: {"id": number, "at": f"2026-11-17T01:{minute:02d}", "category": "updates", "title": title, "body": "", "page": "updates", "read": True, "key": key}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "notifications.json"
            path.write_text(json.dumps({"items": [row(1, 1, "updates:security", "31 important security updates"), row(2, 1, "updates:firmware", "1 firmware update available"),
                                                   row(3, 6, "updates:security", "31 important security updates"), row(4, 6, "updates:firmware", "1 firmware update available"),
                                                   row(5, 11, "updates:security", "2 important security updates")]}), encoding="utf-8")
            self.assertEqual([item.id for item in NotificationCenter(path).items], [4, 5])

    def test_a_flickering_reading_is_not_announced_every_time(self):
        from datetime import datetime, timedelta
        from my_fedora_center.notifications import Condition
        hot = Condition("temperature:Processor", "temperature", "Processor is running very hot", "About 95 °C.", "sensors")
        start = datetime(2026, 11, 17, 9, 0)
        with tempfile.TemporaryDirectory() as folder:
            center = self.center(folder)
            self.assertEqual(len(center.consider([hot], {"temperature"}, start)), 1)
            self.assertEqual(center.consider([], {"temperature"}, start + timedelta(minutes=2)), [])                   # it cooled down…
            self.assertEqual(center.consider([hot], {"temperature"}, start + timedelta(minutes=4)), [])               # …and heated up again within the hour
            self.assertEqual(len(center.consider([hot], {"temperature"}, start + timedelta(minutes=70))), 1)

    def test_list_is_capped_and_a_damaged_file_starts_empty(self):
        from datetime import datetime, timedelta
        from my_fedora_center.notifications import Condition, NotificationCenter
        with tempfile.TemporaryDirectory() as folder:
            center = self.center(folder)
            for index in range(8):
                center.consider([Condition(f"services:{index}", "services", f"Service {index} failed", "", "services")], {"services"}, datetime(2026, 11, 17, 9, index))
            self.assertEqual([item.title for item in center.newest_first()][:2], ["Service 7 failed", "Service 6 failed"]); self.assertEqual(len(center.items), 5)
            center.clear(); self.assertEqual(center.items, [])
            (Path(folder) / "notifications.json").write_text("{broken")
            self.assertEqual(NotificationCenter(Path(folder) / "notifications.json").items, [])

    def test_quiet_hours_wrap_past_midnight(self):
        from datetime import datetime
        from my_fedora_center.notifications import describe_time, in_quiet_hours
        at = lambda hour: datetime(2026, 11, 17, hour, 30)
        self.assertTrue(in_quiet_hours(at(23), True, 23, 7)); self.assertTrue(in_quiet_hours(at(3), True, 23, 7)); self.assertFalse(in_quiet_hours(at(12), True, 23, 7))
        self.assertTrue(in_quiet_hours(at(14), True, 13, 15)); self.assertFalse(in_quiet_hours(at(3), False, 23, 7)); self.assertFalse(in_quiet_hours(at(3), True, 5, 5))
        self.assertEqual(describe_time(datetime(2026, 11, 17, 9, 5), at(12)), "Today 09:05"); self.assertEqual(describe_time(datetime(2026, 11, 16, 22, 0), at(12)), "Yesterday 22:00")

    def test_attention_items_carry_a_category_and_low_memory_and_battery_are_noticed(self):
        from types import SimpleNamespace
        from my_fedora_center.dashboard_insights import MemoryBreakdown, conditions_from
        from my_fedora_center.hardware import BatteryInfo
        from my_fedora_center.notifications import CATEGORIES
        items = attention_items(batteries=(BatteryInfo("BAT0", 12, "Discharging", 100, 90, 90.0, 10, "uWh"),), memory=MemoryBreakdown(1000, 950, 30, 20),
                                hot=(("Processor", 95.0, 100.0),), failed_services=2)
        conditions = conditions_from(items)
        self.assertEqual(sorted(condition.category for condition in conditions), ["battery", "memory", "services", "temperature"])
        self.assertTrue(all(condition.key.split(":")[0] == condition.category and condition.category in CATEGORIES for condition in conditions))
        self.assertEqual(attention_items(batteries=(BatteryInfo("BAT0", 12, "Charging", 100, 90, 90.0, 10, "uWh"),), memory=MemoryBreakdown(1000, 400, 300, 300)), ())


class NotificationSilencingTests(unittest.TestCase):
    def test_snooze_waits_and_mute_is_for_good(self):
        from datetime import datetime, timedelta
        from my_fedora_center.notifications import Condition, NotificationCenter
        worn = Condition("battery:BAT0:worn", "battery", "Battery holds 36%", "It runs for less time.", "hardware")
        firmware = Condition("updates:firmware", "updates", "1 firmware update available", "UEFI dbx.", "maintenance")
        start = datetime(2026, 11, 17, 9, 0); on = {"battery", "updates"}
        with tempfile.TemporaryDirectory() as folder:
            center = NotificationCenter(Path(folder) / "notifications.json")
            self.assertEqual(len(center.consider([worn, firmware], on, start)), 2)
            self.assertEqual(center.items[0].key, "battery:BAT0:worn")
            center.snooze("battery:BAT0:worn", start + timedelta(hours=1)); center.mute("updates:firmware")
            self.assertEqual(center.consider([worn, firmware], on, start + timedelta(minutes=30)), [])
            later = center.consider([worn, firmware], on, start + timedelta(minutes=61))
            self.assertEqual([item.key for item in later], ["battery:BAT0:worn"])                # the snooze ran out; the muted one stays silent
            reopened = NotificationCenter(Path(folder) / "notifications.json")
            self.assertEqual(reopened.muted, {"updates:firmware"})                                # remembered across restarts
            reopened.unmute_all(); self.assertEqual(reopened.muted, set())

    def test_background_notifications_join_the_list_without_being_repeated(self):
        from datetime import datetime, timedelta
        from my_fedora_center.activity_recorder import record_in_center
        from my_fedora_center.notifications import Condition, NotificationCenter
        start = datetime(2026, 11, 17, 3, 0)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "notifications.json"
            app = NotificationCenter(path)                                                         # the app's own instance, opened earlier
            record_in_center([("Main drive is nearly full", "95% used."), ("A service reported a failure", "cups.service."),
                              ("SAMSUNG X reports a serious problem", "Back up your files now."), ("Critical security updates are available", "openssl.")], start, NotificationCenter(path))
            self.assertEqual([item.category for item in app.newest_first()], ["updates", "drives", "services", "storage"])   # it notices the file changed
            self.assertEqual(app.items[2].key, "drives:SAMSUNG X:Bad")
            still_true = [Condition("storage", "storage", "Main drive is 95% full", "", "storage"), Condition("drives:SAMSUNG X:Bad", "drives", "SAMSUNG X reports a serious problem", "", "disk_health")]
            self.assertEqual(app.consider(still_true, {"storage", "drives"}, start + timedelta(hours=5)), [])                # not announced a second time


class StartupToggleTests(unittest.TestCase):
    """Turning startup entries off and on: only in the person's own folder, reversible, and never for parts of the desktop."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(); root = Path(self.folder.name)
        self.config_home = root / "home-config"; self.system = root / "etc-xdg"
        (self.config_home / "autostart").mkdir(parents=True); (self.system / "autostart").mkdir(parents=True)

    def tearDown(self): self.folder.cleanup()

    def entry(self, folder: Path, name: str, extra: str = "") -> None:
        (folder / "autostart" / name).write_text(f"[Desktop Entry]\nType=Application\nName={name.removesuffix('.desktop').title()}\nName[ar]=اسم\nExec=/usr/bin/true\n{extra}", encoding="utf-8")

    def scan(self):
        from my_fedora_center.startup_apps import StartupCollector
        return {entry.filename: entry for entry in StartupCollector(config_home=self.config_home, config_dirs=(self.system,), desktop="GNOME").scan().entries}

    def test_a_system_entry_is_switched_off_by_a_copy_and_back_on_by_removing_it(self):
        from my_fedora_center.startup_control import set_startup
        self.entry(self.system, "chat.desktop")
        original = (self.system / "autostart" / "chat.desktop").read_text()
        message = set_startup(self.scan()["chat.desktop"], False, self.config_home, (self.system,))
        self.assertIn("no longer start", message)
        self.assertEqual((self.system / "autostart" / "chat.desktop").read_text(), original)        # the system's file is never touched
        copy = (self.config_home / "autostart" / "chat.desktop").read_text()
        self.assertIn("Hidden=true", copy); self.assertIn("Name[ar]=اسم", copy)                       # translations survive the copy
        self.assertEqual(self.scan()["chat.desktop"].state, "Disabled")
        set_startup(self.scan()["chat.desktop"], True, self.config_home, (self.system,))
        self.assertFalse((self.config_home / "autostart" / "chat.desktop").exists())                  # back to exactly how it was
        self.assertEqual(self.scan()["chat.desktop"].state, "Configured to start")

    def test_the_persons_own_entry_is_edited_in_place_and_kept(self):
        from my_fedora_center.startup_control import set_startup
        self.entry(self.config_home, "notes.desktop", "X-Custom=keep\n")
        set_startup(self.scan()["notes.desktop"], False, self.config_home, (self.system,))
        self.assertEqual(self.scan()["notes.desktop"].state, "Disabled")
        set_startup(self.scan()["notes.desktop"], True, self.config_home, (self.system,))
        text = (self.config_home / "autostart" / "notes.desktop").read_text()
        self.assertTrue((self.config_home / "autostart" / "notes.desktop").exists()); self.assertIn("X-Custom=keep", text); self.assertNotIn("Hidden", text)
        self.assertEqual(self.scan()["notes.desktop"].state, "Configured to start")

    def test_an_installed_app_is_added_then_switched_and_removed(self):
        from my_fedora_center.startup_control import add_startup, added_here, remove_startup, set_startup
        launcher = Path(self.folder.name) / "org.example.Notes.desktop"
        launcher.write_text("[Desktop Entry]\nType=Application\nName=Notes\nExec=notes --hidden\nNoDisplay=true\nIcon=notes\n", encoding="utf-8")
        message = add_startup(launcher, "org.example.Notes.desktop", self.config_home)
        self.assertIn("Notes will start", message)
        added = self.scan()["org.example.Notes.desktop"]
        self.assertEqual((added.state, added.exec_line), ("Configured to start", "notes --hidden")); self.assertTrue(added_here(added.path))
        self.assertNotIn("NoDisplay", added.path.read_text())                                       # a hidden launcher must still be allowed to start
        with self.assertRaises(ValueError): add_startup(launcher, "org.example.Notes.desktop", self.config_home)   # not twice
        set_startup(added, False, self.config_home, (self.system,)); self.assertEqual(self.scan()["org.example.Notes.desktop"].state, "Disabled")
        self.assertTrue(added_here(self.scan()["org.example.Notes.desktop"].path))                  # switching it off keeps it removable
        self.assertIn("removed from the startup list", remove_startup(self.scan()["org.example.Notes.desktop"], self.config_home))
        self.assertNotIn("org.example.Notes.desktop", self.scan()); self.assertTrue(launcher.exists())   # the app itself is untouched

    def test_only_entries_added_here_can_be_removed_and_bad_launchers_are_refused(self):
        from my_fedora_center.startup_control import add_startup, remove_startup
        self.entry(self.config_home, "mine.desktop"); self.entry(self.system, "chat.desktop")
        for name in ("mine.desktop", "chat.desktop"):
            with self.assertRaises(ValueError): remove_startup(self.scan()[name], self.config_home)
        self.assertTrue((self.config_home / "autostart" / "mine.desktop").exists())
        broken = Path(self.folder.name) / "broken.desktop"; broken.write_text("[Desktop Entry]\nType=Link\nName=Site\nURL=https://example.org\n", encoding="utf-8")
        with self.assertRaises(ValueError): add_startup(broken, "broken.desktop", self.config_home)
        with self.assertRaises(ValueError): add_startup(broken, "../escape.desktop", self.config_home)   # never outside the startup folder

    def test_parts_of_the_desktop_and_odd_entries_have_no_switch(self):
        from my_fedora_center.startup_control import PROTECTED_REASON, set_startup, toggle_reason
        self.entry(self.system, "gnome-keyring-secrets.desktop"); self.entry(self.system, "org.gnome.SettingsDaemon.Power.desktop")
        self.entry(self.system, "phase.desktop", "X-GNOME-Autostart-Phase=Initialization\n"); self.entry(self.system, "kde-only.desktop", "OnlyShowIn=KDE;\n")
        entries = self.scan()
        for name in ("gnome-keyring-secrets.desktop", "org.gnome.SettingsDaemon.Power.desktop", "phase.desktop"):
            self.assertEqual(toggle_reason(entries[name], self.config_home), PROTECTED_REASON, name)
            with self.assertRaises(ValueError): set_startup(entries[name], False, self.config_home, (self.system,))
        self.assertIn("does not start on this desktop", toggle_reason(entries["kde-only.desktop"], self.config_home))
        self.assertEqual(list((self.config_home / "autostart").iterdir()), [])                         # nothing was written for any of them


class ServiceControlTests(unittest.TestCase):
    def service(self, name, manager="System services", active="active", sub="running"):
        from my_fedora_center.services import Service
        return Service(name, "A service", active, sub, "loaded", manager)

    def test_services_the_computer_needs_offer_no_action(self):
        from my_fedora_center.service_control import OWN_REASON, PROTECTED_REASON, action_step, available_actions, protected_reason
        for name in ("systemd-logind.service", "dbus-broker.service", "gdm.service", "NetworkManager.service", "polkit.service", "user@1000.service", "firewalld.service",
                     "wpa_supplicant.service", "pipewire.service", "org.gnome.Shell@wayland.service", "getty@tty1.service"):
            service = self.service(name)
            self.assertEqual(protected_reason(service), PROTECTED_REASON, name); self.assertEqual(available_actions(service, "enabled"), [])
            with self.assertRaises(ValueError): action_step(service, "stop")
        self.assertEqual(protected_reason(self.service("my-fedora-center-activity.service", "User services")), OWN_REASON)
        self.assertIn("unusual name", protected_reason(self.service("bad name;rm.service")))
        self.assertIsNone(protected_reason(self.service("cups.service")))

    def test_actions_fit_the_state_and_commands_are_exact(self):
        from my_fedora_center.service_control import action_step, available_actions, startup_text
        running = self.service("cups.service"); stopped = self.service("bluetooth.service", active="inactive", sub="dead")
        self.assertEqual(available_actions(running, "enabled"), ["stop", "restart", "disable"])
        self.assertEqual(available_actions(stopped, "disabled"), ["start", "enable"])
        self.assertEqual(available_actions(stopped, "static"), ["start"])                             # no switch of its own: nothing to enable
        self.assertEqual(action_step(running, "restart").command, ("pkexec", "systemctl", "restart", "--", "cups.service"))
        mine = self.service("syncthing.service", "User services")
        self.assertEqual(action_step(mine, "stop").command, ("systemctl", "--user", "stop", "--", "syncthing.service"))   # your own service: no password
        with self.assertRaises(ValueError): action_step(running, "mask")
        self.assertIn("Starts with the computer", startup_text("enabled")); self.assertIn("not reported", startup_text(None))


if __name__ == "__main__":
    unittest.main()


class ConnectionCheckTests(unittest.TestCase):
    """The step-by-step internet check says in plain words where the connection stops."""

    def runner(self, router=True, outside=True, route=True):
        import subprocess
        def run(arguments, timeout=12):
            if arguments[0] == "ip":
                return subprocess.CompletedProcess(arguments, 0, '[{"dst":"default","gateway":"192.168.1.1","dev":"wlp2s0"}]' if route else "[]", "")
            answers = router if arguments[-1] == "192.168.1.1" else outside
            text = "3 packets transmitted, 3 received, 0% packet loss\nrtt min/avg/max/mdev = 1.0/2.5/4.0/1.0 ms" if answers else "3 packets transmitted, 0 received, 100% packet loss"
            return subprocess.CompletedProcess(arguments, 0 if answers else 1, text, "")
        return run

    def test_each_place_the_connection_can_stop_gets_its_own_answer(self):
        from my_fedora_center.network_tools import check_connection
        working = check_connection(self.runner(), lambda: 12.0, lambda: "ok")
        self.assertTrue(working.working); self.assertEqual(working.verdict, "The internet is working."); self.assertEqual(working.advice, "")
        self.assertEqual([step.ok for step in working.steps], [True, True, True, True]); self.assertIn("Wi-Fi", working.steps[0].text); self.assertIn("2 ms", working.steps[1].text)
        offline = check_connection(self.runner(route=False), lambda: 12.0, lambda: "ok")
        self.assertFalse(offline.working); self.assertIn("not connected to a network", offline.verdict); self.assertEqual(len(offline.steps), 1)
        portal = check_connection(self.runner(), lambda: 12.0, lambda: "portal")
        self.assertIn("sign-in page", portal.verdict); self.assertIn("web browser", portal.advice)
        no_names = check_connection(self.runner(), lambda: None, lambda: "ok")
        self.assertIn("names cannot be looked up", no_names.verdict); self.assertIsNone(no_names.steps[3].ok)
        provider = check_connection(self.runner(outside=False), lambda: None, lambda: "ok")
        self.assertIn("the internet behind it is not", provider.verdict); self.assertIn("provider", provider.advice)
        router = check_connection(self.runner(router=False, outside=False), lambda: None, lambda: "ok")
        self.assertEqual(router.verdict, "Your router is not answering.")
        blocked = check_connection(self.runner(), lambda: 12.0, lambda: "failed")
        self.assertIn("pages do not load", blocked.verdict); self.assertIn("VPN", blocked.advice)

    def test_commands_take_only_addresses_and_speed_is_capped(self):
        import io
        from my_fedora_center import network_tools
        from my_fedora_center.network_tools import SPEED_BYTES, connection_kind, default_route, measure_download, ping
        calls = []
        def run(arguments, timeout=12):
            import subprocess
            calls.append(arguments); return subprocess.CompletedProcess(arguments, 0, '[{"gateway":"10.0.0.1; rm -rf /","dev":"eth0"}]', "")
        self.assertIsNone(default_route(run)); self.assertEqual(ping("example.com; reboot", run), (None, 100)); self.assertEqual(len(calls), 1)   # an odd address is never passed on
        self.assertEqual([connection_kind(name) for name in ("wlp2s0", "enp0s31f6", "tailscale0", "weird0")], ["Wi-Fi", "a network cable", "a VPN", "weird0"])
        self.assertLessEqual(SPEED_BYTES, 10_000_000)   # a phone hotspot must not be drained by a measurement
        clock = iter(range(0, 100))
        class Stream(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *_a): return False
        seen = []
        def open_url(request, timeout=10):
            seen.append(request.full_url); return Stream(b"x" * 400_000)
        result = measure_download(open_url, lambda: next(clock) / 10, limit=200_000, seconds=6)
        self.assertEqual(seen, ["https://speed.cloudflare.com/__down?bytes=200000"]); self.assertGreaterEqual(result.bytes_used, 200_000); self.assertLess(result.bytes_used, 400_000)
        self.assertGreater(result.megabits, 0); self.assertIn("bit/s", result.text)
        def broken(request, timeout=10): raise OSError("no route")
        with self.assertRaises(OSError): measure_download(broken)


class SystemReportTests(unittest.TestCase):
    def test_identifying_details_are_taken_out(self):
        from my_fedora_center.system_report import scrub
        text = "user sam at /home/sam/Documents on host laptop-7 mac aa:bb:cc:dd:ee:ff ip 192.168.1.20 and fe80:0:0:0:1:2:3:4 kernel 7.3.3 samantha stays"
        cleaned = scrub(text, "sam", "laptop-7", "/home/sam")
        for secret in ("/home/sam", "laptop-7", "aa:bb:cc:dd:ee:ff", "192.168.1.20", "fe80:0:0:0:1:2:3:4", "user sam "): self.assertNotIn(secret, cleaned)
        self.assertIn("~/Documents", cleaned); self.assertIn("[user]", cleaned); self.assertIn("kernel 7.3.3", cleaned); self.assertIn("samantha", cleaned)   # only whole words are replaced

    def test_one_failing_part_does_not_lose_the_report_and_it_is_saved_privately(self):
        from datetime import datetime
        from my_fedora_center.system_report import build_report, save_report, suggested_name
        def broken(): raise RuntimeError("udisks is gone")
        report = build_report(datetime(2026, 11, 17, 17, 0), (("This computer", lambda: ["Model: Example 15", "Owner folder /home/sam/x"]), ("Drives", broken)), user="sam", host="box", home="/home/sam")
        self.assertIn("Made on 2026-11-17 at 17:00", report); self.assertIn("Model: Example 15", report); self.assertIn("This part could not be read (RuntimeError).", report)
        self.assertIn("~/x", report); self.assertNotIn("/home/sam", report); self.assertIn("Left out on purpose", report)
        self.assertEqual(suggested_name(datetime(2026, 11, 17)), "system-report-2026-11-17.txt")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "report.txt"; save_report(report, target)
            self.assertEqual(target.read_text(encoding="utf-8"), report); self.assertEqual(target.stat().st_mode & 0o777, 0o600)


class ExternalDriveTests(unittest.TestCase):
    """Only drives that can be removed are listed, and a refusal says not to unplug."""

    def drive(self, name, stop=False, can_eject=False, media=True, volumes=()):
        import types
        def volume(label, path):
            mount = types.SimpleNamespace(get_root=lambda: types.SimpleNamespace(get_path=lambda: path)) if path else None
            return types.SimpleNamespace(get_name=lambda: label, get_mount=lambda: mount)
        return types.SimpleNamespace(get_name=lambda: name, can_stop=lambda: stop, can_eject=lambda: can_eject, has_media=lambda: media,
                                     get_volumes=lambda: [volume(label, path) for label, path in volumes])

    def test_built_in_drives_and_empty_readers_are_left_out(self):
        import types
        from my_fedora_center.external_drives import external_drives
        monitor = types.SimpleNamespace(get_connected_drives=lambda: [
            self.drive("Internal NVMe"), self.drive("Card reader", can_eject=True, media=False),
            self.drive("USB disk", stop=True, volumes=(("Backup", "/run/media/x/Backup"), ("Spare", None))), self.drive("Stick", can_eject=True)])
        usage = lambda path: types.SimpleNamespace(free=120_000_000_000, total=512_000_000_000)
        found = external_drives(monitor, usage)
        self.assertEqual([item.name for item in found], ["USB disk", "Stick"])
        self.assertEqual(found[0].detail, "Backup: 120.0 GB free of 512.0 GB · Spare: connected, not opened"); self.assertEqual(found[1].detail, "No readable volume on it")

    def test_a_refused_eject_says_what_to_do_and_not_to_unplug(self):
        from my_fedora_center.external_drives import eject_error_text
        self.assertIn("Close the files", eject_error_text("Error unmounting /dev/sda1: target is busy"))
        for message in ("target is busy", "Not authorized to perform operation", "Something odd happened."): self.assertIn("Do not unplug it yet", eject_error_text(message))

    def test_a_connected_drive_becomes_one_notification_that_opens_storage(self):
        import types
        from datetime import datetime
        from my_fedora_center.external_drives import connected_condition, is_external
        from my_fedora_center.notifications import CATEGORIES, NotificationCenter, enabled_categories
        from my_fedora_center.settings import Settings
        self.assertIn("devices", CATEGORIES); self.assertTrue(Settings().notify_devices); self.assertIn("devices", enabled_categories(Settings()))
        self.assertNotIn("devices", enabled_categories(Settings(notify_devices=False)))
        condition = connected_condition("SKHynix  512GB\nDisk")
        self.assertEqual((condition.key, condition.category, condition.title, condition.page), ("devices:SKHynix 512GB Disk", "devices", "SKHynix 512GB Disk was connected", "storage"))
        self.assertIn("eject it there before you unplug", condition.body)
        self.assertTrue(is_external(self.drive("USB", stop=True))); self.assertFalse(is_external(self.drive("Internal")))
        with tempfile.TemporaryDirectory() as folder:
            center = NotificationCenter(Path(folder) / "notifications.json")
            center.record(condition, datetime(2026, 11, 17, 17, 30)); center.record(condition, datetime(2026, 11, 17, 18, 0))   # unplugged and plugged in again
            self.assertEqual([(item.title, item.at[-5:]) for item in center.items], [("SKHynix 512GB Disk was connected", "18:00")])   # one entry, the newest


class ErrorExplanationTests(unittest.TestCase):
    """Known log messages get a plain explanation; anything else gets none, never a guess."""

    def test_real_messages_are_explained_with_the_right_weight(self):
        from my_fedora_center.error_explain import ATTENTION, HARMLESS, USUALLY, explain
        cases = (("kernel", "Buffer I/O error on dev sda1, logical block 0, async page read", ATTENTION, "A drive stopped answering (sda)", "disk_health"),
                 ("kernel", "xhci_hcd 0000:3b:00.0: HC died; cleaning up", ATTENTION, "The USB ports stopped working", "maintenance"),
                 ("kernel", "Out of memory: Killed process 4242 (firefox) total-vm:1kB", ATTENTION, "Memory ran out and firefox was closed", "performance"),
                 ("gnome-software", "libostree HTTP error from remote flathub for <https://dl.flathub.org/repo/config>: Timeout was reached", USUALLY, "The Software app could not download from flathub", "network"),
                 ("systemd", r"Failed to start app-gnome-remmina\x2dapplet-3349.scope - Application launched by gnome-session-service.", USUALLY, "A start-up app could not be started (remmina-applet)", "startup_apps"),
                 ("systemd", "Failed to start cups.service - CUPS Scheduler.", USUALLY, "A background service failed (cups.service)", "services"),
                 ("systemd", "Failed to start dnf-makecache.service - dnf5 makecache.", HARMLESS, "The automatic refresh of the software list failed once", ""),
                 ("systemd-coredump", "Process 175283 (ibus-daemon) of user 1000 dumped core.", USUALLY, "ibus-daemon crashed", "updates"),
                 ("gdm-password", "gkr-pam: unable to locate daemon control file", HARMLESS, "The password keyring was not ready yet at login", ""),
                 ("kernel", "ACPI BIOS Error (bug): AE_AML_BUFFER_LIMIT, Field [CAP1] at bit offset/length 64/32", HARMLESS, "The computer's firmware describes something incorrectly", "maintenance"),
                 ("dbus-broker-launch", "Activation request for 'org.freedesktop.Avahi' failed.", USUALLY, "A helper service could not be started (org.freedesktop.Avahi)", "services"))
        for identifier, message, level, title, page in cases:
            known = explain(identifier, message, 3)
            self.assertIsNotNone(known, message); self.assertEqual((known.level, known.title, known.page), (level, title, page), message)
            self.assertTrue(known.meaning.endswith(".")); self.assertNotIn("{", known.meaning + known.action + known.title)

    def test_no_guess_is_made_and_ordinary_notices_are_left_alone(self):
        from my_fedora_center.error_explain import explain
        for identifier, message in (("polkitd", "Error evaluating admin rules: Error: Helper exited with non-zero exit status 1"), ("kernel", "something nobody has seen before"),
                                    ("myapp", "Failed to frobnicate the widget"), ("pipewire", "ACPI Error: this is not the kernel speaking"), (None, None)):
            self.assertIsNone(explain(identifier, message, 3), message)
        self.assertIsNone(explain("kernel", "iwlwifi 0000:02:00.0: Device error - SW reset", 6))       # the same words as an ordinary notice: not a problem report
        self.assertIsNotNone(explain("kernel", "iwlwifi 0000:02:00.0: Device error - SW reset", 3))
        odd = explain("systemd", "Failed to start app-gnome-<b>x</b>&y-12.scope - Application", 3)
        self.assertNotIn("<", odd.title); self.assertNotIn("&", odd.title)                               # a name from the log cannot carry markup into the page

    def test_repeats_are_counted_together_and_what_matters_comes_first(self):
        import types
        from datetime import datetime
        from my_fedora_center.error_explain import ATTENTION, summarize
        event = lambda minute, identifier, message, severity=3: types.SimpleNamespace(identifier=identifier, unit=None, message=message, severity=severity, timestamp=datetime(2026, 11, 17, 16, minute))
        events = [event(1, "gdm-password", "gkr-pam: unable to locate daemon control file"), event(2, "gdm-password", "gkr-pam: unable to locate daemon control file"),
                  event(3, "kernel", "I/O error, dev sda, sector 5 op 0x0:(READ)"), event(9, "kernel", "Buffer I/O error on dev sda1, logical block 0"), event(4, "kernel", "a line nobody knows"),
                  event(5, "kernel", "x86/cpu: SGX disabled or unsupported by BIOS.", 6)]
        groups, unexplained = summarize(events)
        self.assertEqual([(group.explanation.title, group.count) for group in groups], [("A drive stopped answering (sda)", 2), ("The password keyring was not ready yet at login", 2)])
        self.assertEqual((groups[0].explanation.level, groups[0].latest.timestamp.minute, unexplained), (ATTENTION, 9, 2))


class WindowFitsTheScreenTests(unittest.TestCase):
    """The starting window is sized from the screen's logical size (what is left after display scaling)."""
    def test_starting_size_never_exceeds_the_screen_and_small_screens_start_maximized(self):
        from my_fedora_center.app import COLLAPSE_BELOW, MIN_WINDOW, initial_window_size
        for screen in ((960, 540), (1024, 768), (1280, 720), (1280, 800), (1366, 768), (1536, 864), (1920, 1080), (2560, 1440), (3840, 2160)):
            width, height, fill = initial_window_size(*screen)
            self.assertLessEqual(width, max(screen[0], MIN_WINDOW[0]), screen); self.assertLessEqual(height, max(screen[1], MIN_WINDOW[1]), screen)
            self.assertGreaterEqual(width, MIN_WINDOW[0]); self.assertGreaterEqual(height, MIN_WINDOW[1])
        self.assertEqual(initial_window_size(1920, 1080), (1190, 777, False)); self.assertEqual(initial_window_size(1366, 768), (1180, 672, False))
        self.assertEqual(initial_window_size(2560, 1440), (1500, 960, False)); self.assertEqual(initial_window_size(3840, 2160), (1500, 960, False))
        self.assertEqual(initial_window_size(960, 540), (896, 444, True))        # a 1920×1080 screen at 200%
        self.assertTrue(initial_window_size(1280, 680)[2]); self.assertTrue(initial_window_size(1024, 768)[2])
        self.assertLessEqual(MIN_WINDOW[1], 540 - 32 - 60)                        # fits under the top bar of the smallest common screen
        self.assertGreaterEqual(COLLAPSE_BELOW - 220, MIN_WINDOW[0])              # with the sidebar shown, a page still gets the minimum width
