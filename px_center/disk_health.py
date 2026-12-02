"""Drive health from each drive's own SMART report, read through UDisks2 (no administrator rights).

A drive in a USB adapter often hides its report from UDisks2. For those, and only when the person asks, the
report is read once with administrator rights by smartctl, which only reads: it changes nothing on the drive.

Like CrystalDiskInfo, each drive gets one status — Good, Caution or Bad — from rules written out
below, plus every value the drive reports. The status only repeats what the drive says about
itself; it cannot predict a sudden failure, and a Good drive still needs backups.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
import json
import re
from pathlib import Path
import shutil
import subprocess
from typing import Callable

GOOD, CAUTION, BAD, UNKNOWN = "Good", "Caution", "Bad", "Unknown"
DRIVE = "org.freedesktop.UDisks2.Drive"
NVME = "org.freedesktop.UDisks2.NVMe.Controller"
ATA = "org.freedesktop.UDisks2.Drive.Ata"
BLOCK = "org.freedesktop.UDisks2.Block"
PARTITION = "org.freedesktop.UDisks2.Partition"
KELVIN = 273.15
DEVICE_NAME = re.compile(r"/dev/(sd[a-z]{1,3}|nvme\d{1,3}n\d{1,3}|mmcblk\d{1,3})")   # whole drives only; nothing else is ever passed to smartctl
TOOL_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"   # smartctl is looked for only where the system installs it
NVME_WARNING_BITS = ("spare", "temperature", "degraded", "readonly", "volatile_mem", "pmr_readonly")   # critical_warning bits 0-5, in UDisks2's names
NO_REPORT_NOTE = "The system could not read health data from this drive. USB sticks have none; a drive in a USB adapter often needs administrator rights to read it."

# NVMe critical warning bits, as UDisks2 names them.
CRITICAL_WARNINGS = {"spare": "spare blocks are below the safe level", "temperature": "temperature is outside the safe range",
                     "degraded": "reliability is degraded by errors", "readonly": "the drive switched itself to read-only",
                     "volatile_mem": "its backup memory failed", "pmr_readonly": "persistent memory is read-only"}
# ATA attributes whose raw value counts damaged or suspect sectors; any count above zero is a caution.
ATA_SECTOR_ATTRIBUTES = {5: "reallocated sectors", 196: "reallocation events", 197: "sectors waiting to be reallocated", 198: "sectors that could not be read"}


@dataclass(frozen=True)
class SmartValue:
    name: str
    value: str
    note: str = ""


@dataclass(frozen=True)
class DriveHealth:
    object_path: str
    model: str
    serial: str
    firmware: str
    size: int
    interface: str               # "NVMe", "SATA", "USB" …
    removable: bool
    rotational: bool | None      # None: unknown
    status: str                  # GOOD / CAUTION / BAD / UNKNOWN
    health_percent: int | None   # remaining rated life where the drive reports it
    reasons: tuple[str, ...]     # why the status is not Good, in plain words
    temperature: float | None
    warning_temperature: float | None
    critical_temperature: float | None
    power_on_hours: int | None
    power_cycles: int | None
    data_read: int | None        # bytes
    data_written: int | None
    unsafe_shutdowns: int | None
    media_errors: int | None
    available_spare: int | None
    spare_threshold: int | None
    selftest: str | None         # last self-test result in the drive's words
    selftest_remaining: int | None
    can_selftest: bool
    details: tuple[SmartValue, ...] = ()
    smart_note: str = ""
    device: str = ""             # "/dev/sda": where the whole drive is, when the system says


@dataclass(frozen=True)
class HealthScan:
    checked_at: datetime
    drives: tuple[DriveHealth, ...]
    message: str = ""


def _get(props: dict, key: str, default=None):
    value = props.get(key, default)
    return value.unpack() if hasattr(value, "unpack") else value


def _temperature(kelvin) -> float | None:
    return round(kelvin - KELVIN, 1) if kelvin and kelvin > 0 else None


def assess_nvme(attributes: dict, critical: list[str], temperature: float | None, warning_temperature: float | None) -> tuple[str, int | None, tuple[str, ...]]:
    """Status, remaining life and reasons for an NVMe drive.

    Bad: the drive raises a critical warning, its spare blocks reach the threshold, or it has used
    all of its rated life. Caution: media errors, 90% of rated life used, or running at or above its
    own warning temperature. Error-log entries alone are not counted: most drives log harmless ones."""
    used = attributes.get("percent_used"); spare = attributes.get("avail_spare"); threshold = attributes.get("spare_thresh")
    health = max(0, 100 - used) if used is not None else None
    bad = [CRITICAL_WARNINGS.get(flag, flag) for flag in critical]
    if spare is not None and threshold is not None and threshold > 0 and spare <= threshold and CRITICAL_WARNINGS["spare"] not in bad:
        bad.append(CRITICAL_WARNINGS["spare"])
    if bad: return BAD, health, tuple(bad)
    caution = []
    if attributes.get("media_errors"): caution.append(f"{attributes['media_errors']} media errors were recorded")
    if used is not None and used >= 100: caution.append("it has used all of its rated write life; drives often keep working past this, but plan to replace it")
    elif used is not None and used >= 90: caution.append(f"{used}% of its rated write life is used")
    if temperature is not None and warning_temperature is not None and temperature >= warning_temperature: caution.append("it is at or above its warning temperature")
    return (CAUTION if caution else GOOD), health, tuple(caution)


def assess_ata(failing: bool, attributes: list[tuple]) -> tuple[str, tuple[str, ...]]:
    """Bad when the drive predicts its own failure; Caution when it counts damaged sectors."""
    if failing: return BAD, ("the drive reports that it is likely to fail",)
    # UDisks2 gives (id, name, flags, value, worst, threshold, pretty, pretty_unit, expansion): the count is "pretty".
    raw = {item[0]: item[6] for item in attributes if len(item) > 6}
    caution = [f"{raw[number]} {label}" for number, label in ATA_SECTOR_ATTRIBUTES.items() if raw.get(number, 0) and raw[number] > 0]
    return (CAUTION if caution else GOOD), tuple(caution)


def nvme_details(attributes: dict) -> tuple[SmartValue, ...]:
    from px_center.storage_cleanup import format_bytes
    rows = []
    labels = {"avail_spare": ("Available spare", "%", "Spare blocks left to replace worn ones"), "spare_thresh": ("Spare threshold", "%", "Below this the drive warns"),
              "percent_used": ("Rated life used", "%", "The maker's estimate; it can pass 100% while the drive still works"),
              "total_data_read": ("Data read", "bytes", ""), "total_data_written": ("Data written", "bytes", ""),
              "ctrl_busy_time": ("Busy time", "min", "Time spent handling commands"), "power_cycles": ("Power cycles", "", ""),
              "unsafe_shutdowns": ("Unsafe shutdowns", "", "Power lost without a clean shutdown"), "media_errors": ("Media errors", "", "Data the drive could not read or write correctly"),
              "num_err_log_entries": ("Error log entries", "", "Includes harmless events; not a sign of failure on its own"),
              "warning_temp_time": ("Minutes above warning temperature", "", ""), "critical_temp_time": ("Minutes above critical temperature", "", "")}
    for key, (name, unit, note) in labels.items():
        if key not in attributes: continue
        value = attributes[key]
        text = format_bytes(value) if unit == "bytes" else f"{value}{unit if unit == '%' else (' ' + unit if unit else '')}"
        rows.append(SmartValue(name, text, note))
    sensors = [_temperature(item) for item in attributes.get("temp_sensors", ()) if item]
    for index, celsius in enumerate(item for item in sensors if item is not None):
        rows.append(SmartValue(f"Temperature sensor {index + 1}", f"{celsius:.0f} °C"))
    return tuple(rows)


def ata_details(attributes: list[tuple]) -> tuple[SmartValue, ...]:
    """(id, name, flags, value, worst, threshold, pretty, pretty_unit, expansion) per UDisks2; shown as id, name, normalised and raw."""
    rows = []
    for item in attributes:
        number, name, _flags, value, worst, threshold = item[:6]
        raw = item[6] if len(item) > 6 else None
        note = "Below the maker's threshold" if threshold and 0 < value <= threshold else ""
        rows.append(SmartValue(f"{number:3d} {name}", f"value {value} · worst {worst} · threshold {threshold} · raw {raw}", note))
    return tuple(rows)


def smartctl_path() -> str | None:
    return shutil.which("smartctl", path=TOOL_PATH)


def admin_read_reason(drive: DriveHealth) -> str | None:
    """Why reading with administrator rights is not offered for this drive, or None when it can be tried."""
    if drive.status != UNKNOWN or drive.can_selftest: return "Its health is already read without administrator rights."
    if not DEVICE_NAME.fullmatch(drive.device): return "The system did not say where this drive is."
    if smartctl_path() is None: return "Reading it with administrator rights needs smartmontools, which is not installed."
    return None


def smartctl_command(device: str, tool: str) -> tuple[str, ...]:
    """The one command that reads a drive's report as administrator. It reads only; no option here writes to the drive."""
    if not DEVICE_NAME.fullmatch(device): raise ValueError("not a whole drive")
    return ("pkexec", tool, "--json", "--all", "--", device)


