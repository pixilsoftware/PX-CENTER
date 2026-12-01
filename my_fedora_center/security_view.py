"""The Security page: is this computer protected, what the firewall lets in, and who may change the system."""
from __future__ import annotations

import shutil
import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from my_fedora_center.design_system import LoadingBody, make_page_header, PAGE_SIDE_MARGIN, LabeledButton, esc, make_caption, make_insight_card, make_insight_meta, make_page_container
from my_fedora_center.security import (ATTENTION, GOOD, INFO, OTHER_SERVICES, SERVICES, Check, Firewall, Snapshot, already_open, firewall_on_step, firewall_steps,
                                       read_snapshot, service_ports)
from my_fedora_center.task_panel import TaskPanel, confirm
from my_fedora_center.text import plural

STATE_ICONS = {GOOD: ("object-select-symbolic", "health-good"), ATTENTION: ("dialog-warning-symbolic", "health-attention"), INFO: ("dialog-information-symbolic", "health-unknown")}
PAGE_NAMES = {"updates": "System Updates"}


def change_text(name: str, allow: bool) -> str:
    """What allowing or blocking one kind of connection means, for the confirmation."""
    if allow: return f"{SERVICES[name][1]}\n\nIt stays allowed until you block it again here."
    text = "Other computers will no longer be able to use this on this computer. It stays blocked until you allow it again here."
    return text + ("\n\nIf you manage this computer from another one over the network, you will lose that connection." if name == "ssh" else "")


