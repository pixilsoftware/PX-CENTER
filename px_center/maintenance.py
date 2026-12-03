"""Maintenance: firmware updates, cleanup, repositories and codecs, and Fedora version upgrades.

Reading is local and needs no administrator rights. Every change is a list of ``Step`` commands
run by ``UpdateInstaller.run`` after the person confirms; system changes go through ``pkexec``
(GNOME asks for the password), Flatpak and fwupd ask through their own polkit rules.
Only "Check for a new Fedora version" and "Check firmware online" contact the network on purpose.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import html
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.request
from typing import Callable

from px_center import outside_changes
from px_center.text import plural
from px_center.update_installer import Step

Run = Callable[[list[str]], subprocess.CompletedProcess]
SEP = "\x1f"


def _run(args: list[str], timeout: int = 90) -> subprocess.CompletedProcess:
    outside_changes.hold_back(list(args))   # not started if it would only wait behind another program
    return subprocess.run(args, text=True, capture_output=True, timeout=timeout, check=False, env={**os.environ, "LC_ALL": "C.UTF-8"})


def _safe(run: Run, args: list[str]) -> subprocess.CompletedProcess | None:
    try: return run(args)
    except (OSError, subprocess.TimeoutExpired): return None


def plain_text(markup: str) -> str:
    """fwupd release notes are small HTML; keep the words."""
    text = re.sub(r"</(p|li)>", "\n", markup or ""); text = re.sub(r"<li>", "• ", text); text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{2,}", "\n", html.unescape(text)).strip()


# ---- firmware ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class FirmwareUpdate:
    device_id: str
    name: str
    vendor: str
    current: str
    available: str
    summary: str
    notes: str
    size: int | None
    needs_reboot: bool


def parse_firmware(text: str) -> list[FirmwareUpdate]:
    try: data = json.loads(text or "{}")
    except json.JSONDecodeError: return []
    updates = []
    for device in data.get("Devices", []) if isinstance(data, dict) else []:
        releases = device.get("Releases") or []
        if not releases: continue
        release = releases[0]
        if not re.fullmatch(r"[0-9a-fA-F]{40}", str(device.get("DeviceId", ""))): continue
        updates.append(FirmwareUpdate(device.get("DeviceId", ""), device.get("Name", "Device"), device.get("Vendor", ""), device.get("Version", ""),
                                      release.get("Version", ""), release.get("Summary", ""), plain_text(release.get("Description", "")),
                                      release.get("Size"), "needs-reboot" in (device.get("Flags") or [])))
    return updates


def firmware_updates(run: Run = _run) -> tuple[list[FirmwareUpdate], str]:
    """Firmware updates from fwupd's downloaded metadata (no network). Returns updates and a note."""
    result = _safe(run, ["fwupdmgr", "get-updates", "--json"])
    if result is None: return [], "Firmware updates are not available on this computer."
    updates = parse_firmware(result.stdout)
    if updates: return updates, ""
    return [], "No firmware updates found. Choose Check Online to look for new ones." if result.returncode in (0, 2) else "Firmware updates could not be checked. Choose Check Online to try again."


def firmware_refresh_step() -> Step:
    return Step("Firmware list", ("fwupdmgr", "refresh", "--force"), done="The latest firmware list was downloaded.")


def firmware_install_step(update: FirmwareUpdate) -> Step:
    return Step(f"Firmware for {update.name}", ("fwupdmgr", "update", update.device_id, "--assume-yes", "--no-reboot-check", "--no-unreported-check"),
                done="Installed." + (" It finishes during the next restart." if update.needs_reboot else ""))


# ---- cleanup ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class CleanupItem:
    key: str
    title: str
    detail: str                      # what it is, in plain words
    size: int | None                 # bytes it frees (estimate where noted)
    items: tuple[str, ...]           # what would go, for the confirmation
    steps: tuple[Step, ...]
    estimate: bool = False
    caution: str = ""
    packages: tuple[str, ...] = ()   # exact packages a removal step names, checked with dnf before confirming


# Only the packages that make up one installed kernel version; names like kernel-srpm-macros,
# kernel-rpm-macros, kernelshark or kernel-headers also match "kernel*" but are not kernels.
KERNEL_PACKAGE = re.compile(r"^kernel(-debug|-rt|-rt-debug)?(-core|-modules|-modules-core|-modules-extra|-modules-internal|-uki-virt|-uki-virt-addons|-devel|-devel-matched)?$")


def _version_key(evr: str):
    """Order versions the way rpm does. Raises ImportError without the rpm module: plain text order would put 6.9 after
    6.12, and this order decides which kernels are offered for removal, so it never guesses."""
    import functools, rpm  # python3-rpm ships with Fedora (a Requires of the package)
    version, _sep, release = evr.rsplit(".", 1)[0].rpartition("-")
    return functools.cmp_to_key(lambda a, b: rpm.labelCompare(("0",) + a, ("0",) + b))((version, release))


