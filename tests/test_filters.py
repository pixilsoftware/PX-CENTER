"""Filters: every option reaches what it names, and changing a filter never leaves a stale or misleading list."""
from datetime import datetime
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk


def service(name, active, sub):
    from my_fedora_center.services import Service
    return Service(name, f"{name} description", active, sub, "loaded", "system")


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class FilterTests(unittest.TestCase):
    def setUp(self):
        Adw.init()

    def test_service_filters_match_the_summary_categories_one_to_one(self):
        from my_fedora_center.services import ServiceSource, service_state_counts
        from my_fedora_center.services_view import ServicesView
        services = (service("a", "active", "running"), service("b", "active", "exited"), service("c", "inactive", "dead"),
                    service("d", "failed", "failed"), service("e", "activating", "start"))
        view = ServicesView(); view._sources = (ServiceSource("System services", "ready", "", services),)
        counts = service_state_counts(services)
        reached = {}
        for index in range(view.filter.get_model().get_n_items()):
            view.filter.set_selected(index)
            reached[view.filter.get_model().get_string(index)] = sum(1 for item in services if view._matching(item))
        self.assertEqual(reached, {"All": 5, "Running now": counts["running"], "Completed (exited)": counts["completed"],
                                   "Inactive": counts["inactive"], "Failed": counts["failed"], "Other states": counts["other"]})
        self.assertEqual(sum(value for key, value in reached.items() if key != "All"), 5)  # every service is reachable

    def test_each_service_row_uses_its_states_colour_in_the_summary_bar(self):
        from my_fedora_center import services_view as module
        from my_fedora_center.services import ServiceSource, service_state_category
        services = (service("a", "active", "running"), service("b", "active", "exited"), service("c", "inactive", "dead"),
                    service("d", "failed", "failed"), service("e", "activating", "start"))
        used = []; real_stripe = module.state_stripe
        module.state_stripe = lambda role: (used.append(role), real_stripe(role))[1]
        try:
            view = module.ServicesView(); view._sources = (ServiceSource("System services", "ready", "", services),)
            view._render(); view._render_summary()
        finally:
            module.state_stripe = real_stripe
        expected = [module.STATE_ROLES[service_state_category(item)] for item in services]
        self.assertEqual(used, expected)
        self.assertEqual(len(set(expected)), 5)  # five states, five distinct colours
        bar_roles = {name: role for name, _value, role in view.state_bar.parts}
        self.assertEqual(bar_roles, {label: module.STATE_ROLES[category] for label, category in module.SERVICE_FILTERS[1:]})

    def _diagnostics(self, severity_filter="All available severities", events=()):
        from my_fedora_center.diagnostics import JournalScan, JournalSource
        from my_fedora_center.diagnostics_view import DiagnosticsView
        view = DiagnosticsView(); view._active = True
        view._scan = JournalScan(datetime(2026, 11, 15, 21, 0), (JournalSource("System journal", "ready", "", tuple(events)),), "Current boot", severity_filter, 100)
        return view

    def test_changing_severity_time_or_source_after_loading_reads_the_journal_again(self):
        view = self._diagnostics(); reloads = []
        view.load = lambda *_args: reloads.append(view._choice(view.severity))
        view.severity.set_selected(1); view.time_range.set_selected(1); view.source.set_selected(2)
        self.assertEqual(len(reloads), 3)
        self.assertEqual(reloads[0], "Errors and critical")

    def test_nothing_reloads_before_the_first_load(self):
        view = self._diagnostics(); view._scan = None; reloads = []
        view.load = lambda *_args: reloads.append(True)
        view.severity.set_selected(2)
        self.assertEqual(reloads, [])

    def test_typed_unit_filter_waits_for_enter_and_does_not_hide_the_loaded_sample(self):
        from my_fedora_center.diagnostics import JournalEvent
        events = [JournalEvent(datetime(2026, 11, 15, 21, 0), 6, "System journal", "hello", "app", unit, None, None, ()) for unit in ("a.service", "b.service")]
        view = self._diagnostics(events=events)
        view.service.set_text("a.service")
        self.assertIn("Press Enter", view.status.get_label())
        view._render()
        shown = sum(1 for child in self._children(view.rows))
        self.assertEqual(shown, 2)  # still the sample that was loaded (for all units)

    def test_an_all_severities_sample_without_errors_warns_that_errors_may_be_older(self):
        from my_fedora_center.diagnostics import JournalEvent
        events = [JournalEvent(datetime(2026, 11, 15, 21, 0), 6, "System journal", "info", "app", None, None, None, ()) for _ in range(100)]
        view = self._diagnostics(events=events)
        view._render()
        self.assertIn("older errors may not appear", view.summary_caption.get_label())

    def test_apps_sort_applies_immediately(self):
        from my_fedora_center.app_processes import AppGroup, ProcessReading
        from my_fedora_center.apps_view import AppsView
        def reading(pid, cpu, memory): return ProcessReading(pid, f"p{pid}", None, 1, cpu, memory, 0, None, None)
        view = AppsView()
        others = [reading(1, 50.0, 10), reading(2, 1.0, 900)]
        view._show(others, [], others)
        rows = [view.sorted.get_item(index).get_item().name for index in range(view.sorted.get_n_items())]
        self.assertEqual(rows[-2:], ["p1", "p2"])  # default: highest CPU first
        view.table.sort_by_column(view.columns["memory"], Gtk.SortType.DESCENDING)  # click the Memory header
        rows = [view.sorted.get_item(index).get_item().name for index in range(view.sorted.get_n_items())]
        self.assertEqual(rows[-2:], ["p2", "p1"])
        self.assertEqual(rows[0], "Apps (0)")  # sections keep their order whatever the column direction

    @staticmethod
    def _children(widget):
        child = widget.get_first_child()
        while child is not None:
            yield child; child = child.get_next_sibling()


if __name__ == "__main__":
    unittest.main()
