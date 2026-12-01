"""Controls for running apps and processes, with safety rules (GTK-free).

Only your own processes can be controlled. Processes that keep the desktop session
alive (gnome-shell, the session's helpers) and My Fedora Center itself are refused,
because stopping them would log you out or close this window. CPU and memory limits are
set on the app's systemd scope with ``--runtime`` so they vanish when the app closes and
can be removed at any time; nothing here needs root or persists across reboots.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import signal
import subprocess
from typing import Callable

from my_fedora_center.app_processes import AppGroup, ProcessReading

SELF_APP_ID = "io.github.myfedoracenter.Dashboard"
SESSION_NAMES = frozenset({
    "gnome-shell", "gnome-session", "gnome-session-binary", "gnome-session-ctl", "systemd", "Xwayland", "mutter-x11-frames",
    "pipewire", "pipewire-pulse", "wireplumber", "dbus-broker", "dbus-broker-launch", "dbus-daemon", "at-spi-bus-launcher",
    "at-spi2-registryd", "xdg-desktop-portal", "xdg-desktop-portal-gnome", "xdg-desktop-portal-gtk", "xdg-document-portal",
    "xdg-permission-store", "gnome-keyring-daemon", "ibus-daemon", "ibus-portal", "ibus-dconf", "ibus-extension-gtk3",
    "ibus-engine-simple", "ibus-x11", "gvfsd", "gvfsd-fuse", "gvfsd-metadata", "gvfs-udisks2-volume-monitor", "dconf-service",
    "evolution-source-registry", "goa-daemon", "gcr-ssh-agent", "ssh-agent", "systemd-logind", "gdm", "gdm-wayland-session",
    "gnome-session-service", "gnome-session-init-worker", "gnome-shell-calendar-server", "flatpak-session-helper", "flatpak-portal",
    "xdg-desktop-portal-gnome", "gnome-remote-desktop-daemon", "gjs-console", "gjs",
})
# The kernel keeps only the first 15 characters of a process name ("gdm-wayland-session" reads
# "gdm-wayland-ses"), so names are compared on that prefix.
SESSION_COMM = frozenset(name[:15] for name in SESSION_NAMES)
# Where desktop-session processes live, whatever they are called: the login session scope, the
# session manager, session services, and helpers started on demand over D-Bus.
SESSION_CGROUP = re.compile(r"/session-[^/]+\.scope(/|$)|session-manager|/session\.slice/|/init\.scope$|/app\.slice/dbus-|/app\.slice/(dconf|flatpak-session-helper|xdg-[a-z-]+|at-spi[a-z-]*)\.service")
BLOCK_SYSTEM = "Owned by the system"
BLOCK_SESSION = "Part of your desktop session"
BLOCK_SELF = "This is My Fedora Center"

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def _systemctl(arguments: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *arguments], text=True, capture_output=True, timeout=10, check=False)


def block_reason(reading: ProcessReading, owner_app: str | None, own_uid: int | None = None, own_pid: int | None = None) -> str | None:
    """Why a process must not be controlled, or None when it is safe to offer controls."""
    own_uid = os.getuid() if own_uid is None else own_uid
    own_pid = os.getpid() if own_pid is None else own_pid
    if reading.uid != own_uid: return BLOCK_SYSTEM
    if reading.pid == own_pid or owner_app == SELF_APP_ID or reading.app_id == SELF_APP_ID: return BLOCK_SELF
    if owner_app is None and (reading.name[:15] in SESSION_COMM or reading.name.startswith("gsd-") or SESSION_CGROUP.search(reading.cgroup or "")):
        return BLOCK_SESSION
    return None


def scope_unit(cgroup: str) -> str | None:
    """The app scope unit a process lives in (app-….scope), if any."""
    for component in reversed(cgroup.split("/")):
        if component.startswith("app-") and component.endswith(".scope"): return component
    return None


@dataclass(frozen=True)
class ControlTarget:
    title: str
    kind: str                         # "app" or "process"
    pids: tuple[int, ...]             # processes the actions may signal
    scopes: tuple[str, ...] = ()      # systemd scopes for limits
    scoped_pids: int = 0              # how many of the pids are inside those scopes
    app_id: str | None = None
    blocked: str | None = None        # reason no action is offered
    skipped: int = 0                  # processes left out for safety (for example session helpers)
    starts: tuple[int, ...] = ()      # start time of each pid, so a reused pid is never signalled

    @property
    def limit_note(self) -> str:
        if not self.scopes: return "Limits are not available for this app because of the way it was started."
        outside = len(self.pids) - self.scoped_pids
        if outside > 0:
            return f"Limits apply to {self.scoped_pids} of this app's processes; {outside} helper process{'es' if outside != 1 else ''} {'are' if outside != 1 else 'is'} not limited."
        return "Limits apply to the whole app until it closes, or until you remove them."


def target_for_app(group: AppGroup, own_uid: int | None = None, own_pid: int | None = None) -> ControlTarget:
    allowed = [item for item in group.processes if block_reason(item, group.app_id, own_uid, own_pid) is None]
    reasons = {block_reason(item, group.app_id, own_uid, own_pid) for item in group.processes} - {None}
    scopes = tuple(sorted({unit for item in allowed if (unit := scope_unit(item.cgroup))}))
    scoped = sum(1 for item in allowed if scope_unit(item.cgroup))
    blocked = None if allowed else (sorted(reasons)[0] if reasons else BLOCK_SYSTEM)
    return ControlTarget(group.name, "app", tuple(item.pid for item in allowed), scopes, scoped, group.app_id, blocked, len(group.processes) - len(allowed),
                         tuple(item.start_ticks for item in allowed))


def target_for_process(reading: ProcessReading, owner_app: str | None, own_uid: int | None = None, own_pid: int | None = None) -> ControlTarget:
    reason = block_reason(reading, owner_app, own_uid, own_pid)
    unit = scope_unit(reading.cgroup)
    # A single process's own scope is shared with its app, so per-process limits are not offered.
    return ControlTarget(f"{reading.name} ({reading.pid})", "process", () if reason else (reading.pid,), (), 0, owner_app, reason, 0,
                         () if reason else (reading.start_ticks,))


@dataclass
class ActionResult:
    ok: bool
    message: str
    failed: list[int] = field(default_factory=list)


def process_start(pid: int) -> int | None:
    """When a process started (clock ticks after boot), from /proc; None if it is gone."""
    try: stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError: return None
    fields = stat[stat.rfind(")") + 2:].split()
    return int(fields[19]) if len(fields) > 19 and fields[19].isdigit() else None


class Controller:
    def __init__(self, runner: Runner = _systemctl, send: Callable[[int, int], None] = os.kill,
                 get_priority: Callable[[int, int], int] = os.getpriority, set_priority: Callable[[int, int, int], None] = os.setpriority,
                 cpu_count: int | None = None, start_of: Callable[[int], int | None] | None = None) -> None:
        self._run = runner; self._send = send; self._get = get_priority; self._set = set_priority
        self._start_of = start_of or process_start
        self.cpu_count = cpu_count or os.cpu_count() or 1

    def _signal(self, target: ControlTarget, number: int, verb: str) -> ActionResult:
        if target.blocked or not target.pids: return ActionResult(False, target.blocked or "Nothing to control.")
        failed = []
        for index, pid in enumerate(target.pids):
            expected = target.starts[index] if index < len(target.starts) else None
            if expected and self._start_of(pid) not in (None, expected): continue  # that process ended and its number was reused: leave the new one alone
            try: self._send(pid, number)
            except ProcessLookupError: pass  # already gone: that is the goal for stop actions
            except PermissionError: failed.append(pid)
        if failed and len(failed) == len(target.pids): return ActionResult(False, f"Could not {verb} {target.title}: permission denied.", failed)
        note = f" ({len(failed)} process{'es' if len(failed) != 1 else ''} refused)" if failed else ""
        done = {"stop": f"Asked {target.title} to close", "force stop": f"{target.title} was closed", "pause": f"{target.title} is paused", "resume": f"{target.title} is running again"}
        return ActionResult(True, f"{done.get(verb, verb.capitalize() + ' sent to ' + target.title)}{note}.", failed)

    def stop(self, target: ControlTarget) -> ActionResult: return self._signal(target, signal.SIGTERM, "stop")
    def force_stop(self, target: ControlTarget) -> ActionResult: return self._signal(target, signal.SIGKILL, "force stop")
    def pause(self, target: ControlTarget) -> ActionResult: return self._signal(target, signal.SIGSTOP, "pause")
    def resume(self, target: ControlTarget) -> ActionResult: return self._signal(target, signal.SIGCONT, "resume")

    def lower_priority(self, target: ControlTarget, step: int = 5) -> ActionResult:
        """Raise niceness (lower priority). Without root this cannot be undone until the app restarts."""
        if target.blocked or not target.pids: return ActionResult(False, target.blocked or "Nothing to control.")
        failed = []
        for pid in target.pids:
            try: self._set(os.PRIO_PROCESS, pid, min(19, self._get(os.PRIO_PROCESS, pid) + step))
            except ProcessLookupError: pass
            except PermissionError: failed.append(pid)
        if failed and len(failed) == len(target.pids): return ActionResult(False, f"Could not lower the priority of {target.title}: you can only change your own apps.", failed)
        return ActionResult(True, f"Lowered the priority of {target.title}.", failed)

    def _set_property(self, target: ControlTarget, assignment: str, done: str) -> ActionResult:
        if target.blocked: return ActionResult(False, target.blocked)
        if not target.scopes: return ActionResult(False, target.limit_note)
        errors = [result.stderr.strip() for unit in target.scopes
                  if (result := self._run(["set-property", "--runtime", unit, assignment])).returncode != 0]
        return ActionResult(not errors, done if not errors else f"Could not change {target.title}: {errors[0] or 'systemctl refused'}.")

    def limit_cpu(self, target: ControlTarget, share_percent: int | None) -> ActionResult:
        """share_percent of the whole processor (all logical CPUs); None removes the limit."""
        if share_percent is None: return self._set_property(target, "CPUQuota=", f"Removed the CPU limit from {target.title}.")
        quota = max(1, round(share_percent * self.cpu_count))  # CPUQuota counts 100% per logical CPU
        return self._set_property(target, f"CPUQuota={quota}%", f"{target.title} is limited to {share_percent}% of the processor.")

    def limit_memory(self, target: ControlTarget, limit_bytes: int | None) -> ActionResult:
        """A soft ceiling (MemoryHigh): the app is slowed and reclaimed above it, not killed. None removes it."""
        if limit_bytes is None: return self._set_property(target, "MemoryHigh=infinity", f"Removed the memory limit from {target.title}.")
        return self._set_property(target, f"MemoryHigh={limit_bytes}", f"{target.title} is held near {limit_bytes / 1024 ** 3:.1f} GiB of memory.")

    def current_limits(self, target: ControlTarget) -> tuple[int | None, int | None]:
        """(CPU share % of the whole processor, memory ceiling bytes) currently set on the first scope, or None."""
        if not target.scopes: return None, None
        result = self._run(["show", target.scopes[0], "-p", "CPUQuotaPerSecUSec", "-p", "MemoryHigh"])
        values = dict(line.split("=", 1) for line in (result.stdout or "").splitlines() if "=" in line)
        cpu = None; quota = values.get("CPUQuotaPerSecUSec", "infinity")
        if quota not in ("infinity", ""):
            seconds = float(quota[:-2]) / 1000 if quota.endswith("ms") else float(quota.rstrip("s")) if quota.endswith("s") else None
            if seconds is not None: cpu = round(seconds * 100 / self.cpu_count)
        memory = values.get("MemoryHigh", "infinity")
        return cpu, (int(memory) if memory.isdigit() else None)
