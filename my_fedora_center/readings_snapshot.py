"""The raw readings behind the hardware pages, copied into a problem report and read back from one.

A picture shows what a page said; it does not show why. When the app misreads a part on someone else's computer
(a graphics chip without a name, a battery that is not one, power that cannot be read), the cause is in the small
text files the kernel offers under /sys and /proc. This module copies a fixed, short list of those files into the
report, and can lay them out again in a folder so the same readers run against them on another computer.

What is copied is decided here, not by the computer: names of parts, temperatures, charge and power figures, and
which driver is in use. Serial numbers, network addresses and the machine's unique identifiers are not on the list."""
from __future__ import annotations

import glob
import os
import subprocess
import zipfile
from pathlib import Path

FILE_LIMIT = 200_000     # bytes kept of one file; the files on the list are a line or two, /proc/cpuinfo up to some tens of kB
TOTAL_LIMIT = 2_000_000  # bytes kept in all, so a strange computer cannot make the report huge
PREFIX = "readings/"
LOCKED_LIST = "NOT-READABLE.txt"
COMMANDS = {"commands/lspci.txt": ("lspci", "-mm", "-nn")}   # part names from the PCI database; holds no serial numbers

# Paths relative to the root, with shell wildcards. Each one is a file a reader in this app opens (or decides by).
PATTERNS = (
    "proc/cpuinfo", "proc/meminfo",
    "sys/class/dmi/id/sys_vendor", "sys/class/dmi/id/product_name", "sys/class/dmi/id/product_family", "sys/class/dmi/id/board_name",
    "sys/class/dmi/id/bios_version", "sys/class/dmi/id/bios_date", "sys/class/dmi/id/chassis_type",
    "sys/class/drm/card[0-9]*/device/vendor", "sys/class/drm/card[0-9]*/device/device", "sys/class/drm/card[0-9]*/device/uevent",
    "sys/class/drm/card[0-9]*/device/subsystem_vendor", "sys/class/drm/card[0-9]*/device/subsystem_device", "sys/class/drm/card[0-9]*/device/class",
    "sys/class/drm/card[0-9]*/device/gpu_busy_percent", "sys/class/drm/card[0-9]*/device/mem_info_vram_used", "sys/class/drm/card[0-9]*/device/mem_info_vram_total",
    "sys/class/drm/card[0-9]*/device/boot_vga", "sys/class/drm/card[0-9]*/gt_cur_freq_mhz", "sys/class/drm/card[0-9]*/gt_max_freq_mhz", "sys/class/drm/card[0-9]*/gt_act_freq_mhz",
    "sys/class/drm/card[0-9]*/device/hwmon/hwmon*/name", "sys/class/drm/card[0-9]*/device/hwmon/hwmon*/temp*_input", "sys/class/drm/card[0-9]*/device/hwmon/hwmon*/power*_*", "sys/class/drm/card[0-9]*/device/hwmon/hwmon*/freq*_*",
    "sys/class/power_supply/*/type", "sys/class/power_supply/*/scope", "sys/class/power_supply/*/status", "sys/class/power_supply/*/capacity", "sys/class/power_supply/*/online",
    "sys/class/power_supply/*/energy_*", "sys/class/power_supply/*/charge_*", "sys/class/power_supply/*/power_now", "sys/class/power_supply/*/current_now",
    "sys/class/power_supply/*/voltage_now", "sys/class/power_supply/*/cycle_count", "sys/class/power_supply/*/technology", "sys/class/power_supply/*/present",
    "sys/class/powercap/intel-rapl:*/name", "sys/class/powercap/intel-rapl:*/energy_uj", "sys/class/powercap/intel-rapl:*/max_energy_range_uj",
    "sys/class/hwmon/hwmon*/name", "sys/class/hwmon/hwmon*/temp*_*", "sys/class/hwmon/hwmon*/fan*_*", "sys/class/hwmon/hwmon*/power*_*", "sys/class/hwmon/hwmon*/freq*_*", "sys/class/hwmon/hwmon*/in*_*",
    "sys/class/thermal/thermal_zone*/type", "sys/class/thermal/thermal_zone*/temp",
    "sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq", "sys/devices/system/cpu/cpu[0-9]*/cpufreq/cpuinfo_max_freq", "sys/devices/system/cpu/cpu[0-9]*/cpufreq/cpuinfo_min_freq",
)
NEVER = ("serial", "uuid", "address", "asset_tag", "manufacture_")   # a file whose name holds one of these is never copied, whatever a pattern matches


def gather(root: Path = Path("/"), run=subprocess.run) -> tuple[dict[str, str], list[str]]:
    """({path under the root: its text}, [paths that are there but may not be read by this user]).
    A file that may not be read is as much a finding as one that can: it is why a page shows "not allowed"."""
    root = Path(root); files: dict[str, str] = {}; locked: list[str] = []; total = 0
    for pattern in PATTERNS:
        for found in sorted(glob.glob(str(root / pattern))):
            path = Path(found); name = path.relative_to(root).as_posix()
            if name in files or any(word in path.name.lower() for word in NEVER) or not path.is_file(): continue
            try:
                with open(path, "rb") as handle: data = handle.read(FILE_LIMIT)
            except PermissionError:
                locked.append(name); continue
            except OSError:
                continue   # the kernel lists some files that answer "no data" when read; they are simply absent for a reader
            if total + len(data) > TOTAL_LIMIT: return files, locked
            files[name] = data.decode("utf-8", "replace"); total += len(data)
    for name, command in COMMANDS.items():
        try: done = run(list(command), text=True, capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired): continue
        if done.returncode == 0 and done.stdout: files[name] = done.stdout[:FILE_LIMIT]
    return files, locked


