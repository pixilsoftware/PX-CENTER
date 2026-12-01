"""Read-only, bounded startup timing collection."""

from __future__ import annotations

from dataclasses import dataclass
import re
import subprocess
from typing import Callable


TOOL = "/usr/bin/systemd-analyze"
TIMEOUT_SECONDS = 8
MAX_OUTPUT = 8192
LONGEST_UNITS = 10  # blame output is longest first

PHASE_NAMES = {
    "firmware": "Firmware",
    "loader": "Boot loader",
    "kernel": "Linux kernel",
    "initrd": "Early system setup",
    "userspace": "Desktop and services",
}


@dataclass(frozen=True)
class StartupPhase:
    name: str
    seconds: float


@dataclass(frozen=True)
class StartupService:
    name: str
    seconds: float


@dataclass(frozen=True)
class StartupResult:
    state: str
    message: str
    total_seconds: float | None = None
    phases: tuple[StartupPhase, ...] = ()
    services: tuple[StartupService, ...] = ()
    technical: str = ""


def _seconds(number: str, unit: str) -> float:
    value = float(number)
    return value / 1000 if unit == "ms" else value * 60 if unit == "min" else value


def _duration(text: str) -> float:
    """Parse systemd durations including forms such as '1min 14.171s'."""
    match = re.fullmatch(r"(?:(\d+)min\s+)?([\d.]+)(ms|s)", text.strip())
    if not match:
        raise ValueError("unsupported duration")
    return (float(match.group(1) or 0) * 60) + _seconds(match.group(2), match.group(3))


def _format_seconds(seconds: float) -> str:
    if seconds >= 60:
        minutes, remainder = divmod(seconds, 60)
        return f"{int(minutes)} min {remainder:.1f} sec"
    return f"{seconds:.1f} seconds"


def _bounded(text: str) -> str:
    return text[:MAX_OUTPUT] + ("\n[Output shortened]" if len(text) > MAX_OUTPUT else "")


class StartupCollector:
    def __init__(self, runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> None:
        self._runner = runner

    def _run(self, argument: str) -> subprocess.CompletedProcess[str]:
        return self._runner(
            [TOOL, argument], capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
            check=False, shell=False, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C"},
        )

    def check(self) -> StartupResult:
        try:
            timing = self._run("time")
        except FileNotFoundError:
            return StartupResult("unavailable", "Startup timing is not available because systemd-analyze is missing.")
        except subprocess.TimeoutExpired:
            return StartupResult("error", "The startup check took too long. Please try again.")
        except OSError:
            return StartupResult("error", "Startup timing could not be read. Please try again.")
        output = _bounded((timing.stdout or "") + ("\n" + timing.stderr if timing.stderr else ""))
        if timing.returncode != 0:
            return StartupResult("error", "Startup timing could not be read. Please try again.", technical=output)
        total = re.search(r"=\s*((?:(?:\d+)min\s+)?[\d.]+(?:ms|s))\b", output)
        phase_matches = re.findall(r"((?:(?:\d+)min\s+)?[\d.]+(?:ms|s))\s+\(([^)]+)\)", output)
        if total is None or not phase_matches:
            return StartupResult("error", "Startup timing was returned in an unexpected format.", technical=output)
        phases = tuple(StartupPhase(PHASE_NAMES.get(name, name.title()), _duration(value)) for value, name in phase_matches)
        services: tuple[StartupService, ...] = ()
        technical_parts = ["systemd-analyze time\n" + output]
        try:
            blame = self._run("blame")
            blame_output = _bounded((blame.stdout or "") + ("\n" + blame.stderr if blame.stderr else ""))
            technical_parts.append("systemd-analyze blame\n" + blame_output)
            if blame.returncode == 0:
                found = re.findall(r"^\s*((?:(?:\d+)min\s+)?[\d.]+(?:ms|s))\s+(.+?)\s*$", blame_output, re.MULTILINE)
                services = tuple(StartupService(name, _duration(value)) for value, name in found[:LONGEST_UNITS])
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            technical_parts.append("Service timings were unavailable.")
        total_seconds = _duration(total.group(1))
        return StartupResult("ready", f"Startup completed in {_format_seconds(total_seconds)}.", total_seconds, phases, services, "\n\n".join(technical_parts))
