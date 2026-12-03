"""Install and inspect the PX-CENTER GNOME Shell extension (top bar and desktop widgets).

The extension ships in ``shell-extension/`` (or in the system extensions folder when installed as
a package). Installing copies it to the user's extensions folder and enables it; GNOME Shell on
Wayland loads newly installed extensions only at the next login.
"""
from __future__ import annotations

from dataclasses import dataclass
import filecmp
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Callable

UUID = "px-center@pixilsoftware.github.io"
SYSTEM_DIRECTORY = Path("/usr/share/gnome-shell/extensions") / UUID
Runner = Callable[[list[str]], subprocess.CompletedProcess]


def _run(arguments: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, text=True, capture_output=True, timeout=10, check=False)


FILES = ("extension.js", "metadata.json", "readings.js", "stylesheet.css", "LICENSE-phosphor.txt",
         "icon-apps-symbolic.svg", "icon-battery-symbolic.svg", "icon-cpu-symbolic.svg", "icon-gauge-symbolic.svg", "icon-gpu-symbolic.svg", "icon-memory-symbolic.svg", "icon-network-symbolic.svg", "icon-storage-symbolic.svg", "icon-system-symbolic.svg", "icon-temperature-symbolic.svg", "icon-updates-symbolic.svg", "icon-warning-symbolic.svg", "icon-wifi-symbolic.svg")   # every file of the extension, in the order of its fingerprint


def version_range(versions: tuple[str, ...]) -> str:
    """("47", "48", "49", "50") -> "47 to 50"; one version alone is just that version."""
    numbers = sorted({int(version) for version in versions if version.isdigit()})
    if not numbers: return "another version"
    return str(numbers[0]) if len(numbers) == 1 else f"{numbers[0]} to {numbers[-1]}"


@dataclass(frozen=True)
class ExtensionStatus:
    installed: bool          # in the user's or the system's extensions folder
    up_to_date: bool         # the user copy matches the one shipped with the app
    enabled: bool            # listed as enabled in GNOME's settings
    running: bool            # loaded by the shell right now
    restart_needed: bool = False   # the copy on disk is newer than the one the shell loaded at login
    gnome: bool = True             # this desktop is GNOME Shell; nothing else can run the extension
    shell: str = ""                # GNOME Shell's version here ("51.1"); empty when it could not be read
    supported: tuple[str, ...] = ()   # the GNOME versions the extension was made and tested for
    extensions_off: bool = False   # the account has every extension switched off in GNOME
    state: str = ""                # GNOME's own word for the extension's state ("ACTIVE", "ERROR", "OUT OF DATE", …)
    error: str = ""                # what GNOME reported when it could not start it
    seen_since_install: bool = False   # GNOME has started since the files were put in place, so "log out and back in" is no longer the answer

    @property
    def fits(self) -> bool:
        """GNOME here is one of the versions the extension was made for (unknown counts as fitting: GNOME decides at login)."""
        return not self.shell or not self.supported or self.shell.split(".")[0] in self.supported

    @property
    def can_start(self) -> bool:
        return self.gnome and self.fits

    @property
    def summary(self) -> str:
        if not self.gnome: return "The top bar figures and desktop widgets need the GNOME desktop. This computer is using a different desktop, so they are not available here."
        if not self.fits:
            return (f"{'Installed, but it' if self.installed else 'It'} cannot start on this computer: it was made for GNOME {version_range(self.supported)}, and this computer has GNOME {self.shell.split('.')[0]}. "
                    "A newer version of PX-CENTER is needed.")
        if not self.installed: return "Not installed. The top bar figures and desktop widgets need this small GNOME Shell extension."
        if self.extensions_off: return "Installed, but every extension is switched off for your account in GNOME, so it cannot start. Turn extensions on, then log out and back in."
        if self.state == "ERROR":
            return "Installed, but GNOME could not start it because of an error in the extension" + (f": {self.error}" if self.error else ".") + " Please report this; the app itself keeps working."
        if self.state == "OUT OF DATE": return "Installed, but GNOME says it was not made for this version of GNOME, so it was not started. A newer version of PX-CENTER is needed."
        if self.running and self.up_to_date and self.restart_needed:
            return "Updated. Log out and back in to start using the new version; GNOME loads an extension's code only at login."
        if self.running and self.up_to_date: return "Installed and running."
        if not self.up_to_date: return "An older copy is installed. Update it to get the latest version."
        if self.enabled and self.seen_since_install:
            return ("Installed and turned on, but GNOME did not start it" + (f" (it reports: {self.state.lower()})" if self.state else "")
                    + ". Log out and back in once more; if it still does not appear, please report this.")
        if self.enabled: return "Installed. Log out and back in to start it; GNOME loads new extensions at login."
        return "Installed but turned off. Turn it on to show the top bar figures and desktop widgets."


