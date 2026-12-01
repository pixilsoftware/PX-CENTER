"""The problem report: what goes in the file, what is left out, and that the error log cannot grow or fail."""
import sys
import tempfile
import threading
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from my_fedora_center import problem_report


class ErrorLogTests(unittest.TestCase):
    def test_an_error_is_kept_with_its_time_and_without_the_persons_name(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(problem_report, "_identity", return_value=("samira", "samira-laptop", "/home/samira")):
            log = Path(folder) / "state" / "errors.log"
            problem_report.record_error('File "/home/samira/app/page.py", line 3\nValueError: samira-laptop said no', log, datetime(2026, 11, 23, 9, 5, 0))
            text = log.read_text()
            self.assertIn("2026-11-23 09:05:00", text); self.assertIn("ValueError", text); self.assertIn("~/app/page.py", text)
            self.assertNotIn("samira", text)
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_the_log_keeps_only_the_newest_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "errors.log"
            for number in range(50): problem_report.record_error(f"error number {number} " + "x" * 100, log, limit=1000)
            text = log.read_text()
            self.assertLessEqual(len(text), 1000); self.assertIn("error number 49", text); self.assertNotIn("error number 0 ", text)

    def test_a_log_that_cannot_be_written_is_not_a_second_error(self):
        with tempfile.TemporaryDirectory() as folder:
            blocked = Path(folder) / "a-file"; blocked.write_text("")
            problem_report.record_error("anything", blocked / "errors.log")   # its folder is a file: must simply do nothing

    def test_uncaught_errors_are_recorded_and_still_reach_the_earlier_handlers(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "errors.log"; seen = []
            with mock.patch.object(sys, "excepthook", lambda *a: seen.append("main")), mock.patch.object(threading, "excepthook", lambda a: seen.append("thread")):
                problem_report.install_error_log(log)
                try: raise RuntimeError("the page fell over")
                except RuntimeError: sys.excepthook(*sys.exc_info())
                worker = threading.Thread(target=lambda: 1 / 0, name="reader"); worker.start(); worker.join()
            text = log.read_text()
            self.assertIn("the page fell over", text); self.assertIn("ZeroDivisionError", text); self.assertIn("background task (reader)", text)
            self.assertEqual(seen, ["main", "thread"])

    def test_no_log_reads_as_empty(self):
        self.assertEqual(problem_report.read_error_log(Path("/nonexistent/errors.log")), "")


class BundleTests(unittest.TestCase):
    def test_the_file_holds_the_guide_the_report_the_errors_and_numbered_pictures(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "report.zip"
            problem_report.write_bundle(target, "guide", "the system report", "", [("dashboard", b"PNG1"), ("security", b"PNG2")],
                                        readings=({"sys/class/drm/card0/device/vendor": "0x8086\n"}, ["sys/class/powercap/intel-rapl:0/energy_uj"]))
            self.assertEqual(target.stat().st_mode & 0o777, 0o600); self.assertFalse(target.with_name("report.zip.tmp").exists())
            with zipfile.ZipFile(target) as bundle:
                self.assertEqual(bundle.namelist(), ["READ-ME-FIRST.txt", "report.txt", "errors.txt", "pages/01-dashboard.png", "pages/02-security.png",
                                                     "readings/sys/class/drm/card0/device/vendor", "readings/NOT-READABLE.txt"])
                self.assertEqual(bundle.read("readings/NOT-READABLE.txt"), b"sys/class/powercap/intel-rapl:0/energy_uj\n")
                self.assertEqual(bundle.read("pages/02-security.png"), b"PNG2")
                self.assertIn("has not recorded any error", bundle.read("errors.txt").decode())

    def test_the_guide_says_what_the_pictures_can_show_and_how_each_page_behaved(self):
        text = problem_report.about_text({"Window size": "1190 × 778", "Appearance": "dark"},
                                         [("Dashboard", 1.5, ""), ("Security", 12.0, "still loading after 12 s; photographed as it was")], datetime(2026, 11, 23, 9, 5))
        self.assertIn("Made on 2026-11-23 at 09:05", text); self.assertIn("name of your Wi-Fi network", text); self.assertIn("your name and user name", text); self.assertIn("Look through them before you send", text)
        self.assertIn("Window size: 1190 × 778", text); self.assertIn("Dashboard: 1.5 s", text); self.assertIn("Security: 12.0 s · still loading after 12 s", text)

    def test_the_suggested_name_carries_the_time_so_two_reports_do_not_collide(self):
        self.assertEqual(problem_report.suggested_name(datetime(2026, 11, 23, 9, 5)), "my-fedora-center-problem-report-2026-11-23-0905.zip")


class ReadyTests(unittest.TestCase):
    def test_a_page_is_not_ready_while_its_grey_cards_are_up_or_it_says_it_is_busy(self):
        class Loading:
            def __init__(self, loaded): self.loaded = loaded
        class Page:
            def __init__(self, **facts): self.__dict__.update(facts)
        self.assertTrue(problem_report.page_is_ready(Page()))
        self.assertFalse(problem_report.page_is_ready(Page(loading=Loading(False))))
        self.assertTrue(problem_report.page_is_ready(Page(loading=Loading(True), _busy=False)))
        self.assertFalse(problem_report.page_is_ready(Page(loading=Loading(True), _busy=True)))
        self.assertFalse(problem_report.page_is_ready(Page(_loading=True)))


if __name__ == "__main__":
    unittest.main()
