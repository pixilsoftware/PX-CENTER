"""Read-only service discovery from local systemd managers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import subprocess
import threading
import time
from typing import Callable


@dataclass(frozen=True)
class Service:
    name: str
    description: str
    active_state: str
    sub_state: str
    load_state: str
    manager: str

    @property
    def failed(self) -> bool:
        return self.active_state == "failed" or self.sub_state == "failed"

    @property
    def running(self) -> bool:
        """Whether systemd reports an actively executing service process."""
        return self.active_state == "active" and self.sub_state == "running"


@dataclass(frozen=True)
class ServiceSource:
    manager: str
    state: str
    message: str
    services: tuple[Service, ...] = ()


@dataclass(frozen=True)
class ServiceCheck:
    checked_at: datetime
    sources: tuple[ServiceSource, ...]


@dataclass(frozen=True)
class ServiceDetails:
    service: Service
    state: str
    message: str
    properties: tuple[tuple[str, str], ...] = ()


Runner = Callable[[list[str], threading.Event | None], subprocess.CompletedProcess[str]]


def _run(args: list[str], cancelled: threading.Event | None) -> subprocess.CompletedProcess[str]:
    if cancelled and cancelled.is_set():
        return subprocess.CompletedProcess(args, -15, "", "")
    process = subprocess.Popen(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 30
    while True:
        if cancelled and cancelled.is_set():
            process.terminate(); stdout, stderr = process.communicate()
            return subprocess.CompletedProcess(args, -15, stdout, stderr)
        if time.monotonic() >= deadline:
            process.terminate()
            try:
                process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill(); process.communicate()
            raise subprocess.TimeoutExpired(args, 30)
        try:
            stdout, stderr = process.communicate(timeout=0.2)
            return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            continue


def parse_services(text: str, manager: str) -> tuple[Service, ...]:
    services = []
    for line in text.splitlines():
        fields = line.split(None, 4)
        if len(fields) < 4 or not fields[0].endswith(".service"):
            continue
        services.append(Service(fields[0], fields[4] if len(fields) > 4 else "No description available.", fields[2], fields[3], fields[1], manager))
    return tuple(services)


def state_explanation(service: Service) -> str:
    if service.failed:
        return "This service stopped with an error. Restarting the computer often fixes it; if it keeps failing, search for its name on the Diagnostics & Logs page."
    if service.running:
        return "Running now."
    if service.active_state == "active" and service.sub_state == "exited":
        return "It finished its job successfully; nothing of it is running now, which is normal for this kind of service."
    if service.active_state == "inactive":
        return "Not running now. It may still start when it is needed."
    return f"Current state: {service.active_state} ({service.sub_state})."


def service_state_category(service: Service) -> str:
    """Return one exclusive, user-facing bucket from systemd's raw states."""
    if service.failed:
        return "failed"
    if service.running:
        return "running"
    if service.active_state == "active" and service.sub_state == "exited":
        return "completed"
    if service.active_state == "inactive":
        return "inactive"
    return "other"


def service_state_counts(services: tuple[Service, ...] | list[Service]) -> dict[str, int]:
    """Count every service once; never infer an unknown state as completed."""
    counts = {"running": 0, "completed": 0, "inactive": 0, "failed": 0, "other": 0}
    for service in services:
        counts[service_state_category(service)] += 1
    return counts


class ServiceCollector:
    def __init__(self, runner: Runner = _run) -> None:
        self._runner = runner

    def check(self, cancelled: threading.Event | None = None) -> ServiceCheck:
        return ServiceCheck(datetime.now(), (self._list("System services", False, cancelled), self._list("User services", True, cancelled)))

    def _list(self, label: str, user: bool, cancelled: threading.Event | None) -> ServiceSource:
        args = ["systemctl"]
        if user:
            args.append("--user")
        args.extend(["list-units", "--type=service", "--all", "--no-legend", "--plain", "--no-pager"])
        try:
            result = self._runner(args, cancelled)
        except FileNotFoundError:
            return ServiceSource(label, "unavailable", "systemctl is not installed.")
        except subprocess.TimeoutExpired:
            return ServiceSource(label, "failed", "The service check timed out.")
        except OSError as error:
            return ServiceSource(label, "failed", f"Could not start systemctl: {error}.")
        if cancelled and cancelled.is_set():
            return ServiceSource(label, "cancelled", "The service check was cancelled.")
        if result.returncode != 0:
            message = (result.stderr or "Service data is unavailable.").strip()
            if user and "bus" in message.casefold():
                # systemctl's own words ("Failed to connect to user scope bus via local transport…") tell a person nothing.
                message = "Your own services could not be read: the part of the system that runs them is not active for this login. That is usual when the app is started outside a normal desktop session."
            state = "permission_error" if "access denied" in message.casefold() or "permission" in message.casefold() else "unavailable"
            return ServiceSource(label, state, message)
        services = parse_services(result.stdout or "", label)
        return ServiceSource(label, "ready", f"{len(services)} service{'s' if len(services) != 1 else ''} found.", services)

    def details(self, service: Service, cancelled: threading.Event | None = None) -> ServiceDetails:
        if not service.name.endswith(".service") or "/" in service.name:
            return ServiceDetails(service, "unavailable", "This service identity is invalid.")
        args = ["systemctl"]
        if service.manager == "User services":
            args.append("--user")
        args.extend(["show", service.name, "--no-pager", "--property=Id,Description,LoadState,ActiveState,SubState,UnitFileState"])
        try:
            result = self._runner(args, cancelled)
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            return ServiceDetails(service, "unavailable", "Additional service details are unavailable.")
        if cancelled and cancelled.is_set():
            return ServiceDetails(service, "cancelled", "The detail check was cancelled.")
        if result.returncode != 0:
            return ServiceDetails(service, "unavailable", (result.stderr or "Additional service details are unavailable.").strip())
        properties = tuple(tuple(line.split("=", 1)) for line in result.stdout.splitlines() if "=" in line)
        return ServiceDetails(service, "ready", state_explanation(service), properties)
