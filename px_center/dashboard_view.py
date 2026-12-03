"""Full-width insight Dashboard (approved Proposal A: grid).

Attention items, live tiles with sparklines, an activity chart, and insight cards
(memory, temperatures, top processes, daily Wi-Fi usage), each with a caption that
explains the numbers. Every chart uses real readings only: live history is kept in
memory since the Dashboard opened, and daily Wi-Fi totals come from the local store.
Manual checks (updates, startup timing, journal) are never started from here; the
Dashboard only reports the last result the user produced on those pages.
"""
from __future__ import annotations

import re

from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import sqlite3
import threading
from typing import Callable

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from px_center.activity_store import ActivityStore
from px_center.charts import MAX_GAP_SECONDS, ColumnChart, LegendList, MeterBar, MeterList, RingGauge, SegmentedBar, Sparkline, TimeSeriesChart, legend_swatch, line_swatch, tone_for, tone_color, follow_theme
from px_center.collectors import Metric, SystemCollector
from px_center.dashboard_insights import (
    card_placements, tile_placements, change_rows, cleanup_summary, disk_summary, firmware_summary, power_caption, power_duration, sensors_summary,
    ActivityHistory, AttentionItem, MemoryBreakdown, Sample, activity_caption, attention_items, daily_series, history_caption,
    journal_summary, memory_caption, process_caption, ranked_sensor_rows, read_memory_breakdown, startup_summary,
    temperature_caption, updates_summary, usage_percentage, wifi_caption, memory_users, week_caption, week_series, WEEK_METRICS, HOT_MARGIN, hot_parts, part_temperature_caption, services_tone, updates_tone, startup_tone, journal_tone, disk_tone, firmware_tone, cleanup_tone, sensors_tone, part_temperatures,
)
from px_center.settings import load_settings
from px_center.design_system import make_page_header, PAGE_SIDE_MARGIN, make_caption, make_insight_card, make_insight_meta, esc, LabeledButton
from px_center.hardware import BatteryInfo, BatteryPower, ComputerInfo, HardwareCollector, ThermalReading, battery_power
from px_center.gpu_load import GpuLoad, GpuMeter
from px_center.maintenance import offline_pending
from px_center.sensors import SensorCollector
from px_center.update_installer import HistoryEntry, read_history, updated_since_boot
from px_center.monitoring import RepeatingTimer
from px_center.network import NetworkCollector, NetworkSnapshot, TrafficSampler, format_rate
from px_center.network_usage import BudgetUsage, UsageStore, active_identity, format_usage_bytes, state_directory
from px_center.app_processes import ProcessSampler
from px_center.performance import ProcessUse, top_processes
from px_center.services import ServiceCollector, service_state_counts
from px_center.storage_cleanup import StorageCollector, StorageSpace, format_bytes, format_memory

# Tick = 2 seconds. Slower sources refresh on multiples of the tick.
BATTERY_EVERY = 5      # 10 s (battery and temperatures)
PROCESS_EVERY = 2      # 4 s
SERVICES_EVERY = 30    # 60 s
BUDGET_EVERY = 30      # 60 s (cycle allowance and daily Wi-Fi totals)
HISTORY_EVERY = 300    # 10 min (package history; it changes only when software is installed)
POWER_POINTS = 150     # 5 minutes of processor power at one reading per tick
CHANGE_ROWS = 3
WIFI_DAYS = 30
TOP_ROWS = 5

LAYOUTS = ("wide", "medium", "compact", "narrow")
OPENING_CHECKS_NOTE = "Checked once when the app opened, using update data already on this computer; nothing is downloaded. Check Online on Updates contacts your update servers."
ACTIVITY_RANGES = (("Live", 0), ("24 hours", 24), ("7 days", 24 * 7))
HISTORY_GAP_SECONDS = 180  # per-minute rows: a gap of 3+ minutes means the Dashboard was closed
PRUNE_EVERY = 1800         # ticks (one hour)


@dataclass
class DashboardReadings:
    metrics: dict[str, Metric] = field(default_factory=dict)
    storage: StorageSpace | None = None
    batteries: tuple[BatteryInfo, ...] | None = None
    thermals: tuple[ThermalReading, ...] | None = None
    network: NetworkSnapshot | None = None
    download: float | None = None
    upload: float | None = None
    processes: list[ProcessUse] | None = None
    memory: MemoryBreakdown | None = None
    service_counts: dict[str, int] | None = None
    budget: BudgetUsage | None = None
    budget_network: str | None = None
    budget_connected: bool = True
    wifi_days: list[tuple[date, int | None]] | None = None
    wifi_network: str | None = None
    wifi_daily_limit: int | None = None
    package_watts: float | None = None
    battery_power: BatteryPower | None = None
    memory_users: list[tuple[str, int]] | None = None   # (app or program, private memory), biggest first
    part_temperatures: tuple[tuple[str, float, float | None], ...] | None = None   # (part, °C, its own limit) from the Sensors reader
    restart_packages: tuple[str, ...] = ()
    offline_pending: bool = False
    changes: list[HistoryEntry] | None = None
    week: dict | None = None   # date -> DayActivity for the last seven days
    computer: ComputerInfo | None = None   # maker and model, read once
    gpu: GpuLoad | None = None


def _card(title: str, meta: Gtk.Label | None = None) -> tuple[Gtk.Box, None]:
    return make_insight_card(title, meta), None


def _caption() -> Gtk.Label:
    return make_caption()


HOT_MARGIN_PERCENT = 85   # the processor heat tile turns orange from 85% of the processor's own limit


def system_strip(r: DashboardReadings, now: datetime) -> str:
    """This computer in one line: maker and model, Fedora, how long it has been on, and the last software change."""
    parts = []
    if r.computer is not None and r.computer.model:
        maker = r.computer.vendor or ""
        parts.append(r.computer.model if maker and maker.split()[0].lower() in r.computer.model.lower() else f"{maker} {r.computer.model}".strip())
    for key, prefix in (("fedora", ""), ("uptime", "On for ")):
        metric = r.metrics.get(key)
        if metric and metric.available: parts.append(prefix + re.sub(r" \([^)]*Edition\)$", "", metric.value))   # "Fedora Linux 44", without "(Workstation Edition)"
    if r.changes:
        days = (now.date() - r.changes[0].when.date()).days
        parts.append("Software last changed " + ("today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago"))
    return " · ".join(parts)


