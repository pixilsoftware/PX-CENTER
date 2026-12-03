"""Opening PX-CENTER when the person logs in: its own launcher, copied into their startup folder (XDG autostart),
the way the desktop's own tools add an app. Offered once in the first-run window, and switched in Settings."""
from __future__ import annotations

import os
from pathlib import Path

from px_center.startup_control import add_startup, added_here

APP_ID = "io.github.pixilsoftware.PXCenter"


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def entry(config_home: Path | None = None) -> Path:
    return (config_home or _config_home()) / "autostart" / f"{APP_ID}.desktop"


def launcher(data_dirs: list[Path] | None = None) -> Path | None:
    """This app's own launcher: the person's copy first (made by bin/install-launcher), then the installed one."""
    folders = data_dirs or [Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")] + \
        [Path(folder) for folder in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if folder]
    return next((folder / "applications" / f"{APP_ID}.desktop" for folder in folders if (folder / "applications" / f"{APP_ID}.desktop").is_file()), None)


def is_on(config_home: Path | None = None) -> bool:
    """True when PX-CENTER opens at login: its entry is there and not switched off (Hidden or not enabled)."""
    path = entry(config_home)
    try: text = path.read_text(encoding="utf-8")
    except OSError: return False
    return "Hidden=true" not in text and "X-GNOME-Autostart-enabled=false" not in text


def turn_on(config_home: Path | None = None, data_dirs: list[Path] | None = None) -> bool:
    """Add it to startup. False when its launcher cannot be found or the entry cannot be written."""
    home = config_home or _config_home(); path = entry(home); source = launcher(data_dirs)
    if source is None: return False
    try:
        if path.exists():
            if not added_here(path): return is_on(home)   # one the person made themselves is theirs: left as it is
            path.unlink()                                 # ours but switched off: made again, switched on
        path.parent.mkdir(parents=True, exist_ok=True)
        add_startup(source, APP_ID, home)
    except (OSError, ValueError):
        return False
    return is_on(home)


def turn_off(config_home: Path | None = None) -> bool:
    """Take it out of startup again. Only an entry this app added is removed; True when it no longer opens at login."""
    path = entry(config_home)
    try:
        if path.exists() and added_here(path): path.unlink()
    except OSError:
        return False
    return not is_on(config_home)