def kernel_cleanup(run: Run = _run, running: str | None = None) -> CleanupItem | None:
    """Older kernels. Always kept: the one running now, the newest by version, and one previous
    kernel as a fallback, so there are at least two to choose from at boot."""
    running = (running or os.uname().release).split("+")[0]  # "+debug" kernels report a suffix
    result = _safe(run, ["rpm", "-qa", "--qf", SEP.join(("%{NAME}", "%{VERSION}-%{RELEASE}.%{ARCH}", "%{SIZE}")) + "\n", "kernel*"])
    if result is None: return None
    versions: dict[str, dict] = {}
    for line in (result.stdout or "").splitlines():
        fields = line.split(SEP)
        if len(fields) != 3 or not KERNEL_PACKAGE.match(fields[0]): continue
        entry = versions.setdefault(fields[1], {"packages": [], "size": 0})
        entry["packages"].append(f"{fields[0]}-{fields[1]}"); entry["size"] += int(fields[2] or 0)
    try: ordered = sorted(versions, key=_version_key, reverse=True)  # newest first
    except ImportError: return None   # without a reliable order, no kernel is offered for removal
    keep = {running, ordered[0]} if ordered else {running}
    fallback = next((version for version in ordered if version not in keep), None)
    if fallback: keep.add(fallback)
    old = [version for version in ordered if version not in keep]
    if not old: return None
    packages = tuple(package for version in old for package in sorted(versions[version]["packages"]))
    return CleanupItem("kernels", f"{plural(len(old), 'older version')} of the Linux kernel",
                       f"The kernel is the core of the system. Kept: the one running now ({running}), the newest one, and one previous version as a fallback if a new one fails to start.",
                       sum(versions[version]["size"] for version in old), tuple(old),
                       (Step("Remove older kernels", ("pkexec", "dnf5", "remove", "--assumeyes", *packages), done="Removed."),),
                       packages=packages)


def unneeded_cleanup(run: Run = _run) -> CleanupItem | None:
    result = _safe(run, ["dnf5", "--cacheonly", "-q", "repoquery", "--unneeded", "--queryformat", SEP.join(("%{name}", "%{installsize}")) + "\n"])
    if result is None or result.returncode != 0: return None
    rows = [line.split(SEP) for line in (result.stdout or "").splitlines() if SEP in line]
    if not rows: return None
    names = tuple(sorted(name for name, _size in rows))
    # The listed names are removed, not "whatever is unneeded by then": the confirmation and the change cannot differ,
    # and the removal is previewed first like every other package removal (packages=names).
    return CleanupItem("unneeded", f"{plural(len(rows), 'package')} no longer needed",
                       "These were installed only because other software needed them, and that software is gone. Check the list first: if you see something you still use, leave this item alone.",
                       sum(int(size) for _name, size in rows if size.isdigit()), names,
                       (Step("Remove packages no longer needed", ("pkexec", "dnf5", "remove", "--assumeyes", *names), done="Removed."),), packages=names)


_UNUSED_ROW = re.compile(r"^\s*\d+\.\s+(?:\[[^\]]*\]\s+)?(\S+)\s+(\S+)")  # an optional [-] status marker comes first


def parse_unused(text: str) -> list[tuple[str, str]]:
    """(ref name, branch) from the list 'flatpak uninstall --unused' shows before it asks."""
    return [match.groups() for line in (text or "").splitlines() if (match := _UNUSED_ROW.match(line))]


FLATPAK_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")   # a runtime's name or branch, never an option


def flatpak_cleanup(ask: Callable[[list[str]], str] | None = None, run: Run = _run) -> CleanupItem | None:
    """Runtimes no app uses, exactly as Flatpak decides: it is asked and answered "no", so the
    list is Flatpak's own and nothing is removed while reading it."""
    def default(args: list[str]) -> str:
        try: return subprocess.run(args, input="n\n", text=True, capture_output=True, timeout=90, check=False, env={**os.environ, "LC_ALL": "C.UTF-8"}).stdout
        except (OSError, subprocess.TimeoutExpired): return ""
    ask = ask or default
    found: dict[str, list[tuple[str, str]]] = {}
    for installation in ("--user", "--system"):
        rows = parse_unused(ask(["flatpak", "uninstall", "--unused", installation]))
        if rows: found[installation] = rows
    if not found: return None
    sizes = {}
    listing = _safe(run, ["flatpak", "list", "--runtime", "--columns=ref,size"])
    for line in (listing.stdout if listing else "").splitlines():
        fields = line.split("\t")
        if len(fields) >= 2: sizes[(fields[0].split("/")[0], fields[0].split("/")[-1])] = parse_size(fields[1]) or 0
    # Only the components that were listed, by name: "--unused" would work the list out again when it runs, and could
    # remove something that became unused after the person looked. Flatpak itself refuses one an app needs again.
    found = {installation: [row for row in installation_rows if FLATPAK_PART.fullmatch(row[0]) and FLATPAK_PART.fullmatch(row[1])]
             for installation, installation_rows in found.items()}
    found = {installation: installation_rows for installation, installation_rows in found.items() if installation_rows}
    if not found: return None
    rows = [row for installation_rows in found.values() for row in installation_rows]
    steps = tuple(Step(f"Remove unused app components ({'yours' if installation == '--user' else 'system-wide'})",
                       ("flatpak", "uninstall", installation, "--noninteractive", "--assumeyes", "--", *(f"{name}//{branch}" for name, branch in installation_rows)),
                       done="Removed.") for installation, installation_rows in found.items())
    return CleanupItem("flatpak", f"{plural(len(rows), 'shared app component')} no app uses", "Flatpak runtimes: shared parts left behind by apps that were removed or moved to a newer version.",
                       sum(sizes.get(row, 0) for row in rows), tuple(f"{name} {branch}" for name, branch in rows), steps)


