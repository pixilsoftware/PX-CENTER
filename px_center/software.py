"""Bounded, read-only discovery of local RPM, Flatpak, and desktop metadata."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
import os
import subprocess
import threading

import gi
gi.require_version("GLib", "2.0")
from gi.repository import GLib


@dataclass(frozen=True)
class SoftwareItem:
    kind: str
    identifier: str
    name: str
    version: str | None
    architecture: str | None
    summary: str | None
    source: str
    size_bytes: int | None
    installed_at: datetime | None
    vendor: str | None
    scope: str | None
    icon_name: str


@dataclass(frozen=True)
class SoftwareSource:
    name: str
    state: str
    message: str
    items: tuple[SoftwareItem, ...] = ()


@dataclass(frozen=True)
class SoftwareScan:
    checked_at: datetime
    sources: tuple[SoftwareSource, ...]

    @property
    def items(self) -> tuple[SoftwareItem, ...]: return tuple(item for source in self.sources for item in source.items)


Runner = callable


def sanitize(value: object, limit: int = 4000) -> str:
    text = value if isinstance(value, str) else str(value)
    safe = "".join(char if char in "\n\t" or ord(char) >= 32 else "�" for char in text)
    return safe[:limit] + ("…" if len(safe) > limit else "")


def format_size(value: int | None) -> str:
    if value is None: return "Unavailable"
    units = ("B", "KB", "MB", "GB", "TB"); amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]: return f"{amount:.1f} {unit}"
        amount /= 1024
    return "Unavailable"


def sort_items(items: tuple[SoftwareItem, ...], by: str = "name") -> list[SoftwareItem]:
    if by == "size": return sorted(items, key=lambda item: (item.size_bytes is None, -(item.size_bytes or 0), item.name.casefold()))
    if by == "date": return sorted(items, key=lambda item: (item.installed_at is None, -(item.installed_at.timestamp() if item.installed_at else 0), item.name.casefold()))
    return sorted(items, key=lambda item: (item.name.casefold(), item.identifier.casefold()))


def filter_items(items: tuple[SoftwareItem, ...], query: str, kinds: tuple[str, ...]) -> list[SoftwareItem]:
    needle = query.casefold()
    return [item for item in items if item.kind in kinds and (not needle or needle in item.name.casefold() or needle in item.identifier.casefold() or needle in (item.summary or "").casefold())]


class SoftwareCollector:
    _RPM_FORMAT = "%{NAME}\x1f%{EPOCHNUM}\x1f%{VERSION}\x1f%{RELEASE}\x1f%{ARCH}\x1f%{SIZE}\x1f%{INSTALLTIME}\x1f%{VENDOR}\x1f%{SUMMARY}\x1e"
    def __init__(self, runner=None, data_home: Path | None = None, data_dirs: tuple[Path, ...] | None = None) -> None:
        self._runner = runner or self._run
        home = Path.home(); self.data_home = data_home or Path(os.environ.get("XDG_DATA_HOME", home / ".local/share"))
        self.data_dirs = data_dirs if data_dirs is not None else tuple(Path(value) for value in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":") if value)

    @staticmethod
    def _run(args: list[str], cancelled: threading.Event | None) -> subprocess.CompletedProcess[str]:
        if cancelled and cancelled.is_set(): return subprocess.CompletedProcess(args, -15, "", "")
        return subprocess.run(args, text=True, capture_output=True, timeout=20, check=False)

    def _call(self, args: list[str], cancelled: threading.Event | None) -> tuple[str | None, str | None, str]:
        try: result = self._runner(args, cancelled)
        except FileNotFoundError: return None, "The tool that lists this kind of software is not installed.", "unavailable"
        except subprocess.TimeoutExpired: return None, "Reading the list took too long and was stopped. Choose Refresh to try again.", "failed"
        except OSError as error: return None, f"The list could not be read ({error.strerror or error}).", "failed"
        if cancelled and cancelled.is_set(): return None, "The software query was cancelled.", "cancelled"
        if result.returncode != 0:
            text = sanitize(result.stderr or "Local software information is unavailable.", 500)
            return None, text, "permission_error" if "permission" in text.casefold() else "unavailable"
        if len((result.stdout or "").encode("utf-8", errors="replace")) > 25_000_000:
            return None, "The local package response was too large to display safely.", "partial"
        return result.stdout or "", None, "ready"

    def rpm(self, cancelled: threading.Event | None = None) -> SoftwareSource:
        output, error, state = self._call(["rpm", "-qa", "--qf", self._RPM_FORMAT], cancelled)
        if output is None: return SoftwareSource("RPM packages", state, error or "Unavailable")
        items, malformed = [], 0
        for record in output.split("\x1e"):
            if not record: continue
            fields = record.split("\x1f")
            if len(fields) != 9 or not fields[0]: malformed += 1; continue
            name, epoch, version, release, arch, size, installed, vendor, summary = fields
            try: size_value = int(size) if int(size) >= 0 else None
            except ValueError: size_value = None
            try: date = datetime.fromtimestamp(int(installed)) if installed else None
            except (ValueError, OSError): date = None
            shown_version = f"{version}-{release}" if version and release else version or None
            if epoch not in ("", "0", "(none)") and shown_version: shown_version = f"{epoch}:{shown_version}"
            identifier = f"{name}-{shown_version or 'unknown'}.{arch or 'unknown'}"
            items.append(SoftwareItem("rpm_package", identifier, sanitize(name, 500), shown_version, sanitize(arch, 100) or None, sanitize(summary) or None, "RPM", size_value, date, sanitize(vendor, 500) or None, None, "package-x-generic-symbolic"))
        result_state = "partial" if malformed else ("empty" if not items else "ready")
        message = "No system packages were found." if not items else f"{len(items):,} system packages found."
        if malformed: message += f" {malformed} could not be read and {'was' if malformed == 1 else 'were'} skipped."
        return SoftwareSource("RPM packages", result_state, message, tuple(items))

    def flatpak(self, scope: str, cancelled: threading.Event | None = None) -> SoftwareSource:
        flag = "--user" if scope == "User" else "--system"
        columns = "application,name,description,version,branch,arch,origin,installation,size"
        output, error, state = self._call(["flatpak", "list", "--app", flag, f"--columns={columns}"], cancelled)
        if output is None: return SoftwareSource(f"Flatpak applications ({scope.lower()})", state, error or "Unavailable")
        items, malformed = [], 0
        for line in output.splitlines():
            fields = line.split("\t")
            if len(fields) < 9 or not fields[0]: malformed += 1; continue
            app_id, name, description, version, branch, arch, origin, installation, size = fields[:9]
            try: size_value = int(size) if size and int(size) >= 0 else None
            except ValueError: size_value = None
            label = sanitize(name, 500) or sanitize(app_id, 500)
            items.append(SoftwareItem("flatpak_application", sanitize(app_id, 500), label, sanitize(version, 500) or None, sanitize(arch, 100) or None, sanitize(description) or None, "Flatpak", size_value, None, sanitize(origin, 500) or None, sanitize(installation, 200) or scope, "application-x-executable-symbolic"))
        result_state = "partial" if malformed else ("empty" if not items else "ready")
        return SoftwareSource(f"Flatpak applications ({scope.lower()})", result_state, f"{len(items)} Flatpak app{'s' if len(items) != 1 else ''} found." if items else "No Flatpak apps are installed here.", tuple(items))

    def desktop_apps(self, cancelled: threading.Event | None = None) -> SoftwareSource:
        flatpak_roots = (
            (self.data_home / "flatpak" / "exports" / "share" / "applications", self.data_home / "flatpak"),
            (Path("/var/lib/flatpak/exports/share/applications"), Path("/var/lib/flatpak")),
        )
        paths = ((self.data_home / "applications", None),) + flatpak_roots + tuple((directory / "applications", None) for directory in self.data_dirs)
        selected: dict[str, tuple[Path, bool]] = {}
        for root, flatpak_root in paths:
            if cancelled and cancelled.is_set(): return SoftwareSource("Desktop applications", "cancelled", "The software query was cancelled.")
            try: files = sorted(root.iterdir())
            except OSError: continue
            for path in files:
                if not path.name.endswith(".desktop") or path.name in selected:
                    continue
                if path.is_symlink():
                    if flatpak_root is None:
                        continue
                    try: target = path.resolve(strict=True)
                    except OSError:
                        continue
                    if target != flatpak_root and flatpak_root not in target.parents:
                        continue
                    selected[path.name] = (target, True)
                else:
                    selected[path.name] = (path, flatpak_root is not None)
        owned = self.owners([path for path, is_flatpak_export in selected.values() if not is_flatpak_export], cancelled)
        items, malformed = [], 0
        for filename, (path, is_flatpak_export) in selected.items():
            try:
                key_file = GLib.KeyFile(); key_file.load_from_file(str(path), GLib.KeyFileFlags.NONE)
                name, entry_type, exec_line = key_file.get_string("Desktop Entry", "Name"), key_file.get_string("Desktop Entry", "Type"), key_file.get_string("Desktop Entry", "Exec")
                if not name or entry_type != "Application" or not exec_line:
                    malformed += 1; continue
                # Not apps a person opens or removes: hidden helpers and the pages of the Settings app ("About", "Appearance"…).
                def flag(key: str) -> bool:
                    try: return key_file.get_boolean("Desktop Entry", key)
                    except GLib.Error: return False
                try: categories = key_file.get_string("Desktop Entry", "Categories")
                except GLib.Error: categories = ""
                if flag("NoDisplay") or flag("Hidden") or "X-GNOME-Settings-Panel" in categories: continue
                try: comment = key_file.get_string("Desktop Entry", "Comment")
                except GLib.Error: comment = None
                try: icon = key_file.get_string("Desktop Entry", "Icon")
                except GLib.Error: icon = None
                icon = icon if icon and "/" not in icon else "application-x-executable-symbolic"
                source = "Flatpak desktop entry" if is_flatpak_export else "Desktop entry"
                # The launcher itself carries no version; the package that installed it does.
                _package, version, architecture = owned.get(path, (None, None, None))
                items.append(SoftwareItem("desktop_application", filename.removesuffix(".desktop"), sanitize(name, 500), version, architecture, sanitize(comment) if comment else None, source, None, None, None, None, icon))
            except (GLib.Error, OSError): malformed += 1
        state = "partial" if malformed else ("empty" if not items else "ready")
        return SoftwareSource("Desktop applications", state, f"{len(items)} app launcher{'s' if len(items) != 1 else ''} found." if items else "No app launchers were found.", tuple(items))

    def owners(self, paths: list[Path], cancelled: threading.Event | None = None) -> dict[Path, tuple[str, str, str]]:
        """Which package each file came from: {file: (package, version, architecture)}, in one question to the package
        database. A file no package owns (a launcher someone made by hand) is simply not in the answer."""
        if not paths: return {}
        try: result = self._runner(["rpm", "-qf", "--qf", "%{NAME}\x1f%{VERSION}\x1f%{ARCH}\x1e", "--", *[str(path) for path in paths]], cancelled)
        except (OSError, subprocess.SubprocessError): return {}
        if cancelled and cancelled.is_set(): return {}
        # Answers come back in the order asked. An owned file ends with the record mark; an unowned one is a plain
        # line of words ("file … is not owned by any package") in front of the next record, whatever language it is in.
        found: dict[Path, tuple[str, str, str]] = {}; waiting = iter(paths)
        chunks = (result.stdout or "").split("\x1e")
        for position, chunk in enumerate(chunks):
            lines = [line for line in chunk.split("\n") if line.strip()]
            if not lines: continue
            record = lines.pop() if position < len(chunks) - 1 else None   # what follows the last mark is only unowned lines
            for _unowned in lines: next(waiting, None)
            if record is None: continue
            path = next(waiting, None); fields = record.split("\x1f")
            if path is None: break
            if len(fields) == 3 and all(fields): found[path] = (sanitize(fields[0], 200), sanitize(fields[1], 100), sanitize(fields[2], 40))
        return found

    def scan(self, cancelled: threading.Event | None = None) -> SoftwareScan:
        rpm = self.rpm(cancelled)
        if cancelled and cancelled.is_set(): return SoftwareScan(datetime.now(), (rpm,))
        user = self.flatpak("User", cancelled); system = self.flatpak("System", cancelled)
        desktop = self.desktop_apps(cancelled)
        flatpak_icons = {item.identifier: item.icon_name for item in desktop.items if item.source == "Flatpak desktop entry" and item.icon_name != "application-x-executable-symbolic"}
        # A Flatpak app is listed once, as the Flatpak app; its launcher only lends the icon.
        flatpak_ids = {item.identifier for source in (user, system) for item in source.items}
        desktop = replace(desktop, items=tuple(item for item in desktop.items if not (item.source == "Flatpak desktop entry" and item.identifier in flatpak_ids)))
        def with_desktop_icons(source: SoftwareSource) -> SoftwareSource:
            return replace(source, items=tuple(replace(item, icon_name=flatpak_icons.get(item.identifier, item.icon_name)) for item in source.items))
        return SoftwareScan(datetime.now(), (rpm, with_desktop_icons(user), with_desktop_icons(system), desktop))
