"""GTK view for the read-only Startup Check."""
from __future__ import annotations

import threading
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango
from my_fedora_center.charts import SERIES_ROLES, LegendList, MeterList, SegmentedBar
from my_fedora_center.dashboard_insights import startup_phase_caption
from my_fedora_center.startup_check import StartupCollector, StartupResult, _format_seconds
from my_fedora_center.design_system import (
    LoadingBody, make_page_header, PAGE_SIDE_MARGIN, LabeledButton, make_caption, make_detail_expander, make_insight_card, make_insight_meta, make_page_container,
)


def startup_verdict(seconds: float) -> str:
    """A plain reading of the total, so the number is not left on its own."""
    if seconds < 20: return "That is a fast startup."
    if seconds < 45: return "That is a typical startup time."
    return "That is slower than most computers; the cards below show where the time went."


def _seconds(value: int) -> str:
    return f"{value / 1000:.1f} s"


class StartupView(Gtk.ScrolledWindow):
    def __init__(self) -> None:
        super().__init__(vexpand=True)
        self.last_result = None  # read by the Dashboard; set after each check
        self.on_result = lambda: None  # set by the window to refresh the Dashboard's Quick look
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = make_page_container(); self.set_child(clamp)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_top(28); box.set_margin_bottom(32); box.set_margin_start(PAGE_SIDE_MARGIN); box.set_margin_end(PAGE_SIDE_MARGIN); clamp.set_child(box)
        box.append(make_page_header("Startup Check", "How long the last startup took and where the time went. Reading it does not change your computer."))
        self.button = LabeledButton("Check Startup", "media-playback-start-symbolic"); self.button.add_css_class("suggested-action"); self.button.connect("clicked", self._start); self.header_action = self.button
        # The status strip carries progress and problems only; a successful result speaks through the cards below.
        self.status = Gtk.Label(label="Choose Check Startup to see how long the last startup took.", xalign=0, wrap=True); self.status.add_css_class("page-status"); box.append(self.status)

        overview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6); overview.add_css_class("insight-card"); overview.add_css_class("hero-card"); box.append(overview)
        heading = Gtk.Label(label="Last reported startup", xalign=0); heading.add_css_class("metric-label"); overview.append(heading)
        self.duration = Gtk.Label(label="No measurement yet", xalign=0); self.duration.add_css_class("hero-value"); overview.append(self.duration)
        self.duration_note = Gtk.Label(label="Choose Check Startup to see how long the last startup took.", xalign=0, wrap=True); self.duration_note.add_css_class("summary-detail"); overview.append(self.duration_note)

        # Phases are parts of one whole: a segmented bar with names and figures beside it.
        self.phases_card = make_insight_card("Where the time went", make_insight_meta("Startup phases")); self.phases_card.set_visible(False); box.append(self.phases_card)
        self.phase_bar = SegmentedBar(); self.phases_card.append(self.phase_bar)
        self.phase_legend = LegendList(); self.phases_card.append(self.phase_legend)
        self.phase_caption = make_caption(); self.phases_card.append(self.phase_caption)

        # Units overlap in time, so they are ranked bars on their own scale, never stacked.
        self.units_card = make_insight_card("Slowest parts of startup", make_insight_meta("Time to get ready")); self.units_card.set_visible(False); box.append(self.units_card)
        self.units = MeterList(); self.units_card.append(self.units)
        self.services_note = make_caption("How long each background service took to get ready. They start at the same time, so the times overlap. They do not establish a cause and should not be added together.")
        self.units_card.append(self.services_note)

        self.details_buffer = Gtk.TextBuffer()
        self.details_text = Gtk.TextView(buffer=self.details_buffer, editable=False, cursor_visible=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.details_text.add_css_class("startup-technical-output")
        technical_scroll = Gtk.ScrolledWindow(vexpand=False, min_content_height=160, max_content_height=260)
        technical_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC); technical_scroll.set_child(self.details_text)
        self.details = make_detail_expander("Technical details", technical_scroll); box.append(self.details)
        self.loading = LoadingBody(box, self.status, (3, 5, 6), waiting=False)   # grey cards while a first read is under way; nothing is read until asked

    def _start(self, *_args: object) -> None:
        self.button.set_sensitive(False); self.button.set_label("Checking startup…"); self.loading.start()
        self.status.set_visible(True); self.status.set_label("Reading startup timing. This can take a few seconds.")
        threading.Thread(target=self._collect, daemon=True).start()

    def _collect(self) -> None:
        result = StartupCollector().check()
        GLib.idle_add(self._show, result)

    def _show(self, result: StartupResult) -> bool:
        self.last_result = result; self.on_result(); self.loading.done()
        self.button.set_sensitive(True); self.button.set_label("Check Startup")
        self.status.set_label(result.message)
        if result.total_seconds is None:
            self.status.set_visible(True)
            self.duration.set_label("Unavailable"); self.duration.add_css_class("unavailable")
            self.duration_note.set_label("No reliable startup duration was returned for this check.")
        else:
            self.status.set_visible(False)
            self.duration.remove_css_class("unavailable")
            self.duration.set_label(_format_seconds(result.total_seconds))
            self.duration_note.set_label(startup_verdict(result.total_seconds) + " Total time reported by systemd-analyze, from power-on until the desktop was ready.")

        self.phases_card.set_visible(bool(result.phases))
        if result.phases:
            whole = result.total_seconds or sum(phase.seconds for phase in result.phases)
            milliseconds = [(phase.name, int(round(phase.seconds * 1000)), SERIES_ROLES[index % len(SERIES_ROLES)]) for index, phase in enumerate(result.phases)]
            self.phase_bar.set_parts(milliseconds, sum(value for _name, value, _role in milliseconds), _seconds)
            self.phase_legend.set_parts([(phase.name, role, f"{phase.seconds:.1f} s · {phase.seconds * 100 / whole:.0f}%")
                                         for phase, (_name, _value, role) in zip(result.phases, milliseconds)])
            self.phase_caption.set_label(startup_phase_caption(result.phases, result.total_seconds))

        self.units_card.set_visible(bool(result.services))
        if result.services:
            longest = max(service.seconds for service in result.services) or 1
            self.units.set_rows([(service.name, service.seconds / longest, _format_seconds(service.seconds), f"{service.name} · {service.seconds:.2f} s")
                                 for service in result.services])
        self.details_buffer.set_text(result.technical or "No technical details are available.")
        return GLib.SOURCE_REMOVE