class StatTile(Gtk.Box):
    """Value and detail with one picture of the figure: a trend (sparkline) under them, or, for a percentage, a ring beside them."""

    def __init__(self, icon_name: str, title: str, visual: Gtk.Widget | None = None, ring: Gtk.Widget | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("live-tile"); self.set_hexpand(True)
        header = Gtk.Box(spacing=8)
        icon = Gtk.Image.new_from_icon_name(icon_name); icon.add_css_class("live-tile-icon"); header.append(icon)
        label = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END); label.add_css_class("metric-label"); header.append(label)
        self.append(header)
        self.value = Gtk.Label(label="…", xalign=0, ellipsize=Pango.EllipsizeMode.END); self.value.add_css_class("live-tile-value")
        # Up to two lines: "133.3 GB free of 253.8 GB" does not fit one line of a narrow tile, and cutting it hid the total.
        self.detail = Gtk.Label(label="", xalign=0, yalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, lines=2, ellipsize=Pango.EllipsizeMode.END, width_chars=8, max_width_chars=8)
        self.detail.add_css_class("metric-detail")
        self.visual = visual; self.ring = ring
        if ring is not None:   # the figure and its note on the left, the ring that pictures it on the right
            self.value.set_width_chars(5)   # "100%" whole: a cut "10…" reads as a different figure
            row = Gtk.Box(spacing=10, vexpand=True); words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True, valign=Gtk.Align.CENTER)
            words.append(self.value); words.append(self.detail); row.append(words); ring.set_valign(Gtk.Align.CENTER); row.append(ring); self.append(row)
        else:
            self.append(self.value); self.append(self.detail)
        if visual is not None: visual.set_valign(Gtk.Align.END); visual.set_vexpand(True); self.append(visual)

    def show(self, value: str, detail: str = "", unavailable: bool = False) -> None:
        self.value.set_label(value); self.value.set_tooltip_text(value)
        self.detail.set_label(detail); self.detail.set_tooltip_text(detail or None)
        if unavailable: self.value.add_css_class("unavailable")
        else: self.value.remove_css_class("unavailable")



def battery_draw_words(battery) -> str:
    """What "Battery draw" says when the battery is not powering the computer: where the power comes from instead,
    not the battery's state ("Full" under "Battery draw" read as if the draw were full)."""
    if battery is None: return "No battery"
    status = (battery.status or "").casefold()
    if status == "charging": return "Charging"
    if status in ("full", "not charging"): return "On charger"
    return battery.status or "Not reported"


class StateDot(Gtk.DrawingArea):
    """A small dot that says how a Quick look row stands. Its tooltip says the same in words: colour is never the only signal."""

    WORDS = {"good": "All right", "warn": "Worth a look", "bad": "Needs attention"}

    def __init__(self) -> None:
        super().__init__(content_width=10, content_height=10, valign=Gtk.Align.CENTER); self.tone: str | None = None
        self.set_draw_func(lambda area, cr, width, height: area._draw(cr, width, height)); follow_theme(self)

    def set_tone(self, tone: str | None) -> None:
        self.tone = tone; self.set_visible(tone is not None); self.set_tooltip_text(self.WORDS.get(tone)); self.queue_draw()

    def _draw(self, cr, width, height) -> None:
        if self.tone is None: return
        import math
        cr.set_source_rgb(*tone_color(self.tone)); cr.arc(width / 2, height / 2, min(width, height) / 2, 0, 2 * math.pi); cr.fill()

CLEANUP_WAITING = "Waiting for another program to finish with the packages"   # not measured: the read would only wait behind it

