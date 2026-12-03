"""Letting this user read the processor's power.

The processor counts the energy it uses, and Linux keeps that counter for administrators: read very often, it can hint
at what another program is computing. So on a freshly installed Fedora the Sensors page has no power figure. Turning
this on writes one small system rule that makes the counter readable by every user of this computer, now and after each
restart; turning it off removes that rule and closes the counter again. Both are one step that asks for the password,
and both say exactly what they write."""
from __future__ import annotations

from pathlib import Path

from px_center.update_installer import Step

RULE_PATH = Path("/etc/udev/rules.d/70-px-center-processor-power.rules")
OLD_RULE_PATH = Path("/etc/udev/rules.d/70-my-fedora-center-processor-power.rules")   # written by this app under its former name
RULE_TEXT = ('# Written by PX-CENTER when "Show processor power" was turned on. It lets every user of this computer read how much\n'
             '# power the processor uses. Turn it off on the Sensors page, or delete this file and restart.\n'
             'SUBSYSTEM=="powercap", KERNEL=="intel-rapl:*", RUN+="/usr/bin/chmod a+r /sys/%p/energy_uj"')
COUNTERS = "/sys/class/powercap/intel-rapl:*/energy_uj"


def rule_installed(path: Path = RULE_PATH, old: Path | None = OLD_RULE_PATH) -> bool:
    """True when the rule this app writes is in place, under its name or its former one (a rule someone made by hand
    under another name is not ours to remove)."""
    try: return path.is_file() or (old is not None and old.is_file())
    except OSError: return False


def _check_fixed(*texts: str) -> None:
    """The scripts below are fixed text run as the administrator; a quote would let a later change turn into a command."""
    if any("'" in text for text in texts): raise ValueError("a quote in a fixed path or rule")


def enable_script(path: Path = RULE_PATH, udevadm: str = "/usr/bin/udevadm", counters: str = COUNTERS) -> str:
    """Write the rule, then open the counters that exist right now so no restart is needed. The text is fixed: nothing
    from the person or from the computer's readings is put into it. Fails unless every part worked."""
    _check_fixed(RULE_TEXT, str(path))
    return (f"/usr/bin/printf '%s\\n' '{RULE_TEXT}' > '{path}' && /usr/bin/chmod 0644 '{path}' && {udevadm} control --reload || exit 1; "
            f"for counter in {counters}; do [ -e \"$counter\" ] || continue; /usr/bin/chmod a+r \"$counter\" || exit 1; done; [ -f '{path}' ]")


def disable_script(path: Path = RULE_PATH, udevadm: str = "/usr/bin/udevadm", counters: str = COUNTERS) -> str:
    """Remove the rule and close the counters again, back to how Fedora ships. It reports success only when the rule is
    gone and no counter is still readable by others: closing is the safety step, so it is checked, not assumed."""
    _check_fixed(str(path), str(OLD_RULE_PATH))
    return (f"/usr/bin/rm -f '{path}' '{OLD_RULE_PATH}' && {udevadm} control --reload || exit 1; "
            f"for counter in {counters}; do [ -e \"$counter\" ] || continue; /usr/bin/chmod go-r \"$counter\" || exit 1; "
            f"case \"$(/usr/bin/stat -c %a \"$counter\")\" in *[4567]) exit 1;; esac; done; [ ! -e '{path}' ]")


def enable_step() -> Step:
    return Step("Let this computer's users read processor power", ("pkexec", "/usr/bin/sh", "-c", enable_script()), done="Processor power can be read now, and after every restart.")


def disable_step() -> Step:
    return Step("Close processor power to ordinary users again", ("pkexec", "/usr/bin/sh", "-c", disable_script()), done="Only an administrator can read processor power again.")


ENABLE_QUESTION = ("Fedora lets only an administrator read how much power the processor uses, so this page cannot show it.\n\n"
                   "Turning this on writes one small system rule that lets every user and every program on this computer read that figure, "
                   "now and after each restart. Nothing else is changed, and you can turn it off again here.\n\n"
                   "This weakens the computer's security. Linux closed this figure in 2020 because of a known attack (PLATYPUS, CVE-2020-8694): "
                   "a program that reads it thousands of times a second can work out secrets other programs compute, such as encryption keys. "
                   "Turn it on only on a personal computer that only you use, where you trust every program you run. On a shared or work computer, leave it off.\n\n"
                   f"The rule is saved as {RULE_PATH}. You will be asked for your password.")
DISABLE_QUESTION = ("This removes the rule PX-CENTER wrote and closes the processor's power figure to ordinary users again, the way Fedora ships. "
                    "The Sensors page and the Dashboard will stop showing processor power.\n\nYou will be asked for your password.")
