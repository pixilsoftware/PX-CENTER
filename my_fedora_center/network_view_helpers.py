"""Formatting helpers shared by the Network page modules."""
from __future__ import annotations

from datetime import datetime

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from my_fedora_center.network_usage import format_usage_bytes


def format_bytes(value: int | None) -> str:
    return format_usage_bytes(value) if value is not None else "Unavailable"


def tracking_note(state: str, shown, active) -> str:
    """The line under the tracking button: is data being counted now, and on which network.
    `shown` is the network chosen in the list; `active` the one this computer is on (None: not counted)."""
    if state == "Off": return f"Counting is off · showing {shown.ssid}"
    if state == "Unavailable": return f"Counting could not be started · showing {shown.ssid}"
    if active is None: return f"Not counting now: no Wi-Fi or cable connection · showing {shown.ssid}"
    if active.profile_id != shown.profile_id: return f"Counting on {active.ssid} now · showing {shown.ssid}"
    return f"Counting on {shown.ssid} now" + (" · a moment was missed, so the totals are marked partly recorded" if state == "Partial" else "")


def session_duration_text(started: datetime, ended: datetime | None) -> str:
    if ended is None:
        return "Ongoing"
    seconds = int((ended - started).total_seconds())
    if seconds < 0:
        return "Duration unavailable"
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {seconds}s" if minutes else f"{seconds}s"
