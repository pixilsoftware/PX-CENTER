"""Resources: a device list with live sparklines and a detail panel for the selected device.

Readings come from resources.ResourceSampler once a second while the view is visible.
History is kept in memory for the last minute only. A value the system does not expose
(for example Intel GPU utilisation) is labelled as unavailable rather than estimated.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import os
import threading
from typing import Callable

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from my_fedora_center.charts import LegendList, MeterBar, MeterList, SegmentedBar, Sparkline, TimeSeriesChart, legend_swatch, line_swatch, tone_for
from my_fedora_center.dashboard_insights import load_caption, read_load_average
from my_fedora_center.design_system import make_caption
from my_fedora_center.hardware import HardwareCollector
from my_fedora_center.monitoring import RepeatingTimer
from my_fedora_center.network import format_rate
from my_fedora_center.resources import ResourceSampler, ResourceSnapshot
from my_fedora_center.storage_cleanup import format_bytes, format_memory

WINDOW_SECONDS = 60
BATTERY_EVERY = 10  # seconds


def _percent(value: float) -> str:
    return f"{value:.0f}%"


@dataclass
class Device:
    """One entry in the device list: its series for the chart and the facts for the detail panel."""
    key: str
    icon: str
    title: str
    subtitle: str = ""
    lines: tuple[str, str] = ("", "")
    series: dict[str, deque] = field(default_factory=dict)  # name -> (datetime, value)
    unit: str = "percent"  # or "rate"
    facts: list[tuple[str, str]] = field(default_factory=list)
    caption: str = ""
    available: bool = True
    extra: object = None  # ("cores", per-core values) or ("memory", MemoryReading) for the panel beside the facts

    def add(self, name: str, at: datetime, value: float | None) -> None:
        points = self.series.setdefault(name, deque(maxlen=WINDOW_SECONDS))
        if value is not None: points.append((at, value))


class DeviceRow(Gtk.ListBoxRow):
    def __init__(self, device: Device) -> None:
        super().__init__(); self.key = device.key
        box = Gtk.Box(spacing=12); box.add_css_class("device-row")
        frame = Gtk.Box(hexpand=False); frame.add_css_class("device-spark"); frame.set_size_request(76, 44)
        self.spark = Sparkline(maximum=100.0 if device.unit == "percent" else None, formatter=_percent if device.unit == "percent" else format_rate)
        self.spark.set_hexpand(False); self.spark.set_size_request(70, 38); self.spark.set_valign(Gtk.Align.FILL); frame.append(self.spark); box.append(frame)
        copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
        self.title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END); self.title.add_css_class("device-title"); copy.append(self.title)
        self.line1 = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END); self.line1.add_css_class("summary-detail"); copy.append(self.line1)
        self.line2 = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END); self.line2.add_css_class("summary-detail"); copy.append(self.line2)
        box.append(copy); self.set_child(box)

    def show(self, device: Device) -> None:
        self.title.set_label(device.title); self.line1.set_label(device.lines[0]); self.line2.set_label(device.lines[1])
        primary = next(iter(device.series.values()), deque())
        self.spark.set_points(list(primary))
        self.update_property([Gtk.AccessibleProperty.LABEL], [f"{device.title}: {device.lines[0]} {device.lines[1]}".strip()])
        self.set_opacity(1.0 if device.available else 0.55)


class ResourcesView(Gtk.Box):
    def __init__(self) -> None:
        super().__init__(spacing=18, vexpand=True)
        self._sampler = ResourceSampler(); self._hardware = HardwareCollector()
        self._monitor = RepeatingTimer(GLib.timeout_add_seconds, GLib.source_remove)
        self._busy = False; self._ticks = 0; self._battery = None
        self.devices: dict[str, Device] = {}; self._rows: dict[str, DeviceRow] = {}; self.selected = "cpu"

        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE); self.list.add_css_class("navigation-sidebar")
        self.list.connect("row-selected", self._on_selected)
        list_scroll = Gtk.ScrolledWindow(vexpand=True); list_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        list_scroll.set_child(self.list); list_scroll.set_size_request(250, -1); list_scroll.add_css_class("device-list"); self.set_spacing(16); self.append(list_scroll)

        detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True); detail.add_css_class("insight-card")
        # On a short screen the detail card scrolls instead of forcing the whole window taller than the screen; with room, the chart still grows to fill it.
        detail_scroll = Gtk.ScrolledWindow(hexpand=True, vexpand=True); detail_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC); detail_scroll.set_child(detail); self.append(detail_scroll)
        heading = Gtk.Box(spacing=12)
        self.detail_title = Gtk.Label(label="CPU", xalign=0, hexpand=True); self.detail_title.add_css_class("dashboard-title"); heading.append(self.detail_title)
        self.detail_model = Gtk.Label(xalign=1, ellipsize=Pango.EllipsizeMode.END, max_width_chars=48); self.detail_model.add_css_class("summary-title"); heading.append(self.detail_model)
        detail.append(heading)
        legend_row = Gtk.Box(spacing=14)
        self.window_label = Gtk.Label(label=f"Last {WINDOW_SECONDS} seconds", xalign=0, hexpand=True); self.window_label.add_css_class("insight-meta"); legend_row.append(self.window_label)
        self.legend = Gtk.Box(spacing=14); legend_row.append(self.legend); detail.append(legend_row)
        self.chart = TimeSeriesChart(height=320); self.chart.set_vexpand(True); detail.append(self.chart)
        lower = Gtk.Box(spacing=24); detail.append(lower)
        self.facts = Gtk.Grid(column_spacing=18, row_spacing=6); self.facts.set_valign(Gtk.Align.START); lower.append(self.facts)
        self.extra = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True); lower.append(self.extra)
        self.caption = make_caption(); detail.append(self.caption)

    # ---- lifecycle -------------------------------------------------------------
    def set_monitoring(self, active: bool) -> None:
        if active:
            self._monitor.start(1, self.refresh); self.refresh()
        else:
            self._monitor.stop(); self._sampler.reset()  # the next rate covers the next interval, not the time away

    def refresh(self, *_args: object) -> None:
        if self._busy: return
        self._busy = True; self._ticks += 1
        threading.Thread(target=self._collect, args=(self._ticks % BATTERY_EVERY == 1,), daemon=True).start()

    def _collect(self, with_battery: bool) -> None:
        """Runs the read in a worker; an unexpected error clears the busy flag so sampling resumes."""
        try:
            self._collect_body(with_battery)
        except Exception:
            GLib.idle_add(lambda: (setattr(self, "_busy", False), GLib.SOURCE_REMOVE)[1])

    def _collect_body(self, with_battery: bool) -> None:
        snapshot = self._sampler.sample()
        battery = None
        if with_battery:
            try: battery = self._hardware.collect_dynamic()[0]
            except OSError: battery = ()
        GLib.idle_add(self._apply, snapshot, battery)

    # ---- model -------------------------------------------------------------------
    def _device(self, key: str, icon: str, title: str, unit: str = "percent") -> Device:
        if key not in self.devices: self.devices[key] = Device(key, icon, title, unit=unit)
        return self.devices[key]

    def _apply(self, snapshot: ResourceSnapshot, battery) -> bool:
        self._busy = False
        if battery is not None: self._battery = battery
        at = snapshot.at
        cpu = snapshot.cpu; device = self._device("cpu", "application-x-firmware-symbolic", "CPU")
        device.subtitle = cpu.model; device.add("CPU", at, cpu.usage)
        frequency = f"{cpu.frequency_mhz / 1000:.2f} GHz" if cpu.frequency_mhz else "—"
        device.lines = (cpu.model or "Processor", (_percent(cpu.usage) if cpu.usage is not None else "Measuring…") + (f" ({cpu.temperature:.0f} °C)" if cpu.temperature else ""))
        load = read_load_average()
        device.facts = [("Utilization", _percent(cpu.usage) if cpu.usage is not None else "Measuring…"), ("Speed", frequency + (f" of {cpu.max_frequency_mhz / 1000:.2f} GHz" if cpu.max_frequency_mhz else "")),
                        ("Temperature", f"{cpu.temperature:.0f} °C" if cpu.temperature else "Unavailable"), ("Logical CPUs", str(os.cpu_count() or len(cpu.per_core))),
                        ("Load average", " · ".join(f"{value:.2f}" for value in load) if load else "Unavailable")]
        device.caption = load_caption(load, os.cpu_count()); device.extra = ("cores", cpu.per_core)

        if snapshot.memory:
            memory = snapshot.memory; device = self._device("memory", "media-flash-symbolic", "Memory")
            used = memory.apps * 100 / memory.total; device.add("In use", at, used)
            device.lines = (f"{format_memory(memory.apps)} of {format_memory(memory.total)}", _percent(used))
            device.facts = [("In use by apps", format_memory(memory.apps)), ("Cache (reclaimable)", format_memory(memory.cache)), ("Free", format_memory(memory.free)),
                            ("Total", format_memory(memory.total)), ("Swap used", f"{format_memory(memory.swap_used)} of {format_memory(memory.swap_total)}" if memory.swap_total else "No swap")]
            device.caption = f"{format_memory(memory.cache + memory.free)} is effectively available: cache is handed back to apps when they need it."
            device.extra = ("memory", memory)

        for disk in snapshot.disks:
            device = self._device(f"disk:{disk.name}", "drive-harddisk-solidstate-symbolic" if disk.name.startswith("nvme") else "drive-harddisk-symbolic",
                                  "NVMe" if disk.name.startswith("nvme") else "Disk", unit="rate")
            device.subtitle = disk.model; device.add("Read", at, disk.read_rate); device.add("Write", at, disk.write_rate)
            active = f"{_percent(disk.active_percent)} active" if disk.active_percent is not None else "Measuring…"   # the first reading has nothing to compare with
            device.lines = (disk.model, active + (f" ({disk.temperature:.0f} °C)" if disk.temperature else ""))
            device.facts = [("Active time", active), ("Read speed", format_rate(disk.read_rate) if disk.read_rate is not None else "…"),
                            ("Write speed", format_rate(disk.write_rate) if disk.write_rate is not None else "…"), ("Read since boot", format_bytes(disk.read_total)),
                            ("Written since boot", format_bytes(disk.write_total)), ("Temperature", f"{disk.temperature:.0f} °C" if disk.temperature else "Unavailable"), ("Device", disk.name)]
            device.caption = "Active time is the share of the last second the drive spent working on requests."; device.extra = None

        for interface in snapshot.interfaces:
            device = self._device(f"net:{interface.name}", {"Wireless": "network-wireless-symbolic", "Wired": "network-wired-symbolic"}.get(interface.kind, "network-vpn-symbolic"),
                                  f"{interface.kind}", unit="rate")
            friendly = {"Wireless": "Wi-Fi", "Wired": "Ethernet"}.get(interface.kind, "Virtual network")
            same_kind = sum(1 for other in snapshot.interfaces if other.kind == interface.kind)
            device.title = friendly if same_kind == 1 else f"{friendly} ({interface.name})"; device.subtitle = interface.name
            device.add("Receive", at, interface.receive_rate); device.add("Send", at, interface.send_rate); device.available = interface.up
            device.lines = (f"Receive {format_rate(interface.receive_rate)}" if interface.receive_rate is not None else "Measuring…",
                            f"Send {format_rate(interface.send_rate)}" if interface.send_rate is not None else ("" if interface.up else "Unavailable"))
            if not interface.up: device.lines = ("Unavailable", "")
            device.facts = [("Interface", interface.name), ("Connection type", interface.kind), ("State", "Up" if interface.up else "Unavailable"),
                            ("Hardware address", interface.hardware_address or "—"), ("Received since boot", format_bytes(interface.received_total)), ("Sent since boot", format_bytes(interface.sent_total))]
            device.caption = "Rates are measured from the interface's byte counters once a second."; device.extra = None

        if self._battery:
            battery = self._battery[0]; device = self._device("battery", "battery-full-symbolic", "Battery")
            device.subtitle = battery.name; device.add("Charge", at, float(battery.percentage) if battery.percentage is not None else None)
            health = battery.health_percent
            device.lines = (battery.status or "State unavailable", f"{battery.percentage}%" if battery.percentage is not None else "—")
            device.facts = [("Charge", f"{battery.percentage}%" if battery.percentage is not None else "Unavailable"), ("State", battery.status or "Unavailable"),
                            ("Capacity health", f"{health:.1f}%" if health is not None else "Unavailable"), ("Charge cycles", str(battery.cycle_count) if battery.cycle_count is not None else "Not reported")]
            device.caption = "Charge is what is stored now; capacity health is how much the battery can hold compared with when it was new."; device.extra = None

        for index, gpu in enumerate(snapshot.gpus):
            device = self._device(f"gpu:{gpu.name}", "video-display-symbolic", f"GPU {index}")
            device.subtitle = gpu.model
            if gpu.busy_percent is not None:
                device.add("Utilization", at, gpu.busy_percent); primary = f"{_percent(gpu.busy_percent)}"
                device.caption = "Utilization is reported by the graphics driver."
            elif gpu.frequency_mhz and gpu.max_frequency_mhz:
                share = gpu.frequency_mhz * 100 / gpu.max_frequency_mhz; device.add("Frequency", at, share)
                primary = f"{gpu.frequency_mhz:.0f} MHz"
                device.caption = f"The {gpu.driver} driver does not expose utilization without elevated access, so the chart shows clock speed as a share of its {gpu.max_frequency_mhz:.0f} MHz maximum. Higher speed usually means more work, but it is not a utilization figure."
            else:
                primary = "Unavailable"; device.caption = "This graphics driver does not expose live readings without elevated access."
            device.lines = (gpu.model, primary + (f" ({gpu.temperature:.0f} °C)" if gpu.temperature else ""))
            device.facts = [("Driver", gpu.driver), ("Utilization", _percent(gpu.busy_percent) if gpu.busy_percent is not None else "Not exposed by this driver"),
                            ("Clock speed", f"{gpu.frequency_mhz:.0f} of {gpu.max_frequency_mhz:.0f} MHz" if gpu.frequency_mhz and gpu.max_frequency_mhz else "Not reported"),
                            ("Video memory", f"{format_memory(gpu.memory_used)} of {format_memory(gpu.memory_total)}" if gpu.memory_used is not None and gpu.memory_total else "Shared with system memory" if gpu.driver == "i915" else "Not reported"),
                            ("Temperature", f"{gpu.temperature:.0f} °C" if gpu.temperature else "Unavailable")]
            device.extra = None

        # A disk, network interface or GPU that is gone (unplugged, VPN closed) leaves the list.
        present = {f"disk:{disk.name}" for disk in snapshot.disks} | {f"net:{item.name}" for item in snapshot.interfaces} | {f"gpu:{gpu.name}" for gpu in snapshot.gpus}
        for key in [key for key in self.devices if key.split(":")[0] in ("disk", "net", "gpu") and key not in present]:
            del self.devices[key]; row = self._rows.pop(key, None)
            if row is not None: self.list.remove(row)
            if self.selected == key:
                self.selected = "cpu"; first = self._rows.get("cpu")
                if first is not None: self.list.select_row(first)
        self._sync_rows(); self._show_detail()
        return GLib.SOURCE_REMOVE

    # ---- presentation ------------------------------------------------------------
    def _sync_rows(self) -> None:
        for key, device in self.devices.items():
            row = self._rows.get(key)
            if row is None:
                row = self._rows[key] = DeviceRow(device); self.list.append(row)
                if key == self.selected: self.list.select_row(row)
            row.show(device)

    def _on_selected(self, _list: Gtk.ListBox, row: DeviceRow | None) -> None:
        if row is None: return
        self.selected = row.key; self._show_detail()

    def _show_detail(self) -> None:
        device = self.devices.get(self.selected)
        if device is None: return
        self.detail_title.set_label(device.title); self.detail_model.set_label(device.subtitle)
        roles = ("series1", "series2")
        child = self.legend.get_first_child()
        while child:
            following = child.get_next_sibling(); self.legend.remove(child); child = following
        for (name, _points), role in zip(device.series.items(), roles):
            item = Gtk.Box(spacing=6); item.append(line_swatch(role != roles[0])); key = Gtk.Label(label=name); key.add_css_class("legend-label"); item.append(key); self.legend.append(item)
        self.chart.maximum = 100.0 if device.unit == "percent" else None
        self.chart.formatter = _percent if device.unit == "percent" else format_rate
        self.chart.set_series([(name, role, list(points)) for (name, points), role in zip(device.series.items(), roles)])
        self._show_facts(device.facts); self._show_extra(getattr(device, "extra", None))
        self.caption.set_label(device.caption)

    def _show_facts(self, facts: list[tuple[str, str]]) -> None:
        names = [name for name, _value in facts]
        if names == getattr(self, "_fact_names", None):  # same rows: update the values in place, so a selection survives
            for (_name, value), label in zip(facts, self._fact_values):
                if label.get_label() != value: label.set_label(value); label.set_tooltip_text(value)
            return
        self._fact_names = names; self._fact_values = []
        child = self.facts.get_first_child()
        while child:
            following = child.get_next_sibling(); self.facts.remove(child); child = following
        for index, (name, value) in enumerate(facts):
            key = Gtk.Label(label=name, xalign=0); key.add_css_class("insight-meta")
            figure = Gtk.Label(label=value, xalign=0, selectable=True, ellipsize=Pango.EllipsizeMode.END, max_width_chars=40); figure.add_css_class("fact-value"); figure.set_tooltip_text(value)
            self.facts.attach(key, 0, index, 1, 1); self.facts.attach(figure, 1, index, 1, 1); self._fact_values.append(figure)

    def _show_extra(self, extra) -> None:
        child = self.extra.get_first_child()
        while child:
            following = child.get_next_sibling(); self.extra.remove(child); child = following
        if not extra: return
        kind, data = extra
        if kind == "cores" and data:
            heading = Gtk.Label(label="Per logical CPU", xalign=0); heading.add_css_class("insight-meta"); self.extra.append(heading)
            cores = MeterList(); cores.set_rows([(f"CPU {index}", value / 100, _percent(value), f"CPU {index} · {value:.0f}%") for index, value in enumerate(data) if value is not None])
            self.extra.append(cores)
        elif kind == "memory":
            bar = SegmentedBar(); legend = LegendList()
            parts = [("In use by apps", data.apps, tone_for(data.apps * 100 / data.total if data.total else None) or "good"), ("Cache (reclaimable)", data.cache, "muted1"), ("Free", data.free, None)]
            bar.set_parts(parts, data.total, format_bytes)
            legend.set_parts([(name, role, f"{format_bytes(value)} · {value * 100 / data.total:.0f}%") for name, value, role in parts])
            self.extra.append(bar); self.extra.append(legend)
