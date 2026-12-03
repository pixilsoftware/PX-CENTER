"""User settings: attention thresholds, notifications, Dashboard layout and widgets (GTK-free).

Stored as JSON in ``$XDG_CONFIG_HOME/px-center/settings.json`` (folder 0700, file 0600).
A missing or damaged file falls back to defaults; values are clamped to sensible ranges so a
hand-edited file can never produce nonsense alerts.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
import json
import os
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    storage_attention_percent: int = 90     # drive this full or more needs attention
    battery_health_attention_percent: int = 50
    wifi_near_percent: int = 80             # Wi-Fi allowance "nearly used" from this share
    notify_drive_full: bool = True          # only sent by the background recorder, when it is enabled
    notify_failed_services: bool = True
    notify_disk_health: bool = True         # a drive's own SMART report turns Caution or Bad
    notify_security_updates: bool = True    # important or critical security updates (cached data, checked a few times a day)
    notify_temperature: bool = True         # a part within 10 °C of its own limit
    notify_memory: bool = True              # less than a tenth of memory left for apps
    notify_battery: bool = True             # battery low while unplugged, or worn below the health threshold
    notify_network: bool = True             # Wi-Fi allowance nearly used or exceeded
    notify_restart: bool = True             # updates waiting for a restart
    notify_devices: bool = True             # an external drive (USB disk, stick, card) was connected while the app is open
    notify_backup: bool = True              # the last backup is older than the Backup page's reminder asks for
    notify_desktop: bool = True             # also show notifications on the desktop, not only in the app's list
    quiet_hours: bool = False               # during these hours notifications are listed but not shown on the desktop
    quiet_from: int = 23
    quiet_to: int = 7
    startup_checks: bool = True             # cached updates, startup time and errors once when the app opens
    check_new_fedora: bool = False          # ask fedoraproject.org for a newer Fedora when the app opens (off: it goes online)
    # Dashboard: which tiles and cards show, in this order (customised from the Dashboard).
    dashboard_tiles: tuple[str, ...] = ("cpu", "memory", "storage", "battery", "network")
    dashboard_cards: tuple[str, ...] = ("activity", "panel", "memory", "temperatures", "processes", "wifi", "power", "changes", "week")
    # Cards the person has already been offered; cards added in later versions are shown once, at the end.
    dashboard_cards_known: tuple[str, ...] = ("activity", "panel", "memory", "temperatures", "processes", "wifi", "power", "changes", "week")
    # Read by the PX-CENTER GNOME Shell extension, when it is installed.
    panel_indicator: bool = True
    panel_items: tuple[str, ...] = ("cpu", "memory")   # the figures shown in the top bar itself; the rest are in its menu
    panel_position: int = 2                 # where they sit in the top bar: 0 left, 1 middle, 2 right
    shell_interval: int = 2                 # seconds between readings for the top bar and widgets (1 livelier, 5 easier on the battery)
    shell_fahrenheit: bool = False          # top bar and widgets show temperatures in °F
    sidebar_folded: bool = False            # the app's side menu shows icons only, so pages get the width
    login_offered: bool = False             # the first-run window has already suggested opening PX-CENTER at login
    terms_accepted: str = ""                # what was accepted: "terms-version app-version date" (see terms.py); empty: not yet
    setup_never_ask: bool = False           # the first-run window that lists missing permissions is not shown again (Settings still opens it)
    shell_bits: bool = False                # top bar and widgets show network speed in bits (Mbit/s), as internet plans are sold
    desktop_widgets: tuple[str, ...] = ("cpu", "memory", "network")
    desktop_widgets_small: tuple[str, ...] = ()   # the shown widgets that use the small size; the others are large


# Every value a list setting may hold, in its default order.
CHOICES = {
    "dashboard_tiles": ("cpu", "memory", "storage", "battery", "network", "temperature", "gpu"),
    "dashboard_cards": ("activity", "panel", "memory", "temperatures", "processes", "wifi", "power", "changes", "week"),
    "dashboard_cards_known": ("activity", "panel", "memory", "temperatures", "processes", "wifi", "power", "changes", "week"),
    "desktop_widgets": ("cpu", "memory", "network", "battery", "storage", "temperature", "system", "apps", "gpu", "wifi", "updates"),
    "desktop_widgets_small": ("cpu", "memory", "network", "battery", "storage", "temperature", "system", "apps", "gpu", "wifi", "updates"),
    "panel_items": ("cpu", "memory", "temperature", "download", "upload", "session", "battery", "power", "storage", "load"),
}

LIMITS = {"storage_attention_percent": (50, 99), "battery_health_attention_percent": (10, 90), "wifi_near_percent": (50, 99), "quiet_from": (0, 23), "quiet_to": (0, 23),
          "panel_position": (0, 2), "shell_interval": (1, 5)}


def config_directory(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    return Path(env.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "px-center"


def settings_path(environ: dict[str, str] | None = None) -> Path:
    return config_directory(environ) / "settings.json"


# The cards that existed before the list of known cards was saved.
FIRST_CARDS = ("activity", "panel", "memory", "temperatures", "processes", "wifi")


def _clean(raw: dict) -> Settings:
    defaults = Settings(); values = {}
    if isinstance(raw.get("dashboard_cards"), (list, tuple)):
        # Saved choices predate some cards: add the ones never offered, without bringing back hidden ones.
        known = raw.get("dashboard_cards_known")
        known = set(known) if isinstance(known, (list, tuple)) else set(FIRST_CARDS)
        raw = dict(raw, dashboard_cards=list(raw["dashboard_cards"]) + [name for name in CHOICES["dashboard_cards"] if name not in known],
                   dashboard_cards_known=list(CHOICES["dashboard_cards"]))
    for item in fields(Settings):
        value = raw.get(item.name, getattr(defaults, item.name))
        if item.name in CHOICES:
            # Known names only, each once, in the saved order; anything else falls back to the default.
            if isinstance(value, (list, tuple)) and all(isinstance(name, str) for name in value):
                values[item.name] = tuple(dict.fromkeys(name for name in value if name in CHOICES[item.name]))
            else:
                values[item.name] = getattr(defaults, item.name)
        elif isinstance(getattr(defaults, item.name), str):
            values[item.name] = value if isinstance(value, str) and len(value) <= 80 else getattr(defaults, item.name)
        elif isinstance(getattr(defaults, item.name), bool):
            values[item.name] = value if isinstance(value, bool) else getattr(defaults, item.name)
        else:
            try: number = int(value)
            except (TypeError, ValueError): number = getattr(defaults, item.name)
            low, high = LIMITS[item.name]; values[item.name] = max(low, min(high, number))
    return Settings(**values)


def load_settings(path: Path | None = None) -> Settings:
    path = path or settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    return _clean(raw) if isinstance(raw, dict) else Settings()


def save_settings(settings: Settings, path: Path | None = None) -> Settings:
    path = path or settings_path()
    cleaned = _clean(asdict(settings))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True); path.parent.chmod(0o700)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(cleaned), indent=2), encoding="utf-8"); temporary.chmod(0o600)
    temporary.replace(path)  # atomic: a crash never leaves half a file
    return cleaned


def update_settings(path: Path | None = None, **changes) -> Settings:
    return save_settings(replace(load_settings(path), **changes), path)
