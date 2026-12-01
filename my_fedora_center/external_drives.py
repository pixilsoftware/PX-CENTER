"""External drives (USB disks, sticks, cards) and removing them safely.

They come from the desktop's own volume monitor, the same source the Files app uses, so "Eject" here does what
"Safely Remove Drive" does there: it finishes writing, closes every volume of the drive and powers it down.
Nothing needs a password. Drives built into the computer are never listed, because they cannot be removed.
"""
from __future__ import annotations

from dataclasses import dataclass
import shutil

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib


@dataclass(frozen=True)
class ExternalDrive:
    name: str
    detail: str          # its volumes in plain words: name, free space, or that it is not opened
    drive: object        # the Gio.Drive to eject


def _size(value: int) -> str:
    amount = float(value)
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if amount < 1000 or unit == "TB": return f"{amount:.0f} {unit}" if unit in ("B", "kB") else f"{amount:.1f} {unit}"
        amount /= 1000
    return ""


def volume_text(volume, usage=shutil.disk_usage) -> str:
    """One volume of a drive: its name and free space when it is opened (mounted)."""
    name = volume.get_name() or "Unnamed volume"
    mount = volume.get_mount()
    path = mount.get_root().get_path() if mount is not None and mount.get_root() is not None else None
    if not path: return f"{name}: connected, not opened"
    try: space = usage(path)
    except OSError: return f"{name}: opened"
    return f"{name}: {_size(space.free)} free of {_size(space.total)}"


def external_drives(monitor=None, usage=shutil.disk_usage) -> list[ExternalDrive]:
    """Every connected drive that can be removed while the computer is on, with what is on it."""
    monitor = monitor or Gio.VolumeMonitor.get()
    found = []
    for drive in monitor.get_connected_drives():
        if not (drive.can_stop() or drive.can_eject()) or not drive.has_media(): continue   # built in, or an empty card reader
        volumes = [volume_text(volume, usage) for volume in drive.get_volumes()]
        found.append(ExternalDrive(drive.get_name() or "External drive", " · ".join(volumes) if volumes else "No readable volume on it", drive))
    return found


def is_external(drive) -> bool:
    """A drive that can be removed while the computer is on (built-in drives cannot)."""
    return bool(drive.can_stop() or drive.can_eject())


def connected_condition(name: str):
    """The notification for a drive that was just connected; it opens the Storage page, where the drive can be ejected."""
    from my_fedora_center.notifications import Condition
    name = " ".join((name or "An external drive").split())[:80]
    return Condition(f"devices:{name}", "devices", f"{name} was connected",
                     "An external drive. Open Storage & Cleanup to see what is on it, and eject it there before you unplug it.", "storage")


def eject_error_text(message: str) -> str:
    """The desktop's reason in words that say what to do."""
    lowered = message.lower()
    if "busy" in lowered or "in use" in lowered: return "It is still in use. Close the files and apps that use it, wait for copying to finish, then try again. Do not unplug it yet."
    if "not authorized" in lowered or "permission" in lowered: return "Permission was not granted, so it was not ejected. Do not unplug it yet."
    return f"It could not be ejected: {message.rstrip('.')}. Do not unplug it yet."


def eject(drive, operation, done) -> None:
    """Remove a drive safely. done(None) when it may be unplugged, done(message) when it must stay plugged in."""
    def finished(source, result, powers_down: bool) -> None:
        try:
            if powers_down: source.stop_finish(result)
            else: source.eject_with_operation_finish(result)
        except GLib.Error as error:
            done(eject_error_text(error.message)); return
        done(None)
    if drive.can_stop():   # close its volumes and power it down, as "Safely Remove Drive" does
        drive.stop(Gio.MountUnmountFlags.NONE, operation, None, lambda source, result: finished(source, result, True))
    else:
        drive.eject_with_operation(Gio.MountUnmountFlags.NONE, operation, None, lambda source, result: finished(source, result, False))
