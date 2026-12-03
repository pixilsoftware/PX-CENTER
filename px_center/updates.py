"""Read-only, user-initiated Fedora and Flatpak update discovery.

Every command here only reads: dnf5 repoquery and advisory list (with ``--cacheonly`` unless the
person asked for an online check), rpm and Flatpak listings. Per update it gathers the installed
and the new version, download and installed size, a one-line summary, the update type and
severity from Fedora's advisories, whether it usually needs a restart, and an icon.
"""
from __future__ import annotations

from px_center.private_files import open_private, private_folder, write_private

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime
import json
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Callable

from px_center import outside_changes

SEP = "\x1f"
LOCAL_TIMEOUT = 90       # seconds for cached checks
ONLINE_TIMEOUT = 900     # seconds when metadata is downloaded  # field separator for query formats: never appears in package metadata
NOT_REPORTED = "Installed version unavailable"
RESTART_NAMES = ("kernel", "kernel-core", "kernel-modules", "kernel-modules-core", "kernel-modules-extra", "glibc", "systemd", "systemd-libs",
                 "linux-firmware", "dbus", "dbus-broker", "dbus-libs", "microcode_ctl", "amd-ucode-firmware", "intel-gpu-firmware", "mesa-dri-drivers",
                 "gnome-shell", "mutter", "selinux-policy", "selinux-policy-targeted")
TYPE_ORDER = ("security", "bugfix", "enhancement", "newpackage", "")
TYPE_TITLES = {"security": "Security", "bugfix": "Bug fix", "enhancement": "Enhancement", "newpackage": "New package", "": "Other"}


@dataclass(frozen=True)
class UpdateItem:
    name: str
    installed_version: str
    available_version: str
    source: str                       # repository or Flatpak remote
    arch: str = ""
    download_size: int | None = None  # bytes
    install_size: int | None = None   # bytes, once installed
    summary: str = ""
    kind: str = ""                    # security, bugfix, enhancement, newpackage, "" when no advisory
    severity: str = ""                # for security advisories: Critical, Important, Moderate, Low
    advisory: str = ""                # FEDORA-2026-… advisory id
    url: str = ""
    restart: bool = False             # usually takes effect only after a restart
    category: str = ""                # Application, Library, Kernel and boot …
    icon: str = ""                    # theme icon name of its app, when it has one
    title: str = ""                   # the app's own name, when it has one

    @property
    def display_name(self) -> str:
        return self.title or self.name


@dataclass(frozen=True)
class UpdateSourceResult:
    source: str
    state: str
    message: str
    updates: tuple[UpdateItem, ...] = ()


@dataclass(frozen=True)
class UpdateCheck:
    checked_at: datetime
    fresh: bool
    sources: tuple[UpdateSourceResult, ...]


def save_summary(check: UpdateCheck, path: Path | None = None) -> bool:
    """A few numbers about a finished check, for the desktop widget and top bar menu: how many updates, how many for
    security, and when. Nothing is saved for a check that returned no usable list, so an older good answer is kept."""
    import json, os
    from px_center.network_usage import state_directory
    usable = [source for source in check.sources if source.state in ("updates_available", "no_updates")]
    if not usable: return False
    items = [item for source in usable for item in source.updates]
    target = path or state_directory() / "updates.json"
    try:
        private_folder(target.parent)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps({"checked_at": check.checked_at.isoformat(timespec="minutes"), "fresh": check.fresh, "total": len(items),
                                         "security": sum(1 for item in items if item.kind == "security")}), encoding="utf-8")
        temporary.chmod(0o600); os.replace(temporary, target)   # atomic: the widget never reads half a file
        return True
    except OSError:
        return False


Runner = Callable[[list[str], threading.Event | None], subprocess.CompletedProcess[str]]


