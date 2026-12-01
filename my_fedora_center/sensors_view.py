"""Sensors: the readings that matter, grouped by kind, then every reading for reference.

Four summary tiles (warmest part, processor power, clock, graphics), temperatures as bars on one
shared scale with the minimum–maximum band and each device's limit, processor power split into
its parts, a column per CPU clock, and "All readings" with every sensor, grouped by device.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib, Gtk, Pango

from my_fedora_center.activity_store import ActivityStore
from my_fedora_center.charts import ClockBars, LegendList, MeterList, RangeMeter, SegmentedBar, Sparkline, TimeSeriesChart
from my_fedora_center.dashboard_view import StatTile
from my_fedora_center.design_system import CardRow, LoadingBody, make_page_header, PAGE_SIDE_MARGIN, LabeledButton, make_caption, make_insight_card, make_insight_meta, make_page_container
from my_fedora_center.monitoring import RepeatingTimer
from my_fedora_center import power_access
from my_fedora_center.task_panel import TaskPanel, confirm
from my_fedora_center.sensors import Device, MinMax, Overview, Reading, SensorCollector, format_value, headroom, near_limit, organize, temperature_scale

INTERVAL_SECONDS = 2
HISTORY = 60
COLUMNS = ("Sensor", "Value", "Min", "Max", "Limit")
POWER_ROLES = {"Cores": "good", "Integrated graphics and uncore": "muted1", "Rest of the package": None}


def temperature_caption(overview: Overview) -> str:
    readings = [(name, reading, headroom(reading)) for name, reading in overview.temperatures]
    close = [(name, left) for name, _reading, left in readings if left is not None and left <= RangeMeter.WARN_MARGIN]
    if close:
        name, left = min(close, key=lambda item: item[1])
        return f"{name} is {'at or above' if left <= 0 else f'within {left:.0f} °C of'} its limit. Brief peaks under load are normal; a reading that stays there is worth checking."
    limited = [left for _name, _reading, left in readings if left is not None]
    if limited: return f"Every part with a known limit is at least {min(limited):.0f} °C below it."
    return "These parts do not report a limit, so only the readings are shown."


def clock_caption(clocks: tuple[Reading, ...]) -> str:
    values = [(reading.label, reading.value) for reading in clocks if reading.value is not None]
    if not values: return ""
    fastest = max(values, key=lambda item: item[1]); average = sum(value for _name, value in values) / len(values)
    return f"Average {average / 1000:.2f} GHz; {fastest[0]} is fastest at {fastest[1] / 1000:.2f} GHz. Each CPU changes speed many times a second to save power."


def _clear(widget: Gtk.Widget) -> None:
    child = widget.get_first_child()
    while child: following = child.get_next_sibling(); widget.remove(child); child = following


def _flow(max_per_line: int, min_per_line: int = 1) -> CardRow:
    """Tiles or cards side by side, equal in height, as many per line as the width allows."""
    return CardRow(max_per_line, least_width=190 if max_per_line > 2 else 340)


def _add(flow: CardRow, widget: Gtk.Widget) -> None:
    flow.append(widget)


class SensorsView(Gtk.ScrolledWindow):
    def __init__(self, collector: SensorCollector | None = None) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.collector = collector or SensorCollector(); self.extremes = MinMax(); self._busy = False
        self._monitor = RepeatingTimer(GLib.timeout_add_seconds, GLib.source_remove)
        self.history = {key: deque(maxlen=HISTORY) for key in ("warmest", "power", "clock", "graphics")}
        self._built_in_chip: str | None = None   # the name of graphics built into the processor, read once in the background
        def read_chip() -> None:
            try:
                from my_fedora_center.hardware import HardwareCollector
                gpus = HardwareCollector().gpus()
                chip = next((gpu for gpu in gpus if gpu.vendor == "Intel"), gpus[0] if len(gpus) == 1 else None)
                if chip is not None: self._built_in_chip = (chip.model or f"{chip.vendor} graphics").replace(" Graphics", "")
            except Exception:
                pass   # the tile then says "Built-in", which is still true
        threading.Thread(target=read_chip, daemon=True).start()
        self._temperature_keys: tuple = (); self._meters: dict[str, tuple[RangeMeter, Gtk.Label, Gtk.Label]] = {}
        self._all_layout: tuple = (); self._cells: dict[str, tuple[Gtk.Label, Gtk.Label, Gtk.Label]] = {}
        container = make_page_container(); self.set_child(container)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); container.set_child(content)
        content.append(make_page_header("Sensors", "Temperatures, power and clock speeds, updated every 2 seconds while this page is open. Lowest and highest cover the time since it opened."))
        self.reset_button = LabeledButton("Reset Min/Max", "edit-clear-symbolic"); self.reset_button.connect("clicked", self._reset); self.header_action = self.reset_button
        self.status = Gtk.Label(label="Reading sensors…", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)

        # Summary tiles
        self.sparks = {"warmest": Sparkline(), "power": Sparkline(maximum=None, formatter=lambda value: f"{value:.1f} W"),
                       "clock": Sparkline(maximum=None, formatter=lambda value: f"{value / 1000:.2f} GHz"), "graphics": Sparkline()}
        self.tiles = {"warmest": StatTile("weather-clear-symbolic", "Warmest part", self.sparks["warmest"]),
                      "power": StatTile("power-profile-performance-symbolic", "Processor power", self.sparks["power"]),
                      "clock": StatTile("application-x-firmware-symbolic", "Average clock", self.sparks["clock"]),
                      "graphics": StatTile("video-display-symbolic", "Graphics", self.sparks["graphics"])}
        tiles = _flow(4, 2)
        for tile in self.tiles.values(): _add(tiles, tile)
        content.append(tiles)

        # Temperatures
        self.temperature_meta = make_insight_meta("0–100 °C")
        self.temperature_card = make_insight_card("Temperatures", self.temperature_meta)
        key = Gtk.Label(label="Bar: now · faint band: lowest to highest · tick: the part's own limit", xalign=0, wrap=True); key.add_css_class("legend-label"); self.temperature_card.append(key)
        self.temperature_grid = Gtk.Grid(column_spacing=14, row_spacing=8); self.temperature_card.append(self.temperature_grid)
        self.temperature_caption = make_caption(); self.temperature_card.append(self.temperature_caption)
        content.append(self.temperature_card)

        # The processor's temperature over the last day or week, from the saved per-minute history: is it hot now, or always?
        self.history_range = Gtk.DropDown.new_from_strings(["Last 24 hours", "Last 7 days"]); self.history_range.set_valign(Gtk.Align.CENTER)
        self.history_range.update_property([Gtk.AccessibleProperty.LABEL], ["Temperature history time range"])
        self.history_range.connect("notify::selected", lambda *_args: self._load_history())
        self.history_card = make_insight_card("Processor temperature over time", self.history_range)
        self.history_chart = TimeSeriesChart(maximum=100.0, formatter=lambda value: f"{value:.0f} °C", height=200); self.history_chart.max_gap = 180
        self.history_card.append(self.history_chart)
        self.history_caption = make_caption("Reading the saved history…"); self.history_card.append(self.history_caption)
        content.append(self.history_card)

        # Power and clocks side by side
        pair = _flow(2); content.append(pair)
        self.power_card = make_insight_card("Processor power", make_insight_meta("Intel RAPL"))
        self.power_value = Gtk.Label(label="…", xalign=0); self.power_value.add_css_class("metric-summary-value"); self.power_card.append(self.power_value)
        self.power_bar = SegmentedBar(); self.power_card.append(self.power_bar)
        self.power_legend = LegendList(); self.power_card.append(self.power_legend)
        self.other_power = MeterList(); self.power_card.append(self.other_power)
        self.power_caption = make_caption("The package is the processor chip. A separate graphics card reports its own power, shown underneath on its own scale.")
        self.power_card.append(self.power_caption)
        # Shown only where Linux keeps the figure for administrators: one step, with the password, that opens it; and the way back.
        self.power_allow = LabeledButton("Show Processor Power…", "changes-allow-symbolic"); self.power_allow.set_halign(Gtk.Align.START); self.power_allow.set_visible(False)
        self.power_allow.connect("clicked", self._ask_power_on); self.power_card.append(self.power_allow)
        self.power_close = Gtk.Button(label="Stop Showing Processor Power…", halign=Gtk.Align.START); self.power_close.add_css_class("flat"); self.power_close.set_visible(False)
        self.power_close.set_tooltip_text("Removes the rule this app wrote, so only an administrator can read processor power again")
        self.power_close.connect("clicked", self._ask_power_off); self.power_card.append(self.power_close)
        self.power_task = TaskPanel(); self.power_card.append(self.power_task)
        _add(pair, self.power_card)
        self.clock_meta = make_insight_meta("MHz")
        self.clock_card = make_insight_card("Clock speed per CPU", self.clock_meta)
        self.clock_bars = ClockBars(); self.clock_card.append(self.clock_bars)
        self.clock_caption = make_caption(); self.clock_card.append(self.clock_caption); _add(pair, self.clock_card)
        self.fan_card = make_insight_card("Fans", make_insight_meta("RPM")); self.fan_rows = MeterList(); self.fan_card.append(self.fan_rows)
        self.fan_card.set_visible(False); content.append(self.fan_card)

        # Everything, for reference
        self.all_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); self.all_box.set_margin_top(10)
        self.all_expander = Gtk.Expander(label="All readings", child=self.all_box); self.all_expander.add_css_class("section-heading")
        content.append(self.all_expander)
        content.append(make_caption("Sensor names come from the drivers and are not always documented. A sleeping device is not read, so it is not woken up. A zone reading 0 °C is shown as Off."))
        self.loading = LoadingBody(content, self.status, (3, 6, 4))   # grey cards hold the page's place until its first figures arrive

    # ---- lifecycle ----------------------------------------------------------------------------
    def set_active(self, active: bool) -> None:
        if active: self._monitor.start(INTERVAL_SECONDS, self.refresh); self.refresh(); self._load_history()
        else: self._monitor.stop()

    def _load_history(self) -> None:
        hours = (24, 24 * 7)[self.history_range.get_selected()]
        def work():
            try:
                store = ActivityStore()
                try: minutes = store.since(datetime.now() - timedelta(hours=hours))
                finally: store.close()
            except Exception:  # an unreadable store shows as "no history", never as an error on a live page
                minutes = []
            GLib.idle_add(self._show_history, hours, minutes)
        threading.Thread(target=work, daemon=True).start()

    def _show_history(self, hours: int, minutes: list) -> bool:
        if hours != (24, 24 * 7)[self.history_range.get_selected()]: return GLib.SOURCE_REMOVE  # the range changed meanwhile
        points = [(minute.at, minute.temperature_average) for minute in minutes if minute.temperature_average is not None]
        now = datetime.now()
        self.history_chart.set_series([("Processor", "level", points)], window=(now - timedelta(hours=hours), now))
        if not points:
            self.history_caption.set_label("No temperature history yet. It is saved once a minute while the Dashboard is open, or all the time with background recording on in Settings.")
        else:
            peak_at, peak = max(((minute.at, minute.temperature_peak) for minute in minutes if minute.temperature_peak is not None), key=lambda item: item[1])
            average = sum(value for _at, value in points) / len(points)
            self.history_caption.set_label(f"Averaged {average:.0f} °C over {len(points)} recorded minute{'s' if len(points) != 1 else ''}; the highest was {peak:.0f} °C on {peak_at:%a %H:%M}. "
                                           "The thin, faint stretches are times with no record.")
        return GLib.SOURCE_REMOVE

    def refresh(self) -> None:
        if self._busy: return
        self._busy = True
        def work():
            try: devices = self.collector.sample()
            except OSError: devices = []
            GLib.idle_add(self._show, devices)
        threading.Thread(target=work, daemon=True).start()

    def _reset(self, *_args) -> None:
        self.extremes.reset()
        for series in self.history.values(): series.clear()
        self.refresh()

    # ---- display ----------------------------------------------------------------------------
    def _show(self, devices: list[Device]) -> bool:
        self._busy = False; self.loading.done()
        self.extremes.add(devices)
        self.status.set_visible(not devices)
        if not devices: self.status.set_label("No sensors were found."); return GLib.SOURCE_REMOVE
        overview = organize(devices); now = datetime.now()
        self._show_tiles(overview, now)
        self._show_temperatures(overview)
        self._show_power(overview)
        self._show_clocks(overview)
        self._show_fans(overview)
        self._show_all(devices)
        return GLib.SOURCE_REMOVE

    def _record(self, key: str, value: float | None, now: datetime) -> None:
        if value is not None: self.history[key].append((now, value))
        self.sparks[key].set_points(list(self.history[key]))

    def _show_tiles(self, overview: Overview, now: datetime) -> None:
        warmest = max(overview.temperatures, key=lambda item: item[1].value, default=None)
        if warmest:
            left = headroom(warmest[1])
            self.tiles["warmest"].show(f"{warmest[1].value:.0f} °C", warmest[0] + (f" · {left:.0f} °C below its limit" if left is not None and left > 0 else ""))
        else:
            self.tiles["warmest"].show("Unavailable", "No temperature sensor", True)
        self._record("warmest", warmest[1].value if warmest else None, now)
        package = overview.package
        if package and package.value is not None:
            low, high = self.extremes.low.get(package.key), self.extremes.high.get(package.key)
            self.tiles["power"].show(f"{package.value:.1f} W", f"Lowest {low:.1f} W · highest {high:.1f} W" if low is not None else "")
        else:
            locked = package is None and self.collector.power_locked()
            self.tiles["power"].show("Measuring…" if package else ("Not allowed" if locked else "Unavailable"), "" if package else ("Fedora lets only an administrator read it" if locked else "This processor does not report power"), package is None)
        self._record("power", package.value if package else None, now)
        clocks = [reading.value for reading in overview.clocks if reading.value is not None]
        top = max((reading.high for reading in overview.clocks if reading.high), default=None)
        average = sum(clocks) / len(clocks) if clocks else None
        self.tiles["clock"].show(f"{average / 1000:.2f} GHz" if average else "Unavailable",
                                 f"{len(clocks)} CPUs" + (f" · up to {top / 1000:.1f} GHz" if top else ""), average is None)
        self.sparks["clock"].maximum = top
        self._record("clock", average, now)
        if overview.gpu:
            name, reading = overview.gpu
            watts = next((item.value for _n, item in overview.other_power if item.value is not None), None)
            self.tiles["graphics"].show(f"{reading.value:.0f} °C", name + (f" · {watts:.1f} W" if watts is not None else ""))
            self._record("graphics", reading.value, now)
        elif overview.gpu_asleep:
            self.tiles["graphics"].show("Asleep", f"{overview.gpu_asleep}: not read, so it stays asleep"); self._record("graphics", None, now)
        else:
            # Graphics built into the processor have no sensor of their own: the chip is named, and where its heat is read.
            self.tiles["graphics"].show(self._built_in_chip or "Built-in", "Built into the processor; its heat is the CPU package's"); self._record("graphics", None, now)

    def _show_temperatures(self, overview: Overview) -> None:
        scale = temperature_scale(overview.temperatures)
        self.temperature_meta.set_label(f"0–{scale:.0f} °C, one scale for every part")
        keys = tuple(reading.key for _name, reading in overview.temperatures)
        if keys != self._temperature_keys:
            _clear(self.temperature_grid); self._meters = {}; self._temperature_keys = keys
            for row, (name, reading) in enumerate(overview.temperatures):
                label = Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=22); label.add_css_class("meter-name"); label.set_tooltip_text(name)
                meter = RangeMeter(); meter.set_valign(Gtk.Align.CENTER)
                value = Gtk.Label(xalign=1, width_chars=7); value.add_css_class("meter-figure")
                span = Gtk.Label(xalign=1, width_chars=9); span.add_css_class("metric-detail")
                for column, widget in enumerate((label, meter, value, span)): self.temperature_grid.attach(widget, column, row, 1, 1)
                self._meters[reading.key] = (meter, value, span)
        for name, reading in overview.temperatures:
            meter, value, span = self._meters[reading.key]
            low, high = self.extremes.low.get(reading.key), self.extremes.high.get(reading.key)
            meter.set_reading(reading.value, low, high, reading.critical or reading.high, scale)
            close = meter.warn() and not near_limit(reading)
            value.set_label(("⚠ " if near_limit(reading) else "") + f"{reading.value:.0f} °C" + (" ▲" if close else ""))
            value.set_tooltip_text("At or above its limit" if near_limit(reading) else f"Within {RangeMeter.WARN_MARGIN:.0f} °C of its limit" if close else None)
            span.set_label(f"{low:.0f}–{high:.0f}" if low is not None and high is not None else "")
            span.set_tooltip_text("Lowest and highest since this page opened")
        self.temperature_caption.set_label(temperature_caption(overview))
        self.temperature_card.set_visible(bool(overview.temperatures))

    def _show_power(self, overview: Overview) -> None:
        package = overview.package
        locked = package is None and self.collector.power_locked()
        self.power_card.set_visible(package is not None or bool(overview.other_power) or locked or self.power_task.running)
        self.power_allow.set_visible(locked and not self.power_task.running)
        self.power_close.set_visible(package is not None and power_access.rule_installed() and not self.power_task.running)
        self.power_caption.set_visible(package is not None or bool(overview.other_power))
        if package is not None and package.value is not None:
            self.power_value.set_label(f"{package.value:.2f} W for the processor package")
            parts = [(name, value, POWER_ROLES.get(name)) for name, value in overview.power_parts]
            self.power_bar.set_parts([(name, value, role) for name, value, role in parts], max(package.value, sum(v for _n, v, _r in parts)),
                                     lambda value: f"{value:.2f} W")
            self.power_legend.set_parts([(name, role, f"{value:.2f} W") for name, value, role in parts])
        else:
            self.power_value.set_label("Measuring…" if package else ("Fedora lets only an administrator read the processor's power" if self.collector.power_locked() else "The processor does not report its power"))
        others = [(name, reading.value) for name, reading in overview.other_power if reading.value is not None]
        top = max([value for _n, value in others] + [package.value if package and package.value else 0, 1.0])
        self.other_power.set_rows([(name, value / top, f"{value:.2f} W", f"{name}: {value:.2f} W") for name, value in others])
        self.other_power.set_visible(bool(others))

    def _ask_power_on(self, *_args: object) -> None:
        if self.power_task.running: return
        confirm(self, "Show processor power?", power_access.ENABLE_QUESTION, "Turn On",
                lambda: (self.power_allow.set_visible(False), self.power_task.run("Opening processor power", [power_access.enable_step()], lambda _result: self.refresh(), "processor-power.log")))

    def _ask_power_off(self, *_args: object) -> None:
        if self.power_task.running: return
        confirm(self, "Stop showing processor power?", power_access.DISABLE_QUESTION, "Turn Off",
                lambda: (self.power_close.set_visible(False), self.power_task.run("Closing processor power", [power_access.disable_step()], lambda _result: self.refresh(), "processor-power.log")))

    def _show_clocks(self, overview: Overview) -> None:
        values = [(reading.label, reading.value) for reading in overview.clocks if reading.value is not None]
        top = max((reading.high for reading in overview.clocks if reading.high), default=max((v for _n, v in values), default=1.0))
        self.clock_bars.set_values(values, top)
        self.clock_meta.set_label(f"0–{top:,.0f} MHz")
        self.clock_caption.set_label(clock_caption(overview.clocks))
        self.clock_card.set_visible(bool(values))

    def _show_fans(self, overview: Overview) -> None:
        fans = [(name, reading.value, reading.high) for name, reading in overview.fans]
        top = max([high or value for _n, value, high in fans] + [1.0])
        # A fan at 0 RPM is not broken: laptops stop it while the computer is cool. The figure says so in words.
        self.fan_rows.set_rows([(name, value / top, f"{value:,.0f} RPM" if value else "Not spinning",
                                 f"{name}: {value:,.0f} RPM" if value else f"{name}: not spinning; it starts when the computer warms up") for name, value, _high in fans])
        self.fan_card.set_visible(bool(fans))

    # ---- all readings ------------------------------------------------------------------------
    def _show_all(self, devices: list[Device]) -> None:
        count = sum(len(device.readings) for device in devices)
        self.all_expander.set_label(f"All readings ({count} sensors on {len(devices)} devices)")
        layout = tuple((device.key, device.note, tuple(reading.key for reading in device.readings)) for device in devices)
        if layout != self._all_layout: self._build_all(devices); self._all_layout = layout
        for device in devices:
            for reading in device.readings: self._update_cell(reading)

    def _build_all(self, devices: list[Device]) -> None:
        _clear(self.all_box); self._cells = {}
        for device in devices:
            card = make_insight_card(device.name, make_insight_meta(device.detail) if device.detail else None)
            if device.note:
                card.append(make_caption(device.note))
            else:
                grid = Gtk.Grid(column_spacing=18, row_spacing=4); card.append(grid)
                for column, heading in enumerate(COLUMNS):
                    label = Gtk.Label(label=heading, xalign=0 if column == 0 else 1); label.add_css_class("metric-label"); grid.attach(label, column, 0, 1, 1)
                for row, reading in enumerate(device.readings, start=1):
                    name = Gtk.Label(label=reading.label, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END); name.set_tooltip_text(f"{reading.label} ({reading.kind})")
                    grid.attach(name, 0, row, 1, 1)
                    cells = []
                    for column in (1, 2, 3):
                        cell = Gtk.Label(xalign=1); cell.add_css_class("numeric-cell"); grid.attach(cell, column, row, 1, 1); cells.append(cell)
                    limit = reading.critical if reading.critical else reading.high
                    limit_label = Gtk.Label(label=format_value(limit, reading.unit) if limit else "—", xalign=1); limit_label.add_css_class("metric-detail"); grid.attach(limit_label, 4, row, 1, 1)
                    self._cells[reading.key] = tuple(cells)
            self.all_box.append(card)

    def _update_cell(self, reading: Reading) -> None:
        cells = self._cells.get(reading.key)
        if not cells: return
        value, low, high = cells
        warn = near_limit(reading)
        off = reading.kind == "temperature" and reading.value is not None and reading.value <= 0  # a zone that is switched off
        value.set_label(("⚠ " if warn else "") + ("Off" if off else format_value(reading.value, reading.unit)))
        (value.add_css_class if warn else value.remove_css_class)("unavailable")
        low.set_label(format_value(self.extremes.low.get(reading.key), reading.unit) if reading.key in self.extremes.low else "…")
        high.set_label(format_value(self.extremes.high.get(reading.key), reading.unit) if reading.key in self.extremes.high else "…")
        value.update_property([Gtk.AccessibleProperty.LABEL], [f"{reading.label}: {value.get_label()}" + (", at or above its limit" if warn else "")])