def parse_size(text: str) -> int | None:
    match = re.fullmatch(r"\s*([\d.,]+)\s*([kMGT]?B|bytes)\s*", (text or "").replace(" ", " "))
    if not match: return None
    return int(float(match.group(1).replace(",", "")) * {"B": 1, "bytes": 1, "kB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4}[match.group(2)])


def directory_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path, onerror=lambda _error: None):
        for name in files:
            try: total += os.lstat(os.path.join(root, name)).st_size
            except OSError: pass
    return total


def package_cache_cleanup(cache: Path = Path("/var/cache/libdnf5")) -> CleanupItem | None:
    if not cache.is_dir(): return None
    size = sum(directory_size(path) for path in cache.glob("*/packages"))
    if size < 1024 ** 2: return None
    # The files themselves, so the list says exactly what goes; dnf names local files "<hash>-<name>.rpm".
    try: names = sorted({re.sub(r"^[0-9a-f]{16}-", "", path.name) for path in cache.glob("*/packages/*") if path.is_file()})
    except OSError: names = []
    return CleanupItem("cache", "Downloaded installer files", "Package files that were already installed. Fedora downloads them again if it ever needs them; the saved update list is kept.",
                       size, tuple(names), (Step("Remove downloaded installer files", ("pkexec", "dnf5", "clean", "packages"), done="Removed."),))


JOURNAL_KEEP = "200M"


def journal_cleanup(run: Run = _run) -> CleanupItem | None:
    result = _safe(run, ["journalctl", "--disk-usage"])
    match = re.search(r"take up ([\d.]+)([KMGT])", (result.stdout if result else "") or "")
    if not match: return None
    size = int(float(match.group(1)) * 1024 ** "KMGT".index(match.group(2)) * 1024)
    if size <= 220 * 1024 ** 2: return None
    return CleanupItem("journal", "Old system logs", f"Keeps the newest {JOURNAL_KEEP}B of logs, which covers recent days; older messages are deleted.",
                       size - 200 * 1024 ** 2, (), (Step("Delete old system logs", ("pkexec", "journalctl", f"--vacuum-size={JOURNAL_KEEP}"), done="Deleted."),), estimate=True)


def cleanup_items(run: Run = _run) -> list[CleanupItem]:
    found = []
    for reader in (lambda: kernel_cleanup(run), lambda: unneeded_cleanup(run), lambda: flatpak_cleanup(run=run), package_cache_cleanup, lambda: journal_cleanup(run)):
        try:
            item = reader()
        except Exception:  # one unreadable source must not hide the others
            item = None
        if item: found.append(item)
    return found


# ---- repositories and codecs ------------------------------------------------------------------
@dataclass(frozen=True)
class Repository:
    id: str
    name: str
    enabled: bool
    group: str        # Fedora, RPM Fusion, Third party


def repository_group(repo_id: str) -> str:
    if repo_id.startswith("rpmfusion"): return "RPM Fusion"
    if repo_id in ("fedora", "updates", "updates-testing", "fedora-cisco-openh264") or repo_id.startswith(("fedora-", "updates-")): return "Fedora"
    return "Third party"


def parse_repositories(text: str) -> list[Repository]:
    try: rows = json.loads(text or "[]")
    except json.JSONDecodeError: return []
    repos = [Repository(str(row.get("id", "")), str(row.get("name", "")), bool(row.get("is_enabled")), repository_group(str(row.get("id", ""))))
             for row in rows if isinstance(row, dict) and row.get("id")]
    hidden = ("-debuginfo", "-source", "-testing-debuginfo", "-testing-source")
    return sorted((repo for repo in repos if not repo.id.endswith(hidden)), key=lambda repo: (["Fedora", "RPM Fusion", "Third party"].index(repo.group), repo.id))


REPO_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]*")


def repository_step(repo: Repository, enable: bool) -> Step:
    """Raises ValueError for an id that is not a plain name ("*" would mean every repository, "-x" an option)."""
    if not REPO_ID.fullmatch(repo.id): raise ValueError("this software source has an unusual name, so it is left as it is")
    return Step(f"{'Turn on' if enable else 'Turn off'} {repo.name}", ("pkexec", "dnf5", "config-manager", "setopt", f"{repo.id}.enabled={1 if enable else 0}"),
                done="Turned on." if enable else "Turned off.")


@dataclass
class SoftwareSources:
    repositories: list[Repository] = field(default_factory=list)
    rpmfusion: bool = False
    flathub_system: bool = False
    flathub_filtered: bool = False
    flathub_user: bool = False
    full_ffmpeg: bool = False
    gpu_vendors: tuple[str, ...] = ()
    hardware_video: bool = False       # the free drivers for hardware video decoding are installed
    fedora: int = 0


def gpu_vendors(run: Run = _run) -> tuple[str, ...]:
    vendors = []
    for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
        try: vendor = (card / "device" / "vendor").read_text().strip()
        except OSError: continue
        name = {"0x8086": "intel", "0x1002": "amd", "0x10de": "nvidia"}.get(vendor)
        if name and name not in vendors: vendors.append(name)
    return tuple(vendors)


def software_sources(run: Run = _run) -> SoftwareSources:
    sources = SoftwareSources()
    repos = _safe(run, ["dnf5", "-q", "repolist", "--all", "--json"])
    sources.repositories = parse_repositories(repos.stdout if repos else "")
    installed = _safe(run, ["rpm", "-q", "rpmfusion-free-release", "rpmfusion-nonfree-release", "ffmpeg", "intel-media-driver", "mesa-va-drivers-freeworld"])
    lines = (installed.stdout if installed else "").splitlines()
    have = lambda name: any(line.startswith(name + "-") and "not installed" not in line for line in lines)
    sources.rpmfusion = have("rpmfusion-free-release") and have("rpmfusion-nonfree-release")
    sources.full_ffmpeg = have("ffmpeg")
    sources.gpu_vendors = gpu_vendors()
    sources.hardware_video = all(have({"intel": "intel-media-driver", "amd": "mesa-va-drivers-freeworld"}[vendor]) for vendor in sources.gpu_vendors if vendor in ("intel", "amd"))
    remotes = _safe(run, ["flatpak", "remotes", "--columns=name,options"])
    for line in (remotes.stdout if remotes else "").splitlines():
        fields = line.split("\t")
        if fields[0].strip() != "flathub": continue
        options = fields[1] if len(fields) > 1 else ""
        if "user" in options: sources.flathub_user = True
        else: sources.flathub_system = True; sources.flathub_filtered = "filtered" in options
    sources.fedora = fedora_release(run)
    return sources


