"""Package work that is running on this computer but was not started by this app.

A terminal, another program or the desktop's own software centre can be installing or updating packages while this
app is open. Two package transactions cannot run together: a second one waits behind the first or fails, and a list of
"available updates" read meanwhile is already out of date. So the app looks, without a password, for such work, says
so, and holds its own changes back until it has ended.

Three places are looked at:
- the programs that are running (/proc): dnf, rpm, flatpak and the like, with a command that changes something;
- the lock rpm holds while a transaction is being applied, whoever asked for it (this also catches the desktop's
  software centre and other services, which do the work inside a process that is always there);
- PackageKit's own list of transactions, when PackageKit is running.

Commands that only read (a search, a list, a check for updates, anything with --assumeno) are not package work."""
from __future__ import annotations

import fcntl
import os
import struct
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

RPM_LOCKS = (Path("/usr/lib/sysimage/rpm/.rpm.lock"), Path("/var/lib/rpm/.rpm.lock"))
# dnf's own lock on the list of installed packages. Every dnf command that reads that list holds it for reading; a command
# that may change packages holds it for writing from its start to its end, download included. While it is held for
# writing, a read does not fail: it waits, for as long as the other command takes.
DNF_LOCK = Path("/var/lib/dnf/system-repo.lock")
LOCKS = (DNF_LOCK, *RPM_LOCKS)
DNF_QUICK = {"repolist", "repo", "repoinfo", "history", "clean", "config-manager", "copr", "versionlock", "help"}   # dnf commands that never load the package list
WRAPPERS = {"sudo", "pkexec", "su", "doas", "run0", "nice", "ionice", "env", "time", "stdbuf", "script"}
NEVER = {"--assumeno", "--help", "-h", "--version", "--no-deploy"}   # with one of these the command changes nothing
DNF_NAMES = {"dnf5", "dnf", "dnf-3", "dnf4", "yum", "microdnf"}
DNF_VERBS = {"install": "installing packages", "upgrade": "updating packages", "update": "updating packages", "up": "updating packages",
             "distro-sync": "updating packages", "dsync": "updating packages", "remove": "removing packages", "erase": "removing packages", "rm": "removing packages",
             "autoremove": "removing packages", "reinstall": "reinstalling packages", "downgrade": "changing packages", "swap": "changing packages",
             "do": "changing packages", "builddep": "installing packages", "replay": "changing packages", "in": "installing packages",
             "system-upgrade": "preparing a new Fedora version", "localinstall": "installing packages"}
DNF_READS = {"search", "list", "info", "repoquery", "check-upgrade", "check-update", "check", "makecache", "repolist", "repo", "repoinfo", "provides", "whatprovides",
             "advisory", "updateinfo", "clean", "leaves", "versionlock", "config-manager", "copr", "download", "needs-restarting", "deplist", "help", "mark"}
DNF_SECOND = {"history": {"undo", "redo", "rollback", "replay"}, "group": {"install", "remove", "upgrade"}, "environment": {"install", "remove", "upgrade"},
              "module": {"install", "remove", "enable", "disable", "reset", "switch-to"}, "offline": {"reboot"}, "offline-upgrade": {"download", "reboot"},
              "offline-distrosync": {"download", "reboot"}}
FLATPAK_VERBS = {"install": "installing a Flatpak app", "update": "updating Flatpak apps", "upgrade": "updating Flatpak apps",
                 "uninstall": "removing a Flatpak app", "remove": "removing a Flatpak app", "repair": "repairing Flatpak apps"}
PKCON_VERBS = {"install": "installing packages", "install-local": "installing packages", "remove": "removing packages", "update": "updating packages",
               "upgrade-system": "updating packages", "repair": "repairing packages"}
OSTREE_VERBS = {"upgrade": "updating the system", "update": "updating the system", "install": "installing packages", "uninstall": "removing packages",
                "rebase": "changing the system version", "deploy": "changing the system version", "rollback": "changing the system version"}
