from pathlib import Path
import json
import subprocess
import threading
import unittest

from my_fedora_center.diagnostics import JournalCollector, JournalEvent, group_repeats, matches_event, message_shape, parse_event, sanitize_text
from my_fedora_center.diagnostics_view import expanded_event_is_visible, toggled_event

ROOT = Path(__file__).resolve().parents[1]  # tests run from any folder


def record(message="Failure\x00reported", priority="3", unit="anydesk.service"):
    return {"MESSAGE": message, "PRIORITY": priority, "__REALTIME_TIMESTAMP": "1700000000000000", "_SYSTEMD_UNIT": unit, "SYSLOG_IDENTIFIER": "anydesk", "_PID": "42", "MESSAGE_ID": "example"}


class RepeatTests(unittest.TestCase):
    @staticmethod
    def event(message, stamp, severity="3", unit="kernel.service"):
        item = parse_event({"MESSAGE": message, "PRIORITY": severity, "__REALTIME_TIMESTAMP": str(stamp * 1_000_000), "_SYSTEMD_UNIT": unit, "SYSLOG_IDENTIFIER": unit.split(".")[0]}, "System journal")
        assert item is not None
        return item

    def test_numbers_do_not_make_a_message_different(self):
        self.assertEqual(message_shape("retry 3 of 5 at 0x1f00"), message_shape("retry   4 of 5 at 0xBEEF"))
        self.assertNotEqual(message_shape("disk full"), message_shape("disk failing"))

    def test_the_same_message_is_listed_once_with_its_count_and_first_time(self):
        events = [self.event("retry 1 of 5", 1700000000), self.event("retry 2 of 5", 1700000060), self.event("retry 3 of 5", 1700000120), self.event("disk full", 1700000030)]
        groups = group_repeats(events)
        self.assertEqual([(entry[0].message, entry[1]) for entry in groups], [("retry 3 of 5", 3), ("disk full", 1)])   # newest group first, newest event shown
        self.assertEqual(groups[0][2], events[0].timestamp)
        self.assertEqual(sum(entry[1] for entry in groups), len(events))   # nothing is dropped

    def test_a_different_program_or_severity_is_a_different_group(self):
        events = [self.event("timeout", 1700000000), self.event("timeout", 1700000001, unit="other.service"), self.event("timeout", 1700000002, severity="4")]
        self.assertEqual(len(group_repeats(events)), 3)

    def test_a_named_kind_gathers_messages_worded_differently(self):
        events = [self.event("ACPI Error: method A failed", 1700000000), self.event("ACPI Error: handler B returned", 1700000005), self.event("something else", 1700000009)]
        groups = group_repeats(events, lambda item: "firmware" if "ACPI" in item.message else None)
        self.assertEqual([entry[1] for entry in groups], [1, 2])


