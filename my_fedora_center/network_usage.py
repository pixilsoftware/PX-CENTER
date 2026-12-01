"""Passive, private byte accounting per network (Wi-Fi or cable) for the optional user tracker."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Callable

from my_fedora_center.network import NetworkInterface, NetworkSnapshot


SERVICE_NAME = "my-fedora-center-usage-tracker.service"
SAMPLE_GAP_SECONDS = 120


@dataclass(frozen=True)
class NetworkIdentity:
    """One network whose data is counted: a Wi-Fi network, or a cable connection (the system's own connection for
    that socket, so one cable counts as one network wherever it is plugged in)."""
    profile_id: str
    ssid: str            # the name shown: the Wi-Fi name, or the cable connection's name
    profile_name: str
    interface: str
    kind: str = "wifi"   # "wifi" or "cable"

    @property
    def label(self) -> str:
        """The name in lists, with the kind of network after it."""
        if self.kind == "cable": return f"{self.ssid} · cable"
        return f"{self.ssid} · Wi-Fi" + (f" · profile {self.profile_name}" if self.profile_name and self.profile_name != self.ssid else "")


WiFiIdentity = NetworkIdentity   # the earlier name


@dataclass(frozen=True)
class UsageAmounts:
    download_bytes: int
    upload_bytes: int
    partial: bool = False

    @property
    def total_bytes(self) -> int:
        return self.download_bytes + self.upload_bytes


@dataclass(frozen=True)
class UsageSession:
    started_at: datetime
    ended_at: datetime | None
    amounts: UsageAmounts
    state: str


@dataclass(frozen=True)
class NetworkUsage:
    identity: NetworkIdentity
    current: UsageSession | None
    today: UsageAmounts
    month: UsageAmounts
    all_time: UsageAmounts
    recent_sessions: tuple[UsageSession, ...]


@dataclass(frozen=True)
class BudgetSettings:
    daily_limit_bytes: int | None = None
    cycle_limit_bytes: int | None = None
    billing_start_day: int = 1
    thresholds: tuple[int, ...] = (50, 80, 100)


@dataclass(frozen=True)
class BudgetSaveResult:
    """The verified outcome of saving a network's budget settings."""

    settings: BudgetSettings
    changed: bool


@dataclass(frozen=True)
class BudgetUsage:
    used: UsageAmounts
    limit_bytes: int | None
    period_start: date
    period_end: date

    @property
    def remaining_bytes(self) -> int | None:
        return max(0, self.limit_bytes - self.used.total_bytes) if self.limit_bytes is not None else None

    @property
    def percentage(self) -> float | None:
        return self.used.total_bytes * 100 / self.limit_bytes if self.limit_bytes and self.limit_bytes > 0 else None


