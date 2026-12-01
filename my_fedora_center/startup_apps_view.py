"""Read-only Startup Applications page."""
from __future__ import annotations

from pathlib import Path
import threading
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango

from my_fedora_center.text import plural
from my_fedora_center.startup_apps import StartupCollector, StartupEntry, StartupScan
from my_fedora_center.startup_control import add_startup, added_here, remove_startup, set_startup, toggle_reason
from my_fedora_center.charts import LegendList, SegmentedBar
from my_fedora_center.design_system import LoadingBody, make_page_header, make_caption, make_insight_card, make_insight_meta, PAGE_SIDE_MARGIN, make_page_container, make_row_icon_button, LabeledButton, make_control_flow, make_detail_expander


def described(description: str | None, detail: str) -> str:
    """An app's own description followed by what this page found out about it, as two sentences. Descriptions are written
    by each app's maker and mostly end without a full stop, which ran the two together."""
    text = (description or "").strip() or "No description available."
    if text[-1] not in ".!?…": text += "."
    return f"{text} {detail}".strip()


class StartupAppsView(Gtk.ScrolledWindow):
    def __init__(self) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._collector = StartupCollector(); self._busy = False; self._active = False; self._cancel = threading.Event(); self._scan: StartupScan | None = None
        clamp = make_page_container(); self.set_child(clamp)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); clamp.set_child(content)
        content.append(make_page_header("Startup Applications", "Apps and helpers set to start when you log in. Use the switch to stop one from starting; parts of the desktop itself cannot be turned off here. This is separate from system services."))
        controls = make_control_flow(max_children=3)
        self.filter = Gtk.DropDown.new_from_strings(["All", "Starts at login", "Turned off", "Other"]); self.filter.connect("notify::selected", lambda *_args: self._render()); controls.append(self.filter)
        self.search = Gtk.SearchEntry(placeholder_text="Search startup applications"); self.search.set_hexpand(True); self.search.connect("search-changed", lambda *_args: self._render()); controls.append(self.search)
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.connect("clicked", self.refresh)
        self.add_button = LabeledButton("Add App…", "list-add-symbolic"); self.add_button.add_css_class("suggested-action"); self.add_button.connect("clicked", self._ask_add)
        self.add_button.set_tooltip_text("Choose an installed app to start when you log in")
        actions = Gtk.Box(spacing=6); actions.append(self.add_button); actions.append(self.refresh_button); self.header_action = actions; content.append(controls)
        self.status = Gtk.Label(label="Reading the startup list…", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)
        self.summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10); content.append(self.summary)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0); self.rows.add_css_class("row-list"); content.append(self.rows)
        self.details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5); self.details.add_css_class("performance-summary"); self.details.set_visible(False); content.append(self.details)
        self.loading = LoadingBody(content, self.status, (4, 6))   # grey cards hold the page's place until its first figures arrive

    def set_active(self, active: bool) -> None:
        self._active = active
        if active and self._scan is None: self.refresh()
        elif not active: self._cancel.set()

    def refresh(self, *_args: object) -> None:
        if self._busy: return
        self._busy = True; self._cancel = threading.Event(); self.refresh_button.set_sensitive(False); self.status.set_label("Reading local startup configuration…")
        threading.Thread(target=self._worker, args=(self._cancel,), daemon=True).start()

    def _worker(self, cancelled: threading.Event) -> None:
        GLib.idle_add(self._present, self._collector.scan(cancelled), cancelled)

    def _present(self, scan: StartupScan, cancelled: threading.Event) -> bool:
        self._busy = False; self.refresh_button.set_sensitive(True)
        if cancelled.is_set() or not self._active:
            # Left before it finished: the grey cards stay for the next read. Came back while the cancelled read was still
            # winding down (so the new one was refused as busy): start it now, or the page would say "Reading…" for ever.
            if self._active and self._scan is None: self.refresh()
            return GLib.SOURCE_REMOVE
        self.loading.done()
        message = getattr(self, "_after_refresh", None); self._after_refresh = None   # what a switch just did, said once
        self._scan = scan; self.status.set_label(message or f"{plural(len(scan.entries), 'startup entry', 'startup entries')} found at {scan.checked_at.strftime('%H:%M')}.")
        self._clear(self.details); self.details.set_visible(False); self._render(); return GLib.SOURCE_REMOVE

    @staticmethod
    def _clear(box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child:
            following = child.get_next_sibling(); box.remove(child); child = following

    @staticmethod
    def _label(text: str, detail: bool = False) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0, wrap=True)
        if detail: label.add_css_class("summary-detail")
        return label

    def _matching(self, entry: StartupEntry) -> bool:
        query = self.search.get_text().casefold()
        if query and query not in entry.name.casefold() and query not in (entry.description or "").casefold(): return False
        selected = self.filter.get_selected()
        return selected == 0 or (selected == 1 and entry.state == "Configured to start") or (selected == 2 and entry.state == "Disabled") or (selected == 3 and entry.state not in ("Configured to start", "Disabled"))

    def _render(self) -> None:
        self._clear(self.summary); self._clear(self.rows); self.rows.set_visible(self._scan is not None)
        if self._scan is None: return
        entries = self._scan.entries; enabled = sum(item.state == "Configured to start" for item in entries); disabled = sum(item.state == "Disabled" for item in entries); other = len(entries) - enabled - disabled
        total = max(1, len(entries))
        parts = [("Starts at login", enabled, "good"), ("Turned off", disabled, None), ("Other", other, "muted1")]
        card = make_insight_card("Startup overview", make_insight_meta(plural(len(entries), "entry", "entries")))
        bar = SegmentedBar(); bar.set_parts([part for part in parts if part[1]], total, lambda value: plural(value, "entry", "entries")); card.append(bar)
        legend = LegendList(); legend.set_parts([(name, role, f"{value} · {value * 100 / total:.0f}%") for name, value, role in parts]); card.append(legend)
        card.append(make_caption(f"{enabled} of {plural(len(entries), 'entry', 'entries')} {'is' if enabled == 1 else 'are'} set to start when you log in. "
                                 + (f"{other} cannot start here (made for another desktop, a missing program, or a condition)." if other else "Every other entry is turned off.")))
        card.append(make_caption("An entry set to start is not proof that it did start, or that it slows startup down."))
        self.summary.append(card)
        for message in self._scan.messages: self.summary.append(self._label(message, True))
        matches = [entry for entry in entries if self._matching(entry)]
        if not matches:
            self.rows.append(self._label("No startup applications match the current filter.", True)); return
        for entry in matches:
            card = Gtk.Grid(column_spacing=12, row_spacing=4); card.add_css_class("startup-app-row")
            icon = Gtk.Image.new_from_icon_name(entry.icon_name); icon.set_pixel_size(24); icon.set_valign(Gtk.Align.START); icon.add_css_class("metric-icon"); card.attach(icon, 0, 0, 1, 3)
            name = self._label(entry.name); name.add_css_class("startup-app-name"); name.set_hexpand(True); name.set_ellipsize(Pango.EllipsizeMode.END); card.attach(name, 1, 0, 1, 1)
            detail = self._label(described(entry.description, entry.detail), True); detail.set_lines(2); detail.set_ellipsize(Pango.EllipsizeMode.END); card.attach(detail, 1, 1, 1, 1)
            source = self._label(entry.source, True); card.attach(source, 1, 2, 1, 1)
            state = self._label({"Configured to start": "Starts at login", "Disabled": "Turned off"}.get(entry.state, entry.state)); state.add_css_class("startup-app-state"); state.add_css_class(self._state_css(entry)); state.set_valign(Gtk.Align.START); card.attach(state, 2, 0, 1, 1)
            reason = toggle_reason(entry, self._collector.config_home)
            switch = Gtk.Switch(active=entry.state == "Configured to start", valign=Gtk.Align.START, sensitive=reason is None)
            switch.set_tooltip_text(reason or ("Starts when you log in. Turn off to stop that." if entry.state == "Configured to start" else "Turned off. Turn on to start it when you log in."))
            switch.update_property([Gtk.AccessibleProperty.LABEL], [f"Start {entry.name} when you log in"])
            switch.connect("state-set", self._toggled, entry); card.attach(switch, 3, 0, 1, 2)
            button = make_row_icon_button("Details", "go-next-symbolic"); button.set_valign(Gtk.Align.START); button.connect("clicked", lambda _button, item=entry: self._show_details(item)); card.attach(button, 4, 0, 1, 2); self.rows.append(card)

    def _toggled(self, switch: Gtk.Switch, state: bool, entry: StartupEntry) -> bool:
        """Turn one entry on or off for this person; the list is read again so the switch shows what is really on disk."""
        self._change(lambda: set_startup(entry, state, self._collector.config_home, self._collector.config_dirs), entry.name)
        return False

    @staticmethod
    def _state_css(entry: StartupEntry) -> str:
        if entry.state == "Configured to start": return "startup-app-configured"
        if entry.state == "Disabled": return "startup-app-disabled"
        return "diagnostic-severity-neutral"

    def _show_details(self, entry: StartupEntry) -> None:
        self.details.set_visible(True); self._clear(self.details)
        heading = self._label(entry.name); heading.add_css_class("summary-title"); self.details.append(heading)
        description = self._label(described(entry.description, entry.detail), True); self.details.append(description)
        fields = (("Desktop entry", entry.filename), ("Configuration path", str(entry.path)), ("Source", entry.source), ("State", entry.state), ("OnlyShowIn", "; ".join(entry.only_show_in) or "Not set"), ("NotShowIn", "; ".join(entry.not_show_in) or "Not set"), ("GNOME autostart phase", entry.gnome_phase or "Not set"), ("Startup delay", f"{entry.delay_seconds} seconds" if entry.delay_seconds is not None else "Not set"), ("TryExec", entry.try_exec or "Not set; not executed"), ("Autostart condition", entry.condition or "Not set"), ("Exec configuration", entry.exec_line or "Unavailable; never executed"))
        technical = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for name, value in fields: technical.append(self._label(f"{name}: {value}", True))
        self.details.append(make_detail_expander("Configuration details", technical))
        if added_here(entry.path):  # only what was added from this page can be taken out of the list; everything else has its switch
            remove = Gtk.Button(label="Remove from Startup", halign=Gtk.Align.START); remove.set_margin_top(6)
            remove.connect("clicked", lambda *_a, item=entry: self._change(lambda: remove_startup(item, self._collector.config_home), item.name)); self.details.append(remove)

    def _change(self, action, name: str) -> None:
        """Run one change to the startup list and say what happened; the list is read again from disk."""
        try: message = action()
        except (ValueError, OSError, GLib.Error) as error:
            message = f"{name} was not changed: {error}."
        self.refresh(); self._after_refresh = message

    def _ask_add(self, *_args) -> None:
        """A searchable list of installed apps; choosing one adds it to startup."""
        listed = {entry.filename for entry in (self._scan.entries if self._scan else ())}
        apps = sorted((app for app in Gio.AppInfo.get_all() if app.should_show() and app.get_id() and app.get_id() not in listed and getattr(app, "get_filename", lambda: None)()),
                      key=lambda app: (app.get_display_name() or "").casefold())
        dialog = Adw.Dialog(title="Add an App to Startup", content_width=480, content_height=600)
        toolbar = Adw.ToolbarView(); toolbar.add_top_bar(Adw.HeaderBar())
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10); body.set_margin_top(6); body.set_margin_bottom(14); body.set_margin_start(14); body.set_margin_end(14)
        note = self._label("The app you choose opens by itself each time you log in. You can switch it off or remove it here at any time.", True); body.append(note)
        search = Gtk.SearchEntry(placeholder_text="Search your apps"); body.append(search)
        choices = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); choices.add_css_class("boxed-list"); choices.set_valign(Gtk.Align.START)
        for app in apps:
            row = Adw.ActionRow(title=GLib.markup_escape_text(app.get_display_name() or app.get_id()), subtitle=GLib.markup_escape_text(app.get_description() or ""), activatable=True)
            row.set_subtitle_lines(1); row.app = app; row.search_text = f"{app.get_display_name()} {app.get_description() or ''} {app.get_id()}".casefold()
            icon = Gtk.Image(pixel_size=32)
            if app.get_icon() is not None: icon.set_from_gicon(app.get_icon())
            else: icon.set_from_icon_name("application-x-executable-symbolic")
            row.add_prefix(icon); row.add_suffix(Gtk.Image.new_from_icon_name("list-add-symbolic")); choices.append(row)
        choices.set_filter_func(lambda row: search.get_text().casefold().strip() in row.search_text)
        search.connect("search-changed", lambda *_a: choices.invalidate_filter())
        def chosen(_list, row) -> None:
            app = row.app; dialog.close()
            self._change(lambda: add_startup(Path(app.get_filename()), app.get_id(), self._collector.config_home), app.get_display_name() or app.get_id())
        choices.connect("row-activated", chosen)
        scroll = Gtk.ScrolledWindow(vexpand=True); scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC); scroll.set_child(choices); body.append(scroll)
        toolbar.set_content(body); dialog.set_child(toolbar); dialog.present(self.get_root()); search.grab_focus()