class JournalTests(unittest.TestCase):
    def test_parses_timestamp_severity_source_and_sanitizes_untrusted_message(self):
        event = parse_event(record(), "System journal")
        self.assertIsNotNone(event)
        assert event is not None
        self.assertEqual((event.severity_label, event.source, event.unit, event.process_id), ("Error", "System journal", "anydesk.service", "42"))
        self.assertNotIn("\x00", event.message)
        self.assertIsNotNone(event.timestamp)

    def test_severity_service_and_search_filters_only_apply_to_retrieved_events(self):
        error = parse_event(record("Failed to start", "3", "anydesk.service"), "System journal")
        warning = parse_event(record("Slow response", "4", "other.service"), "User journal")
        assert error is not None and warning is not None
        self.assertTrue(matches_event(error, "Errors and critical", "anydesk.service", "failed"))
        self.assertFalse(matches_event(warning, "Errors and critical", "", ""))
        self.assertTrue(matches_event(warning, "Warnings", "other", "slow"))
        self.assertFalse(matches_event(error, "Informational", "", ""))

    def test_bounded_system_and_user_queries_parse_partial_records_and_use_filters(self):
        calls = []
        def runner(args, _cancelled):
            calls.append(args)
            output = json.dumps(record("User warning", "4" if "--user" in args else "3")) + "\nnot-json\n"
            return subprocess.CompletedProcess(args, 0, output, "")
        scan = JournalCollector(runner).scan("Last 24 hours", "Errors and critical", "Both", "anydesk.service", 100)
        self.assertEqual([source.name for source in scan.sources], ["System journal", "User journal"])
        self.assertEqual([source.state for source in scan.sources], ["partial", "partial"])
        self.assertEqual(len(scan.events), 2)
        self.assertIn("--lines=50", calls[0])
        self.assertIn("--since=24 hours ago", calls[0])
        self.assertIn("--priority=0..3", calls[0])
        self.assertIn("--unit=anydesk.service", calls[0])
        self.assertIn("--user", calls[1])
        self.assertIn("--user-unit=anydesk.service", calls[1])

    def test_empty_permission_missing_timeout_and_cancellation_are_distinguished(self):
        empty = JournalCollector(lambda args, cancelled: subprocess.CompletedProcess(args, 0, "", "")).scan("Current boot", "All available severities", "System journal", "", 100)
        self.assertEqual(empty.sources[0].state, "empty")
        permission = JournalCollector(lambda args, cancelled: subprocess.CompletedProcess(args, 1, "", "Permission denied")).scan("Current boot", "All available severities", "System journal", "", 100)
        self.assertEqual(permission.sources[0].state, "permission_error")
        missing = JournalCollector(lambda args, cancelled: (_ for _ in ()).throw(FileNotFoundError())).scan("Current boot", "All available severities", "System journal", "", 100)
        self.assertEqual(missing.sources[0].state, "unavailable")
        timeout = JournalCollector(lambda args, cancelled: (_ for _ in ()).throw(subprocess.TimeoutExpired(args, 12))).scan("Current boot", "All available severities", "System journal", "", 100)
        self.assertEqual(timeout.sources[0].state, "failed")
        cancelled = threading.Event(); cancelled.set()
        scan = JournalCollector(lambda args, cancelled: subprocess.CompletedProcess(args, 0, "", "")).scan("Current boot", "All available severities", "System journal", "", 100, cancelled)
        self.assertEqual(scan.sources[0].state, "cancelled")

    def test_invalid_service_is_never_passed_as_a_command_option(self):
        scan = JournalCollector().scan("Current boot", "All available severities", "System journal", "--vacuum-time=1", 100)
        self.assertEqual(scan.sources[0].state, "failed")

    def test_sanitize_text_bounds_details_and_replaces_control_characters(self):
        self.assertEqual(sanitize_text("a\x01b", 10), "a�b")
        self.assertEqual(sanitize_text("abcdef", 3), "abc…")

    def test_details_selection_is_invalidated_by_new_or_filtered_results(self):
        source = (ROOT / "my_fedora_center/diagnostics_view.py").read_text(encoding="utf-8")
        self.assertIn("self._expanded = None", source)
        self.assertIn("if not expanded_event_is_visible(self._expanded, events):", source)

    def test_inline_details_disclosure_uses_exact_event_identity_and_accessible_state(self):
        source = (ROOT / "my_fedora_center/diagnostics_view.py").read_text(encoding="utf-8")
        self.assertIn("event is self._expanded", source)
        self.assertIn("def _toggle_details", source)
        self.assertIn("card.append(self._event_details(event))", source)
        self.assertIn("Gtk.AccessibleProperty.LABEL", source)
        self.assertIn("Gtk.AccessibleState.EXPANDED", source)
        self.assertIn("button.set_focusable(True)", source)

    def test_inline_disclosure_toggles_only_the_clicked_event_and_clears_when_filtered_out(self):
        first = parse_event(record("First"), "System journal")
        second = parse_event(record("Second"), "System journal")
        assert first is not None and second is not None
        expanded = toggled_event(None, first)
        self.assertIs(expanded, first)
        self.assertTrue(expanded_event_is_visible(expanded, [first, second]))
        self.assertIs(toggled_event(expanded, first), None)
        self.assertIs(toggled_event(expanded, second), second)
        self.assertFalse(expanded_event_is_visible(expanded, [second]))