def fedora_release(run: Run = _run) -> int:
    """The installed Fedora release (what dnf and RPM Fusion use), not the running kernel's."""
    result = _safe(run, ["rpm", "-E", "%fedora"])
    text = (result.stdout if result else "").strip()
    if text.isdigit(): return int(text)
    try: return int(os.uname().release.split(".fc")[1].split(".")[0])
    except (IndexError, ValueError): return 0


RPMFUSION_URL = "https://mirrors.rpmfusion.org/{kind}/fedora/rpmfusion-{kind}-release-{version}.noarch.rpm"


RPMFUSION_KEYS = Path("/usr/share/distribution-gpg-keys/rpmfusion")   # shipped by Fedora's own signed package distribution-gpg-keys
RPMFUSION_MAX = 2 * 1024 * 1024   # a release package is about 10 kB; anything far larger is not it


def rpmfusion_keys(fedora: int, folder: Path = RPMFUSION_KEYS) -> dict[str, Path]:
    """RPM Fusion's signing keys for this Fedora version, as Fedora ships them: {"free": path, "nonfree": path}."""
    return {kind: folder / f"RPM-GPG-KEY-rpmfusion-{kind}-fedora-{fedora}" for kind in ("free", "nonfree")}


def keys_package_step() -> Step:
    """Fedora's package of other projects' signing keys (signed by Fedora), needed to check RPM Fusion's packages."""
    return Step("Install Fedora's copy of RPM Fusion's keys", ("pkexec", "dnf5", "install", "--assumeyes", "distribution-gpg-keys"), done="Installed.")


def download_rpmfusion(fedora: int, folder: Path, fetch: Callable[[str, int], bytes] | None = None) -> dict[str, Path] | str:
    """RPM Fusion's two release packages, downloaded into the person's own private folder. They are checked later, by
    the administrator, against the keys Fedora ships (verified_install). Returns {"free": path, "nonfree": path} or a
    sentence saying why not."""
    from px_center.app_update import _fetch
    from px_center.private_files import open_private, private_folder
    if not 30 <= fedora <= 99: return "The Fedora version could not be read, so RPM Fusion was not set up."
    private_folder(folder); found = {}
    for kind in ("free", "nonfree"):
        try: data = (fetch or _fetch)(RPMFUSION_URL.format(kind=kind, version=fedora), RPMFUSION_MAX)
        except (OSError, ValueError): return "RPM Fusion's server could not be reached. Check the internet connection and try again."
        path = folder / f"rpmfusion-{kind}-release-{fedora}.noarch.rpm"
        with open_private(path, "wb") as handle: handle.write(data)
        found[kind] = path
    return found


def rpmfusion_step(fedora: int, files: dict[str, Path], plan: tuple[tuple[str, str], ...]) -> Step:
    """Install RPM Fusion's two release packages only as copies the administrator checked against the keys Fedora ships,
    then add those keys so everything from RPM Fusion afterwards is checked too; held to the shown plan."""
    from px_center.exact_change import GUARD
    from px_center.verified_install import verified_step
    keys = rpmfusion_keys(fedora)
    items = [{"path": str(files[kind]), "name": f"rpmfusion-{kind}-release", "key": str(keys[kind])} for kind in ("free", "nonfree")]
    install = ("/usr/bin/python3", "-I", "-c", GUARD, json.dumps([list(row) for row in plan]), "--",
               "dnf5", "install", "--assumeyes", "--setopt=localpkg_gpgcheck=1", "@FILES@")
    return verified_step("Turn on RPM Fusion", items, install, keys=(str(keys["free"]), str(keys["nonfree"])), done="RPM Fusion is on.")


def flathub_steps(sources: SoftwareSources) -> list[Step]:
    if sources.flathub_system and sources.flathub_filtered:
        return [Step("Show every Flathub app", ("flatpak", "remote-modify", "--system", "--no-filter", "--enable", "flathub"), done="All Flathub apps are available.")]
    if not sources.flathub_system and not sources.flathub_user:
        return [Step("Add Flathub", ("flatpak", "remote-add", "--system", "--if-not-exists", "flathub", "https://dl.flathub.org/repo/flathub.flatpakrepo"), done="Flathub is on.")]
    return []


def codec_steps(sources: SoftwareSources) -> list[Step]:
    """RPM Fusion's multimedia guide in one transaction (one password): full FFmpeg in place of
    ffmpeg-free, the multimedia group, and hardware video decoding for this computer's GPUs."""
    # pipewire-codec-aptx (Bluetooth aptX audio) comes along anyway but only as a dependency, which the
    # cleanup would then offer to remove straight away; naming it keeps it as something you chose.
    actions = ["--action=install", "ffmpeg", "pipewire-codec-aptx"]
    if "intel" in sources.gpu_vendors: actions.append("intel-media-driver")
    if "amd" in sources.gpu_vendors: actions.append("mesa-va-drivers-freeworld")
    actions += ["--action=upgrade", "@multimedia"]  # "dnf5 do" rejects --type=group for this group; the @ form works
    return [Step("Install multimedia codecs", ("pkexec", "dnf5", "do", "--assumeyes", "--allowerasing", "--setopt=install_weak_deps=False",
                                               "--exclude=PackageKit-gstreamer-plugin", *actions), done="Codecs installed.")]


