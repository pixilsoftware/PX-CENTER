"""Billing-cycle allowance: editor, validation, saving, and the budget card.

Mixin for NetworkView; methods moved verbatim from network_view.py."""
from __future__ import annotations

from datetime import datetime
import sqlite3

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk
from my_fedora_center.design_system import make_control_flow
from my_fedora_center.network_usage import BudgetSettings, BudgetUsage, bytes_from_unit, format_usage_bytes
from my_fedora_center.network_view_helpers import format_bytes


class NetworkBudgetMixin:
    def _build_budget_editor(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.add_css_class("network-budget-editor")
        title = self._label("Usage budget settings")
        title.add_css_class("section-heading")
        box.append(title)
        box.append(
            self._label(
                "Optional local reminders only. They do not change the connection or confirm carrier billing.",
                True,
            )
        )

        allowance_groups = Adw.WrapBox()
        allowance_groups.set_child_spacing(12)
        allowance_groups.set_line_spacing(12)
        allowance_groups.set_justify(Adw.JustifyMode.FILL)
        allowance_groups.set_justify_last_line(True)
        allowance_groups.set_wrap_policy(Adw.WrapPolicy.NATURAL)
        allowance_groups.set_natural_line_length(760)

        daily_group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        daily_group.add_css_class("network-budget-group")
        self.daily_enabled = Gtk.CheckButton(label="Daily allowance")
        self.daily_enabled.connect("toggled", self._budget_enabled_changed)
        daily_group.append(self.daily_enabled)
        daily_fields = make_control_flow(max_children=2)
        self.daily_value = Gtk.SpinButton.new_with_range(0, 100000, 0.1)
        self.daily_value.set_digits(1)
        self.daily_value.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Daily allowance amount"]
        )
        daily_fields.append(self.daily_value)
        self.daily_unit = Gtk.DropDown.new_from_strings(["MB", "GB"])
        self.daily_unit.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Daily allowance unit"]
        )
        daily_fields.append(self.daily_unit)
        daily_group.append(daily_fields)
        allowance_groups.append(daily_group)

        billing_group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        billing_group.add_css_class("network-budget-group")
        self.billing_enabled = Gtk.CheckButton(label="Billing-cycle allowance")
        self.billing_enabled.connect("toggled", self._budget_enabled_changed)
        billing_group.append(self.billing_enabled)
        billing_fields = make_control_flow(max_children=2)
        self.billing_value = Gtk.SpinButton.new_with_range(0, 100000, 0.1)
        self.billing_value.set_digits(1)
        self.billing_value.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Billing-cycle allowance amount"]
        )
        billing_fields.append(self.billing_value)
        self.billing_unit = Gtk.DropDown.new_from_strings(["MB", "GB"])
        self.billing_unit.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Billing-cycle allowance unit"]
        )
        billing_fields.append(self.billing_unit)
        billing_group.append(billing_fields)
        cycle_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        cycle_label = Gtk.Label(label="Cycle starts on day", xalign=0)
        self.billing_day = Gtk.SpinButton.new_with_range(1, 31, 1)
        self.billing_day.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Billing cycle start day"]
        )
        cycle_label.set_mnemonic_widget(self.billing_day)
        cycle_row.append(cycle_label)
        cycle_row.append(self.billing_day)
        billing_group.append(cycle_row)
        allowance_groups.append(billing_group)
        box.append(allowance_groups)

        threshold_group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        threshold_group.add_css_class("network-budget-group")
        threshold_label = Gtk.Label(label="Local alert thresholds", xalign=0)
        threshold_label.add_css_class("metric-label")
        threshold_group.append(threshold_label)
        thresholds = make_control_flow(max_children=3)
        self.thresholds = {
            value: Gtk.CheckButton(label=f"{value}%") for value in (50, 80, 100)
        }
        for button in self.thresholds.values():
            thresholds.append(button)
        threshold_group.append(thresholds)
        box.append(threshold_group)

        actions = Gtk.Box(spacing=10)
        actions.set_halign(Gtk.Align.END)
        self.save_budget = Gtk.Button(label="Save Settings")
        self.save_budget.add_css_class("suggested-action")
        self.save_budget.set_tooltip_text("Save usage budget settings")
        self.save_budget.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Save Settings"]
        )
        self.save_budget.connect("clicked", self._save_budget)
        actions.append(self.save_budget)
        cancel = Gtk.Button(label="Cancel")
        cancel.set_tooltip_text("Discard unsaved budget changes and close")
        cancel.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Cancel budget changes"]
        )
        cancel.connect("clicked", self._cancel_budget_editor)
        actions.append(cancel)
        box.append(actions)
        self.budget_feedback = self._label("", True)
        self.budget_feedback.set_visible(False)
        box.append(self.budget_feedback)
        return box

    def _render_billing(self, budget: BudgetUsage) -> None:
        cycle = (
            f"{budget.period_start.strftime('%B %-d')} – "
            f"{budget.period_end.strftime('%B %-d')}"
        )
        self.budget_period.set_label(
            cycle
            + (
                " · Some periods were not recorded."
                if budget.used.partial
                else ""
            )
        )
        if budget.limit_bytes is None:
            self.budget_value.set_label(format_bytes(budget.used.total_bytes))
            self.budget_allowance_value.set_label("Not configured")
            self.budget_remaining_value.set_label("Not estimated")
            self.budget_progress.set_visible(False)
            return
        self.budget_value.set_label(format_bytes(budget.used.total_bytes))
        self.budget_allowance_value.set_label(format_bytes(budget.limit_bytes))
        self.budget_remaining_value.set_label(format_bytes(budget.remaining_bytes))
        percentage = budget.percentage
        self.budget_progress.set_visible(percentage is not None)
        if percentage is not None:
            self.budget_progress.set_fraction(min(1, percentage / 100))
            self.budget_progress.set_text(f"{percentage:.0f}% recorded")

    def _show_budget_editor(self, *_: object) -> None:
        if self._usage_selected is not None:
            self._load_budget_controls(
                self._usage_store.budget_settings(self._usage_selected)
            )
        self.budget_feedback.set_visible(False)
        self.budget_revealer.set_reveal_child(True)

    def _cancel_budget_editor(self, *_: object) -> None:
        if self._usage_selected is not None:
            self._load_budget_controls(
                self._usage_store.budget_settings(self._usage_selected)
            )
        self.budget_feedback.set_visible(False)
        self.budget_revealer.set_reveal_child(False)

    def _load_budget_controls(self, settings: BudgetSettings) -> None:
        if self._budget_rendering:
            return
        self._budget_rendering = True
        controls = (
            (self.daily_enabled, self.daily_value, self.daily_unit, settings.daily_limit_bytes),
            (self.billing_enabled, self.billing_value, self.billing_unit, settings.cycle_limit_bytes),
        )
        for enabled, value, unit, limit in controls:
            enabled.set_active(limit is not None)
            amount, position = (
                (limit / 1_000_000_000, 1)
                if limit is not None and limit >= 1_000_000_000
                else ((limit or 0) / 1_000_000, 0)
            )
            value.set_value(amount)
            unit.set_selected(position)
            value.set_sensitive(limit is not None)
            unit.set_sensitive(limit is not None)
        self.billing_day.set_value(settings.billing_start_day)
        self.billing_day.set_sensitive(settings.cycle_limit_bytes is not None)
        for threshold, button in self.thresholds.items():
            button.set_active(threshold in settings.thresholds)
        self._budget_rendering = False

    def _budget_enabled_changed(self, button: Gtk.CheckButton) -> None:
        if self._budget_rendering:
            return
        enabled = button.get_active()
        value, unit = (
            (self.daily_value, self.daily_unit)
            if button is self.daily_enabled
            else (self.billing_value, self.billing_unit)
        )
        value.set_sensitive(enabled)
        unit.set_sensitive(enabled)
        if button is self.billing_enabled:
            self.billing_day.set_sensitive(enabled)

    def _set_budget_feedback(self, message: str, kind: str) -> None:
        self.budget_feedback.set_label(message)
        self.budget_feedback.set_visible(True)
        self.budget_feedback.remove_css_class("live-indicator")
        self.budget_feedback.remove_css_class("unavailable")
        self.budget_feedback.add_css_class(
            "live-indicator" if kind == "success" else "unavailable"
        )

    @staticmethod
    def _budget_limit(value: Gtk.SpinButton, unit: Gtk.DropDown) -> int | None:
        selected = unit.get_selected()
        return (
            bytes_from_unit(value.get_value(), ("MB", "GB")[selected])
            if selected in (0, 1)
            else None
        )

    def _save_budget(self, *_: object) -> None:
        if self._usage_selected is None:
            self._set_budget_feedback(
                "Select a tracked network before saving settings.", "error"
            )
            return
        daily = (
            self._budget_limit(self.daily_value, self.daily_unit)
            if self.daily_enabled.get_active()
            else None
        )
        billing = (
            self._budget_limit(self.billing_value, self.billing_unit)
            if self.billing_enabled.get_active()
            else None
        )
        if (
            self.daily_enabled.get_active() and daily is None
        ) or (
            self.billing_enabled.get_active() and billing is None
        ):
            self._set_budget_feedback(
                "Enter a valid non-negative allowance and unit before saving.", "error"
            )
            return
        requested = BudgetSettings(
            daily,
            billing,
            int(self.billing_day.get_value()),
            tuple(
                value
                for value, button in self.thresholds.items()
                if button.get_active()
            ),
        )
        try:
            result = self._usage_store.save_budget_settings(
                self._usage_selected, requested
            )
        except (OSError, ValueError, sqlite3.Error) as error:
            self._set_budget_feedback(
                f"Could not save settings: {error}. Existing settings were kept.",
                "error",
            )
            return
        self._budget_loaded_for = None
        if self._snapshot:
            self._render_usage(self._snapshot)
        self._set_budget_feedback(
            "Settings saved successfully." if result.changed else "No changes to save.",
            "success",
        )