def add_to_bundle(bundle: zipfile.ZipFile, files: dict[str, str], locked: list[str], clean=lambda text: text) -> None:
    """Write the readings into an open report. ``clean`` takes out what identifies the person (the report's own scrub)."""
    for name, text in sorted(files.items()):
        bundle.writestr(PREFIX + name, clean(text))
    bundle.writestr(PREFIX + LOCKED_LIST, "".join(f"{name}\n" for name in sorted(locked)) or "")


def restore(report: Path, target: Path) -> Path:
    """Lay the readings of a report out under ``target`` as they were under / on the computer that made it, and
    return that folder. Files that could not be read there are made unreadable here too, so "not allowed" replays."""
    target = Path(target); target.mkdir(parents=True, exist_ok=True); base = target.resolve()
    with zipfile.ZipFile(report) as bundle:
        names = [name for name in bundle.namelist() if name.startswith(PREFIX) and not name.endswith("/")]
        if not names: raise ValueError("This report holds no readings: it was made by an older version of the app.")
        locked = []
        for name in names:
            inner = name[len(PREFIX):]
            if inner == LOCKED_LIST:
                locked = [line.strip() for line in bundle.read(name).decode("utf-8", "replace").splitlines() if line.strip()]; continue
            place = (base / inner).resolve()
            if base not in place.parents: continue   # a path that climbs out of the folder is not one this app wrote
            place.parent.mkdir(parents=True, exist_ok=True); place.write_bytes(bundle.read(name))
        for inner in locked:
            place = (base / inner).resolve()
            if base not in place.parents: continue
            place.parent.mkdir(parents=True, exist_ok=True); place.write_text(""); place.chmod(0)
    return base


def pci_names(root: Path):
    """A stand-in for asking lspci, answering from the list saved in the report: slot -> device name."""
    import shlex
    table: dict[str, str] = {}
    try: lines = (Path(root) / "commands" / "lspci.txt").read_text(encoding="utf-8").splitlines()
    except OSError: lines = []
    for line in lines:
        try: parts = shlex.split(line)
        except ValueError: continue
        if len(parts) >= 4: table[parts[0]] = parts[3].rsplit(" [", 1)[0] if parts[3].endswith("]") and len(parts[3].rsplit(" [", 1)[-1]) == 5 else parts[3]
    def lookup(slot: str) -> str | None:
        return table.get(slot) or table.get(slot.removeprefix("0000:"))
    return lookup


def describe(root: Path) -> str:
    """What this app's readers make of a restored set of readings: the same code the pages use, pointed at the folder."""
    from my_fedora_center.hardware import HardwareCollector, battery_power
    from my_fedora_center.sensors import SensorCollector, organize
    root = Path(root); system = root / "sys"
    hardware = HardwareCollector(proc_root=root / "proc", sys_root=system, pci_device=pci_names(root))
    sensors = SensorCollector(hwmon=system / "class" / "hwmon", powercap=system / "class" / "powercap", cpu=system / "devices" / "system" / "cpu")
    lines = ["Computer", f"  {hardware.computer()}", "Processor", f"  {hardware.cpu()}", "Memory", f"  {hardware.memory()}", "Graphics"]
    lines += [f"  {gpu}" for gpu in hardware.gpus()] or ["  none found"]
    lines += ["Batteries"] + ([f"  {battery}" for battery in hardware.batteries()] or ["  none found"])
    lines += ["Battery power", f"  {battery_power(system / 'class' / 'power_supply')}"]
    lines += ["Temperatures (thermal zones)"] + ([f"  {zone}" for zone in hardware.thermals()] or ["  none found"])
    devices = sensors.sample(); overview = organize(devices)
    lines += ["Sensors", f"  devices: {len(devices)}, readings: {sum(len(device.readings) for device in devices)}",
              f"  processor power counter present: {overview.package is not None}", f"  processor power closed to this user: {sensors.power_locked()}"]
    lines += [f"  {device.name}: " + ", ".join(f"{reading.label}={reading.value}" for reading in device.readings[:6]) for device in devices]
    return "\n".join(lines) + "\n"


def main(arguments: list[str] | None = None) -> int:
    import sys, tempfile
    arguments = sys.argv[1:] if arguments is None else arguments
    if len(arguments) not in (1, 2):
        print("Use: python3 -m my_fedora_center.readings_snapshot REPORT.zip [FOLDER]\nShows what this app reads from the readings saved in a problem report."); return 2
    folder = Path(arguments[1]) if len(arguments) == 2 else Path(tempfile.mkdtemp(prefix="mfc-readings-"))
    try: root = restore(Path(arguments[0]), folder)
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        print(f"Could not read the report: {error}"); return 1
    print(f"Readings laid out in {root}\n"); print(describe(root)); return 0


if __name__ == "__main__":
    raise SystemExit(main())
