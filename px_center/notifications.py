"""The notification center: what was worth telling the person, kept in one local list (GTK-free).

Conditions come from the same checks the Dashboard's "needs attention" list uses. Each condition has a
stable key, so it is announced once and then again only as its category allows (a full drive once a day,
a hot processor at most once an hour, a failing drive once per change). Everything is stored in the app's
private state folder; nothing leaves the computer.
"""
from __future__ import annotations

from px_center.private_files import open_private, private_folder, write_private

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path

from px_center.network_usage import state_directory

LIMIT = 200   # notifications kept; the oldest are dropped first
# A once-only condition is forgotten (so that it counts as news when it comes back) only after it has been seen gone for this
# long. Right after the app starts, checks such as the update list are not in yet; without the wait, every start announced them again.
GONE_SECONDS = 600

# category -> (title in Settings, symbolic icon, Settings field that turns it on, seconds before the same thing may be announced again;
# None: once, until it stops being true and happens again)
CATEGORIES = {
    "storage": ("Main drive nearly full", "drive-harddisk-symbolic", "notify_drive_full", 86400),
    "temperature": ("A part running very hot", "dialog-warning-symbolic", "notify_temperature", 3600),
    "memory": ("Memory nearly full", "media-flash-symbolic", "notify_memory", 3600),
    "battery": ("Battery low or worn", "battery-level-20-symbolic", "notify_battery", None),
    "drives": ("A drive reports a problem", "drive-harddisk-solidstate-symbolic", "notify_disk_health", None),
    "updates": ("Important security updates, firmware and new Fedora versions", "software-update-urgent-symbolic", "notify_security_updates", None),
    "services": ("A background service failed", "dialog-error-symbolic", "notify_failed_services", None),
    "network": ("Data allowance nearly used", "network-wireless-symbolic", "notify_network", None),
    "restart": ("Restart needed to finish updates", "system-reboot-symbolic", "notify_restart", 86400),
    "devices": ("An external drive was connected", "drive-removable-media-symbolic", "notify_devices", None),
    "backup": ("The last backup is getting old", "document-save-symbolic", "notify_backup", None),
}
URGENT_CATEGORIES = ("drives",)   # shown on the desktop even during quiet hours


@dataclass(frozen=True)
class Condition:
    """Something that is true right now and may deserve a notification."""
    key: str          # stable while the same thing stays true ("storage", "hot:Processor", "drive:/dev/nvme0:Bad")
    category: str
    title: str
    body: str
    page: str         # the page that shows it


@dataclass(frozen=True)
class Notification:
    id: int
    at: str           # ISO time, minutes
    category: str
    title: str
    body: str
    page: str
    read: bool = False
    key: str = ""     # the condition it came from, so that one thing can be snoozed or muted

    @property
    def when(self) -> datetime:
        return datetime.fromisoformat(self.at)


def enabled_categories(settings) -> set[str]:
    return {category for category, (_title, _icon, field, _repeat) in CATEGORIES.items() if getattr(settings, field, True)}


def in_quiet_hours(now: datetime, enabled: bool, start_hour: int, end_hour: int) -> bool:
    """True inside the quiet window; a window that wraps past midnight (23 to 7) is the usual case."""
    if not enabled or start_hour == end_hour: return False
    hour = now.hour
    return start_hour <= hour < end_hour if start_hour < end_hour else (hour >= start_hour or hour < end_hour)


def describe_time(at: datetime, now: datetime) -> str:
    if at.date() == now.date(): return f"Today {at:%H:%M}"
    if at.date() == (now - timedelta(days=1)).date(): return f"Yesterday {at:%H:%M}"
    return f"{at:%-d %b %H:%M}"


