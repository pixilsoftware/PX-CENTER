"""Live per-device readings for the Performance page (GTK-free, unprivileged, read-only).

Every value comes from /proc or /sys. Rates and utilisation need two samples, so the
first sample reports them as None rather than zero. Values the kernel does not expose
without elevated access (for example Intel GPU utilisation) stay None and the page
says so; nothing is estimated.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
import re
from pathlib import Path
import subprocess
import time
from typing import Callable

SECTOR_BYTES = 512


@dataclass(frozen=True)
class CpuReading:
    model: str
    usage: float | None
    per_core: tuple[float, ...]
    frequency_mhz: float | None
    max_frequency_mhz: float | None
    temperature: float | None


@dataclass(frozen=True)
class MemoryReading:
    total: int
    apps: int
    cache: int
    free: int
    swap_total: int
    swap_used: int


@dataclass(frozen=True)
class DiskReading:
    name: str
    model: str
    active_percent: float | None
    read_rate: float | None
    write_rate: float | None
    read_total: int
    write_total: int
    temperature: float | None


@dataclass(frozen=True)
class InterfaceReading:
    name: str
    kind: str
    hardware_address: str | None
    up: bool
    receive_rate: float | None
    send_rate: float | None
    received_total: int
    sent_total: int


@dataclass(frozen=True)
class GpuReading:
    name: str
    driver: str
    model: str
    busy_percent: float | None
    frequency_mhz: float | None
    max_frequency_mhz: float | None
    memory_used: int | None
    memory_total: int | None
    temperature: float | None


@dataclass(frozen=True)
class ResourceSnapshot:
    at: datetime
    cpu: CpuReading
    memory: MemoryReading | None
    disks: tuple[DiskReading, ...]
    interfaces: tuple[InterfaceReading, ...]
    gpus: tuple[GpuReading, ...]


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None


def _number(path: Path) -> float | None:
    text = _read(path)
    try:
        return float(text) if text is not None else None
    except ValueError:
        return None


def _lspci_model(slot: str) -> str | None:
    try:
        result = subprocess.run(["lspci", "-s", slot], text=True, capture_output=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    line = result.stdout.strip()
    raw = line.split(": ", 1)[1] if result.returncode == 0 and ": " in line else None
    if not raw: return None
    from my_fedora_center.hardware import gpu_model_name, lspci_device
    vendor = next((short for short, needles in (("Intel", ("Intel",)), ("AMD", ("AMD", "Advanced Micro")), ("NVIDIA", ("NVIDIA",))) if any(needle in raw for needle in needles)), None)
    return gpu_model_name(vendor, lspci_device(slot)) or raw


class ResourceSampler:
    def __init__(self, root: Path | str = "/", clock: Callable[[], float] = time.monotonic,
                 gpu_model: Callable[[str], str | None] = _lspci_model) -> None:
        self.root = Path(root)
        self._clock = clock
        self._gpu_model = gpu_model
        self._previous: dict[str, object] | None = None
        self._previous_time: float | None = None
        self._models: dict[str, str] = {}

    def reset(self) -> None:
        """Forget the previous counters, so the first rate after a pause is not an average over it."""
        self._previous = None; self._previous_time = None

    # ---- helpers ---------------------------------------------------------------
    def _path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    def _hwmon(self) -> dict[str, Path]:
        sensors: dict[str, Path] = {}
        base = self._path("sys", "class", "hwmon")
        for entry in sorted(base.glob("hwmon*")) if base.exists() else []:
            name = _read(entry / "name")
            if name and name not in sensors: sensors[name] = entry
        return sensors

    @staticmethod
    def _hwmon_under(device: Path) -> Path | None:
        """The hwmon sensor that belongs to this very device (each NVMe drive and GPU has its own)."""
        for pattern in ("hwmon[0-9]*", "hwmon/hwmon[0-9]*"):
            found = sorted(device.glob(pattern))
            if found: return found[0]
        return None

    @staticmethod
    def _celsius(sensor: Path | None) -> float | None:
        value = _number(sensor / "temp1_input") if sensor else None
        return value / 1000 if value is not None else None

    # ---- raw counters ------------------------------------------------------------
    def _cpu_times(self) -> dict[str, tuple[int, int]]:
        """Per line of /proc/stat: (busy ticks, total ticks)."""
        times: dict[str, tuple[int, int]] = {}
        for line in (_read(self._path("proc", "stat")) or "").splitlines():
            parts = line.split()
            if not parts or not parts[0].startswith("cpu"): continue
            values = [int(value) for value in parts[1:9]]
            idle = values[3] + values[4]  # the first eight fields: guest time is already part of user time
            times[parts[0]] = (sum(values) - idle, sum(values))
        return times

    def _disk_counters(self) -> dict[str, tuple[int, int, int]]:
        """Physical disks only: (sectors read, sectors written, milliseconds doing I/O)."""
        physical = {entry.name for entry in self._path("sys", "block").glob("*") if (entry / "device").exists()}
        counters = {}
        for line in (_read(self._path("proc", "diskstats")) or "").splitlines():
            parts = line.split()
            if len(parts) >= 13 and parts[2] in physical:
                counters[parts[2]] = (int(parts[5]), int(parts[9]), int(parts[12]))
        return counters

    def _interface_counters(self) -> dict[str, tuple[int, int]]:
        counters = {}
        for entry in sorted(self._path("sys", "class", "net").glob("*")):
            if entry.name == "lo": continue
            received, sent = _number(entry / "statistics" / "rx_bytes"), _number(entry / "statistics" / "tx_bytes")
            if received is not None and sent is not None: counters[entry.name] = (int(received), int(sent))
        return counters

    # ---- readings ----------------------------------------------------------------
    def sample(self) -> ResourceSnapshot:
        now = self._clock()
        elapsed = now - self._previous_time if self._previous_time is not None else None
        previous = self._previous or {}
        current = {"cpu": self._cpu_times(), "disks": self._disk_counters(), "net": self._interface_counters()}
        hwmon = self._hwmon()
        snapshot = ResourceSnapshot(datetime.now(), self._cpu(current["cpu"], previous.get("cpu"), hwmon), self._memory(),
                                    self._disks(current["disks"], previous.get("disks"), elapsed, hwmon),
                                    self._interfaces(current["net"], previous.get("net"), elapsed), self._gpus(hwmon))
        self._previous, self._previous_time = current, now
        return snapshot

    def _cpu(self, times, previous, hwmon) -> CpuReading:
        def usage(name: str) -> float | None:
            if not previous or name not in previous or name not in times: return None
            busy, total = times[name][0] - previous[name][0], times[name][1] - previous[name][1]
            return max(0.0, min(100.0, busy * 100 / total)) if total > 0 else None
        cores = sorted((name for name in times if name != "cpu"), key=lambda name: int(name[3:]))
        values = tuple(usage(name) for name in cores)
        per_core = values if any(value is not None for value in values) else ()  # a core without a reading keeps its place
        model = ""
        for line in (_read(self._path("proc", "cpuinfo")) or "").splitlines():
            if line.startswith("model name"): model = line.split(":", 1)[1].strip(); break
        frequencies = [_number(self._path("sys", "devices", "system", "cpu", name, "cpufreq", "scaling_cur_freq")) for name in cores]
        frequencies = [value for value in frequencies if value is not None]
        maximum = _number(self._path("sys", "devices", "system", "cpu", "cpu0", "cpufreq", "cpuinfo_max_freq"))
        return CpuReading(model, usage("cpu"), per_core, sum(frequencies) / len(frequencies) / 1000 if frequencies else None,
                          maximum / 1000 if maximum else None, self._celsius(hwmon.get("coretemp") or hwmon.get("k10temp")))

    def _memory(self) -> MemoryReading | None:
        values: dict[str, int] = {}
        for line in (_read(self._path("proc", "meminfo")) or "").splitlines():
            name, _, rest = line.partition(":"); parts = rest.split()
            if parts and parts[0].isdigit(): values[name] = int(parts[0]) * 1024
        total, available = values.get("MemTotal"), values.get("MemAvailable")
        if not total or available is None or available > total: return None
        free = min(values.get("MemFree", 0), available)  # the rest of "available" is cache the kernel can reclaim
        swap_total = values.get("SwapTotal", 0)
        return MemoryReading(total, total - available, available - free, free, swap_total, swap_total - values.get("SwapFree", swap_total))

    def _disks(self, counters, previous, elapsed, hwmon) -> tuple[DiskReading, ...]:
        disks = []
        for name, (read, written, busy_ms) in sorted(counters.items()):
            before = previous.get(name) if previous else None
            rate = lambda now, then: (now - then) * SECTOR_BYTES / elapsed if before and elapsed else None
            active = min(100.0, (busy_ms - before[2]) / (elapsed * 1000) * 100) if before and elapsed else None
            model = (_read(self._path("sys", "block", name, "device", "model")) or name).strip()
            own = self._hwmon_under(self._path("sys", "block", name, "device"))
            temperature = self._celsius(own) if own else (self._celsius(hwmon.get("nvme")) if name.startswith("nvme") else None)
            disks.append(DiskReading(name, model, active, rate(read, before[0]) if before else None, rate(written, before[1]) if before else None,
                                     read * SECTOR_BYTES, written * SECTOR_BYTES, temperature))
        return tuple(disks)

    def _interfaces(self, counters, previous, elapsed) -> tuple[InterfaceReading, ...]:
        interfaces = []
        for name, (received, sent) in sorted(counters.items()):
            base = self._path("sys", "class", "net", name)
            # Only adapters a person can point to: a bridge, a container's network (docker0, br-…, veth…) or a VPN tunnel is
            # made by software, has no device behind it, and listed as "Ethernet" it read as a cable that was not working.
            if not (base / "device").exists(): continue
            kind = "Wireless" if (base / "wireless").exists() else "Wired" if _read(base / "type") == "1" else "Other"
            before = previous.get(name) if previous else None
            speed = lambda now, then: max(0.0, (now - then) / elapsed) if before and elapsed else None
            address = _read(base / "address")
            interfaces.append(InterfaceReading(name, kind, address if address and address != "00:00:00:00:00:00" else None,
                                               _read(base / "operstate") in ("up", "unknown"),
                                               speed(received, before[0]) if before else None, speed(sent, before[1]) if before else None, received, sent))
        return tuple(interfaces)

    def _gpus(self, hwmon) -> tuple[GpuReading, ...]:
        gpus = []
        cards = [card for card in self._path("sys", "class", "drm").glob("card*") if re.fullmatch(r"card\d+", card.name)]  # card10 and up too; not connectors
        for card in sorted(cards, key=lambda card: int(card.name[4:])):
            device = card / "device"
            try: driver = Path(os.readlink(device / "driver")).name
            except OSError: driver = "unknown"
            slot = Path(os.readlink(device)).name if device.is_symlink() else card.name
            if slot not in self._models: self._models[slot] = self._gpu_model(slot) or driver
            busy = _number(device / "gpu_busy_percent")
            used, total = _number(device / "mem_info_vram_used"), _number(device / "mem_info_vram_total")
            frequency = _number(card / "gt" / "gt0" / "rps_act_freq_mhz") or _number(card / "gt_act_freq_mhz")
            maximum = _number(card / "gt" / "gt0" / "rps_max_freq_mhz") or _number(card / "gt_max_freq_mhz")
            own = self._hwmon_under(device)
            temperature = self._celsius(own) if own else (self._celsius(hwmon.get(driver)) if driver in hwmon else None)
            gpus.append(GpuReading(card.name, driver, self._models[slot], busy, frequency, maximum,
                                   int(used) if used is not None else None, int(total) if total is not None else None, temperature))
        return tuple(gpus)