def health_from_smartctl(drive: DriveHealth, report: dict, now: datetime) -> DriveHealth:
    """The drive with what smartctl's JSON report says about it, judged by the same rules as every other drive."""
    def part(name: str) -> dict:
        value = report.get(name); return value if isinstance(value, dict) else {}
    def whole(value) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    note = f"Read with administrator rights at {now:%H:%M}. Read Again brings newer figures."
    celsius = part("temperature").get("current"); temperature = float(celsius) if isinstance(celsius, (int, float)) and celsius > 0 else None
    firmware = drive.firmware or (report.get("firmware_version") if isinstance(report.get("firmware_version"), str) else "")
    log = part("nvme_smart_health_information_log")
    if log:
        names = {"percentage_used": "percent_used", "available_spare": "avail_spare", "available_spare_threshold": "spare_thresh", "power_cycles": "power_cycles",
                 "unsafe_shutdowns": "unsafe_shutdowns", "media_errors": "media_errors", "num_err_log_entries": "num_err_log_entries",
                 "controller_busy_time": "ctrl_busy_time", "warning_temp_time": "warning_temp_time", "critical_comp_time": "critical_temp_time"}
        attributes = {ours: whole(log.get(theirs)) for theirs, ours in names.items() if whole(log.get(theirs)) is not None}
        for theirs, ours in (("data_units_read", "total_data_read"), ("data_units_written", "total_data_written")):
            if whole(log.get(theirs)) is not None: attributes[ours] = log[theirs] * 512000   # NVMe counts data in units of 1000 blocks of 512 bytes
        sensors = [item + KELVIN for item in log.get("temperature_sensors", ()) if isinstance(item, (int, float)) and item > 0] if isinstance(log.get("temperature_sensors"), list) else []
        if sensors: attributes["temp_sensors"] = sensors
        bits = whole(log.get("critical_warning")) or 0
        critical = [name for index, name in enumerate(NVME_WARNING_BITS) if bits & (1 << index)]
        status, health, reasons = assess_nvme(attributes, critical, temperature, None)
        return replace(drive, status=status, health_percent=health, reasons=reasons, temperature=temperature, rotational=False, firmware=firmware,
                       power_on_hours=whole(log.get("power_on_hours")), power_cycles=attributes.get("power_cycles"),
                       data_read=attributes.get("total_data_read"), data_written=attributes.get("total_data_written"),
                       unsafe_shutdowns=attributes.get("unsafe_shutdowns"), media_errors=attributes.get("media_errors"),
                       available_spare=attributes.get("avail_spare"), spare_threshold=attributes.get("spare_thresh"),
                       details=nvme_details(attributes), smart_note=note)
    table = part("ata_smart_attributes").get("table"); passed = part("smart_status").get("passed")
    if isinstance(table, list) or isinstance(passed, bool):
        attributes = []
        for row in table if isinstance(table, list) else []:
            if not isinstance(row, dict) or whole(row.get("id")) is None: continue
            raw = row.get("raw", {}).get("value") if isinstance(row.get("raw"), dict) else None
            attributes.append((row["id"], str(row.get("name", "")), 0, whole(row.get("value")) or 0, whole(row.get("worst")) or 0, whole(row.get("thresh")) or 0, whole(raw) or 0))
        status, reasons = assess_ata(passed is False, attributes)
        rotation = whole(report.get("rotation_rate"))
        return replace(drive, status=status, reasons=reasons, temperature=temperature, firmware=firmware, rotational=drive.rotational if rotation is None else rotation > 0,
                       power_on_hours=whole(part("power_on_time").get("hours")), power_cycles=whole(report.get("power_cycle_count")),
                       details=ata_details(attributes), smart_note=note)
    messages = [item.get("string", "") for item in part("smartctl").get("messages", []) if isinstance(item, dict)] if isinstance(part("smartctl").get("messages"), list) else []
    said = f" The tool said: {messages[0]}" if messages and messages[0] else ""
    return replace(drive, smart_note="This drive or its USB adapter does not hand over health data, even with administrator rights." + said)