class NotificationCenter:
    """The stored list plus what has already been announced. One instance per process; the file is rewritten whole."""

    def __init__(self, path: Path | None = None, limit: int = LIMIT) -> None:
        self.path = path or state_directory() / "notifications.json"; self.limit = limit
        self.items: list[Notification] = []; self.announced: dict[str, str] = {}; self.next_id = 1
        self.snoozed: dict[str, str] = {}   # key -> ISO time until which it stays silent
        self.muted: set[str] = set()        # keys the person never wants announced
        self._gone: dict[str, datetime] = {}   # key -> when it was first seen gone (this run only)
        self._stamp: float | None = None
        self._load()

    def _sync(self) -> None:
        """The background recorder writes the same file: read it again when it changed on disk."""
        try: stamp = self.path.stat().st_mtime
        except OSError: return
        if stamp != self._stamp:
            self.items = []; self.announced = {}; self.snoozed = {}; self.muted = set(); self._load()

    # ---- storage ----------------------------------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8")); self._stamp = self.path.stat().st_mtime
        except (OSError, ValueError): return
        if not isinstance(raw, dict): return
        for row in raw.get("items", []) if isinstance(raw.get("items"), list) else []:
            try:
                item = Notification(int(row["id"]), str(row["at"]), str(row["category"]), str(row["title"]), str(row["body"]), str(row["page"]), bool(row.get("read")), str(row.get("key", "")))
                datetime.fromisoformat(item.at)
            except (KeyError, TypeError, ValueError):
                continue   # one damaged row does not lose the rest
            self.items.append(item)
        announced = raw.get("announced")
        if isinstance(announced, dict): self.announced = {str(key): str(value) for key, value in announced.items()}
        if isinstance(raw.get("snoozed"), dict): self.snoozed = {str(key): str(value) for key, value in raw["snoozed"].items()}
        if isinstance(raw.get("muted"), list): self.muted = {str(key) for key in raw["muted"]}
        self.items = self._one_each(self.items)
        self.next_id = max([item.id for item in self.items] + [0]) + 1

    @staticmethod
    def _same_thing(item) -> tuple:
        return (item.key,) if item.key else (item.category, item.title)

    @classmethod
    def _one_each(cls, items: list[Notification]) -> list[Notification]:
        """One entry per thing: only the newest notification about each is kept, in its place in the list."""
        last = {cls._same_thing(item): index for index, item in enumerate(items)}
        return [item for index, item in enumerate(items) if last[cls._same_thing(item)] == index]

    def _add(self, condition: Condition, now: datetime) -> Notification:
        """Put a notification at the top. News about the same thing replaces its older entry instead of repeating it."""
        item = Notification(self.next_id, now.isoformat(timespec="minutes"), condition.category, condition.title, condition.body, condition.page, False, condition.key)
        self.next_id += 1
        self.items = [old for old in self.items if self._same_thing(old) != self._same_thing(item)] + [item]
        if len(self.items) > self.limit: self.items = self.items[-self.limit:]
        return item

    def save(self) -> bool:
        try:
            private_folder(self.path.parent)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"items": [asdict(item) for item in self.items], "announced": self.announced,
                                             "snoozed": self.snoozed, "muted": sorted(self.muted)}), encoding="utf-8")
            temporary.chmod(0o600); temporary.replace(self.path)   # atomic: never half a file
            self._stamp = self.path.stat().st_mtime
            return True
        except OSError:
            return False

    # ---- deciding what is new ---------------------------------------------------------------
    def consider(self, conditions: list[Condition], enabled: set[str], now: datetime) -> list[Notification]:
        """Record the conditions that deserve announcing now and return them (newest last).

        A condition is announced when it first appears, and again only after its category's repeat time. When a
        once-only condition stops being true it is forgotten, so the next time it happens counts as new."""
        self._sync()
        for key in [key for key, until in self.snoozed.items() if until <= now.isoformat(timespec="minutes")]: del self.snoozed[key]   # snoozes that ran out
        current = {condition.key for condition in conditions}
        for key in [key for key in self.announced if key not in current]:
            category = key.split(":", 1)[0]
            repeat = CATEGORIES.get(category, ("", "", "", None))[3]
            try: recent = repeat is not None and now - datetime.fromisoformat(self.announced[key]) < timedelta(seconds=repeat)
            except ValueError: recent = False
            if recent: continue   # a repeating one is remembered for its interval, so a flicker does not re-announce
            if repeat is None and (now - self._gone.setdefault(key, now)).total_seconds() < GONE_SECONDS: continue   # not seen gone for long enough yet
            del self.announced[key]; self._gone.pop(key, None)
        for key in current: self._gone.pop(key, None)
        added = []
        for condition in conditions:
            if condition.category not in enabled or condition.category not in CATEGORIES: continue
            if condition.key in self.muted or condition.key in self.snoozed: continue
            repeat = CATEGORIES[condition.category][3]; last = self.announced.get(condition.key)
            if last is not None:
                try: due = repeat is not None and now - datetime.fromisoformat(last) >= timedelta(seconds=repeat)
                except ValueError: due = True
                if not due: continue
            added.append(self._add(condition, now)); self.announced[condition.key] = now.isoformat(timespec="minutes")
        if added: self.save()
        return added

    # ---- reading and tidying ----------------------------------------------------------------
    @property
    def unread(self) -> int:
        return sum(1 for item in self.items if not item.read)

    def newest_first(self) -> list[Notification]:
        self._sync()
        return list(reversed(self.items))

    def record(self, condition: Condition, now: datetime) -> Notification:
        """Add a notification that something else already decided to send (the background recorder, which keeps its own
        once-only memory). It is marked as announced, so the app does not announce the same thing again when it opens."""
        self._sync()
        item = self._add(condition, now); self.announced[condition.key] = item.at
        self.save(); return item

    def snooze(self, key: str, until: datetime) -> None:
        """Stay silent about one thing until a time; it is announced again afterwards if it is still true."""
        if not key: return
        self._sync(); self.snoozed[key] = until.isoformat(timespec="minutes"); self.announced.pop(key, None); self.save()

    def mute(self, key: str) -> None:
        if not key: return
        self._sync(); self.muted.add(key); self.save()

    def unmute_all(self) -> None:
        self._sync(); self.muted.clear(); self.snoozed.clear(); self.save()

    def mark_read(self, identifier: int | None = None) -> None:
        """One notification, or all of them when no id is given."""
        self._sync()
        self.items = [item if (identifier is not None and item.id != identifier) or item.read else Notification(item.id, item.at, item.category, item.title, item.body, item.page, True, item.key)
                      for item in self.items]
        self.save()

    def clear(self) -> None:
        """Empty the list. What was announced stays remembered, so clearing does not bring everything back at once."""
        self._sync(); self.items = []; self.save()
