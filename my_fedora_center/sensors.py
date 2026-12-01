"""Every hardware sensor the kernel exposes, like HWMonitor, with minimum and maximum since opening.

Sources, all readable without administrator rights: hwmon (temperatures, fans, voltages, power,
current), Intel RAPL energy counters (processor power) and cpufreq (clock of each CPU). A device
that is runtime-suspended (for example a sleeping discrete GPU) is listed but not read, because
reading its sensors would wake it and cost battery.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import time
from typing import Callable

from my_fedora_center.dashboard_insights import sensor_name

MAX_PLAUSIBLE_WATTS = 1000.0
KINDS = {"temp": ("temperature", "°C", 1000), "fan": ("fan", "RPM", 1), "in": ("voltage", "V", 1000),
         "power": ("power", "W", 1_000_000), "curr": ("current", "A", 1000)}
KIND_TITLES = {"temperature": "Temperature", "fan": "Fan", "voltage": "Voltage", "power": "Power", "current": "Current", "clock": "Clock"}
# Device order on the page: processor first, then graphics, drives, the rest.
DEVICE_ORDER = ("coretemp", "k10temp", "zenpower", "rapl", "clocks", "amdgpu", "nouveau", "i915", "xe", "nvme", "drivetemp")


@dataclass(frozen=True)
class Reading:
    key: str                  # stable identifier, for min/max tracking
    label: str
    kind: str                 # temperature, fan, voltage, power, current, clock
    unit: str
    value: float | None       # None: not available yet (a rate needs two samples)
    high: float | None = None  # the device's own "max" limit, where it reports one
    critical: float | None = None


@dataclass(frozen=True)
class Device:
    key: str
    name: str
    detail: str
    readings: tuple[Reading, ...]
    note: str = ""


def _read(path: Path) -> str | None:
    try: return path.read_text(encoding="utf-8").strip()
    except OSError: return None


def _number(path: Path) -> float | None:
    text = _read(path)
    try: return float(text) if text is not None else None
    except ValueError: return None


def format_value(value: float | None, unit: str) -> str:
    if value is None: return "…"
    if unit == "°C": return f"{value:.1f} °C"
    if unit == "RPM": return f"{value:,.0f} RPM"
    if unit == "MHz": return f"{value:,.0f} MHz"
    if unit in ("V", "A"): return f"{value:.3f} {unit}"
    if unit == "W": return f"{value:.2f} W"
    return f"{value:g} {unit}"


class SensorCollector:
    def __init__(self, hwmon: Path | str = "/sys/class/hwmon", powercap: Path | str = "/sys/class/powercap",
                 cpu: Path | str = "/sys/devices/system/cpu", clock: Callable[[], float] = lambda: time.clock_gettime(time.CLOCK_BOOTTIME)) -> None:
        # BOOTTIME keeps counting during suspend, like the RAPL energy counters do, so the first
        # reading after waking is an average over the real time, not hundreds of watts.
        self.hwmon = Path(hwmon); self.powercap = Path(powercap); self.cpu = Path(cpu); self.clock = clock
        self._energy: dict[str, tuple[float, float]] = {}

    def sample(self) -> list[Device]:
        devices = self._hwmon_devices() + [device for device in (self._rapl(), self._clocks()) if device]
        rank = {name: index for index, name in enumerate(DEVICE_ORDER)}
        return sorted(devices, key=lambda device: (rank.get(device.key.split(":")[0], len(rank)), device.name))

    # ---- hwmon ------------------------------------------------------------------------
    def _hwmon_devices(self) -> list[Device]:
        devices = []
        try: entries = sorted(self.hwmon.iterdir(), key=lambda path: int(re.sub(r"\D", "", path.name) or 0))
        except OSError: return devices
        for entry in entries:
            name = _read(entry / "name") or entry.name
            title, detail = self._describe_device(entry, name)
            runtime = _read(entry / "device" / "power" / "runtime_status")
            if name == "drivetemp":  # each read sends a command to the disk and can keep a sleeping hard disk awake
                devices.append(Device(f"{name}:{entry.name}", title, detail, (), "Not read here so the disk can sleep; Disk Health shows its temperature from the drive's own report."))
                continue
            if runtime == "suspended":
                devices.append(Device(f"{name}:{entry.name}", title, detail, (), "Asleep to save power; not read, so it is not woken up."))
                continue
            readings = []
            files = sorted(path.name for path in entry.iterdir() if path.is_file()) if entry.is_dir() else []
            for file in files:
                match = re.fullmatch(r"(temp|fan|in|power|curr)(\d+)_(input|average)", file)
                if not match: continue
                prefix, index, _suffix = match.groups()
                if _suffix == "average" and f"{prefix}{index}_input" in files: continue
                kind, unit, scale = KINDS[prefix]
                raw = _number(entry / file)
                if raw is None: continue  # present but unreadable (for example a fan the board does not have)
                label = _read(entry / f"{prefix}{index}_label") or f"{KIND_TITLES[kind]} {index}"
                high = _number(entry / f"{prefix}{index}_max"); critical = _number(entry / f"{prefix}{index}_crit")
                high = high / scale if high else None; critical = critical / scale if critical else None
                if kind == "temperature":  # some drives report placeholder limits such as 65,261 °C
                    high = high if high is not None and 0 < high < 200 else None; critical = critical if critical is not None and 0 < critical < 200 else None
                readings.append(Reading(f"{entry.name}/{file}", label, kind, unit, raw / scale, high, critical))
            if readings: devices.append(Device(f"{name}:{entry.name}", title, detail, tuple(sorted(readings, key=lambda item: (item.kind, _natural(item.label))))))
        return devices

    @staticmethod
    def _describe_device(entry: Path, name: str) -> tuple[str, str]:
        model = _read(entry / "device" / "model")
        if name == "nvme": return "NVMe drive", model or ""
        if name == "amdgpu": return "AMD graphics", ""
        if name.startswith("BAT"): return "Battery", name
        if name == "acpitz": return "ACPI thermal zone", "Firmware-reported zone; position not documented"
        # Drivers whose own names say nothing to a person: what they measure instead.
        if name == "dell_smm": return "Dell fan and sensors", "dell_smm"
        if name in ("thinkpad", "thinkpad_hwmon"): return "ThinkPad fan and sensors", name
        if name in ("asus", "asus_wmi_sensors", "asus-ec-sensors"): return "ASUS fan and sensors", name
        if name.startswith("ucsi_source_psy"): return "USB-C power", "The power coming in through a USB-C port"
        return sensor_name(name), "" if sensor_name(name) != name else name

    # ---- processor power and clocks -----------------------------------------------------
    def power_locked(self) -> bool:
        """True when the processor does count its energy but this user may not read the counter. That is how Linux ships:
        since 2020 the counter is for administrators only, because very fine power readings can leak what another
        program is computing. So "no figure" on such a computer is a permission, not a missing feature."""
        try: zones = [path for path in self.powercap.iterdir() if path.name.startswith("intel-rapl:")]
        except OSError: return False
        return any((zone / "energy_uj").exists() and not os.access(zone / "energy_uj", os.R_OK) for zone in zones)

    def _rapl(self) -> Device | None:
        readings = []
        now = self.clock()
        try: zones = sorted(path for path in self.powercap.iterdir() if path.name.startswith("intel-rapl:"))
        except OSError: return None
        for zone in zones:
            energy = _number(zone / "energy_uj"); label = _read(zone / "name") or zone.name
            if energy is None: continue
            previous = self._energy.get(zone.name); self._energy[zone.name] = (now, energy)
            watts = None
            if previous and now > previous[0]:
                delta = energy - previous[1]
                if delta < 0: delta += _number(zone / "max_energy_range_uj") or 0  # the counter wrapped
                watts = max(0.0, delta / 1e6 / (now - previous[0]))
                if watts > MAX_PLAUSIBLE_WATTS: watts = None  # a counter glitch: leave a gap rather than a false peak
            pretty = {"package-0": "Processor package", "core": "Cores", "uncore": "Integrated graphics and uncore", "dram": "Memory", "psys": "Whole platform"}.get(label, label)
            readings.append(Reading(f"rapl/{zone.name}", pretty, "power", "W", watts))
        return Device("rapl", "Processor power", "Intel RAPL energy counters", tuple(readings)) if readings else None

    def package_watts(self) -> float | None:
        """Processor package power alone (two calls apart: RAPL counts energy, not power)."""
        device = self._rapl()
        reading = next((item for item in device.readings if item.label == "Processor package"), None) if device else None
        return reading.value if reading else None

    def _clocks(self) -> Device | None:
        readings = []
        try: cpus = sorted((path for path in self.cpu.iterdir() if re.fullmatch(r"cpu\d+", path.name)), key=lambda path: int(path.name[3:]))
        except OSError: return None
        for cpu in cpus:
            khz = _number(cpu / "cpufreq" / "scaling_cur_freq")
            if khz is None: continue
            high = _number(cpu / "cpufreq" / "cpuinfo_max_freq")
            readings.append(Reading(f"clock/{cpu.name}", f"CPU {cpu.name[3:]}", "clock", "MHz", khz / 1000, high / 1000 if high else None))
        return Device("clocks", "Processor clocks", "Current speed of each logical CPU", tuple(readings)) if readings else None


def _natural(text: str) -> list:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


@dataclass
class MinMax:
    """Lowest and highest value of every reading since the page opened (or since Reset)."""
    low: dict[str, float] = field(default_factory=dict)
    high: dict[str, float] = field(default_factory=dict)

    def add(self, devices: list[Device]) -> None:
        for device in devices:
            for reading in device.readings:
                if reading.value is None: continue
                self.low[reading.key] = min(self.low.get(reading.key, reading.value), reading.value)
                self.high[reading.key] = max(self.high.get(reading.key, reading.value), reading.value)

    def reset(self) -> None:
        self.low.clear(); self.high.clear()


def near_limit(reading: Reading) -> bool:
    """At or above the device's own max (or critical) limit."""
    limit = reading.high or reading.critical
    return reading.value is not None and limit is not None and reading.kind == "temperature" and reading.value >= limit