def read_with_admin(drive: DriveHealth, run: Callable[..., subprocess.CompletedProcess] | None = None, now: datetime | None = None) -> tuple[DriveHealth | None, str | None]:
    """Read one drive's report as administrator (the desktop asks for the password). Returns the drive with its health, or a message."""
    reason = admin_read_reason(drive)
    if reason: return None, reason
    command = smartctl_command(drive.device, smartctl_path())
    try:
        result = (run or subprocess.run)(command, capture_output=True, text=True, timeout=300, check=False)
    except subprocess.TimeoutExpired: return None, "It took too long and was stopped."
    except OSError as error: return None, f"The tool could not be started: {error}."
    if result.returncode == 126: return None, "Permission was not granted."
    if result.returncode == 127: return None, "The password was not accepted, or the tool could not be started."
    try: report = json.loads(result.stdout)   # smartctl's own exit code is a set of flags, not a failure: the report is what counts
    except ValueError: return None, "The tool's answer could not be understood."
    if not isinstance(report, dict): return None, "The tool's answer could not be understood."
    return health_from_smartctl(drive, report, now or datetime.now()), None


def kernel_size(device: str, sys_block: Path = Path("/sys/block")) -> int:
    """A whole drive's size in bytes as the kernel counts it (512-byte sectors), 0 when it cannot be read."""
    try: return int((sys_block / Path(device).name / "size").read_text(encoding="utf-8").strip()) * 512
    except (OSError, ValueError): return 0


