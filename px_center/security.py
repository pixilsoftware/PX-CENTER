"""Security at a glance: the firewall, SELinux, Secure Boot, drive encryption, the screen lock and the accounts (GTK-free).

Everything here is read without a password. The only changes offered are to the firewall: turning it on, and
allowing or blocking one well-known kind of incoming connection. Each is one fixed command with a name taken from
a short list, shown to the person first, and the system asks for the password. The firewall is never turned off
from here, and the connection the computer needs to get a network address is never blocked.
"""
from __future__ import annotations

from dataclasses import dataclass
import getpass
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from typing import Callable
import xml.etree.ElementTree as ElementTree

from px_center.update_installer import Step

GOOD, ATTENTION, INFO, UNKNOWN = "good", "attention", "info", "unknown"
ZONE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,40}")
ADMIN_GROUPS = ("wheel", "sudo", "admin")
SERVICE_FOLDERS = (Path("/etc/firewalld/services"), Path("/usr/lib/firewalld/services"))
# Incoming connections a person may want to allow or block: firewalld's name -> (what it is, what allowing it means).
SERVICES = {
    "ssh": ("Remote login (SSH)", "Lets you, or anyone who has your password or key, log in to this computer from another one."),
    "samba": ("Sharing folders with other computers", "Lets other computers on the network open the folders this computer shares (Windows file sharing)."),
    "nfs": ("Sharing folders with Linux computers (NFS)", "Lets other computers on the network open folders this computer shares with NFS."),
    "ipp": ("Sharing this computer's printer", "Lets other computers on the network print through a printer connected to this one."),
    "http": ("A website on this computer (HTTP)", "Lets other computers open a website that a program on this computer serves."),
    "https": ("A secure website on this computer (HTTPS)", "Lets other computers open a secure website that a program on this computer serves."),
    "rdp": ("Remote desktop (RDP)", "Lets another computer see and control this desktop, once remote desktop is turned on in the system settings."),
    "vnc-server": ("Screen sharing (VNC)", "Lets another computer see and control this desktop through VNC."),
    "kdeconnect": ("Phone link (KDE Connect, GSConnect)", "Lets your phone find this computer to share notifications and files."),
    "mdns": ("Being found by name on the local network", "Lets devices on the same network find this computer and its shared printers by name."),
}
# Allowed by default and needed, or only used for looking outwards: explained, never offered for blocking.
OTHER_SERVICES = {
    "dhcpv6-client": "Getting a network address (needed to stay online)",
    "samba-client": "Finding shared folders on the network",
    "ipp-client": "Finding printers on the network",
}

Run = Callable[[list[str]], subprocess.CompletedProcess]


def _run(arguments: list[str], timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, text=True, capture_output=True, timeout=timeout, check=False, env={**os.environ, "LC_ALL": "C.UTF-8"})


def _answer(run: Run, arguments: list[str]) -> tuple[int, str] | None:
    """(exit code, output) of a read-only command, or None when it is not installed or did not answer."""
    try: result = run(arguments)
    except (OSError, subprocess.TimeoutExpired): return None
    return result.returncode, (result.stdout or "").strip()


# ---- accounts ----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Account:
    name: str
    full_name: str
    administrator: bool      # may install software and change system settings
    current: bool            # the account using the app now

    @property
    def label(self) -> str:
        return (self.full_name or self.name) + (" (you)" if self.current else "")


def read_accounts(passwd: Path = Path("/etc/passwd"), group: Path = Path("/etc/group"), current: str | None = None) -> tuple[Account, ...]:
    """The people's accounts on this computer (not the system's own), and which of them are administrators."""
    try: current = getpass.getuser() if current is None else current
    except Exception: current = ""
    admins: set[str] = set(); admin_gids: set[str] = set()
    try:
        for line in group.read_text(encoding="utf-8", errors="replace").splitlines():
            fields = line.split(":")
            if len(fields) >= 4 and fields[0] in ADMIN_GROUPS: admin_gids.add(fields[2]); admins.update(member for member in fields[3].split(",") if member)
    except OSError: pass
    accounts = []
    try: lines = passwd.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError: return ()
    for line in lines:
        fields = line.split(":")
        if len(fields) < 7 or not fields[2].isdigit(): continue
        name, uid, gid, gecos, shell = fields[0], int(fields[2]), fields[3], fields[4], fields[6]
        if not 1000 <= uid < 60000 or shell.rsplit("/", 1)[-1] in ("nologin", "false"): continue
        accounts.append(Account(name, gecos.split(",")[0].strip(), name in admins or gid in admin_gids, name == current))
    return tuple(sorted(accounts, key=lambda account: (not account.current, account.name)))