# The packages RPM Fusion's versions take the place of: Fedora's cut-down media libraries ("…-free") and its video-decoding
# drivers. Replacing these is the point of installing the codecs; anything else going away is not.
CODEC_SWAPS = ("*-free", "*-free-*", "mesa-va-drivers", "mesa-vdpau-drivers", "libva-intel-media-driver", "openh264", "mozilla-openh264", "gstreamer1-plugin-openh264")


@dataclass(frozen=True)
class CodecPreview:
    """What installing the codecs would do, read from dnf before anything is changed."""
    installs: tuple[str, ...] = ()      # packages that come in (new or upgraded)
    replaced: tuple[str, ...] = ()      # Fedora's media packages that give way to them
    size: str = ""                      # dnf's own download and drive-space figures
    warning: str = ""
    problem: str = ""                   # why it is not offered; nothing is changed
    nothing: bool = False               # everything is already installed
    plan: tuple[tuple[str, str], ...] = ()   # what dnf said it would do, which the install is held to (exact_change)

    @property
    def summary(self) -> str:
        if self.problem: return self.problem
        if self.nothing: return "The codecs are already installed; there is nothing to do."
        text = f"{len(self.installs)} package{'s' if len(self.installs) != 1 else ''} will be installed or updated" + (f" ({self.size})" if self.size else "") + "."
        if self.replaced:
            text += (f" {len(self.replaced)} of Fedora's own media package{'s give' if len(self.replaced) != 1 else ' gives'} way to RPM Fusion's versions: "
                     f"{', '.join(self.replaced[:8])}{' and more' if len(self.replaced) > 8 else ''}.")
        return text + " Nothing else is removed."


def parse_replaced(text: str) -> list[str]:
    """The packages dnf5 lists as "replacing …" under the ones that take their place."""
    return [line.split()[1] for line in (text or "").splitlines() if line.strip().startswith("replacing ") and len(line.split()) >= 2]


def codec_preview(sources: SoftwareSources, run: Run = _run) -> CodecPreview:
    """Asks dnf what the codec step would do, answered "no" so nothing changes (no password needed). The step is allowed to
    swap packages (--allowerasing), so it is only offered when everything that would go away is one of the media packages
    RPM Fusion replaces: never a protected package, and never anything unexpected."""
    from fnmatch import fnmatchcase
    from px_center.update_installer import parse_transaction
    command = [("--assumeno" if part == "--assumeyes" else part) for part in codec_steps(sources)[0].command if part != "pkexec"]
    command.insert(1, "--refresh")   # the same fresh lists the administrator's check reads (exact_change)
    result = _safe(run, command)
    if result is None: return CodecPreview(problem="Fedora's package tool (dnf5) is not available or took too long, so this could not be checked. Nothing was changed.")
    text = (result.stdout or "") + (result.stderr or "")
    if "Failed to resolve the transaction" in text or "Problem:" in text:
        return CodecPreview(problem="The codecs cannot be installed right now: some of the packages conflict with what is installed. This usually clears up within a day or two. Nothing was changed.")
    if "No match for argument" in text or "No match for group" in text:
        return CodecPreview(problem="The codecs were not found in the software sources that are turned on. Check that RPM Fusion is on. Nothing was changed.")
    if any(needle in text for needle in ("Failed to download metadata", "Could not resolve host", "Curl error", "Cannot download")):
        return CodecPreview(problem="The software sources could not be reached, so this could not be checked. Check the connection and try again. Nothing was changed.")
    rows = parse_transaction(text); replaced = list(dict.fromkeys(parse_replaced(text)))
    coming = [package for action, package, _version in rows if action.startswith(("Installing", "Upgrading", "Reinstalling"))]
    removed = [package for action, package, _version in rows if action.startswith(("Removing", "Replacing"))]
    lowered = [package for action, package, _version in rows if action.startswith("Downgrading")]
    if not rows and not replaced:
        if "Nothing to do" in text: return CodecPreview(nothing=True)
        return CodecPreview(problem="What installing the codecs would do could not be read, so nothing was changed. Try again.")
    # dnf's own counts must match what was understood; if its table ever changes shape, refuse rather than under-report.
    counts = {action: int(number) for action, number in re.findall(r"^\s*(Installing|Upgrading|Reinstalling|Removing|Replacing|Downgrading):\s+(\d+)\s+package", text, re.M)}
    if counts:
        if sum(counts.get(word, 0) for word in ("Installing", "Upgrading", "Reinstalling")) != len(coming) or counts.get("Downgrading", 0) != len(lowered) \
                or counts.get("Removing", 0) + counts.get("Replacing", 0) != len(set(removed) | set(replaced)):
            return CodecPreview(problem="What installing the codecs would do could not be read reliably, so nothing was changed.")
    going = list(dict.fromkeys(removed + replaced))
    needed = [package for package in going + lowered if protected_name(package)]
    if needed:
        return CodecPreview(problem=f"Installing the codecs would remove or roll back {', '.join(dict.fromkeys(needed[:4]))}{' and more' if len(set(needed)) > 4 else ''}, "
                                    "which the computer needs to start, get online, stay secure or run this app. PX-CENTER does not do that.")
    surprises = [package for package in going if not any(fnmatchcase(package, pattern) for pattern in CODEC_SWAPS)] + lowered
    if surprises:
        return CodecPreview(problem=f"Installing the codecs would also remove {', '.join(dict.fromkeys(surprises[:6]))}{' and more' if len(set(surprises)) > 6 else ''}, "
                                    "which is not one of the media packages RPM Fusion replaces. Nothing was changed.")
    if not coming: return CodecPreview(nothing=True)
    size = re.search(r"Need to download ([\d.]+ \w+)", text); extra = re.search(r"([\d.]+ \w+) extra will be used", text)
    figures = ", ".join(piece for piece in (f"{size.group(1)} to download" if size else "", f"{extra.group(1)} more on the drive" if extra else "") if piece)
    warning = "A Fedora upgrade or update that is prepared and waiting for a restart would be cancelled by this." if "pending offline transaction" in text else ""
    from px_center.exact_change import plan_of
    return CodecPreview(tuple(coming), tuple(going), figures, warning, plan=plan_of(text))


