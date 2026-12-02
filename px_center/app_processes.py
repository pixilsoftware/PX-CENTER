"""Processes grouped under the apps that started them (GTK-free, unprivileged, read-only).

GNOME and Flatpak start every app in its own systemd scope (for example
``app-gnome-brave\\x2dbrowser-8830.scope``); a process's cgroup therefore names its app.
Processes outside an app scope are listed on their own. Disk I/O is only readable for
your own processes; for others it stays None and the page shows "—".
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import os
from pathlib import Path
import re
import time
from typing import Callable

HZ = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
# app-<launcher>-<app id>-<n>.scope  or  app-<launcher>-<app id>@<instance>.service
#            or app-<app id>-<n>.scope (portals and browsers create these without a launcher name)
_LAUNCHERS = r"(?:gnome|flatpak|kde|xfce|cosmic|dbus-:[^-]+)"
_APP_UNIT = (re.compile(rf"^app-{_LAUNCHERS}-(?P<id>.+)-\d+\.scope$"), re.compile(rf"^app-{_LAUNCHERS}-(?P<id>.+?)@[^@]*\.service$"),
             re.compile(r"^app-(?P<id>[A-Za-z][^-]*(?:\.[^-]+)+)-\d+\.scope$"))


@dataclass(frozen=True)
class ProcessReading:
    pid: int
    name: str
    app_id: str | None
    parent_pid: int
    cpu_percent: float
    memory_bytes: int
    swap_bytes: int
    disk_read_rate: float | None
    disk_write_rate: float | None
    uid: int = -1          # owner; -1 when unknown
    cgroup: str = ""       # cgroup path, e.g. /user.slice/.../app.slice/app-gnome-x-1.scope
    state: str = ""        # kernel state letter: R running, S sleeping, T stopped (paused), Z zombie …
    threads: int = 0
    start_ticks: int = 0   # clock ticks after boot


@dataclass
class AppGroup:
    app_id: str
    name: str
    processes: list[ProcessReading] = field(default_factory=list)

    @property
    def cpu_percent(self) -> float: return sum(item.cpu_percent for item in self.processes)
    @property
    def memory_bytes(self) -> int: return sum(item.memory_bytes for item in self.processes)
    @property
    def swap_bytes(self) -> int: return sum(item.swap_bytes for item in self.processes)
    @property
    def disk_rate(self) -> float | None:
        rates = [(item.disk_read_rate or 0) + (item.disk_write_rate or 0) for item in self.processes if item.disk_read_rate is not None]
        return sum(rates) if rates else None


def unescape_systemd(text: str) -> str:
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda match: chr(int(match.group(1), 16)), text)


def app_id_from_cgroup(cgroup: str) -> str | None:
    """The app id from the first app scope or service in a process's cgroup path, unescaped."""
    for line in cgroup.splitlines():
        for component in line.split("::", 1)[-1].split("/"):
            for pattern in _APP_UNIT:
                match = pattern.match(component)
                if match: return unescape_systemd(match.group("id"))
    return None


def _read(path: Path) -> str | None:
    try: return path.read_text(encoding="utf-8", errors="replace")
    except OSError: return None


def private_memory(entry: Path) -> int:
    """Resident minus shared pages (statm): readable for every process and never double-counts shared libraries."""
    try:
        _size, resident, shared = (int(value) for value in (entry / "statm").read_text().split()[:3])
        return max(0, resident - shared) * PAGE
    except (OSError, ValueError):
        return 0


def proportional_memory(pid: int, proc: Path = Path("/proc")) -> int | None:
    """PSS: shared pages split between the processes that share them (only readable for your own processes)."""
    try:
        for line in (proc / str(pid) / "smaps_rollup").read_text().splitlines():
            if line.startswith("Pss:"): return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


PSS_REFRESH_SECONDS = 10.0
_pss_cache: dict[tuple[int, int], tuple[float, int | None]] = {}


def with_proportional_memory(groups: list["AppGroup"], proc: Path = Path("/proc"), clock=time.monotonic) -> None:
    """Use PSS for app processes (sums match what the app really costs); keep private memory where PSS is unreadable.
    PSS walks every memory map of a process, which is costly for large browsers, so each process is read at
    most every PSS_REFRESH_SECONDS."""
    now = clock(); alive = set()
    for group in groups:
        updated = []
        for item in group.processes:
            key = (item.pid, item.start_ticks); alive.add(key)
            cached = _pss_cache.get(key)
            if cached is None or now - cached[0] >= PSS_REFRESH_SECONDS:
                cached = _pss_cache[key] = (now, proportional_memory(item.pid, proc))
            updated.append(replace(item, memory_bytes=cached[1]) if cached[1] is not None else item)
        group.processes = updated
    for key in [key for key in _pss_cache if key not in alive]: del _pss_cache[key]


