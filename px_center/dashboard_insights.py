"""GTK-free rules that turn local readings into Dashboard attention items and summaries.

Items are reminders based on locally measured values; they never claim a diagnosis.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re

from px_center.collectors import Metric
from px_center.diagnostics import JournalScan
from px_center.hardware import BatteryInfo
from px_center.network_usage import BudgetUsage, format_usage_bytes
from px_center.performance import ProcessUse
from px_center.startup_check import StartupResult
from px_center.storage_cleanup import StorageSpace, format_bytes, format_memory
from px_center.updates import UpdateCheck

STORAGE_ATTENTION_PERCENT = 90
BATTERY_HEALTH_ATTENTION_PERCENT = 50
BUDGET_NEAR_PERCENT = 80
JOURNAL_ERROR_PRIORITY = 3  # syslog: 0 emergency … 3 error


@dataclass(frozen=True)
class AttentionItem:
    page: str
    icon_name: str
    title: str
    detail: str
    category: str = ""   # the notification category it belongs to (notifications.CATEGORIES)
    key: str = ""        # stable while the same thing stays true, so it is announced once


def _item(category: str, key: str, page: str, icon_name: str, title: str, detail: str) -> AttentionItem:
    return AttentionItem(page, icon_name, title, detail, category, key)


MEMORY_LOW_PERCENT = 10      # less than this share of memory left for apps counts as nearly full
BATTERY_LOW_PERCENT = 15     # at or below this charge, while running on battery


def usage_percentage(metric: Metric) -> float | None:
    """Read a real percentage from a collector Metric; never invent one."""
    if not metric.available:
        return None
    for text in (metric.value, metric.detail):
        match = re.search(r"(\d+(?:\.\d+)?)%", text or "")
        if match:
            return max(0.0, min(100.0, float(match.group(1))))
    return None


def battery_health(battery: BatteryInfo) -> float | None:
    if battery.health_percent is not None:
        return battery.health_percent
    if battery.full_capacity and battery.design_capacity:
        return battery.full_capacity * 100 / battery.design_capacity
    return None


def attention_items(
    storage: StorageSpace | None = None,
    batteries: tuple[BatteryInfo, ...] = (),
    budget: BudgetUsage | None = None,
    network_name: str | None = None,
    failed_services: int | None = None,
    network_connected: bool = True,
    settings=None,
    update_check=None,
    disk_scan=None,
    restart_packages: tuple[str, ...] = (),
    offline_pending: bool = False,
    firmware=None,
    new_fedora: int | None = None,
    hot: tuple[tuple[str, float, float], ...] = (),
    memory=None,
    backup_reminder: tuple[str, str] | None = None,
) -> tuple[AttentionItem, ...]:
    """settings: a settings.Settings with the user's thresholds; None keeps the defaults."""
    storage_limit = settings.storage_attention_percent if settings else STORAGE_ATTENTION_PERCENT
    battery_limit = settings.battery_health_attention_percent if settings else BATTERY_HEALTH_ATTENTION_PERCENT
    near_limit = settings.wifi_near_percent if settings else BUDGET_NEAR_PERCENT
    items: list[AttentionItem] = []
    if storage is not None and storage.used_percent is not None and storage.used_percent >= storage_limit:
        items.append(_item("storage", "storage", 
            "storage", "drive-harddisk-symbolic",
            f"Main drive is {storage.used_percent:.0f}% full",
            f"{format_bytes(storage.available_bytes)} free. Review large or temporary files.",
        ))
    for battery in batteries:
        health = battery_health(battery)
        if health is not None and health < battery_limit:
            items.append(_item("battery", f"battery:{battery.name}:worn", 
                "hardware", "battery-level-20-symbolic",
                f"Battery holds {health:.0f}% of its design capacity",
                f"{battery.name}: it will run for less time than when new.",
            ))
    if budget is not None and budget.percentage is not None and budget.limit_bytes:
        where = f" on {network_name}" if network_name else ""
        used = format_usage_bytes(budget.used.total_bytes)
        allowance = format_usage_bytes(budget.limit_bytes)
        away = "" if network_connected else " Not connected to it right now."
        if budget.percentage >= 100:
            items.append(_item("network", f"network:{network_name}:exceeded", "network", "network-wireless-symbolic", f"Data allowance exceeded{where}",
                                       f"{used} recorded of {allowance} this cycle ({budget.percentage:.0f}%). Local estimate, not a carrier balance.{away}"))
        elif budget.percentage >= near_limit:
            items.append(_item("network", f"network:{network_name}:near", "network", "network-wireless-symbolic", f"Data allowance nearly used{where}",
                                       f"{used} recorded of {allowance} this cycle ({budget.percentage:.0f}%). Local estimate, not a carrier balance.{away}"))
    for battery in batteries:
        if battery.percentage is not None and battery.percentage <= BATTERY_LOW_PERCENT and (battery.status or "") == "Discharging":
            items.append(_item("battery", f"battery:{battery.name}:low", "hardware", "battery-level-20-symbolic", f"Battery is at {battery.percentage}%",
                               "The computer is running on battery. Plug it in soon so you do not lose unsaved work."))
    if memory is not None and memory.total and (memory.cache + memory.free) * 100 / memory.total < MEMORY_LOW_PERCENT:
        items.append(_item("memory", "memory", "performance", "media-flash-symbolic", "Memory is nearly full",
                           f"Only {format_memory(memory.cache + memory.free)} is left for apps, so the computer may slow down. Close apps you are not using; Performance shows which use the most."))
    for name, value, limit in hot:
        items.append(_item("temperature", f"temperature:{name}", "sensors", "dialog-warning-symbolic", f"{name} is running very hot",
                                   f"About {round(value / 5) * 5:.0f} °C; its limit is {limit:.0f} °C. Close heavy apps and keep the air vents clear."))
    if failed_services:
        noun = "service" if failed_services == 1 else "services"
        items.append(_item("services", "services", "services", "dialog-error-symbolic", f"{failed_services} {noun} reported a failure",
                                   "A background service stopped with an error. Open System Services for details."))
    for drive in (disk_scan.drives if disk_scan is not None else ()):
        if drive.status == "Bad":
            items.append(_item("drives", f"drives:{drive.model}:Bad", "disk_health", "drive-harddisk-symbolic", f"{drive.model} reports a serious problem",
                                       "Back up your files now. " + (drive.reasons[0][0].upper() + drive.reasons[0][1:] + "." if drive.reasons else "Open Disk Health for details.")))
        elif drive.status == "Caution":
            items.append(_item("drives", f"drives:{drive.model}:Caution", "disk_health", "drive-harddisk-symbolic", f"{drive.model} reports something to watch",
                                       (drive.reasons[0][0].upper() + drive.reasons[0][1:] + ". " if drive.reasons else "") + "Make sure your backups are current."))
    urgent = [item for source in (update_check.sources if update_check is not None else ()) for item in source.updates
              if getattr(item, "kind", "") == "security" and getattr(item, "severity", "") in ("Critical", "Important")]
    if urgent:
        critical = sum(1 for item in urgent if item.severity == "Critical")
        names = ", ".join(dict.fromkeys(item.display_name for item in urgent[:3]))
        items.append(_item("updates", "updates:security", "updates", "software-update-urgent-symbolic",
                                   f"{len(urgent)} important security update{'s' if len(urgent) != 1 else ''}" + (f", {critical} critical" if critical else ""),
                                   f"Including {names}. Install them from System Updates."))
    if offline_pending:
        items.append(_item("restart", "restart", "updates", "system-reboot-symbolic", "Updates are waiting for a restart",
                                   "They are prepared and install the next time the computer restarts."))
    elif restart_packages:
        names = ", ".join(restart_packages[:3]) + (" and more" if len(restart_packages) > 3 else "")
        items.append(_item("restart", "restart", "updates", "system-reboot-symbolic", "Restart to finish updating",
                                   f"{names} {'was' if len(restart_packages) == 1 else 'were'} updated since the computer started and take effect only after a restart."))
    if firmware:
        names = ", ".join(update.name for update in firmware[:3])
        items.append(_item("updates", "updates:firmware", "maintenance", "application-x-firmware-symbolic",
                                   f"{len(firmware)} firmware update{'s' if len(firmware) != 1 else ''} available",
                                   f"{names}. Firmware updates often fix security issues; install them from Maintenance."))
    if new_fedora:
        items.append(_item("updates", f"updates:fedora{new_fedora}", "maintenance", "software-update-available-symbolic", f"Fedora {new_fedora} is available",
                                   "Upgrade from Maintenance when you are ready; install your updates and back up your files first."))
    if backup_reminder is not None:   # the key stays the same while a backup stays overdue, so it is announced once
        items.append(_item("backup", "backup:old", "backup", "document-save-symbolic", backup_reminder[0], backup_reminder[1]))
    return tuple(items)


