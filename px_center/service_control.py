"""Starting, stopping and restarting services, and choosing whether they start with the computer (GTK-free).

System services are changed with systemctl through pkexec (the desktop asks for the password); a person's own
services need no password. Services the computer needs to start, sign in, stay online or stay secure are
protected: no action is offered for them, because stopping one can end the session or cut the connection.
"""
from __future__ import annotations

import re

from px_center.services import Service
from px_center.update_installer import Step

UNIT_NAME = re.compile(r"[A-Za-z0-9@_.:\\-]+\.service")
# Names (without ".service") that are never changed from this app.
PROTECTED = re.compile(
    r"^(systemd-.*|dbus.*|gdm|sddm|lightdm|greetd|user@.*|user-runtime-dir@.*|getty@.*|serial-getty@.*|polkit|NetworkManager.*|wpa_supplicant|iwd|"
    r"accounts-daemon|udisks2|upower|rtkit-daemon|plymouth.*|auditd|firewalld|dracut.*|kmod.*|lvm2.*|dm-event|selinux.*|sssd.*|initrd.*|emergency|rescue|"
    r"display-manager|sshd|chronyd|crond|"
    r"gnome-shell.*|org\.gnome\.Shell.*|org\.gnome\.SettingsDaemon.*|gnome-session.*|xdg-.*|pipewire.*|wireplumber|at-spi.*|gvfs.*|dconf.*|ibus.*|gnome-keyring.*|gcr-ssh-agent)$")
OWN = re.compile(r"^px-center-.*$")
PROTECTED_REASON = "The computer needs this service to start, sign in, stay online or stay secure, so it cannot be changed here."
OWN_REASON = "This service belongs to PX-CENTER. Turn it on or off in Settings instead."

# action -> (button, question, what it means, title while it runs, what success means, asks first?)
ACTIONS = {
    "start": ("Start", "Start {name}?", "The service starts running now.", "Starting {name}", "Started.", False),
    "stop": ("Stop", "Stop {name}?", "The service stops now. Whatever relies on it stops working until it is started again or the computer restarts. "
             "If you are not sure what it does, leave it as it is.", "Stopping {name}", "Stopped.", True),
    "restart": ("Restart", "Restart {name}?", "The service stops and starts again. Anything using it is interrupted for a moment.", "Restarting {name}", "Restarted.", True),
    "enable": ("Start with the Computer", "Start {name} with the computer?", "It will start by itself each time the computer starts. It is not started now.",
               "Turning on {name} at startup", "It now starts with the computer.", False),
    "disable": ("Do Not Start with the Computer", "Stop {name} from starting with the computer?",
                "It will no longer start by itself when the computer starts. If it is running now, it keeps running until you stop it or restart. "
                "If you are not sure what it does, leave it as it is: some services are needed for sound, printing, the network or signing in.",
                "Turning off {name} at startup", "It no longer starts with the computer.", True),
}


def short_name(service: Service) -> str:
    return service.name.removesuffix(".service")


def protected_reason(service: Service) -> str | None:
    """Why no action is offered for this service, or None when it may be changed."""
    name = short_name(service)
    if not UNIT_NAME.fullmatch(service.name): return "This service has an unusual name, so it is left as it is."
    if OWN.match(name): return OWN_REASON
    if PROTECTED.match(name): return PROTECTED_REASON
    return None


def available_actions(service: Service, unit_file_state: str | None) -> list[str]:
    """The actions that make sense right now, in the order they are shown; empty for a protected service."""
    if protected_reason(service) is not None: return []
    actions = ["stop", "restart"] if service.active_state in ("active", "activating", "reloading") else ["start"]
    if unit_file_state == "enabled": actions.append("disable")
    elif unit_file_state == "disabled": actions.append("enable")
    return actions


def startup_text(unit_file_state: str | None) -> str:
    """Whether it starts with the computer, in plain words."""
    return {"enabled": "Starts with the computer.", "enabled-runtime": "Starts with the computer until the next restart.",
            "disabled": "Does not start with the computer by itself.", "static": "Started by other services when they need it; it has no switch of its own.",
            "indirect": "Started through another service.", "masked": "Blocked from starting (masked).", "generated": "Created by the system at startup.",
            "alias": "Another name for a service."}.get(unit_file_state or "", "Whether it starts with the computer is not reported.")


def action_step(service: Service, action: str) -> Step:
    """The one command an action runs. Raises ValueError for a protected service or an unknown action."""
    if action not in ACTIONS: raise ValueError("unknown action")
    reason = protected_reason(service)
    if reason: raise ValueError(reason)
    name = short_name(service)
    command = ("systemctl", "--user", action, "--", service.name) if service.manager == "User services" else ("pkexec", "systemctl", action, "--", service.name)
    return Step(ACTIONS[action][3].format(name=name), command, done=ACTIONS[action][4])
