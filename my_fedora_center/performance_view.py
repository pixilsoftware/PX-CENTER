"""Performance: Resources (devices with live graphs) and Apps (apps grouped over processes)."""
from __future__ import annotations

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from my_fedora_center.apps_view import AppsView
from my_fedora_center.design_system import PAGE_SIDE_MARGIN, LabeledButton, make_page_header
from my_fedora_center.resources_view import ResourcesView


class PerformanceView(Gtk.Box):
    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14, vexpand=True)
        self.set_margin_top(28); self.set_margin_bottom(20); self.set_margin_start(PAGE_SIDE_MARGIN); self.set_margin_end(PAGE_SIDE_MARGIN)
        self._active = False
        self.resources = ResourcesView(); self.apps = AppsView()
        self.stack = Adw.ViewStack(vexpand=True)
        self.stack.add_titled_with_icon(self.resources, "resources", "Resources", "power-profile-performance-symbolic")
        self.stack.add_titled_with_icon(self.apps, "apps", "Apps", "preferences-desktop-apps-symbolic")
        switcher = Adw.InlineViewSwitcher(stack=self.stack) if hasattr(Adw, "InlineViewSwitcher") else Adw.ViewSwitcher(stack=self.stack)
        # The page's name on the left like every other page, with the two views' switch on the same line.
        top = Gtk.Box(spacing=12); header = make_page_header("Performance"); header.set_hexpand(True); top.append(header)
        switcher.set_halign(Gtk.Align.END); switcher.set_valign(Gtk.Align.CENTER); top.append(switcher); self.append(top); self.append(self.stack)
        self.stack.connect("notify::visible-child-name", lambda *_args: self._sync_monitoring())
        self.button = LabeledButton("Refresh", "view-refresh-symbolic"); self.button.connect("clicked", self.refresh); self.header_action = self.button

    def refresh(self, *_args: object) -> None:
        (self.apps if self.stack.get_visible_child_name() == "apps" else self.resources).refresh()

    def set_monitoring(self, active: bool) -> None:
        self._active = active; self._sync_monitoring()

    def _sync_monitoring(self) -> None:
        # Only the visible tab samples, and only while the Performance page is open.
        visible = self.stack.get_visible_child_name()
        self.resources.set_monitoring(self._active and visible == "resources")
        self.apps.set_monitoring(self._active and visible == "apps")
