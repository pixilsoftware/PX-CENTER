"""Plain-language explanations for messages in the system log (GTK-free).

A log line says what a program noticed, in that program's own words. For the lines that are well understood,
this module says what happened, whether it matters, and what to do. A line that matches nothing here gets no
explanation at all: a guess would be worse than the original words.

Each rule is matched against who wrote the line (its identifier) and the line itself. The levels:
  HARMLESS  known noise: it appears on healthy computers and needs nothing;
  USUALLY   usually harmless: it only matters if you notice the symptom it describes;
  ATTENTION something stopped working or a part may be failing: worth acting on.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

HARMLESS, USUALLY, ATTENTION = 0, 1, 2
LEVEL_WORDS = {HARMLESS: "Harmless", USUALLY: "Usually harmless", ATTENTION: "Needs attention"}


@dataclass(frozen=True)
class Explanation:
    key: str        # the same for every line that means the same thing, so repeats can be counted together
    level: int
    title: str      # what happened, in a few words
    meaning: str
    action: str = ""    # what to do; empty: nothing
    page: str = ""      # the page of this app that helps, when there is one


def _name(text: str) -> str:
    """A program or unit name from a log line, with systemd's escapes undone and anything odd left out."""
    text = re.sub(r"\\x([0-9a-fA-F]{2})", lambda match: chr(int(match.group(1), 16)), text or "")
    return re.sub(r"[^\w .@:+-]", "", text)[:60] or "a program"