# PackageKit's numbers for the kinds of transaction that change the system (install files, install, remove, update, repair, upgrade).
PACKAGEKIT_CHANGING = {10: "installing packages", 11: "installing packages", 14: "removing packages", 22: "updating packages", 29: "repairing packages", 33: "updating the system"}


@dataclass(frozen=True)
class OutsideChange:
    tool: str                 # the program doing it ("dnf5", "flatpak", "PackageKit")
    what: str                 # in words ("updating packages")
    pid: int | None
    started: datetime | None

    @property
    def text(self) -> str:
        """For the middle of a sentence ("Another change is still running: …")."""
        since = f", started at {self.started:%H:%M}" if self.started is not None else ""
        return f"{self.tool} is {self.what}{since}, outside this app"

    @property
    def sentence(self) -> str:
        """A whole sentence for a banner. The program's name is not put first: "Dnf5" is not its name."""
        since = f", started at {self.started:%H:%M}" if self.started is not None else ""
        return f"Package work is running outside this app: {self.tool} is {self.what}{since}."

    @property
    def short(self) -> str:
        """For the phone, where there is room for a few words."""
        return f"Outside the app: {self.tool} is {self.what}"


def _words(arguments: list[str]) -> list[str]:
    """The arguments that are not options: the command and what follows it."""
    return [part for part in arguments if part and not part.startswith("-")]


def classify(argv: list[str]) -> tuple[str, str] | None:
    """(program, what it is doing) when a command line is package work that changes the system; None otherwise."""
    argv = [part for part in argv if part]
    while argv and (os.path.basename(argv[0]) in WRAPPERS or os.path.basename(argv[0]).startswith("python")):
        wrapper = os.path.basename(argv[0]); argv = argv[1:]
        if wrapper in WRAPPERS:   # their own options, and VAR=value for env, come before the real command
            while argv and (argv[0].startswith("-") or (wrapper == "env" and "=" in argv[0])): argv = argv[1:]
    if not argv: return None
    name = os.path.basename(argv[0]); rest = argv[1:]
    if any(part in NEVER for part in rest): return None
    words = _words(rest)
    if name in DNF_NAMES:
        # The command is the first word dnf knows. An option's value can stand before it ("--releasever 46 upgrade", "--repo x install").
        known = [index for index, word in enumerate(words[:4]) if word in DNF_VERBS or word in DNF_SECOND or word in DNF_READS]
        if not known: return None
        verb = words[known[0]]; after = words[known[0] + 1:]
        if verb in DNF_READS: return None
        if verb in DNF_SECOND: return (name, "changing packages") if after and after[0] in DNF_SECOND[verb] else None
        if verb == "system-upgrade" and (not after or after[0] not in ("download", "reboot")): return None
        return name, DNF_VERBS[verb]
    if name == "rpm":
        long_ones = {"--install": "installing packages", "--upgrade": "updating packages", "--freshen": "updating packages", "--erase": "removing packages",
                     "--reinstall": "reinstalling packages", "--rebuilddb": "rebuilding the package database", "--import": "adding a signing key"}
        for part in rest:
            if part in long_ones: return name, long_ones[part]
            if part.startswith("-") and not part.startswith("--") and len(part) > 1 and part[1] in "iUeF" and not set(part) & set("qV"):
                return name, {"i": "installing packages", "U": "updating packages", "F": "updating packages", "e": "removing packages"}[part[1]]
        return None
    if name == "flatpak":
        if "--appstream" in rest: return None   # only the app catalogue is refreshed
        return (name, FLATPAK_VERBS[words[0]]) if words and words[0] in FLATPAK_VERBS else None
    if name == "pkcon": return (name, PKCON_VERBS[words[0]]) if words and words[0] in PKCON_VERBS else None
    if name == "rpm-ostree": return (name, OSTREE_VERBS[words[0]]) if words and words[0] in OSTREE_VERBS else None
    return None


