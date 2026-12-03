"""Read-only Network & Connectivity page with a full-width usage dashboard."""
from __future__ import annotations

from dataclasses import replace
from collections import deque
from datetime import datetime
import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango
from px_center.charts import TimeSeriesChart
from px_center.design_system import CardRow, LoadingBody, collapse_when_hidden, PAGE_SIDE_MARGIN, make_page_container, make_control_flow, make_page_header
from px_center.monitoring import RepeatingTimer
from px_center.network import InterfaceRate, NetworkCollector, describe_connection, NetworkInterface, NetworkSnapshot, TrafficSampler, format_rate
from px_center.network_usage import NetworkUsage, UsageAmounts, UsageServiceManager, UsageStore, WiFiIdentity, active_identity
from px_center.network_view_helpers import format_bytes, session_duration_text, tracking_note  # re-exported for existing imports
from px_center.network_widgets import NetworkWidgetsMixin
from px_center.network_budget import NetworkBudgetMixin
from px_center.network_tracking import NetworkTrackingMixin
from px_center.network_history import NetworkHistoryMixin
from px_center.network_details import NetworkDetailsMixin
from px_center.network_tools_view import NetworkToolsMixin


class NetworkView(NetworkWidgetsMixin, NetworkBudgetMixin, NetworkTrackingMixin, NetworkHistoryMixin, NetworkDetailsMixin, NetworkToolsMixin, Gtk.ScrolledWindow):
    """Full-width network dashboard with separate history and details views."""

    def __init__(self) -> None:
        super().__init__(vexpand=True)
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.add_css_class("network-page")

        self._collector = NetworkCollector()
        self._sampler = TrafficSampler()
        self._monitor = RepeatingTimer(GLib.timeout_add_seconds, GLib.source_remove)
        self._snapshot: NetworkSnapshot | None = None
        self._rates: tuple[InterfaceRate, ...] = ()
        self._active = False
        self._busy = False
        self._traffic_busy = False
        self._cancel = threading.Event()

        self._usage_store, self._usage_store_problem = UsageStore.open_or_empty()  # never stops the app from opening
        if self._usage_store_problem:
            GLib.idle_add(lambda: (self.status.set_label(f"The usage history could not be opened, so it is not shown: {self._usage_store_problem}"), GLib.SOURCE_REMOVE)[1])
        self._usage_manager = UsageServiceManager()
        self._usage_keys: list[str] = []
        self._usage_labels: tuple[str, ...] = ()
        self._usage_selected: str | None = None
        self._usage_state = "off"
        self._usage_state_checked = datetime.min
        self._usage_changing = False
        self._usage_state_busy = False
        self._usage_rendering = False
        self._budget_rendering = False
        self._budget_loaded_for: str | None = None
        self._selected_identity: WiFiIdentity | None = None
        self._selected_usage: NetworkUsage | None = None
        self._preview_signature: tuple | None = None
        self._history_signature: tuple | None = None

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, hexpand=True)
        content.set_margin_top(28)
        content.set_margin_bottom(32)
        content.set_margin_start(PAGE_SIDE_MARGIN)
        content.set_margin_end(PAGE_SIDE_MARGIN)
        page_clamp = make_page_container()
        page_clamp.set_child(content)
        self.set_child(page_clamp)

        content.append(self._build_header())

        self.views = Gtk.Stack(vexpand=True, transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.views.connect("notify::visible-child-name", self._section_changed)
        switcher = Gtk.StackSwitcher(stack=self.views)
        switcher.set_halign(Gtk.Align.START)
        switcher.add_css_class("network-view-switcher")
        switcher.update_property(
            [Gtk.AccessibleProperty.LABEL],
            ["Network workspace sections"],
        )
        content.append(switcher)

        self.overview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, hexpand=True)
        self.history = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, hexpand=True)
        self.details_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, hexpand=True)
        self.views.add_titled(self.overview, "overview", "Overview")
        from px_center.speed_view import SpeedTestView
        self.speed = SpeedTestView(); self.views.add_titled(self.speed, "speed", "Speed Test")   # how good the internet is, on request
        self.views.add_titled(self.history, "history", "Usage History")
        self.views.add_titled(self.details_view, "details", "Connection Details")
        self.tools_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, hexpand=True)
        self.views.add_titled(self.tools_view, "tools", "Check Connection")
        content.append(self.views)
        tab = switcher.get_first_child()   # in a narrow window the tab names shorten rather than push the page wider than the window
        while tab is not None:
            name = tab.get_child()
            if isinstance(name, Gtk.Label): name.set_ellipsize(Pango.EllipsizeMode.END); tab.set_tooltip_text(name.get_label())
            tab = tab.get_next_sibling()

        self._build_overview()
        self._build_history()
        self._build_details()
        self._build_tools()
        self.loading = LoadingBody(content, content.get_first_child(), (4, 5, 3))   # grey cards hold the page's place until its first figures arrive

    def _build_header(self) -> Gtk.Widget:
        # The same top as every other page: name, what the page is for, then one quiet line on how fresh the figures are.
        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        header.append(make_page_header("Network", "How much data each network has used, by Wi-Fi or by cable, and how this computer is connected. The counts stay on this computer."))
        self.status = Gtk.Label(label="Reading the network…", xalign=0, wrap=True); self.status.add_css_class("page-status"); header.append(self.status)
        self.refresh_button = self._labeled_button("Refresh", "view-refresh-symbolic")
        self.refresh_button.set_tooltip_text("Refresh local connection information")
        self.refresh_button.update_property([Gtk.AccessibleProperty.LABEL], ["Refresh local network information"])
        self.refresh_button.connect("clicked", self.refresh)
        self.header_action = self.refresh_button
        return header

    def _build_overview(self) -> None:
        connected, connected_body = self._card_shell(
            "Connected Wi-Fi", "network-wireless-symbolic"
        )
        connected.add_css_class("network-connected-card")
        self.connected_icon = connected.get_first_child().get_first_child()   # the title changes with the kind of connection
        self.connected_heading = self.connected_icon.get_next_sibling()
        connected_overview = Adw.WrapBox()
        connected_overview.set_child_spacing(12)
        connected_overview.set_line_spacing(10)
        connected_overview.set_justify(Adw.JustifyMode.FILL)
        connected_overview.set_justify_last_line(True)
        connected_overview.set_wrap_policy(Adw.WrapPolicy.NATURAL)
        connected_overview.set_natural_line_length(620)

        identity_group = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=5, hexpand=True
        )
        identity_group.set_valign(Gtk.Align.START)
        self.connected_name = self._label("Not connected")
        self.connected_name.add_css_class("network-card-value")
        self.connected_state = self._label("Connection state unavailable", True)
        self.connected_interface = self._label("Interface unavailable", True)
        self.connected_signal = Gtk.ProgressBar(show_text=True)
        self.connected_signal.add_css_class("network-progress")
        self.connected_signal.set_visible(False)
        identity_group.append(self.connected_name)
        identity_group.append(self.connected_state)
        identity_group.append(self.connected_signal)
        identity_group.append(self.connected_interface)
        connected_overview.append(identity_group)

        tracking_group = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True
        )
        tracking_group.set_valign(Gtk.Align.START)
        profile_label = self._label("Network shown", True)
        profile_label.add_css_class("network-rate-label")
        tracking_group.append(profile_label)
        self.usage_selector = Gtk.DropDown.new_from_strings(["No tracked networks yet"])
        self.usage_selector.set_hexpand(True)
        self.usage_selector.set_tooltip_text("Choose a network whose data has been counted")
        self.usage_selector.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Tracked network"]
        )
        self.usage_selector.connect("notify::selected", self._usage_network_changed)
        tracking_group.append(self.usage_selector)

        # One of the two buttons shows at a time; it takes the chooser's full width so the two line up.
        tracker_controls = Gtk.Box(spacing=8, homogeneous=True)
        self.enable_usage_button = Gtk.Button(label="Start Tracking")
        self.enable_usage_button.add_css_class("suggested-action")
        self.enable_usage_button.set_tooltip_text("Start counting the data this computer uses on each network, Wi-Fi or cable. The count stays on this computer.")
        self.enable_usage_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Start local usage tracking"]
        )
        self.enable_usage_button.connect("clicked", self._enable_usage_tracking)
        self.enable_usage_button.set_hexpand(True); tracker_controls.append(self.enable_usage_button)
        self.stop_usage_button = Gtk.Button(label="Stop Tracking")
        self.stop_usage_button.set_tooltip_text("Stop counting data on this computer")
        self.stop_usage_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Stop local usage tracking"]
        )
        self.stop_usage_button.connect("clicked", self._stop_usage_tracking)
        self.stop_usage_button.set_hexpand(True); tracker_controls.append(self.stop_usage_button)
        tracking_group.append(tracker_controls)
        self.tracker_status = self._label("Tracking state unavailable.", True)
        self.tracker_status.add_css_class("network-card-note")
        tracking_group.append(self.tracker_status)
        connected_overview.append(tracking_group)
        connected_body.append(connected_overview)

        live_inline = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        live_inline.add_css_class("network-live-inline")
        live_heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        live_icon = Gtk.Image.new_from_icon_name("network-transmit-receive-symbolic")
        live_icon.set_pixel_size(16)
        live_icon.add_css_class("network-usage-icon"); live_icon.set_valign(Gtk.Align.CENTER)
        live_heading.append(live_icon)
        live_copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        live_title = self._label("Live activity")
        live_title.add_css_class("network-card-title")
        live_copy.append(live_title)
        self.live_sample = self._label("Local rates", True)
        self.live_sample.add_css_class("network-card-note")
        self.live_sample.set_tooltip_text(
            "Local byte rates sampled only while this page is open"
        )
        live_copy.append(self.live_sample)
        live_heading.append(live_copy)
        rates = Gtk.Grid(column_homogeneous=True, column_spacing=10)
        receive_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        receive_label = self._label("Download", True)
        receive_label.add_css_class("network-rate-label")
        receive_box.append(receive_label)
        self.live_receive_value = self._label("Unavailable")
        self.live_receive_value.add_css_class("network-rate-value")
        receive_box.append(self.live_receive_value)
        send_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        send_label = self._label("Upload", True)
        send_label.add_css_class("network-rate-label")
        send_box.append(send_label)
        self.live_send_value = self._label("Unavailable")
        self.live_send_value.add_css_class("network-rate-value")
        send_box.append(self.live_send_value)
        rates.attach(live_heading, 0, 0, 1, 1)
        rates.attach(receive_box, 1, 0, 1, 1)
        rates.attach(send_box, 2, 0, 1, 1)
        live_inline.append(rates)
        self.live_chart = TimeSeriesChart(maximum=None, formatter=format_rate, height=150); self.live_chart.max_gap = 10
        self.live_chart.set_margin_top(8); live_inline.append(self.live_chart)
        connected_body.append(live_inline)

        budget_card, budget_body = self._card_shell(
            "Billing-cycle budget",
            "power-profile-performance-symbolic",
            css_class="network-budget-hero",
        )
        budget_kicker = self._label("Recorded this cycle")
        budget_kicker.add_css_class("network-budget-kicker")
        budget_body.append(budget_kicker)
        budget_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.budget_value = self._label("No allowance configured")
        self.budget_value.set_hexpand(True)
        self.budget_value.add_css_class("network-card-value")
        budget_header.append(self.budget_value)
        self.edit_budget_button = self._labeled_button(
            "Edit Budget", "document-edit-symbolic"
        )
        self.edit_budget_button.set_tooltip_text("Edit local usage budget settings")
        self.edit_budget_button.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Edit usage budget"]
        )
        self.edit_budget_button.connect("clicked", self._show_budget_editor)
        budget_header.append(self.edit_budget_button)
        budget_body.append(budget_header)
        self.budget_progress = Gtk.ProgressBar(show_text=True)
        self.budget_progress.add_css_class("network-progress")
        self.budget_progress.set_visible(False)
        budget_body.append(self.budget_progress)
        budget_stats = Gtk.Grid(column_homogeneous=True, column_spacing=10)
        allowance_stat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        allowance_label = self._label("Configured allowance", True)
        allowance_label.add_css_class("network-budget-stat-label")
        allowance_stat.append(allowance_label)
        self.budget_allowance_value = self._label("Not configured")
        self.budget_allowance_value.add_css_class("network-budget-stat-value")
        allowance_stat.append(self.budget_allowance_value)
        remaining_stat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        remaining_label = self._label("Estimated remaining", True)
        remaining_label.add_css_class("network-budget-stat-label")
        remaining_stat.append(remaining_label)
        self.budget_remaining_value = self._label("Unavailable")
        self.budget_remaining_value.add_css_class("network-budget-stat-value")
        remaining_stat.append(self.budget_remaining_value)
        budget_stats.attach(allowance_stat, 0, 0, 1, 1)
        budget_stats.attach(remaining_stat, 1, 0, 1, 1)
        budget_body.append(budget_stats)
        self.budget_period = self._label("Billing-cycle dates unavailable", True)
        self.budget_period.add_css_class("network-card-note")
        budget_body.append(self.budget_period)
        budget_disclaimer = self._label(
            "Local recorded estimate only; remaining data is not a guaranteed carrier balance.",
            True,
        )
        budget_disclaimer.add_css_class("network-budget-disclaimer")
        budget_body.append(budget_disclaimer)

        self.budget_revealer = Gtk.Revealer(
            transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN
        )
        self.budget_revealer.set_child(self._build_budget_editor())

        usage_summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, hexpand=True)
        usage_summary.set_valign(Gtk.Align.START)
        usage_summary.add_css_class("network-usage-summary")
        usage_heading = self._label("Recorded usage")
        usage_heading.add_css_class("network-card-title")
        usage_summary.append(usage_heading)
        self.usage_layout = CardRow(4, least_width=190, spacing=10)   # four across, or two and two; never three and one
        current_cell, self.current_metric = self._usage_cell(
            "Current session", "media-playback-start-symbolic"
        )
        today_cell, self.today_metric = self._usage_cell(
            "Today", "x-office-calendar-symbolic"
        )
        month_cell, self.month_metric = self._usage_cell(
            "This month", "x-office-calendar-symbolic"
        )
        all_cell, self.all_metric = self._usage_cell(
            "All recorded", "drive-harddisk-symbolic"
        )
        for child in (current_cell, today_cell, month_cell, all_cell):
            self.usage_layout.append(child)
        usage_summary.append(self.usage_layout)

        sessions_panel, sessions_body = self._card_shell(
            "Recent sessions", "view-list-symbolic", css_class="network-wide-panel"
        )
        sessions_action = self._labeled_button("View All Sessions", "go-next-symbolic")
        sessions_action.set_halign(Gtk.Align.END)
        sessions_action.set_tooltip_text("Open complete usage history")
        sessions_action.connect("clicked", lambda *_: self.views.set_visible_child_name("history"))
        sessions_body.append(sessions_action)
        self.session_preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sessions_body.append(self.session_preview)
        summary_panel, summary_body = self._card_shell(
            "Connection summary",
            "preferences-system-network-symbolic",
            css_class="network-wide-panel",
        )
        details_action = self._labeled_button("Connection Details", "go-next-symbolic")
        details_action.set_halign(Gtk.Align.END)
        details_action.set_tooltip_text("Open complete connection details")
        details_action.connect("clicked", lambda *_: self.views.set_visible_child_name("details"))
        summary_body.append(details_action)
        self.summary_primary = self._label("No active adapter identified")
        self.summary_primary.add_css_class("network-panel-value")
        self.summary_facts = self._label("Gateway and DNS information unavailable.", True)
        self.summary_interfaces = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        summary_body.append(self.summary_primary)
        summary_body.append(self.summary_facts)
        summary_body.append(self.summary_interfaces)
        primary = CardRow(2, least_width=520)   # the connection card holds a chooser, a chart and three figures: under 520 each it is cramped, so they stack   # side by side, equal in height; one under the other in a narrow window
        primary.append(budget_card)
        primary.append(connected)
        self.overview.append(primary)
        self.overview.append(collapse_when_hidden(self.budget_revealer))
        self.overview.append(usage_summary)

        lower = CardRow(2, least_width=420)   # side by side, equal in height; one under the other in a narrow window
        lower.append(sessions_panel)
        lower.append(summary_panel)
        self.overview.append(lower)

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            self._sampler = TrafficSampler()  # no average over the time the page was hidden
            self.refresh(quiet=self._snapshot is not None)  # the connection may have changed while the page was hidden
            self._traffic_ticks = 0
            self._monitor.start(3, self._refresh_traffic)
        else:
            self._monitor.stop()
            self._cancel.set()

    def shutdown(self) -> None:
        self.set_active(False)
        self._usage_store.close()

    def refresh(self, *_: object, quiet: bool = False) -> None:
        if self._busy:
            return
        self._busy = True
        self._cancel = threading.Event()
        if not quiet:  # the periodic refresh updates in place without announcing itself
            self.refresh_button.set_sensitive(False)
            self.status.set_label("Reading local connection information…")
        threading.Thread(target=self._collect, args=(self._cancel,), daemon=True).start()

    def _collect(self, cancelled: threading.Event) -> None:
        try:
            snapshot = self._collector.collect()
            if cancelled.is_set():
                GLib.idle_add(self._finish_cancelled, cancelled)
            else:
                GLib.idle_add(self._present, snapshot, None)
        except OSError as error:
            if cancelled.is_set():
                GLib.idle_add(self._finish_cancelled, cancelled)
            else:
                GLib.idle_add(self._present, None, str(error))

    def _finish_cancelled(self, cancelled: threading.Event) -> bool:
        if self._cancel is cancelled:
            self._busy = False
            self.refresh_button.set_sensitive(True)
        return GLib.SOURCE_REMOVE

    def _present(self, snapshot: NetworkSnapshot | None, error: str | None) -> bool:
        self._busy = False; self.loading.done()
        self.refresh_button.set_sensitive(True)
        if error:
            self.status.set_label(f"Local network information is unavailable: {error}")
        elif snapshot:
            self._snapshot = snapshot
            # The sampler keeps its last counters across the 30-second full refresh, so rates never blank out;
            # it is reset only when the page is shown again (see set_active).
            self._render(snapshot, self._sampler.sample(snapshot.interfaces))
            self.status.set_label(snapshot.message)
        return GLib.SOURCE_REMOVE

    def _refresh_traffic(self) -> None:
        if not self._active or self._busy or self._traffic_busy or self._snapshot is None:
            return
        self._traffic_ticks = getattr(self, "_traffic_ticks", 0) + 1
        if self._traffic_ticks % 10 == 0:  # every 30 seconds: Wi-Fi network, VPNs and interfaces too, not only the byte counters
            self.refresh(quiet=True); return
        self._traffic_busy = True
        threading.Thread(target=self._collect_traffic, daemon=True).start()

    def _collect_traffic(self) -> None:
        try:
            if self._snapshot is None:
                GLib.idle_add(self._traffic_finished)
                return
            counters = self._collector.counters(
                tuple(item.name for item in self._snapshot.interfaces)
            )
            interfaces = tuple(
                replace(
                    item,
                    rx_bytes=counters[item.name][0],
                    tx_bytes=counters[item.name][1],
                )
                for item in self._snapshot.interfaces
            )
            GLib.idle_add(self._present_traffic, interfaces)
        except OSError:
            GLib.idle_add(self._traffic_finished)

    def _traffic_finished(self) -> bool:
        self._traffic_busy = False
        return GLib.SOURCE_REMOVE

    def _present_traffic(self, interfaces: tuple[NetworkInterface, ...]) -> bool:
        self._traffic_busy = False
        if self._active and self._snapshot:
            self._snapshot = replace(
                self._snapshot,
                checked_at=datetime.now(),
                interfaces=interfaces,
            )
            self._render(self._snapshot, self._sampler.sample(interfaces))
            self.status.set_label(
                f"Updated {self._snapshot.checked_at.strftime('%H:%M:%S')}; refreshes while this page is open."
            )
        return GLib.SOURCE_REMOVE

    def _render(self, snapshot: NetworkSnapshot, rates: tuple[InterfaceRate, ...]) -> None:
        self._rates = rates
        self._render_usage(snapshot)
        if self.views.get_visible_child_name() == "details":
            self._render_details(snapshot, rates)

    @staticmethod
    def _primary_interface(snapshot: NetworkSnapshot) -> NetworkInterface | None:
        return next(
            (item for item in snapshot.interfaces if item.name == snapshot.default_interface),
            next((item for item in snapshot.interfaces if item.connected), None),
        )

    def _render_connected_card(
        self,
        snapshot: NetworkSnapshot,
        active: WiFiIdentity | None,
        primary: NetworkInterface | None,
    ) -> None:
        card = describe_connection(snapshot, active.interface if active else None, active.profile_name if active else None)
        self.connected_heading.set_label(card.heading)
        self.connected_icon.set_from_icon_name(card.icon)
        self.connected_name.set_label(card.name)
        self.connected_state.set_label(card.state)
        self.connected_interface.set_label(card.detail)
        self.connected_signal.set_visible(card.signal is not None)
        if card.signal is not None:
            self.connected_signal.set_fraction(max(0, min(100, card.signal)) / 100)
            self.connected_signal.set_text(f"Wi-Fi signal {card.signal}%")

    def _set_metric(
        self,
        labels: tuple[Gtk.Label, Gtk.Label, Gtk.Label],
        amounts: UsageAmounts | None,
        note: str,
    ) -> None:
        value, breakdown, state = labels
        if amounts is None:
            value.set_label("Unavailable")
            breakdown.set_label("Download unavailable · Upload unavailable")
            state.set_label(note)
            return
        value.set_label(format_bytes(amounts.total_bytes))
        breakdown.set_label(
            f"Download {format_bytes(amounts.download_bytes)} · "
            f"Upload {format_bytes(amounts.upload_bytes)}"
        )
        state.set_label(("Partly recorded · " if amounts.partial else "") + note)

    def _render_usage(self, snapshot: NetworkSnapshot) -> None:
        active = active_identity(snapshot)
        primary = self._primary_interface(snapshot)
        networks = list(self._usage_store.networks())
        self._usage_keys = [network.profile_id for network in networks]
        if active and active.profile_id in self._usage_keys and self._usage_selected is None:
            self._usage_selected = active.profile_id
        if self._usage_selected not in self._usage_keys:
            self._usage_selected = (
                active.profile_id
                if active and active.profile_id in self._usage_keys
                else (self._usage_keys[0] if self._usage_keys else None)
            )

        labels = tuple(
            network.label for network in networks
        ) or ("No tracked networks yet",)
        selected_index = (
            self._usage_keys.index(self._usage_selected)
            if self._usage_selected in self._usage_keys
            else 0
        )
        self._usage_rendering = True
        if labels != self._usage_labels:
            self._usage_labels = labels
            self.usage_selector.set_model(Gtk.StringList.new(labels))
        self.usage_selector.set_selected(selected_index)
        self._usage_rendering = False

        now = datetime.now()
        if (
            (now - self._usage_state_checked).total_seconds() > 15
            and not self._usage_changing
            and not self._usage_state_busy
        ):
            self._usage_state_busy = True
            threading.Thread(target=self._read_usage_state, daemon=True).start()

        self._update_tracking_controls()
        self._render_connected_card(snapshot, active, primary)
        self._render_summary(snapshot, primary)

        identity = next(
            (network for network in networks if network.profile_id == self._usage_selected),
            None,
        )
        self._selected_identity = identity
        self._selected_usage = None
        self.edit_budget_button.set_sensitive(identity is not None)
        self.budget_revealer.set_sensitive(identity is not None)

        rate = next(
            (sample for sample in self._rates if primary and sample.name == primary.name),
            None,
        )
        measuring = rate is not None and rate.rx_bytes_per_second is None and primary is not None and primary.connected
        receive = "Measuring…" if measuring else format_rate(rate.rx_bytes_per_second if rate else None)
        send = "Measuring…" if measuring else format_rate(rate.tx_bytes_per_second if rate else None)
        self.live_receive_value.set_label(receive)
        self.live_send_value.set_label(send)
        if rate is not None and rate.rx_bytes_per_second is not None:  # the last few minutes, one point per sample
            history = self.__dict__.setdefault("_speed_history", deque(maxlen=80))
            if not history or history[-1][0] != snapshot.checked_at: history.append((snapshot.checked_at, rate.rx_bytes_per_second, rate.tx_bytes_per_second or 0.0))
            self.live_chart.set_series([("Download", "series1", [(at, down) for at, down, _up in history]), ("Upload", "series2", [(at, up) for at, _down, up in history])])
        self.live_sample.set_label(
            f"Local rates · {snapshot.checked_at.strftime('%H:%M:%S')}"
        )

        if identity is None:
            self._budget_loaded_for = None
            self.tracker_status.set_label(
                "Connect to a network, then choose Start Tracking."
            )
            self._set_metric(self.current_metric, None, "No tracked session.")
            self._set_metric(self.today_metric, None, "No tracked daily record.")
            self._set_metric(self.month_metric, None, "No tracked monthly record.")
            self._set_metric(self.all_metric, None, "No accumulated local record.")
            self.budget_value.set_label("No profile selected")
            self.budget_allowance_value.set_label("Unavailable")
            self.budget_remaining_value.set_label("Unavailable")
            self.budget_period.set_label(
                "Choose a tracked network to review its billing-cycle estimate."
            )
            self.budget_progress.set_visible(False)
            self._render_preview(())
            if self.views.get_visible_child_name() == "history":
                self._render_history(None, None)
            return

        usage = self._usage_store.usage(identity, now)
        settings = self._usage_store.budget_settings(identity.profile_id)
        billing = self._usage_store.billing_usage(identity.profile_id, now, settings)
        self._selected_usage = usage
        if self._budget_loaded_for != identity.profile_id:
            self._load_budget_controls(settings)
            self._budget_loaded_for = identity.profile_id

        state = (
            "Tracking"
            if self._usage_state == "tracking"
            else ("Unavailable" if self._usage_state == "unavailable" else "Off")
        )
        current = usage.current.amounts if usage.current else UsageAmounts(0, 0)
        current_note = "No active tracked session."
        if usage.current:
            current_note = f"Started {usage.current.started_at.strftime('%H:%M')} · Ongoing"
        if usage.current and usage.current.amounts.partial:
            state = "Partial"
        elif not usage.current and self._usage_state == "tracking":
            state = "Paused"
        self.tracker_status.set_label(tracking_note(state, identity, active))

        self._render_billing(billing)
        self._set_metric(self.current_metric, current, current_note)
        self._set_metric(self.today_metric, usage.today, "Local calendar day")
        self._set_metric(self.month_metric, usage.month, "Local calendar month")
        self._set_metric(self.all_metric, usage.all_time, "Since local tracking began")
        self._render_preview(usage.recent_sessions)
        if self.views.get_visible_child_name() == "history":
            self._render_history(identity, usage)

    def _section_changed(self, *_: object) -> None:
        if self._snapshot is None:
            return
        section = self.views.get_visible_child_name()
        if section == "details":
            self._render_details(self._snapshot, self._rates)
        elif section == "history":
            self._render_history(self._selected_identity, self._selected_usage)

