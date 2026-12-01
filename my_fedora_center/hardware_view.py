"""Read-only Hardware & Battery page."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import math
import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, GObject, Gtk

from my_fedora_center.hardware import HardwareCollector, HardwareSnapshot
from my_fedora_center.collectors import SystemCollector
from my_fedora_center.monitoring import RepeatingTimer
from my_fedora_center.charts import LegendList, MeterBar, MeterList, SegmentedBar, tone_for
from my_fedora_center.dashboard_insights import ranked_sensor_rows, read_memory_breakdown, temperature_caption, sensor_name
from my_fedora_center.storage_cleanup import format_memory
from my_fedora_center.design_system import CardRow, LoadingBody, make_page_header, PAGE_SIDE_MARGIN, make_caption, make_insight_meta, make_page_container, LabeledButton, make_detail_expander, make_surface_card, percentage_of




THERMAL_ROWS = 6


def battery_health_note(health: float | None) -> str:
    """What the health figure means for the person, in one sentence."""
    if health is None: return "The battery does not report how much it can still hold."
    if health >= 80: return "Good: it holds nearly as much as when it was new."
    if health >= 50: return "Worn: it holds noticeably less than when new, so it runs for a shorter time."
    return "Heavily worn: it holds less than half of what it did when new. Consider replacing it."


def battery_parts(design: int | None, full: int | None, percent: int | None) -> list[tuple[str, int, str | None]]:
    """The design capacity split three ways: charged now, room left to charge, lost to wear. Empty when the battery does not
    report its capacities (or reports more than it was designed for, as new batteries sometimes do)."""
    if not design or full is None or percent is None or full > design or full <= 0: return []
    charged = round(full * max(0, min(100, percent)) / 100)
    worn = (design - full) / design if design else 0   # lost to wear: red when more than half is gone, orange past a fifth
    return [("Charged now", charged, "good"), ("Room left to charge", full - charged, None), ("Lost to wear", design - full, "bad" if worn > 0.5 else "warn" if worn > 0.2 else "muted1")]


def battery_capacity(value: int | None, unit: str | None) -> str:
    """The kernel reports micro-units (µWh or µAh); people read Wh or mAh."""
    if value is None: return "Unavailable"
    if unit == "uWh": return f"{value / 1_000_000:.1f} Wh"
    if unit == "uAh": return f"{value / 1_000:.0f} mAh"
    return f"{value} {unit or ''}".strip()


class HardwareView(Gtk.ScrolledWindow):
    """Collect static facts on entry and only re-sample battery/thermal data live."""

    def __init__(self) -> None:
        super().__init__(vexpand=True)
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._collector = HardwareCollector(); self._system = SystemCollector()
        self._monitor = RepeatingTimer(GLib.timeout_add_seconds, GLib.source_remove)
        self._snapshot: HardwareSnapshot | None = None
        self._active = False
        self._busy = False
        self._dynamic_busy = False
        self._cancel = threading.Event()
        clamp = make_page_container(); self.set_child(clamp)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); clamp.set_child(content)
        content.append(make_page_header("Hardware & Battery", "What your computer reports about its parts. Nothing on this page can be changed."))
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.connect("clicked", self.refresh); self.header_action = self.refresh_button
        self.status = Gtk.Label(label="Open this page to collect local hardware information.", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)
        self.sections = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); content.append(self.sections)
        self.loading = LoadingBody(content, self.status, (3, 4, 4))   # grey cards hold the page's place until its first figures arrive

    def set_active(self, active: bool) -> None:
        self._active = active
        if active:
            if self._snapshot is None:
                self.refresh()
            self._monitor.start(10, self._refresh_dynamic)
        else:
            self._monitor.stop()
            self._cancel.set()

    def refresh(self, *_args: object) -> None:
        if self._busy:
            return
        self._busy = True; self._cancel = threading.Event(); self.refresh_button.set_sensitive(False)
        self.status.set_label("Reading what the computer reports…")
        threading.Thread(target=self._collect, args=(self._cancel,), daemon=True).start()

    def _collect(self, cancelled: threading.Event) -> None:
        try:
            snapshot = self._collector.collect(cancelled)
            if snapshot is not None and not cancelled.is_set():
                GLib.idle_add(self._present, snapshot, None)
            elif cancelled.is_set():
                GLib.idle_add(self._finished_cancelled, cancelled)
        except OSError as error:
            if not cancelled.is_set():
                GLib.idle_add(self._present, None, str(error))

    def _finished_cancelled(self, cancelled: threading.Event) -> bool:
        if self._cancel is cancelled:
            self._busy = False
            self.refresh_button.set_sensitive(True)
        return GLib.SOURCE_REMOVE

    def _refresh_dynamic(self) -> None:
        if not self._active or self._busy or self._dynamic_busy or self._snapshot is None:
            return
        self._dynamic_busy = True
        threading.Thread(target=self._collect_dynamic, daemon=True).start()

    def _collect_dynamic(self) -> None:
        try:
            batteries, thermals = self._collector.collect_dynamic()
            if self._active:
                GLib.idle_add(self._present_dynamic, batteries, thermals)
            else:
                GLib.idle_add(self._dynamic_finished)
        except OSError:
            # Keep the last valid readings visible; a later sample may succeed.
            GLib.idle_add(self._dynamic_finished)

    def _present_dynamic(self, batteries: tuple, thermals: tuple) -> bool:
        self._dynamic_busy = False
        if self._active and self._snapshot is not None:
            self._snapshot = replace(self._snapshot, checked_at=datetime.now(), batteries=batteries, thermals=thermals)
            self._render(self._snapshot)
            self.status.set_label(f"Updated at {self._snapshot.checked_at.strftime('%H:%M:%S')}; battery and temperatures refresh while this page is open.")
        return GLib.SOURCE_REMOVE

    def _dynamic_finished(self) -> bool:
        self._dynamic_busy = False
        return GLib.SOURCE_REMOVE

    def _present(self, snapshot: HardwareSnapshot | None, error: str | None) -> bool:
        self._busy = False; self.loading.done(); self.refresh_button.set_sensitive(True)
        if error is not None:
            self.status.set_label(f"Hardware information is temporarily unavailable: {error}")
            return GLib.SOURCE_REMOVE
        if snapshot is not None:
            self._snapshot = snapshot
            self._render(snapshot)
            self.status.set_label(f"Updated at {snapshot.checked_at.strftime('%H:%M:%S')}; battery and temperatures refresh while this page is open.")
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _label(text: str, detail: bool = False) -> Gtk.Label:
        # Cap the natural width so long sentences wrap instead of forcing two-up cards into one column.
        label = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=24)
        if detail: label.add_css_class("summary-detail")
        return label

    def _card(self, title: str) -> Gtk.Box:
        card = make_surface_card()
        heading = self._label(title); heading.add_css_class("summary-title"); card.append(heading)
        return card

    def _technical_lines(self, lines: tuple[str, ...]) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for line in lines: box.append(self._label(line, True))
        return box

    def _battery_visual(self, title: str, percentage: float | None, explanation: str) -> Gtk.Box:
        """Value, then one bar on a 0-100% scale (same meter language as the rest of the app)."""
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True); panel.add_css_class("meter-panel")
        label = self._label(title); label.add_css_class("summary-title"); panel.append(label)
        value = self._label(f"{percentage:.0f}%" if percentage is not None else "Unavailable"); value.add_css_class("hero-value"); panel.append(value)
        meter = MeterBar(10)
        if title == "Battery health" and percentage is not None:   # the note under it says why: below half is worn out, below four fifths is wearing
            meter.tone = "bad" if percentage < 50 else "warn" if percentage < 80 else "good"
        elif percentage is not None:   # the charge: running low is the warning
            meter.tone = tone_for(percentage, warn=30, bad=15, low_is_bad=True)
        meter.set_fraction(percentage / 100 if percentage is not None else None, f"{title} {percentage:.0f}%" if percentage is not None else f"{title} unavailable"); panel.append(meter)
        panel.append(self._label(explanation, True))
        return panel

    @staticmethod
    def _two_up() -> CardRow:
        """Two cards side by side, equal in height; stacked in a narrow window."""
        return CardRow(2, least_width=320, spacing=14)
    @staticmethod
    def _sensor_label(identifier: str) -> str:
        names = {"x86_pkg_temp": "CPU package sensor", "acpitz": "ACPI thermal zone"}
        if identifier in names: return f"{names[identifier]} ({identifier})"
        known = sensor_name(identifier)  # the same plain names the Dashboard and Sensors use
        return f"{known} ({identifier})" if known != identifier else f"Unidentified sensor ({identifier})"

    @classmethod
    def _short_sensor_label(cls, identifier: str) -> str:
        """Known sensors drop the identifier (kept in the tooltip) so duplicates number cleanly: ACPI thermal zone 2."""
        label = cls._sensor_label(identifier)
        return label if label.startswith("Unidentified") else label.replace(f" ({identifier})", "")

    @staticmethod
    def _temperature_text(value: float | None) -> str:
        try:
            return f"{float(value):.1f} °C" if value is not None and math.isfinite(float(value)) else "Unavailable"
        except (TypeError, ValueError):
            return "Unavailable"

    def _thermal_reading(self, name: str, celsius: float | None) -> Gtk.Box:
        row = Gtk.Box(spacing=10); row.add_css_class("thermal-reading")
        icon = Gtk.Image.new_from_icon_name("weather-clear-symbolic"); icon.set_pixel_size(18); icon.add_css_class("metric-icon"); row.append(icon)
        copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True); copy.add_css_class("thermal-copy")
        sensor = self._label(self._sensor_label(name)); sensor.set_selectable(True); copy.append(sensor); row.append(copy)
        value = self._label(self._temperature_text(celsius)); value.add_css_class("thermal-value"); value.set_selectable(True); row.append(value)
        return row

    def _gpu_card(self, vendor: str | None, adapter: str, device_id: str | None, driver: str | None, model: str | None = None) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7); card.add_css_class("hardware-mini-card")
        header = Gtk.Box(spacing=10)
        icon = Gtk.Image.new_from_icon_name("video-display-symbolic"); icon.set_pixel_size(18); icon.add_css_class("metric-icon"); header.append(icon)
        title = Gtk.Label(label=model or ((vendor or "Unknown maker") + " graphics"), xalign=0, wrap=True, max_width_chars=40); title.add_css_class("summary-title"); title.set_selectable(True)
        # The name and its note take whatever height is left, so "Technical details" sits at the bottom of every card in the
        # line: side by side they start level even when one card has a note or a longer name and the other has not.
        top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7, vexpand=True, valign=Gtk.Align.START)
        header.append(title); top.append(header)
        note = "A slash in the name means it is one of those models; the chip reports only the family." if model and "/" in model else ("" if model else "The model name is not in this computer's hardware database.")
        if note: top.append(self._label(note, True))
        card.append(top)
        card.details = make_detail_expander("Technical details", self._technical_lines((f"Adapter: {adapter}", f"Device identifier: {device_id or 'Unavailable'}", f"Driver: {driver or 'Unavailable'}")))
        card.append(card.details)
        return card

    def _computer_card(self, snapshot: HardwareSnapshot) -> Gtk.Box | None:
        """The first thing people look for: what machine this is, and what it runs."""
        computer = snapshot.computer
        card = self._card("This computer")
        name = Gtk.Label(label=(computer.name if computer and computer.name else "Maker and model not reported"), xalign=0, wrap=True, selectable=True); name.add_css_class("metric-summary-value"); card.append(name)
        facts = []
        if computer and computer.kind: facts.append(computer.kind)
        if computer and computer.firmware: facts.append(f"Firmware (BIOS) {computer.firmware}" + (f", {computer.firmware_date}" if computer.firmware_date else ""))
        if facts: card.append(self._wide_label(" · ".join(facts)))
        system = [metric.value for metric in (self._system.fedora_version(), ) if metric.available]
        kernel = self._system.kernel_version()
        if kernel.available: system.append(f"Linux kernel {kernel.value}")
        import os
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")[-1]; session = os.environ.get("XDG_SESSION_TYPE", "")
        if desktop: system.append(desktop + (f" on {session.capitalize()}" if session in ("wayland", "x11") else ""))
        if system: card.append(self._wide_label(" · ".join(system)))
        return card

    @staticmethod
    def _wide_label(text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0, wrap=True, selectable=True); label.add_css_class("summary-detail")
        return label

    def _render(self, snapshot: HardwareSnapshot) -> None:
        child = self.sections.get_first_child()
        while child:
            following = child.get_next_sibling(); self.sections.remove(child); child = following
        self.sections.append(self._computer_card(snapshot))
        overview = self._two_up(); self.sections.append(overview)
        cpu = self._card("Processor")
        cpu.append(self._label(snapshot.cpu.model or "Processor model unavailable"))
        cpu.append(self._label(f"{snapshot.cpu.physical_cores if snapshot.cpu.physical_cores is not None else 'Unknown'} cores · {snapshot.cpu.logical_cpus if snapshot.cpu.logical_cpus is not None else 'Unknown'} threads (things it can do at the same time)", True))
        cpu.append(make_caption("Cores are the physical processing units; each core can run one or two threads at the same time. More threads let more programs work at once without slowing each other."))
        cpu.set_hexpand(True); overview.append(cpu)
        memory = self._card("Memory")
        memory.append(self._label(format_memory(snapshot.memory.total_bytes))); memory.append(self._label("Memory the system can use. The size of each memory module is not reported here.", True))
        breakdown = read_memory_breakdown()
        if breakdown is not None:
            parts = [("Used by apps", breakdown.apps, tone_for(breakdown.apps * 100 / breakdown.total if breakdown.total else None) or "good"), ("Cache (given back when needed)", breakdown.cache, "muted1"), ("Free", breakdown.free, None)]
            bar = SegmentedBar(); bar.set_parts(parts, breakdown.total, format_memory); memory.append(bar)
            legend = LegendList(); legend.set_parts([(name, role, f"{format_memory(value)} · {value * 100 / breakdown.total:.0f}%") for name, value, role in parts]); memory.append(legend)
        memory.set_hexpand(True); overview.append(memory)
        graphics = self._card("Graphics")
        if not snapshot.gpus:
            graphics.append(self._label("No graphics chip was identified.", True))
        if snapshot.gpus:
            adapters = CardRow(2, least_width=300, spacing=12)
            cards = [self._gpu_card(gpu.vendor, gpu.adapter, gpu.device_id, gpu.driver, gpu.model) for gpu in snapshot.gpus]
            for card in cards: adapters.append(card)
            # The details of all graphics chips open and close together: they hold the same three lines, so the cards stay level open as well as closed.
            for first, other in zip(cards, cards[1:]):
                first.details.bind_property("expanded", other.details, "expanded", GObject.BindingFlags.BIDIRECTIONAL)
            graphics.append(adapters)
        self.sections.append(graphics)
        battery = self._card("Battery")
        if not snapshot.batteries:
            battery.append(self._label("No battery was detected. This is normal for many desktop computers.", True))
        for item in snapshot.batteries:
            cycles = f" · {item.cycle_count} charge cycles" if item.cycle_count else ""
            battery.append(self._wide_label(f"{item.status or 'State unavailable'}{cycles} · {item.name}"))
            meters = self._two_up()
            meters.append(self._battery_visual("Charge now", item.percentage, "How full the battery is right now."))
            health = percentage_of(item.full_capacity, item.design_capacity)
            meters.append(self._battery_visual("Battery health", health, battery_health_note(health))); battery.append(meters)
            parts = battery_parts(item.design_capacity, item.full_capacity, item.percentage)
            if parts:  # one bar, as wide as the battery was when new: charged now, room left to charge, and what wear took away
                bar = SegmentedBar(); bar.set_parts(parts, item.design_capacity, lambda value: battery_capacity(value, item.capacity_unit)); battery.append(bar)
                legend = LegendList(); legend.set_parts([(name, role, f"{battery_capacity(value, item.capacity_unit)} · {value * 100 / item.design_capacity:.0f}%") for name, value, role in parts]); battery.append(legend)
                battery.append(make_caption(f"The whole bar is what this battery held when new ({battery_capacity(item.design_capacity, item.capacity_unit)}). "
                                            f"It now fills only to {battery_capacity(item.full_capacity, item.capacity_unit)}; the rest is lost to wear and does not come back."))
            battery.append(self._wide_label("Charge and health are different: a worn battery still charges to 100%, but 100% holds less than it did when new."))
            details = (f"Design capacity: {battery_capacity(item.design_capacity, item.capacity_unit)}", f"Current full-charge capacity: {battery_capacity(item.full_capacity, item.capacity_unit)}", f"Cycle count: {item.cycle_count if item.cycle_count is not None else 'Unavailable'}", "Cycle count is the number reported by the battery controller; it does not predict a precise remaining lifespan.")
            battery.append(make_detail_expander("Battery technical details", self._technical_lines(details)))
        self.sections.append(battery)
        thermal = self._card("Temperatures")
        if not snapshot.thermals:
            thermal.append(self._label("This computer reports no temperatures.", True))
        if snapshot.thermals:
            # Ranked bars on one 0-100 °C scale, warmest first, so the outlier is obvious.
            readings = MeterList(); valid = [reading for reading in snapshot.thermals if reading.celsius is not None and math.isfinite(reading.celsius)]
            ranked = ranked_sensor_rows([(reading.name, reading.celsius) for reading in valid], namer=self._short_sensor_label)
            # The warmest few; every sensor, with each part's own limit, is on the Sensors page.
            readings.set_rows([(label, max(0.0, min(1.0, value / 100)), self._temperature_text(value), f"{name} · {self._temperature_text(value)}",
                                "bad" if value >= 90 else "warn" if value >= 75 else "good")   # these zones report no limit of their own: coloured against the 0–100 °C scale
                               for label, value, name in ranked[:THERMAL_ROWS]])
            thermal.append(make_insight_meta("Scale 0–100 °C")); thermal.append(readings)
            thermal.append(make_caption(temperature_caption([(reading.name, reading.celsius) for reading in valid])))
            details = tuple(f"{reading.name}: {self._temperature_text(reading.celsius)}" for reading in snapshot.thermals)
            thermal.append(make_detail_expander(f"All {len(details)} sensors", self._technical_lines(details)))
        thermal.append(self._wide_label("The Sensors page shows every reading with each part's own limit. Their names alone do not establish a universal safe temperature range."))
        self.sections.append(thermal)