def state_directory(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = Path(env.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
    return base / "my-fedora-center"


def _identity_of(item: NetworkInterface) -> NetworkIdentity | None:
    """Only a confirmed connection: a Wi-Fi network with its name, or a cable, each with the profile's UUID."""
    if not item.connected or not item.connection_uuid: return None
    if item.interface_type == "Wi-Fi": return NetworkIdentity(item.connection_uuid, item.ssid, item.connection_name or item.ssid, item.name) if item.ssid else None
    if item.interface_type == "Ethernet" and item.connection_type == "ethernet":
        name = item.connection_name or "Cable connection"
        return NetworkIdentity(item.connection_uuid, name, name, item.name, "cable")
    return None


def active_identity(snapshot: NetworkSnapshot) -> NetworkIdentity | None:
    """The network the internet comes through now. With Wi-Fi and a cable both connected it is the one the system
    routes through; under a VPN it is the Wi-Fi or cable the VPN rides on."""
    route = next((candidate for candidate in snapshot.interfaces if candidate.name == snapshot.default_interface), None)
    if route is not None and route.interface_type in ("Wi-Fi", "Ethernet") and route.connected: return _identity_of(route)
    for kind in ("Wi-Fi", "Ethernet"):
        item = next((candidate for candidate in snapshot.interfaces if candidate.interface_type == kind and candidate.connected), None)
        if item is not None: return _identity_of(item)
    return None


def bytes_from_unit(value: str | float, unit: str) -> int | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    factor = {"MB": Decimal(1_000_000), "GB": Decimal(1_000_000_000)}.get(unit)
    if factor is None or not number.is_finite() or number < 0:
        return None
    return int(number * factor)


def format_usage_bytes(value: int) -> str:
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1000 or unit == "TB":
            return f"{amount:.1f} {unit}"
        amount /= 1000
    return f"{value} B"


def billing_cycle_bounds(moment: datetime, start_day: int) -> tuple[date, date]:
    """Return a local-date billing cycle, clamping a high start day to each month."""
    day = max(1, min(31, int(start_day)))
    def anchor(year: int, month: int) -> date:
        following = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
        return date(year, month, min(day, (following - timedelta(days=1)).day))
    current = anchor(moment.year, moment.month)
    if moment.date() >= current:
        start = current
    else:
        previous_month = 12 if moment.month == 1 else moment.month - 1
        start = anchor(moment.year - (moment.month == 1), previous_month)
    next_month = 1 if start.month == 12 else start.month + 1
    next_anchor = anchor(start.year + (start.month == 12), next_month)
    return start, next_anchor - timedelta(days=1)


SESSION_KEEP_DAYS = 400  # per-session rows; the daily and monthly totals are kept


class UsageStore:
    """SQLite storage containing only local aggregate byte counts per network."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_directory() / "wifi-usage.sqlite3"
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.parent.chmod(0o700)
        self.connection = sqlite3.connect(self.path, timeout=3)
        self.path.chmod(0o600)
        self._prepare()

    @classmethod
    def open_or_empty(cls) -> tuple["UsageStore", str | None]:
        """The real store, or an empty in-memory one with the reason when it cannot be opened
        (an unwritable folder, a database locked by the tracker): the page must still open."""
        try:
            return cls(), None
        except (sqlite3.Error, OSError) as error:
            store = cls.__new__(cls); store.path = Path(":memory:"); store.connection = sqlite3.connect(":memory:"); store._prepare()
            return store, str(error)

    def _prepare(self) -> None:
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA busy_timeout = 3000")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS networks (
                profile_id TEXT PRIMARY KEY, ssid TEXT NOT NULL, profile_name TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES networks(profile_id),
                interface_name TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
                download_bytes INTEGER NOT NULL DEFAULT 0, upload_bytes INTEGER NOT NULL DEFAULT 0,
                state TEXT NOT NULL DEFAULT 'tracking'
            );
            CREATE TABLE IF NOT EXISTS periods (
                profile_id TEXT NOT NULL REFERENCES networks(profile_id), period_kind TEXT NOT NULL,
                period_key TEXT NOT NULL, download_bytes INTEGER NOT NULL DEFAULT 0,
                upload_bytes INTEGER NOT NULL DEFAULT 0, partial INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (profile_id, period_kind, period_key)
            );
            CREATE TABLE IF NOT EXISTS budgets (
                profile_id TEXT PRIMARY KEY REFERENCES networks(profile_id),
                daily_limit_bytes INTEGER, cycle_limit_bytes INTEGER,
                billing_start_day INTEGER NOT NULL DEFAULT 1,
                thresholds TEXT NOT NULL DEFAULT '[50,80,100]'
            );
            CREATE TABLE IF NOT EXISTS alerts (
                profile_id TEXT NOT NULL REFERENCES networks(profile_id), period_key TEXT NOT NULL,
                limit_kind TEXT NOT NULL, threshold INTEGER NOT NULL,
                PRIMARY KEY (profile_id, period_key, limit_kind, threshold)
            );
        """)
        if "kind" not in {row[1] for row in self.connection.execute("PRAGMA table_info(networks)")}:   # stores made before cables were counted
            try: self.connection.execute("ALTER TABLE networks ADD COLUMN kind TEXT NOT NULL DEFAULT 'wifi'")
            except sqlite3.OperationalError: pass   # the tracker added it at the same moment
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    @staticmethod
    def _stamp(when: datetime) -> str:
        return when.isoformat(timespec="seconds")

    def register(self, identity: NetworkIdentity, when: datetime) -> None:
        stamp = self._stamp(when)
        self.connection.execute("""
            INSERT INTO networks(profile_id, ssid, profile_name, first_seen, last_seen, kind)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(profile_id) DO UPDATE SET ssid=excluded.ssid, profile_name=excluded.profile_name, last_seen=excluded.last_seen, kind=excluded.kind
        """, (identity.profile_id, identity.ssid, identity.profile_name, stamp, stamp, identity.kind))
        self.connection.commit()

    def begin_session(self, identity: NetworkIdentity, when: datetime) -> int:
        self.register(identity, when)
        cursor = self.connection.execute("INSERT INTO sessions(profile_id, interface_name, started_at) VALUES (?, ?, ?)", (identity.profile_id, identity.interface, self._stamp(when)))
        self.connection.commit()
        return int(cursor.lastrowid)

    def finish_session(self, session_id: int, when: datetime, state: str = "complete") -> None:
        self.connection.execute("UPDATE sessions SET ended_at=?, state=? WHERE id=? AND ended_at IS NULL", (self._stamp(when), state, session_id))
        self.connection.commit()

    def recover_open_sessions(self, when: datetime) -> None:
        """A restarted service must not leave a prior session appearing continuous. Sessions older
        than SESSION_KEEP_DAYS are merged into one row per network, so the table cannot grow forever
        while every total, all-time included, stays the same."""
        self.connection.execute("UPDATE sessions SET ended_at=?, state='partial' WHERE ended_at IS NULL", (self._stamp(when),))
        cutoff = self._stamp(when - timedelta(days=SESSION_KEEP_DAYS))
        old = self.connection.execute(
            "SELECT profile_id, MIN(interface_name), MIN(started_at), MAX(ended_at), SUM(download_bytes), SUM(upload_bytes), MAX(state='partial'), COUNT(*) "
            "FROM sessions WHERE ended_at IS NOT NULL AND ended_at < ? GROUP BY profile_id", (cutoff,)).fetchall()
        for profile, interface, started, ended, download, upload, partial, count in old:
            if count < 2: continue  # nothing to merge
            self.connection.execute("DELETE FROM sessions WHERE profile_id=? AND ended_at IS NOT NULL AND ended_at < ?", (profile, cutoff))
            self.connection.execute("INSERT INTO sessions (profile_id, interface_name, started_at, ended_at, download_bytes, upload_bytes, state) VALUES (?,?,?,?,?,?,?)",
                                    (profile, interface, started, ended, download, upload, "partial" if partial else "complete"))
        self.connection.commit()

    def add_delta(self, identity: NetworkIdentity, session_id: int, when: datetime, download: int, upload: int) -> None:
        if download < 0 or upload < 0:
            return
        self.connection.execute("UPDATE sessions SET download_bytes=download_bytes+?, upload_bytes=upload_bytes+? WHERE id=?", (download, upload, session_id))
        for kind, key in (("day", when.date().isoformat()), ("month", when.strftime("%Y-%m"))):
            self.connection.execute("""
                INSERT INTO periods(profile_id, period_kind, period_key, download_bytes, upload_bytes)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(profile_id, period_kind, period_key) DO UPDATE SET
                    download_bytes=download_bytes+excluded.download_bytes, upload_bytes=upload_bytes+excluded.upload_bytes
            """, (identity.profile_id, kind, key, download, upload))
        self.connection.commit()

    def mark_partial(self, identity: NetworkIdentity, previous: datetime, current: datetime) -> None:
        for when in (previous, current):
            for kind, key in (("day", when.date().isoformat()), ("month", when.strftime("%Y-%m"))):
                self.connection.execute("""
                    INSERT INTO periods(profile_id, period_kind, period_key, partial)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(profile_id, period_kind, period_key) DO UPDATE SET partial=1
                """, (identity.profile_id, kind, key))
        self.connection.commit()

    def networks(self) -> tuple[NetworkIdentity, ...]:
        rows = self.connection.execute("SELECT profile_id, ssid, profile_name, kind FROM networks ORDER BY last_seen DESC, ssid COLLATE NOCASE").fetchall()
        return tuple(NetworkIdentity(row[0], row[1], row[2], "", "cable" if row[3] == "cable" else "wifi") for row in rows)

    def budget_settings(self, profile_id: str) -> BudgetSettings:
        row = self.connection.execute("SELECT daily_limit_bytes, cycle_limit_bytes, billing_start_day, thresholds FROM budgets WHERE profile_id=?", (profile_id,)).fetchone()
        if not row:
            return BudgetSettings()
        try:
            thresholds = tuple(sorted({int(value) for value in json.loads(row[3]) if int(value) in (50, 80, 100)}))
        except (TypeError, ValueError, json.JSONDecodeError):
            thresholds = (50, 80, 100)
        return BudgetSettings(int(row[0]) if row[0] is not None else None, int(row[1]) if row[1] is not None else None, max(1, min(31, int(row[2]))), thresholds)

    @staticmethod
    def _normalized_budget_settings(settings: BudgetSettings) -> BudgetSettings:
        for value in (settings.daily_limit_bytes, settings.cycle_limit_bytes):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise ValueError("Usage allowances must be whole, non-negative byte values.")
        if not isinstance(settings.billing_start_day, int) or isinstance(settings.billing_start_day, bool):
            raise ValueError("The billing-cycle start day must be a whole day number.")
        return BudgetSettings(
            settings.daily_limit_bytes,
            settings.cycle_limit_bytes,
            max(1, min(31, settings.billing_start_day)),
            tuple(sorted({value for value in settings.thresholds if value in (50, 80, 100)})),
        )

    def save_budget_settings(self, profile_id: str, settings: BudgetSettings) -> BudgetSaveResult:
        """Save only a real change, then read it back before reporting success."""
        if not profile_id:
            raise ValueError("A tracked network is required to save budget settings.")
        if not self.connection.execute("SELECT 1 FROM networks WHERE profile_id=?", (profile_id,)).fetchone():
            raise ValueError("The selected network is no longer tracked.")
        normalized = self._normalized_budget_settings(settings)
        if self.budget_settings(profile_id) == normalized:
            return BudgetSaveResult(normalized, changed=False)
        try:
            self.connection.execute("""
                INSERT INTO budgets(profile_id, daily_limit_bytes, cycle_limit_bytes, billing_start_day, thresholds)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET daily_limit_bytes=excluded.daily_limit_bytes,
                    cycle_limit_bytes=excluded.cycle_limit_bytes, billing_start_day=excluded.billing_start_day, thresholds=excluded.thresholds
            """, (profile_id, normalized.daily_limit_bytes, normalized.cycle_limit_bytes,
                  normalized.billing_start_day, json.dumps(normalized.thresholds)))
            # New settings begin a fresh alert cycle, but unchanged settings leave alert history intact.
            self.connection.execute("DELETE FROM alerts WHERE profile_id=?", (profile_id,))
            self.connection.commit()
        except sqlite3.Error:
            self.connection.rollback()
            raise
        confirmed = self.budget_settings(profile_id)
        if confirmed != normalized:
            raise sqlite3.DatabaseError("Saved budget settings could not be verified.")
        return BudgetSaveResult(confirmed, changed=True)

    def _period(self, profile_id: str, kind: str, key: str) -> UsageAmounts:
        row = self.connection.execute("SELECT download_bytes, upload_bytes, partial FROM periods WHERE profile_id=? AND period_kind=? AND period_key=?", (profile_id, kind, key)).fetchone()
        return UsageAmounts(int(row[0]), int(row[1]), bool(row[2])) if row else UsageAmounts(0, 0)

    def billing_usage(self, profile_id: str, when: datetime, settings: BudgetSettings | None = None) -> BudgetUsage:
        config = settings or self.budget_settings(profile_id)
        start, end = billing_cycle_bounds(when, config.billing_start_day)
        row = self.connection.execute("SELECT COALESCE(SUM(download_bytes), 0), COALESCE(SUM(upload_bytes), 0), COALESCE(MAX(partial), 0) FROM periods WHERE profile_id=? AND period_kind='day' AND period_key>=? AND period_key<=?", (profile_id, start.isoformat(), end.isoformat())).fetchone()
        return BudgetUsage(UsageAmounts(int(row[0]), int(row[1]), bool(row[2])), config.cycle_limit_bytes, start, end)

    def daily_totals(self, profile_id: str, start: date, end: date) -> dict[date, int]:
        """Recorded bytes per local day. Days without a record are absent, not zero: tracking may have been off."""
        rows = self.connection.execute("SELECT period_key, download_bytes + upload_bytes FROM periods WHERE profile_id=? AND period_kind='day' AND period_key>=? AND period_key<=?", (profile_id, start.isoformat(), end.isoformat())).fetchall()
        return {date.fromisoformat(key): int(total) for key, total in rows}

    def claim_alert(self, profile_id: str, period_key: str, limit_kind: str, threshold: int) -> bool:
        try:
            self.connection.execute("INSERT INTO alerts(profile_id, period_key, limit_kind, threshold) VALUES (?, ?, ?, ?)", (profile_id, period_key, limit_kind, threshold))
            self.connection.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def usage(self, identity: NetworkIdentity, now: datetime) -> NetworkUsage:
        current_row = self.connection.execute("SELECT started_at, ended_at, download_bytes, upload_bytes, state FROM sessions WHERE profile_id=? AND ended_at IS NULL ORDER BY id DESC LIMIT 1", (identity.profile_id,)).fetchone()
        current = self._session(current_row) if current_row else None
        total = self.connection.execute("SELECT COALESCE(SUM(download_bytes), 0), COALESCE(SUM(upload_bytes), 0), COALESCE(MAX(state='partial'), 0) FROM sessions WHERE profile_id=?", (identity.profile_id,)).fetchone()
        sessions = self.connection.execute("SELECT started_at, ended_at, download_bytes, upload_bytes, state FROM sessions WHERE profile_id=? ORDER BY id DESC LIMIT 5", (identity.profile_id,)).fetchall()
        return NetworkUsage(identity, current, self._period(identity.profile_id, "day", now.date().isoformat()), self._period(identity.profile_id, "month", now.strftime("%Y-%m")), UsageAmounts(int(total[0]), int(total[1]), bool(total[2])), tuple(self._session(row) for row in sessions))

    def session_history(self, profile_id: str, limit: int = 100) -> tuple[UsageSession, ...]:
        """Return bounded, unmodified session history for one network."""
        bounded_limit = max(1, min(500, int(limit)))
        rows = self.connection.execute(
            "SELECT started_at, ended_at, download_bytes, upload_bytes, state FROM sessions "
            "WHERE profile_id=? ORDER BY id DESC LIMIT ?", (profile_id, bounded_limit)
        ).fetchall()
        return tuple(self._session(row) for row in rows)

    @staticmethod
    def _session(row: tuple) -> UsageSession:
        return UsageSession(datetime.fromisoformat(row[0]), datetime.fromisoformat(row[1]) if row[1] else None, UsageAmounts(int(row[2]), int(row[3]), row[4] == "partial"), str(row[4]))


class PassiveUsageTracker:
    """State machine that never guesses counter deltas across uncertain observations."""

    def __init__(self, store: UsageStore, gap_seconds: int = SAMPLE_GAP_SECONDS, notifier: Callable[[str, str], bool] | None = None) -> None:
        self.store = store; self.gap_seconds = gap_seconds
        self.notifier = notifier
        self.store.recover_open_sessions(datetime.now())
        self._identity: NetworkIdentity | None = None; self._session_id: int | None = None
        self._counters: tuple[int, int] | None = None; self._observed_at: datetime | None = None

    def observe(self, snapshot: NetworkSnapshot) -> str:
        identity = active_identity(snapshot)
        now = snapshot.checked_at
        if identity is None:
            self._finish(now, "complete")
            return "paused"
        item = next((candidate for candidate in snapshot.interfaces if candidate.name == identity.interface), None)
        if item is None or item.rx_bytes is None or item.tx_bytes is None:
            self._mark_partial(now); self._counters = None; self._observed_at = now
            return "partial"
        if self._identity is None or identity.profile_id != self._identity.profile_id or identity.interface != self._identity.interface:
            self._finish(now, "complete")
            self._identity = identity; self._session_id = self.store.begin_session(identity, now)
            self._counters = (item.rx_bytes, item.tx_bytes); self._observed_at = now
            return "tracking"
        if self._counters is None or self._observed_at is None:
            self._counters = (item.rx_bytes, item.tx_bytes); self._observed_at = now
            return "partial"
        old_rx, old_tx = self._counters
        elapsed = (now - self._observed_at).total_seconds()
        # A sample that crosses midnight counts toward the new day: a few seconds of traffic moved by
        # one day is far less misleading than marking every tracked night as incomplete.
        if elapsed <= 0 or elapsed > self.gap_seconds or item.rx_bytes < old_rx or item.tx_bytes < old_tx:
            self._mark_partial(now); self._counters = (item.rx_bytes, item.tx_bytes); self._observed_at = now
            return "partial"
        self.store.add_delta(identity, self._session_id or self.store.begin_session(identity, now), now, item.rx_bytes - old_rx, item.tx_bytes - old_tx)
        self._notify_thresholds(identity, now)
        self._counters = (item.rx_bytes, item.tx_bytes); self._observed_at = now
        return "tracking"

    def stop(self, now: datetime) -> None:
        self._finish(now, "complete")

    def _mark_partial(self, now: datetime) -> None:
        if self._identity and self._observed_at:
            self.store.mark_partial(self._identity, self._observed_at, now)
            if self._session_id:
                self.store.finish_session(self._session_id, now, "partial")
                self._session_id = self.store.begin_session(self._identity, now)

    def _finish(self, now: datetime, state: str) -> None:
        if self._session_id:
            self.store.finish_session(self._session_id, now, state)
        self._identity = None; self._session_id = None; self._counters = None; self._observed_at = None

    def _notify_thresholds(self, identity: NetworkIdentity, now: datetime) -> None:
        if self.notifier is None:
            return
        settings = self.store.budget_settings(identity.profile_id)
        candidates = (("daily", self.store._period(identity.profile_id, "day", now.date().isoformat()), settings.daily_limit_bytes, now.date().isoformat()),)
        billing = self.store.billing_usage(identity.profile_id, now, settings)
        candidates += (("billing cycle", billing.used, billing.limit_bytes, billing.period_start.isoformat()),)
        for label, used, limit, period_key in candidates:
            if not limit or limit <= 0:
                continue
            percentage = used.total_bytes * 100 / limit
            for threshold in settings.thresholds:
                if percentage >= threshold and self.store.claim_alert(identity.profile_id, period_key, label, threshold):
                    self.notifier(f"Data usage alert: {identity.ssid}", f"{label.title()} measured usage reached {threshold}% of its local {format_usage_bytes(limit)} limit ({format_usage_bytes(used.total_bytes)} measured).")


Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


class UsageServiceManager:
    """Installs and controls only this app's consent-gated systemd user service."""

    def __init__(self, project_root: Path | None = None, config_home: Path | None = None, runner: Runner = lambda args: subprocess.run(args, text=True, capture_output=True, timeout=10, check=False)) -> None:
        self.project_root = project_root or Path(__file__).resolve().parents[1]
        self.config_home = config_home or Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        self.runner = runner

    @property
    def unit_path(self) -> Path:
        return self.config_home / "systemd" / "user" / SERVICE_NAME

    def install(self) -> None:
        self.unit_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True); self.unit_path.parent.chmod(0o700)
        from my_fedora_center.activity_recorder import unit_text
        self.unit_path.write_text(unit_text("My Fedora Center passive network usage tracker", self.project_root, "my_fedora_center.usage_tracker", 15), encoding="utf-8")
        self.unit_path.chmod(0o600)

    def _run(self, *arguments: str) -> bool:
        try:
            return self.runner(["systemctl", "--user", *arguments]).returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            return False

    def enable(self) -> bool:
        self.install()
        return self._run("daemon-reload") and self._run("enable", "--now", SERVICE_NAME)

    def stop(self) -> bool:
        return self._run("disable", "--now", SERVICE_NAME)

    def state(self) -> str:
        try:
            result = self.runner(["systemctl", "--user", "is-active", SERVICE_NAME])
            return "tracking" if result.returncode == 0 and result.stdout.strip() == "active" else "off"
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            return "unavailable"