def _stat(pid: int, proc: Path) -> tuple[int, int] | None:
    """(parent, start in clock ticks since the computer started); None when there is no such running process."""
    try: text = (proc / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError): return None
    fields = text.rpartition(")")[2].split()
    if len(fields) <= 19 or fields[0] == "Z": return None
    try: return int(fields[1]), int(fields[19])
    except ValueError: return None


def _boot_time(proc: Path) -> float | None:
    try:
        for line in (proc / "stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "): return float(line.split()[1])
    except (OSError, ValueError, IndexError): pass
    return None


def _started(ticks: int | None, proc: Path) -> datetime | None:
    boot = _boot_time(proc)
    if boot is None or ticks is None: return None
    try: return datetime.fromtimestamp(boot + ticks / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, OverflowError): return None


def _descends(pid: int, own: set[int], proc: Path) -> bool:
    """True when the process is one of ours or was started, however indirectly, by one of ours."""
    seen = 0
    while pid > 1 and seen < 64:
        if pid in own: return True
        stat = _stat(pid, proc)
        if stat is None: return False
        pid = stat[0]; seen += 1
    return False


def _our_step(pid: int, proc: Path) -> bool:
    """True for a process inside a system service this app started for an administrator step: there it no longer
    descends from the app (the service manager started it), and it goes on after the app or the session has ended."""
    try: text = (proc / str(pid) / "cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError: return False
    return any(line.rpartition(":")[2].rsplit("/", 1)[-1].startswith("px-center-step-") for line in text.splitlines())


ROOT_ONLY = DNF_NAMES | {"rpm", "rpm-ostree"}   # these can change this computer's packages only as the administrator
CONTAINER_MARKS = ("libpod-", "docker-", "crio-", "/lxc", "machine-", "containerd")


def _in_container(pid: int, tool: str, proc: Path) -> bool:
    """True when the program works on a container's own files (podman, distrobox, toolbox, docker), not on this computer's.
    Such a program is listed in /proc like any other, with the same command line. Three signs, any of which settles it:
    - dnf and rpm can change this computer only as the real administrator; inside a container started by a person, the
      container's "administrator" is that person outside it;
    - it sees a different set of mounted folders than this app does (the kernel says so for the person's own programs);
    - it belongs to a container's group of processes."""
    folder = proc / str(pid)
    if tool in ROOT_ONLY:
        try:
            owner = next((line.split()[1] for line in (folder / "status").read_text(encoding="utf-8", errors="replace").splitlines() if line.startswith("Uid:")), None)
            if owner is not None and owner != "0": return True
        except (OSError, IndexError): pass
    try:
        if os.readlink(folder / "ns" / "mnt") != os.readlink(proc / "self" / "ns" / "mnt"): return True
    except OSError: pass   # another user's program: the kernel does not say, and the other two signs decide
    try: return any(mark in (folder / "cgroup").read_text(encoding="utf-8", errors="replace") for mark in CONTAINER_MARKS)
    except OSError: return False


def lock_holder(paths=LOCKS) -> int | None:
    """The process that holds a package lock for writing right now, or None: dnf's lock on the package list (held by any
    dnf command that may change packages, for its whole run) or rpm's (held while a transaction is applied, whoever asked
    for it). Asks the kernel; asking needs no rights and takes no lock. Programs that only read do not count."""
    for path in paths:
        try: handle = os.open(path, os.O_RDONLY)
        except OSError: continue
        try:
            answer = fcntl.fcntl(handle, fcntl.F_GETLK, struct.pack("hhqqi", fcntl.F_RDLCK, os.SEEK_SET, 0, 0, 0))
            kind, _whence, _start, _length, pid = struct.unpack("hhqqi", answer)
            if kind != fcntl.F_UNLCK and pid > 0: return pid
        except (OSError, struct.error): pass
        finally: os.close(handle)
    return None


class PackagesBusy(subprocess.TimeoutExpired):
    """A read of the package list was not started, because another program holds the list for writing and the read would
    only wait behind it. A kind of timing out, so code that already copes with a read that took too long copes with this."""


def read_would_wait(arguments: list[str], holder=None) -> bool:
    """True for a dnf command that loads the package list while another program holds that list for writing."""
    if not arguments or os.path.basename(arguments[0]) not in DNF_NAMES: return False
    words = _words(arguments[1:])
    if words and words[0] in DNF_QUICK: return False
    return (holder or lock_holder)() is not None


def hold_back(arguments: list[str]) -> None:
    """Called by the app's real runners just before they start a command: raises instead of starting a read that would wait."""
    if read_would_wait(arguments): raise PackagesBusy(arguments, 0)


def _packagekit(run) -> str | None:
    """What PackageKit is changing right now, in words; None when it is idle or only reading."""
    base = ["gdbus", "call", "--system", "--timeout", "2", "--dest", "org.freedesktop.PackageKit"]
    try:
        listed = run(base + ["--object-path", "/org/freedesktop/PackageKit", "--method", "org.freedesktop.PackageKit.GetTransactionList"], text=True, capture_output=True, timeout=3, check=False)
        if listed.returncode != 0: return None
        import re
        for path in re.findall(r"'(/[A-Za-z0-9_/]+)'", listed.stdout):
            role = run(base + ["--object-path", path, "--method", "org.freedesktop.DBus.Properties.Get", "org.freedesktop.PackageKit.Transaction", "Role"], text=True, capture_output=True, timeout=3, check=False)
            found = re.search(r"uint32 (\d+)", role.stdout or "")
            if role.returncode == 0 and found and int(found.group(1)) in PACKAGEKIT_CHANGING: return PACKAGEKIT_CHANGING[int(found.group(1))]
    except (OSError, subprocess.SubprocessError, ValueError): return None
    return None


def find(proc: Path = Path("/proc"), own: set[int] | None = None, locks=LOCKS, run=subprocess.run) -> OutsideChange | None:
    """The package work running now that this app did not start, or None. ``own`` are processes of this app (itself, and
    the step it recorded as running): they and everything they started are left out."""
    proc = Path(proc); own = set(own or ())
    packagekit = False; found: OutsideChange | None = None
    try: entries = [entry for entry in os.listdir(proc) if entry.isdigit()]
    except OSError: entries = []
    for entry in sorted(entries, key=int):
        pid = int(entry)
        try: raw = (proc / entry / "cmdline").read_bytes()
        except OSError: continue
        if not raw: continue
        argv = raw.rstrip(b"\0").decode("utf-8", "replace").split("\0")
        if os.path.basename(argv[0]) == "packagekitd": packagekit = True; continue
        kind = classify(argv)
        if kind is None or os.path.basename(argv[0]) in WRAPPERS or _descends(pid, own, proc) or _our_step(pid, proc) or _in_container(pid, kind[0], proc): continue
        stat = _stat(pid, proc)
        if stat is None: continue
        found = OutsideChange(kind[0], kind[1], pid, _started(stat[1], proc)); break
    if found is not None: return found
    holder = lock_holder(locks)
    if holder is not None and not _descends(holder, own, proc) and not _our_step(holder, proc):
        try: name = (proc / str(holder) / "comm").read_text(encoding="utf-8").strip()
        except OSError: name = "A program"
        stat = _stat(holder, proc)
        long_lived = name in ("packagekitd", "dnf5daemon-server")   # always running: when they started says nothing about this change
        return OutsideChange({"packagekitd": "The software centre (PackageKit)", "dnf5daemon-server": "The software centre (dnf5 service)"}.get(name, name),
                             "changing packages", holder, None if long_lived or stat is None else _started(stat[1], proc))
    if packagekit:
        what = _packagekit(run)
        if what is not None: return OutsideChange("The software centre (PackageKit)", what, None, None)
    return None
