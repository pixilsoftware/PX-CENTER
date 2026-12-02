"""Conservative, local-only icon lookup for process names."""
from __future__ import annotations

from pathlib import Path
import re
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio


def fallback_icon_name(process_name: str) -> str:
    if process_name.startswith(("kworker", "kthreadd", "migration", "rcu_")):
        return "system-run-symbolic"
    return "application-x-executable-symbolic"


class ProcessIconResolver:
    """Resolve exact, unambiguous local desktop-entry identities and cache them."""

    def __init__(self, app_infos: list[Gio.AppInfo] | None = None) -> None:
        self._apps = app_infos if app_infos is not None else Gio.AppInfo.get_all()
        self._cache: dict[str, Gio.Icon] = {}
        self._aliases = self._build_aliases()

    @staticmethod
    def _identity(value: str) -> str:
        return re.sub(r"[^a-z0-9]", "", value.casefold())

    def _build_aliases(self) -> dict[str, Gio.Icon]:
        candidates: dict[str, tuple[Gio.Icon, str] | None] = {}
        for app in self._apps:
            icon = app.get_icon()
            executable = app.get_executable()
            app_id = getattr(app, "get_id", lambda: None)()
            if not icon:
                continue
            aliases = set()
            if executable:
                aliases.add(self._identity(Path(executable).name))
            if app_id:
                desktop_id = app_id.removesuffix(".desktop")
                aliases.add(self._identity(desktop_id))
                aliases.add(self._identity(desktop_id.rsplit(".", 1)[-1]))
            source = app_id or executable or ""
            for alias in aliases:
                if not alias:
                    continue
                previous = candidates.get(alias)
                if previous is None and alias not in candidates:
                    candidates[alias] = (icon, source)
                elif previous is not None and previous[1] != source:
                    candidates[alias] = None
        return {alias: match[0] for alias, match in candidates.items() if match is not None}

    def icon_for(self, process_name: str) -> Gio.Icon:
        if process_name in self._cache:
            return self._cache[process_name]
        icon = self._aliases.get(self._identity(process_name))
        if icon is not None:
            self._cache[process_name] = icon
            return icon
        icon = Gio.ThemedIcon.new(fallback_icon_name(process_name))
        self._cache[process_name] = icon
        return icon