# ---- Fedora version upgrade -------------------------------------------------------------------
RELEASES_URL = "https://fedoraproject.org/releases.json"


def latest_release(text: str) -> int | None:
    """The newest final (not Beta) Fedora release in fedoraproject.org's releases.json."""
    try: rows = json.loads(text or "[]")
    except json.JSONDecodeError: return None
    versions = [int(row["version"]) for row in rows if isinstance(row, dict) and str(row.get("version", "")).isdigit()]
    return max(versions) if versions else None


def check_new_release(fetch: Callable[[str], str] | None = None) -> int | None:
    """Contacts fedoraproject.org; only on the person's request."""
    def default(url: str) -> str:
        request = urllib.request.Request(url, headers={"User-Agent": "px-center"})
        with urllib.request.urlopen(request, timeout=20) as response: return response.read().decode("utf-8")
    try: return latest_release((fetch or default)(RELEASES_URL))
    except Exception: return None  # any network or decoding failure reads as "could not reach it"; the button must come back


def upgrade_download_step(version: int) -> Step:
    return Step(f"Download Fedora {version}", ("pkexec", "dnf5", "system-upgrade", "download", f"--releasever={version}", "--assumeyes"),
                stop_on_failure=True, done=f"Fedora {version} is downloaded and ready. Nothing changes until you restart to upgrade.")


def offline_reboot_step() -> Step:
    return Step("Restart and install", ("pkexec", "dnf5", "offline", "reboot", "--assumeyes"), done="Restarting…")


def offline_cancel_step() -> Step:
    return Step("Discard prepared updates", ("pkexec", "dnf5", "offline", "clean"), done="Discarded.")


MINIMUM_BATTERY_PERCENT = 50


def power_problem(supplies: Path = Path("/sys/class/power_supply"), minimum: int = MINIMUM_BATTERY_PERCENT) -> str:
    """Why a change that must not lose power has to wait: running on battery below the minimum. "" when it may go ahead
    (plugged in, no battery, or enough charge). Used before firmware installs and restarts that install updates."""
    mains = False; charges = []
    try: entries = sorted(supplies.iterdir())
    except OSError: return ""
    for entry in entries:
        try:
            kind = (entry / "type").read_text(encoding="utf-8").strip()
            if kind in ("Mains", "USB") and (entry / "online").read_text(encoding="utf-8").strip() == "1": mains = True
            if kind == "Battery" and (entry / "scope").read_text(encoding="utf-8").strip() == "Device": continue  # a mouse or keyboard battery
        except OSError: pass
        try:
            if (entry / "type").read_text(encoding="utf-8").strip() == "Battery": charges.append(int((entry / "capacity").read_text(encoding="utf-8").strip()))
        except (OSError, ValueError): pass
    if mains or not charges or max(charges) >= minimum: return ""
    return (f"The computer is running on battery at {max(charges)}%. Plug it in first: if it loses power during this change, "
            "it may not start again. Nothing was changed.")


OFFLINE_STATE = Path("/usr/lib/sysimage/libdnf5/offline/offline-transaction-state.toml")
RPMDB = Path("/usr/lib/sysimage/rpm/rpmdb.sqlite")


def offline_pending(marker: Path = Path("/system-update"), state: Path = OFFLINE_STATE, rpmdb: Path = RPMDB) -> bool:
    """Updates are stored to install at the next restart.

    dnf5 links /system-update once that restart is scheduled; before that, GNOME Software (through
    dnf5daemon) leaves a state file saying the download is complete. dnf drops that stored transaction
    as soon as the package database changes, so a state file older than the database no longer counts."""
    return offline_state(marker, state, rpmdb) == "pending"


def offline_state(marker: Path = Path("/system-update"), state: Path = OFFLINE_STATE, rpmdb: Path = RPMDB) -> str | None:
    """"pending" while stored updates still apply, "stale" when a later package change already voided
    them (dnf keeps the file and warns about it on every change), otherwise None."""
    if marker.is_symlink() or marker.exists(): return "pending"
    try:
        if not re.search(r'^status\s*=\s*"(download-complete|ready)"', state.read_text(encoding="utf-8"), re.M): return None
        return "pending" if state.stat().st_mtime >= rpmdb.stat().st_mtime else "stale"
    except OSError:
        return None


PACKAGE_CHANGES = ("remove", "autoremove", "install", "swap", "upgrade", "distro-sync", "group", "do", "downgrade", "reinstall")


def offline_note(steps, pending: bool | str | None = None) -> str:
    """A sentence for a confirmation when this change would cancel updates prepared for the next restart.

    Any dnf transaction invalidates a stored offline transaction (GNOME Software prepares one), so the
    person should know before agreeing, not read it afterwards in dnf's output."""
    changes = any("dnf5" in step.command and any(word in step.command for word in PACKAGE_CHANGES) for step in steps)
    if not changes: return ""
    status = offline_state() if pending is None else ("pending" if pending else None) if isinstance(pending, bool) else pending
    if status == "pending":
        return " Updates are prepared to install at the next restart; this change cancels them, and they can be downloaded again from System Updates afterwards."
    if status == "stale":
        return " Updates you prepared earlier were already cancelled by a previous change, so nothing more is lost; the output will mention it. Download them again on the System Updates page afterwards."
    return ""


