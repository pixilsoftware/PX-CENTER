"""Small shared builders for Network page cards, labels and buttons.

Mixin for NetworkView; methods moved verbatim from network_view.py."""
from __future__ import annotations

from datetime import datetime

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Pango
from my_fedora_center.network_usage import format_usage_bytes


class NetworkWidgetsMixin:
    @staticmethod
    def _label(text: str, detail: bool = False) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0, wrap=True)
        if detail:
            label.add_css_class("summary-detail")
        return label

    @staticmethod
    def _labeled_button(label: str, icon_name: str) -> Gtk.Button:
        content = Adw.ButtonContent(label=label, icon_name=icon_name)
        button = Gtk.Button(child=content)
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        return button

    @staticmethod
    def _clear(box: Gtk.Widget) -> None:
        child = box.get_first_child()
        while child:
            following = child.get_next_sibling()
            box.remove(child)
            child = following

    @staticmethod
    def _flow(max_children: int, css_class: str, spacing: int = 12) -> Gtk.FlowBox:
        flow = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.NONE,
            column_spacing=spacing,
            row_spacing=spacing,
            min_children_per_line=1,
            max_children_per_line=max_children,
            hexpand=True,
        )
        flow.set_homogeneous(True)
        flow.set_valign(Gtk.Align.START)
        flow.add_css_class(css_class)
        return flow

    def _card_shell(
        self,
        title: str,
        icon_name: str,
        *,
        css_class: str = "network-dashboard-card",
    ) -> tuple[Gtk.Box, Gtk.Box]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, hexpand=True)
        card.set_valign(Gtk.Align.START)
        card.add_css_class(css_class)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        image = Gtk.Image.new_from_icon_name(icon_name)
        image.set_pixel_size(20)
        image.add_css_class("network-card-icon"); image.set_valign(Gtk.Align.CENTER)
        header.append(image)
        heading = self._label(title)
        heading.set_wrap(False)
        heading.set_ellipsize(Pango.EllipsizeMode.END)
        heading.set_hexpand(True)
        heading.add_css_class("network-card-title")
        header.append(heading)
        card.append(header)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7, hexpand=True)
        card.append(body)
        return card, body

    def _usage_cell(
        self,
        title: str,
        icon_name: str,
    ) -> tuple[Gtk.Box, tuple[Gtk.Label, Gtk.Label, Gtk.Label]]:
        cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, hexpand=True)
        cell.set_valign(Gtk.Align.START)
        cell.add_css_class("network-usage-cell")
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(16)
        icon.add_css_class("network-usage-icon"); icon.set_valign(Gtk.Align.CENTER)
        header.append(icon)
        heading = self._label(title)
        heading.set_wrap(False); heading.set_hexpand(True)
        heading.add_css_class("network-usage-title")
        header.append(heading)
        cell.append(header)
        value = self._label("Unavailable")
        value.add_css_class("network-usage-value")
        value.set_selectable(True)
        breakdown = self._label("Download unavailable · Upload unavailable", True)
        breakdown.add_css_class("network-transfer-breakdown")
        note = self._label("Waiting for local usage records.", True)
        note.add_css_class("network-card-note")
        cell.append(value)
        cell.append(breakdown)
        cell.append(note)
        return cell, (value, breakdown, note)
