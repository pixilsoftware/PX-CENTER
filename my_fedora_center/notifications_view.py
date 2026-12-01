"""The Notifications page: what needed attention, newest first, each row opening the page that shows it."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from my_fedora_center.design_system import make_page_header, PAGE_SIDE_MARGIN, LabeledButton, make_page_container
from my_fedora_center.notifications import CATEGORIES, NotificationCenter, describe_time
from my_fedora_center.task_panel import confirm
from my_fedora_center.text import plural


class NotificationsView(Gtk.ScrolledWindow):
    def __init__(self, center: NotificationCenter, navigate: Callable[[str], None] | None = None) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.center = center; self.navigate = navigate or (lambda _page: None)
        self.on_changed: Callable[[], None] = lambda: None   # set by the window: the unread count changed
        container = make_page_container(); self.set_child(container)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); container.set_child(content)
        content.append(make_page_header("Notifications", "What needed your attention, newest first. Choose a row to open the page that shows it. Settings decides which kinds you get; nothing here leaves this computer."))
        self.clear_button = LabeledButton("Clear All", "user-trash-symbolic"); self.clear_button.connect("clicked", self._ask_clear); self.header_action = self.clear_button
        self.summary = Gtk.Label(xalign=0, wrap=True); self.summary.add_css_class("page-status"); content.append(self.summary)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.list.add_css_class("boxed-list"); self.list.add_css_class("panel-list")
        self.list.connect("row-activated", self._activated); content.append(self.list)
        self.empty = Adw.StatusPage(icon_name="preferences-system-notifications-symbolic", title="Nothing to tell you yet",
                                    description="When something needs attention (a nearly full drive, a hot processor, important updates) it is listed here.")
        self.empty.set_vexpand(True); content.append(self.empty)
        footer = Gtk.Box(spacing=12)
        self.silenced = Gtk.Label(xalign=0, wrap=True, hexpand=True); self.silenced.add_css_class("metric-detail"); footer.append(self.silenced)
        self.unmute_button = Gtk.Button(label="Turn All Back On", valign=Gtk.Align.CENTER); self.unmute_button.connect("clicked", lambda *_a: (self.center.unmute_all(), self.render())); footer.append(self.unmute_button)
        content.append(footer)
        actions = Gio.SimpleActionGroup()
        for name in ("hour", "tomorrow", "mute"):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            action.connect("activate", lambda _action, key, name=name: self._silence(name, key.get_string())); actions.add_action(action)
        self.insert_action_group("notifications", actions)
        self.render()

    def set_active(self, active: bool) -> None:
        """Opening the page shows what is new, then counts it as read; the highlight stays until the page is left."""
        if active:
            self.render()
            if self.center.unread: self.center.mark_read(); self.on_changed()
        else:
            self.render()

    def render(self) -> None:
        child = self.list.get_first_child()
        while child:
            following = child.get_next_sibling(); self.list.remove(child); child = following
        items = self.center.newest_first(); now = datetime.now()
        self.list.set_visible(bool(items)); self.empty.set_visible(not items); self.clear_button.set_sensitive(bool(items)); self.summary.set_visible(bool(items))
        unread = sum(1 for item in items if not item.read)
        self.summary.set_label(f"{plural(len(items), 'notification')}" + (f", {unread} new" if unread else "") + f". The newest {self.center.limit} are kept.")
        for item in items:
            # Rows read their text as markup: a plain "&" (as in "Storage & Cleanup") would otherwise blank the whole line.
            row = Adw.ActionRow(title=GLib.markup_escape_text(item.title), subtitle=GLib.markup_escape_text(item.body), activatable=True); row.set_subtitle_lines(3); row.page_name = item.page
            icon = Gtk.Image.new_from_icon_name(CATEGORIES.get(item.category, ("", "dialog-information-symbolic", "", None))[1]); icon.add_css_class("metric-icon"); icon.set_valign(Gtk.Align.CENTER)
            row.add_prefix(icon)
            when = Gtk.Label(label=describe_time(item.when, now)); when.add_css_class("insight-meta"); when.set_valign(Gtk.Align.CENTER); row.add_suffix(when)
            if not item.read:
                row.add_css_class("notification-unread")
                badge = Gtk.Label(label="New"); badge.add_css_class("update-badge"); badge.add_css_class("badge-bugfix"); badge.set_valign(Gtk.Align.CENTER); row.add_suffix(badge)
            if item.key:
                menu = Gio.Menu()
                for label, action in (("Snooze for an Hour", "hour"), ("Snooze Until Tomorrow", "tomorrow"), ("Don’t Notify About This Again", "mute")):
                    menu.append(label, f"notifications.{action}::{item.key}")
                more = Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=menu, valign=Gtk.Align.CENTER, tooltip_text="Snooze or silence this"); more.add_css_class("flat")
                more.update_property([Gtk.AccessibleProperty.LABEL], [f"Snooze or silence: {item.title}"]); row.add_suffix(more)
            row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
            self.list.append(row)
        silenced = len(self.center.muted) + len(self.center.snoozed)
        self.silenced.set_visible(bool(silenced)); self.unmute_button.set_visible(bool(silenced))
        self.silenced.set_label(f"{plural(len(self.center.muted), 'thing')} silenced for good and {len(self.center.snoozed)} snoozed. They stay off this list until you turn them back on.")

    def _silence(self, action: str, key: str) -> None:
        now = datetime.now()
        if action == "hour": self.center.snooze(key, now + timedelta(hours=1))
        elif action == "tomorrow": self.center.snooze(key, (now + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0))
        else: self.center.mute(key)
        self.render()

    def _activated(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        page = getattr(row, "page_name", None)
        if page: self.navigate(page)

    def _ask_clear(self, *_args) -> None:
        confirm(self, "Clear all notifications?", "The list is emptied. Things that are still true are not announced again until they change.", "Clear",
                lambda: (self.center.clear(), self.render(), self.on_changed()), destructive=True)
