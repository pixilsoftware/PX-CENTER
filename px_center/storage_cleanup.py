"""Read-only, bounded storage measurements for explicitly scoped user locations."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import stat
import threading
from typing import Callable


@dataclass(frozen=True)
class StorageSpace:
    total_bytes: int | None
    used_bytes: int | None
    available_bytes: int | None
    used_percent: float | None
    state: str = "ready"
    detail: str = ""


@dataclass(frozen=True)
class DirectoryScan:
    name: str
    kind: str
    path: Path
    bytes_used: int | None
    state: str
    detail: str
    entries_seen: int = 0


@dataclass(frozen=True)
class DetailItem:
    name: str
    path: Path
    item_type: str
    bytes_used: int | None
    state: str
    detail: str = ""
    device: int | None = None
    inode: int | None = None
    modified_ns: int | None = None   # with the inode and size, says it is still the same file: an inode number
    changed_ns: int | None = None    # is reused at once when a file is deleted and another made


@dataclass(frozen=True)
class DetailReview:
    title: str
    root: Path
    total_bytes: int | None
    state: str
    detail: str
    items: tuple[DetailItem, ...] = ()


@dataclass(frozen=True)
class TrashTarget:
    name: str
    device: int
    inode: int
    size_bytes: int
    modified_ns: int | None = None
    changed_ns: int | None = None


@dataclass(frozen=True)
class DeletionResult:
    name: str
    state: str
    detail: str


def format_bytes(value: int | None) -> str:
    """Disk and download sizes in decimal units (1 GB = 1000³ bytes), as GNOME Files and Disks show them."""
    if value is None:
        return "Unavailable"
    size = float(value)
    for unit in ("B", "kB", "MB", "GB", "TB", "PB"):
        if size < 1000 or unit == "PB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} PB"


def format_memory(value: int | None) -> str:
    """Memory in binary units (1 GiB = 1024³ bytes), as GNOME's About page and System Monitor show it."""
    if value is None:
        return "Unavailable"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


def parse_mounts(text: str) -> tuple[tuple[str, str, str], ...]:
    """(mount point, kind of filesystem, what it is on) for each line of /proc/self/mountinfo."""
    mounts = []
    for line in text.splitlines():
        left, separator, right = line.partition(" - ")
        fields, tail = left.split(), right.split()
        if not separator or len(fields) < 5 or len(tail) < 2: continue
        mounts.append((fields[4].replace("\\040", " ").replace("\\011", "\t"), tail[0], tail[1]))
    return tuple(mounts)


def mount_of(path: Path, mounts: tuple[tuple[str, str, str], ...]) -> tuple[str, str, str] | None:
    """The mount that holds a path: the one with the longest mount point that is the path or one of its parents."""
    text = str(path); best = None
    for mount in mounts:
        point = mount[0]
        if (text == point or text.startswith(point.rstrip("/") + "/")) and (best is None or len(point) > len(best[0])): best = mount
    return best


def drive_kind(path: Path, root: Path, mounts: tuple[tuple[str, str, str], ...]) -> str:
    """Where a folder that is not on the root's own filesystem really is: "same" (another part of the same partition,
    such as the home folder on Fedora's default layout), "none" (made by the system while it runs; takes no drive
    space) or "other" (another drive or partition)."""
    here, there = mount_of(root, mounts), mount_of(path, mounts)
    if here is None or there is None: return "other"
    if not there[2].startswith("/dev/"): return "none"
    return "same" if there[2] == here[2] else "other"


