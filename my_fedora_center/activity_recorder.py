"""Optional background recorder: CPU and memory history plus desktop notifications.

Runs as this app's own systemd user service only after you turn it on in Settings. It samples
CPU and memory every 10 seconds into the same local history the Dashboard uses. Every 10 minutes
it checks whether the main drive is nearly full, a service has failed or a drive's SMART report
turned Caution or Bad, and every six hours (from update data already on the computer) whether
important security updates are waiting. Each notification is sent at most once: the full drive
once per day, a failed service or a drive problem until it recovers, an advisory once. It never
contacts a network service and changes nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Callable

from my_fedora_center.activity_store import ActivityStore
from my_fedora_center.collectors import SystemCollector
from my_fedora_center.disk_health import DiskHealthCollector
from my_fedora_center.updates import UpdateCollector
from my_fedora_center.dashboard_insights import usage_percentage
from my_fedora_center.network_usage import state_directory
from my_fedora_center.services import ServiceCollector
from my_fedora_center.settings import load_settings
from my_fedora_center.storage_cleanup import StorageCollector, format_bytes
from my_fedora_center.usage_tracker import notify

SERVICE_NAME = "my-fedora-center-activity.service"
SAMPLE_SECONDS = 10
CHECK_EVERY = 60  # samples: ten minutes
UPDATE_CHECK_EVERY = 36  # checks: every six hours
Runner = Callable[[list[str]], subprocess.CompletedProcess]


@dataclass
class AlertState:
    drive_notified_on: str | None = None
    failed_notified: tuple[str, ...] = ()
    disks_notified: tuple[str, ...] = ()      # "drive path:status" already reported
    advisories_notified: tuple[str, ...] = () # security advisories already reported


def _state_file() -> Path:
    return state_directory() / "alerts.json"


def load_alert_state(path: Path | None = None) -> AlertState:
    try:
        raw = json.loads((path or _state_file()).read_text(encoding="utf-8"))
        return AlertState(raw.get("drive_notified_on"), tuple(raw.get("failed_notified", ())), tuple(raw.get("disks_notified", ())), tuple(raw.get("advisories_notified", ())))
    except (OSError, ValueError, AttributeError, TypeError):  # a damaged file starts afresh rather than stopping the recorder
        return AlertState()


def save_alert_state(state: AlertState, path: Path | None = None) -> None:
    path = path or _state_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"drive_notified_on": state.drive_notified_on, "failed_notified": list(state.failed_notified),
                                     "disks_notified": list(state.disks_notified), "advisories_notified": list(state.advisories_notified)}), encoding="utf-8")
    temporary.chmod(0o600); temporary.replace(path)  # atomic: never half a file


def alerts_due(used_percent: float | None, available: int | None, failed: list[str] | None, settings, state: AlertState, today: date) -> tuple[list[tuple[str, str]], AlertState]:
    """Which notifications to send now, and the updated state; pure so it can be tested.
    failed=None means services could not be read this time: what was already reported is kept."""
    messages = []
    drive_day = state.drive_notified_on
    if settings.notify_drive_full and used_percent is not None and used_percent >= settings.storage_attention_percent:
        if drive_day != today.isoformat():
            messages.append(("Main drive is nearly full", f"{used_percent:.0f}% used, {format_bytes(available)} free. Open My Fedora Center → Storage & Cleanup to see what takes space."))
            drive_day = today.isoformat()
    elif used_percent is not None and used_percent < settings.storage_attention_percent:
        drive_day = None  # below the threshold again: a new crossing may notify
    if failed is None:
        return messages, AlertState(drive_day, state.failed_notified, state.disks_notified, state.advisories_notified)
    new_failures = sorted(set(failed) - set(state.failed_notified))
    if settings.notify_failed_services and new_failures:
        names = ", ".join(new_failures[:3]) + (f" and {len(new_failures) - 3} more" if len(new_failures) > 3 else "")
        messages.append(("A service reported a failure" if len(new_failures) == 1 else f"{len(new_failures)} services reported a failure", f"{names}. Open My Fedora Center → System Services for details."))
    return messages, AlertState(drive_day, tuple(sorted(failed)), state.disks_notified, state.advisories_notified)


def health_alerts_due(disks: list[tuple[str, str, str]] | None, urgent: list[tuple[str, str, str]] | None, settings, state: AlertState) -> tuple[list[tuple[str, str]], AlertState]:
    """disks: (path, model, status); urgent: (advisory, package, severity). None means "not read this time":
    the state is kept as it was. Each problem is reported once; a drive that recovers may report again."""
    messages = []; disks_notified = state.disks_notified; advisories_notified = state.advisories_notified
    if disks is not None:
        current = {f"{path}:{status}" for path, _model, status in disks if status in ("Caution", "Bad")}
        if settings.notify_disk_health:
            for path, model, status in disks:
                if status in ("Caution", "Bad") and f"{path}:{status}" not in state.disks_notified:
                    messages.append((f"{model} reports {'a serious problem' if status == 'Bad' else 'something to watch'}",
                                     ("Back up your files now. " if status == "Bad" else "Make sure your backups are current. ") + "Open My Fedora Center → Disk Health for details."))
        disks_notified = tuple(sorted(current))
    if urgent is not None:
        advisories = sorted({advisory for advisory, _package, _severity in urgent})
        new = [advisory for advisory in advisories if advisory not in state.advisories_notified]
        if settings.notify_security_updates and new:
            packages = sorted({package for advisory, package, _severity in urgent if advisory in new})
            critical = any(severity == "Critical" for advisory, _package, severity in urgent if advisory in new)
            messages.append(("Critical security updates are available" if critical else "Important security updates are available",
                             f"{', '.join(packages[:3])}{' and more' if len(packages) > 3 else ''}. Open My Fedora Center → System Updates to install them."))
        advisories_notified = tuple(advisories)
    return messages, AlertState(state.drive_notified_on, state.failed_notified, disks_notified, advisories_notified)


def _guarded(read, default=None):
    """One check that fails (a full disk, a locked database, a busy dnf) must not stop the others."""
    try: return read()
    except Exception: return default


def run_checks(check_index: int, now: datetime, notify_with=None) -> None:
    """The ten-minute checks. The state is saved before anything is shown, so a crash or a full
    disk can never make the same notification appear again."""
    settings = _guarded(load_settings)
    if settings is None: return
    state = load_alert_state()
    space = _guarded(lambda: StorageCollector().main_storage())
    def failed_services():
        check = ServiceCollector().check()
        ready = [source for source in check.sources if source.state == "ready"]
        return [service.name for source in ready for service in source.services if service.failed] if ready else None
    failed = _guarded(failed_services)
    messages, state = alerts_due(space.used_percent if space else None, space.available_bytes if space else None, failed, settings, state, now.date())
    def drives():
        scan = DiskHealthCollector().scan()
        return None if scan.message else [(drive.object_path, drive.model, drive.status) for drive in scan.drives]
    disks = _guarded(drives)
    urgent = None
    # Updates: the first time ten minutes after starting, then every six hours; cached data only, never a download.
    if settings.notify_security_updates and check_index % UPDATE_CHECK_EVERY == 1:
        def security():
            check = UpdateCollector().check(False, flatpak=False)
            fedora = next((source for source in check.sources if source.source == "Fedora packages"), None)
            if fedora is None or fedora.state not in ("updates_available", "no_updates"): return None
            return [(item.advisory, item.display_name, item.severity) for item in fedora.updates
                    if item.kind == "security" and item.severity in ("Critical", "Important") and item.advisory]
        urgent = _guarded(security)
    more, state = health_alerts_due(disks, urgent, settings, state); messages += more
    try:
        save_alert_state(state)
    except OSError:
        return  # could not remember them: better silent than repeating every ten minutes
    for title, body in messages: (notify_with or notify)(title, body)
    _guarded(lambda: record_in_center(messages, now))


def record_in_center(messages: list[tuple[str, str]], now: datetime, center=None) -> None:
    """Put the recorder's notifications in the app's list, under the keys the app itself uses, so opening the app does not
    announce the same things a second time."""
    from my_fedora_center.notifications import Condition, NotificationCenter
    if not messages: return
    center = center or NotificationCenter()
    for title, body in messages:
        if title.startswith("Main drive"): condition = Condition("storage", "storage", title, body, "storage")
        elif "service" in title: condition = Condition("services", "services", title, body, "services")
        elif "security updates" in title: condition = Condition("updates:security", "updates", title, body, "updates")
        else:
            model = title.split(" reports ")[0]; status = "Bad" if "serious problem" in title else "Caution"
            condition = Condition(f"drives:{model}:{status}", "drives", title, body, "disk_health")
        center.record(condition, now)


def main() -> int:
    running = True
    def stop(_signum, _frame):
        nonlocal running
        running = False
    signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
    collector = SystemCollector(); store = _guarded(ActivityStore); ticks = 0
    from my_fedora_center.dashboard_insights import processor_temperature
    from my_fedora_center.sensors import SensorCollector
    sensors = SensorCollector()
    try:
        while running:
            now = datetime.now()
            if store is None: store = _guarded(ActivityStore)
            if store is not None:
                _guarded(lambda: store.add(now, usage_percentage(collector.cpu_usage()), usage_percentage(collector.memory_usage()),
                                           _guarded(lambda: processor_temperature(sensors.sample()))))
            if ticks % CHECK_EVERY == 0:
                if store is not None and ticks % (CHECK_EVERY * 6) == 0: _guarded(lambda: store.prune(now))
                _guarded(lambda: run_checks(ticks // CHECK_EVERY, now))
            ticks += 1
            for _ in range(SAMPLE_SECONDS):
                if not running: break
                time.sleep(1)
    finally:
        if store is not None: _guarded(store.close)
    return 0


def python_command() -> str:
    """/usr/bin/python3 rather than the versioned file it points to, so a Fedora upgrade to a newer
    Python does not break the unit."""
    executable = Path(sys.executable)
    return "/usr/bin/python3" if Path("/usr/bin/python3").exists() and re.fullmatch(r"python3(\.\d+)?", executable.name) else str(executable)


def unit_text(description: str, project_root: Path, module: str, restart_seconds: int, nice: int | None = None) -> str:
    """A user unit that gives up after three failed starts in ten minutes instead of restarting forever."""
    return ("[Unit]\nDescription=" + description + "\nStartLimitIntervalSec=10min\nStartLimitBurst=3\n\n[Service]\nType=simple\nWorkingDirectory=" + str(project_root)
            + "\nExecStart=" + python_command() + " -m " + module + "\nRestart=on-failure\nRestartSec=" + str(restart_seconds)
            + ("\nNice=" + str(nice) if nice is not None else "") + "\n\n[Install]\nWantedBy=default.target\n")


class ActivityServiceManager:
    """Installs and controls only this app's background recorder user service."""

    def __init__(self, project_root: Path | None = None, config_home: Path | None = None,
                 runner: Runner = lambda args: subprocess.run(args, text=True, capture_output=True, timeout=10, check=False)) -> None:
        self.project_root = project_root or Path(__file__).resolve().parents[1]
        self.config_home = config_home or Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        self.runner = runner

    @property
    def unit_path(self) -> Path:
        return self.config_home / "systemd" / "user" / SERVICE_NAME

    def install(self) -> None:
        self.unit_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.unit_path.write_text(self.expected_unit(), encoding="utf-8")
        self.unit_path.chmod(0o600)

    def expected_unit(self) -> str:
        return unit_text("My Fedora Center background activity recorder", self.project_root, "my_fedora_center.activity_recorder", 30, nice=10)

    def repair(self) -> bool:
        """An installed unit that points at an old folder or Python is rewritten and restarted; True if it was."""
        try:
            if not self.unit_path.exists() or self.unit_path.read_text(encoding="utf-8") == self.expected_unit(): return False
        except OSError:
            return False
        self.install(); self._run("daemon-reload"); self._run("try-restart", SERVICE_NAME)
        return True

    def _run(self, *arguments: str) -> bool:
        try: return self.runner(["systemctl", "--user", *arguments]).returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return False

    def enable(self) -> bool:
        self.install()
        return self._run("daemon-reload") and self._run("enable", "--now", SERVICE_NAME)

    def disable(self) -> bool:
        return self._run("disable", "--now", SERVICE_NAME)

    def active(self) -> bool:
        try:
            result = self.runner(["systemctl", "--user", "is-active", SERVICE_NAME])
            return result.returncode == 0 and result.stdout.strip() == "active"
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            return False


if __name__ == "__main__":
    raise SystemExit(main())