class DashboardView(Gtk.ScrolledWindow):
    def __init__(self, navigate: Callable[[str], None] | None = None) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.navigate = navigate or (lambda _page: None)
        # Set by the window: returns the last (UpdateCheck, StartupResult, JournalScan) the user produced, or Nones.
        self.check_results: Callable[[], tuple] = lambda: (None, None, None)
        self.disk_results: Callable[[], object] = lambda: None  # set by the window: the last Disk Health scan
        # Set by the window: Maintenance's last (firmware updates, cleanup items, newer Fedora or None).
        self.maintenance_results: Callable[[], tuple] = lambda: (None, None, None)
        self.on_attention: Callable[[tuple], None] = lambda _items: None  # set by the window: feeds the notification center
        self._sensors = SensorCollector(); self.power_history: deque = deque(maxlen=POWER_POINTS)
        self._processes = ProcessSampler(); self._app_names: dict[str, str | None] = {}
        self.collector = SystemCollector(); self._hardware = HardwareCollector(); self._storage = StorageCollector()
        self._network = NetworkCollector(); self._sampler = TrafficSampler(); self._services = ServiceCollector()
        self._monitor = RepeatingTimer(GLib.timeout_add_seconds, GLib.source_remove)
        self._busy = False
        self._storage_ticks = 0
        self._readings = DashboardReadings()
        self.history = ActivityHistory()
        self._store_lock = threading.Lock(); self._activity_store: ActivityStore | None = None
        self._saved_minutes: list | None = None
        self.layout = ""

        # Full width: no clamp, only the shared side margin.
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); self.set_child(content)
        content.append(make_page_header("Dashboard", "What may need attention, and what your computer's numbers mean right now."))
        # This computer in one line (model, Fedora, how long it has been on, the last software change) beside the three
        # things most often started from here. Each button opens its page, where the usual confirmation follows.
        self.on_check_updates: Callable[[], None] = lambda: None; self.on_free_space: Callable[[], None] = lambda: None
        self.on_back_up: Callable[[], None] = lambda: None   # set by the window
        top = Gtk.Box(spacing=14); top.add_css_class("dashboard-top")
        self.system_line = Gtk.Label(label="", xalign=0, wrap=True, hexpand=True, valign=Gtk.Align.CENTER); self.system_line.add_css_class("system-strip"); top.append(self.system_line)
        actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3, min_children_per_line=1, column_spacing=8, row_spacing=8, halign=Gtk.Align.END, valign=Gtk.Align.CENTER)
        actions.add_css_class("dashboard-actions")
        for label, icon, tip, handler in (("Check for Updates", "ph-arrows-clockwise-symbolic", "Ask the software sources for new updates now", lambda *_a: self.on_check_updates()),
                                          ("Free Up Space…", "ph-broom-symbolic", "See what can be cleaned up, and choose", lambda *_a: self.on_free_space()),
                                          ("Back Up Now…", "ph-floppy-disk-symbolic", "Check what changed and back it up", lambda *_a: self.on_back_up())):
            button = LabeledButton(label, icon); button.set_tooltip_text(tip); button.connect("clicked", handler); actions.append(button)
        top.append(actions); content.append(top)

        # Stat tiles
        self.network_spark = Sparkline(maximum=None, formatter=format_rate)
        # A percentage is pictured as a ring that fills, coloured by how near it is to its limit.
        self.cpu_ring = RingGauge(); self.memory_ring = RingGauge(); self.drive_meter = RingGauge(); self.battery_meter = RingGauge()
        self.temperature_ring = RingGauge(); self.gpu_ring = RingGauge(); self._gpu = GpuMeter()
        self.tiles = {
            "cpu": StatTile("application-x-firmware-symbolic", "CPU", ring=self.cpu_ring),
            "memory": StatTile("media-flash-symbolic", "Memory", ring=self.memory_ring),
            "storage": StatTile("drive-harddisk-symbolic", "Main drive", ring=self.drive_meter),
            "battery": StatTile("battery-full-symbolic", "Battery", ring=self.battery_meter),
            "network": StatTile("network-transmit-receive-symbolic", "Download", self.network_spark),
            "temperature": StatTile("ph-thermometer-simple-symbolic", "Processor heat", ring=self.temperature_ring),
            "gpu": StatTile("ph-graphics-card-symbolic", "Graphics", ring=self.gpu_ring),
        }
        for name, tile in self.tiles.items(): tile.add_css_class(f"tile-{name}")  # each tile's icon well has its own hue
        self.tile_grid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14); content.append(self.tile_grid)   # one even row of tiles per line

        # Insight grid
        self.grid = Gtk.Grid(column_spacing=16, row_spacing=16, column_homogeneous=True); content.append(self.grid)
        self.cards: dict[str, Gtk.Widget] = {
            "activity": self._build_activity(), "panel": self._build_panel(), "memory": self._build_memory(),
            "temperatures": self._build_temperatures(), "processes": self._build_processes(), "wifi": self._build_wifi(),
            "power": self._build_power(), "changes": self._build_changes(), "week": self._build_week(),
        }

        settings = load_settings(); self.tile_order = settings.dashboard_tiles; self.card_order = settings.dashboard_cards
        self.set_layout("wide")
        self.refresh(include_static=True, include_storage=True)

    # ---- cards ----------------------------------------------------------------
    def _build_activity(self) -> Gtk.Box:
        self.activity_window = Gtk.Label(label="Collecting…", xalign=1); self.activity_window.add_css_class("insight-meta")
        card, _header = _card("Activity", self.activity_window)
        legend = Gtk.Box(spacing=14)
        # Both lines take the colour of where they stand (green, orange, red), so the key tells them apart by their pattern.
        for name, dashed in (("CPU", False), ("Memory", True)):
            item = Gtk.Box(spacing=6); item.append(line_swatch(dashed)); key = Gtk.Label(label=name); key.add_css_class("legend-label"); item.append(key); legend.append(item)
        legend_row = Gtk.Box(spacing=12); legend.set_hexpand(True); legend_row.append(legend)
        # Live = in-memory readings since the Dashboard opened; 24 hours / 7 days = saved per-minute history.
        self.activity_range = Gtk.DropDown.new_from_strings([label for label, _hours in ACTIVITY_RANGES]); self.activity_range.set_valign(Gtk.Align.CENTER)
        self.activity_range.update_property([Gtk.AccessibleProperty.LABEL], ["Activity time range"])
        self.activity_range.connect("notify::selected", lambda *_args: self._load_history()); legend_row.append(self.activity_range)
        card.append(legend_row)
        self.activity_chart = TimeSeriesChart(); self.activity_chart.set_vexpand(True); card.append(self.activity_chart)
        self.activity_caption = _caption(); card.append(self.activity_caption)
        return card

    def _build_panel(self) -> Gtk.Box:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.attention_icon = Gtk.Image.new_from_icon_name("content-loading-symbolic")
        self.attention_title = Gtk.Label(label="Reading your computer…", xalign=0, wrap=True); self.attention_title.add_css_class("summary-title")
        heading = Gtk.Box(spacing=12); heading.append(self.attention_icon); heading.append(self.attention_title); panel.append(heading)
        heading.add_css_class("health-banner"); self.attention_heading = heading; self.attention_icon.set_pixel_size(22)  # the state of the computer, as a banner: green or amber
        self.attention_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.attention_list.add_css_class("boxed-list"); self.attention_list.add_css_class("panel-list"); self.attention_list.set_visible(False)
        self.attention_list.connect("row-activated", self._on_row_activated); panel.append(self.attention_list)
        self.attention_note = Gtk.Label(label="Reminders based on local readings. They are not a diagnosis.", xalign=0, wrap=True); self.attention_note.add_css_class("metric-detail"); self.attention_note.set_visible(False); panel.append(self.attention_note)
        # Quick look is a titled card like every other list in the app, with its note inside it.
        quick = make_insight_card("Quick look", make_insight_meta("Each row opens its page")); panel.append(quick)
        self.quick_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.quick_list.add_css_class("boxed-list"); self.quick_list.connect("row-activated", self._on_row_activated); quick.append(self.quick_list)
        self.quick_rows = {
            "services": self._link_row("services", "applications-system-symbolic", "System services", "Reading…"),
            "updates": self._link_row("updates", "software-update-available-symbolic", "Updates", "Not checked this session"),
            "startup": self._link_row("startup", "preferences-system-time-symbolic", "Startup time", "Not measured this session"),
            "diagnostics": self._link_row("diagnostics", "utilities-terminal-symbolic", "Recent errors", "Not loaded this session"),
            "disk_health": self._link_row("disk_health", "drive-harddisk-symbolic", "Disk health", "Not checked yet"),
            "firmware": self._link_row("maintenance", "application-x-firmware-symbolic", "Firmware", "Not checked yet"),
            "cleanup": self._link_row("maintenance", "user-trash-symbolic", "Free up space", "Not measured yet"),
            "sensors": self._link_row("sensors", "weather-clear-symbolic", "Sensors", "Reading…"),
        }
        for key, row in self.quick_rows.items():
            if key not in ("firmware", "sensors"): self.quick_list.append(row)
        note = (OPENING_CHECKS_NOTE if load_settings().startup_checks else "Updates, startup time and errors are checked only when you run them on their pages.")
        self.checks_note = make_caption(note); quick.append(self.checks_note)
        return panel

    def _app_name(self, app_id: str) -> str | None:
        """The display name of an installed app, or None; looked up once per id."""
        if app_id not in self._app_names:
            try:
                try:
                    gi.require_version("GioUnix", "2.0")
                    from gi.repository import GioUnix as source
                except (ValueError, ImportError):
                    from gi.repository import Gio as source
                self._app_names[app_id] = source.DesktopAppInfo.new(f"{app_id}.desktop").get_name()
            except (TypeError, AttributeError):  # no installed entry with that id
                self._app_names[app_id] = None
        return self._app_names[app_id]

    def _build_memory(self) -> Gtk.Box:
        card, _header = _card("Where memory goes")
        self.memory_bar = SegmentedBar(); card.append(self.memory_bar)
        self.memory_legend = LegendList(); card.append(self.memory_legend)
        self.memory_users_title = Gtk.Label(label="Using the most", xalign=0); self.memory_users_title.add_css_class("metric-label"); self.memory_users_title.set_margin_top(4)
        self.memory_users_title.set_visible(False); card.append(self.memory_users_title)
        self.memory_users_rows = MeterList(); self.memory_users_rows.set_visible(False); card.append(self.memory_users_rows)
        self.memory_caption = _caption(); card.append(self.memory_caption)
        return card

    def _build_temperatures(self) -> Gtk.Box:
        scale = make_insight_meta("0–100 °C")
        card, _header = _card("Temperatures", scale)
        self.temperature_rows = MeterList(); card.append(self.temperature_rows)
        self.temperature_caption = _caption(); card.append(self.temperature_caption)
        return card

    def _build_processes(self) -> Gtk.Box:
        scale = make_insight_meta("% of one core")
        card, _header = _card("Top processes", scale)
        self.process_rows = MeterList(); card.append(self.process_rows)
        self.process_caption = _caption(); card.append(self.process_caption)
        open_button = Gtk.Button(label="Open Performance"); open_button.set_halign(Gtk.Align.START)
        open_button.connect("clicked", lambda *_args: self.navigate("performance")); card.append(open_button)
        return card

    def _build_wifi(self) -> Gtk.Box:
        self.wifi_meta = Gtk.Label(label="", xalign=1); self.wifi_meta.add_css_class("insight-meta")
        card, _header = _card("Data used per day", self.wifi_meta)
        self.wifi_chart = ColumnChart(format_usage_bytes); card.append(self.wifi_chart)
        self.wifi_caption = _caption(); card.append(self.wifi_caption)
        return card

    def _build_power(self) -> Gtk.Box:
        self.power_meta = make_insight_meta("Last 5 minutes")
        card, _header = _card("Power", self.power_meta)
        # The three figures share the card's width equally and shorten with "…" when a value is words, not watts
        # ("Not charging", "Not reported"): left to their own width they made the whole Dashboard wider than the window.
        figures = Gtk.Box(spacing=16, homogeneous=True)
        self.power_values: dict[str, Gtk.Label] = {}
        for key, title in (("processor", "Processor"), ("battery", "Battery draw"), ("left", "Time left")):
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            name = Gtk.Label(label=title, xalign=0); name.add_css_class("metric-label"); box.append(name)
            value = Gtk.Label(label="…", xalign=0, ellipsize=Pango.EllipsizeMode.END); value.add_css_class("live-tile-value"); box.append(value)
            name.set_ellipsize(Pango.EllipsizeMode.END); box.set_hexpand(True); figures.append(box); self.power_values[key] = value
        card.append(figures)
        self.power_spark = Sparkline(maximum=None, formatter=lambda watts: f"{watts:.1f} W"); self.power_spark.set_size_request(-1, 48); card.append(self.power_spark)
        self.power_caption = _caption(); card.append(self.power_caption)
        open_button = Gtk.Button(label="Open Sensors"); open_button.set_halign(Gtk.Align.START)
        open_button.connect("clicked", lambda *_args: self.navigate("sensors")); card.append(open_button)
        return card

    def _build_week(self) -> Gtk.Box:
        """The last seven days as columns, one measure at a time, with a line for a typical day: is today unusual?"""
        self.week_metric = Gtk.DropDown.new_from_strings([title for title, _field, _unit in WEEK_METRICS]); self.week_metric.set_valign(Gtk.Align.CENTER)
        self.week_metric.update_property([Gtk.AccessibleProperty.LABEL], ["Measure shown for the week"])
        self.week_metric.connect("notify::selected", lambda *_args: self._show_week(self._readings))
        card, _header = _card("This week, day by day", make_insight_meta("Daily figures · kept for 7 days"))
        row = Gtk.Box(); row.append(self.week_metric); card.append(row)
        self.week_chart = ColumnChart(lambda value: f"{value}%"); self.week_chart.reference_side = "left"; card.append(self.week_chart)
        self.week_caption = _caption(); self.week_caption.set_label("Reading the saved history…"); card.append(self.week_caption)
        return card

    def _show_week(self, r: DashboardReadings) -> None:
        if r.week is None: return
        title, field, unit = WEEK_METRICS[self.week_metric.get_selected()]
        series = week_series(r.week, date.today(), field)
        caption, typical = week_caption(series, title, unit)
        self.week_chart.formatter = lambda value, unit=unit: f"{value}{unit}"
        # A day's column is coloured by how that day went: use against the whole, the processor's heat against 100 °C.
        self.week_chart.level = (lambda value: "bad" if value >= 90 else "warn" if value >= 75 else "good")
        self.week_chart.set_days(series, ("Typical day", typical) if typical else None)
        self.week_caption.set_label(caption)

    def _build_changes(self) -> Gtk.Box:
        card, _header = _card("Recent changes", make_insight_meta("Package history"))
        self.changes_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.changes_list.add_css_class("boxed-list"); card.append(self.changes_list)
        self.changes_caption = _caption(); self.changes_caption.set_label("Reading the package history…"); card.append(self.changes_caption)
        open_button = Gtk.Button(label="Open System Updates"); open_button.set_halign(Gtk.Align.START)
        open_button.connect("clicked", lambda *_args: self.navigate("updates")); card.append(open_button)
        return card

    # ---- responsive layout ------------------------------------------------------
    def set_layout(self, layout: str, force: bool = False) -> None:
        """Place the chosen tiles and cards for a width class: wide (3 columns), medium and compact (2), narrow (1)."""
        if (layout == self.layout and not force) or layout not in LAYOUTS: return
        self.layout = layout
        for row in list(self._tile_rows() if hasattr(self, "tile_grid") else ()):
            tile = row.get_first_child()
            while tile:
                following = tile.get_next_sibling(); row.remove(tile); tile = following
            self.tile_grid.remove(row)
        child = self.grid.get_first_child()
        while child:
            following = child.get_next_sibling(); self.grid.remove(child); child = following
        rows: dict[int, Gtk.Box] = {}
        for name, _column, row, _width, _height in tile_placements(self.tile_order, layout):
            if row not in rows: rows[row] = Gtk.Box(spacing=14, homogeneous=True); self.tile_grid.append(rows[row])
            rows[row].append(self.tiles[name])
        for name, column, row, width, height in card_placements(self.card_order, layout): self.grid.attach(self.cards[name], column, row, width, height)
        self.tile_grid.set_visible(bool(self.tile_order)); self.grid.set_visible(bool(self.card_order))

    def _tile_rows(self) -> list[Gtk.Widget]:
        rows, row = [], self.tile_grid.get_first_child()
        while row: rows.append(row); row = row.get_next_sibling()
        return rows

    def set_choices(self, tiles: tuple[str, ...], cards: tuple[str, ...]) -> None:
        """Show these tiles and cards, in this order (from Customize Dashboard)."""
        self.tile_order = tuple(tiles); self.card_order = tuple(cards)
        self.set_layout(self.layout or "wide", force=True)

    # ---- rows -------------------------------------------------------------------
    @staticmethod
    def _link_row(page: str, icon_name: str, title: str, subtitle: str) -> Adw.ActionRow:
        row = Adw.ActionRow(title=esc(title), subtitle=esc(subtitle), activatable=True); row.page_name = page
        row.set_subtitle_lines(2)
        row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
        # A dot in the row's state colour (green fine, orange worth a look, red act now); empty while nothing is known.
        row.state_dot = StateDot(); row.add_suffix(row.state_dot)
        row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        return row

    def _on_row_activated(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        page = getattr(row, "page_name", None)
        if page: self.navigate(page)

    # ---- monitoring -------------------------------------------------------------
    def set_monitoring(self, active: bool) -> None:
        if active:
            self._monitor.start(2, self._live_refresh)
            self._live_refresh()
            self._show_checks()
        else:
            self._monitor.stop()
            self._sampler.reset(); self.collector._last_cpu = None  # no average over the time away on return

    def _live_refresh(self) -> None:
        self._storage_ticks += 1
        self.refresh(include_static=False, include_storage=self._storage_ticks % 10 == 0)

    def refresh(self, *_args: object, include_static: bool = True, include_storage: bool = True) -> None:
        if self._busy:
            return
        self._busy = True
        tick = self._storage_ticks; everything = include_static
        wants = {
            "battery": everything or tick % BATTERY_EVERY == 0,
            "process": everything or tick % PROCESS_EVERY == 0,
            "services": everything or tick % SERVICES_EVERY == 0,
            "budget": everything or tick % BUDGET_EVERY == 0,
            "history": everything or tick % HISTORY_EVERY == 0,
        }
        threading.Thread(target=self._collect, args=(include_static, include_storage, wants), daemon=True).start()

    def _collect(self, include_static: bool, include_storage: bool, wants: dict[str, bool]) -> None:
        """Runs the read in a worker; an unexpected error clears the busy flag so sampling resumes."""
        try:
            self._collect_body(include_static, include_storage, wants)
        except Exception:
            GLib.idle_add(lambda: (setattr(self, "_busy", False), GLib.SOURCE_REMOVE)[1])

    def _collect_body(self, include_static: bool, include_storage: bool, wants: dict[str, bool]) -> None:
        update: dict[str, object] = {}
        metrics = {"cpu": self.collector.cpu_usage(), "memory": self.collector.memory_usage(), "uptime": self.collector.uptime()}
        if include_static:
            metrics["fedora"] = self.collector.fedora_version(); metrics["kernel"] = self.collector.kernel_version()
            try: update["computer"] = self._hardware.computer()
            except OSError: pass
        update["metrics"] = metrics
        if "gpu" in self.tile_order:   # only when its tile is shown: reading a card is cheap, but not free
            try: update["gpu"] = self._gpu.sample()
            except OSError: update["gpu"] = None
        update["memory"] = read_memory_breakdown()
        if include_storage: update["storage"] = self._storage.main_storage()
        snapshot = None
        try:
            snapshot = self._network.collect(); update["network"] = snapshot
            rates = {rate.name: rate for rate in self._sampler.sample(snapshot.interfaces)}
            current = rates.get(snapshot.default_interface or "")
            update["download"] = current.rx_bytes_per_second if current else None
            update["upload"] = current.tx_bytes_per_second if current else None
        except OSError:
            pass
        if wants["battery"]:
            try:
                batteries, thermals = self._hardware.collect_dynamic(); update["batteries"] = batteries; update["thermals"] = thermals
            except OSError:
                update["batteries"] = (); update["thermals"] = ()
            update["battery_power"] = battery_power()
            try: update["memory_users"] = memory_users(self._processes.sample(), self._app_name)
            except OSError: pass
            try: update["part_temperatures"] = part_temperatures(self._sensors.sample())
            except OSError: update["part_temperatures"] = ()
        try: update["package_watts"] = self._sensors.package_watts()
        except OSError: update["package_watts"] = None
        if wants["process"]:
            try:
                update["processes"] = sorted(top_processes(), key=lambda item: item.cpu_percent, reverse=True)[:TOP_ROWS]
            except OSError:
                pass
        if wants["services"]:
            check = self._services.check()
            services = [service for source in check.sources for service in source.services]
            update["service_counts"] = service_state_counts(services) if any(source.state == "ready" for source in check.sources) else None
            update["restart_packages"] = updated_since_boot(); update["offline_pending"] = offline_pending()
        if wants["history"]:
            update["changes"] = read_history()
            with self._store_lock:
                store = self._store()
                try: update["week"] = store.daily(datetime.now() - timedelta(days=6)) if store else {}
                except sqlite3.Error: update["week"] = {}
        if wants["budget"]:
            update.update(self._read_usage(snapshot))
            GLib.idle_add(lambda: (self._load_history() if self._range_hours() else None, False)[1])
        sample = Sample(datetime.now(), usage_percentage(metrics["cpu"]), usage_percentage(metrics["memory"]), update.get("download"), update.get("upload"))
        parts = update.get("part_temperatures") or self._readings.part_temperatures or ()
        self._save_sample(sample, prune=self._storage_ticks % PRUNE_EVERY == 0, temperature=next((value for name, value, _limit in parts if name == "Processor"), None))
        GLib.idle_add(self._apply, update, sample)

    # ---- saved history ----------------------------------------------------------
    def _store(self) -> ActivityStore | None:
        if self._activity_store is None:
            try: self._activity_store = ActivityStore()
            except (OSError, sqlite3.Error): return None
        return self._activity_store

    def _save_sample(self, sample: Sample, prune: bool, temperature: float | None = None) -> None:
        with self._store_lock:
            store = self._store()
            if store is None: return
            try:
                store.add(sample.at, sample.cpu, sample.memory, temperature)
                if prune: store.prune(sample.at)
            except sqlite3.Error:
                pass  # history is a convenience; a locked file must not interrupt live readings

    def _range_hours(self) -> int:
        return ACTIVITY_RANGES[self.activity_range.get_selected()][1]

    def _load_history(self) -> None:
        hours = self._range_hours()
        if hours == 0:
            self._saved_minutes = None; self._show_activity(); return
        def work() -> None:
            with self._store_lock:
                store = self._store()
                try: minutes = store.since(datetime.now() - timedelta(hours=hours)) if store else []
                except sqlite3.Error: minutes = []
            GLib.idle_add(self._show_saved, hours, minutes)
        threading.Thread(target=work, daemon=True).start()

    def _show_saved(self, hours: int, minutes: list) -> bool:
        if hours == self._range_hours():
            self._saved_minutes = minutes; self._show_activity()
        return GLib.SOURCE_REMOVE

    def _backup_reminder(self) -> tuple[str, str] | None:
        """Is the last backup older than the Backup page's reminder asks for? Two small files, read at most once a minute."""
        now = datetime.now(); cached = getattr(self, "_backup_cache", None)
        if cached is None or (now - cached[0]).total_seconds() >= 60:
            from px_center import backup
            try: found = backup.reminder(backup.load_config(), backup.load_record(), now)
            except Exception: found = None   # an unreadable choice file must not break the Dashboard
            cached = self._backup_cache = (now, found)
        return cached[1]

    @staticmethod
    def _read_usage(snapshot: NetworkSnapshot | None) -> dict[str, object]:
        """Read local usage totals only when tracking already created its store; never create it here."""
        empty = {"budget": None, "budget_network": None, "budget_connected": True, "wifi_days": None, "wifi_network": None, "wifi_daily_limit": None}
        database = state_directory() / "wifi-usage.sqlite3"
        if not database.exists():
            return empty
        identity = active_identity(snapshot) if snapshot else None
        store = None
        try:
            store = UsageStore(database)
            result = dict(empty)
            networks = store.networks()
            shown = identity or (networks[0] if networks else None)  # the network you are on, else the most recently seen one
            if shown is not None:  # its allowance still matters when you are temporarily on another connection
                result["budget"] = store.billing_usage(shown.profile_id, datetime.now()); result["budget_network"] = shown.ssid
                result["budget_connected"] = identity is not None
            if shown is not None:
                today = date.today()
                totals = store.daily_totals(shown.profile_id, today - timedelta(days=WIFI_DAYS - 1), today)
                result["wifi_days"] = daily_series(totals, today, WIFI_DAYS); result["wifi_network"] = shown.ssid
                result["wifi_daily_limit"] = store.budget_settings(shown.profile_id).daily_limit_bytes
            return result
        except Exception:  # A locked or unreadable local store must not break the Dashboard.
            return empty
        finally:
            if store is not None: store.close()

    # ---- presentation -------------------------------------------------------------
    def _apply(self, update: dict[str, object], sample: Sample) -> bool:
        self._busy = False
        readings = self._readings
        readings.metrics.update(update.pop("metrics", {}))
        for key, value in update.items(): setattr(readings, key, value)
        self.history.add(sample)
        if "package_watts" in update and readings.package_watts is not None: self.power_history.append((sample.at, readings.package_watts))
        self._show_tiles(readings); self._show_activity(); self._show_attention(readings); self._show_quick(readings)
        self._show_memory(readings); self._show_temperatures(readings); self._show_processes(readings); self._show_wifi(readings)
        self._show_power(readings); self._show_changes(readings); self._show_week(readings)
        self._show_checks(); self._show_system(readings)
        return GLib.SOURCE_REMOVE

    def _show_tiles(self, r: DashboardReadings) -> None:
        cpu = r.metrics.get("cpu")
        if cpu: self.tiles["cpu"].show(cpu.value or "Unavailable", "Activity right now", not cpu.available)
        memory = r.metrics.get("memory")
        if memory:
            detail = (memory.detail or "").replace(" is in use", "") if memory.available else (memory.detail or "")
            # The figure is the bare percentage, so it is never cut short in a narrow tile; "used" moves to the note beside the amounts.
            value = (memory.value or "Unavailable"); short = value.removesuffix(" used")
            self.tiles["memory"].show(short, ("used, " + detail) if short != value and detail else detail, not memory.available)
        for ring, key, what in ((self.cpu_ring, "cpu", "of the processor is in use"), (self.memory_ring, "memory", "of memory is in use")):
            points = self.history.values(key); now = points[-1][1] if points else None
            ring.set_fraction(None if now is None else now / 100, "" if now is None else f"{now:.0f}% {what}", tone_for(now))
        self.network_spark.set_points(self.history.values("download"))
        if r.storage is not None:
            if r.storage.used_percent is None:
                self.tiles["storage"].show("Unavailable", r.storage.detail, True); self.drive_meter.set_fraction(None)
            else:
                self.tiles["storage"].show(f"{r.storage.used_percent:.0f}%", f"used, {format_bytes(r.storage.available_bytes)} free of {format_bytes(r.storage.total_bytes)}")
                self.drive_meter.set_fraction(r.storage.used_percent / 100, f"{r.storage.used_percent:.0f}% of the main drive is used", tone_for(r.storage.used_percent))
        if r.batteries is not None:
            battery = r.batteries[0] if r.batteries else None
            if battery is None:
                self.tiles["battery"].show("No battery", "None reported by this computer", True); self.battery_meter.set_fraction(None)
            elif battery.percentage is None:
                self.tiles["battery"].show("Unavailable", battery.status or "", True); self.battery_meter.set_fraction(None)
            else:
                self.tiles["battery"].show(f"{battery.percentage}%", battery.status or "")
                self.battery_meter.set_fraction(battery.percentage / 100, f"Charge {battery.percentage}%", tone_for(battery.percentage, warn=30, bad=15, low_is_bad=True))
        if r.network is not None:
            current = next((item for item in r.network.interfaces if item.name == r.network.default_interface), None)
            if current is None or not current.connected:
                self.tiles["network"].show("Offline", "No default connection", True)
            else:
                name = current.ssid or current.interface_type or current.name  # "Ethernet" reads better than "Wired connection 1"
                self.tiles["network"].show(format_rate(r.download) if r.download is not None else "Measuring…", f"Upload {format_rate(r.upload)} · {name}" if r.upload is not None else name)

        parts = r.part_temperatures
        if parts is not None:
            processor = next(((value, limit) for name, value, limit in parts if name == "Processor"), None)
            if processor is None:
                self.tiles["temperature"].show("Unavailable", "No processor sensor found", True); self.temperature_ring.set_fraction(None)
            else:
                value, limit = processor; top = limit or 100.0
                self.tiles["temperature"].show(f"{value:.0f} °C", f"Limit {top:.0f} °C" if limit else "Processor")
                self.temperature_ring.set_fraction(min(value / top, 1.0), f"{value:.0f} °C of {top:.0f} °C", tone_for(value * 100 / top, warn=HOT_MARGIN_PERCENT, bad=95))
        if "gpu" in self.tile_order:
            gpu = r.gpu
            if gpu is None: self.tiles["gpu"].show("No card", "No graphics card found", True); self.gpu_ring.set_fraction(None)
            elif gpu.asleep: self.tiles["gpu"].show("Asleep", f"{gpu.maker} · saving power"); self.gpu_ring.set_fraction(0.0, "Asleep")
            elif gpu.busy is None: self.tiles["gpu"].show("Measuring…", gpu.maker); self.gpu_ring.set_fraction(None)
            else: self.tiles["gpu"].show(f"{gpu.busy:.0f}%", f"{gpu.maker} · busy"); self.gpu_ring.set_fraction(gpu.busy / 100, f"{gpu.busy:.0f}% busy", tone_for(gpu.busy))

    def _show_activity(self) -> None:
        hours = self._range_hours()
        if hours == 0 or self._saved_minutes is None:
            self.activity_chart.max_gap = MAX_GAP_SECONDS
            self.activity_window.set_label(self.history.window_label())
            self.activity_chart.set_series([("CPU", "series1", self.history.values("cpu")), ("Memory", "series2", self.history.values("memory"))])
            self.activity_caption.set_label(activity_caption(self.history))
            return
        minutes = self._saved_minutes
        self.activity_chart.max_gap = HISTORY_GAP_SECONDS
        self.activity_window.set_label("Saved history · per minute")
        now = datetime.now()
        self.activity_chart.set_series([("CPU", "series1", [(item.at, item.cpu_average) for item in minutes]),
                                        ("Memory", "series2", [(item.at, item.memory_average) for item in minutes])],
                                       window=(now - timedelta(hours=hours), now))
        self.activity_caption.set_label(history_caption(minutes, hours))

    def _show_attention(self, r: DashboardReadings) -> None:
        if r.storage is None and r.batteries is None:
            return  # Nothing measured yet; keep the loading heading.
        failed = r.service_counts.get("failed") if r.service_counts else None
        update_check = self.check_results()[0]
        firmware, _cleanup, new_fedora = self.maintenance_results()
        items = attention_items(r.storage, r.batteries or (), r.budget, r.budget_network, failed, r.budget_connected, load_settings(), update_check, self.disk_results(),
                                r.restart_packages, r.offline_pending, firmware, new_fedora, hot_parts(r.part_temperatures or ()), r.memory, self._backup_reminder())
        self._attention_calls = getattr(self, "_attention_calls", 0) + 1
        if items != getattr(self, "_attention_shown", None) or self._attention_calls % 150 == 0:  # on a change, and every few minutes for the reminders that repeat
            self.on_attention(items)
        if items != getattr(self, "_attention_shown", None):  # rebuilt only when something changed, so focus stays put
            self._attention_shown = items
            child = self.attention_list.get_first_child()
            while child:
                following = child.get_next_sibling(); self.attention_list.remove(child); child = following
            for item in items: self.attention_list.append(self._attention_row(item))
        has_items = bool(items)
        self.attention_list.set_visible(has_items); self.attention_note.set_visible(has_items)
        for name, on in (("health-attention", has_items), ("health-good", not has_items)):
            (self.attention_heading.add_css_class if on else self.attention_heading.remove_css_class)(name)
        if has_items:
            self.attention_icon.set_from_icon_name("dialog-warning-symbolic")
            self.attention_title.set_label(f"{len(items)} thing{'s' if len(items) != 1 else ''} may need attention")
        else:
            self.attention_icon.set_from_icon_name("object-select-symbolic")
            self.attention_title.set_label("Nothing needs attention right now")

    def _attention_row(self, item: AttentionItem) -> Adw.ActionRow:
        row = self._link_row(item.page, item.icon_name, item.title, item.detail); row.add_css_class("attention-row")
        return row

    def _show_quick(self, r: DashboardReadings) -> None:
        if r.service_counts is not None:
            counts = r.service_counts
            self.quick_rows["services"].set_subtitle(f"{counts.get('running', 0)} running · {counts.get('failed', 0)} failed")
            self.quick_rows["services"].state_dot.set_tone(services_tone(counts))
        if r.thermals is not None: self.quick_rows["sensors"].set_subtitle(sensors_summary(r.thermals))
        if r.part_temperatures is not None: self.quick_rows["sensors"].state_dot.set_tone(sensors_tone(r.part_temperatures))

    def _power_value(self, key: str, figure: str | None, words: str) -> None:
        """A figure is shown large. Words in its place ("Not charging", "Not reported") are shown smaller, so they fit the
        same column whole instead of being cut or pushing the card wider."""
        label = self.power_values[key]; label.set_label(figure if figure is not None else words); label.set_tooltip_text(label.get_label())
        if figure is None and len(words) > 1: label.add_css_class("value-words")
        else: label.remove_css_class("value-words")

    def _show_power(self, r: DashboardReadings) -> None:
        battery = r.battery_power
        self._power_reads = getattr(self, "_power_reads", 0) + 1  # RAPL needs two readings before it gives watts
        drawing = battery is not None and battery.watts is not None and battery.status == "Discharging"
        self._power_value("processor", f"{r.package_watts:.1f} W" if r.package_watts is not None else None, "Measuring…" if self._power_reads < 2 else ("Not allowed" if self._sensors.power_locked() else "Not reported"))
        self._power_value("battery", f"{battery.watts:.1f} W" if drawing else None, battery_draw_words(battery))
        self._power_value("left", power_duration(battery.hours) if drawing and battery.hours else None, "—")
        self.power_spark.set_points(list(self.power_history))
        self.power_caption.set_label(power_caption(r.package_watts, battery))

    def _show_changes(self, r: DashboardReadings) -> None:
        if r.changes is None: return
        rows = change_rows(r.changes[:CHANGE_ROWS], datetime.now())
        if rows == getattr(self, "_changes_shown", None): return
        self._changes_shown = rows
        child = self.changes_list.get_first_child()
        while child:
            following = child.get_next_sibling(); self.changes_list.remove(child); child = following
        for title, subtitle, ok in rows:
            row = Adw.ActionRow(title=esc(title), subtitle=esc(subtitle)); row.set_title_lines(1); row.set_subtitle_lines(1)
            row.add_prefix(Gtk.Image.new_from_icon_name("object-select-symbolic" if ok else "dialog-warning-symbolic"))
            self.changes_list.append(row)
        self.changes_list.set_visible(bool(rows))
        self.changes_caption.set_label("The newest software changes on this computer, from dnf's local history." if rows else "No package changes are recorded yet.")

    def _show_memory(self, r: DashboardReadings) -> None:
        memory = r.memory
        self.memory_caption.set_label(memory_caption(memory))
        if memory is None: return
        parts = [("Used by apps", memory.apps, tone_for(memory.apps * 100 / memory.total if memory.total else None) or "good"), ("Cache (reclaimable)", memory.cache, "muted1"), ("Free", memory.free, None)]
        self.memory_bar.set_parts(parts, memory.total, format_bytes)
        self.memory_legend.set_parts([(label, role, f"{format_memory(value)} · {value * 100 / memory.total:.0f}%") for label, value, role in parts])
        users = r.memory_users or []
        self.memory_users_title.set_visible(bool(users)); self.memory_users_rows.set_visible(bool(users))
        if users and users != getattr(self, "_memory_users_shown", None):  # rebuilt only when the list changes
            self._memory_users_shown = users; largest = users[0][1]
            self.memory_users_rows.set_rows([(name, value / largest, format_memory(value), f"{name}: {format_memory(value)} of memory only it uses") for name, value in users])

    def _show_temperatures(self, r: DashboardReadings) -> None:
        if r.part_temperatures:  # one row per part (processor, graphics, drive…), each against its own limit
            scale = max([100.0] + [min(limit, 130.0) for _name, _value, limit in r.part_temperatures if limit])
            rows = []
            for name, value, limit in r.part_temperatures[:TOP_ROWS]:
                near = limit is not None and value >= limit - HOT_MARGIN
                figure = f"{value:.0f} °C" + (" · near its limit" if near else "")
                # Colour says how near the part is to its own limit (or, where it reports none, to 100 °C): the figure says the same in words.
                room = (limit if limit is not None else 100.0) - value
                tone = "bad" if room <= HOT_MARGIN else "warn" if room <= 2.5 * HOT_MARGIN else "good"
                rows.append((name, value / scale, figure, f"{name} · {value:.1f} °C" + (f" · limit {limit:.0f} °C" if limit else " · no limit reported"), tone))
            self.temperature_rows.set_rows(rows); self.temperature_caption.set_label(part_temperature_caption(r.part_temperatures))
            return
        if r.thermals is None: return
        readings = [(reading.name, reading.celsius) for reading in r.thermals]
        rows = [(label, value / 100, f"{value:.0f} °C", f"{label} ({name}) · {value:.1f} °C", "bad" if value >= 90 else "warn" if value >= 75 else "good")
                for label, value, name in ranked_sensor_rows(readings)[:TOP_ROWS]]
        self.temperature_rows.set_rows(rows)
        self.temperature_caption.set_label(temperature_caption(readings))

    def _show_processes(self, r: DashboardReadings) -> None:
        if r.processes is None: return
        scale = max([100.0] + [item.cpu_percent for item in r.processes])
        self.process_rows.set_rows([(item.name, item.cpu_percent / scale, f"{item.cpu_percent:.0f}%",
                                     f"{item.name} (PID {item.pid}) · {item.cpu_percent:.1f}% CPU · {format_memory(item.memory_bytes)} memory") for item in r.processes])
        self.process_caption.set_label(process_caption(r.processes))

    def _show_wifi(self, r: DashboardReadings) -> None:
        if r.wifi_days is None:
            self.wifi_meta.set_label(""); self.wifi_chart.set_days([])
            self.wifi_caption.set_label("Turn on local tracking on the Network page to see the data used each day here.")
            return
        self.wifi_meta.set_label(f"{r.wifi_network} · last {WIFI_DAYS} days" if r.wifi_network else f"Last {WIFI_DAYS} days")
        reference = ("Daily allowance", r.wifi_daily_limit) if r.wifi_daily_limit else None
        self.wifi_chart.set_days(r.wifi_days, reference)
        self.wifi_caption.set_label(wifi_caption(r.wifi_days, r.wifi_network) + " Hollow ticks are days with no record.")

    def checks_started(self) -> None:
        """The app's own check at opening is running: say so instead of "Not checked"."""
        self._checking = True
        self.checks_note.set_label(OPENING_CHECKS_NOTE)
        self._show_checks()

    def _show_checks(self) -> None:
        results = dict(zip(("updates", "startup", "diagnostics"), self.check_results()))
        summaries = {"updates": updates_summary, "startup": startup_summary, "diagnostics": journal_summary}
        checking = getattr(self, "_checking", False)
        for key, result in results.items():
            self.quick_rows[key].set_subtitle("Checking…" if checking and result is None else summaries[key](result))
        if checking and all(result is not None for result in results.values()): self._checking = False
        firmware, cleanup, _new_fedora = self.maintenance_results()
        self.quick_rows["disk_health"].set_subtitle("Checking…" if checking and self.disk_results() is None else disk_summary(self.disk_results()))
        self.quick_rows["firmware"].set_subtitle("Checking…" if checking and firmware is None else firmware_summary(None if firmware is None else (firmware, "")))
        self.quick_rows["cleanup"].set_subtitle(CLEANUP_WAITING if getattr(self, "cleanup_held", False) and cleanup is None else "Measuring…" if checking and cleanup is None else cleanup_summary(cleanup))
        tones = {"updates": updates_tone(results["updates"]), "startup": startup_tone(results["startup"]), "diagnostics": journal_tone(results["diagnostics"]),
                 "disk_health": disk_tone(self.disk_results()), "firmware": firmware_tone(firmware),
                 "cleanup": cleanup_tone(cleanup, self._readings.storage.used_percent if self._readings.storage is not None else None)}
        for key, tone in tones.items(): self.quick_rows[key].state_dot.set_tone(tone)
        if self._readings.storage is not None or self._readings.batteries is not None: self._show_attention(self._readings)

    def _show_system(self, r: DashboardReadings) -> None:
        self.system_line.set_label(system_strip(r, datetime.now()))