HOT_MARGIN = 10.0   # degrees below a part's own limit at which it counts as very hot


def part_temperatures(devices) -> tuple[tuple[str, float, float | None], ...]:
    """(part, °C, its own limit or None) for the Dashboard: the processor first, one row per part, no per-core rows."""
    from px_center.sensors import organize
    rows = []
    for name, reading in organize(devices).temperatures:
        if name.startswith("Core ") or reading.value is None: continue
        title = "Processor" if name == "CPU package" else ("Graphics" if name.startswith("GPU") else name)
        if any(existing == title for existing, _value, _limit in rows): continue  # GPU edge/hotspot/memory: the first is enough here
        rows.append((title, reading.value, reading.critical or reading.high))
    return tuple(rows)


def processor_temperature(devices) -> float | None:
    """The processor's temperature from a Sensors sample, or None when it reports none."""
    return next((value for name, value, _limit in part_temperatures(devices) if name == "Processor"), None)


WEEK_METRICS = (("Processor use", "cpu_average", "%"), ("Memory use", "memory_average", "%"), ("Processor temperature (highest)", "temperature_peak", " °C"))


def week_series(days: dict, today, field: str, length: int = 7) -> list:
    """(date, rounded value or None) for the last `length` days, oldest first; a day without records stays None."""
    from datetime import timedelta
    series = []
    for offset in range(length - 1, -1, -1):
        day = today - timedelta(days=offset); record = days.get(day)
        value = getattr(record, field) if record is not None else None
        series.append((day, None if value is None else int(round(value))))
    return series


