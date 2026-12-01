"""Bounded, read-only local systemd journal access."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import subprocess
import threading
import time
from typing import Callable


SEVERITIES = {
    0: "Emergency", 1: "Alert", 2: "Critical", 3: "Error",
    4: "Warning", 5: "Notice", 6: "Informational", 7: "Debug",
}
_UNIT = re.compile(r"[A-Za-z0-9@_.:-]+$")


@dataclass(frozen=True)
class JournalEvent:
    timestamp: datetime | None
    severity: int | None
    source: str
    message: str
    identifier: str | None
    unit: str | None
    process_id: str | None
    cursor: str | None
    metadata: tuple[tuple[str, str], ...]

    @property
    def severity_label(self) -> str:
        return SEVERITIES.get(self.severity, "Unknown severity")


@dataclass(frozen=True)
class JournalSource:
    name: str
    state: str
    message: str
    events: tuple[JournalEvent, ...] = ()
    malformed_records: int = 0


@dataclass(frozen=True)
class JournalScan:
    checked_at: datetime
    sources: tuple[JournalSource, ...]
    time_range: str
    severity_filter: str
    limit: int

    @property
    def events(self) -> tuple[JournalEvent, ...]:
        return tuple(event for source in self.sources for event in source.events)


Runner = Callable[[list[str], threading.Event | None], subprocess.CompletedProcess[str]]


def _run(args: list[str], cancelled: threading.Event | None) -> subprocess.CompletedProcess[str]:
    if cancelled and cancelled.is_set(): return subprocess.CompletedProcess(args, -15, "", "")
    process = subprocess.Popen(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + 12
    while True:
        if cancelled and cancelled.is_set():
            process.terminate(); stdout, stderr = process.communicate()
            return subprocess.CompletedProcess(args, -15, stdout, stderr)
        try:
            stdout, stderr = process.communicate(timeout=0.2)
            # The selected fields and line limit keep normal output small; refuse an unusually large result.
            if len(stdout.encode("utf-8", errors="replace")) > 2_000_000:
                return subprocess.CompletedProcess(args, 1, "", "The bounded journal response was too large to display safely.")
            return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                process.terminate()
                try: process.communicate(timeout=2)
                except subprocess.TimeoutExpired: process.kill(); process.communicate()
                raise subprocess.TimeoutExpired(args, 12)


def sanitize_text(value: object, limit: int = 16_000) -> str:
    text = value if isinstance(value, str) else str(value)
    safe = "".join(char if char in "\n\t" or ord(char) >= 32 else "�" for char in text)
    return safe[:limit] + ("…" if len(safe) > limit else "")


def parse_event(record: object, source: str) -> JournalEvent | None:
    if not isinstance(record, dict): return None
    message = record.get("MESSAGE")
    if message is None: return None
    raw_priority = record.get("PRIORITY")
    try: priority = int(raw_priority) if raw_priority is not None else None
    except (TypeError, ValueError): priority = None
    if priority not in SEVERITIES: priority = None
    timestamp = None
    try: timestamp = datetime.fromtimestamp(int(str(record.get("__REALTIME_TIMESTAMP"))) / 1_000_000).astimezone()
    except (TypeError, ValueError, OSError): pass
    unit = record.get("_SYSTEMD_UNIT") or record.get("_SYSTEMD_USER_UNIT")
    identifier = record.get("SYSLOG_IDENTIFIER") or record.get("_COMM")
    if isinstance(identifier, str) and identifier.endswith("]") and "[" not in identifier: identifier = identifier[:-1]  # "gdm-password]": a stray bracket some services log
    metadata_keys = ("MESSAGE_ID", "CODE_FILE", "CODE_LINE", "ERRNO", "_BOOT_ID")
    metadata = tuple((key, sanitize_text(record[key], 500)) for key in metadata_keys if key in record)
    return JournalEvent(timestamp, priority, source, sanitize_text(message), sanitize_text(identifier, 500) if identifier else None, sanitize_text(unit, 500) if unit else None, sanitize_text(record.get("_PID"), 100) if record.get("_PID") else None, sanitize_text(record.get("__CURSOR"), 500) if record.get("__CURSOR") else None, metadata)


def matches_event(event: JournalEvent, severity: str, service: str, search: str) -> bool:
    if severity == "Errors and critical" and (event.severity is None or event.severity > 3): return False
    if severity == "Warnings" and event.severity != 4: return False
    if severity == "Informational" and (event.severity is None or event.severity < 5): return False
    if service and service.casefold() not in (event.unit or "").casefold(): return False
    haystack = " ".join((event.message, event.identifier or "", event.unit or "")).casefold()
    return not search or search.casefold() in haystack


class JournalCollector:
    """Issue fixed, read-only journalctl calls without following log-message content."""
    def __init__(self, runner: Runner = _run) -> None: self._runner = runner

    @staticmethod
    def _args(source: str, time_range: str, severity: str, service: str, limit: int) -> list[str]:
        args = ["journalctl", "--no-pager", "--output=json", "--output-fields=MESSAGE,PRIORITY,__REALTIME_TIMESTAMP,SYSLOG_IDENTIFIER,_COMM,_SYSTEMD_UNIT,_SYSTEMD_USER_UNIT,_PID,__CURSOR,MESSAGE_ID,CODE_FILE,CODE_LINE,ERRNO,_BOOT_ID", f"--lines={limit}"]
        if source == "User journal": args.append("--user")
        if time_range == "Current boot": args.append("--boot=0")
        elif time_range == "Last 24 hours": args.append("--since=24 hours ago")
        elif time_range == "Last 7 days": args.append("--since=7 days ago")
        priorities = {"Errors and critical": "0..3", "Warnings": "4", "Informational": "5..7"}
        if severity in priorities: args.append(f"--priority={priorities[severity]}")
        if service and _UNIT.fullmatch(service) and not service.startswith("-"):
            args.append(f"--user-unit={service}" if source == "User journal" else f"--unit={service}")
        return args

    def scan(self, time_range: str, severity: str, source: str, service: str, limit: int, cancelled: threading.Event | None = None) -> JournalScan:
        service = service.strip()
        if service and (not _UNIT.fullmatch(service) or service.startswith("-")):
            invalid = JournalSource("Service filter", "failed", "Enter only a service name, such as bluetooth, without spaces.")
            return JournalScan(datetime.now(), (invalid,), time_range, severity, limit)
        names = ("System journal", "User journal") if source == "Both" else (source,)
        per_source = max(1, limit // len(names))
        return JournalScan(datetime.now(), tuple(self._read(name, time_range, severity, service, per_source, cancelled) for name in names), time_range, severity, limit)

    def _read(self, source: str, time_range: str, severity: str, service: str, limit: int, cancelled: threading.Event | None) -> JournalSource:
        try: result = self._runner(self._args(source, time_range, severity, service, limit), cancelled)
        except FileNotFoundError: return JournalSource(source, "unavailable", "the log reader (journalctl) is not installed.")
        except subprocess.TimeoutExpired: return JournalSource(source, "failed", "reading took too long and was stopped. Try a shorter time range.")
        except OSError as error: return JournalSource(source, "failed", f"the log reader could not be started ({error.strerror or error}).")
        if cancelled and cancelled.is_set(): return JournalSource(source, "cancelled", "reading was cancelled.")
        if result.returncode != 0:
            text = sanitize_text(result.stderr or "Journal access is unavailable.", 500)
            denied = "permission" in text.casefold() or "access denied" in text.casefold()
            return JournalSource(source, "permission_error" if denied else "unavailable",
                                 "you do not have permission to read it; messages from your own apps are still shown." if denied else f"it could not be read ({text.strip()}).")
        events, malformed = [], 0
        for line in (result.stdout or "").splitlines():
            try: event = parse_event(json.loads(line), source)
            except json.JSONDecodeError: event = None
            if event is None: malformed += 1
            else: events.append(event)
        state = "partial" if malformed else ("empty" if not events else "ready")
        message = "No matching messages." if not events else f"{len(events)} message{'s' if len(events) != 1 else ''} loaded."
        if malformed: message += f" {malformed} incomplete record{'s were' if malformed != 1 else ' was'} skipped."
        return JournalSource(source, state, message, tuple(events), malformed)


_VARYING = re.compile(r"0x[0-9A-Fa-f]+|\b[0-9A-Fa-f]{8,}\b|\d+")


def message_shape(message: str) -> str:
    """A message with its numbers taken out, so "retry 3 of 5" and "retry 4 of 5" count as the same message."""
    return _VARYING.sub("#", " ".join(message.split()))[:300]


def group_repeats(events, kind=None) -> list[tuple[JournalEvent, int, datetime | None]]:
    """Events that say the same thing, as one entry each: (the newest one, how many there were, when the oldest was written).
    Newest groups first. ``kind`` may name a group for an event (a known explanation's title); without one, events
    are the same when they come from the same program and service at the same severity with the same wording apart from numbers."""
    groups: dict[tuple, list[JournalEvent]] = {}
    for event in events:
        named = kind(event) if kind is not None else None
        origin = (event.severity, event.identifier, event.unit)   # the same words from another service are another matter
        key = (*origin, named) if named else (*origin, event.source, message_shape(event.message))
        groups.setdefault(key, []).append(event)
    floor = datetime.min.replace(tzinfo=timezone.utc)
    def moment(event: JournalEvent) -> datetime:
        stamp = event.timestamp
        if stamp is None: return floor
        return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=timezone.utc)
    result = []
    for members in groups.values():
        ordered = sorted(members, key=moment, reverse=True); dated = [item.timestamp for item in ordered if item.timestamp is not None]
        result.append((ordered[0], len(ordered), dated[-1] if dated else None))
    return sorted(result, key=lambda entry: moment(entry[0]), reverse=True)

