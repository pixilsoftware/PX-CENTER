"""Moving over from the app's former name, My Fedora Center.

Settings and history are copied to the new folders the first time PX-CENTER starts, so nothing is lost. What the old
name left running is not removed on its own: the first-run window lists it ("old_install") and removes it when the
person allows. That is the old top bar extension (which would otherwise show a second set of figures) and the old
background services (which would fail, their program being gone), each one turned back on under the new name when it
was on before."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

OLD, NEW = "my-fedora-center", "px-center"
OLD_EXTENSION = "my-fedora-center@myfedoracenter.github.io"
OLD_UNITS = ("my-fedora-center-remote.service", "my-fedora-center-usage-tracker.service", "my-fedora-center-activity.service",
             "my-fedora-center-backup.timer", "my-fedora-center-backup.service")


def _home(variable: str, default: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / default)


MOVED_MARK = ".moved-from-my-fedora-center"


def move_old_data(config_home: Path | None = None, state_home: Path | None = None) -> list[str]:
    """Copy the former settings and history folders to the new names, once (a mark in the new folder says it was done).
    Each file or folder the new one lacks is copied; one already there is newer and kept, so a new folder made before
    this ran (by the top bar extension, say) does not stop the move. The old folders are left in place. Returns the
    folders copied into. Never raises: a copy that fails starts fresh."""
    moved = []
    for home in (config_home or _home("XDG_CONFIG_HOME", ".config"), state_home or _home("XDG_STATE_HOME", ".local/state")):
        old, new = home / OLD, home / NEW
        try:
            if not old.is_dir() or (new / MOVED_MARK).exists(): continue
            new.mkdir(mode=0o700, parents=True, exist_ok=True); new.chmod(0o700)
            for entry in old.iterdir():
                target = new / entry.name
                if target.exists() or target.is_symlink(): continue
                if entry.is_dir() and not entry.is_symlink(): shutil.copytree(entry, target, symlinks=True)
                else: shutil.copy2(entry, target, follow_symlinks=False)
            (new / MOVED_MARK).write_text("Settings and history were copied here from the app's former name.\n")
            moved.append(str(new))
        except OSError:
            pass
    return moved


def old_install(data_home: Path | None = None, config_home: Path | None = None) -> dict:
    """What the former name left: {"extension": its folder or None, "units": unit files present}."""
    data = data_home or _home("XDG_DATA_HOME", ".local/share"); config = config_home or _home("XDG_CONFIG_HOME", ".config")
    extension = data / "gnome-shell" / "extensions" / OLD_EXTENSION
    units = [config / "systemd" / "user" / name for name in OLD_UNITS if (config / "systemd" / "user" / name).exists()]
    return {"extension": extension if extension.is_dir() else None, "units": units}


def _run(arguments: list[str]) -> subprocess.CompletedProcess | None:
    try: return subprocess.run(arguments, text=True, capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired): return None


def remove_old(found: dict | None = None, run=_run, restart=None) -> bool:
    """Turn the former name's pieces off and move them to the trash (never deleted outright), then turn on under the new
    name each background service that was on. True when nothing of the old install is left."""
    found = found or old_install()
    was_on = []
    for unit in found["units"]:
        state = run(["systemctl", "--user", "is-enabled", unit.name])
        if state is not None and state.stdout.strip() in ("enabled", "enabled-runtime"): was_on.append(unit.name)
        run(["systemctl", "--user", "disable", "--now", unit.name])
        run(["gio", "trash", str(unit)])
    if found["units"]: run(["systemctl", "--user", "daemon-reload"])
    if found["extension"] is not None:
        run(["gnome-extensions", "disable", OLD_EXTENSION])
        run(["gio", "trash", str(found["extension"])])
    (restart or turn_back_on)(was_on)
    left = old_install()
    return left["extension"] is None and not left["units"]


def turn_back_on(was_on: list[str]) -> None:
    """The new name's service for each old one that was on."""
    for name in was_on:
        try:
            if name.endswith("-remote.service"):
                from px_center.remote_status import RemoteService
                RemoteService().enable()
            elif name.endswith("-usage-tracker.service"):
                from px_center.network_usage import UsageServiceManager
                UsageServiceManager().enable()
            elif name.endswith("-activity.service"):
                from px_center.activity_recorder import ActivityServiceManager
                ActivityServiceManager().enable()
            elif name.endswith("-backup.timer"):
                from px_center.backup_schedule import BackupSchedule
                BackupSchedule().enable()
        except Exception:
            pass   # the setting is kept; the person can turn it on again where it lives