# (key, level, who wrote it (regex or None for anyone), the line (regex), title, meaning, action, page)
# In title, meaning and action, {name} is the named group "name" of the line's regex.
RULES: tuple[tuple, ...] = (
    # ---- drives and file systems ----------------------------------------------------------------------
    ("drive-io", ATTENTION, "kernel", r"Buffer I/O error on dev (?P<name>[a-z]+)|I/O error, dev (?P<name2>\w+)|device offline error, dev (?P<name3>\w+)",
     "A drive stopped answering ({name})",
     "The system tried to read or write the drive “{name}” and got no answer. An external drive that is unplugged, loses power or loses its USB connection while it is in use leaves exactly this trace. "
     "If the drive stayed connected the whole time, the drive or its cable may be failing.",
     "Use Eject on the Storage page before unplugging an external drive. If it was not unplugged, back up what matters and look at Disk Health.", "disk_health"),
    ("drive-trouble", ATTENTION, "kernel", r"nvme\w*: (I/O \d+ .*timeout|controller is down)|\bata\d+(\.\d+)?: (failed command|SError|exception Emask)",
     "A drive is having trouble answering",
     "A drive inside the computer did not answer a request in time or reported an error on its connection. When this repeats, the drive, its cable or its slot may be failing.",
     "Back up important files, then look at Disk Health.", "disk_health"),
    ("filesystem-damage", ATTENTION, "kernel", r"EXT4-fs error|BTRFS (critical|error)|XFS \(\w+\): (Corruption|Metadata corruption)|FAT-fs \(\w+\): error",
     "The file system found damage",
     "The system found something wrong in how files are stored on a drive. This can follow a power cut or a drive unplugged while in use, or it can mean the drive is failing.",
     "Back up important files now, then look at Disk Health.", "disk_health"),
    ("not-ejected", USUALLY, "kernel", r"Volume was not properly unmounted",
     "A drive was unplugged without Eject earlier",
     "This drive was last removed, or lost power, without being ejected. Its files are usually fine, but some of the last changes may be missing.",
     "Use Eject on the Storage page before unplugging it.", "storage"),
    ("drive-setting", HARMLESS, "kernel", r"Asking for cache data failed|Assuming drive cache: write through",
     "A drive did not report one of its settings",
     "A USB drive did not answer when asked how it stores data temporarily, so the system uses the safe setting. Nothing is wrong with the drive.", "", ""),
    ("disk-full", ATTENTION, None, r"No space left on device",
     "A drive is full",
     "A program could not save something because the drive it writes to has no free space left.",
     "Free some space on the Storage page.", "storage"),
    # ---- USB and waking from sleep --------------------------------------------------------------------
    ("usb-controller", ATTENTION, "kernel", r"xhci_hcd .*(HC died|PCI post-resume error|not responding to stop endpoint|Host halt failed|[Hh]ost controller not responding)",
     "The USB ports stopped working",
     "The part that runs the USB ports stopped responding, most often while waking from sleep. Everything plugged into USB (drives, mouse, keyboard) is disconnected until it recovers.",
     "Restart the computer to bring the ports back. If it happens after every sleep, install the firmware updates on the Maintenance page.", "maintenance"),
    ("no-wake", USUALLY, "kernel", r"Unable to change power state from D3(hot|cold) to D0, device inaccessible",
     "A part did not wake up from power saving",
     "A device inside the computer (often USB or graphics hardware) did not answer when it was woken from its power-saving state. It usually answers on the next try or after a restart.",
     "If a port or a device stops working after sleep, restart the computer. Firmware updates on the Maintenance page can fix it for good.", "maintenance"),
    ("usb-device", USUALLY, "kernel", r"usb [\d.-]+: (device descriptor read/\d+, error|device not accepting address)|usb usb\d+-port\d+: (Cannot enable|unable to enumerate)|usb [\d.-]+: unable to enumerate",
     "A USB device was not recognised",
     "A device on a USB port did not answer properly when it was plugged in or woken. The usual causes are a loose plug, a worn cable or port, or a device that needs more power than the port gives.",
     "Unplug it and plug it in again, or try another port or cable.", ""),
    # ---- memory, heat, hardware -----------------------------------------------------------------------
    ("out-of-memory", ATTENTION, None, r"Out of memory: Killed process \d+ \((?P<name>[^)]+)\)|Killed (?P<name2>\S+) due to memory (pressure|used)",
     "Memory ran out and {name} was closed",
     "The computer ran out of memory, and the system closed “{name}” to keep everything else running. Unsaved work in it is lost.",
     "Close apps and browser tabs you are not using. The Performance page shows what uses the most memory.", "performance"),
    ("too-hot", ATTENTION, "kernel", r"temperature above threshold|[Cc]ritical temperature reached|thermal.*shutting down",
     "The processor got too hot",
     "The processor reached its temperature limit and slowed itself down to cool off (or the computer shut down to protect itself).",
     "Close heavy apps and make sure the air vents are not blocked. The Sensors page shows the temperatures.", "sensors"),
    ("hardware-error", ATTENTION, "kernel", r"mce: \[Hardware Error\]|Machine check events logged",
     "The processor reported a hardware error",
     "The processor's own checks noticed an error in the hardware (memory, processor or mainboard). One corrected error can be chance; repeated ones mean a part is failing.",
     "If it repeats, have the computer checked, and keep your backups current.", ""),
    ("cpu-feature", HARMLESS, "kernel", r"x86/cpu: SGX disabled|virt/tdx: TDX not supported",
     "A processor feature this computer does not use",
     "The system noted that a special security feature of some processors, meant for servers, is switched off or not present. Desktop apps do not need it.", "", ""),
    ("firmware-description", HARMLESS, "kernel", r"ACPI (BIOS )?Error|ACPI Exception|\[Firmware Bug\]",
     "The computer's firmware describes something incorrectly",
     "The firmware (BIOS) gave the system a faulty description of one of the computer's parts, and the system worked around it. These lines repeat at every start on many computers.",
     "Nothing if everything works. If the battery reading, sleep or the special keys misbehave, a firmware update on the Maintenance page can fix it.", "maintenance"),
    ("shutdown-timer", HARMLESS, "kernel", r"watchdog: watchdog\d+: watchdog did not stop",
     "A notice printed while shutting down",
     "A hardware timer was still running when the computer shut down or restarted. This is expected on many computers and has no effect.", "", ""),
    ("firmware-file", USUALLY, "kernel", r"Direct firmware load for (?P<name>\S+) failed",
     "A part asked for built-in software that is not installed",
     "A device asked for the firmware file “{name}”, which is not on this computer. Many devices ask for optional files and work without them.",
     "If a device (Wi-Fi, Bluetooth, graphics) does not work, install the pending updates.", "updates"),
    # ---- screen, sound, touchpad ----------------------------------------------------------------------
    ("screen-refresh", HARMLESS, "kernel", r"\[drm\] \*ERROR\* Atomic update failure",
     "The screen missed one refresh",
     "The graphics driver did not finish one screen update in time. At most you saw a single flicker.", "", ""),
    ("sound-busy", USUALLY, r"pipewire|wireplumber|pipewire-pulse", r"Device or resource busy",
     "A sound output was busy",
     "The sound system could not open a sound device because something else was holding it at that moment, typically at login or when switching outputs.",
     "If there is no sound, log out and in again.", ""),
    ("sound-notice", HARMLESS, "kernel", r"vmaster hook already present before cdev",
     "A notice from the sound driver at start-up",
     "The sound driver set one thing up twice while starting. Sound is not affected.", "", ""),
    ("touchpad-query", USUALLY, "kernel", r"psmouse serio\d+: \w+: Unable to query device",
     "The touchpad did not answer one question at start-up",
     "The older touchpad driver could not read the touchpad's details. The touchpad normally works through its newer driver all the same.",
     "Nothing if the touchpad works.", ""),
    ("touch-answer", HARMLESS, "kernel", r"hid-multitouch .*Returned feature report did not match|i2c_hid\S* .*incomplete report",
     "The touchpad or touchscreen gave an unexpected answer",
     "It sent one answer that was incomplete or not what was asked for, and keeps working.", "", ""),
    # ---- network --------------------------------------------------------------------------------------
    ("wifi-restart", USUALLY, "kernel", r"iwlwifi [0-9a-f:.]+: (0x[0-9A-Fa-f]+ \| |IML/ROM dump|Fseq Registers|Transport status|Device error - SW reset|Start IWL Error Log Dump|Microcode SW error|FW error|Firmware error|Status: 0x)",
     "The Wi-Fi adapter restarted itself",
     "The Wi-Fi adapter's built-in software hit an error, wrote these diagnostic lines and restarted. The connection may have dropped for a few seconds.",
     "If Wi-Fi drops often, install the pending updates: they include newer software for the adapter.", "updates"),
    ("wifi-slow-start", USUALLY, "NetworkManager", r"Couldn't initialize supplicant interface",
     "Wi-Fi was slow to start",
     "The Wi-Fi helper did not answer in time when the adapter was started, usually right after starting or waking the computer. The system tries again by itself.",
     "If Wi-Fi does not come back, turn Wi-Fi off and on.", ""),
    ("download-failed", USUALLY, r"gnome-software|flatpak\S*|packagekitd", r"libostree HTTP error from remote (?P<name>[\w.-]+)",
     "The Software app could not download from {name}",
     "A download from the app store “{name}” failed because the internet connection was slow or dropped at that moment. The Software app tries again by itself.",
     "If apps do not update, check the connection on the Network page.", "network"),
    ("bluetooth-mode", USUALLY, "bluetoothd", r"Failed to set mode: (Failed|Blocked through rfkill|Not Powered)",
     "Bluetooth could not be switched",
     "Bluetooth could not change the adapter's state, usually because Bluetooth is turned off or blocked by airplane mode.",
     "Nothing if you do not use Bluetooth. Otherwise turn Bluetooth on from the system menu.", ""),
    # ---- logging in and passwords ---------------------------------------------------------------------
    ("keyring-not-ready", HARMLESS, None, r"gkr-pam: unable to locate daemon control file",
     "The password keyring was not ready yet at login",
     "At login, the helper that keeps your saved passwords had not started yet. It starts a moment later and unlocks normally. This line appears at almost every login.", "", ""),
    ("keyring-password", USUALLY, None, r"gkr-pam: the password for the login keyring was invalid",
     "The login password did not unlock the saved passwords",
     "Either a wrong password was typed at login, or your account password was changed and the saved-passwords keyring still uses the old one.",
     "If apps keep asking to unlock the keyring, open Passwords and Keys and set the Login keyring's password to your current one.", ""),
    ("wrong-password", USUALLY, None, r"pam_unix\([^)]*\): authentication failure|incorrect password attempt|FAILED LOGIN",
     "A wrong password was typed",
     "Someone typed a wrong password at login or for an administrator action.",
     "If it was not you, change your password.", ""),
    ("sudo-refused", HARMLESS, "sudo", r"a password is required",
     "A command asked for administrator rights and was refused",
     "A program tried to run something as administrator without a way for you to type the password, so the system refused. Nothing was run.", "", ""),
    ("login-accounts", HARMLESS, r"gdm\S*", r"Failed to list cached users",
     "The login screen could not read the list of accounts for a moment",
     "The service that lists the user accounts was starting or stopping at that instant. The login screen asks again.", "", ""),
    ("permission-closed", HARMLESS, "polkitd", r"Error converting subject to JS object",
     "A program closed before its permission request was answered",
     "A program asked for permission to do something and exited before the answer came. Nothing was left half done.", "", ""),
    ("security-rule", USUALLY, r"setroubleshoot|audit\S*|python3?", r"SELinux is preventing (?P<name>\S+)",
     "A security rule blocked {name}",
     "SELinux, the system's security guard, stopped the program “{name}” from doing something it is not normally allowed to do. This protects the system; it only matters if that program is not working.",
     "If the program misbehaves, install the pending updates. Do not turn SELinux off.", "updates"),
    # ---- programs and services ------------------------------------------------------------------------
    ("crash", USUALLY, None, r"Process \d+ \((?P<name>[^)]+)\) of user \d+ dumped core|Process \d+ \((?P<name2>[^)]+)\) crashed in|(?P<name3>[\w.+-]+)\[\d+\]: segfault at",
     "{name} crashed",
     "The program “{name}” stopped unexpectedly, and the system kept a record of it. Parts of the desktop restart by themselves, so you may only have seen a short glitch.",
     "If it keeps happening, install the pending updates: a fix is often already available.", "updates"),
    ("crash-repeat", HARMLESS, r"abrt\S*", r"Not saving repeating crash",
     "The crash reporter skipped a repeat",
     "A program crashed in the same way as before, and the crash reporter did not keep a second copy of the record.", "", ""),
    ("startup-app", USUALLY, "systemd", r"Failed to start app-(?:gnome-|flatpak-|kde-)?(?P<name>.+?)-\d+\.scope",
     "A start-up app could not be started ({name})",
     "The app “{name}” is set to start when you log in, and it could not be started this time. It may not work in this kind of session, or it closed at once.",
     "If you do not need it at login, turn it off on the Startup Applications page.", "startup_apps"),
    ("software-list-refresh", HARMLESS, "systemd", r"Failed to start dnf-makecache\.service|dnf-makecache\.service: Failed with result",
     "The automatic refresh of the software list failed once",
     "The system refreshes its list of available software in the background. This time it could not, usually because there was no internet connection at that moment. It tries again later.", "", ""),
    ("job-cancelled", HARMLESS, None, r"Job for (?P<name>[\w@.\\:-]+\.service) canceled",
     "A housekeeping job was cancelled",
     "The job “{name}” was cancelled before it ran, usually because the computer was shutting down or another change was in progress. It runs again when it is needed.", "", ""),
    ("service-failed", USUALLY, "systemd", r"Failed to start (?P<name>[\w@.\\:-]+\.service)|(?P<name2>[\w@.\\:-]+\.service): Failed with result",
     "A background service failed ({name})",
     "The background service “{name}” could not start, or stopped with an error, at that moment. The system often starts it again by itself.",
     "Open System Services: if it is listed as failed now, whatever depends on it is not working, and its own messages say why.", "services"),
    ("duplicate-service", HARMLESS, "systemd", r"Two services allocated for the same bus name (?P<name>[\w.]+), refusing operation",
     "Two start-up entries claim the same service",
     "Two service files both want to provide “{name}”. The system uses one and ignores the other, so the service itself works.", "", ""),
    ("helper-not-started", USUALLY, r"dbus-broker-launch|dbus-daemon", r"Activation request for '(?P<name>[^']+)' failed",
     "A helper service could not be started ({name})",
     "A program asked the system to start the background helper “{name}”, and it could not be started. Most often that helper is not installed or is switched off, and nothing you use depends on it.",
     "Nothing, unless a feature is missing. Then look at System Services.", "services"),
    ("unclean-log", USUALLY, r"systemd-journald\S*", r"corrupted or uncleanly shut down",
     "The computer was not shut down cleanly earlier",
     "The log file was left open by a power cut, a forced power-off or a crash, so a new one was started. Nothing needs repairing.",
     "Shut down from the system menu when you can, so files are closed properly.", ""),
)
_COMPILED = tuple((key, level, re.compile(who) if who else None, re.compile(line), title, meaning, action, page) for key, level, who, line, title, meaning, action, page in RULES)