class StorageCollector:
    """Measures folders by adding up file sizes; never reads file contents and never follows shortcuts (symlinks)."""

    def __init__(
        self,
        home: Path | None = None,
        *,
        statvfs: Callable[[str], os.statvfs_result] = os.statvfs,
        scandir: Callable[[str | Path], os.ScandirIterator[str]] = os.scandir,
        lstat: Callable[[str | Path], os.stat_result] = os.lstat,
        max_entries: int = 100_000,
    ) -> None:
        self.home = home or Path.home()
        self._statvfs, self._scandir, self._lstat = statvfs, scandir, lstat
        self._max_entries = max_entries

    def main_storage(self) -> StorageSpace:
        try:
            data = self._statvfs("/")
            total = data.f_blocks * data.f_frsize
            available = data.f_bavail * data.f_frsize
            used = total - available
            return StorageSpace(total, used, available, (100 * used / total) if total else 0)
        except OSError as error:
            return StorageSpace(None, None, None, None, "unavailable", f"Could not read main storage: {error}")

    def locations(self) -> tuple[tuple[str, str, Path, str], ...]:
        cache = Path(os.environ.get("XDG_CACHE_HOME", self.home / ".cache"))
        data = Path(os.environ.get("XDG_DATA_HOME", self.home / ".local" / "share"))
        return (
            ("Downloads", "User files", self.home / "Downloads", "Files you chose to download. Review before removing anything."),
            ("User cache", "Cache", cache, "Temporary files apps keep to work faster. They can be viewed here but not deleted."),
            ("Trash", "Trash", data / "Trash" / "files", "Items moved to Trash still use space until you empty it."),
        ) + tuple((name, "User files", self.home / name, f"Your {name.lower()} folder.") for name in ("Documents", "Pictures", "Videos", "Music", "Desktop")
                  if (self.home / name).is_dir())  # personal folders, where they exist, so the drive's picture is fuller

    def scan_locations(self, cancelled: threading.Event | None = None) -> tuple[DirectoryScan, ...]:
        return tuple(self._scan_location(name, kind, path, detail, cancelled) for name, kind, path, detail in self.locations())

    def review_cache(self, cancelled: threading.Event | None = None) -> DetailReview:
        return self.review_children(self.locations()[1][2], "User Cache", cancelled)

    def review_trash(self, cancelled: threading.Event | None = None) -> DetailReview:
        return self.review_children(self.locations()[2][2], "Trash", cancelled)

    def review_children(self, root: Path, title: str, cancelled: threading.Event | None = None, *, allowed_root: Path | None = None,
                        kind_of: Callable[[Path], str] | None = None) -> DetailReview:
        """The items of one folder with their sizes, largest first. kind_of, when given, says where a folder on a different
        filesystem really is (see drive_kind), so parts of the same partition are counted and system-made folders are not a gap."""
        if allowed_root is not None and root != allowed_root and allowed_root not in root.parents:
            return DetailReview(title, root, None, "unavailable", "This folder cannot be opened here.")
        try:
            root_info = self._lstat(root)
        except FileNotFoundError:
            return DetailReview(title, root, None, "unavailable", "This location no longer exists.")
        except PermissionError:
            return DetailReview(title, root, None, "permission_denied", "Permission was denied for this location.")
        except OSError as error:
            return DetailReview(title, root, None, "unavailable", f"Could not read this location: {error}.")
        if not stat.S_ISDIR(root_info.st_mode):
            return DetailReview(title, root, None, "unavailable", "This is not a folder.")
        items: list[DetailItem] = []
        partial, entries_seen = False, 0
        try:
            with self._scandir(root) as entries:
                for entry in entries:
                    if cancelled and cancelled.is_set():
                        partial = True; break
                    entries_seen += 1
                    if entries_seen > self._max_entries:
                        partial = True; break
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except PermissionError:
                        items.append(DetailItem(entry.name, Path(entry.path), "Unavailable", None, "permission_denied", "Permission was denied."))
                        partial = True; continue
                    except OSError:
                        items.append(DetailItem(entry.name, Path(entry.path), "Unavailable", None, "partial", "Item changed while scanning."))
                        partial = True; continue
                    if stat.S_ISLNK(info.st_mode):
                        items.append(DetailItem(entry.name, Path(entry.path), "Symbolic link", None, "partial", "A shortcut to another place; not measured.", info.st_dev, info.st_ino))
                        partial = partial or kind_of is None; continue   # while exploring, a shortcut is not a gap: it takes no space itself
                    if stat.S_ISREG(info.st_mode):
                        items.append(DetailItem(entry.name, Path(entry.path), "File", info.st_size, "ready", "", info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
                    elif stat.S_ISDIR(info.st_mode):
                        place = "here" if info.st_dev == root_info.st_dev else kind_of(Path(entry.path)) if kind_of else "other"
                        if place == "none":   # /proc, /sys, /run…: nothing on the drive, so nothing is missing from the total
                            items.append(DetailItem(entry.name, Path(entry.path), "Folder", None, "ready", "Made by the system while it runs; takes no space on the drive.", info.st_dev, info.st_ino))
                            continue
                        if place == "other":
                            items.append(DetailItem(entry.name, Path(entry.path), "Folder", None, "partial", "On another drive; not measured.", info.st_dev, info.st_ino))
                            partial = True; continue
                        size, state, detail = self._measure_tree(Path(entry.path), info.st_dev, cancelled, kind_of)
                        items.append(DetailItem(entry.name, Path(entry.path), "Folder", size, state, detail, info.st_dev, info.st_ino))
                        partial = partial or state != "ready"
                    else:
                        items.append(DetailItem(entry.name, Path(entry.path), "Other", None, "partial", "Not measured."))
                        partial = True
        except PermissionError:
            return DetailReview(title, root, None, "permission_denied", "Permission was denied for this location.")
        except OSError as error:
            return DetailReview(title, root, None, "unavailable", f"Could not read this location: {error}.")
        items.sort(key=lambda item: item.bytes_used if item.bytes_used is not None else -1, reverse=True)
        total = sum(item.bytes_used or 0 for item in items)
        if partial:
            return DetailReview(title, root, total, "partial", "Some items could not be measured, so the total may be too low.", tuple(items))
        return DetailReview(title, root, total, "ready", "Largest first.", tuple(items))

    def _measure_tree(self, root: Path, device: int, cancelled: threading.Event | None, kind_of: Callable[[Path], str] | None = None) -> tuple[int, str, str]:
        total, seen, partial = 0, 0, False
        devices = {device}   # filesystems counted as this drive; kind_of may add parts of the same partition found on the way
        stack = [root]
        while stack:
            if cancelled and cancelled.is_set():
                return total, "partial", "Scan was stopped before completion."
            current = stack.pop()
            try:
                with self._scandir(current) as entries:
                    for entry in entries:
                        if cancelled and cancelled.is_set():
                            return total, "partial", "Scan was stopped before completion."
                        seen += 1
                        if seen > self._max_entries:
                            return total, "partial", "Too many files to measure in one go; the size shown is incomplete."
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            partial = True; continue
                        if stat.S_ISREG(info.st_mode):
                            total += info.st_size
                        elif stat.S_ISDIR(info.st_mode):
                            if info.st_dev in devices:
                                stack.append(Path(entry.path))
                            elif kind_of is not None and (place := kind_of(Path(entry.path))) != "other":
                                if place == "same": devices.add(info.st_dev); stack.append(Path(entry.path))
                            else:
                                partial = True
                        elif stat.S_ISLNK(info.st_mode):
                            partial = partial or kind_of is None   # while exploring, a shortcut is not a gap: it takes no space itself
            except OSError:
                partial = True
        return total, ("partial" if partial else "ready"), ("Some nested items were skipped." if partial else "")

    def trash_targets(self, review: DetailReview) -> tuple[TrashTarget, ...]:
        trash_root = self.locations()[2][2]
        if review.root != trash_root:
            return ()
        return tuple(
            TrashTarget(item.name, item.device, item.inode, item.bytes_used, item.modified_ns, item.changed_ns)
            for item in review.items
            if item.item_type == "File" and item.state == "ready" and item.device is not None
            and item.inode is not None and item.bytes_used is not None and item.path.parent == trash_root
        )

    def delete_trash_targets(self, targets: tuple[TrashTarget, ...]) -> tuple[DeletionResult, ...]:
        """Permanently remove explicitly selected regular files from local Trash only."""
        if not targets:
            return ()
        root = self.locations()[2][2]
        flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
        try:
            root_fd = os.open(root, flags)
        except OSError as error:
            return tuple(DeletionResult(target.name, "failed", f"Could not open local Trash safely: {error}.") for target in targets)
        try:
            root_info = os.fstat(root_fd)
            info_fd = self._open_trash_info()
            try:
                return tuple(self._delete_one(root_fd, root_info.st_dev, info_fd, target) for target in targets)
            finally:
                if info_fd is not None:
                    os.close(info_fd)
        finally:
            os.close(root_fd)

    def _open_trash_info(self) -> int | None:
        info = self.locations()[2][2].parent / "info"
        try:
            return os.open(info, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            return None

    def _delete_one(self, root_fd: int, root_device: int, info_fd: int | None, target: TrashTarget) -> DeletionResult:
        if Path(target.name).name != target.name or target.name in ("", ".", ".."):
            return DeletionResult(target.name, "skipped", "Invalid Trash item identity.")
        try:
            current = os.stat(target.name, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            return DeletionResult(target.name, "skipped", "Item is no longer in Trash.")
        except OSError as error:
            return DeletionResult(target.name, "failed", f"Could not revalidate item: {error}.")
        if (not stat.S_ISREG(current.st_mode) or current.st_dev != root_device
                or current.st_dev != target.device or current.st_ino != target.inode or current.st_size != target.size_bytes
                or (target.modified_ns is not None and current.st_mtime_ns != target.modified_ns)
                or (target.changed_ns is not None and current.st_ctime_ns != target.changed_ns)):
            return DeletionResult(target.name, "skipped", "Item changed, is not a regular local Trash file, or is no longer eligible.")
        try:
            os.unlink(target.name, dir_fd=root_fd)
        except OSError as error:
            return DeletionResult(target.name, "failed", f"Could not permanently delete item: {error}.")
        if info_fd is None:
            return DeletionResult(target.name, "deleted", "Permanently deleted; Trash metadata directory was unavailable.")
        try:
            os.unlink(target.name + ".trashinfo", dir_fd=info_fd)
        except FileNotFoundError:
            return DeletionResult(target.name, "deleted", "Permanently deleted; its Trash metadata was already missing.")
        except OSError:
            return DeletionResult(target.name, "deleted", "Permanently deleted; its Trash metadata could not be removed.")
        return DeletionResult(target.name, "deleted", "Permanently deleted.")

    def _scan_location(self, name: str, kind: str, path: Path, description: str, cancelled: threading.Event | None) -> DirectoryScan:
        try:
            root = self._lstat(path)
        except FileNotFoundError:
            return DirectoryScan(name, kind, path, None, "unavailable", description + " This folder does not exist.")
        except PermissionError:
            return DirectoryScan(name, kind, path, None, "permission_denied", description + " Permission was denied.")
        except OSError as error:
            return DirectoryScan(name, kind, path, None, "unavailable", description + f" Could not read it: {error}.")
        if not stat.S_ISDIR(root.st_mode):
            return DirectoryScan(name, kind, path, None, "unavailable", description + " This is not a folder.")
        total, seen, errors, stopped = 0, 0, 0, False
        stack = [path]
        while stack:
            if cancelled and cancelled.is_set():
                stopped = True; break
            current = stack.pop()
            try:
                with self._scandir(current) as entries:
                    for entry in entries:
                        if cancelled and cancelled.is_set():
                            stopped = True; break
                        seen += 1
                        if seen > self._max_entries:
                            stopped = True; break
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except (OSError, PermissionError):
                            errors += 1; continue
                        if stat.S_ISREG(info.st_mode):
                            total += info.st_size
                        elif stat.S_ISDIR(info.st_mode):
                            if info.st_dev == root.st_dev:
                                stack.append(Path(entry.path))
                            else:
                                errors += 1
            except PermissionError:
                errors += 1
            except OSError:
                errors += 1
            if stopped:
                break
        if stopped:
            return DirectoryScan(name, kind, path, total, "partial", description + " Scan was stopped before completion.", seen)
        if errors:
            return DirectoryScan(name, kind, path, total, "partial", description + " Some items could not be read or were skipped.", seen)
        return DirectoryScan(name, kind, path, total, "ready", description, seen)
