"""Recorded usage: session rows, preview, summary and the Usage History view.

Mixin for NetworkView; methods moved verbatim from network_view.py."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk
from my_fedora_center.charts import ColumnChart
from my_fedora_center.dashboard_insights import daily_series, wifi_caption
from my_fedora_center.design_system import make_caption, make_insight_card, make_insight_meta
from my_fedora_center.network import NetworkInterface, NetworkSnapshot
from my_fedora_center.network_usage import NetworkUsage, UsageSession, WiFiIdentity, format_usage_bytes
from my_fedora_center.network_view_helpers import format_bytes, session_duration_text


HISTORY_DAYS = 30


class NetworkHistoryMixin:
    def _build_history(self) -> None:
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title = self._label("Usage History")
        title.add_css_class("section-heading")
        heading.append(title)
        heading.append(
            self._label(
                "Data this computer used on the chosen network, per day and per session.",
                True,
            )
        )
        self.history.append(heading)
        self.history_summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.history_summary.add_css_class("network-history-summary")
        self.history.append(self.history_summary)
        # The same daily columns as the Dashboard: a list of sessions alone does not show the pattern over a month.
        self.history_chart_meta = make_insight_meta(f"Last {HISTORY_DAYS} days")
        self.history_chart_card = make_insight_card("Data used per day", self.history_chart_meta)
        self.history_chart = ColumnChart(format_usage_bytes); self.history_chart_card.append(self.history_chart)
        self.history_chart_caption = make_caption(); self.history_chart_card.append(self.history_chart_caption)
        self.history_chart_card.set_visible(False); self.history.append(self.history_chart_card)
        sessions_heading = self._label("Recorded sessions")
        sessions_heading.add_css_class("network-card-title")
        self.history.append(sessions_heading)
        self.history_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self.history_rows.add_css_class("network-history-list")
        self.history.append(self.history_rows)

    @staticmethod
    def _session_signature(sessions: tuple[UsageSession, ...]) -> tuple:
        return tuple(
            (
                session.started_at,
                session.ended_at,
                session.amounts.download_bytes,
                session.amounts.upload_bytes,
                session.amounts.partial,
                session.state,
            )
            for session in sessions
        )

    def _session_row(self, session: UsageSession) -> Gtk.Box:
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        row.set_valign(Gtk.Align.START)
        row.add_css_class("network-session-row")
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        started = self._label(session.started_at.strftime("%b %-d, %H:%M"))
        started.add_css_class("network-session-title")
        started.set_hexpand(True)
        top.append(started)
        status_text = (
            "Partial"
            if session.amounts.partial or session.state == "partial"
            else ("Ongoing" if session.ended_at is None else session_duration_text(session.started_at, session.ended_at))
        )
        status = self._label(status_text)
        status.add_css_class("network-session-state")
        if session.amounts.partial or session.state == "partial":
            status.add_css_class("network-session-partial")
        elif session.ended_at is None:
            status.add_css_class("network-session-ongoing")
        top.append(status)
        row.append(top)
        stats = Gtk.Grid(column_homogeneous=True, column_spacing=8)
        for column, (label, value) in enumerate((
            ("Total", session.amounts.total_bytes),
            ("Download", session.amounts.download_bytes),
            ("Upload", session.amounts.upload_bytes),
        )):
            item = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            item_label = self._label(label, True)
            item_label.add_css_class("network-session-stat-label")
            item_value = self._label(format_bytes(value))
            item_value.add_css_class("network-session-stat")
            item.append(item_label)
            item.append(item_value)
            if column == 0:
                item.add_css_class("network-session-total")
            stats.attach(item, column, 0, 1, 1)
        row.append(stats)
        return row

    def _render_preview(self, sessions: tuple[UsageSession, ...]) -> None:
        visible_sessions = sessions[:3]
        signature = self._session_signature(visible_sessions)
        if signature == self._preview_signature:
            return
        self._preview_signature = signature
        self._clear(self.session_preview)
        if not visible_sessions:
            self.session_preview.append(
                self._label("No sessions have been recorded for this network yet.", True)
            )
            return
        for session in visible_sessions:
            self.session_preview.append(self._session_row(session))

    def _render_summary(
        self,
        snapshot: NetworkSnapshot,
        primary: NetworkInterface | None,
    ) -> None:
        self._clear(self.summary_interfaces)
        if primary is None:
            self.summary_primary.set_label("No active adapter identified")
        else:
            self.summary_primary.set_label(
                f"{primary.interface_type} · {primary.name} · "
                f"{primary.connection_state or primary.operational_state or 'State unavailable'}"
            )
        gateway = snapshot.default_gateway or "Unavailable"
        dns = ", ".join(snapshot.dns_servers) if snapshot.dns_servers else "Unavailable"
        self.summary_facts.set_label(f"Default gateway: {gateway} · DNS: {dns}")
        # Adapters a person has (Wi-Fi, cable, mobile): the loopback and software interfaces (containers, bridges) are left out,
        # and so is NetworkManager's "connected (externally)", which only means something else set them up.
        real = [item for item in snapshot.interfaces if item.interface_type not in ("Virtual interface", "Loopback")]
        for item in real[:4]:
            marker = "Active" if item is primary else "Available"
            self.summary_interfaces.append(
                self._label(
                    f"{marker} · {item.name} · {item.interface_type} · "
                    f"{item.connection_state or item.operational_state or 'Unknown state'}",
                    True,
                )
            )
        if len(snapshot.interfaces) > 4:
            self.summary_interfaces.append(
                self._label(
                    f"{len(snapshot.interfaces) - 4} more in Connection Details.",
                    True,
                )
            )

    def _render_history(
        self,
        identity: WiFiIdentity | None,
        usage: NetworkUsage | None,
    ) -> None:
        self._clear(self.history_summary)
        if identity is None or usage is None:
            self.history_summary.append(
                self._label("Choose a network on the Overview tab to see its history.", True)
            )
            self.history_chart_card.set_visible(False)
            if self._history_signature != ():
                self._history_signature = ()
                self._clear(self.history_rows)
                self.history_rows.append(
                    self._label("No sessions have been recorded yet.", True)
                )
            return
        title = self._label(identity.label)
        title.add_css_class("network-panel-value")
        self.history_summary.append(title)
        coverage = " (some periods were not recorded)" if usage.all_time.partial else ""
        self.history_summary.append(
            self._label(
                f"{format_bytes(usage.all_time.total_bytes)} recorded in total{coverage}. "
                "Only the time while tracking was on is counted.",
                True,
            )
        )
        sessions = self._usage_store.session_history(identity.profile_id)
        signature = (identity.profile_id, *self._session_signature(sessions))
        if signature == self._history_signature:
            return
        self._history_signature = signature
        try:
            today = date.today()
            days = daily_series(self._usage_store.daily_totals(identity.profile_id, today - timedelta(days=HISTORY_DAYS - 1), today), today, HISTORY_DAYS)
            limit = self._usage_store.budget_settings(identity.profile_id).daily_limit_bytes
            self.history_chart.set_days(days, ("Daily allowance", limit) if limit else None)
            self.history_chart_caption.set_label(wifi_caption(days, identity.ssid) + " Hollow ticks are days with no record.")
            self.history_chart_card.set_visible(True)
        except Exception:  # an unreadable store must not take the session list with it
            self.history_chart_card.set_visible(False)
        self._clear(self.history_rows)
        if not sessions:
            self.history_rows.append(
                self._label("No sessions have been recorded for this network yet.", True)
            )
        for session in sessions:
            self.history_rows.append(self._session_row(session))