# ---- removing software ---------------------------------------------------------------------------
@dataclass(frozen=True)
class RemovalPreview:
    packages: tuple[str, ...]        # everything dnf would remove, the chosen package first
    freed: str                       # dnf's own "… will be freed" figure
    problem: str = ""                # dnf refused: removing it would break the system
    plan: tuple[tuple[str, str], ...] = ()   # what dnf said it would do, which the removal is held to (exact_change)


# Packages a computer needs to start, log in, get online, stay secure, install software, or run this app. dnf protects
# only a handful itself (and fewer on other Fedora editions), so the app refuses these on its own, both when one is
# chosen and when removing something else would take one away. Patterns are shell-style, matched on the package name.
PROTECTED_PACKAGES = (
    # starting the computer
    "kernel", "kernel-core", "kernel-modules*", "dracut*", "grub2*", "shim*", "efibootmgr", "grubby", "systemd*", "linux-firmware*", "*-firmware",
    "microcode_ctl", "plymouth*",
    # the base system and signing in
    "glibc*", "bash", "coreutils*", "util-linux*", "filesystem", "setup", "basesystem", "fedora-release*", "pam", "shadow-utils", "sudo", "polkit*",
    "dbus*", "openssl-libs", "ca-certificates",
    # installing and updating software
    "dnf5*", "libdnf5*", "rpm", "rpm-libs", "rpm-build-libs", "rpm-sign-libs", "flatpak", "fwupd",
    # the network
    "NetworkManager*", "wpa_supplicant", "iwd",
    # drives and file systems
    "lvm2*", "device-mapper*", "btrfs-progs", "e2fsprogs*", "xfsprogs", "cryptsetup*", "dosfstools", "udisks2",
    # security
    "selinux-policy*", "policycoreutils*", "libselinux*", "audit*", "firewalld",
    # the desktop, graphics and sound
    "gdm", "sddm", "lightdm", "gnome-shell", "gnome-session*", "mutter*", "plasma-workspace*", "kwin*", "xorg-x11-server-Xwayland",
    "mesa-dri-drivers", "mesa-libGL*", "mesa-libEGL*", "mesa-libgbm", "pipewire", "pipewire-libs", "wireplumber*",
    # what this app itself runs on
    "python3", "python3-libs", "python3-gobject*", "gtk4", "libadwaita", "px-center",
)
MAX_DEPENDENTS = 30   # removing more packages than this at once is not something to agree to from a one-line summary
PACKAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+~^:-]*")   # never an option ("--installroot=…") or anything a shell or dnf could read differently


def protected_name(package: str, allow: tuple[str, ...] = ()) -> bool:
    from fnmatch import fnmatchcase
    if any(fnmatchcase(package, pattern) for pattern in allow): return False
    return any(fnmatchcase(package, pattern) for pattern in PROTECTED_PACKAGES)


def removal_preview(names, run: Run = _run, allow: tuple[str, ...] = ()) -> RemovalPreview:
    """What 'dnf5 remove' would take away, answered "no" so nothing changes (no password needed).

    allow: name patterns exempt from PROTECTED_PACKAGES, for the one cleanup that knows better (older kernels,
    where the running, the newest and a fallback kernel are kept by construction)."""
    from px_center.update_installer import parse_transaction
    names = [names] if isinstance(names, str) else list(names)
    if not names or not all(isinstance(name, str) and PACKAGE_NAME.fullmatch(name) for name in names):
        return RemovalPreview((), "", "This is not a package name PX-CENTER can remove safely, so nothing was changed.")
    result = _safe(run, ["dnf5", "remove", "--assumeno", *names])
    text = ((result.stdout or "") + (result.stderr or "")) if result else ""
    if "conflicting requests" in text or "problem with installed package" in text or "protected" in text.lower():
        return RemovalPreview((), "", "Fedora refuses: other parts of the system need it, so removing it would break them.")
    if "No packages to remove" in text or "No match for argument" in text:
        return RemovalPreview((), "", "It is not installed as a package, so there is nothing to remove.")
    if result is None: return RemovalPreview((), "", "Fedora's package tool (dnf5) is not available, so this could not be checked and nothing was changed.")
    if "Removing:" not in text: return RemovalPreview((), "", "There is nothing to remove.")
    def chosen(package: str, version: str) -> bool:  # a name may be given alone or with its version and architecture
        return any(name == package or name.startswith(f"{package}-{version}") for name in names)
    removed = [(package, version) for action, package, version in parse_transaction(text) if action.startswith("Removing")]
    # dnf's own count must match the rows that were understood; if its table ever changes shape, refuse rather than under-report.
    counted = re.search(r"^\s*Removing:\s+(\d+)\s+package", text, re.M)
    if not removed or (counted and int(counted.group(1)) != len(removed)):
        return RemovalPreview((), "", "The list of what would be removed could not be read reliably, so nothing was changed.")
    needed = [package for package, _version in removed if protected_name(package, allow)]
    if needed:
        return RemovalPreview((), "", f"This would remove {', '.join(dict.fromkeys(needed[:4]))}{' and more' if len(set(needed)) > 4 else ''}, "
                              "which the computer needs to start, get online, stay secure or run this app. PX-CENTER does not remove it.")
    rows = [package for package, version in removed if not chosen(package, version)]
    if len(rows) > MAX_DEPENDENTS:
        return RemovalPreview((), "", f"This would also remove {len(rows)} other packages, too many to review safely here. Nothing was changed.")
    freed = re.search(r"([\d.]+ \w+) will be freed", text)
    from px_center.exact_change import plan_of
    return RemovalPreview(tuple(dict.fromkeys(names + rows)), freed.group(1) if freed else "", plan=plan_of(text))


