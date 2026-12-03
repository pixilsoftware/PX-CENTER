"""What a first run on a fresh computer is still missing, found without a password, and how to give it.

A person who opens the app and sees "Not allowed" or an empty top bar thinks the app is broken. These are not faults:
Fedora keeps some readings for administrators, and the top bar needs its extension in place. So when the app opens,
the gaps are looked for, and only when there is one a small window lists them with one button to give them all, one
password for the ones that need it. With nothing missing, nothing is shown."""
from __future__ import annotations

import getpass
import grp
import os
import shlex
from dataclasses import dataclass
from typing import Callable

from px_center import power_access
from px_center.update_installer import Step

JOURNAL_GROUPS = ("wheel", "adm", "systemd-journal")   # Fedora lets members of these read the whole system log


@dataclass(frozen=True)
class Gap:
    key: str            # "power", "journal", "extension", "extensions_off"
    title: str
    explanation: str    # what it unlocks, in plain words
    icon: str
    password: bool      # given in one step that asks for the password
    relogin: bool       # takes effect after logging out and back in


def journal_closed(groups: Callable[[], list[int]] = os.getgroups, name_of: Callable[[int], str] = lambda gid: grp.getgrgid(gid).gr_name) -> bool:
    """True when this account is in none of the groups Fedora lets read the system log."""
    names = set()
    for gid in groups():
        try: names.add(name_of(gid))
        except (KeyError, OSError): pass
    return not names & set(JOURNAL_GROUPS)


def find_gaps(power_locked: Callable[[], bool] | None = None, journal: Callable[[], bool] = journal_closed, extension=None, leftovers: Callable[[], dict] | None = None,
              offer_login: bool = False, opens_at_login: Callable[[], bool] | None = None) -> list[Gap]:
    """Every gap on this computer, in the order shown. Each check is cheap and needs no password; one that fails is skipped.
    ``offer_login`` adds the suggestion to open PX-CENTER at login (made once, on the first run), unless it already does."""
    gaps: list[Gap] = []
    try:
        if power_locked is None:
            from px_center.sensors import SensorCollector
            power_locked = SensorCollector().power_locked
        if power_locked() and not power_access.rule_installed():
            gaps.append(Gap("power", "Processor power", "See how much power the processor uses, on Sensors, the Dashboard and the top bar. "
                            "Fedora keeps this figure for administrators.", "power-profile-performance-symbolic", True, False))
    except Exception:
        pass
    try:
        if journal():
            gaps.append(Gap("journal", "System messages", "Read the messages the whole system writes, on Diagnostics & Logs. Without it only your own apps' "
                            "messages are shown.", "utilities-terminal-symbolic", True, True))
    except Exception:
        pass
    try:
        if extension is None:
            from px_center.shell_extension import ShellExtensionManager
            extension = ShellExtensionManager()
        status = extension.status()
        if status.can_start:
            if not status.installed or not status.up_to_date:
                gaps.append(Gap("extension", "Top bar and desktop widgets", "Live figures in the top bar and as widgets on your desktop. "
                                + ("A newer version came with this update." if status.installed else "They need a small GNOME extension."),
                                "view-grid-symbolic", False, True))
            if status.extensions_off:
                gaps.append(Gap("extensions_off", "GNOME extensions", "Extensions are switched off for this account, so the top bar figures cannot show.",
                                "application-x-addon-symbolic", False, True))
    except Exception:
        pass
    try:
        from px_center import migration
        found = (leftovers or migration.old_install)()
        if found["extension"] is not None or found["units"]:
            gaps.append(Gap("old_install", "Leftovers of My Fedora Center", "This app's former name left its own top bar extension and background "
                            "services behind. They are turned off and moved to the trash; the ones that were on start again under the new name.",
                            "user-trash-symbolic", False, True))
    except Exception:
        pass
    try:
        if offer_login:
            from px_center import self_start
            if not (opens_at_login or self_start.is_on)():
                gaps.append(Gap("login", "Open PX-CENTER when you log in", "Recommended: its readings, history and reminders are there from the "
                                "start, without opening it each time. You can switch it off in Settings.", "system-run-symbolic", False, False))
    except Exception:
        pass
    return gaps


def password_step(gaps: list[Gap], user: str | None = None) -> Step | None:
    """One step for every gap that needs the password, so it is typed once. None when none does."""
    parts = []
    keys = {gap.key for gap in gaps if gap.password}
    if "power" in keys: parts.append(power_access.enable_script())
    if "journal" in keys:
        name = user or getpass.getuser()
        if not name or not name.replace("-", "").replace("_", "").replace(".", "").isalnum(): return None   # never a name that could be read as more than a name
        parts.append(f"/usr/sbin/usermod -aG systemd-journal {shlex.quote(name)}")
    if not parts: return None
    return Step("Give what this app needs", ("pkexec", "/usr/bin/sh", "-c", " && ".join(f"( {part} )" for part in parts)),
                done="Done. What needs a new login works after you log out and back in.")


def give_without_password(gaps: list[Gap], extension=None) -> dict[str, bool]:
    """The gaps that need no password (the extension), done now. {key: done}."""
    if extension is None:
        from px_center.shell_extension import ShellExtensionManager
        extension = ShellExtensionManager()
    results = {}
    for gap in gaps:
        if gap.password: continue
        try:
            if gap.key == "old_install":
                from px_center import migration
                results[gap.key] = migration.remove_old(); continue
            if gap.key == "login":
                from px_center import self_start
                results[gap.key] = self_start.turn_on(); continue
            results[gap.key] = extension.install() if gap.key == "extension" else extension.turn_extensions_on() if gap.key == "extensions_off" else False
        except Exception: results[gap.key] = False
    return results
