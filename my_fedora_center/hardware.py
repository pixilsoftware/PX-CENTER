"""Small, read-only hardware collectors using local procfs and sysfs data."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import threading


@dataclass(frozen=True)
class CPUInfo:
    model: str | None
    logical_cpus: int | None
    physical_cores: int | None


@dataclass(frozen=True)
class MemoryInfo:
    total_bytes: int | None


@dataclass(frozen=True)
class GPUInfo:
    adapter: str
    vendor: str | None
    device_id: str | None
    driver: str | None
    model: str | None = None   # the name people know it by ("Intel UHD Graphics 620"), from the PCI database


@dataclass(frozen=True)
class ComputerInfo:
    """What the computer says it is (DMI): maker and model, kind of machine, firmware. No serial numbers."""
    vendor: str | None
    model: str | None
    kind: str | None
    firmware: str | None
    firmware_date: str | None

    @property
    def name(self) -> str | None:
        if not self.model: return self.vendor
        return self.model if not self.vendor or self.model.lower().startswith(self.vendor.lower()) else f"{self.vendor} {self.model}"


@dataclass(frozen=True)
class BatteryInfo:
    name: str
    percentage: int | None
    status: str | None
    design_capacity: int | None
    full_capacity: int | None
    health_percent: float | None
    cycle_count: int | None
    capacity_unit: str | None


@dataclass(frozen=True)
class ThermalReading:
    name: str
    celsius: float


@dataclass(frozen=True)
class HardwareSnapshot:
    checked_at: datetime
    cpu: CPUInfo
    memory: MemoryInfo
    gpus: tuple[GPUInfo, ...]
    batteries: tuple[BatteryInfo, ...]
    thermals: tuple[ThermalReading, ...]
    computer: ComputerInfo | None = None


CHASSIS_KINDS = {3: "Desktop", 4: "Desktop", 5: "Desktop", 6: "Desktop", 7: "Desktop", 8: "Laptop", 9: "Laptop", 10: "Laptop", 13: "All-in-one",
                 14: "Laptop", 15: "Desktop", 16: "Desktop", 30: "Tablet", 31: "Convertible laptop", 32: "Detachable laptop", 35: "Mini PC", 36: "Mini PC"}
PLACEHOLDER_NAMES = ("to be filled by o.e.m.", "system product name", "system manufacturer", "default string", "not specified", "none", "unknown")


def gpu_model_name(vendor: str | None, device: str | None) -> str | None:
    """"Intel" + "Kaby Lake-R GT2 [UHD Graphics 620]" -> "Intel UHD Graphics 620": the bracketed marketing name where there is one."""
    if not device: return None
    bracket = re.search(r"\[([^\]]+)\]\s*$", device)
    name = (bracket.group(1) if bracket else device).strip()
    if not name or name.lower().startswith("device "): return None   # "Device 1234": the database does not know it
    return name if not vendor or name.lower().startswith(vendor.lower()) else f"{vendor} {name}"


def lspci_device(slot: str) -> str | None:
    """The device name the PCI database has for a slot (third quoted field of 'lspci -mm')."""
    import shlex, subprocess
    try: result = subprocess.run(["lspci", "-mm", "-s", slot], text=True, capture_output=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired): return None
    try: fields = shlex.split(result.stdout.strip().splitlines()[0]) if result.returncode == 0 and result.stdout.strip() else []
    except ValueError: return None
    return fields[3] if len(fields) > 3 else None


_VENDORS = {
    "0x1002": "AMD",
    "0x1022": "AMD",
    "0x10de": "NVIDIA",
    "0x1af4": "Virtio",
    "0x8086": "Intel",
}


class HardwareCollector:
    """Collect only bounded local metadata; never reads serial numbers or contents."""

    def __init__(self, proc_root: Path = Path("/proc"), sys_root: Path = Path("/sys"), pci_device=lspci_device) -> None:
        self.proc_root = proc_root
        self.sys_root = sys_root
        self._pci_device = pci_device; self._models: dict[str, str | None] = {}

    def computer(self) -> ComputerInfo:
        dmi = self.sys_root / "class" / "dmi" / "id"
        def field(name: str) -> str | None:
            text = self._read(dmi / name)
            return text if text and text.lower() not in PLACEHOLDER_NAMES else None
        vendor = field("sys_vendor"); model = field("product_name") or field("board_name")
        kind = CHASSIS_KINDS.get(self._number(self._read(dmi / "chassis_type")) or 0)
        date = field("bios_date")
        try: date = datetime.strptime(date, "%m/%d/%Y").strftime("%-d %B %Y") if date else None
        except ValueError: pass
        return ComputerInfo(vendor, model, kind, field("bios_version"), date)

    @staticmethod
    def _read(path: Path) -> str | None:
        try:
            return path.read_text(encoding="utf-8", errors="replace").strip()
        except (OSError, UnicodeError):
            return None

    @staticmethod
    def _number(value: str | None) -> int | None:
        try:
            return int(value) if value is not None else None
        except ValueError:
            return None

    def cpu(self) -> CPUInfo:
        text = self._read(self.proc_root / "cpuinfo") or ""
        blocks = [block for block in text.split("\n\n") if block.strip()]
        fields = []
        for block in blocks:
            fields.append({key.strip(): value.strip() for line in block.splitlines() if ":" in line for key, value in (line.split(":", 1),)})
        first = fields[0] if fields else {}
        model = next((first.get(key, "").strip() for key in ("model name", "Hardware", "Processor") if first.get(key)), None)
        logical = sum(1 for item in fields if "processor" in item) or (len(fields) or None)
        physical_pairs = {(item["physical id"].strip(), item["core id"].strip()) for item in fields if "physical id" in item and "core id" in item}
        physical = len(physical_pairs) if physical_pairs else None
        return CPUInfo(model, logical, physical)

    def memory(self) -> MemoryInfo:
        text = self._read(self.proc_root / "meminfo") or ""
        match = re.search(r"^MemTotal:\s*(\d+)\s*kB", text, re.MULTILINE)
        return MemoryInfo(int(match.group(1)) * 1024 if match else None)

    def gpus(self) -> tuple[GPUInfo, ...]:
        drm = self.sys_root / "class" / "drm"
        try:
            entries = sorted(path for path in drm.iterdir() if re.fullmatch(r"card\d+", path.name))
        except OSError:
            return ()
        adapters = []
        for card in entries:
            device = card / "device"
            vendor_id = self._read(device / "vendor")
            device_id = self._read(device / "device")
            uevent = self._read(device / "uevent") or ""
            driver = next((line.partition("=")[2] for line in uevent.splitlines() if line.startswith("DRIVER=")), None)
            slot = next((line.partition("=")[2] for line in uevent.splitlines() if line.startswith("PCI_SLOT_NAME=")), None)
            vendor = _VENDORS.get((vendor_id or "").lower())
            if slot and slot not in self._models: self._models[slot] = gpu_model_name(vendor, self._pci_device(slot))  # asked once; the model does not change
            adapters.append(GPUInfo(card.name, vendor, device_id, driver, self._models.get(slot) if slot else None))
        return tuple(adapters)

    def batteries(self) -> tuple[BatteryInfo, ...]:
        supplies = self.sys_root / "class" / "power_supply"
        try:
            entries = sorted(supplies.iterdir())
        except OSError:
            return ()
        batteries = []
        for item in entries:
            if (self._read(item / "type") or "").casefold() != "battery":
                continue
            if (self._read(item / "scope") or "").casefold() == "device":
                continue   # the battery of a mouse, a keyboard or a phone plugged in: not this computer's
            design = self._number(self._read(item / "energy_full_design")); unit = "uWh" if design is not None else None
            full = self._number(self._read(item / "energy_full"))
            if design is None or full is None:
                design = self._number(self._read(item / "charge_full_design")); unit = "uAh" if design is not None else None
                full = self._number(self._read(item / "charge_full"))
            health = round(full * 100 / design, 1) if design and full is not None and design > 0 else None
            batteries.append(BatteryInfo(item.name, self._number(self._read(item / "capacity")), self._read(item / "status"), design, full, health, self._number(self._read(item / "cycle_count")), unit))
        return tuple(batteries)

    def thermals(self) -> tuple[ThermalReading, ...]:
        root = self.sys_root / "class" / "thermal"
        try:
            zones = sorted(path for path in root.iterdir() if re.fullmatch(r"thermal_zone\d+", path.name))
        except OSError:
            return ()
        readings = []
        for zone in zones:
            value = self._number(self._read(zone / "temp"))
            if value is None:
                continue
            celsius = value / 1000 if abs(value) >= 1000 else float(value)
            name = self._read(zone / "type") or zone.name
            readings.append(ThermalReading(name, celsius))
        return tuple(readings)

    def collect(self, cancelled: threading.Event | None = None) -> HardwareSnapshot | None:
        cpu = self.cpu()
        if cancelled and cancelled.is_set(): return None
        memory = self.memory()
        if cancelled and cancelled.is_set(): return None
        gpus = self.gpus()
        if cancelled and cancelled.is_set(): return None
        batteries = self.batteries()
        if cancelled and cancelled.is_set(): return None
        return HardwareSnapshot(datetime.now(), cpu, memory, gpus, batteries, self.thermals(), self.computer())

    def collect_dynamic(self) -> tuple[tuple[BatteryInfo, ...], tuple[ThermalReading, ...]]:
        return self.batteries(), self.thermals()


# ---- battery draw ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class BatteryPower:
    watts: float | None          # power flowing out of (or into) the battery right now
    hours: float | None          # until empty when discharging, until full when charging
    status: str                  # Charging, Discharging, Full, Not charging
    percent: int | None


def battery_power(root: Path = Path("/sys/class/power_supply")) -> BatteryPower | None:
    """From the kernel's power-supply files, in either energy (µWh, µW) or charge (µAh, µA) form."""
    try: supplies = sorted(root.iterdir())
    except OSError: return None
    for supply in supplies:
        if _text(supply / "type") != "Battery" or _text(supply / "scope") == "Device": continue   # not a mouse's or a plugged-in phone's battery
        # Some batteries report the flow as negative while discharging; only its size matters here.
        number = lambda name: (abs(value) if (value := _int(supply / name)) is not None and name in ("power_now", "current_now") else value)
        voltage = number("voltage_now")
        watts = number("power_now") / 1e6 if number("power_now") is not None else (number("current_now") * voltage / 1e12 if number("current_now") is not None and voltage else None)
        now, full, rate = number("energy_now"), number("energy_full"), number("power_now")
        if now is None: now, full, rate = number("charge_now"), number("charge_full"), number("current_now")
        status = _text(supply / "status") or ""
        hours = None
        if rate and rate > 0 and now is not None:
            if status == "Discharging": hours = now / rate
            elif status == "Charging" and full is not None: hours = max(0, full - now) / rate
        return BatteryPower(watts if watts and watts > 0.05 else None, hours, status, number("capacity"))
    return None


def _text(path: Path) -> str | None:
    try: return path.read_text(encoding="utf-8").strip()
    except OSError: return None


def _int(path: Path) -> int | None:
    text = _text(path)
    try: return int(text) if text is not None else None
    except ValueError: return None
