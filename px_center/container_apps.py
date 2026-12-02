"""Updates for apps that live inside a container (GTK-free).

Some apps are installed in a small Linux of their own (a Distrobox container) and only show a launcher in the Apps
menu; Fedora's package tool and Flatpak never see them, so their updates were missing from the Updates page. This
finds those launchers, asks the container's own package tool about exactly those apps, and can upgrade them there.

Only the apps that have a launcher are looked at, never the hundreds of other packages inside a container. Only a
container that is already running is asked (asking would otherwise start it). Containers that use apt (Debian,
Ubuntu) are supported; another kind is named as not checked. Commands inside a container run as the container's own
administrator, which needs no password and cannot touch the computer outside the container.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
from typing import Callable

SOURCE = "Apps in containers"
SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")        # container names, commands and package names; never an option
LAUNCH = re.compile(r"distrobox(?:-enter|\s+enter)\s+(?:.*?\s)?(?:-n|--name)\s+(\S+)\s+(?:.*?\s)?--\s+(\S+)")
Run = Callable[[list[str], int], subprocess.CompletedProcess]


def _run(arguments: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, text=True, capture_output=True, timeout=timeout, check=False, env={**os.environ, "LC_ALL": "C.UTF-8"})


@dataclass(frozen=True)
class Launcher:
    container: str
    command: str
    title: str         # the app's name in the Apps menu
    icon: str = ""


@dataclass(frozen=True)
class ContainerUpdate:
    container: str
    package: str
    title: str
    installed: str
    available: str
    size: int | None = None
    icon: str = ""

    @property
    def key(self) -> str:
        """How the Updates page and the installer name it: container and package together."""
        return f"{self.container}:{self.package}"


@dataclass(frozen=True)
class ContainerCheck:
    updates: tuple[ContainerUpdate, ...] = ()
    checked: int = 0                       # apps that were really asked about
    notes: tuple[str, ...] = ()            # what could not be checked, and why


def launchers(folder: Path | None = None) -> tuple[Launcher, ...]:
    """Apps menu entries that start an app inside a container, one per app."""
    folder = folder or Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "applications"
    found: dict[tuple[str, str], Launcher] = {}
    try: files = sorted(folder.glob("*.desktop"))
    except OSError: return ()
    for path in files:
        try: text = path.read_text(encoding="utf-8", errors="replace")
        except OSError: continue
        fields = dict(line.split("=", 1) for line in text.split("\n[Desktop Action")[0].splitlines() if "=" in line and not line.startswith("#"))
        match = LAUNCH.search(fields.get("Exec", ""))
        if match is None or fields.get("NoDisplay", "").lower() == "true": continue
        container, command = match.group(1).strip("'\""), Path(match.group(2).strip("'\"")).name
        if SAFE.fullmatch(container) and SAFE.fullmatch(command):
            found.setdefault((container, command), Launcher(container, command, fields.get("Name", command).removesuffix(f" (on {container})"), fields.get("Icon", "")))
    return tuple(found.values())


def _exec(run: Run, container: str, *arguments: str, root: bool = False, timeout: int = 30) -> subprocess.CompletedProcess | None:
    try: return run(["podman", "exec", *(["--user", "root"] if root else []), container, *arguments], timeout)
    except (OSError, subprocess.TimeoutExpired): return None


def check(fresh: bool = False, run: Run = _run, found: tuple[Launcher, ...] | None = None) -> ContainerCheck | None:
    """None when no app lives in a container (most computers): the Updates page then shows nothing about containers."""
    found = launchers() if found is None else found
    if not found: return None
    updates: list[ContainerUpdate] = []; notes: list[str] = []; checked = 0
    for container in dict.fromkeys(launcher.container for launcher in found):
        apps = [launcher for launcher in found if launcher.container == container]
        names = ", ".join(launcher.title for launcher in apps)
        try: state = run(["podman", "inspect", "--format", "{{.State.Running}}", container], 15)
        except (OSError, subprocess.TimeoutExpired): notes.append(f"{names}: the container tool (podman) is not available, so not checked."); continue
        if state.returncode != 0: notes.append(f"{names}: its container “{container}” no longer exists."); continue
        if state.stdout.strip() != "true":
            notes.append(f"{names}: not checked, because its container “{container}” is not running. Open the app once, then check again."); continue
        tool = _exec(run, container, "sh", "-c", "command -v apt-get && command -v dpkg && command -v apt-cache")
        if tool is None or tool.returncode != 0:
            notes.append(f"{names}: not checked. Its container “{container}” uses a package tool this page does not support yet (only Debian and Ubuntu containers are)."); continue
        if fresh:
            refreshed = _exec(run, container, "apt-get", "update", "-q", root=True, timeout=180)
            if refreshed is None or refreshed.returncode != 0:
                notes.append(f"{names}: the container “{container}” could not reach its software sources, so the answer below may be out of date.")
        for launcher in apps:
            owner = _exec(run, container, "sh", "-c", 'dpkg -S "$(readlink -f "$(command -v "$1")")"', "sh", launcher.command)
            package = owner.stdout.split(":", 1)[0].strip() if owner is not None and owner.returncode == 0 and ":" in owner.stdout else ""
            if not SAFE.fullmatch(package or "-"):
                notes.append(f"{launcher.title}: not checked. It was not installed by the container's package tool, so it updates itself or by hand."); continue
            policy = _exec(run, container, "apt-cache", "policy", package)
            versions = dict(re.findall(r"^\s*(Installed|Candidate):\s*(\S+)", policy.stdout if policy is not None else "", re.M))
            installed, candidate = versions.get("Installed", ""), versions.get("Candidate", "")
            if not installed or installed == "(none)" or not candidate or candidate == "(none)":
                notes.append(f"{launcher.title}: its version could not be read in the container “{container}”."); continue
            checked += 1
            if candidate == installed: continue
            shown = _exec(run, container, "apt-cache", "show", f"{package}={candidate}")
            size = re.search(r"^Size:\s*(\d+)", shown.stdout if shown is not None else "", re.M)
            updates.append(ContainerUpdate(container, package, launcher.title, installed, candidate, int(size.group(1)) if size else None, launcher.icon))
    return ContainerCheck(tuple(updates), checked, tuple(notes))


def split_key(key: str) -> tuple[str, str] | None:
    container, separator, package = key.partition(":")
    return (container, package) if separator and SAFE.fullmatch(container) and SAFE.fullmatch(package) else None


def upgrade_commands(keys: tuple[str, ...]) -> list[tuple[str, tuple[str, ...]]]:
    """(container, command) for each container: only the named packages are upgraded, nothing else in the container."""
    grouped: dict[str, list[str]] = {}
    for key in dict.fromkeys(keys):
        parts = split_key(key)
        if parts is not None: grouped.setdefault(parts[0], []).append(parts[1])
    return [(container, ("podman", "exec", "--user", "root", "--env", "DEBIAN_FRONTEND=noninteractive", container, "apt-get", "install", "--only-upgrade", "--assume-yes", "--", *packages))
            for container, packages in grouped.items()]


# ---- apps nobody tracks ------------------------------------------------------------------------
def untracked_apps(home: Path | None = None) -> tuple[str, ...]:
    """Programs the person put in place by hand: files in ~/.local/bin, and AppImage files in the home folder or
    ~/Applications. No package tool knows them, so nothing can say whether a newer version exists."""
    home = home or Path.home(); names: list[str] = []
    for folder, wanted in ((home / ".local" / "bin", None), (home / "Applications", ".appimage"), (home, ".appimage")):
        try: entries = sorted(folder.iterdir(), key=lambda entry: entry.name.lower())
        except OSError: continue
        for entry in entries:
            name = entry.name
            if name.startswith(".") or re.search(r"\.(bak|old|orig|tmp)$|\.bak\b|~$", name, re.I): continue
            if wanted is not None and not name.lower().endswith(wanted): continue
            try: runnable = entry.is_file() and os.access(entry, os.X_OK)
            except OSError: runnable = False
            if runnable or (wanted is not None and entry.is_file()): names.append(name)
    return tuple(dict.fromkeys(names))


def untracked_text(names: tuple[str, ...]) -> str:
    """One sentence for the Updates page; empty when there is nothing to say."""
    if not names: return ""
    listed = ", ".join(names[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else "")
    return (f"Not covered here: {listed}. {'This program was' if len(names) == 1 else 'These programs were'} put on this computer by hand, outside any software source, "
            f"so this page cannot tell whether {'it has' if len(names) == 1 else 'they have'} an update. {'It updates itself' if len(names) == 1 else 'They update themselves'} or from where you got {'it' if len(names) == 1 else 'them'}.")