def desktop_is_gnome(environ: dict[str, str] | None = None, which: Callable[[str], str | None] = shutil.which) -> bool:
    """GNOME Shell is the desktop in use: its extensions tool exists and the session does not say it is another desktop."""
    desktop = (os.environ if environ is None else environ).get("XDG_CURRENT_DESKTOP", "")
    return which("gnome-extensions") is not None and (not desktop or "gnome" in desktop.lower())


def shell_started(proc: Path = Path("/proc"), uid: int | None = None) -> float | None:
    """When this account's GNOME Shell started, in seconds since 1970; None when it is not running or cannot be told."""
    uid = os.getuid() if uid is None else uid
    try:
        boot = next(float(line.split()[1]) for line in (proc / "stat").read_text(encoding="utf-8").splitlines() if line.startswith("btime "))
        ticks = os.sysconf("SC_CLK_TCK"); entries = [entry for entry in proc.iterdir() if entry.name.isdigit()]
    except (OSError, ValueError, StopIteration, IndexError): return None
    oldest = None
    for entry in entries:
        try:
            if entry.stat().st_uid != uid or (entry / "comm").read_text(encoding="utf-8").strip() != "gnome-shell": continue
            fields = (entry / "stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
            started = boot + int(fields[19]) / ticks
        except (OSError, ValueError, IndexError): continue
        oldest = started if oldest is None else min(oldest, started)   # the session's own shell is the oldest one
    return oldest


def parse_string_list(text: str) -> list[str] | None:
    """A GSettings string list ("['a', 'b']" or "@as []") as Python, read the way GLib reads it, so a name with a comma
    or an apostrophe stays whole. None when it cannot be read."""
    from gi.repository import GLib
    try: value = GLib.Variant.parse(GLib.VariantType.new("as"), text.strip(), None, None)
    except Exception: return None
    return list(value.unpack())


def print_string_list(names: list[str]) -> str:
    """The list written back in GLib's own notation, quoting every name correctly."""
    from gi.repository import GLib
    return GLib.Variant("as", names).print_(False)


class ShellExtensionManager:
    def __init__(self, source: Path | None = None, data_home: Path | None = None, runner: Runner = _run, state_home: Path | None = None, gnome: bool | None = None) -> None:
        self.source = source or Path(__file__).resolve().parents[1] / "shell-extension" / UUID
        self.data_home = data_home or Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        self.runner = runner
        self.state_home = state_home or Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
        self.gnome = desktop_is_gnome() if gnome is None else gnome

    @property
    def user_directory(self) -> Path:
        return self.data_home / "gnome-shell" / "extensions" / UUID

    def _shipped(self) -> Path | None:
        if self.source.is_dir(): return self.source
        return SYSTEM_DIRECTORY if SYSTEM_DIRECTORY.is_dir() else None

    def _info(self) -> dict[str, str]:
        try: result = self.runner(["gnome-extensions", "info", UUID])
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return {}
        if result.returncode != 0: return {}
        return {key.strip(): value.strip() for key, _sep, value in (line.partition(":") for line in result.stdout.splitlines()) if _sep}

    def _enabled_in_settings(self) -> bool:
        try: result = self.runner(["gsettings", "get", "org.gnome.shell", "enabled-extensions"])
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return False
        return result.returncode == 0 and UUID in (parse_string_list(result.stdout) or [])

    def fingerprint(self, folder: Path) -> str:
        """The same fingerprint the extension takes of its own files when the shell loads it."""
        total = hashlib.md5(usedforsecurity=False)
        for name in FILES:
            try: data = (folder / name).read_bytes()
            except OSError: continue
            total.update(name.encode()); total.update(data)
        return total.hexdigest()

    def _loaded_fingerprint(self) -> str | None:
        """What the running extension said it loaded, or None when it never said (an older version, or not running)."""
        try: value = json.loads((self.state_home / "px-center" / "extension.json").read_text(encoding="utf-8")).get("loaded")
        except (OSError, ValueError, AttributeError): return None
        return value if isinstance(value, str) else None

    def shell_version(self) -> str:
        try: result = self.runner(["gnome-shell", "--version"])
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return ""
        found = re.search(r"(\d+(?:\.\w+)*)", result.stdout or "") if result.returncode == 0 else None
        return found.group(1) if found else ""

    def supported_versions(self) -> tuple[str, ...]:
        """The GNOME versions named in the shipped extension's own description file."""
        shipped = self._shipped()
        try: versions = json.loads((shipped / "metadata.json").read_text(encoding="utf-8")).get("shell-version", []) if shipped else []
        except (OSError, ValueError, AttributeError): versions = []
        return tuple(str(version) for version in versions) if isinstance(versions, list) else ()

    def _extensions_off(self) -> bool:
        try: result = self.runner(["gsettings", "get", "org.gnome.shell", "disable-user-extensions"])
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return False
        return result.returncode == 0 and result.stdout.strip() == "true"

    def _installed_at(self) -> float | None:
        """When this app last put the extension's files in place (written down then; copied files keep their older dates)."""
        try: value = json.loads((self.state_home / "px-center" / "extension-installed.json").read_text(encoding="utf-8")).get("at")
        except (OSError, ValueError, AttributeError): return None
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    def turn_extensions_on(self) -> bool:
        try: return self.runner(["gsettings", "set", "org.gnome.shell", "disable-user-extensions", "false"]).returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return False

    def status(self) -> ExtensionStatus:
        user_copy = self.user_directory.is_dir()
        installed = user_copy or SYSTEM_DIRECTORY.is_dir()
        shipped = self._shipped()
        up_to_date = True
        if user_copy and shipped is not None and shipped != self.user_directory:
            comparison = filecmp.dircmp(shipped, self.user_directory)
            up_to_date = not (comparison.left_only or comparison.diff_files or comparison.funny_files)
        info = self._info()
        enabled = info.get("Enabled", "").lower() == "yes" or self._enabled_in_settings()
        running = info.get("State", "").upper() in ("ACTIVE", "ENABLED")
        # The shell reads an extension's code once per login: a copy changed since then is on disk but not running yet.
        restart_needed = running and user_copy and self._loaded_fingerprint() != self.fingerprint(self.user_directory)
        seen = False
        if user_copy and not running:
            started, placed = shell_started(), self._installed_at()
            seen = started is not None and placed is not None and started > placed
        return ExtensionStatus(installed, up_to_date, enabled, running, restart_needed, self.gnome, self.shell_version(), self.supported_versions(),
                               self._extensions_off(), info.get("State", "").upper(), info.get("Error", ""), seen)

    def install(self) -> bool:
        """Copy the extension into the user's folder (replacing an older copy) and enable it."""
        shipped = self._shipped()
        if shipped is None: return False
        if shipped != SYSTEM_DIRECTORY:
            self.user_directory.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(shipped, self.user_directory, dirs_exist_ok=True)
            try:
                note = self.state_home / "px-center" / "extension-installed.json"; note.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                note.write_text(json.dumps({"at": time.time()}), encoding="utf-8")
            except OSError: pass   # only used to word the status line
        return self.enable()

    def enable(self) -> bool:
        try:
            if self.runner(["gnome-extensions", "enable", UUID]).returncode == 0: return True
            # A shell that has not loaded the extension yet refuses; add it to the list GNOME reads at login.
            current = self.runner(["gsettings", "get", "org.gnome.shell", "enabled-extensions"])
            if current.returncode != 0: return False
            names = parse_string_list(current.stdout)
            if names is None: return False   # never rewrite a list that could not be read: that could turn other extensions off
            if UUID not in names: names.append(UUID)
            return self.runner(["gsettings", "set", "org.gnome.shell", "enabled-extensions", print_string_list(names)]).returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            return False

    def disable(self) -> bool:
        try: return self.runner(["gnome-extensions", "disable", UUID]).returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return False
