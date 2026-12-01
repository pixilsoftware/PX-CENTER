"""Drivers and the system core (kernel): does every important part have a driver, which drivers came from outside
the system, and is the newest installed kernel the one in use (GTK-free).

Everything is read from /sys and from the package list, without a password. Nothing is installed or changed from
here. Only the kinds of part a person notices are judged (graphics, network, sound, storage, USB ports, Bluetooth,
camera): for those, having no driver means the part does not work. Other parts are left out, because many of them
need no driver at all and listing them would raise false alarms.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
from typing import Callable

# PCI class prefix (as /sys prints it, "0x030000") -> what a person calls that kind of part. Longest prefix first.
PCI_KINDS = (("0x0280", "Wi-Fi"), ("0x0200", "Network cable"), ("0x03", "Graphics"), ("0x0403", "Sound"), ("0x0401", "Sound"),
             ("0x0108", "Storage"), ("0x0106", "Storage"), ("0x0104", "Storage"), ("0x0c03", "USB ports"))
# USB interface class -> kind, for the two built-in USB parts people notice.
USB_KINDS = {"e0": "Bluetooth", "0e": "Camera"}
# What to say about a graphics driver, by driver name.
GRAPHICS_NOTES = {
    "i915": "Intel's driver, built into the system. Nothing to install.", "xe": "Intel's driver, built into the system. Nothing to install.",
    "amdgpu": "AMD's driver, built into the system. Nothing to install.", "radeon": "AMD's driver for older cards, built into the system. Nothing to install.",
    "nvidia": "NVIDIA's own driver, installed in addition to the system.",
    "nouveau": "The open driver built into the system. It is fine for everyday use; NVIDIA's own driver is faster for games and 3D work. Installing that driver is not offered from this app.",
    "virtio-pci": "A virtual machine's graphics driver, built into the system.", "vmwgfx": "A virtual machine's graphics driver, built into the system.", "qxl": "A virtual machine's graphics driver, built into the system.",
}
COMPANY_WORDS = re.compile(r",? (Corporation|Corp\.?|Inc\.?|Co\.,? ?Ltd\.?|Ltd\.?|Co\.?|Technologies|Technology|Semiconductor|Electronics|\[[^\]]*\])(?= |$)")

Run = Callable[[list[str]], subprocess.CompletedProcess]


def _run(arguments: list[str], timeout: int = 10) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, text=True, capture_output=True, timeout=timeout, check=False, env={**os.environ, "LC_ALL": "C.UTF-8"})


def _read(path: Path) -> str:
    try: return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError: return ""


def _driver(device: Path) -> str:
    try: return Path(os.readlink(device / "driver")).name
    except OSError: return ""


@dataclass(frozen=True)
class Part:
    kind: str            # "Graphics", "Wi-Fi", …
    name: str            # the part's own name, or a plain stand-in when the system has none
    driver: str          # the driver in use; empty: none, so the part does not work
    note: str = ""       # for graphics: where the driver comes from and whether there is anything to do

    @property
    def working(self) -> bool:
        return bool(self.driver)


@dataclass(frozen=True)
class Kernels:
    running: str
    installed: tuple[str, ...]     # newest first; empty when the package list could not be read

    @property
    def newest(self) -> str:
        return self.installed[0] if self.installed else self.running

    @property
    def restart_needed(self) -> bool:
        """A newer kernel is installed than the one in use: it takes over at the next restart."""
        return bool(self.installed) and self.running in self.installed and self.newest != self.running


@dataclass(frozen=True)
class DriverReport:
    parts: tuple[Part, ...]
    kernels: Kernels
    outside: tuple[str, ...]       # drivers in use that did not come with the system (out-of-tree or proprietary)
    secure_boot: bool | None

    @property
    def missing(self) -> tuple[Part, ...]:
        return tuple(part for part in self.parts if not part.working)


def tidy_name(vendor: str, device: str, graphics: bool = False) -> str:
    """"Intel Corporation" + "Wi-Fi 6 AX200" -> "Intel Wi-Fi 6 AX200". The hardware database puts a second name in
    brackets: for graphics cards it is the name people know ("UHD Graphics 620"), for other parts a code name to drop."""
    bracket = re.search(r"\[([^\[\]]+)\]\s*$", device)
    device = (bracket.group(1) if bracket and graphics else re.sub(r"\s*\[[^\[\]]*\]\s*$", "", device) if bracket else device).strip()
    short = re.search(r"\[([^\[\]/]+)", vendor)   # "Advanced Micro Devices, Inc. [AMD/ATI]" is known as AMD
    maker = short.group(1).strip() if short else COMPANY_WORDS.sub("", vendor).strip()
    if not device or device.lower().startswith("device "): return f"{maker} part" if maker else ""
    return device if not maker or device.lower().startswith(maker.lower().split()[0]) else f"{maker} {device}"


def pci_names(run: Run = _run) -> dict[str, tuple[str, str]]:
    """PCI slot ("0000:00:02.0") -> (maker, device) as the system's hardware database names them; empty when lspci is missing."""
    try: result = run(["lspci", "-D", "-mm"])
    except (OSError, subprocess.TimeoutExpired): return {}
    names = {}
    for line in (result.stdout or "").splitlines() if result.returncode == 0 else []:
        try: fields = shlex.split(line)
        except ValueError: continue
        if len(fields) >= 4: names[fields[0]] = (fields[2], fields[3])
    return names


