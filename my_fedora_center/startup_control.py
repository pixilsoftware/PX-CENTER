"""Turning a startup entry off and on again, the way the desktop itself does it (XDG autostart).

Nothing here needs a password or touches the system's own files: an entry is switched off by a file in the
person's own ~/.config/autostart with Hidden=true (for a system entry, a copy of it), and switched back on by
removing that again. Parts of the desktop session are never offered, because turning them off can break
sign-in, saved passwords or accessibility.
"""
from __future__ import annotations

import os
from pathlib import Path
import re

import gi
gi.require_version("GLib", "2.0")
from gi.repository import GLib

from my_fedora_center.startup_apps import StartupEntry

MANAGED = "X-MyFedoraCenter-Managed"   # marks a copy this app made to switch a system entry off, so it can be removed again
ADDED = "X-MyFedoraCenter-Added"       # marks an entry this app added at the person's request, so it can be removed from the list again
FILENAME = re.compile(r"[A-Za-z0-9_.@+-]+\.desktop")
# Session parts shipped by the desktop and the system: keyring, accessibility, settings daemon, input methods, guest agents…
SESSION_PARTS = re.compile(r"^(org\.gnome\.SettingsDaemon\.|org\.gnome\.Shell|org\.gnome\.Evolution-alarm|gnome-keyring|gnome-shell|gnome-initial-setup|at-spi|xdg-user-dirs|"
                           r"user-dirs-update|polkit|lxpolkit|org\.kde\.|plasma|kwallet|im-launch|ibus|fcitx|pulseaudio|pipewire|wireplumber|spice-vdagent|vmware-user|vboxclient|"
                           r"orca-autostart|localsearch|tracker-miner|geoclue|nm-applet|org\.freedesktop\.problems|liveinst|sealertauto|abrt)", re.IGNORECASE)
PROTECTED_REASON = "Part of the desktop itself. Turning it off could break sign-in, saved passwords or accessibility, so it stays on."


def user_autostart(config_home: Path) -> Path:
    return config_home / "autostart"


def toggle_reason(entry: StartupEntry, config_home: Path) -> str | None:
    """Why this entry has no working switch, or None when it can be turned off and on."""
    if entry.state not in ("Configured to start", "Disabled"):
        return "It does not start on this desktop, so there is nothing to turn off."
    if not FILENAME.fullmatch(entry.filename):
        return "Its file has an unusual name, so it is left as it is."
    mine = entry.path.parent == user_autostart(config_home)
    if not mine and (entry.gnome_phase or SESSION_PARTS.match(entry.filename)): return PROTECTED_REASON
    return None


def _load(path: Path) -> GLib.KeyFile:
    key_file = GLib.KeyFile(); key_file.load_from_file(str(path), GLib.KeyFileFlags.KEEP_COMMENTS | GLib.KeyFileFlags.KEEP_TRANSLATIONS)
    return key_file


def _managed(path: Path) -> bool | None:
    try: return _load(path).get_boolean("Desktop Entry", MANAGED)
    except GLib.Error: return False
    except OSError: return None


def _write(key_file: GLib.KeyFile, target: Path) -> None:
    folder = target.parent
    if folder.is_symlink(): raise OSError("the startup folder is a link to another place")
    folder.mkdir(parents=True, exist_ok=True)
    if target.is_symlink(): raise OSError("the entry is a link to another file")
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(key_file.to_data()[0], encoding="utf-8")
    os.replace(temporary, target)   # atomic: the desktop never reads half a file


def set_startup(entry: StartupEntry, enabled: bool, config_home: Path, config_dirs: tuple[Path, ...]) -> str:
    """Turn one entry on or off for this person and return a sentence saying what now happens.
    Raises ValueError when the entry may not be changed and OSError when the file could not be written."""
    reason = toggle_reason(entry, config_home)
    if reason: raise ValueError(reason)
    target = user_autostart(config_home) / entry.filename
    mine = entry.path.parent == user_autostart(config_home)
    system_copy = next((folder / "autostart" / entry.filename for folder in config_dirs if (folder / "autostart" / entry.filename).is_file()), None)
    if not enabled:
        key_file = _load(entry.path)
        key_file.set_boolean("Desktop Entry", "Hidden", True)
        if not mine: key_file.set_boolean("Desktop Entry", MANAGED, True)   # a copy of the system's entry, made only to switch it off
        _write(key_file, target)
        return f"{entry.name} will no longer start when you log in. If it is running now, it keeps running until you log out."
    if not mine: return f"{entry.name} already starts when you log in."
    key_file = _load(target)
    try: managed = key_file.get_boolean("Desktop Entry", MANAGED)
    except GLib.Error: managed = False
    if managed and system_copy is not None:
        target.unlink()   # the copy only existed to switch it off: without it the system's own entry applies again
    else:
        for key in ("Hidden", MANAGED):
            try: key_file.remove_key("Desktop Entry", key)
            except GLib.Error: pass
        try:
            if key_file.get_boolean("Desktop Entry", "X-GNOME-Autostart-enabled") is False: key_file.set_boolean("Desktop Entry", "X-GNOME-Autostart-enabled", True)
        except GLib.Error: pass
        _write(key_file, target)
    return f"{entry.name} will start again the next time you log in."


def added_here(path: Path) -> bool:
    """True for an entry this app added to startup (the only kind it offers to remove from the list)."""
    try: return _load(path).get_boolean("Desktop Entry", ADDED)
    except (GLib.Error, OSError): return False


def add_startup(desktop_file: Path, desktop_id: str, config_home: Path) -> str:
    """Make an installed app start at login: a copy of its own launcher in the person's startup folder, as the desktop's
    own tools do. Raises ValueError when it cannot be added and OSError when the file could not be written."""
    filename = desktop_id if desktop_id.endswith(".desktop") else f"{desktop_id}.desktop"
    if not FILENAME.fullmatch(filename): raise ValueError("this app's launcher has an unusual name")
    target = user_autostart(config_home) / filename
    if target.exists(): raise ValueError("it is already in the startup list")
    try: key_file = _load(desktop_file)
    except GLib.Error: raise ValueError("its launcher could not be read")
    try:
        name = key_file.get_locale_string("Desktop Entry", "Name", None); kind = key_file.get_string("Desktop Entry", "Type"); key_file.get_string("Desktop Entry", "Exec")
    except GLib.Error:
        raise ValueError("its launcher does not say how to start it")
    if kind != "Application": raise ValueError("it is not an app that can be started")
    for key in ("Hidden", "NoDisplay"):   # the copy must be allowed to start even if the launcher is hidden from menus
        try: key_file.remove_key("Desktop Entry", key)
        except GLib.Error: pass
    key_file.set_boolean("Desktop Entry", "X-GNOME-Autostart-enabled", True); key_file.set_boolean("Desktop Entry", ADDED, True)
    _write(key_file, target)
    return f"{name} will start the next time you log in. Turn its switch off, or remove it from its details, to undo this."


def remove_startup(entry: StartupEntry, config_home: Path) -> str:
    """Take an entry this app added back out of the list. Other entries are only switched off, never deleted."""
    if entry.path.parent != user_autostart(config_home) or not added_here(entry.path):
        raise ValueError("only apps added from this page can be removed; use the switch to turn this one off")
    if entry.path.is_symlink(): raise OSError("the entry is a link to another file")
    entry.path.unlink()
    return f"{entry.name} was removed from the startup list. The app itself is still installed."