# ---- firewall ----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Firewall:
    installed: bool
    running: bool = False
    at_startup: bool = False
    zone: str = ""
    services: tuple[str, ...] = ()        # the kinds of incoming connection that are allowed, by firewalld's names
    ports: tuple[str, ...] = ()           # single ports and ranges allowed besides ("1025-65535/tcp")


def read_firewall(run: Run = _run) -> Firewall:
    state = _answer(run, ["firewall-cmd", "--state"])
    if state is None: return Firewall(False)
    startup = _answer(run, ["systemctl", "is-enabled", "firewalld.service"])
    at_startup = startup is not None and startup[1].splitlines()[:1] == ["enabled"]
    if state[0] != 0 or state[1] != "running": return Firewall(True, False, at_startup)
    zone = _answer(run, ["firewall-cmd", "--get-default-zone"])
    name = zone[1] if zone and zone[0] == 0 and ZONE.fullmatch(zone[1]) else ""
    if not name: return Firewall(True, True, at_startup)
    services = _answer(run, ["firewall-cmd", f"--zone={name}", "--list-services"]); ports = _answer(run, ["firewall-cmd", f"--zone={name}", "--list-ports"])
    return Firewall(True, True, at_startup, name, tuple(services[1].split()) if services and services[0] == 0 else (), tuple(ports[1].split()) if ports and ports[0] == 0 else ())