# ---- the page's layout: main readings by kind, the rest in "All readings" -------------------
GPU_DEVICES = ("amdgpu", "nouveau", "i915", "xe", "radeon")
CPU_DEVICES = ("coretemp", "k10temp", "zenpower")
GPU_LABELS = {"edge": "GPU edge", "junction": "GPU hotspot", "mem": "GPU memory"}


@dataclass(frozen=True)
class Overview:
    temperatures: tuple[tuple[str, Reading], ...]          # (display name, reading), processor first
    package: Reading | None                                 # processor package power
    power_parts: tuple[tuple[str, float], ...]              # parts of the package power, in watts
    other_power: tuple[tuple[str, Reading], ...]            # graphics card and similar, outside the package
    clocks: tuple[Reading, ...]
    fans: tuple[tuple[str, Reading], ...]
    gpu: tuple[str, Reading] | None                         # a graphics temperature for the summary
    gpu_asleep: str | None                                  # name of a sleeping graphics device
    drive: tuple[str, Reading] | None                       # main drive temperature for the summary
    shown: frozenset[str]                                   # keys placed in the sections above


def _device_kind(device: Device) -> str:
    return device.key.split(":")[0]


def organize(devices: list[Device]) -> Overview:
    temperatures: list[tuple[str, Reading]] = []; fans = []; other_power = []; shown: set[str] = set()
    package = None; parts: list[tuple[str, float]] = []; clocks: tuple[Reading, ...] = ()
    gpu = None; gpu_asleep = None; drive = None
    for device in devices:
        kind = _device_kind(device)
        if device.note and kind in GPU_DEVICES: gpu_asleep = device.name
        for reading in device.readings:
            name = None
            if reading.kind == "temperature" and reading.value is not None and reading.value > 0:
                if kind in CPU_DEVICES: name = "CPU package" if reading.label.lower().startswith(("package", "tctl", "tdie")) else reading.label
                elif kind in GPU_DEVICES:
                    name = GPU_LABELS.get(reading.label.lower(), f"GPU {reading.label}")
                    if gpu is None or reading.label.lower() == "edge": gpu = (name, reading)
                elif kind == "nvme" and (reading.label.lower() == "composite" or (reading.key.endswith("/temp1_input") and not reading.label.lower().startswith("sensor"))):
                    name = "NVMe drive"
                    if drive is None: drive = (name, reading)
                elif kind.startswith("pch_"): name = "Chipset"
                elif kind.startswith("iwlwifi"): name = "Wi-Fi card"
                if name: temperatures.append((name, reading))
            elif reading.kind == "fan" and reading.value is not None:
                # A driver's own name ("dell_smm", "thinkpad") tells a person nothing: the fan's label is enough then.
                raw = (" " not in device.name and (device.name.islower() or "_" in device.name)) or device.name.endswith("fan and sensors")
                name = reading.label if raw else f"{device.name} {reading.label}"; fans.append((name, reading))
            elif reading.kind == "power" and kind in GPU_DEVICES and reading.value is not None:
                name = f"{device.name} ({reading.label})"; other_power.append((device.name, reading))
            elif reading.kind == "clock":
                name = reading.label
            elif kind == "rapl":
                zone = reading.label
                if zone == "Processor package": package = reading; name = zone
                elif zone in ("Cores", "Integrated graphics and uncore") and reading.value is not None: parts.append((zone, reading.value)); name = zone
            if name: shown.add(reading.key)
        if device.key == "clocks": clocks = device.readings
    if package is not None and package.value is not None and parts:
        rest = package.value - sum(value for _name, value in parts)
        if rest > 0.05: parts.append(("Rest of the package", rest))
    order = {"CPU package": 0}
    temperatures.sort(key=lambda item: (0 if _device_kind_for(item[1], devices) in CPU_DEVICES else 1, order.get(item[0], 1), _natural(item[0])))
    return Overview(tuple(temperatures), package, tuple(parts), tuple(other_power), clocks, tuple(fans), gpu, gpu_asleep, drive, frozenset(shown))


def _device_kind_for(reading: Reading, devices: list[Device]) -> str:
    for device in devices:
        if reading in device.readings: return _device_kind(device)
    return ""


def temperature_scale(temperatures) -> float:
    """One shared 0–N °C axis for every temperature bar: 100 °C, or higher if a limit needs it."""
    limits = [reading.critical or reading.high for _name, reading in temperatures if (reading.critical or reading.high)]
    return float(max([100.0] + [min(limit, 130.0) for limit in limits]))


def headroom(reading: Reading) -> float | None:
    """Degrees left before the device's own limit."""
    limit = reading.critical or reading.high
    return None if reading.value is None or limit is None else limit - reading.value
