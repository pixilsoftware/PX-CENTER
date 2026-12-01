"""A handful of live figures for the Mini view (GTK-free).

Fast readings (CPU, memory, network) come every call; battery and temperature every fifth call;
the main drive every thirtieth, since they change slowly. A value that cannot be read stays
None and is shown as unavailable, never as zero.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from my_fedora_center.collectors import SystemCollector
from my_fedora_center.dashboard_insights import sensor_name, usage_percentage
from my_fedora_center.hardware import HardwareCollector
from my_fedora_center.network import NetworkCollector, TrafficSampler, format_rate
from my_fedora_center.storage_cleanup import StorageCollector, format_bytes

SLOW_EVERY = 5
DRIVE_EVERY = 30


@dataclass
class QuickReadings:
    cpu: float | None = None
    memory: float | None = None
    memory_detail: str = ""
    download: float | None = None
    upload: float | None = None
    connection: str | None = None          # None: offline
    battery: int | None = None
    battery_status: str = ""
    has_battery: bool | None = None        # None: not read yet
    hottest: tuple[str, float] | None = None
    drive_used: float | None = None
    drive_free: int | None = None
    history: dict[str, list[tuple[datetime, float]]] = field(default_factory=lambda: {"cpu": [], "memory": [], "download": []})


class QuickSampler:
    def __init__(self, keep: int = 60) -> None:
        self.collector = SystemCollector(); self.hardware = HardwareCollector(); self.storage = StorageCollector()
        self.network = NetworkCollector(); self.traffic = TrafficSampler(); self.keep = keep
        self.readings = QuickReadings(); self.ticks = 0

    def sample(self) -> QuickReadings:
        r = self.readings; now = datetime.now()
        r.cpu = usage_percentage(self.collector.cpu_usage())
        memory = self.collector.memory_usage(); r.memory = usage_percentage(memory)
        r.memory_detail = (memory.detail or "").replace(" is in use", "") if memory.available else ""
        try:
            snapshot = self.network.collect()
            rates = {rate.name: rate for rate in self.traffic.sample(snapshot.interfaces)}
            current = next((item for item in snapshot.interfaces if item.name == snapshot.default_interface), None)
            rate = rates.get(snapshot.default_interface or "")
            r.connection = (current.ssid or current.interface_type or current.name) if current is not None and current.connected else None
            r.download = rate.rx_bytes_per_second if rate else None; r.upload = rate.tx_bytes_per_second if rate else None
        except OSError:
            r.connection = None; r.download = r.upload = None
        if self.ticks % SLOW_EVERY == 0:
            try:
                batteries, thermals = self.hardware.collect_dynamic()
            except OSError:
                batteries, thermals = (), ()
            battery = batteries[0] if batteries else None
            r.has_battery = battery is not None
            r.battery = battery.percentage if battery else None; r.battery_status = (battery.status or "") if battery else ""
            live = [item for item in thermals if item.celsius > 0]  # 0 °C means a sensor that is off
            hottest = max(live, key=lambda item: item.celsius, default=None)
            r.hottest = (sensor_name(hottest.name), hottest.celsius) if hottest else None
        if self.ticks % DRIVE_EVERY == 0:
            space = self.storage.main_storage(); r.drive_used = space.used_percent; r.drive_free = space.available_bytes
        for key, value in (("cpu", r.cpu), ("memory", r.memory), ("download", r.download)):
            if value is not None:
                r.history[key] = (r.history[key] + [(now, value)])[-self.keep:]
        self.ticks += 1
        return r


def describe(r: QuickReadings) -> dict[str, tuple[str, str]]:
    """(value, detail) per figure, in the words the Mini view shows."""
    rows = {
        "cpu": (f"{r.cpu:.0f}%" if r.cpu is not None else "Unavailable", "Processor in use"),
        "memory": (f"{r.memory:.0f}%" if r.memory is not None else "Unavailable", r.memory_detail),
        "network": (("Measuring…" if r.download is None else format_rate(r.download)) if r.connection else "Offline",
                    (f"Upload {format_rate(r.upload)} · {r.connection}" if r.upload is not None else r.connection) if r.connection else "No default connection"),
        "battery": ("…" if r.has_battery is None else "No battery" if not r.has_battery else f"{r.battery}%" if r.battery is not None else "Unavailable", r.battery_status),
        "temperature": (f"{r.hottest[1]:.0f} °C" if r.hottest else "Unavailable", f"Warmest: {r.hottest[0]}" if r.hottest else "No active sensor"),
        "storage": (f"{r.drive_used:.0f}% used" if r.drive_used is not None else "…", f"{format_bytes(r.drive_free)} free" if r.drive_free is not None else "Main drive"),
    }
    return rows
