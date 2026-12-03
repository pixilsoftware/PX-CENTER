"""One text file that describes this computer, for sending to someone who is helping (GTK-free).

It gathers what the app's own pages already show: the computer, the system, storage, drive health, the battery,
temperatures, updates, failed services and recent error messages. Nothing is sent anywhere: the person saves the
file and decides who gets it. Details that identify the person are left out or replaced: the user name, the
computer's name, the home folder, network addresses and hardware addresses. Serial numbers are never included.
"""
from __future__ import annotations

from datetime import datetime
import getpass
import json
import os
from pathlib import Path
import ipaddress
import subprocess
import platform
import pwd
import re
import shutil
import socket
from typing import Callable

from px_center import __version__

MAC = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b|\b[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\b")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IPV6_CANDIDATE = re.compile(r"(?<![0-9A-Za-z:])[0-9A-Fa-f:]*:[0-9A-Fa-f:]*:[0-9A-Fa-f:]*(?:%[\w.-]+)?(?![0-9A-Za-z:])")   # checked by ipaddress
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
MACHINE_ID = re.compile(r"\b[0-9a-f]{32}\b")
SERIAL = re.compile(r"(?i)(serial(?: number)?\s*[:=]\s*)\S+")
MESSAGE_LIMIT = 300      # characters kept of one error message
ERROR_LINES = 40         # recent error messages listed


def _ipv6(match: re.Match) -> str:
    try: ipaddress.IPv6Address(match.group().split("%")[0]); return "[network address]"
    except ValueError: return match.group()   # a time, a version or a MAC-like run that is not an address


def scrub(text: str, user: str = "", host: str = "", home: str = "", names: tuple[str, ...] = ()) -> str:
    """Take out what identifies the person: home folder, user name, computer name, the names of saved networks
    (``names``), hardware and network addresses (compressed IPv6 too), email addresses, machine IDs and serial numbers.
    Messages from other programs can still hold something else personal; the report says so."""
    if home and home != "/": text = text.replace(home, "~")
    text = MAC.sub("[hardware address]", text)
    text = IPV6_CANDIDATE.sub(_ipv6, text)
    text = IPV4.sub("[network address]", text)
    text = EMAIL.sub("[email address]", text)
    text = MACHINE_ID.sub("[identifier]", text)
    text = SERIAL.sub(lambda match: match.group(1) + "[serial number]", text)
    for name in sorted({name for name in names if name and len(name.strip()) > 1}, key=len, reverse=True):
        # Whole words only: a network called "Mo" must not turn "Model" into "[network name]del".
        text = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", "[network name]", text)
    for word, label in ((user, "[user]"), (host, "[computer name]")):
        # Any length: a two-letter user name is still a user name. Whole words only, so "jo" never touches "join".
        if word: text = re.sub(rf"(?<![A-Za-z0-9_.-]){re.escape(word)}(?![A-Za-z0-9_-])", label, text)
    return text


def network_names(run: Callable[..., subprocess.CompletedProcess] | None = None) -> tuple[str, ...]:
    """The names of the networks saved on this computer (Wi-Fi names are often a family name or an address)."""
    try:
        answer = (run or subprocess.run)(["nmcli", "-t", "-f", "NAME", "connection", "show"], capture_output=True, text=True, timeout=5, check=False,
                                          env={**os.environ, "LC_ALL": "C.UTF-8"})
    except (OSError, subprocess.TimeoutExpired): return ()
    generic = ("lo", "Wired connection", "virbr", "docker", "podman", "br-", "tailscale", "veth")
    return tuple(line.replace("\\:", ":") for line in answer.stdout.splitlines() if line.strip() and not line.startswith(generic))


def _size(value: int | None) -> str:
    if value is None: return "not reported"
    amount = float(value)
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if amount < 1000 or unit == "TB": return f"{amount:.0f} {unit}" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1000
    return "not reported"


def _os_name(path: Path = Path("/etc/os-release")) -> str:
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("PRETTY_NAME="): return line.split("=", 1)[1].strip().strip('"')
    except OSError: pass
    return "not reported"


def _uptime(path: Path = Path("/proc/uptime")) -> str:
    try: seconds = float(path.read_text().split()[0])
    except (OSError, ValueError, IndexError): return "not reported"
    hours = int(seconds // 3600)
    return f"{hours // 24} days {hours % 24} hours" if hours >= 24 else f"{hours} hours {int(seconds % 3600 // 60)} minutes"


# ---- the sections: each returns its lines, and a failure in one never loses the others ------------------
def computer_lines() -> list[str]:
    from px_center.hardware import HardwareCollector
    snapshot = HardwareCollector().collect()
    if snapshot is None: return ["Hardware details could not be read."]
    lines = []
    if snapshot.computer:
        lines += [f"Model: {snapshot.computer.name or 'not reported'}", f"Kind: {snapshot.computer.kind or 'not reported'}",
                  f"Firmware (BIOS): {snapshot.computer.firmware or 'not reported'}" + (f", dated {snapshot.computer.firmware_date}" if snapshot.computer.firmware_date else "")]
    cores = f"{snapshot.cpu.physical_cores} cores, {snapshot.cpu.logical_cpus} threads" if snapshot.cpu.physical_cores and snapshot.cpu.logical_cpus else "core count not reported"
    lines += [f"Processor: {snapshot.cpu.model or 'not reported'} ({cores})", f"Memory: {snapshot.memory.total_bytes / 2 ** 30:.1f} GiB" if snapshot.memory.total_bytes else "Memory: not reported"]
    for gpu in snapshot.gpus: lines.append(f"Graphics: {gpu.model or gpu.vendor or gpu.adapter} (driver: {gpu.driver or 'none loaded'})")
    for battery in snapshot.batteries:
        health = f"{battery.health_percent:.0f}% of its design capacity" if battery.health_percent is not None else "health not reported"
        lines.append(f"Battery {battery.name}: {health}" + (f", {battery.cycle_count} charge cycles" if battery.cycle_count else ""))
    warmest = sorted(snapshot.thermals, key=lambda item: item.celsius, reverse=True)[:6]
    if warmest: lines.append("Temperatures now: " + ", ".join(f"{item.name} {item.celsius:.0f} °C" for item in warmest))
    return lines


def system_lines() -> list[str]:
    return [f"System: {_os_name()}", f"Kernel: {platform.release()} ({platform.machine()})",
            f"Desktop: {os.environ.get('XDG_CURRENT_DESKTOP', 'not reported')} on {os.environ.get('XDG_SESSION_TYPE', 'an unknown session type')}",
            f"Running for: {_uptime()}"]


def storage_lines() -> list[str]:
    lines = []
    seen = set()
    for label, path in (("System drive (/)", "/"), ("Home folder", str(Path.home()))):
        try: usage = shutil.disk_usage(path); device = os.stat(path).st_dev
        except OSError: lines.append(f"{label}: could not be read"); continue
        if device in seen or (usage.total, usage.free) in seen: continue   # the home folder is usually on the system drive: say it once
        seen.update((device, (usage.total, usage.free)))
        lines.append(f"{label}: {_size(usage.used)} used of {_size(usage.total)} ({100 * usage.used / usage.total:.0f}%), {_size(usage.free)} free")
    from px_center.disk_health import DiskHealthCollector
    scan = DiskHealthCollector().scan()
    if scan.message: lines.append(scan.message)
    for drive in scan.drives:
        health = drive.status + (f" ({drive.health_percent}% of rated life left)" if drive.health_percent is not None else "") if drive.status != "Unknown" else "health not readable without administrator rights"
        temperature = f", {drive.temperature:.0f} °C" if drive.temperature is not None else ""
        lines.append(f"Drive {drive.model} ({drive.interface}, {_size(drive.size)}): {health}{temperature}" + (f". {'; '.join(drive.reasons)}" if drive.reasons else ""))
    return lines


def updates_lines() -> list[str]:
    from px_center.network_usage import state_directory
    try: summary = json.loads((state_directory() / "updates.json").read_text(encoding="utf-8"))
    except (OSError, ValueError): return ["Updates: not checked from this app yet."]
    if not isinstance(summary, dict) or not isinstance(summary.get("total"), int): return ["Updates: not checked from this app yet."]
    return [f"Updates waiting: {summary['total']} ({summary.get('security', 0)} for security), checked {str(summary.get('checked_at', 'at an unknown time')).replace('T', ' at ')}"]


def services_lines() -> list[str]:
    from px_center.services import ServiceCollector
    check = ServiceCollector().check()
    lines = []
    for source in check.sources:
        failed = [service.name for service in source.services if service.failed]
        if not source.services: lines.append(f"{source.manager}: {source.message or 'no services listed'}")
        else: lines.append(f"{source.manager}: {len(source.services)} services, " + (f"{len(failed)} failed: {', '.join(failed)}" if failed else "none failed"))
    return lines or ["Services could not be read."]


def errors_lines() -> list[str]:
    from px_center.diagnostics import JournalCollector
    scan = JournalCollector().scan("Current boot", "Errors and critical", "Both", "", ERROR_LINES)
    events = sorted((event for event in scan.events if event.timestamp), key=lambda event: event.timestamp)[-ERROR_LINES:]
    lines = [f"{source.name}: {source.message}" for source in scan.sources if not source.events and source.message]
    for event in events:
        message = " ".join(event.message.split())
        lines.append(f"{event.timestamp:%H:%M:%S} {event.identifier or event.unit or 'unknown'}: {message[:MESSAGE_LIMIT]}{'…' if len(message) > MESSAGE_LIMIT else ''}")
    return lines or ["No error messages since this computer started."]


SECTIONS: tuple[tuple[str, Callable[[], list[str]]], ...] = (
    ("This computer", computer_lines), ("System", system_lines), ("Storage and drives", storage_lines), ("Updates", updates_lines),
    ("Background services", services_lines), (f"Error messages since startup (newest {ERROR_LINES})", errors_lines))


def build_report(now: datetime | None = None, sections=SECTIONS, user: str | None = None, host: str | None = None, home: str | None = None) -> str:
    """The whole report as text, with identifying details taken out. One section that fails says so and the rest still appear."""
    now = now or datetime.now()
    parts = [f"System report from PX-CENTER {__version__}", f"Made on {now:%Y-%m-%d at %H:%M}",
             "Left out on purpose: your user name, this computer's name, your home folder, the names of saved networks, network and hardware",
             "addresses, email addresses, machine IDs and serial numbers. Messages from other programs can still hold something personal:",
             "read the report before you share it, and never post it publicly.", ""]
    for title, collect in sections:
        parts.append(title); parts.append("-" * len(title))
        try: parts.extend(collect())
        except Exception as error:   # one unreadable part must not lose the rest of the report
            parts.append(f"This part could not be read ({type(error).__name__}).")
        parts.append("")
    try: user = pwd.getpwuid(os.getuid()).pw_name if user is None else user
    except Exception: user = ""
    return scrub("\n".join(parts), user, socket.gethostname() if host is None else host, str(Path.home()) if home is None else home, network_names())


def suggested_name(now: datetime | None = None) -> str:
    return f"system-report-{(now or datetime.now()):%Y-%m-%d}.txt"


def save_report(text: str, path: Path) -> None:
    """Write the report where the person chose, readable only by them."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8"); temporary.chmod(0o600); os.replace(temporary, path)
