"""Small, read-only collectors for the Dashboard.

No command execution, network access, or privileged operations are used here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from my_fedora_center.storage_cleanup import format_bytes, format_memory
import os
from typing import Callable


@dataclass(frozen=True)
class Metric:
    """A displayable system value with an honest unavailable state."""

    label: str
    value: str | None
    detail: str | None = None

    @property
    def available(self) -> bool:
        return self.value is not None


def _read_text(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8")




def _format_duration(seconds: float) -> str:
    total_minutes = max(0, int(seconds // 60))
    days, remainder = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(remainder, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days} day" + ("s" if days != 1 else ""))
    if hours:
        parts.append(f"{hours} hour" + ("s" if hours != 1 else ""))
    if minutes or not parts:
        parts.append(f"{minutes} minute" + ("s" if minutes != 1 else ""))
    return ", ".join(parts[:2])


def _parse_cpu_totals(text: str) -> tuple[int, int]:
    for line in text.splitlines():
        if line.startswith("cpu "):
            fields = [int(value) for value in line.split()[1:]]
            if len(fields) < 4:
                raise ValueError("CPU data is incomplete")
            total = sum(fields[:8])  # guest and guest_nice are already counted in user time
            idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
            return total, idle
    raise ValueError("CPU data is unavailable")


class SystemCollector:
    """Collects only the dashboard information available to the current user."""

    def __init__(
        self,
        *,
        read_text: Callable[[str | Path], str] = _read_text,
        statvfs: Callable[[str], os.statvfs_result] = os.statvfs,
        uname: Callable[[], os.uname_result] = os.uname,
    ) -> None:
        self._read_text = read_text
        self._statvfs = statvfs
        self._uname = uname
        self._last_cpu: tuple[int, int] | None = None

    def cpu_usage(self) -> Metric:
        try:
            total, idle = _parse_cpu_totals(self._read_text("/proc/stat"))
            previous = self._last_cpu
            self._last_cpu = (total, idle)
            if previous is None:
                return Metric("CPU usage", "Ready", "Taking a quick activity reading")
            total_delta = total - previous[0]
            idle_delta = idle - previous[1]
            if total_delta <= 0:
                return Metric("CPU usage", None, "A new measurement was not available")
            usage = max(0.0, min(100.0, 100 * (1 - idle_delta / total_delta)))
            return Metric("CPU usage", f"{usage:.0f}%", "Activity over the last moment")
        except (OSError, ValueError, UnicodeError) as error:
            return Metric("CPU usage", None, f"Could not read processor activity: {error}")

    def memory_usage(self) -> Metric:
        try:
            entries = {}
            for line in self._read_text("/proc/meminfo").splitlines():
                key, value = line.split(":", 1)
                entries[key] = int(value.split()[0]) * 1024
            total = entries["MemTotal"]
            available = entries["MemAvailable"]
            used = total - available
            percent = 100 * used / total if total else 0
            return Metric("Memory", f"{percent:.0f}% used", f"{format_memory(used)} of {format_memory(total)} is in use")
        except (KeyError, OSError, ValueError, UnicodeError) as error:
            return Metric("Memory", None, f"Could not read memory information: {error}")

    def storage(self) -> Metric:
        try:
            data = self._statvfs("/")
            total = data.f_blocks * data.f_frsize
            available = data.f_bavail * data.f_frsize
            used = total - available
            percent = 100 * used / total if total else 0
            return Metric("Available storage", format_bytes(available), f"{percent:.0f}% of the main drive is in use")
        except OSError as error:
            return Metric("Available storage", None, f"Could not read storage information: {error}")

    def fedora_version(self) -> Metric:
        try:
            values = {}
            for line in self._read_text("/etc/os-release").splitlines():
                if "=" in line:
                    key, value = line.split("=", 1)
                    values[key] = value.strip().strip('"')
            name = values.get("PRETTY_NAME") or values.get("NAME")
            if not name:
                raise ValueError("operating-system name is missing")
            return Metric("Fedora version", name, "Your operating system")
        except (OSError, ValueError, UnicodeError) as error:
            return Metric("Fedora version", None, f"Could not read operating-system information: {error}")

    def kernel_version(self) -> Metric:
        try:
            return Metric("Kernel version", self._uname().release, "The Linux version your computer is using")
        except OSError as error:
            return Metric("Kernel version", None, f"Could not read kernel version: {error}")

    def uptime(self) -> Metric:
        try:
            seconds = float(self._read_text("/proc/uptime").split()[0])
            return Metric("Uptime", _format_duration(seconds), "Time since your computer was last restarted")
        except (IndexError, OSError, ValueError, UnicodeError) as error:
            return Metric("Uptime", None, f"Could not read uptime: {error}")