class SecurityView(Gtk.ScrolledWindow):
    def __init__(self, read=read_snapshot) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._read = read; self._busy = False; self._snapshot: Snapshot | None = None
        self.navigate = lambda _page: None   # set by the window: opens the page that helps with a check
        container = make_page_container(); self.set_child(container)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); container.set_child(content)
        content.append(make_page_header("Security", "Whether this computer is protected, what the firewall lets in from the network, and who may change the system. Everything is read without a password."))
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.connect("clicked", lambda *_a: self.refresh()); self.header_action = self.refresh_button
        self.status = Gtk.Label(label="Reading the security settings…", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)

        self.overview = make_insight_card("Protection", make_insight_meta("What is on, and what to know")); content.append(self.overview)
        self.check_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.check_list.add_css_class("boxed-list"); self.overview.append(self.check_list)

        self.firewall_meta = make_insight_meta("")
        self.firewall_card = make_insight_card("What the firewall lets in", self.firewall_meta); self.firewall_card.set_visible(False); content.append(self.firewall_card)
        self.firewall_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.firewall_list.add_css_class("boxed-list"); self.firewall_card.append(self.firewall_list)
        self.firewall_note = make_caption("The firewall decides which connections that other computers start may reach this one. Connections you start yourself (browsing, updates) always work. "
                                          "Allow something only while you use it; a change stays until you change it back.")
        self.firewall_card.append(self.firewall_note)
        self.task = TaskPanel(); self.firewall_card.append(self.task)

        self.accounts_meta = make_insight_meta("")
        self.accounts_card = make_insight_card("Accounts on this computer", self.accounts_meta); self.accounts_card.set_visible(False); content.append(self.accounts_card)
        self.account_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.account_list.add_css_class("boxed-list"); self.accounts_card.append(self.account_list)
        self.accounts_card.append(make_caption("An administrator may install software and change system settings after typing their password. A standard account can use the computer but cannot change the system."))
        self.manage_button = LabeledButton("Manage Accounts in Settings", "system-users-symbolic"); self.manage_button.set_halign(Gtk.Align.START)
        self.manage_button.connect("clicked", self._open_accounts); self.manage_button.set_visible(shutil.which("gnome-control-center") is not None); self.accounts_card.append(self.manage_button)
        self.loading = LoadingBody(content, self.status, (4, 4, 3))   # grey cards hold the page's place until its first figures arrive

    # ---- lifecycle --------------------------------------------------------------------------
    def set_active(self, active: bool) -> None:
        if active and self._snapshot is None: self.refresh()

    def refresh(self) -> None:
        if self._busy: return
        self._busy = True; self.refresh_button.set_sensitive(False)
        def work():
            try: snapshot, error = self._read(), None
            except Exception as failure:   # the button must come back whatever happens
                snapshot, error = None, f"{type(failure).__name__}"
            GLib.idle_add(self._show, snapshot, error)
        threading.Thread(target=work, daemon=True).start()

    def _show(self, snapshot: Snapshot | None, error: str | None) -> bool:
        self._busy = False; self.loading.done(); self.refresh_button.set_sensitive(True)
        if snapshot is None:
            self.status.set_label(f"The security settings could not be read ({error}). Choose Refresh to try again."); return GLib.SOURCE_REMOVE
        self._snapshot = snapshot
        attention = [check for check in snapshot.checks if check.state == ATTENTION]
        self.status.set_label(f"{plural(len(attention), 'thing')} to look at: {', '.join(check.title for check in attention)}." if attention else "Nothing here needs your attention.")
        self._show_checks(snapshot); self._show_firewall(snapshot.firewall); self._show_accounts(snapshot)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _clear(listing: Gtk.ListBox) -> None:
        child = listing.get_first_child()
        while child: following = child.get_next_sibling(); listing.remove(child); child = following

    # ---- the overview -----------------------------------------------------------------------
    def _show_checks(self, snapshot: Snapshot) -> None:
        self._clear(self.check_list)
        for check in snapshot.checks:
            row = Adw.ActionRow(title=esc(f"{check.title}: {check.headline}"), subtitle=esc(check.detail)); row.set_subtitle_lines(4)
            icon_name, css = STATE_ICONS.get(check.state, ("dialog-question-symbolic", "health-unknown"))
            icon = Gtk.Image.new_from_icon_name(icon_name); icon.add_css_class(css); row.add_prefix(icon)
            row.update_property([Gtk.AccessibleProperty.LABEL], [f"{check.title}: {check.headline} {check.detail}"])
            if check.fix == "firewall-on":
                button = Gtk.Button(label="Turn On…", valign=Gtk.Align.CENTER); button.add_css_class("suggested-action"); button.connect("clicked", self._ask_firewall_on); row.add_suffix(button)
            elif check.page in PAGE_NAMES:
                button = Gtk.Button(label=f"Open {PAGE_NAMES[check.page]}", valign=Gtk.Align.CENTER); button.connect("clicked", lambda _button, page=check.page: self.navigate(page)); row.add_suffix(button)
            self.check_list.append(row)

    # ---- the firewall -----------------------------------------------------------------------
    def _show_firewall(self, firewall: Firewall) -> None:
        self._clear(self.firewall_list)
        usable = firewall.installed and firewall.running and bool(firewall.zone)
        self.firewall_card.set_visible(usable or self.task.running)
        if not usable: return
        self.firewall_meta.set_label(f"For networks that use the usual settings ({firewall.zone})")
        def add(title: str, subtitle: str, state: str, button: Gtk.Widget | None = None) -> None:
            row = Adw.ActionRow(title=esc(title), subtitle=esc(subtitle)); row.set_subtitle_lines(3)
            label = Gtk.Label(label=state); label.add_css_class("metric-detail"); label.set_valign(Gtk.Align.CENTER); row.add_suffix(label)
            if button is not None: button.set_valign(Gtk.Align.CENTER); row.add_suffix(button)
            self.firewall_list.append(row)
        for name in firewall.services:   # what is allowed now, first
            if name in SERVICES:
                covered = already_open(service_ports(name), firewall.ports)
                button = None
                if not covered:
                    button = Gtk.Button(label="Block…"); button.update_property([Gtk.AccessibleProperty.LABEL], [f"Block: {SERVICES[name][0]}"]); button.connect("clicked", self._ask_change, name, False)
                add(SERVICES[name][0], SERVICES[name][1], "Allowed", button)
            else:
                add(OTHER_SERVICES.get(name, name), "Allowed by this system's default settings." if name in OTHER_SERVICES else "A kind of connection this page has no plain name for.", "Allowed")
        for port in firewall.ports:
            add(f"Ports {port.split('/')[0].replace('-', ' to ')} ({port.split('/')[-1].upper()})", "Any program on this computer that listens on these ports can be reached from the network.", "Open")
        for name, (title, meaning) in SERVICES.items():   # then what could be allowed
            if name in firewall.services: continue
            ports = service_ports(name)
            if not ports: continue   # this system's firewall does not know the service
            if already_open(ports, firewall.ports):
                add(title, f"{meaning} Its ports are inside the open range above, so it can already be reached.", "Open anyway")
            else:
                button = Gtk.Button(label="Allow…"); button.update_property([Gtk.AccessibleProperty.LABEL], [f"Allow: {title}"]); button.connect("clicked", self._ask_change, name, True)
                add(title, meaning, "Blocked", button)

    def _ask_change(self, _button: Gtk.Button, name: str, allow: bool) -> None:
        if self.task.running or self._snapshot is None: return
        firewall = self._snapshot.firewall; title, meaning = SERVICES[name]
        body = change_text(name, allow) + "\n\nYou will be asked for your password."
        steps = firewall_steps(firewall.zone, name, allow)
        confirm(self, f"{'Allow' if allow else 'Block'}: {title}?", body, "Allow" if allow else "Block",
                lambda: self.task.run(f"{'Allowing' if allow else 'Blocking'}: {title}", steps, lambda _result: self.refresh(), "firewall.log",
                                      note="This takes a few seconds. Connections that are already open are not cut off."), destructive=not allow)

    def _ask_firewall_on(self, *_args: object) -> None:
        if self.task.running: return
        self.firewall_card.set_visible(True)
        confirm(self, "Turn the firewall on?", "Connections that other computers start are filtered again, and the firewall starts with the computer from now on. "
                "What you start yourself (browsing, updates) keeps working.\n\nYou will be asked for your password.", "Turn On",
                lambda: self.task.run("Turning the firewall on", [firewall_on_step()], lambda _result: self.refresh(), "firewall.log", note="This takes a few seconds."))

    # ---- accounts ---------------------------------------------------------------------------
    def _show_accounts(self, snapshot: Snapshot) -> None:
        self._clear(self.account_list)
        self.accounts_card.set_visible(bool(snapshot.accounts))
        self.accounts_meta.set_label(plural(len(snapshot.accounts), "account"))
        for account in snapshot.accounts:
            row = Adw.ActionRow(title=esc(account.label), subtitle=esc(f"Signs in as {account.name}"))
            row.add_prefix(Gtk.Image.new_from_icon_name("avatar-default-symbolic"))
            role = Gtk.Label(label="Administrator" if account.administrator else "Standard"); role.add_css_class("metric-detail"); role.set_valign(Gtk.Align.CENTER); row.add_suffix(role)
            self.account_list.append(row)

    def _open_accounts(self, *_args: object) -> None:
        try: Gio.AppInfo.create_from_commandline("gnome-control-center users", "Settings", Gio.AppInfoCreateFlags.NONE).launch([], None)
        except GLib.Error as error: self.status.set_label(f"The system settings could not be opened: {error.message}")
