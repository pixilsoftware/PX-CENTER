"""Read-only XDG desktop autostart discovery using GLib's key-file parser."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import re
import threading

import gi
gi.require_version("GLib", "2.0")
from gi.repository import GLib


@dataclass(frozen=True)
class StartupEntry:
    filename: str
    path: Path
    source: str
    name: str
    description: str | None
    icon_name: str
    state: str
    detail: str
    only_show_in: tuple[str, ...]
    not_show_in: tuple[str, ...]
    delay_seconds: int | None
    try_exec: str | None
    exec_line: str | None
    condition: str | None
    gnome_phase: str | None


@dataclass(frozen=True)
class StartupScan:
    checked_at: datetime
    entries: tuple[StartupEntry, ...]
    messages: tuple[str, ...]


def _string(key_file: GLib.KeyFile, key: str) -> str | None:
    try: return key_file.get_string("Desktop Entry", key)
    except GLib.Error: return None


def _boolean(key_file: GLib.KeyFile, key: str) -> bool | None:
    try: return key_file.get_boolean("Desktop Entry", key)
    except GLib.Error: return None


def _list(key_file: GLib.KeyFile, key: str) -> tuple[str, ...]:
    value = _string(key_file, key)
    return tuple(part for part in (value or "").split(";") if part)


class StartupCollector:
    """Scan only configured XDG autostart directories, without executing entries."""
    def __init__(self, home: Path | None = None, config_home: Path | None = None, config_dirs: tuple[Path, ...] | None = None, desktop: str | None = None, max_entries: int = 500) -> None:
        self.home = home or Path.home()
        self.config_home = config_home or Path(os.environ.get("XDG_CONFIG_HOME", self.home / ".config"))
        configured = os.environ.get("XDG_CONFIG_DIRS", "/etc/xdg")
        self.config_dirs = config_dirs if config_dirs is not None else tuple(Path(item) for item in configured.split(":") if item)
        self.desktops = set((desktop or os.environ.get("XDG_CURRENT_DESKTOP", "GNOME")).split(":"))
        self.max_entries = max_entries

    def _roots(self) -> tuple[tuple[Path, str], ...]:
        return ((self.config_home / "autostart", "Added by you or one of your apps"),) + tuple((directory / "autostart", f"Added by the system ({directory})") for directory in self.config_dirs)

    def scan(self, cancelled: threading.Event | None = None) -> StartupScan:
        selected: dict[str, tuple[Path, str]] = {}; messages = []
        for root, source in self._roots():
            if cancelled and cancelled.is_set(): return StartupScan(datetime.now(), (), ("The startup scan was cancelled.",))
            try:
                if root.is_symlink():
                    messages.append(f"Skipped unsafe autostart directory: {root}."); continue
                files = sorted(root.iterdir())
            except FileNotFoundError: continue
            except PermissionError: messages.append(f"Permission denied reading {source.casefold()}."); continue
            except OSError as error: messages.append(f"Could not read {source.casefold()}: {error}."); continue
            for path in files:
                if len(selected) >= self.max_entries: messages.append("The bounded startup scan reached its entry limit."); break
                if path.name.endswith(".desktop") and path.name not in selected:
                    selected[path.name] = (path, source)
        entries = []
        for filename, (path, source) in selected.items():
            if cancelled and cancelled.is_set(): return StartupScan(datetime.now(), (), ("The startup scan was cancelled.",))
            entries.append(self._parse(filename, path, source))
        return StartupScan(datetime.now(), tuple(sorted(entries, key=lambda item: item.name.casefold())), tuple(messages))

    def _parse(self, filename: str, path: Path, source: str) -> StartupEntry:
        fallback = StartupEntry(filename, path, source, filename.removesuffix(".desktop"), None, "application-x-executable-symbolic", "Invalid or unavailable", "The desktop entry could not be interpreted safely.", (), (), None, None, None, None, None)
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 256_000: return fallback
            key_file = GLib.KeyFile(); key_file.load_from_file(str(path), GLib.KeyFileFlags.NONE)
        except (GLib.Error, OSError): return fallback
        name, entry_type, exec_line = _string(key_file, "Name"), _string(key_file, "Type"), _string(key_file, "Exec")
        if not name or entry_type != "Application" or not exec_line:
            return fallback
        only_show_in, not_show_in = _list(key_file, "OnlyShowIn"), _list(key_file, "NotShowIn")
        icon = _string(key_file, "Icon") or "application-x-executable-symbolic"
        icon = icon if re.fullmatch(r"[A-Za-z0-9_.-]+", icon) else "application-x-executable-symbolic"
        delay_text = _string(key_file, "X-GNOME-Autostart-Delay")
        try: delay = int(delay_text) if delay_text is not None and int(delay_text) >= 0 else None
        except ValueError: delay = None
        hidden, gnome_enabled = _boolean(key_file, "Hidden"), _boolean(key_file, "X-GNOME-Autostart-enabled")
        condition, try_exec, phase = _string(key_file, "AutostartCondition"), _string(key_file, "TryExec"), _string(key_file, "X-GNOME-Autostart-Phase")
        if hidden is True or ("GNOME" in self.desktops and gnome_enabled is False):
            state, detail = "Disabled", "It is turned off, so it does not start automatically."
        elif (only_show_in and not self.desktops.intersection(only_show_in)) or self.desktops.intersection(not_show_in):
            state, detail = "Not applicable to this desktop", "Made for a different desktop, so it does not start here."
        elif condition or try_exec:
            state, detail = "Condition not verified", "It starts only under a condition this page did not check."
        else:
            state, detail = "Configured to start", "Starts when you log in."
        return StartupEntry(filename, path, source, name, _string(key_file, "Comment"), icon, state, detail, only_show_in, not_show_in, delay, try_exec, exec_line, condition, phase)
