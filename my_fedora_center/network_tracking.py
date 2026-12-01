"""Consent-gated local tracking controls (start/stop the user service).

Mixin for NetworkView; methods moved verbatim from network_view.py."""
from __future__ import annotations

from datetime import datetime
import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk
from my_fedora_center.network_usage import format_usage_bytes


class NetworkTrackingMixin:
    def _usage_network_changed(self, _selector: Gtk.DropDown, _property: object) -> None:
        if self._usage_rendering:
            return
        selected = self.usage_selector.get_selected()
        if selected < len(self._usage_keys):
            self._usage_selected = self._usage_keys[selected]
            self._preview_signature = None
            self._history_signature = None
            if self._snapshot:
                self._render_usage(self._snapshot)

    def _update_tracking_controls(self) -> None:
        tracking = self._usage_state == "tracking"
        starting = self._usage_state == "starting"
        self.enable_usage_button.set_visible(not tracking)
        self.stop_usage_button.set_visible(tracking)
        start_label = (
            "Starting Tracking…" if starting or (self._usage_changing and not tracking)
            else "Start Tracking"
        )
        stop_label = (
            "Stopping Tracking…" if self._usage_changing and tracking
            else "Stop Tracking"
        )
        self.enable_usage_button.set_label(start_label)
        self.stop_usage_button.set_label(stop_label)
        self.enable_usage_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [start_label]
        )
        self.stop_usage_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [stop_label]
        )
        self.enable_usage_button.set_sensitive(not starting and not self._usage_changing)
        self.stop_usage_button.set_sensitive(tracking and not self._usage_changing)

    def _enable_usage_tracking(self, *_: object) -> None:
        if self._usage_changing:
            return
        self._usage_changing = True
        self._usage_state = "starting"
        self.tracker_status.set_label("Starting to count data…")
        self._update_tracking_controls()
        threading.Thread(
            target=self._change_usage_tracking, args=(True,), daemon=True
        ).start()

    def _stop_usage_tracking(self, *_: object) -> None:
        if self._usage_changing:
            return
        self._usage_changing = True
        self.tracker_status.set_label("Stopping the count…")
        self._update_tracking_controls()
        threading.Thread(
            target=self._change_usage_tracking, args=(False,), daemon=True
        ).start()

    def _change_usage_tracking(self, enable: bool) -> None:
        try: success = self._usage_manager.enable() if enable else self._usage_manager.stop()
        except Exception: success = False  # for example the unit file could not be written: say so instead of "Starting…" for ever
        GLib.idle_add(self._usage_changed, enable, success)

    def _read_usage_state(self) -> None:
        GLib.idle_add(self._usage_state_present, self._usage_manager.state())

    def _usage_state_present(self, state: str) -> bool:
        self._usage_state_busy = False
        self._usage_state = state
        self._usage_state_checked = datetime.now()
        if self._snapshot:
            self._render_usage(self._snapshot)
        return GLib.SOURCE_REMOVE

    def _usage_changed(self, enable: bool, success: bool) -> bool:
        self._usage_changing = False
        self._usage_state = (
            "tracking" if success and enable else ("off" if success else "unavailable")
        )
        self._usage_state_checked = datetime.now()
        if self._snapshot:
            self._render_usage(self._snapshot)
        return GLib.SOURCE_REMOVE
