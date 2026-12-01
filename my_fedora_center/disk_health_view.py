"""Disk Health: one status per drive from its own SMART report, with every value it shares."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from my_fedora_center.charts import MeterBar, RangeMeter
from my_fedora_center.design_system import LoadingBody, make_page_header, PAGE_SIDE_MARGIN, LabeledButton, make_caption, make_insight_card, make_insight_meta, make_page_container, esc
from dataclasses import replace

from my_fedora_center.disk_health import BAD, CAUTION, GOOD, UNKNOWN, DiskHealthCollector, DriveHealth, HealthScan, admin_read_reason, read_with_admin
from my_fedora_center.storage_cleanup import format_bytes

STATUS_ICONS = {GOOD: "security-high-symbolic", CAUTION: "security-medium-symbolic", BAD: "security-low-symbolic"}
STATUS_CSS = {GOOD: "health-good", CAUTION: "health-caution", BAD: "health-bad"}
STATUS_MEANING = {
    GOOD: "The drive reports no problems.",
    CAUTION: "The drive still works but reports something to watch. Make sure your backups are current.",
    BAD: "The drive reports a serious problem. Back up your files now and plan to replace it.",
}
SELFTEST_POLL_SECONDS = 5
SELFTEST_RESULTS = {"success": "The self-test passed.", "aborted": "The self-test was stopped before it finished.",
                    "fatal": "The self-test failed. Back up your files now.", "interrupted": "The self-test was interrupted.",
                    "error_read": "The self-test found read errors. Back up your files now.", "error_unknown": "The self-test failed. Back up your files now."}


def status_text(drive: DriveHealth) -> str:
    if drive.status in STATUS_ICONS:
        return f"{drive.status} ({drive.health_percent}%)" if drive.health_percent is not None else drive.status
    return "No health data"


def hours_text(hours: int | None) -> str:
    if hours is None: return "Not reported"
    return f"{hours:,} hours ({hours / 24:,.0f} days)" if hours >= 48 else f"{hours} hours"


class DiskHealthView(Gtk.ScrolledWindow):
    def __init__(self, collector: DiskHealthCollector | None = None) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.collector = collector or DiskHealthCollector(); self._busy = False; self._scan: HealthScan | None = None
        self._selected: str | None = None; self._poll: int | None = None
        self._selftests: dict[str, str | None] = {}  # last self-test state per drive, to notice when one finishes
        self._admin: dict[str, DriveHealth] = {}     # drives read with administrator rights, kept while they stay connected
        self._raw: HealthScan | None = None          # the last scan as the system gave it
        self.on_result = lambda: None  # set by the window to refresh the Dashboard
        container = make_page_container(); self.set_child(container)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); container.set_child(content)
        content.append(make_page_header("Disk Health", "Each drive's own SMART report, read without administrator rights where the system allows it. A Good status cannot predict a sudden failure, so keep backups."))
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.connect("clicked", lambda *_a: self.refresh()); self.header_action = self.refresh_button
        self.status = Gtk.Label(label="Reading drives…", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)
        self.drive_strip = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.SINGLE, column_spacing=12, row_spacing=12, homogeneous=True, min_children_per_line=1, max_children_per_line=4)
        self.drive_strip.connect("selected-children-changed", self._strip_changed); content.append(self.drive_strip)
        self.detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16); content.append(self.detail)
        self.toasts = Adw.ToastOverlay(); self.toasts.set_child(Gtk.Box()); content.append(self.toasts)
        self.loading = LoadingBody(content, self.status, (3, 5, 5))   # grey cards hold the page's place until its first figures arrive

    # ---- lifecycle -------------------------------------------------------------------
    def set_active(self, active: bool) -> None:
        if active and self._scan is None: self.refresh()
        if not active: self._stop_polling()

    def refresh(self) -> None:
        if self._busy: return
        self._busy = True; self.refresh_button.set_sensitive(False)
        threading.Thread(target=lambda: GLib.idle_add(self._show, self.collector.scan()), daemon=True).start()

    def _show(self, scan: HealthScan) -> bool:
        self._busy = False; self.loading.done(); self.refresh_button.set_sensitive(True); self._raw = scan
        # A drive the person read with administrator rights keeps that reading while it stays connected: the system still cannot read it.
        self._admin = {drive.object_path: self._admin[drive.object_path] for drive in scan.drives
                       if drive.object_path in self._admin and drive.status == UNKNOWN and self._admin[drive.object_path].serial == drive.serial}
        scan = replace(scan, drives=tuple(self._admin.get(drive.object_path, drive) for drive in scan.drives))
        self._scan = scan; self.on_result()
        position = self.get_vadjustment().get_value()  # rebuilding must not jump the page back to the top
        for drive in scan.drives:
            before = self._selftests.get(drive.object_path)
            if before == "inprogress" and drive.selftest != "inprogress":
                self.toasts.add_toast(Adw.Toast(title=f"{drive.model}: {SELFTEST_RESULTS.get(drive.selftest, f'self-test ended ({drive.selftest})')}", timeout=8))
            self._selftests[drive.object_path] = drive.selftest
        if scan.message:
            self.status.set_label(scan.message)
        else:
            worst = next((status for status in (BAD, CAUTION) if any(drive.status == status for drive in scan.drives)), None)
            count = len(scan.drives)
            summary = f"{count} drive{'s' if count != 1 else ''} checked at {scan.checked_at:%H:%M:%S}. "
            summary += {BAD: "At least one drive reports a serious problem.", CAUTION: "At least one drive reports something to watch."}.get(worst, "No drive reports a problem.")
            # No drive at all is not "no problem": nothing was checked, and the page must say so instead of sounding reassuring.
            if count == 0: summary = (f"Checked at {scan.checked_at:%H:%M:%S}: no drive on this computer shares health data with the system, so nothing could be checked. "
                                      "That is usual inside a virtual machine and for some USB drives and memory cards. It says nothing about the drive's condition.")
            self.status.set_label(summary)
        chosen = self._selected   # emptying the strip clears the selection: remember the drive being looked at, so a refresh stays on it
        child = self.drive_strip.get_first_child()
        while child: following = child.get_next_sibling(); self.drive_strip.remove(child); child = following
        for drive in scan.drives: self.drive_strip.append(self._drive_tile(drive))
        self.drive_strip.set_visible(len(scan.drives) > 1)   # with one drive there is nothing to choose between: its card would only repeat the status below
        paths = [drive.object_path for drive in scan.drives]
        index = paths.index(chosen) if chosen in paths else 0
        if scan.drives: self.drive_strip.select_child(self.drive_strip.get_child_at_index(index))
        else: self._show_drive(None)
        if any(drive.selftest == "inprogress" for drive in scan.drives): self._start_polling()
        else: self._stop_polling()
        GLib.idle_add(lambda: (self.get_vadjustment().set_value(position), GLib.SOURCE_REMOVE)[1])
        return GLib.SOURCE_REMOVE

    def _start_polling(self) -> None:
        if self._poll is None: self._poll = GLib.timeout_add_seconds(SELFTEST_POLL_SECONDS, lambda: (self.refresh(), GLib.SOURCE_CONTINUE)[1])

    def _stop_polling(self) -> None:
        if self._poll is not None: GLib.source_remove(self._poll); self._poll = None

    # ---- drive strip --------------------------------------------------------------------
    def _drive_tile(self, drive: DriveHealth) -> Gtk.FlowBoxChild:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4); box.add_css_class("health-tile")
        top = Gtk.Box(spacing=8)
        icon = Gtk.Image.new_from_icon_name(STATUS_ICONS.get(drive.status, "drive-harddisk-symbolic")); icon.add_css_class(STATUS_CSS.get(drive.status, "health-unknown")); top.append(icon)
        state = Gtk.Label(label=status_text(drive), xalign=0); state.add_css_class("health-tile-status"); state.add_css_class(STATUS_CSS.get(drive.status, "health-unknown")); top.append(state)
        temperature = Gtk.Label(label=f"{drive.temperature:.0f} °C" if drive.temperature is not None else "", xalign=1, hexpand=True); temperature.add_css_class("fact-value"); top.append(temperature)
        box.append(top)
        name = Gtk.Label(label=drive.model, xalign=0, ellipsize=Pango.EllipsizeMode.END); name.add_css_class("device-title"); name.set_tooltip_text(drive.model); box.append(name)
        meta = Gtk.Label(label=f"{drive.interface} · {format_bytes(drive.size)}", xalign=0); meta.add_css_class("metric-detail"); box.append(meta)
        child = Gtk.FlowBoxChild(); child.set_child(box); child.drive = drive
        child.update_property([Gtk.AccessibleProperty.LABEL], [f"{drive.model}: {status_text(drive)}"])
        return child

    def _strip_changed(self, flowbox: Gtk.FlowBox) -> None:
        selected = flowbox.get_selected_children()
        drive = selected[0].drive if selected else None
        self._selected = drive.object_path if drive else None
        self._show_drive(drive)

    # ---- one drive ---------------------------------------------------------------------
    def _show_drive(self, drive: DriveHealth | None) -> None:
        child = self.detail.get_first_child()
        while child: following = child.get_next_sibling(); self.detail.remove(child); child = following
        if drive is None: return
        # One under the other, full width like every other card. (A grid here measured the cards without knowing their
        # width, so each wrapped sentence was given room for extra lines and the status card ended in an empty band.)
        self.detail.append(self._status_card(drive)); self.detail.append(self._facts_card(drive))
        if drive.details: self.detail.append(self._details_card(drive))
        if drive.can_selftest: self.detail.append(self._selftest_card(drive))

    def _status_card(self, drive: DriveHealth) -> Gtk.Box:
        card = make_insight_card("Health status", make_insight_meta("From the drive's SMART report")); card.add_css_class("hero-card")
        row = Gtk.Box(spacing=12)
        icon = Gtk.Image.new_from_icon_name(STATUS_ICONS.get(drive.status, "dialog-question-symbolic")); icon.set_pixel_size(40); icon.add_css_class(STATUS_CSS.get(drive.status, "health-unknown")); row.append(icon)
        value = Gtk.Label(label=status_text(drive), xalign=0); value.add_css_class("hero-value"); value.add_css_class(STATUS_CSS.get(drive.status, "health-unknown")); row.append(value)
        card.append(row)
        if drive.health_percent is not None:
            meter = MeterBar(); meter.set_fraction(drive.health_percent / 100, f"{drive.health_percent}% of rated write life remaining"); card.append(meter)
        if drive.reasons:
            for reason in drive.reasons:
                item = Gtk.Label(label=f"• {reason[0].upper()}{reason[1:]}.", xalign=0, wrap=True); item.add_css_class("insight-caption"); card.append(item)
        meaning = STATUS_MEANING.get(drive.status, drive.smart_note or "This drive's health could not be read.")
        if drive.health_percent is not None: meaning += f" The percentage is the share of its rated write life left, by the maker's own count."
        card.append(make_caption(meaning))
        # A drive the system cannot read by itself: offer the reading with administrator rights, and offer it again
        # after one was made, because those figures are only as new as the moment the button was pressed.
        unread = next((item for item in (self._raw.drives if self._raw else ()) if item.object_path == drive.object_path), drive)
        if unread.status == UNKNOWN and unread.device:
            reason = admin_read_reason(unread); again = drive.object_path in self._admin
            if reason is None:
                button = Gtk.Button(label="Read Again" if again else "Read with Administrator Rights", halign=Gtk.Align.START)
                if not again: button.add_css_class("suggested-action")
                button.connect("clicked", self._read_as_admin, unread); card.append(button)
                card.append(make_caption("The system asks for your password. It only reads the drive's own report; nothing on the drive is changed."))
            else:
                card.append(make_caption(reason))
        if drive.temperature is not None:
            limits = " · ".join(text for text in (f"warning at {drive.warning_temperature:.0f} °C" if drive.warning_temperature else "",
                                                   f"critical at {drive.critical_temperature:.0f} °C" if drive.critical_temperature else "") if text)
            temperature = Gtk.Label(label=f"Temperature {drive.temperature:.0f} °C" + (f" ({limits})" if limits else ""), xalign=0, wrap=True)
            temperature.add_css_class("fact-value"); card.append(temperature)
            limit = drive.warning_temperature or drive.critical_temperature
            gauge = RangeMeter(); gauge.set_reading(drive.temperature, None, None, limit, max(100.0, (limit or 0) + 10)); card.append(gauge)
            if limit: card.append(make_caption(f"The bar is the temperature now; the tick marks the drive's own limit. It is {limit - drive.temperature:.0f} °C below that limit."))
        return card

    def _facts_card(self, drive: DriveHealth) -> Gtk.Box:
        card = make_insight_card("Drive", make_insight_meta(drive.interface))
        grid = Gtk.Grid(column_spacing=16, row_spacing=6); card.append(grid)
        facts = [("Model", drive.model), ("Serial number", drive.serial or "Not reported"), ("Firmware", drive.firmware or "Not reported"),
                 ("Capacity", format_bytes(drive.size)), ("Type", "Hard disk" if drive.rotational else "Solid state" if drive.rotational is False else "Not reported"),
                 ("Powered on", hours_text(drive.power_on_hours)), ("Power cycles", f"{drive.power_cycles:,}" if drive.power_cycles is not None else "Not reported"),
                 ("Data read", format_bytes(drive.data_read) if drive.data_read is not None else "Not reported"),
                 ("Data written", format_bytes(drive.data_written) if drive.data_written is not None else "Not reported"),
                 ("Unsafe shutdowns", f"{drive.unsafe_shutdowns:,}" if drive.unsafe_shutdowns is not None else "Not reported")]
        for row, (name, value) in enumerate(facts):
            key = Gtk.Label(label=name, xalign=0); key.add_css_class("metric-label"); grid.attach(key, 0, row, 1, 1)
            text = Gtk.Label(label=value, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=name == "Serial number", hexpand=True)
            text.add_css_class("fact-value"); grid.attach(text, 1, row, 1, 1)
        if drive.smart_note: card.append(make_caption(drive.smart_note))
        return card

    def _details_card(self, drive: DriveHealth) -> Gtk.Box:
        card = make_insight_card("SMART details", make_insight_meta(f"{len(drive.details)} values"))
        listing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); listing.add_css_class("boxed-list"); card.append(listing)
        for item in drive.details:
            row = Adw.ActionRow(title=esc(item.name), subtitle=esc(item.note)); row.set_subtitle_lines(2)
            value = Gtk.Label(label=item.value, xalign=1); value.add_css_class("fact-value"); row.add_suffix(value); listing.append(row)
        return card

    def _selftest_card(self, drive: DriveHealth) -> Gtk.Box:
        card = make_insight_card("Self-test", make_insight_meta("Runs inside the drive"))
        running = drive.selftest == "inprogress"
        if running:
            remaining = drive.selftest_remaining
            done = None if remaining is None else max(0, 100 - remaining)
            title = Gtk.Label(label="Starting the self-test…" if not done else f"Self-test running: {done}% done", xalign=0); title.add_css_class("summary-title"); card.append(title)
            bar = Gtk.ProgressBar(); bar.set_fraction((done or 0) / 100); card.append(bar)
            card.append(make_caption(f"This page follows it every {SELFTEST_POLL_SECONDS} seconds. You can keep using the computer; the test only reads and checks."))
        else:
            result = SELFTEST_RESULTS.get(drive.selftest, "No self-test result is reported." if drive.selftest is None else f"Last self-test: {drive.selftest}.")
            title = Gtk.Label(label=result, xalign=0, wrap=True); title.add_css_class("summary-title")
            if drive.selftest in ("fatal", "error_read", "error_unknown"): title.add_css_class("health-bad")
            card.append(title)
            card.append(make_caption("A short self-test takes about two minutes. It only reads and checks; your files are not changed. The system may ask for your password."))
        button = Gtk.Button(label="Run Short Self-Test", halign=Gtk.Align.START); button.set_sensitive(not running)
        button.connect("clicked", self._start_selftest, drive); card.append(button)
        return card

    def _read_as_admin(self, button: Gtk.Button, drive: DriveHealth) -> None:
        button.set_sensitive(False); button.set_label("Waiting for your password…")
        threading.Thread(target=lambda: GLib.idle_add(self._admin_read_done, drive, *read_with_admin(drive)), daemon=True).start()

    def _admin_read_done(self, drive: DriveHealth, updated: DriveHealth | None, error: str | None) -> bool:
        if updated is None:
            self.toasts.add_toast(Adw.Toast(title=f"Could not read {drive.model}: {error}", timeout=8))
        else:
            self._admin[drive.object_path] = updated
            if updated.status == UNKNOWN: self.toasts.add_toast(Adw.Toast(title=f"{drive.model} did not hand over health data.", timeout=8))
        if self._raw is not None: self._show(self._raw)   # also brings the button back after a refusal
        return GLib.SOURCE_REMOVE

    def _start_selftest(self, button: Gtk.Button, drive: DriveHealth) -> None:
        button.set_sensitive(False)
        def work():
            error = self.collector.start_selftest(drive)
            GLib.idle_add(self._selftest_started, error)
        threading.Thread(target=work, daemon=True).start()

    def _selftest_started(self, error: str | None) -> bool:
        self.toasts.add_toast(Adw.Toast(title=f"Could not start the self-test: {error}" if error else "Self-test started. This page updates until it finishes.", timeout=6))
        self.refresh(); return GLib.SOURCE_REMOVE
