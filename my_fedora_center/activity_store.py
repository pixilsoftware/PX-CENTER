"""Local per-minute CPU and memory history for the Dashboard.

Only two aggregate percentages are stored, one row per minute, while the Dashboard is
open and, when it is turned on in Settings, by the background recorder. Rows older than the retention
window are deleted. The file lives beside the Wi-Fi usage store with the same
private permissions.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3

from my_fedora_center.network_usage import state_directory

RETENTION_DAYS = 7


@dataclass(frozen=True)
class MinuteActivity:
    at: datetime
    cpu_average: float
    cpu_peak: float
    memory_average: float
    samples: int
    temperature_average: float | None = None   # processor °C; None for minutes recorded before temperatures were kept
    temperature_peak: float | None = None


@dataclass(frozen=True)
class DayActivity:
    """One recorded day, from its minutes: what a chart of the week shows."""
    cpu_average: float
    cpu_peak: float
    memory_average: float
    temperature_average: float | None
    temperature_peak: float | None
    minutes: int


class ActivityStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_directory() / "activity.sqlite3"
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.parent.chmod(0o700)
        # Used from the Dashboard's single collection worker at a time, never concurrently.
        self.connection = sqlite3.connect(self.path, timeout=3, check_same_thread=False)
        self.path.chmod(0o600)
        self.connection.execute("PRAGMA busy_timeout = 3000")
        self.connection.execute("""
            CREATE TABLE IF NOT EXISTS minutes (
                minute TEXT PRIMARY KEY, cpu_sum REAL NOT NULL, cpu_peak REAL NOT NULL,
                memory_sum REAL NOT NULL, samples INTEGER NOT NULL
            )""")
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(minutes)")}
        for name, kind in (("temp_sum", "REAL NOT NULL DEFAULT 0"), ("temp_peak", "REAL"), ("temp_samples", "INTEGER NOT NULL DEFAULT 0")):
            if name not in columns: self.connection.execute(f"ALTER TABLE minutes ADD COLUMN {name} {kind}")  # stores made before temperatures were kept
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def add(self, at: datetime, cpu: float | None, memory: float | None, temperature: float | None = None) -> None:
        """Fold one reading into its minute; readings with a missing value are skipped, never stored as zero.
        temperature (processor, °C) is optional: a minute without one keeps no temperature rather than a zero."""
        if cpu is None or memory is None:
            return
        minute = at.replace(second=0, microsecond=0).isoformat(timespec="minutes")
        self.connection.execute("""
            INSERT INTO minutes (minute, cpu_sum, cpu_peak, memory_sum, samples) VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(minute) DO UPDATE SET cpu_sum = cpu_sum + excluded.cpu_sum,
                cpu_peak = MAX(cpu_peak, excluded.cpu_peak), memory_sum = memory_sum + excluded.memory_sum,
                samples = samples + 1""", (minute, cpu, cpu, memory))
        if temperature is not None:
            self.connection.execute("""UPDATE minutes SET temp_sum = temp_sum + ?, temp_samples = temp_samples + 1,
                temp_peak = CASE WHEN temp_peak IS NULL OR temp_peak < ? THEN ? ELSE temp_peak END WHERE minute = ?""", (temperature, temperature, temperature, minute))
        self.connection.commit()

    def since(self, start: datetime) -> list[MinuteActivity]:
        rows = self.connection.execute(
            "SELECT minute, cpu_sum, cpu_peak, memory_sum, samples, temp_sum, temp_peak, temp_samples FROM minutes WHERE minute >= ? ORDER BY minute",
            (start.replace(second=0, microsecond=0).isoformat(timespec="minutes"),)).fetchall()
        return [MinuteActivity(datetime.fromisoformat(minute), cpu_sum / samples, peak, memory_sum / samples, samples,
                               temp_sum / temp_samples if temp_samples else None, temp_peak)
                for minute, cpu_sum, peak, memory_sum, samples, temp_sum, temp_peak, temp_samples in rows]

    def daily(self, start: datetime) -> dict:
        """date -> DayActivity for every day with records since start (days without records are simply absent)."""
        rows = self.connection.execute("""
            SELECT substr(minute, 1, 10), SUM(cpu_sum), MAX(cpu_peak), SUM(memory_sum), SUM(samples), SUM(temp_sum), MAX(temp_peak), SUM(temp_samples), COUNT(*)
            FROM minutes WHERE minute >= ? GROUP BY substr(minute, 1, 10) ORDER BY 1""",
            (start.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="minutes"),)).fetchall()
        return {datetime.fromisoformat(day).date(): DayActivity(cpu_sum / samples, cpu_peak, memory_sum / samples,
                                                                 temp_sum / temp_samples if temp_samples else None, temp_peak, minutes)
                for day, cpu_sum, cpu_peak, memory_sum, samples, temp_sum, temp_peak, temp_samples, minutes in rows if samples}

    def prune(self, now: datetime, days: int = RETENTION_DAYS) -> int:
        cutoff = (now - timedelta(days=days)).replace(second=0, microsecond=0).isoformat(timespec="minutes")
        removed = self.connection.execute("DELETE FROM minutes WHERE minute < ?", (cutoff,)).rowcount
        self.connection.commit()
        return removed