class DiskHealthCollector:
    """Reads drives from UDisks2 over the system bus. ``bus_call`` is injectable for tests."""

    def __init__(self, bus_call: Callable[..., object] | None = None) -> None:
        self._bus_call = bus_call

    def _call(self, path: str, interface: str, method: str, args, reply: str):
        if self._bus_call is not None: return self._bus_call(path, interface, method, args, reply)
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        result = bus.call_sync("org.freedesktop.UDisks2", path, interface, method, args, GLib.VariantType.new(reply), Gio.DBusCallFlags.NONE, 15000, None)
        return result.unpack()

    def _options(self):
        from gi.repository import GLib
        return GLib.Variant("(a{sv})", ({},))

    def scan(self) -> HealthScan:
        try:
            objects = self._call("/org/freedesktop/UDisks2", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None, "(a{oa{sa{sv}}})")[0]
        except Exception as error:  # no UDisks2, no system bus
            return HealthScan(datetime.now(), (), f"Drive information is unavailable: {error}.")
        drives = []; devices = self._devices(objects)
        for path, interfaces in sorted(objects.items()):
            if DRIVE not in interfaces: continue
            try:
                drive = replace(self._drive(path, interfaces), device=devices.get(path, ""))
                if not drive.size and drive.device: drive = replace(drive, size=kernel_size(drive.device))   # some NVMe drives report Size 0 to UDisks
                drives.append(drive)
            except Exception as error:  # one odd drive must not hide the others
                drives.append(DriveHealth(path, path.rsplit("/", 1)[-1], "", "", 0, "", False, None, UNKNOWN, None, (f"Could not read this drive: {error}",),
                                          None, None, None, None, None, None, None, None, None, None, None, None, None, False))
        drives.sort(key=lambda item: (item.removable, item.model))
        return HealthScan(datetime.now(), tuple(drives))

    @staticmethod
    def _devices(objects: dict) -> dict[str, str]:
        """Drive object -> its whole-drive device ("/dev/sda"), from the block devices that are not partitions."""
        found: dict[str, str] = {}
        for interfaces in objects.values():
            block = interfaces.get(BLOCK)
            if block is None or PARTITION in interfaces: continue
            drive = _get(block, "Drive", "/"); raw = _get(block, "Device", b"")
            try: name = bytes(raw).rstrip(b"\0").decode()
            except (TypeError, ValueError): continue
            if isinstance(drive, str) and drive != "/" and DEVICE_NAME.fullmatch(name): found.setdefault(drive, name)
        return found

    def _drive(self, path: str, interfaces: dict) -> DriveHealth:
        drive = interfaces[DRIVE]
        bus = _get(drive, "ConnectionBus", "") or ""
        rotation = _get(drive, "RotationRate", -1)
        common = dict(object_path=path, model=_get(drive, "Model", "") or "Unknown drive", serial=_get(drive, "Serial", "") or "",
                      firmware=_get(drive, "Revision", "") or "", size=int(_get(drive, "Size", 0) or 0),
                      removable=bool(_get(drive, "Removable", False)), rotational=None if rotation in (-1, None) else rotation > 0)
        if NVME in interfaces:
            props = interfaces[NVME]
            try: attributes = self._call(path, NVME, "SmartGetAttributes", self._options(), "(a{sv})")[0]
            except Exception: attributes = {}
            temperature = _temperature(_get(props, "SmartTemperature", 0))
            warning = _temperature(attributes.get("wctemp")); critical_temp = _temperature(attributes.get("cctemp"))
            critical = list(_get(props, "SmartCriticalWarning", []) or [])
            status, health, reasons = assess_nvme(attributes, critical, temperature, warning) if attributes else (UNKNOWN, None, ("SMART data could not be read",))
            remaining = _get(props, "SmartSelftestPercentRemaining", -1)
            return DriveHealth(interface="NVMe", status=status, health_percent=health, reasons=reasons, temperature=temperature,
                               warning_temperature=warning, critical_temperature=critical_temp,
                               power_on_hours=_get(props, "SmartPowerOnHours"), power_cycles=attributes.get("power_cycles"),
                               data_read=attributes.get("total_data_read"), data_written=attributes.get("total_data_written"),
                               unsafe_shutdowns=attributes.get("unsafe_shutdowns"), media_errors=attributes.get("media_errors"),
                               available_spare=attributes.get("avail_spare"), spare_threshold=attributes.get("spare_thresh"),
                               selftest=_get(props, "SmartSelftestStatus"), selftest_remaining=remaining if remaining is not None and remaining >= 0 else None,
                               can_selftest=True, details=nvme_details(attributes), **common)
        if ATA in interfaces:
            props = interfaces[ATA]
            if not _get(props, "SmartSupported", False) or not _get(props, "SmartEnabled", False):
                return self._no_smart(common, "SATA", "This drive does not report SMART data, or it is turned off.")
            try: attributes = self._call(path, ATA, "SmartGetAttributes", self._options(), "(a(ysqiiixia{sv}))")[0]
            except Exception: attributes = None
            if attributes is None and not _get(props, "SmartFailing", False):
                status, reasons = UNKNOWN, ("SMART data could not be read",)
            else:
                status, reasons = assess_ata(bool(_get(props, "SmartFailing", False)), attributes or [])
            seconds = _get(props, "SmartPowerOnSeconds", 0)
            remaining = _get(props, "SmartSelftestPercentRemaining", -1)
            return DriveHealth(interface="SATA", status=status, health_percent=None, reasons=reasons, temperature=_temperature(_get(props, "SmartTemperature", 0)),
                               warning_temperature=None, critical_temperature=None, power_on_hours=int(seconds // 3600) if seconds else None,
                               power_cycles=None, data_read=None, data_written=None, unsafe_shutdowns=None, media_errors=None,
                               available_spare=None, spare_threshold=None, selftest=_get(props, "SmartSelftestStatus"),
                               selftest_remaining=remaining if remaining is not None and remaining >= 0 else None,
                               can_selftest=True, details=ata_details(attributes or []), **common)
        label = "USB" if bus == "usb" else (bus.upper() or "Other")
        return self._no_smart(common, label, NO_REPORT_NOTE)

    @staticmethod
    def _no_smart(common: dict, interface: str, note: str) -> DriveHealth:
        return DriveHealth(interface=interface, status=UNKNOWN, health_percent=None, reasons=(), temperature=None, warning_temperature=None,
                           critical_temperature=None, power_on_hours=None, power_cycles=None, data_read=None, data_written=None,
                           unsafe_shutdowns=None, media_errors=None, available_spare=None, spare_threshold=None, selftest=None,
                           selftest_remaining=None, can_selftest=False, smart_note=note, **common)

    def start_selftest(self, drive: DriveHealth, kind: str = "short") -> str | None:
        """Start the drive's own short self-test. Returns an error message, or None when it started.
        The system may ask for your password; the test only reads and checks, it changes no data."""
        interface = NVME if drive.interface == "NVMe" else ATA
        from gi.repository import GLib
        try:
            self._call(drive.object_path, interface, "SmartSelftestStart", GLib.Variant("(sa{sv})", (kind, {})), "()")
            return None
        except Exception as error:
            text = str(error)
            if "NotAuthorized" in text or "not authorized" in text.lower(): return "Permission was not granted."
            return text.split(":", 2)[-1].strip() or "The drive refused to start a self-test."