MAX_UNDO = 60   # undoing a change that touches more packages than this is not something to review in a dialog
UNDO_WORDS = {"Installing": "Install again", "Removing": "Remove", "Downgrading": "Go back to", "Upgrading": "Update to", "Reinstalling": "Install again"}


@dataclass(frozen=True)
class UndoPreview:
    actions: tuple[tuple[str, str, str], ...] = ()   # (what happens in words, package, version)
    problem: str = ""                                 # why it cannot be undone; nothing is offered then
    warning: str = ""                                 # something else the undo would cancel
    plan: tuple[tuple[str, str], ...] = ()            # what dnf said it would do, which the undo is held to (exact_change)


def undo_preview(transaction_id: int, run: Run = _run) -> UndoPreview:
    """What undoing one recorded package change would do, answered "no" so nothing changes (no password needed).
    It asks Fedora's servers what is still offered, because going back needs the older versions to still exist there."""
    from px_center.update_installer import parse_transaction
    if not isinstance(transaction_id, int) or isinstance(transaction_id, bool) or transaction_id <= 0:
        return UndoPreview(problem="This change has no number in the history, so it cannot be undone from here.")
    result = _safe(run, ["dnf5", "--refresh", "history", "undo", str(transaction_id), "--assumeno"])   # fresh lists, as the administrator's check reads (exact_change)
    if result is None: return UndoPreview(problem="Fedora's package tool (dnf5) is not available or took too long, so this could not be checked. Nothing was changed.")
    text = (result.stdout or "") + (result.stderr or "")
    if "Failed to resolve the transaction" in text or "no match for" in text:
        return UndoPreview(problem="This change can no longer be undone: it replaced older versions that Fedora's servers no longer offer. Nothing was changed.")
    if "No matching transaction ID" in text: return UndoPreview(problem="This change is no longer in the history, so it cannot be undone.")
    rows = [(action.split()[0], package, version) for action, package, version in parse_transaction(text) if action.split()[0] in UNDO_WORDS]
    if not rows: return UndoPreview(problem="Undoing this would change nothing: the computer is already as it was before it.")
    # dnf's own counts must match the rows that were understood; if its table ever changes shape, refuse rather than under-report.
    counted = sum(int(number) for _action, number in re.findall(r"^\s*(Installing|Upgrading|Removing|Downgrading|Reinstalling):\s+(\d+)\s+package", text, re.M))
    if counted and counted != len(rows):
        return UndoPreview(problem="What undoing this would do could not be read reliably, so nothing was changed.")
    needed = [package for action, package, _version in rows if action in ("Removing", "Downgrading") and protected_name(package)]
    if needed:
        return UndoPreview(problem=f"Undoing this would remove or roll back {', '.join(dict.fromkeys(needed[:4]))}{' and more' if len(set(needed)) > 4 else ''}, "
                                   "which the computer needs to start, get online, stay secure or run this app. PX-CENTER does not do that.")
    if len(rows) > MAX_UNDO:
        return UndoPreview(problem=f"Undoing this would change {len(rows)} packages, too many to review safely here. Nothing was changed.")
    warning = "A Fedora upgrade or update that is prepared and waiting for a restart would be cancelled by this." if "pending offline transaction" in text else ""
    from px_center.exact_change import plan_of
    return UndoPreview(tuple((UNDO_WORDS[action], package, version) for action, package, version in rows), warning=warning, plan=plan_of(text))


def undo_step(transaction_id: int) -> Step:
    if not isinstance(transaction_id, int) or isinstance(transaction_id, bool) or transaction_id <= 0: raise ValueError("not a change number")
    return Step("Undo the change", ("pkexec", "dnf5", "history", "undo", str(transaction_id), "--assumeyes"), done="Undone.")


def undo_summary(preview: UndoPreview, limit: int = 12) -> str:
    """The preview as the lines a confirmation shows: one per package, the rest counted."""
    lines = [f"• {what} {package}" + (f" {version}" if what in ("Go back to", "Update to") else "") for what, package, version in preview.actions[:limit]]
    if len(preview.actions) > limit: lines.append(f"• and {len(preview.actions) - limit} more")
    return "\n".join(lines)


def package_removal_step(name: str) -> Step:
    return Step(f"Remove {name}", ("pkexec", "dnf5", "remove", "--assumeyes", name), done="Removed.")


def flatpak_removal_step(app_id: str, scope: str | None) -> Step:
    installation = "--user" if (scope or "").lower().startswith("user") else "--system"
    return Step(f"Remove {app_id}", ("flatpak", "uninstall", installation, "--noninteractive", "--assumeyes", app_id), done="Removed. Its settings and data in your home folder are kept.")


def desktop_owner(desktop_id: str, run: Run = _run) -> str | None:
    """The package that installed a launcher, if any."""
    for folder in ("/usr/share/applications", "/usr/local/share/applications"):
        path = Path(folder) / f"{desktop_id}.desktop"
        if path.exists():
            result = _safe(run, ["rpm", "-qf", "--qf", "%{NAME}", str(path)])
            if result and result.returncode == 0 and result.stdout.strip() and " " not in result.stdout.strip(): return result.stdout.strip()
    return None