def service_ports(name: str, folders: tuple[Path, ...] = SERVICE_FOLDERS) -> tuple[str, ...]:
    """The ports one firewalld service uses ("22/tcp"), from its definition file; empty when it has none or is unknown."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name): return ()
    for folder in folders:
        try: root = ElementTree.parse(folder / f"{name}.xml").getroot()
        except (OSError, ElementTree.ParseError): continue
        return tuple(f"{port.get('port')}/{port.get('protocol')}" for port in root.findall("port") if port.get("port") and port.get("protocol"))
    return ()


def _span(text: str) -> tuple[int, int, str] | None:
    match = re.fullmatch(r"(\d+)(?:-(\d+))?/(\w+)", text)
    return (int(match.group(1)), int(match.group(2) or match.group(1)), match.group(3)) if match else None


def already_open(ports: tuple[str, ...], open_ports: tuple[str, ...]) -> bool:
    """True when every port of a service lies inside a port range that is open anyway, so allowing or blocking the
    service by name would change nothing (Fedora Workstation opens every port from 1025 up by default)."""
    wanted = [_span(port) for port in ports]; opened = [span for span in (_span(port) for port in open_ports) if span]
    if not wanted or any(span is None for span in wanted): return False
    return all(any(low >= first and high <= last and protocol == kind for first, last, kind in opened) for low, high, protocol in wanted)


def firewall_steps(zone: str, service: str, allow: bool) -> list[Step]:
    """The commands that allow or block one kind of incoming connection, for good. Raises ValueError for anything not on the list."""
    if service not in SERVICES or not ZONE.fullmatch(zone): raise ValueError("not a connection that can be changed here")
    title = SERVICES[service][0]
    # One password for both: the rule now (runtime) and for good (permanent). No "--reload", which would also drop rules
    # that other programs added for now only. Through pkexec, so a refused password is recognised like everywhere else.
    word = shlex.quote(("--add-service=" if allow else "--remove-service=") + service); where = shlex.quote(f"--zone={zone}")
    script = f"/usr/bin/firewall-cmd {where} {word} && /usr/bin/firewall-cmd --permanent {where} {word}"
    return [Step(f"{'Allow' if allow else 'Block'}: {title}", ("pkexec", "/usr/bin/sh", "-c", script), stop_on_failure=True,
                 done="Saved: the firewall uses it now and after every restart.")]


def firewall_on_step() -> Step:
    return Step("Turn the firewall on", ("pkexec", "systemctl", "enable", "--now", "firewalld.service"), done="The firewall is on and starts with the computer.")


# ---- the other readings ------------------------------------------------------------------------------
def selinux_mode(enforce: Path = Path("/sys/fs/selinux/enforce"), config: Path = Path("/etc/selinux/config")) -> str | None:
    """"Enforcing", "Permissive" or "Disabled"; None on a system that does not use SELinux."""
    try: return "Enforcing" if enforce.read_text().strip() == "1" else "Permissive"
    except OSError: pass
    return "Disabled" if config.is_file() else None


def secure_boot(efi: Path = Path("/sys/firmware/efi")) -> bool | None:
    """True on, False off, None when it does not apply (the computer starts the old way) or cannot be read."""
    if not efi.is_dir(): return None
    try:
        variable = next(path for path in (efi / "efivars").iterdir() if path.name.startswith("SecureBoot-"))
        return variable.read_bytes()[-1] == 1
    except (OSError, StopIteration, IndexError):
        return None


def system_encrypted(run: Run = _run) -> bool | None:
    """Whether the drive holding the system is encrypted (LUKS); None when the drives could not be listed."""
    answer = _answer(run, ["lsblk", "--json", "--output", "NAME,TYPE,FSTYPE,MOUNTPOINTS"])
    if answer is None or answer[0] != 0: return None
    try: devices = json.loads(answer[1]).get("blockdevices", [])
    except (ValueError, AttributeError): return None
    def walk(node: dict, inside: bool) -> bool | None:
        inside = inside or node.get("type") == "crypt" or node.get("fstype") == "crypto_LUKS"
        if "/" in [point for point in (node.get("mountpoints") or [node.get("mountpoint")]) if point]: return inside
        for child in node.get("children") or []:
            found = walk(child, inside)
            if found is not None: return found
        return None
    for device in devices if isinstance(devices, list) else []:
        found = walk(device, False)
        if found is not None: return found
    return None


def screen_lock(run: Run = _run) -> tuple[bool, int] | None:
    """(the screen locks by itself, seconds of no use before the screen turns off; 0 = never), on GNOME; None elsewhere."""
    lock = _answer(run, ["gsettings", "get", "org.gnome.desktop.screensaver", "lock-enabled"]); idle = _answer(run, ["gsettings", "get", "org.gnome.desktop.session", "idle-delay"])
    if not lock or lock[0] != 0 or not idle or idle[0] != 0: return None
    seconds = re.search(r"(\d+)\s*$", idle[1])
    return lock[1] == "true", int(seconds.group(1)) if seconds else 0


def security_updates(state_folder: Path) -> tuple[int, str] | None:
    """(security updates waiting, when that was checked) from the last update check this app made; None when it never checked."""
    try: summary = json.loads((state_folder / "updates.json").read_text(encoding="utf-8"))
    except (OSError, ValueError): return None
    if not isinstance(summary, dict) or not isinstance(summary.get("security"), int): return None
    return summary["security"], str(summary.get("checked_at", "")).replace("T", " at ")


# ---- the overview ------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Check:
    key: str
    title: str
    state: str          # GOOD, ATTENTION, INFO (a fact to know, nothing wrong) or UNKNOWN
    headline: str       # the answer in one sentence
    detail: str = ""    # what it means
    page: str = ""      # the page of this app that helps
    fix: str = ""       # "firewall-on": the one fix offered from the overview


@dataclass(frozen=True)
class Snapshot:
    checks: tuple[Check, ...]
    firewall: Firewall
    accounts: tuple[Account, ...]


def firewall_check(firewall: Firewall) -> Check:
    if not firewall.installed:
        return Check("firewall", "Firewall", UNKNOWN, "No firewall that this app knows (firewalld) is installed.", "Another firewall may still be in use; this app cannot see it.")
    if not firewall.running:
        return Check("firewall", "Firewall", ATTENTION, "The firewall is off.", "Programs on this computer can be reached from the network without any filter."
                     + ("" if firewall.at_startup else " It is also not set to start with the computer."), fix="firewall-on")
    wide = [port for port in firewall.ports if (_span(port) or (0, 0, ""))[1] - (_span(port) or (0, 0, ""))[0] >= 1000]
    detail = "Connections that were not asked for are filtered." + (" Ports 1025 and up are open, which is this system's default so apps work without setup: "
              "a program you run can be reached on those ports from the same network." if wide else "")
    return Check("firewall", "Firewall", GOOD, "The firewall is on" + ("." if firewall.at_startup else ", but it is not set to start with the computer."), detail)


def checks_from(firewall: Firewall, mode: str | None, boot: bool | None, encrypted: bool | None, lock: tuple[bool, int] | None,
                updates: tuple[int, str] | None, accounts: tuple[Account, ...]) -> tuple[Check, ...]:
    checks = [firewall_check(firewall)]
    if updates is not None:
        count, when = updates
        checks.append(Check("updates", "Security updates", ATTENTION if count else GOOD,
                            f"{count} security update{'s' if count != 1 else ''} waiting." if count else "No security updates are waiting.",
                            f"Checked {when}." + (" Install them from System Updates." if count else ""), "updates"))
    else:
        checks.append(Check("updates", "Security updates", UNKNOWN, "Not checked from this app yet.", "Open System Updates once to check.", "updates"))
    if mode is not None:
        words = {"Enforcing": (GOOD, "SELinux is on (enforcing).", "The system's security guard stops programs from doing what they are not meant to do, even if one is broken into."),
                 "Permissive": (ATTENTION, "SELinux only watches (permissive).", "It writes down what it would have stopped but stops nothing. Someone set it this way, usually to track down a problem; it should be enforcing again afterwards."),
                 "Disabled": (ATTENTION, "SELinux is turned off.", "The extra guard that limits what each program may do is not running. Turning it back on is done in the system's configuration and needs a restart.")}
        state, headline, detail = words[mode]
        checks.append(Check("selinux", "Program limits (SELinux)", state, headline, detail))
    if lock is not None:
        locks, idle = lock
        if locks and idle: checks.append(Check("lock", "Screen lock", GOOD, f"The screen locks by itself after {max(1, round(idle / 60))} minute{'s' if round(idle / 60) != 1 else ''} without use.", "Someone who walks up to the computer needs your password."))
        elif locks:   # locking is on, but the screen is set never to turn off: it only locks when the computer sleeps
            checks.append(Check("lock", "Screen lock", INFO, "The screen never locks by itself while the computer is awake.",
                                "It is set to stay on, so it locks only when the computer goes to sleep or you lock it yourself. Away from the computer, lock it from the system menu. The setting is under Power and Privacy in the system settings."))
        else: checks.append(Check("lock", "Screen lock", ATTENTION, "The screen lock is turned off.", "Anyone who walks up to the computer while you are away can use it, even after it wakes from sleep. Screen lock is in the system's Privacy settings."))
    if encrypted is not None:
        checks.append(Check("encryption", "Drive encryption", GOOD if encrypted else INFO, "The system drive is encrypted." if encrypted else "The system drive is not encrypted.",
                            "Without the password, the files cannot be read even if the drive is taken out." if encrypted
                            else "Someone who has the computer in their hands can read the files without your password. Encryption is chosen when the system is installed; it cannot be switched on afterwards from here."))
    if boot is not None:
        checks.append(Check("secure-boot", "Secure Boot", GOOD if boot else INFO, "Secure Boot is on." if boot else "Secure Boot is off.",
                            "The computer only starts a system whose maker it can verify." if boot
                            else "The computer does not verify the system it starts. It is switched on in the firmware (BIOS) settings; some graphics drivers need an extra step when it is on."))
    admins = [account for account in accounts if account.administrator]
    if accounts:
        checks.append(Check("accounts", "Accounts", INFO, f"{len(accounts)} account{'s' if len(accounts) != 1 else ''}, {len(admins)} of them administrator{'s' if len(admins) != 1 else ''}.",
                            "An administrator can install software and change system settings after typing their password."))
    return tuple(checks)


def read_snapshot(run: Run = _run, state_folder: Path | None = None) -> Snapshot:
    from px_center.network_usage import state_directory
    firewall = read_firewall(run); accounts = read_accounts()
    checks = checks_from(firewall, selinux_mode(), secure_boot(), system_encrypted(run), screen_lock(run), security_updates(state_folder or state_directory()), accounts)
    return Snapshot(checks, firewall, accounts)