def read_parts(sys_root: Path = Path("/sys"), names: dict[str, tuple[str, str]] | None = None) -> tuple[Part, ...]:
    """The parts a person notices, each with the driver it uses (or none)."""
    names = pci_names() if names is None else names
    parts: list[Part] = []
    try: slots = sorted(path for path in (sys_root / "bus" / "pci" / "devices").iterdir())
    except OSError: slots = []
    for device in slots:
        kind = next((label for prefix, label in PCI_KINDS if _read(device / "class").startswith(prefix)), None)
        if kind is None: continue
        driver = _driver(device)
        note = GRAPHICS_NOTES.get(driver, "A driver built into the system." if driver else "") if kind == "Graphics" else ""
        parts.append(Part(kind, tidy_name(*names.get(device.name, ("", "")), graphics=kind == "Graphics") or f"{kind} part", driver, note))
    seen: set[str] = set()
    try: interfaces = sorted(path for path in (sys_root / "bus" / "usb" / "devices").iterdir() if ":" in path.name)
    except OSError: interfaces = []
    for interface in interfaces:
        kind = USB_KINDS.get(_read(interface / "bInterfaceClass").lower())
        owner = interface.name.split(":")[0]
        if kind is None or (owner, kind) in seen: continue
        seen.add((owner, kind))
        name = _read(interface.parent / owner / "product") or _read(interface / ".." / "product")
        parts.append(Part(kind, name or f"{kind} adapter" if kind == "Bluetooth" else name or kind, _driver(interface)))
    order = ("Graphics", "Wi-Fi", "Network cable", "Bluetooth", "Sound", "Camera", "Storage", "USB ports")
    return tuple(sorted(parts, key=lambda part: (order.index(part.kind), part.name)))


def version_key(version: str) -> tuple:
    """Sorts kernel versions the way people read them: 7.2.13 is newer than 7.2.9."""
    return tuple(int(piece) if piece.isdigit() else piece for piece in re.findall(r"\d+|[A-Za-z]+", version))


def read_kernels(run: Run = _run, running: str | None = None) -> Kernels:
    running = platform.release() if running is None else running
    try: result = run(["rpm", "-q", "kernel-core", "--qf", "%{VERSION}-%{RELEASE}.%{ARCH}\n"])
    except (OSError, subprocess.TimeoutExpired): return Kernels(running, ())
    found = [line.strip() for line in (result.stdout or "").splitlines() if re.fullmatch(r"[\w.+~-]+", line.strip())] if result.returncode == 0 else []
    return Kernels(running, tuple(sorted(dict.fromkeys(found), key=version_key, reverse=True)))


def outside_drivers(sys_root: Path = Path("/sys")) -> tuple[str, ...]:
    """Drivers in use that were not part of the system's own kernel: the kernel marks them itself ("O" added from
    outside, "P" not open source). Examples: NVIDIA's driver, VirtualBox's, a webcam-loopback module."""
    found = []
    try: modules = sorted((sys_root / "module").iterdir())
    except OSError: return ()
    for module in modules:
        marks = _read(module / "taint")
        if "O" in marks or "P" in marks: found.append(module.name)
    return tuple(found)


def read_report(run: Run = _run) -> DriverReport:
    from my_fedora_center.security import secure_boot
    return DriverReport(read_parts(names=pci_names(run)), read_kernels(run), outside_drivers(), secure_boot())


def summary(report: DriverReport) -> str:
    """The page's first sentence: is anything without a driver?"""
    if not report.parts: return "The computer's parts could not be listed."
    if report.missing:
        names = ", ".join(f"{part.kind.lower()} ({part.name})" for part in report.missing[:3])
        return f"{len(report.missing)} part{'s have' if len(report.missing) != 1 else ' has'} no driver and so {'do' if len(report.missing) != 1 else 'does'} not work: {names}."
    return f"All {len(report.parts)} parts that matter (graphics, network, sound, storage, USB) have a driver."
