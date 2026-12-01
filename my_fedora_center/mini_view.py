"""Mini view: a small window with the live figures that matter most, refreshed every 2 seconds."""
from __future__ import annotations

import threading
from typing import Callable

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from my_fedora_center.charts import Sparkline
from my_fedora_center.monitoring import RepeatingTimer
from my_fedora_center.network import format_rate
from my_fedora_center.quick_readings import QuickReadings, QuickSampler, describe

INTERVAL_SECONDS = 2
ROWS = (("cpu", "application-x-firmware-symbolic", "CPU"), ("memory", "media-flash-symbolic", "Memory"),
        ("network", "network-transmit-receive-symbolic", "Download"), ("battery", "battery-full-symbolic", "Battery"),
        ("temperature", "weather-clear-symbolic", "Temperature"), ("storage", "drive-harddisk-symbolic", "Main drive"))
SPARKLINES = {"cpu": "cpu", "memory": "memory", "network": "download"}


class MiniWindow(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application, open_full: Callable[[], None] | None = None) -> None:
        super().__init__(application=application, title="My Fedora Center Mini View")
        self.set_default_size(320, -1); self.set_resizable(True); self.set_size_request(280, -1)
        self.open_full = open_full; self.sampler = QuickSampler(); self._busy = False
        self._timer = RepeatingTimer(GLib.timeout_add_seconds, GLib.source_remove)
        toolbar = Adw.ToolbarView(); header = Adw.HeaderBar(); header.set_title_widget(Adw.WindowTitle(title="Mini View"))
        if open_full is not None:
            full = Gtk.Button(icon_name="view-fullscreen-symbolic", tooltip_text="Open My Fedora Center")
            full.update_property([Gtk.AccessibleProperty.LABEL], ["Open My Fedora Center"]); full.connect("clicked", lambda *_a: self.open_full())
            header.pack_start(full)
        toolbar.add_top_bar(header)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10); body.set_margin_top(6); body.set_margin_bottom(12); body.set_margin_start(12); body.set_margin_end(12)
        self.values: dict[str, Gtk.Label] = {}; self.details: dict[str, Gtk.Label] = {}; self.sparks: dict[str, Sparkline] = {}
        for key, icon, title in ROWS:
            row = Gtk.Box(spacing=10); row.add_css_class("mini-row")
            image = Gtk.Image.new_from_icon_name(icon); image.add_css_class("live-tile-icon"); image.set_valign(Gtk.Align.START); row.append(image)
            copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
            name = Gtk.Label(label=title, xalign=0); name.add_css_class("metric-label"); copy.append(name)
            value = Gtk.Label(label="…", xalign=0); value.add_css_class("mini-value"); copy.append(value)
            detail = Gtk.Label(label="", xalign=0, ellipsize=Pango.EllipsizeMode.END); detail.add_css_class("metric-detail"); copy.append(detail)
            row.append(copy); self.values[key] = value; self.details[key] = detail
            if key in SPARKLINES:
                spark = Sparkline(maximum=None, formatter=format_rate) if key == "network" else Sparkline()
                spark.set_size_request(96, 34); spark.set_valign(Gtk.Align.CENTER); row.append(spark); self.sparks[key] = spark
            body.append(row)
        tip = Gtk.Label(label="To keep this above other windows, right-click its title bar and choose Always on Top.", xalign=0, wrap=True)
        tip.add_css_class("metric-detail"); body.append(tip)
        toolbar.set_content(body); self.set_content(toolbar)
        self.connect("map", lambda *_a: self.set_monitoring(not self.get_property("suspended"))); self.connect("unmap", lambda *_a: self.set_monitoring(False))
        self.connect("notify::suspended", lambda *_a: self.set_monitoring(self.get_mapped() and not self.get_property("suspended")))
        self.connect("close-request", lambda *_a: (self.set_monitoring(False), False)[1])

    def set_monitoring(self, active: bool) -> None:
        if active:
            self._timer.start(INTERVAL_SECONDS, self.refresh); self.refresh()
        else:
            self._timer.stop()

    def refresh(self) -> None:
        if self._busy: return
        self._busy = True
        def work():
            try: readings = self.sampler.sample()
            except Exception: readings = None  # one failed read must not stop the window
            GLib.idle_add(self._show, readings)
        threading.Thread(target=work, daemon=True).start()

    def _show(self, readings: QuickReadings | None) -> bool:
        self._busy = False
        if readings is None: return GLib.SOURCE_REMOVE
        for key, (value, detail) in describe(readings).items():
            self.values[key].set_label(value); self.details[key].set_label(detail)
            self.values[key].update_property([Gtk.AccessibleProperty.LABEL], [f"{dict((k, t) for k, _i, t in ROWS)[key]}: {value}"])
        for key, series in SPARKLINES.items(): self.sparks[key].set_points(list(readings.history[series]))
        return GLib.SOURCE_REMOVE