def week_caption(series: list, title: str, unit: str) -> tuple[str, int | None]:
    """A sentence comparing today with a typical day, and that typical value (the median of the other recorded days)."""
    recorded = [(day, value) for day, value in series if value is not None]
    if not recorded: return ("Nothing is recorded yet. History is saved while the Dashboard is open, or all the time with background recording on in Settings; it is kept for 7 days.", None)
    today_value = series[-1][1]; earlier = sorted(value for day, value in recorded if day != series[-1][0])
    if not earlier or today_value is None:
        return (f"{title} on {len(recorded)} recorded day{'s' if len(recorded) != 1 else ''}. A comparison with a typical day appears once there are two days of history.", None)
    typical = earlier[len(earlier) // 2] if len(earlier) % 2 else round((earlier[len(earlier) // 2 - 1] + earlier[len(earlier) // 2]) / 2)
    difference = today_value - typical
    verdict = "about the same as" if abs(difference) <= max(2, typical * 0.1) else ("higher than" if difference > 0 else "lower than")
    return (f"Today: {today_value}{unit}, {verdict} a typical day this week ({typical}{unit}). Hollow ticks are days with no record.", typical)


def hot_parts(parts) -> tuple[tuple[str, float, float], ...]:
    return tuple((name, value, limit) for name, value, limit in parts if limit is not None and value >= limit - HOT_MARGIN)


def part_temperature_caption(parts) -> str:
    if not parts: return "This computer reports no temperatures."
    name, value, limit = max(parts, key=lambda item: item[1])
    hot = hot_parts(parts)
    if hot: return f"{hot[0][0]} is at {hot[0][1]:.0f} °C, within {HOT_MARGIN:.0f} °C of its limit ({hot[0][2]:.0f} °C). The computer slows itself down to stay safe; close heavy apps and keep the vents clear."
    return f"{name} is the warmest part at {value:.0f} °C" + (f", {limit - value:.0f} °C below its own limit." if limit else ".") + " Each bar is measured against the same scale."


def conditions_from(items) -> list:
    """The attention items as notification conditions (the ones that carry a category and a key)."""
    from px_center.notifications import Condition
    return [Condition(item.key, item.category, item.title, item.detail, item.page) for item in items if item.key and item.category]


def updates_summary(check: UpdateCheck | None) -> str:
    if check is None:
        return "Not checked this session"
    usable = [source for source in check.sources if source.state in ("updates_available", "no_updates")]
    if not usable:
        return f"Last check at {check.checked_at:%H:%M} did not return usable data"
    total = sum(len(source.updates) for source in usable)
    kind = "online" if check.fresh else "cached"
    found = "No updates found" if total == 0 else f"{total} update{'s' if total != 1 else ''} available"
    return f"{found} · {kind} check at {check.checked_at:%H:%M}"


def startup_summary(result: StartupResult | None) -> str:
    if result is None:
        return "Not measured this session"
    if result.total_seconds is None:
        return "Last check did not report a startup time"
    return f"Last startup took {result.total_seconds:.1f} s"


def journal_summary(scan: JournalScan | None) -> str:
    if scan is None:
        return "Not loaded this session"
    errors = sum(1 for event in scan.events if event.severity is not None and event.severity <= JOURNAL_ERROR_PRIORITY)
    noun = "error" if errors == 1 else "errors"
    return f"{errors} {noun} in the loaded sample · {scan.checked_at:%H:%M}"


# ---- chart data and captions (Proposal A grid) --------------------------------

HISTORY_SECONDS = 600  # keep the last ten minutes of 2-second samples


@dataclass(frozen=True)
class Sample:
    at: datetime
    cpu: float | None
    memory: float | None
    download: float | None
    upload: float | None


class ActivityHistory:
    """In-memory samples since the Dashboard started; nothing is persisted or invented."""

    def __init__(self, seconds: int = HISTORY_SECONDS, interval: int = 2) -> None:
        self.samples: deque[Sample] = deque(maxlen=max(2, seconds // interval))
        self.started_at: datetime | None = None

    def add(self, sample: Sample) -> None:
        if self.started_at is None: self.started_at = sample.at
        self.samples.append(sample)

    def values(self, field_name: str) -> list[tuple[datetime, float]]:
        return [(item.at, getattr(item, field_name)) for item in self.samples if getattr(item, field_name) is not None]

    def window_label(self) -> str:
        if not self.samples: return "Collecting…"
        first = self.samples[0].at
        if self.started_at is not None and first == self.started_at:
            return f"Since {first:%H:%M}"
        return "Last 10 minutes"


@dataclass(frozen=True)
class MemoryBreakdown:
    total: int
    apps: int
    cache: int
    free: int


def memory_breakdown(meminfo: str) -> MemoryBreakdown | None:
    """Split MemTotal into apps (not available), reclaimable cache, and free; the parts sum to the total."""
    values: dict[str, int] = {}
    for line in meminfo.splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit(): values[name] = int(parts[0]) * 1024
    total, available = values.get("MemTotal"), values.get("MemAvailable")
    if not total or available is None or available > total:
        return None
    free = min(values.get("MemFree", 0), available)  # the rest of "available" is cache the kernel can reclaim
    return MemoryBreakdown(total, total - available, available - free, free)


def read_memory_breakdown(path: str = "/proc/meminfo") -> MemoryBreakdown | None:
    try:
        with open(path, encoding="utf-8") as handle: return memory_breakdown(handle.read())
    except OSError:
        return None


# Linux driver and ACPI names for common sensors; anything else keeps its own name.
SENSOR_NAMES = {"x86_pkg_temp": "CPU package", "acpitz": "ACPI zone", "B0D4": "Processor thermal device", "TCPU": "Processor thermal device",
                "coretemp": "CPU cores", "k10temp": "CPU (AMD)", "zenpower": "CPU (AMD)", "amdgpu": "AMD graphics", "nouveau": "NVIDIA graphics",
                "nvme": "NVMe drive", "iwlwifi": "Wi-Fi card", "iwlwifi_1": "Wi-Fi card", "thinkpad": "ThinkPad embedded controller",
                # Intel Dynamic Platform and Thermal Framework (DPTF) zones on many laptops
                "INT3400 Thermal": "Thermal framework", "SEN1": "Board sensor 1", "SEN2": "Board sensor 2", "SEN3": "Board sensor 3",
                "SEN4": "Board sensor 4", "SEN5": "Board sensor 5", "TMEM": "Memory area", "TSKN": "Laptop surface", "TAMB": "Inside air"}


def sensor_name(identifier: str) -> str:
    if identifier.startswith("pch_"): return "Chipset"
    return SENSOR_NAMES.get(identifier, identifier)


def activity_caption(history: ActivityHistory) -> str:
    cpu = history.values("cpu"); memory = history.values("memory")
    if len(cpu) < 3:
        return "Collecting live readings. The chart fills in as the Dashboard stays open."
    average = sum(value for _at, value in cpu) / len(cpu)
    peak_at, peak = max(cpu, key=lambda item: item[1])
    text = f"CPU averaged {average:.0f}% and peaked at {peak:.0f}% at {peak_at:%H:%M}"
    if memory:
        low = min(value for _at, value in memory); high = max(value for _at, value in memory)
        text += f"; memory stayed between {low:.0f}% and {high:.0f}%." if high - low >= 1 else f"; memory held steady at {high:.0f}%."
    return text


def memory_users(readings, app_name, limit: int = 4) -> list[tuple[str, int]]:
    """(name, bytes) of what uses the most memory: each app with all its processes together, other programs by name.
    The figure is private memory (pages nothing else shares), so adding processes up never counts a page twice."""
    from px_center.app_processes import group_by_app
    groups, others = group_by_app(readings, app_name)
    rows: dict[str, int] = {}
    for group in groups: rows[group.name] = rows.get(group.name, 0) + group.memory_bytes
    for reading in others: rows[reading.name] = rows.get(reading.name, 0) + reading.memory_bytes
    return sorted(((name, value) for name, value in rows.items() if value > 0), key=lambda row: row[1], reverse=True)[:limit]


def memory_caption(memory: MemoryBreakdown | None) -> str:
    if memory is None: return "Memory details are unavailable."
    return (f"Apps are using {format_memory(memory.apps)}. {format_memory(memory.cache)} is cache that Fedora "
            f"gives back when apps need it, so {format_memory(memory.cache + memory.free)} is effectively available.")


def temperature_caption(readings: list[tuple[str, float]]) -> str:
    if not readings: return "No temperature sensors were readable."
    name, value = max(readings, key=lambda item: item[1])
    text = f"{sensor_name(name)} is the warmest of {len(readings)} sensor{'s' if len(readings) != 1 else ''} at {value:.0f} °C."
    inactive = sum(1 for _name, reading in readings if reading <= 0)
    if inactive:
        text += f" {inactive} report{'s' if inactive == 1 else ''} 0 °C, which usually means {'it is' if inactive == 1 else 'they are'} not active."
    return text


def process_caption(processes: list[ProcessUse]) -> str:
    if not processes: return "Measuring processes…"
    top = max(processes, key=lambda item: item.cpu_percent)
    if top.cpu_percent < 1: return "No process is using noticeable CPU right now."
    return f"{top.name} is using the most CPU right now ({top.cpu_percent:.0f}% of one core)."


def daily_series(totals: dict[date, int], today: date, days: int = 30) -> list[tuple[date, int | None]]:
    """One entry per day, oldest first; None marks a day with no record (not zero usage)."""
    return [(day, totals.get(day)) for day in (today - timedelta(days=offset) for offset in range(days - 1, -1, -1))]


def wifi_caption(series: list[tuple[date, int | None]], network: str | None) -> str:
    recorded = [(day, value) for day, value in series if value is not None]
    if not recorded: return "No data usage has been recorded in the last 30 days."
    today_value = series[-1][1]
    busiest_day, busiest = max(recorded, key=lambda item: item[1])
    total = sum(value for _day, value in recorded)
    where = f" on {network}" if network else ""
    today_text = f"{format_usage_bytes(today_value)} today" if today_value is not None else "Nothing recorded today"
    return (f"{today_text}{where} · {format_usage_bytes(total)} over {len(recorded)} recorded day{'s' if len(recorded) != 1 else ''} · "
            f"busiest {busiest_day:%b %-d} ({format_usage_bytes(busiest)}).")


# ---- page insights --------------------------------------------------------------

BEFORE_LINUX_PHASES = ("Firmware", "Boot loader")


def startup_phase_caption(phases: tuple, total: float | None) -> str:
    """Explain where startup time went; phases are (name, seconds) objects from systemd-analyze."""
    if not phases: return ""
    whole = total or sum(phase.seconds for phase in phases)
    if whole <= 0: return ""
    largest = max(phases, key=lambda phase: phase.seconds)
    text = f"{largest.name} took the longest: {largest.seconds:.1f} s ({largest.seconds * 100 / whole:.0f}% of startup)."
    before = sum(phase.seconds for phase in phases if phase.name in BEFORE_LINUX_PHASES)
    if before > 0:
        text += f" {before:.1f} s ({before * 100 / whole:.0f}%) passed before Linux started, in the computer's firmware and boot loader."
    return text


def journal_breakdown(events) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """Counts per severity group (fixed order) and the five busiest sources in a journal sample."""
    groups = {"Errors and critical": 0, "Warnings": 0, "Notices and info": 0, "Unknown severity": 0}
    sources: dict[str, int] = {}
    for event in events:
        if event.severity is None: groups["Unknown severity"] += 1
        elif event.severity <= JOURNAL_ERROR_PRIORITY: groups["Errors and critical"] += 1
        elif event.severity == 4: groups["Warnings"] += 1
        else: groups["Notices and info"] += 1
        name = event.identifier or event.unit or event.source
        sources[name] = sources.get(name, 0) + 1
    severity = [(name, count) for name, count in groups.items() if count or name != "Unknown severity"]
    busiest = sorted(sources.items(), key=lambda pair: pair[1], reverse=True)[:5]
    return severity, busiest


def journal_caption(events) -> str:
    events = list(events)
    if not events: return "No events were retrieved for this sample."
    severity, busiest = journal_breakdown(events)
    counts = dict(severity)
    errors, warnings = counts.get("Errors and critical", 0), counts.get("Warnings", 0)
    text = f"{errors} error{'s' if errors != 1 else ''} and {warnings} warning{'s' if warnings != 1 else ''} among {len(events)} events."
    if busiest:
        name, count = busiest[0]
        text += f" {name} wrote the most ({count}); a busy source is not necessarily a problem."
    return text


def read_load_average(path: str = "/proc/loadavg") -> tuple[float, float, float] | None:
    try:
        with open(path, encoding="utf-8") as handle: values = handle.read().split()[:3]
        return float(values[0]), float(values[1]), float(values[2])
    except (OSError, ValueError, IndexError):
        return None


def load_caption(load: tuple[float, float, float] | None, cpus: int | None) -> str:
    """Load average = tasks running or waiting to run, averaged; compare it with the number of logical CPUs."""
    if load is None or not cpus: return "Load average is unavailable."
    one, _five, fifteen = load
    share = one * 100 / cpus
    if one < cpus * 0.7: verdict = "the system has plenty of headroom"
    elif one <= cpus: verdict = "the system is busy but keeping up"
    else: verdict = "more work is waiting than the CPUs can run at once"
    trend = "rising" if one > fifteen * 1.2 else "falling" if one < fifteen * 0.8 else "steady"
    return f"About {one:.1f} tasks were running or waiting for {cpus} logical CPUs ({share:.0f}%): {verdict}. Load is {trend} compared with 15 minutes ago."


def split_on_gaps(points: list[tuple[datetime, float]], max_gap_seconds: float) -> list[list[tuple[datetime, float]]]:
    """Split a time series wherever readings stop, so a chart never draws a line through time with no data."""
    segments: list[list[tuple[datetime, float]]] = []
    for point in points:
        if segments and (point[0] - segments[-1][-1][0]).total_seconds() <= max_gap_seconds:
            segments[-1].append(point)
        else:
            segments.append([point])
    return segments


INACTIVE_NOTE = "likely off"


def ranked_sensor_rows(readings: list[tuple[str, float]], namer=None) -> list[tuple[str, float, str]]:
    """Warmest first, duplicate names numbered (ACPI zone 1, 2 …) and 0 °C readings flagged, not hidden.

    Returns (display name, celsius, identifier) per reading.
    """
    namer = namer or sensor_name
    totals: dict[str, int] = {}
    for name, _value in readings: totals[name] = totals.get(name, 0) + 1
    seen: dict[str, int] = {}
    rows = []
    for name, value in sorted(readings, key=lambda item: item[1], reverse=True):
        seen[name] = seen.get(name, 0) + 1
        label = namer(name) + (f" {seen[name]}" if totals[name] > 1 else "")
        if value <= 0: label += f" · {INACTIVE_NOTE}"
        rows.append((label, value, name))
    return rows


def history_caption(minutes, window_hours: int) -> str:
    """Caption for saved per-minute history; says how much of the window was actually recorded."""
    if not minutes:
        return (f"No activity has been recorded in the last {window_hours} hours. History is saved while the Dashboard is open, or all the time with background recording on in Settings.")
    recorded_hours = len(minutes) / 60
    average = sum(item.cpu_average * item.samples for item in minutes) / sum(item.samples for item in minutes)
    peak = max(minutes, key=lambda item: item.cpu_peak)
    memory = sum(item.memory_average for item in minutes) / len(minutes)
    when = f"{peak.at:%a %H:%M}" if window_hours > 24 else f"{peak.at:%H:%M}"
    return (f"{recorded_hours:.1f} of the last {window_hours} hours were recorded. In that time CPU averaged {average:.0f}% "
            f"and peaked at {peak.cpu_peak:.0f}% at {when}; memory averaged {memory:.0f}%. "
            "History is saved while the Dashboard is open, or all the time with background recording on in Settings.")


# ---- customisable layout ------------------------------------------------------------
DEFAULT_CARD_ORDER = ("activity", "panel", "memory", "temperatures", "processes", "wifi", "power", "changes", "week")
# How many columns a card prefers, per width class; anything not listed takes one column.
CARD_SPANS = {"wide": {"activity": 2}, "wide_without_panel": {"activity": 2, "wifi": 2}, "medium": {"activity": 2, "panel": 2}}


def _flow(names: list[str], columns: int, spans: dict[str, int], first_row: int = 0, first_column: int = 0) -> tuple[list[tuple[str, int, int, int, int]], int]:
    """Fill rows left to right; when the next card does not fit, the last card of the row widens
    to the edge, so a hidden card never leaves a hole. Returns placements and rows used."""
    placements: list[list] = []; row = first_row; used = 0
    for name in names:
        width = min(spans.get(name, 1), columns)
        if used + width > columns:
            placements[-1][3] += columns - used; row += 1; used = 0
        placements.append([name, first_column + used, row, width, 1]); used += width
    if placements and used < columns: placements[-1][3] += columns - used
    rows = (row - first_row + 1) if placements else 0
    return [tuple(item) for item in placements], rows


def card_placements(cards: tuple[str, ...] | list[str], layout: str) -> list[tuple[str, int, int, int, int]]:
    """(name, column, row, width, height) for the shown cards, in their chosen order.

    Wide: the attention panel, when shown, is a column on the right beside the other cards.
    Medium (and compact, which differs only in its tiles): two columns. Narrow: one column."""
    cards = list(cards)
    if layout == "narrow":
        # With the original order, attention comes first on a narrow screen; a custom order is kept as chosen.
        if tuple(cards) == DEFAULT_CARD_ORDER: cards = ["panel"] + [name for name in cards if name != "panel"]
        return [(name, 0, index, 1, 1) for index, name in enumerate(cards)]
    if layout in ("medium", "compact"):
        return _flow(cards, 2, CARD_SPANS["medium"])[0]
    if "panel" in cards:
        others = [name for name in cards if name != "panel"]
        placements, rows = _flow(others, 2, CARD_SPANS["wide"])
        return placements + [("panel", 2 if others else 0, 0, 1 if others else 3, max(rows, 1))]
    return _flow(cards, 3, CARD_SPANS["wide_without_panel"])[0]


TILE_SPAN = 60   # a row's width in notional columns: 1 to 5 tiles share it evenly
TILES_PER_ROW = {"wide": 5, "medium": 5, "compact": 3, "narrow": 2}   # 200 points each must fit beside the menu


def tile_placements(tiles: tuple[str, ...] | list[str], layout: str) -> list[tuple[str, int, int, int, int]]:
    """(name, column, row, width, height) for the tiles, in their order: rows as even as can be (seven make 4 and 3), at
    most as many to a row as fit the width class, each row filling the width with tiles of one size."""
    tiles = list(tiles); limit = TILES_PER_ROW.get(layout, 5)
    if not tiles: return []
    rows = -(-len(tiles) // limit); placements = []; start = 0
    for row in range(rows):
        count = len(tiles) // rows + (1 if row < len(tiles) % rows else 0); span = TILE_SPAN // count
        placements += [(name, index * span, row, span, 1) for index, name in enumerate(tiles[start:start + count])]; start += count
    return placements



# ---- Quick look rows for the pages added later ---------------------------------------------------
def disk_summary(scan) -> str:
    if scan is None: return "Not checked yet"
    drives = [drive for drive in scan.drives if drive.status in ("Good", "Caution", "Bad")]
    if not drives: return "No drive shares health data" if not scan.message else "Health data is unavailable"
    worst = next((drive for status in ("Bad", "Caution", "Good") for drive in drives if drive.status == status))
    text = worst.status + (f" ({worst.health_percent}%)" if worst.health_percent is not None else "")
    if worst.temperature is not None: text += f" · {worst.temperature:.0f} °C"
    return text + (f" · {len(drives)} drives" if len(drives) > 1 else "")


def firmware_summary(firmware) -> str:
    if firmware is None: return "Not checked yet"
    updates, _note = firmware
    return f"{len(updates)} update{'s' if len(updates) != 1 else ''} available" if updates else "Up to date in the downloaded information"


# ---- how each Quick look row stands: "good", "warn", "bad", or None while nothing is known ---------------------------
def services_tone(counts) -> str | None:
    return None if counts is None else ("bad" if counts.get("failed", 0) else "good")


def updates_tone(check) -> str | None:
    """Security fixes are what matter: critical or important ones need acting on, others are worth a look; other updates are routine."""
    if check is None: return None
    usable = [source for source in check.sources if source.state in ("updates_available", "no_updates")]
    if not usable: return None
    security = [item for source in usable for item in source.updates if item.kind == "security"]
    if any(item.severity in ("Critical", "Important") for item in security): return "bad"
    return "warn" if security else "good"


def startup_tone(result) -> str | None:
    if result is None or result.total_seconds is None: return None
    return "bad" if result.total_seconds > 90 else "warn" if result.total_seconds > 45 else "good"


def journal_tone(scan) -> str | None:
    """A failure the system called critical or worse needs a look now; ordinary errors are worth a look; none is fine."""
    if scan is None: return None
    severities = [event.severity for event in scan.events if event.severity is not None]
    if any(severity <= 2 for severity in severities): return "bad"
    return "warn" if any(severity <= JOURNAL_ERROR_PRIORITY for severity in severities) else "good"


def disk_tone(scan) -> str | None:
    if scan is None: return None
    statuses = {drive.status for drive in scan.drives}
    return "bad" if "Bad" in statuses else "warn" if "Caution" in statuses else "good" if "Good" in statuses else None


def firmware_tone(firmware) -> str | None:
    return None if firmware is None else ("warn" if firmware else "good")


def cleanup_tone(items, used_percent: float | None) -> str | None:
    """Space to free matters as much as the drive is full: the dot follows the main drive."""
    if items is None: return None
    if used_percent is None: return "good"
    return "bad" if used_percent >= 90 else "warn" if used_percent >= 75 else "good"


def sensors_tone(parts) -> str | None:
    """By the part with the least room left to its own limit (100 °C where a part reports none)."""
    if not parts: return None
    room = min((limit if limit is not None else 100.0) - value for _name, value, limit in parts)
    return "bad" if room <= HOT_MARGIN else "warn" if room <= 2.5 * HOT_MARGIN else "good"


def cleanup_summary(items) -> str:
    if items is None: return "Not measured yet"
    total = sum(item.size or 0 for item in items)
    return f"About {format_bytes(total)} can be freed" if items else "Nothing to clean up"


def sensors_summary(thermals) -> str:
    live = [reading for reading in (thermals or ()) if reading.celsius > 0]
    if not live: return "No temperature sensor" if thermals is not None else "Reading…"
    warmest = max(live, key=lambda reading: reading.celsius)
    return f"Warmest: {sensor_name(warmest.name)} {warmest.celsius:.0f} °C"


def power_caption(package: float | None, battery) -> str:
    """One sentence on where power goes; battery figures only where the battery reports them."""
    parts = []
    if battery is not None and battery.watts is not None:
        if battery.status == "Discharging":
            parts.append(f"The battery is supplying {battery.watts:.1f} W" + (f", enough for about {power_duration(battery.hours)} at this rate" if battery.hours else ""))
        elif battery.status == "Charging":
            parts.append(f"The battery is charging at {battery.watts:.1f} W" + (f" and is full in about {power_duration(battery.hours)}" if battery.hours else ""))
    elif battery is not None and battery.status:
        parts.append(f"The battery is {battery.status.lower()}" + (" and the computer runs from the charger" if battery.status in ("Full", "Not charging") else ""))
    if package is not None:
        parts.append(f"the processor package uses {package:.1f} W" + (" of it" if battery is not None and battery.watts else ""))
    text = "; ".join(parts)
    return (text[0].upper() + text[1:] + ".") if text else "This computer does not report its power use."


def power_duration(hours: float | None) -> str:
    if hours is None: return ""
    minutes = round(hours * 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def change_rows(entries, now: datetime) -> list[tuple[str, str, bool]]:
    """(title, subtitle, succeeded) for the newest package transactions."""
    rows = []
    for entry in entries:
        days = (now.date() - entry.when.date()).days
        when = (f"Today at {entry.when:%H:%M}" if days == 0 else f"Yesterday at {entry.when:%H:%M}" if days == 1
                else f"{entry.when:%A}" if days < 7 else f"{entry.when:%d %b %Y}")
        count = f"{entry.changed} package{'s' if entry.changed != 1 else ''}"
        rows.append((entry.summary, f"{when} · {count}" + ("" if entry.ok else " · did not finish"), entry.ok))
    return rows
