"""Backups of the user's own folders to another drive, kept as dated versions (GTK-free).

Every backup is a full, browsable copy of the chosen folders at that moment; a file that did not change since the
version before takes no extra room (it is the same data, linked). Nothing needs a password: only the user's own
files are read, and only the backup folder is written. The copying is done by rsync.

Layout on the chosen place:  <place>/Linux Backups/<user>@<computer>/<2026-11-18 21.30.00>/<folder>/…
A version is made in "in-progress" and only gets its date when it is finished, so a backup that was stopped is
never taken for a whole one, and the next one carries on from what was already copied.
"""
from __future__ import annotations

from px_center.private_files import open_private, private_folder, write_private

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import fcntl
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
from typing import Callable

from px_center.network_usage import state_directory
from px_center.settings import config_directory
from px_center.storage_cleanup import format_bytes, mount_of, parse_mounts

ROOT_NAME = "Linux Backups"
IN_PROGRESS = "in-progress"
MARKER = ".backup-info.json"
STAMP = "%Y-%m-%d %H.%M.%S"
STAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}\.\d{2}\.\d{2}")
RESTORE_FOLDER = "Restored from backup"
LOOSE = ""                     # stands for "the files directly in the home folder" where a folder is named
LOOSE_TITLE = "Files directly in the home folder"
KEEP_CHOICES = (3, 5, 10, 20, 50)
AUTO_CHOICES = (("off", "Off"), ("daily", "Every day"), ("weekly", "Every week"))
AUTO_DAYS = {"daily": 1, "weekly": 7}
REMIND_CHOICES = ((0, "Never"), (1, "After 1 day"), (3, "After 3 days"), (7, "After 1 week"), (14, "After 2 weeks"), (30, "After 1 month"))
LOCK = ".lock"
STANDARD_FOLDERS = ("Desktop", "Documents", "Pictures", "Music", "Videos")   # chosen the first time; Downloads is left to the user
# Filesystems that keep Linux file names, links and permissions, and can share unchanged files between versions.
LINUX_FILESYSTEMS = {"ext4", "ext3", "ext2", "btrfs", "xfs", "f2fs", "bcachefs", "zfs"}
FILESYSTEM_NAMES = {"vfat": "FAT", "exfat": "exFAT", "ntfs": "NTFS", "ntfs3": "NTFS", "fuseblk": "NTFS or exFAT", "nfs": "a network share", "nfs4": "a network share",
                    "cifs": "a Windows network share", "smb3": "a Windows network share", "fuse.sshfs": "a remote folder", "fuse.gvfsd-fuse": "a network location",
                    "tmpfs": "temporary memory (emptied at shutdown)", "iso9660": "a read-only disc"}
SPACE_MARGIN = 200_000_000     # room left over on the backup drive beyond what the copy needs
MAX_ERRORS = 200               # unreadable files remembered by name

Progress = Callable[[int, int], None]    # bytes copied so far, percent


# ---- settings ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class BackupConfig:
    sources: tuple[str, ...] = ()        # folders inside the home folder, as paths from it ("Documents", "Projects/site")
    destination: str = ""                # the folder chosen to keep backups in; empty: none yet
    keep: int = 10                       # versions kept; older ones are removed after a finished backup
    chosen: bool = False                 # False until the user (or the first run) settled the list of folders
    loose: bool = True                   # also the files that lie directly in the home folder, not inside any folder
    auto: str = "off"                    # "off", "daily" or "weekly": back up by itself when one is due and the drive is connected
    remind_days: int = 7                 # say so when the last backup is older than this; 0: never


def config_path(environ: dict[str, str] | None = None) -> Path:
    return config_directory(environ) / "backup.json"


def load_config(path: Path | None = None, home: Path | None = None) -> BackupConfig:
    """The saved choices; the first time, the standard folders that exist."""
    path = path or config_path(); home = home or Path.home()
    try: data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError): data = None
    if not isinstance(data, dict): return BackupConfig(normalize_sources(home, STANDARD_FOLDERS))
    sources = data.get("sources"); keep = data.get("keep")
    return BackupConfig(normalize_sources(home, [item for item in sources if isinstance(item, str)] if isinstance(sources, list) else []),
                        data["destination"] if isinstance(data.get("destination"), str) else "",
                        keep if isinstance(keep, int) and not isinstance(keep, bool) and keep in KEEP_CHOICES else 10, True, data.get("loose") is not False,
                        data.get("auto") if data.get("auto") in AUTO_DAYS else "off",
                        data.get("remind_days") if data.get("remind_days") in [days for days, _label in REMIND_CHOICES] and not isinstance(data.get("remind_days"), bool) else 7)


