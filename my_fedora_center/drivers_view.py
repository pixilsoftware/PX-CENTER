"""The Drivers page: does every important part have a driver, and is the newest system core in use."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from my_fedora_center.design_system import LoadingBody, make_page_header, PAGE_SIDE_MARGIN, LabeledButton, esc, make_caption, make_insight_card, make_insight_meta, make_page_container
from my_fedora_center.drivers import DriverReport, read_report, summary
from my_fedora_center.text import plural

KIND_ICONS = {"Graphics": "video-display-symbolic", "Wi-Fi": "network-wireless-symbolic", "Network cable": "network-wired-symbolic", "Bluetooth": "bluetooth-symbolic",
              "Sound": "audio-speakers-symbolic", "Camera": "camera-web-symbolic", "Storage": "drive-harddisk-symbolic", "USB ports": "media-removable-symbolic"}


class DriversView(Gtk.ScrolledWindow):
    def __init__(self, read=read_report) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._read = read; self._busy = False; self._report: DriverReport | None = None
        self.navigate = lambda _page: None   # set by the window: opens Maintenance for firmware and old kernels
        container = make_page_container(); self.set_child(container)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); container.set_child(content)
        content.append(make_page_header("Drivers", "A driver is the piece of software that lets the system use a part of the computer. Most come built into the system and update with it. "
                                   "This page shows whether each important part has one. Nothing is changed from here."))
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.connect("clicked", lambda *_a: self.refresh()); self.header_action = self.refresh_button
        self.status = Gtk.Label(label="Reading the computer's parts…", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)

        self.parts_meta = make_insight_meta("")
        self.parts_card = make_insight_card("Parts and their drivers", self.parts_meta); content.append(self.parts_card)
        self.parts_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.parts_list.add_css_class("boxed-list"); self.parts_card.append(self.parts_list)
        self.parts_card.append(make_caption("Only the kinds of part you would notice are listed: for these, no driver means the part does not work. The name in the small print is the driver itself."))

        self.kernel_meta = make_insight_meta("")
        self.kernel_card = make_insight_card("System core (kernel)", self.kernel_meta); content.append(self.kernel_card)
        self.kernel_headline = Gtk.Label(xalign=0, wrap=True); self.kernel_headline.add_css_class("summary-title"); self.kernel_card.append(self.kernel_headline)
        self.kernel_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.kernel_list.add_css_class("boxed-list"); self.kernel_card.append(self.kernel_list)
        self.kernel_card.append(make_caption("The kernel carries almost every driver. The system keeps a few versions so an older one can be chosen at start-up if a new one misbehaves. "
                                             "Old versions are removed on the Maintenance page."))
        self.maintenance_button = LabeledButton("Open Maintenance", "applications-utilities-symbolic"); self.maintenance_button.set_halign(Gtk.Align.START)
        self.maintenance_button.connect("clicked", lambda *_a: self.navigate("maintenance")); self.kernel_card.append(self.maintenance_button)

        self.outside_meta = make_insight_meta("")
        self.outside_card = make_insight_card("Drivers added from outside the system", self.outside_meta); content.append(self.outside_card)
        self.outside_text = Gtk.Label(xalign=0, wrap=True); self.outside_text.add_css_class("summary-detail"); self.outside_card.append(self.outside_text)
        self.secure_text = make_caption(""); self.outside_card.append(self.secure_text)
        self.loading = LoadingBody(content, self.status, (6, 3, 2))   # grey cards hold the page's place until its first figures arrive

    # ---- lifecycle --------------------------------------------------------------------------
    def set_active(self, active: bool) -> None:
        if active and self._report is None: self.refresh()

    def refresh(self) -> None:
        if self._busy: return
        self._busy = True; self.refresh_button.set_sensitive(False)
        def work():
            try: report, error = self._read(), None
            except Exception as failure:   # the button must come back whatever happens
                report, error = None, type(failure).__name__
            GLib.idle_add(self._show, report, error)
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _clear(listing: Gtk.ListBox) -> None:
        child = listing.get_first_child()
        while child: following = child.get_next_sibling(); listing.remove(child); child = following

    def _show(self, report: DriverReport | None, error: str | None) -> bool:
        self._busy = False; self.loading.done(); self.refresh_button.set_sensitive(True)
        if report is None:
            self.status.set_label(f"The computer's parts could not be read ({error}). Choose Refresh to try again."); return GLib.SOURCE_REMOVE
        self._report = report
        self.status.set_label(summary(report))
        for name in ("health-good", "health-attention"): self.status.remove_css_class(name)
        # ---- parts
        self._clear(self.parts_list)
        self.parts_meta.set_label(plural(len(report.parts), "part"))
        for part in report.parts:
            detail = (f"Driver: {part.driver}." + (f" {part.note}" if part.note else "")) if part.working else "No driver is in use, so this part does not work. Install the pending updates; if it still has none, the system has no driver for it yet."
            row = Adw.ActionRow(title=esc(f"{part.kind}: {part.name}"), subtitle=esc(detail)); row.set_subtitle_lines(4)
            row.add_prefix(Gtk.Image.new_from_icon_name(KIND_ICONS.get(part.kind, "application-x-firmware-symbolic")))
            state = Gtk.Image.new_from_icon_name("object-select-symbolic" if part.working else "dialog-warning-symbolic"); state.add_css_class("health-good" if part.working else "health-attention")
            state.set_tooltip_text("Has a driver" if part.working else "No driver"); row.add_suffix(state)
            row.update_property([Gtk.AccessibleProperty.LABEL], [f"{part.kind}, {part.name}: {'has a driver' if part.working else 'no driver'}. {detail}"])
            self.parts_list.append(row)
        # ---- kernel
        kernels = report.kernels
        self._clear(self.kernel_list)
        self.kernel_meta.set_label(plural(len(kernels.installed), "version") + " installed" if kernels.installed else "")
        if kernels.restart_needed: self.kernel_headline.set_label(f"A newer version is installed ({kernels.newest}). It takes over the next time the computer restarts.")
        elif kernels.installed and kernels.running not in kernels.installed: self.kernel_headline.set_label(f"The version in use ({kernels.running}) is no longer installed; the newest installed one starts at the next restart.")
        else: self.kernel_headline.set_label("The newest installed version is the one in use." if kernels.installed else f"In use: {kernels.running}.")
        for version in kernels.installed:
            row = Adw.ActionRow(title=esc(version), subtitle="In use now" if version == kernels.running else ("Newest: starts at the next restart" if version == kernels.newest else "Kept as a fallback"))
            if version == kernels.running: row.add_prefix(Gtk.Image.new_from_icon_name("media-playback-start-symbolic"))
            self.kernel_list.append(row)
        self.kernel_list.set_visible(bool(kernels.installed))
        # ---- outside drivers and Secure Boot
        self.outside_meta.set_label(plural(len(report.outside), "driver") if report.outside else "None")
        self.outside_text.set_label(("In use: " + ", ".join(report.outside) + ". These were installed in addition to the system (for example a graphics maker's own driver or a virtual machine's). "
                                     "They have to be rebuilt for every new kernel, which their packages do by themselves.") if report.outside
                                    else "Every driver in use came with the system itself, so drivers update together with it.")
        self.secure_text.set_label({True: "Secure Boot is on: a driver added from outside only loads if it is signed with a key this computer trusts.",
                                    False: "Secure Boot is off: drivers added from outside load without being checked against a trusted key.",
                                    None: "Secure Boot does not apply to this computer, or its state could not be read."}[report.secure_boot])
        return GLib.SOURCE_REMOVE
