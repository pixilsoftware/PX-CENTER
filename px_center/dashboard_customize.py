"""Customize Dashboard: choose which tiles and cards show, and their order."""
from __future__ import annotations

from typing import Callable

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from px_center.settings import CHOICES

TILE_TITLES = {"cpu": "CPU", "memory": "Memory", "storage": "Main drive", "battery": "Battery", "network": "Download", "temperature": "Processor heat", "gpu": "Graphics card"}
CARD_TITLES = {"activity": "Activity chart", "panel": "Needs attention and quick look", "memory": "Where memory goes",
               "temperatures": "Temperatures", "processes": "Top processes", "wifi": "Data used per day",
               "power": "Power", "changes": "Recent changes", "week": "This week, day by day"}


def full_order(shown: tuple[str, ...], every: tuple[str, ...]) -> list[str]:
    """Shown items in their chosen order, then the hidden ones in their default order."""
    return list(shown) + [name for name in every if name not in shown]


def move(order: list[str], name: str, step: int) -> list[str]:
    """The order with name moved one place up (-1) or down (+1); unchanged at either end."""
    index = order.index(name); target = index + step
    if not 0 <= target < len(order): return list(order)
    result = list(order); result[index], result[target] = result[target], result[index]
    return result


class ListEditor:
    """One preferences group: a switch per item to show it, and buttons to move it."""

    def __init__(self, title: str, description: str, titles: dict[str, str], key: str, shown: tuple[str, ...], changed: Callable[[], None]) -> None:
        self.titles = titles; self.key = key; self.changed = changed
        self.order = full_order(shown, CHOICES[key]); self.shown = set(shown)
        self.group = Adw.PreferencesGroup(title=title, description=description); self.rows: list[Adw.ActionRow] = []
        self._build()

    def _build(self) -> None:
        for row in self.rows: self.group.remove(row)
        self.rows = []; self._buttons = {}
        for index, name in enumerate(self.order):
            row = Adw.ActionRow(title=self.titles[name])
            switch = Gtk.Switch(active=name in self.shown, valign=Gtk.Align.CENTER)
            switch.update_property([Gtk.AccessibleProperty.LABEL], [f"Show {self.titles[name]}"])
            switch.connect("notify::active", self._toggled, name); row.add_prefix(switch); row.set_activatable_widget(switch)
            for icon, step, label in (("go-up-symbolic", -1, "Move up"), ("go-down-symbolic", 1, "Move down")):
                button = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=label); button.add_css_class("flat")
                button.update_property([Gtk.AccessibleProperty.LABEL], [f"{label}: {self.titles[name]}"])
                button.set_sensitive(0 <= index + step < len(self.order))
                button.connect("clicked", self._moved, name, step); row.add_suffix(button); self._buttons[(name, step)] = button
            self.group.add(row); self.rows.append(row)

    def value(self) -> tuple[str, ...]:
        return tuple(name for name in self.order if name in self.shown)

    def _toggled(self, switch: Gtk.Switch, _param, name: str) -> None:
        (self.shown.add if switch.get_active() else self.shown.discard)(name); self.changed()

    def _moved(self, _button: Gtk.Button, name: str, step: int) -> None:
        self.order = move(self.order, name, step); self._build(); self.changed()
        # Keep keyboard focus on the same button of the moved row, so repeated presses keep moving it.
        row = self.rows[self.order.index(name)]
        target = self._buttons.get((name, step))
        if target is not None and target.get_sensitive(): target.grab_focus()
        else: row.grab_focus()

    def reset(self) -> None:
        self.order = list(CHOICES[self.key]); self.shown = set(self.order); self._build()


class CustomizeDialog(Adw.Dialog):
    def __init__(self, tiles: tuple[str, ...], cards: tuple[str, ...], apply: Callable[[tuple[str, ...], tuple[str, ...]], None]) -> None:
        super().__init__(title="Customize Dashboard", content_width=520, content_height=680)
        self.apply = apply
        toolbar = Adw.ToolbarView(); header = Adw.HeaderBar(); toolbar.add_top_bar(header)
        reset = Gtk.Button(label="Reset"); reset.set_tooltip_text("Show everything in the original order"); reset.connect("clicked", self._reset); header.pack_start(reset)
        page = Adw.PreferencesPage()
        page.set_description("Changes apply right away and are remembered.")
        self.tiles = ListEditor("Tiles", "The small live figures across the top.", TILE_TITLES, "dashboard_tiles", tiles, self._changed)
        self.cards = ListEditor("Cards", "Charts and lists below the tiles. Cards fill the width, so hiding one never leaves a gap.", CARD_TITLES, "dashboard_cards", cards, self._changed)
        page.add(self.tiles.group); page.add(self.cards.group)
        toolbar.set_content(page); self.set_child(toolbar)

    def _changed(self) -> None:
        self.apply(self.tiles.value(), self.cards.value())

    def _reset(self, *_args) -> None:
        self.tiles.reset(); self.cards.reset(); self._changed()