def save_config(config: BackupConfig, path: Path | None = None) -> None:
    path = path or config_path(); private_folder(path.parent)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"sources": list(config.sources), "loose": config.loose, "destination": config.destination, "keep": config.keep,
                                     "auto": config.auto, "remind_days": config.remind_days}, indent=2), encoding="utf-8")
    os.replace(temporary, path)


# ---- what happened last -----------------------------------------------------------------------

@dataclass(frozen=True)
class Record:
    """Kept on this computer so the page and the reminder know about the last backup while the drive is away."""
    destination: str = ""                 # the place the last finished backup went to
    last_success: datetime | None = None
    auto_at: datetime | None = None       # the last time the automatic backup tried
    auto_ok: bool = True
    auto_message: str = ""


def state_path() -> Path:
    return state_directory() / "backup-state.json"


def load_record(path: Path | None = None) -> Record:
    try: data = json.loads((path or state_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError): return Record()
    if not isinstance(data, dict): return Record()
    def moment(key: str) -> datetime | None:
        try: return datetime.fromisoformat(data[key]) if isinstance(data.get(key), str) else None
        except ValueError: return None
    return Record(data["destination"] if isinstance(data.get("destination"), str) else "", moment("last_success"), moment("auto_at"),
                  data.get("auto_ok") is not False, data["auto_message"] if isinstance(data.get("auto_message"), str) else "")


def save_record(record: Record, path: Path | None = None) -> None:
    """Never stops a backup: a record that cannot be written only means the reminder knows less."""
    path = path or state_path()
    try:
        private_folder(path.parent); temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({"destination": record.destination, "last_success": record.last_success.isoformat() if record.last_success else None,
                                         "auto_at": record.auto_at.isoformat() if record.auto_at else None, "auto_ok": record.auto_ok, "auto_message": record.auto_message}, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    except OSError: pass


def note_success(destination: str, when: datetime, path: Path | None = None) -> None:
    record = load_record(path)
    if record.destination != destination or record.last_success is None or when > record.last_success:
        save_record(Record(destination, when, record.auto_at, record.auto_ok, record.auto_message), path)


def last_success(config: BackupConfig, record: Record) -> datetime | None:
    """The last finished backup to the place chosen now; a backup to an earlier place does not count."""
    return record.last_success if config.destination and record.destination == config.destination else None


def due(config: BackupConfig, record: Record, now: datetime) -> bool:
    """Is it time for an automatic backup?"""
    if config.auto not in AUTO_DAYS or not config.destination: return False
    last = last_success(config, record)
    return last is None or now - last >= timedelta(days=AUTO_DAYS[config.auto]) - timedelta(hours=1)


def reminder(config: BackupConfig, record: Record, now: datetime) -> tuple[str, str] | None:
    """(title, detail) when the last backup is older than the person asked to be told about; None otherwise.
    Nobody is reminded before they chose where backups go: that would nag people who do not use this page."""
    if config.remind_days <= 0 or not config.destination: return None
    last = last_success(config, record)
    if last is None: return ("No backup has been made yet", "A place for backups is chosen, but nothing has been copied there. Open Backup and choose Back Up Now.")
    days = (now - last).days
    if days < config.remind_days: return None
    why = f" The automatic backup said: {record.auto_message}" if config.auto in AUTO_DAYS and record.auto_message and not record.auto_ok else ""
    return (f"Last backup was {days} {'day' if days == 1 else 'days'} ago", "Connect the backup drive and choose Back Up Now on the Backup page." + why)


@contextmanager
def locked(root: Path):
    """Yields True while this process alone may change the backup folder (the app and the automatic backup never
    work in it at the same time); False when another one is at work."""
    try: handle = open(root / LOCK, "w")
    except OSError: yield False; return
    try:
        try: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: yield False; return
        yield True
    finally: handle.close()


BUSY = "Another backup to this folder is running right now. Wait for it to finish, then try again."


# ---- what to back up --------------------------------------------------------------------------

def valid_source(home: Path, relative: str) -> bool:
    """A real folder inside the home folder, named by its path from it; never a shortcut (symlink) and never hidden at the top."""
    if not relative or relative.startswith(("/", ".")) or "\n" in relative: return False
    parts = Path(relative).parts
    if any(part in ("..", ".") for part in parts): return False
    path = home / relative
    try: return path.is_dir() and not path.is_symlink() and not any((home / Path(*parts[:index])).is_symlink() for index in range(1, len(parts)))
    except OSError: return False


def normalize_sources(home: Path, sources: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Valid folders only, each once, and none that lies inside another chosen folder."""
    clean = sorted({str(Path(item)) for item in sources if valid_source(home, item)}, key=lambda item: (len(Path(item).parts), item.lower()))
    kept: list[str] = []
    for item in clean:
        if not any(Path(item).is_relative_to(Path(other)) for other in kept): kept.append(item)
    return tuple(sorted(kept, key=str.lower))


def relative_to_home(home: Path, folder: Path) -> str | None:
    """A chosen folder as its path from the home folder; None when it is not inside it (or is the home folder itself)."""
    try: relative = str(Path(os.path.abspath(folder)).relative_to(Path(os.path.abspath(home))))
    except ValueError: return None
    return relative if relative != "." and valid_source(home, relative) else None


def home_folders(home: Path | None = None) -> tuple[str, ...]:
    """The folders people see in their home folder, standard ones first."""
    home = home or Path.home()
    try: names = [entry.name for entry in os.scandir(home) if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)]
    except OSError: names = []
    standard = [name for name in (*STANDARD_FOLDERS, "Downloads") if name in names]
    return tuple(standard + sorted((name for name in names if name not in standard and name != RESTORE_FOLDER), key=str.lower))


def home_files(home: Path | None = None) -> tuple[str, ...]:
    """The files that lie directly in the home folder (not inside any folder), hidden ones left out."""
    home = home or Path.home()
    try: return tuple(sorted((entry.name for entry in os.scandir(home) if not entry.name.startswith(".") and "\n" not in entry.name and not entry.is_dir(follow_symlinks=False)), key=str.lower))
    except OSError: return ()


# ---- where to keep it -------------------------------------------------------------------------

@dataclass(frozen=True)
class Destination:
    path: Path
    ok: bool
    problem: str = ""              # why it cannot be used; empty when ok
    filesystem: str = ""
    free: int | None = None
    same_drive: bool | None = None   # True: on the drive the home folder is on; None: could not tell

    @property
    def advice(self) -> str:
        """What a usable place protects against."""
        if not self.ok: return self.problem
        if self.same_drive: return ("This folder is on the same drive as your files. A backup here brings back a file you deleted or changed by mistake, "
                                    "but it is lost together with your files if the drive fails. An external drive is safer.")
        if self.same_drive is False: return "This is a different drive from the one your files are on, so the backup survives if that drive fails."
        return ""


def _mounts_text() -> str:
    try: return Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace")
    except OSError: return ""


def disk_of(device: str, sys_root: Path = Path("/sys")) -> str | None:
    """The whole drive a partition (or an unlocked encrypted volume on it) belongs to: "/dev/nvme0n1p6" -> "nvme0n1"."""
    if not device.startswith("/dev/"): return None
    try: name = Path(os.path.realpath(device)).name
    except OSError: return None
    seen: set[str] = set()
    while name and name not in seen:
        seen.add(name)
        block = sys_root / "class" / "block" / name
        try: slaves = sorted(entry.name for entry in (block / "slaves").iterdir())
        except OSError: slaves = []
        if slaves: name = slaves[0]; continue     # an encrypted or logical volume: go down to what it sits on
        try: real = Path(os.path.realpath(block))
        except OSError: return None
        if not real.exists(): return None
        return real.parent.name if (real / "partition").exists() else name
    return None


def inside(path: Path, other: Path) -> bool:
    return path == other or other in path.parents


def check_destination(folder: str | Path, home: Path, sources: tuple[str, ...], mounts_text: str | None = None, sys_root: Path = Path("/sys")) -> Destination:
    """Can backups be kept in this folder, and what kind of protection does it give?"""
    path = Path(os.path.abspath(folder))
    if not path.is_dir(): return Destination(path, False, "This folder is not there right now. If it is on an external drive, connect the drive.")
    if not os.access(path, os.W_OK | os.X_OK): return Destination(path, False, "You are not allowed to save files in this folder. Choose a folder you own.")
    real = Path(os.path.realpath(path)); real_home = Path(os.path.realpath(home))
    for source in sources:
        folder_path = Path(os.path.realpath(home / source))
        if inside(real, folder_path): return Destination(path, False, f"This folder is inside “{source}”, which is being backed up. Choose a folder outside the folders you back up.")
        if inside(folder_path, real): return Destination(path, False, f"“{source}” is inside this folder. Choose a folder that does not contain what you back up.")
    mounts = parse_mounts(_mounts_text() if mounts_text is None else mounts_text)
    mount = mount_of(real, mounts)
    filesystem = mount[1] if mount else ""
    if filesystem not in LINUX_FILESYSTEMS:
        known = FILESYSTEM_NAMES.get(filesystem)
        what = f"This place is {known}" if known and not known[0].isupper() else f"This drive is formatted as {known or filesystem or 'an unknown kind'}"
        return Destination(path, False, f"{what}, which cannot keep Linux file names, links and several versions of a backup. "
                                        "Choose a folder on a drive formatted for Linux (ext4 or Btrfs).", filesystem)
    try: free = shutil.disk_usage(path).free
    except OSError: free = None
    home_mount = mount_of(real_home, mounts)
    here, there = disk_of(mount[2], sys_root), disk_of(home_mount[2], sys_root) if home_mount else None
    return Destination(path, True, "", filesystem, free, (here == there) if here and there else None)


def machine_name() -> str:
    return re.sub(r"[^\w.@-]+", "-", f"{getpass.getuser()}@{socket.gethostname()}").strip("-") or "computer"


def backup_root(destination: str | Path, machine: str | None = None) -> Path:
    return Path(destination) / ROOT_NAME / (machine or machine_name())


# ---- versions ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Version:
    path: Path
    created: datetime
    sources: tuple[str, ...] = ()
    files: int = 0                  # files in this version
    size: int = 0                   # their total size
    copied: int = 0                 # bytes this version really added (new and changed files)
    errors: tuple[tuple[str, str], ...] = ()    # (file, why it could not be copied)
    error_count: int = 0
    loose_files: int = 0            # files that lay directly in the home folder

    @property
    def restorable(self) -> tuple[str, ...]:
        """What can be brought back from this version: its folders, and LOOSE for the files that were not in any folder."""
        return self.sources + ((LOOSE,) if self.loose_files else ())

    @property
    def complete(self) -> bool:
        return self.error_count == 0


def _is_version_folder(path: Path) -> bool:
    try: return bool(STAMP_RE.fullmatch(path.name)) and not path.is_symlink() and path.is_dir() and (path / MARKER).is_file()
    except OSError: return False


def _inside(folder: Path, name: str) -> bool:
    """True for a plain relative folder name that stays inside ``folder`` ("Documents", "Projects/site"); never an
    absolute path, "..", or a link that leads out. A version's own note names its folders, and the note could have been
    changed on the drive, so a name is used only after this."""
    relative = Path(name)
    if not name or relative.is_absolute() or any(part in ("", ".", "..") for part in relative.parts): return False
    try: return (folder / relative).resolve().is_relative_to(folder.resolve())
    except (OSError, ValueError): return False


def read_version(path: Path) -> Version | None:
    if not _is_version_folder(path): return None
    try: created = datetime.strptime(path.name, STAMP)
    except ValueError: return None
    try: info = json.loads((path / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError): info = {}
    if not isinstance(info, dict): info = {}
    def number(key: str) -> int:
        value = info.get(key); return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
    sources = tuple(item for item in info.get("sources", []) if isinstance(item, str) and _inside(path, item)) if isinstance(info.get("sources"), list) else ()
    errors = tuple((str(item[0]), str(item[1])) for item in info.get("errors", []) if isinstance(item, list) and len(item) == 2) if isinstance(info.get("errors"), list) else ()
    present = tuple(source for source in sources if (path / source).is_dir()) if sources else tuple(sorted(entry.name for entry in path.iterdir() if entry.is_dir()))
    return Version(path, created, present, number("files"), number("size"), number("copied"), errors, max(number("error_count"), len(errors)), number("loose_files"))


def list_versions(root: Path) -> tuple[Version, ...]:
    """Finished versions, newest first."""
    try: entries = list(root.iterdir())
    except OSError: return ()
    versions = [version for version in (read_version(entry) for entry in entries) if version is not None]
    return tuple(sorted(versions, key=lambda version: version.created, reverse=True))


def _remove_tree(path: Path) -> None:
    """Removes a folder made by this module even when a copied folder was read-only."""
    def unlock(function, target, _error):
        os.chmod(os.path.dirname(target), stat.S_IRWXU)
        if os.path.isdir(target) and not os.path.islink(target): os.chmod(target, stat.S_IRWXU)
        function(target)
    shutil.rmtree(path, onexc=unlock)


def _delete(root: Path, version: Version) -> None:
    if version.path.parent != root or not _is_version_folder(version.path): raise ValueError("That is not a backup version.")
    _remove_tree(version.path)


def delete_version(root: Path, version: Version) -> None:
    """Removes one version. Only a dated folder made by a backup, directly inside this computer's backup folder, is ever removed."""
    if version.path.parent != root or not _is_version_folder(version.path): raise ValueError("That is not a backup version.")
    with locked(root) as free:
        if not free: raise ValueError(BUSY)
        _delete(root, version)


def prune(root: Path, keep: int) -> tuple[Version, ...]:
    """Removes the oldest versions beyond `keep`; returns the ones removed."""
    removed = []
    for version in list_versions(root)[max(1, keep):]:   # called while the folder is already locked by the backup that just finished
        _delete(root, version); removed.append(version)
    return tuple(removed)


# ---- rsync ------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Stats:
    files: int = 0            # regular files in the chosen folders
    copied_files: int = 0     # new or changed since the version before
    size: int = 0             # total size of the chosen folders
    copied: int = 0           # size of the new or changed files


def _number(text: str) -> int:
    digits = re.sub(r"\D", "", text)
    return int(digits) if digits else 0


def parse_stats(text: str) -> Stats | None:
    """The summary rsync prints at the end (also on a trial run, where nothing is copied)."""
    found: dict[str, int] = {}
    for line in text.splitlines():
        if line.startswith("Number of files:"):
            regular = re.search(r"reg: ([\d,.]+)", line); found["files"] = _number(regular.group(1)) if regular else 0
        elif line.startswith("Number of regular files transferred:"): found["copied_files"] = _number(line.split(":", 1)[1])
        elif line.startswith("Total file size:"): found["size"] = _number(line.split(":", 1)[1].split("bytes")[0])
        elif line.startswith("Total transferred file size:"): found["copied"] = _number(line.split(":", 1)[1].split("bytes")[0])
    return Stats(**found) if {"size", "copied"} <= set(found) else None


PROGRESS_LINE = re.compile(r"^\s*([\d,.]+)B?\s+(\d{1,3})%")   # "32768B   1%  …" (plain numbers) or "32,768  1%  …"


def parse_progress(line: str) -> tuple[int, int] | None:
    """(bytes copied so far, percent of the whole) from one of rsync's progress lines."""
    match = PROGRESS_LINE.match(line)
    return (_number(match.group(1)), min(100, int(match.group(2)))) if match else None


REASONS = {"Permission denied": "you are not allowed to read it", "No such file or directory": "it disappeared while the backup ran",
           "Input/output error": "the drive could not read it (the drive may be failing)", "File name too long": "its name is too long for the backup drive",
           "Operation not permitted": "the system did not allow reading it"}
ERROR_LINE = re.compile(r'^rsync: \[(\w+)\] .*?"(.+)"(?: failed)?: (.+?) \(\d+\)\s*$')


def parse_errors(text: str) -> tuple[list[tuple[str, str]], bool]:
    """(files that could not be copied, each with the reason in plain words; whether every problem was only an unreadable
    file on the source side). A problem writing to the backup drive is never "only an unreadable file"."""
    errors: list[tuple[str, str]] = []; only_reading = True
    for line in text.splitlines():
        if not line.startswith("rsync: "): continue
        match = ERROR_LINE.match(line)
        if match is None or match.group(1) != "sender": only_reading = False; continue
        errors.append((match.group(2), REASONS.get(match.group(3), match.group(3))))
    return errors, only_reading


COMMON = ("rsync", "--archive", "--no-owner", "--no-group", "--no-devices", "--no-specials", "--no-inc-recursive", "--no-human-readable", "--info=progress2", "--stats")


def backup_command(sources: tuple[str, ...], target: Path, previous: Path | None, trial: bool = False, files: tuple[str, ...] = ()) -> list[str]:
    """Run from the home folder. "./Documents/" copies the folder under its own path from home; `files` are the
    files directly in the home folder, each named on its own."""
    command = [*COMMON, "--relative", "--delete", "--delete-excluded", "--exclude=.Trash-*/"]
    if trial: command.append("--dry-run")
    if previous is not None: command.append(f"--link-dest={previous}")
    return [*command, "--", *(f"./{source}/" for source in sources), *(f"./{name}" for name in files), f"{target}/"]


def restore_command(version: Path, source: str, target: Path, trial: bool = False) -> list[str]:
    """One folder of a version, or (LOOSE) only the files that lie directly in it."""
    only_files = ["--exclude=/*/", f"--exclude=/{MARKER}"] if source == LOOSE else []
    return [*COMMON, *only_files, *(["--dry-run"] if trial else []), "--", f"{version / source}/", f"{target}/"]


class Job:
    """One rsync run that can be watched and stopped."""

    def __init__(self) -> None:
        self._process: subprocess.Popen | None = None; self._lock = threading.Lock(); self.cancelled = False

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            if self._process is not None and self._process.poll() is None: self._process.terminate()

    def run(self, command: list[str], cwd: Path, progress: Progress | None = None) -> tuple[int, str, str]:
        """(exit code, the closing summary, the error text). Progress lines are handed over as they come."""
        with self._lock:
            if self.cancelled: return 20, "", ""
            self._process = process = subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, "LC_ALL": "C"})
        errors: list[bytes] = []
        def read_errors() -> None:
            for line in process.stderr:
                if len(errors) < 5000: errors.append(line)
        reader = threading.Thread(target=read_errors, daemon=True); reader.start()
        tail: list[str] = []; pending = b""
        while True:
            chunk = process.stdout.read1(65536)
            if not chunk: break
            pending += chunk
            *lines, pending = re.split(rb"[\r\n]", pending)
            for raw in lines:
                line = raw.decode("utf-8", "replace")
                step = parse_progress(line)
                if step is not None:
                    if progress is not None: progress(*step)
                elif line.strip(): tail.append(line); del tail[:-60]
        if pending.strip(): tail.append(pending.decode("utf-8", "replace"))
        code = process.wait(); reader.join(timeout=5)
        process.stdout.close(); process.stderr.close()
        return code, "\n".join(tail), b"".join(errors).decode("utf-8", "replace")


# ---- a backup ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Plan:
    """What a backup would do, worked out without copying anything."""
    ok: bool
    problem: str = ""
    stats: Stats = field(default_factory=Stats)
    free: int | None = None
    first: bool = False             # no earlier version: everything is copied

    @property
    def summary(self) -> str:
        if not self.ok: return self.problem
        s = self.stats
        if self.first: return f"The first backup copies everything: {s.files:,} files, {format_bytes(s.size)}."
        if s.copied_files == 0: return f"Nothing changed since the last backup ({s.files:,} files, {format_bytes(s.size)}). A new version takes almost no room."
        return f"{s.copied_files:,} new or changed files will be copied ({format_bytes(s.copied)}). The other {max(0, s.files - s.copied_files):,} files are already in the backup and take no extra room."


@dataclass(frozen=True)
class Outcome:
    ok: bool
    message: str
    version: Version | None = None
    cancelled: bool = False
    removed: int = 0                # old versions removed afterwards


def failure_text(code: int, errors: str) -> str:
    """Why rsync stopped, in plain words."""
    lowered = errors.lower()
    if "no space left" in lowered: return "The backup drive is full."
    if "read-only file system" in lowered: return "The backup drive cannot be written to (it is read-only)."
    if "input/output error" in lowered and "[receiver]" in lowered: return "The backup drive stopped responding. Check that it is still connected."
    last = next((line for line in reversed(errors.splitlines()) if line.startswith("rsync")), "")
    return f"The copy stopped before it finished (code {code}). {last}".strip()


def _prepare(home: Path, config: BackupConfig) -> tuple[Destination, tuple[str, ...], tuple[str, ...]]:
    """(the place and whether it can be used, the folders, the files directly in the home folder)."""
    sources = normalize_sources(home, config.sources); files = home_files(home) if config.loose else ()
    if not sources and not files: return Destination(Path(config.destination or "/"), False, "Choose at least one folder to back up."), sources, files
    if not config.destination: return Destination(Path("/"), False, "Choose where to keep the backups first."), sources, files
    if shutil.which("rsync") is None: return Destination(Path(config.destination), False, "The copying tool (rsync) is not installed on this computer."), sources, files
    return check_destination(config.destination, home, sources), sources, files


def plan_backup(config: BackupConfig, home: Path | None = None, job: Job | None = None, machine: str | None = None) -> Plan:
    """A trial run: how much would be copied, and is there room for it?"""
    home = home or Path.home(); job = job or Job()
    place, sources, files = _prepare(home, config)
    if not place.ok: return Plan(False, place.problem)
    root = backup_root(place.path, machine); versions = list_versions(root)
    previous = versions[0].path if versions else None
    code, summary, errors = job.run(backup_command(sources, root / IN_PROGRESS, previous, trial=True, files=files), home)
    if job.cancelled: return Plan(False, "Stopped.")
    stats = parse_stats(summary)
    if stats is None or code not in (0, 23, 24): return Plan(False, failure_text(code, errors))
    need = stats.copied + SPACE_MARGIN
    if place.free is not None and place.free < need:
        return Plan(False, f"There is not enough room on the backup drive: {format_bytes(stats.copied)} would be copied, and {format_bytes(place.free)} is free. "
                           "Remove old versions, choose fewer folders, or use a larger drive.", stats, place.free, previous is None)
    return Plan(True, "", stats, place.free, previous is None)


def run_backup(config: BackupConfig, home: Path | None = None, job: Job | None = None, progress: Progress | None = None, machine: str | None = None,
               now: Callable[[], datetime] = datetime.now) -> Outcome:
    """Makes a new version. A stopped or failed run leaves what it copied in "in-progress" for the next one."""
    home = home or Path.home(); job = job or Job()
    place, sources, files = _prepare(home, config)
    if not place.ok: return Outcome(False, place.problem)
    root = backup_root(place.path, machine)
    try: root.mkdir(parents=True, exist_ok=True)
    except OSError as error: return Outcome(False, f"The backup folder could not be prepared: {error.strerror or error}.")
    with locked(root) as free:
        if not free: return Outcome(False, BUSY)
        outcome = _run_backup(config, home, job, progress, machine, now, root, sources, files)
    if outcome.ok and outcome.version is not None: note_success(config.destination, outcome.version.created)
    return outcome


def _run_backup(config: BackupConfig, home: Path, job: Job, progress: Progress | None, machine: str | None, now: Callable[[], datetime], root: Path,
                sources: tuple[str, ...], files: tuple[str, ...]) -> Outcome:
    working = root / IN_PROGRESS
    try:
        # A link here could lead the cleanup below into another folder and delete what is there: refused, never followed.
        if root.is_symlink() or working.is_symlink(): return Outcome(False, "The backup folder on the drive is a link to somewhere else, so nothing was copied or deleted. Remove that link and try again.")
        working.mkdir(parents=True, exist_ok=True)
        wanted = {Path(source).parts[0] for source in sources} | set(files)
        for entry in list(working.iterdir()):     # left by a stopped run for folders no longer chosen
            if entry.name not in wanted:
                _remove_tree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()
    except OSError as error:
        return Outcome(False, f"The backup folder could not be prepared: {error.strerror or error}.")
    versions = list_versions(root)
    code, summary, errors = job.run(backup_command(sources, working, versions[0].path if versions else None, files=files), home, progress)
    if job.cancelled: return Outcome(False, "The backup was stopped. What was already copied is kept, so the next backup carries on from there.", cancelled=True)
    unreadable, only_reading = parse_errors(errors)
    stats = parse_stats(summary)
    if stats is None or code not in (0, 23, 24) or (code == 23 and not (only_reading and unreadable)):
        return Outcome(False, failure_text(code, errors) + " What was already copied is kept for the next backup.")
    if code == 24 and not unreadable:   # files deleted while the backup ran are simply not in it: nothing is missing
        unreadable = []
    moment = now().replace(microsecond=0)
    final = root / moment.strftime(STAMP)
    while final.exists(): moment += timedelta(seconds=1); final = root / moment.strftime(STAMP)   # two backups in one second
    info = {"created": moment.isoformat(), "computer": machine or machine_name(), "sources": list(sources), "files": stats.files, "size": stats.size,
            "copied": stats.copied, "loose_files": sum(1 for name in files if (working / name).exists() or (working / name).is_symlink()), "errors": [list(item) for item in unreadable[:MAX_ERRORS]], "error_count": len(unreadable)}
    try:
        (working / MARKER).write_text(json.dumps(info, indent=2), encoding="utf-8")
        os.rename(working, final)
    except OSError as error:
        return Outcome(False, f"The copy finished, but the version could not be closed: {error.strerror or error}. Run the backup again.")
    version = read_version(final)
    removed = len(prune(root, config.keep))
    if unreadable:
        return Outcome(True, f"The backup finished, but {len(unreadable):,} {'file' if len(unreadable) == 1 else 'files'} could not be copied. They are listed with this version.", version, removed=removed)
    return Outcome(True, f"The backup finished: {stats.files:,} files, {format_bytes(stats.size)}. {format_bytes(stats.copied)} was new or changed.", version, removed=removed)


# ---- bringing files back ----------------------------------------------------------------------

def restore_target(home: Path, version: Version, source: str) -> Path:
    """Where a restored copy goes: a new folder, so nothing that exists is ever overwritten."""
    return home / RESTORE_FOLDER / version.path.name / source if source != LOOSE else home / RESTORE_FOLDER / version.path.name


def free_target(target: Path) -> Path:
    """``target`` if nothing is there yet, else "<name> (2)", "(3)"…: a restore never writes into an existing folder."""
    if not target.exists() and not target.is_symlink(): return target
    for number in range(2, 1000):
        other = target.with_name(f"{target.name} ({number})")
        if not other.exists() and not other.is_symlink(): return other
    raise OSError("no free name for the restored copy")


def plan_restore(version: Version, source: str, home: Path | None = None, job: Job | None = None) -> Plan:
    home = home or Path.home(); job = job or Job()
    if source not in version.restorable or not (version.path / source).is_dir(): return Plan(False, "That folder is not in this version.")
    if shutil.which("rsync") is None: return Plan(False, "The copying tool (rsync) is not installed on this computer.")
    target = restore_target(home, version, source)
    empty = None if target.is_dir() else tempfile.mkdtemp(prefix="restore-trial-")   # a trial run needs a folder to compare with
    try: code, summary, errors = job.run(restore_command(version.path, source, target if empty is None else Path(empty), trial=True), home)
    finally:
        if empty is not None: shutil.rmtree(empty, ignore_errors=True)
    if job.cancelled: return Plan(False, "Stopped.")
    stats = parse_stats(summary)
    if stats is None or code != 0: return Plan(False, failure_text(code, errors))
    try: free = shutil.disk_usage(home).free
    except OSError: free = None
    if free is not None and free < stats.copied + SPACE_MARGIN:
        return Plan(False, f"There is not enough room in your home folder: the copy needs {format_bytes(stats.copied)}, and {format_bytes(free)} is free.", stats, free)
    return Plan(True, "", stats, free)


def run_restore(version: Version, source: str, home: Path | None = None, job: Job | None = None, progress: Progress | None = None) -> Outcome:
    """Copies one folder of a version to "Restored from backup/<date>/<folder>" in the home folder; a new folder each
    time ("<folder> (2)" when that one is there already), so nothing that exists is ever overwritten."""
    home = home or Path.home(); job = job or Job()
    if source not in version.restorable or not (version.path / source).is_dir(): return Outcome(False, "That folder is not in this version.")
    try:
        target = free_target(restore_target(home, version, source))
        if not target.resolve().is_relative_to((home / RESTORE_FOLDER).resolve()): return Outcome(False, "That folder is not in this version.")
        target.mkdir(parents=True, exist_ok=False)
    except OSError as error: return Outcome(False, f"The folder for the restored copy could not be made: {error.strerror or error}.")
    code, summary, errors = job.run(restore_command(version.path, source, target), home, progress)
    if job.cancelled: return Outcome(False, f"Stopped. What was already copied is in {target}.", cancelled=True)
    stats = parse_stats(summary)
    if stats is None or code != 0: return Outcome(False, failure_text(code, errors))
    return Outcome(True, f"{stats.files:,} files were copied to {target}. Your current files were not touched.")


def age_text(created: datetime, now: datetime | None = None) -> str:
    """"today at 21:30", "yesterday", "9 days ago"."""
    now = now or datetime.now(); days = (now.date() - created.date()).days
    if days <= 0: return f"today at {created:%H:%M}"
    if days == 1: return f"yesterday at {created:%H:%M}"
    return f"{days} days ago"