def _run(args: list[str], cancelled: threading.Event | None) -> subprocess.CompletedProcess[str]:
    outside_changes.hold_back(list(args))   # not started if it would only wait behind another program
    if cancelled and cancelled.is_set():
        return subprocess.CompletedProcess(args, -15, "", "")
    process = subprocess.Popen(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    # Refreshing metadata over a slow connection takes minutes; reading the local cache does not.
    limit = ONLINE_TIMEOUT if "--refresh" in args or ("remote-ls" in args and "--cached" not in args) else LOCAL_TIMEOUT
    deadline = time.monotonic() + limit
    while True:
        if cancelled and cancelled.is_set():
            process.terminate()
            stdout, stderr = process.communicate()
            return subprocess.CompletedProcess(args, -15, stdout, stderr)
        if time.monotonic() >= deadline:
            process.terminate()
            try:
                process.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill(); process.communicate()
            raise subprocess.TimeoutExpired(args, limit)
        try:
            stdout, stderr = process.communicate(timeout=0.2)
            return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            continue


def _first(record: dict, *keys: str) -> str | None:
    for key in keys:
        value = record.get(key)
        if value:
            return str(value)
    return None


def _version(record: dict, *keys: str) -> str:
    direct = _first(record, *keys)
    if direct:
        return direct
    version = str(record.get("version", ""))
    release = str(record.get("release", ""))
    return f"{version}-{release}".strip("-") or "Version unavailable"


# ---- parsing (pure, tested) ---------------------------------------------------------------
def strip_epoch(evr: str) -> str:
    return evr[2:] if evr.startswith("0:") else evr


def display_version(evr: str) -> str:
    """The version without its epoch (the "1:" in "1:26.2.7-1.fc44"), which only orders versions."""
    return re.sub(r"^\d+:", "", evr)


def parse_repoquery(text: str) -> list[dict]:
    """name, arch, evr, downloadsize, installsize, repoid, summary, url per line (SEP-separated)."""
    rows = []
    for line in (text or "").splitlines():
        fields = line.split(SEP)
        if len(fields) < 8 or not fields[0]: continue
        number = lambda value: int(value) if value.isdigit() else None
        rows.append({"name": fields[0], "arch": fields[1], "evr": fields[2], "download": number(fields[3]), "install": number(fields[4]),
                     "repo": fields[5], "summary": fields[6].strip(), "url": fields[7].strip()})
    return rows


def parse_installed(text: str) -> dict[tuple[str, str], str]:
    """(name, arch) → installed epoch:version-release, from rpm -qa."""
    installed: dict[tuple[str, str], str] = {}
    for line in (text or "").splitlines():
        fields = line.split(SEP)
        if len(fields) == 3: installed[(fields[0], fields[1])] = strip_epoch(fields[2])
    return installed


def parse_advisories(text: str) -> dict[str, tuple[str, str, str]]:
    """name-evr.arch → (type, severity, advisory id), from dnf5 advisory list --json."""
    try: records = json.loads(text or "[]")
    except json.JSONDecodeError: return {}
    found = {}
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or not record.get("nevra"): continue
        kind = str(record.get("type", "")).lower(); severity = str(record.get("severity", ""))
        current = found.get(record["nevra"])
        if current is None or TYPE_ORDER.index(kind if kind in TYPE_ORDER else "") < TYPE_ORDER.index(current[0] if current[0] in TYPE_ORDER else ""):
            found[record["nevra"]] = (kind if kind in TYPE_ORDER else "", "" if severity in ("None", "none") else severity, str(record.get("name", "")))
    return found


SI_UNITS = {"B": 1, "bytes": 1, "kB": 1000, "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4}


def parse_flatpak_size(text: str) -> int | None:
    match = re.fullmatch(r"\s*([\d.,]+)\s*([A-Za-z]+)\s*", (text or "").replace(" ", " "))
    if not match or match.group(2) not in SI_UNITS: return None
    try: return int(float(match.group(1).replace(",", "")) * SI_UNITS[match.group(2)])
    except ValueError: return None


def category_for(name: str, has_app: bool) -> str:
    """A plain description of what a package is, from its name; apps are named by their launcher."""
    if has_app: return "Application"
    if name.startswith(("kernel", "grub2", "shim", "dracut", "systemd-boot", "efibootmgr", "fwupd")): return "Kernel and boot"
    if name.endswith("-firmware") or name.startswith(("linux-firmware", "microcode")) or "-firmware-" in name: return "Firmware"
    if name.startswith(("mesa-", "xorg-x11-drv", "libdrm", "vulkan", "intel-media", "libva", "akmod-", "kmod-")) or "nvidia" in name: return "Graphics and drivers"
    if name.endswith("-fonts") or "-fonts-" in name or name.startswith("google-noto"): return "Font"
    if name.endswith(("-devel", "-headers", "-static")): return "Developer files"
    if name.startswith(("python3", "perl", "ruby", "nodejs", "golang", "rust-", "java-", "php")): return "Programming language"
    if name.startswith(("systemd", "NetworkManager", "pipewire", "wireplumber", "bluez", "dbus", "polkit", "firewalld", "selinux", "audit", "sssd", "udisks", "upower", "cups", "ModemManager")): return "System service"
    if name.startswith("lib") or name.endswith(("-libs", "-lib")) or "-libs-" in name: return "Library"
    if name.startswith(("gnome-", "gtk", "glib", "mutter", "gdm", "nautilus", "adwaita", "libadwaita", "xdg-")): return "Desktop"
    return "Command-line tool or component"


def needs_restart(name: str) -> bool:
    if name.startswith("kernel"):  # headers, development files and tools change nothing that is running
        return not name.endswith(("-headers", "-devel", "-devel-matched", "-tools", "-tools-libs", "-doc"))
    return name in RESTART_NAMES


def desktop_apps(applications: Path = Path("/usr/share/applications"), runner=None) -> dict[str, tuple[str, str]]:
    """package name → (icon name, app name) for packages that install a visible launcher."""
    files = sorted(applications.glob("*.desktop")) if applications.is_dir() else []
    if not files: return {}
    run = runner or (lambda args: subprocess.run(args, text=True, capture_output=True, timeout=30, check=False))
    try: result = run(["rpm", "-qf", "--qf", "%{NAME}\n", *map(str, files)])
    except (OSError, subprocess.TimeoutExpired): return {}
    owners = (result.stdout or "").splitlines()
    apps: dict[str, tuple[str, str]] = {}
    for path, owner in zip(files, owners):
        if " " in owner or owner in apps: continue  # "file … is not owned by any package"
        icon = name = ""; hidden = False; in_entry = False
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("["): in_entry = line.strip() == "[Desktop Entry]"; continue
                if not in_entry: continue
                if line.startswith("Icon=") and not icon: icon = line[5:].strip()
                elif line.startswith("Name=") and not name: name = line[5:].strip()
                elif line.strip() in ("NoDisplay=true", "Hidden=true"): hidden = True
        except OSError:
            continue
        if icon and name and not hidden and not icon.startswith("/"): apps[owner] = (icon, name)
    return apps


class UpdateCollector:
    """Runs only read-only update discovery commands, never installs anything."""

    def __init__(self, runner: Runner = _run, apps: Callable[[], dict[str, tuple[str, str]]] = desktop_apps, container_check: Callable[[bool], object] | None = None) -> None:
        self._runner = runner; self._apps = apps
        if container_check is None:
            from px_center import container_apps
            container_check = (lambda fresh: container_apps.check(fresh)) if runner is _run else (lambda fresh: None)   # a collector given its own runner (tests) never touches real containers
        self._container_check = container_check

    def check(self, fresh: bool = False, cancelled: threading.Event | None = None, flatpak: bool = True) -> UpdateCheck:
        """flatpak=False skips Flatpak (the background recorder only needs Fedora's security advisories)."""
        if not flatpak:
            return UpdateCheck(datetime.now(), fresh, (self._dnf(fresh, cancelled),))
        with ThreadPoolExecutor(max_workers=3) as pool:
            dnf = pool.submit(self._dnf, fresh, cancelled); flatpak_result = pool.submit(self._flatpak, fresh, cancelled)
            containers = pool.submit(self._containers, fresh)
            return UpdateCheck(datetime.now(), fresh, tuple(result for result in (dnf.result(), flatpak_result.result(), containers.result()) if result is not None))

    def _containers(self, fresh: bool) -> UpdateSourceResult | None:
        """Apps that live inside a container; None on a computer that has none, so nothing is shown about containers there."""
        from px_center import container_apps
        try: found = self._container_check(fresh)
        except Exception as error: return UpdateSourceResult(container_apps.SOURCE, "failed", f"The apps in containers could not be checked: {type(error).__name__}.")
        if found is None: return None
        items = tuple(UpdateItem(update.key, update.installed, update.available, update.container, download_size=update.size, summary=f"Installed inside the container “{update.container}”",
                                 category="Application", icon=update.icon, title=update.title) for update in found.updates)
        notes = (" " + " ".join(found.notes)) if found.notes else ""
        if items: return UpdateSourceResult(container_apps.SOURCE, "updates_available", f"{len(items)} update{'s' if len(items) != 1 else ''} for apps in containers.{notes}", items)
        if found.checked: return UpdateSourceResult(container_apps.SOURCE, "no_updates", ("No updates found." if fresh else "No updates found using the containers' saved lists, which may be out of date.") + notes)
        return UpdateSourceResult(container_apps.SOURCE, "failed", notes.strip() or "The apps in containers could not be checked.")

    def _call(self, args: list[str], cancelled: threading.Event | None) -> subprocess.CompletedProcess | None:
        try: return self._runner(args, cancelled)
        except (OSError, subprocess.TimeoutExpired): return None

    def _dnf(self, fresh: bool, cancelled: threading.Event | None) -> UpdateSourceResult:
        query = SEP.join(("%{name}", "%{arch}", "%{evr}", "%{downloadsize}", "%{installsize}", "%{repoid}", "%{summary}", "%{url}")) + "\n"
        args = ["dnf5", "--refresh" if fresh else "--cacheonly", "-q", "repoquery", "--upgrades", "--latest-limit=1", "--queryformat", query]
        pool = ThreadPoolExecutor(max_workers=3)
        details = []
        def start_details():
            details.extend((pool.submit(self._call, ["rpm", "-qa", "--qf", SEP.join(("%{NAME}", "%{ARCH}", "%{EPOCHNUM}:%{VERSION}-%{RELEASE}")) + "\n"], cancelled),
                            pool.submit(self._call, ["dnf5", "--cacheonly", "-q", "advisory", "list", "--updates", "--json"], cancelled),
                            pool.submit(self._apps)))
        # Details come from local data only. A cached check reads them alongside the list; an online
        # check waits, so the advisories come from the metadata it just refreshed.
        if not fresh: start_details()
        try:
            try:
                result = self._runner(args, cancelled)
            except FileNotFoundError:
                return UpdateSourceResult("Fedora packages", "tool_missing", "DNF5 is not installed.")
            except outside_changes.PackagesBusy:   # not slow: never started, because another program holds the package list
                return UpdateSourceResult("Fedora packages", "failed", "Another program is changing packages, so the list was not read. It is read again when that program has finished.")
            except subprocess.TimeoutExpired:
                return UpdateSourceResult("Fedora packages", "failed", "The update check took too long and was stopped. On a slow connection, try Check Online again later.")
            except OSError as error:
                return UpdateSourceResult("Fedora packages", "failed", f"Could not start DNF5: {error}.")
            if cancelled and cancelled.is_set():
                return UpdateSourceResult("Fedora packages", "cancelled", "The update check was cancelled.")
            if result.returncode != 0:
                return UpdateSourceResult("Fedora packages", "failed", (result.stderr or "DNF5 could not check updates.").strip())
            rows = parse_repoquery(result.stdout)
            if not rows:
                freshness = "freshly requested metadata" if fresh else "cached metadata, which may be outdated"
                return UpdateSourceResult("Fedora packages", "no_updates", f"No updates found using {freshness}.")
            if fresh: start_details()
            installed_result, advisory_result, app_result = (future.result() for future in details)
        finally:
            pool.shutdown(wait=False)
        installed = parse_installed(installed_result.stdout if installed_result else "")
        advisories = parse_advisories(advisory_result.stdout if advisory_result else "")
        apps = app_result
        updates = []
        for row in rows:
            kind, severity, advisory = advisories.get(f"{row['name']}-{row['evr']}.{row['arch']}", ("", "", ""))
            current = installed.get((row["name"], row["arch"])) or installed.get((row["name"], "noarch")) or NOT_REPORTED
            icon, title = apps.get(row["name"], ("", ""))
            updates.append(UpdateItem(row["name"], current, strip_epoch(row["evr"]), row["repo"], row["arch"], row["download"], row["install"],
                                      row["summary"], kind, severity, advisory, row["url"], needs_restart(row["name"]),
                                      category_for(row["name"], bool(icon)), icon, title))
        updates.sort(key=lambda item: item.name.lower())
        return UpdateSourceResult("Fedora packages", "updates_available", f"{len(updates)} package update{'s' if len(updates) != 1 else ''} available.", tuple(updates))

    def _flatpak(self, fresh: bool, cancelled: threading.Event | None) -> UpdateSourceResult:
        args = ["flatpak", "remote-ls", "--updates"]
        if not fresh:
            args.append("--cached")
        args.append("--columns=application,version,origin,download-size,installed-size,name,ref")
        try:
            result = self._runner(args, cancelled)
        except FileNotFoundError:
            return UpdateSourceResult("Flatpak applications", "tool_missing", "Flatpak is not installed.")
        except subprocess.TimeoutExpired:
            return UpdateSourceResult("Flatpak applications", "failed", "The Flatpak check took too long and was stopped. Try Check Online again later.")
        except OSError as error:
            return UpdateSourceResult("Flatpak applications", "failed", f"Could not start Flatpak: {error}.")
        if cancelled and cancelled.is_set():
            return UpdateSourceResult("Flatpak applications", "cancelled", "The update check was cancelled.")
        if result.returncode != 0:
            return UpdateSourceResult("Flatpak applications", "failed", (result.stderr or "Flatpak could not check updates.").strip())
        listed = self._call(["flatpak", "list", "--columns=application,version"], cancelled)
        versions = {}
        for line in (listed.stdout if listed else "").splitlines():
            fields = line.split("\t")
            if fields and fields[0]: versions[fields[0]] = fields[1].strip() if len(fields) > 1 and fields[1].strip() else ""
        updates = []
        for line in (result.stdout or "").splitlines():
            fields = [field.strip() for field in line.split("\t")] + [""] * 7
            if not fields[0]: continue
            app_id, version, origin, download, installed_size, name, ref = fields[:7]
            runtime = ref.startswith("runtime/") or ".Platform" in app_id or ".Sdk" in app_id or app_id.endswith((".Locale", ".Debug")) or ".GL." in app_id
            updates.append(UpdateItem(app_id, versions.get(app_id) or NOT_REPORTED, version or "Version unavailable", origin or "Flatpak",
                                      download_size=parse_flatpak_size(download), install_size=parse_flatpak_size(installed_size),
                                      category="Runtime" if runtime else "Application", icon="" if runtime else app_id, title=name if name and not runtime else ""))
        if updates:
            return UpdateSourceResult("Flatpak applications", "updates_available", f"{len(updates)} Flatpak update{'s' if len(updates) != 1 else ''} available.", tuple(updates))
        freshness = "freshly requested metadata" if fresh else "cached metadata, which may be outdated"
        return UpdateSourceResult("Flatpak applications", "no_updates", f"No updates found using {freshness}.")


def total_download(items) -> int | None:
    sizes = [item.download_size for item in items if item.download_size is not None]
    return sum(sizes) if sizes else None


# ---- one advisory's details (read on request, local) --------------------------------------------
@dataclass(frozen=True)
class AdvisoryDetails:
    advisory: str
    title: str
    kind: str
    severity: str
    issued: datetime | None
    description: str
    references: tuple[tuple[str, str, str, str], ...]   # (type, id, title, url): CVEs and bug reports

    @property
    def web_page(self) -> str:
        return f"https://bodhi.fedoraproject.org/updates/{self.advisory}"


def parse_advisory_details(text: str) -> AdvisoryDetails | None:
    try: records = json.loads(text or "[]")
    except json.JSONDecodeError: return None
    record = records[0] if isinstance(records, list) and records and isinstance(records[0], dict) else None
    if record is None: return None
    issued = record.get("Issued")
    references = tuple((str(ref.get("Type", "")), str(ref.get("Id", "")), str(ref.get("Title", "")), str(ref.get("Url", "")))
                       for ref in record.get("references", []) if isinstance(ref, dict))
    references = tuple(sorted(references, key=lambda ref: (ref[0] != "cve", ref[1])))
    severity = str(record.get("Severity", ""))
    return AdvisoryDetails(str(record.get("Name", "")), str(record.get("Title", "")), str(record.get("Type", "")).lower(), "" if severity == "None" else severity,
                           datetime.fromtimestamp(int(issued)) if str(issued).isdigit() else None, str(record.get("Description", "")).strip(), references)


def advisory_details(advisory: str, runner: Runner = _run) -> AdvisoryDetails | None:
    if not advisory: return None
    try: result = runner(["dnf5", "--cacheonly", "-q", "advisory", "info", advisory, "--json"], None)
    except (OSError, subprocess.TimeoutExpired): return None
    return parse_advisory_details(result.stdout) if result.returncode == 0 else None