class ProcessSampler:
    def __init__(self, proc: Path | str = "/proc", clock: Callable[[], float] = time.monotonic) -> None:
        self.proc = Path(proc)
        self._clock = clock
        self._previous: dict[int, tuple[int, int | None, int | None]] = {}
        self._previous_time: float | None = None

    def reset(self) -> None:
        self._previous = {}; self._previous_time = None

    @property
    def primed(self) -> bool:
        """False until a first sample exists: CPU use needs two samples to compare."""
        return self._previous_time is not None

    def sample(self) -> list[ProcessReading]:
        now = self._clock()
        elapsed = now - self._previous_time if self._previous_time is not None else None
        current: dict[int, tuple[int, int | None, int | None]] = {}
        readings = []
        for entry in self.proc.iterdir():
            if not entry.name.isdigit(): continue
            pid = int(entry.name)
            stat = _read(entry / "stat")
            if not stat: continue
            close = stat.rfind(")"); fields = stat[close + 2:].split()
            if len(fields) < 22: continue
            name = stat[stat.find("(") + 1:close]
            ticks = int(fields[11]) + int(fields[12])
            memory = private_memory(entry) if (entry / "statm").exists() else int(fields[21]) * PAGE
            swap = 0; uid = -1; threads = 0
            for line in (_read(entry / "status") or "").splitlines():
                if line.startswith("VmSwap:"): swap = int(line.split()[1]) * 1024
                elif line.startswith("Uid:"): uid = int(line.split()[1])
                elif line.startswith("Threads:"): threads = int(line.split()[1])
            read_bytes = write_bytes = None
            for line in (_read(entry / "io") or "").splitlines():  # None when the process is not yours
                key, _, value = line.partition(":")
                if key == "read_bytes": read_bytes = int(value)
                elif key == "write_bytes": write_bytes = int(value)
            current[pid] = (ticks, read_bytes, write_bytes)
            before = self._previous.get(pid)
            cpu = max(0.0, (ticks - before[0]) / HZ / elapsed * 100) if before and elapsed else 0.0
            def rate(index: int, value: int | None) -> float | None:
                if value is None or not before or not elapsed or before[index] is None: return None
                return max(0.0, (value - before[index]) / elapsed)
            cgroup_text = _read(entry / "cgroup") or ""
            cgroup_path = cgroup_text.splitlines()[0].split("::", 1)[-1] if cgroup_text else ""
            readings.append(ProcessReading(pid, name, app_id_from_cgroup(cgroup_text), int(fields[1]), cpu, memory, swap,
                                           rate(1, read_bytes), rate(2, write_bytes), uid, cgroup_path, fields[0], threads, int(fields[19])))
        self._previous, self._previous_time = current, now
        return readings


def resolve_apps(readings: list[ProcessReading], app_name: Callable[[str], str | None]) -> dict[int, str]:
    """pid -> app id. A process belongs to the app named by its own scope when that app is installed, else to the app
    its program is named after, else to the nearest ancestor that does (browsers move helpers into other cgroups)."""
    names: dict[str, str | None] = {}
    def known(app_id: str | None) -> bool:
        if app_id is None: return False
        if app_id not in names: names[app_id] = app_name(app_id)
        return names[app_id] is not None
    by_pid = {reading.pid: reading for reading in readings}
    resolved: dict[int, str | None] = {}
    def resolve(pid: int, depth: int = 0) -> str | None:
        if pid in resolved: return resolved[pid]
        reading = by_pid.get(pid)
        if reading is None or pid <= 1 or depth > 32: return None
        resolved[pid] = None  # guards against cycles while walking
        # Its own scope names an installed app; or the program itself is named like one (an app that moves itself into a
        # scope with another id, as Electron apps do, would otherwise be listed as loose processes); or an ancestor's does.
        if known(reading.app_id): app = reading.app_id
        elif known(reading.name): app = reading.name
        else: app = resolve(reading.parent_pid, depth + 1)
        resolved[pid] = app
        return app
    return {reading.pid: app for reading in readings if (app := resolve(reading.pid)) is not None}


def group_by_app(readings: list[ProcessReading], app_name: Callable[[str], str | None]) -> tuple[list[AppGroup], list[ProcessReading]]:
    """Split readings into app groups (largest CPU first) and the remaining processes."""
    owners = resolve_apps(readings, app_name)
    groups: dict[str, AppGroup] = {}
    others = []
    for reading in readings:
        app_id = owners.get(reading.pid)
        if app_id is None:
            others.append(reading); continue
        group = groups.get(app_id)
        if group is None:
            group = groups[app_id] = AppGroup(app_id, app_name(app_id) or app_id)
        group.processes.append(reading)
    for group in groups.values(): group.processes.sort(key=lambda item: item.cpu_percent, reverse=True)
    ordered = sorted(groups.values(), key=lambda group: (group.cpu_percent, group.memory_bytes), reverse=True)
    others.sort(key=lambda item: (item.cpu_percent, item.memory_bytes), reverse=True)
    return ordered, others