def explain(identifier: str | None, message: str | None, severity: int | None = None) -> Explanation | None:
    """What a log line means, or None when it is not one of the well-understood ones. Only warnings and errors are
    explained: the same words in an ordinary notice (a driver naming its software at start-up) are not a problem report."""
    identifier, message = identifier or "", message or ""
    if severity is not None and severity > 4: return None
    for key, level, who, line, title, meaning, action, page in _COMPILED:
        if who is not None and not who.fullmatch(identifier): continue
        match = line.search(message)
        if match is None: continue
        found = next((value for group, value in sorted(match.groupdict().items()) if group.startswith("name") and value), "")
        name = _name(found)
        return Explanation(f"{key}:{name}" if found else key, level, title.format(name=name), meaning.format(name=name), action.format(name=name), page)
    return None


@dataclass(frozen=True)
class ExplainedGroup:
    explanation: Explanation
    count: int
    latest: object      # the newest event of the group


def summarize(events) -> tuple[list[ExplainedGroup], int]:
    """The explained events grouped by meaning (what needs attention first, then the most frequent), and how many
    events have no explanation."""
    groups: dict[str, list] = {}
    unexplained = 0
    for event in events:
        explanation = explain(getattr(event, "identifier", None) or getattr(event, "unit", None), getattr(event, "message", ""), getattr(event, "severity", None))
        if explanation is None: unexplained += 1; continue
        entry = groups.setdefault(explanation.key, [explanation, 0, event])
        entry[1] += 1
        if getattr(event, "timestamp", None) and (getattr(entry[2], "timestamp", None) is None or event.timestamp > entry[2].timestamp): entry[2] = event
    ordered = sorted(groups.values(), key=lambda entry: (-entry[0].level, -entry[1], entry[0].title))
    return [ExplainedGroup(explanation, count, latest) for explanation, count, latest in ordered], unexplained
