"""Installed Applications & Packages: browse what is installed and remove what you no longer use."""
from __future__ import annotations

import threading
import gi
gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk

from px_center.software import SoftwareCollector, SoftwareItem, SoftwareScan, filter_items, format_size, sort_items
from px_center.charts import MeterList
from px_center.exact_change import exact
from px_center.maintenance import offline_note, RemovalPreview, desktop_owner, flatpak_removal_step, package_removal_step, removal_preview
from px_center.task_panel import FLATPAK_NOTE, TaskPanel, confirm, notice, make_outside_banner, refuse_if_busy
from px_center.software_install import Candidate, InstallPreview, SearchResult, install_preview, install_step, search
from px_center.design_system import CardRow, LoadingBody, make_page_header, make_caption, make_insight_card, make_insight_meta, PAGE_SIDE_MARGIN, make_page_container, LabeledButton, make_detail_expander, hold, release


class SoftwareRow(GObject.Object):
    name = GObject.Property(type=str, default=""); version = GObject.Property(type=str, default=""); architecture = GObject.Property(type=str, default=""); source = GObject.Property(type=str, default=""); detail = GObject.Property(type=str, default="")
    def __init__(self, item: SoftwareItem) -> None:
        super().__init__(); self.item = item; self.icon = Gio.ThemedIcon.new(item.icon_name or "application-x-executable-symbolic")
        self.name = item.name; self.version = item.version or "—"; self.architecture = item.architecture or "—"; self.source = item.source; self.detail = item.summary or item.identifier


class SoftwareView(Gtk.ScrolledWindow):
    def __init__(self) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._collector = SoftwareCollector(); self._active = False; self._busy = False; self._cancel = threading.Event(); self._scan: SoftwareScan | None = None
        self._store = Gio.ListStore.new(SoftwareRow); self._selection = Gtk.SingleSelection.new(self._store); self._selection.connect("notify::selected-item", self._selected)
        clamp = make_page_container(); self.set_child(clamp)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); clamp.set_child(content)
        content.append(make_page_header("Installed Software", "See what is installed and remove what you no longer use. Apps are programs you open; packages also include parts the system itself needs, and those cannot be removed here."))
        content.append(make_outside_banner("Searching for software, installing and removing wait until it ends. The list below is from before it started."))
        # Finding and installing new software, from the same two sources the list below comes from.
        find = make_insight_card("Install new software", make_insight_meta("Flatpak apps and Fedora packages")); content.append(find)
        bar = Gtk.Box(spacing=10)
        self.find_entry = Gtk.SearchEntry(placeholder_text="Name of an app, for example VLC"); self.find_entry.set_hexpand(True); self.find_entry.connect("activate", self._find); bar.append(self.find_entry)
        self.find_button = LabeledButton("Search", "system-search-symbolic"); self.find_button.add_css_class("suggested-action"); self.find_button.connect("clicked", self._find); bar.append(self.find_button)
        find.append(bar)
        self.find_note = make_caption("Searches the app stores and software sources that are turned on for this computer; nothing is installed from anywhere else. "
                                      "Before anything is installed you see what comes with it and how much is downloaded.")
        find.append(self.find_note)
        # The progress of an install sits right here, above the results: pressing Install must show at once that it started.
        self.install_task = TaskPanel(); find.append(self.install_task)
        self.find_results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.find_results.add_css_class("boxed-list"); self.find_results.set_visible(False); find.append(self.find_results)
        controls = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=10, row_spacing=10, min_children_per_line=1, max_children_per_line=2, homogeneous=True); content.append(controls)   # two equal filters across the page
        self.view = Gtk.DropDown.new_from_strings(["Applications", "Packages", "Flatpak applications"]); self.view.connect("notify::selected", lambda *_args: self._render()); controls.append(self._filter_group("View", self.view))
        self.sort = Gtk.DropDown.new_from_strings(["Name", "Installed size", "Installation date"]); self.sort.connect("notify::selected", lambda *_args: self._render()); controls.append(self._filter_group("Sort", self.sort))
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.connect("clicked", self.refresh); self.header_action = self.refresh_button
        self.search = Gtk.SearchEntry(placeholder_text="Search this list"); self.search.set_hexpand(True); self.search.connect("search-changed", lambda *_args: self._render()); content.append(self.search)
        self.status = Gtk.Label(label="Reading the list of installed software…", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)
        self.summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        table = Gtk.ColumnView.new(self._selection); table.add_css_class("performance-table"); table.set_vexpand(True)
        table.append_column(self._column("Name", factory=self._application_factory(), expand=True)); table.append_column(self._column("Version", "version")); table.append_column(self._column("Architecture", "architecture")); table.append_column(self._column("Type", "source")); table.append_column(self._column("Description", "detail", True))
        scroll = Gtk.ScrolledWindow(vexpand=True); scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(420); scroll.set_max_content_height(560); scroll.set_propagate_natural_height(False)
        scroll.set_child(table); content.append(scroll); self._table_scroll = scroll
        self.task = TaskPanel(); content.append(self.task)
        self.details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5); self.details.add_css_class("performance-summary"); self.details.set_visible(False); content.append(self.details)
        content.append(self.summary)
        self.loading = LoadingBody(content, self.status, (6, 3))   # grey cards hold the page's place until its first figures arrive

    @staticmethod
    def _filter_group(title: str, control: Gtk.Widget) -> Gtk.Box:
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5); group.add_css_class("filter-group")
        label = Gtk.Label(label=title, xalign=0); label.add_css_class("filter-group-title"); group.append(label); group.append(control)
        return group

    def _column(self, title: str, prop: str | None = None, expand: bool = False, factory: Gtk.ListItemFactory | None = None) -> Gtk.ColumnViewColumn:
        if factory is not None:
            column = Gtk.ColumnViewColumn.new(title, factory); column.set_expand(expand); return column
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _factory, item: item.set_child(Gtk.Label(xalign=0, ellipsize=3, hexpand=expand)))
        def bind(_factory, item): hold(item, item.get_item().bind_property(prop, item.get_child(), "label", GObject.BindingFlags.SYNC_CREATE))
        factory.connect("bind", bind); factory.connect("unbind", lambda _factory, item: release(item))
        column = Gtk.ColumnViewColumn.new(title, factory); column.set_expand(expand); return column

    def _application_factory(self) -> Gtk.SignalListItemFactory:
        factory = Gtk.SignalListItemFactory()
        def setup(_factory, item):
            box = Gtk.Box(spacing=10)
            image = Gtk.Image(pixel_size=22); image.set_halign(Gtk.Align.START); box.append(image)
            label = Gtk.Label(xalign=0, ellipsize=3, hexpand=True); label.add_css_class("table-process-name"); box.append(label)
            item.set_child(box)
        factory.connect("setup", setup)
        def bind(_factory, item):
            image = item.get_child().get_first_child(); label = image.get_next_sibling()
            row = item.get_item(); image.set_from_gicon(row.icon)
            hold(item, row.bind_property("name", label, "label", GObject.BindingFlags.SYNC_CREATE))
        factory.connect("bind", bind); factory.connect("unbind", lambda _factory, item: release(item))
        return factory

    def set_active(self, active: bool) -> None:
        self._active = active
        if active and self._scan is None: self.refresh()
        elif not active: self._cancel.set()

    def refresh(self, *_args: object) -> None:
        if self._busy: return
        self._busy = True; self._cancel = threading.Event(); self.refresh_button.set_sensitive(False); self.status.set_label("Reading the list of installed software…")
        threading.Thread(target=self._worker, args=(self._cancel,), daemon=True).start()

    def _worker(self, cancelled: threading.Event) -> None:
        """Runs the read in a worker; an unexpected error clears the busy flag so sampling resumes."""
        try:
            self._worker_body(cancelled)
        except Exception:
            def failed() -> bool:  # say so and give the button back, instead of "Reading…" for ever
                self._busy = False; self.loading.done(); self.refresh_button.set_sensitive(True)
                self.status.set_label("The list of installed software could not be read. Choose Refresh to try again."); return GLib.SOURCE_REMOVE
            GLib.idle_add(failed)

    def _worker_body(self, cancelled: threading.Event) -> None:
        GLib.idle_add(self._present, self._collector.scan(cancelled), cancelled)

    def _present(self, scan: SoftwareScan, cancelled: threading.Event) -> bool:
        self._busy = False; self.refresh_button.set_sensitive(True)
        if cancelled.is_set() or not self._active:
            # Left before it finished: the grey cards stay for the next read. Came back while the cancelled read was still
            # winding down (so the new one was refused as busy): start it now, or the page would say "Reading…" for ever.
            if self._active and self._scan is None: self.refresh()
            return GLib.SOURCE_REMOVE
        self.loading.done()
        self._scan = scan; self.status.set_label(f"Updated at {scan.checked_at.strftime('%H:%M')}.")
        self._render(); return GLib.SOURCE_REMOVE

    @staticmethod
    def _clear(box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child: following = child.get_next_sibling(); box.remove(child); child = following

    def _show_largest(self, items) -> None:
        """Which installed packages take the most space (RPM metadata), as ranked bars with a caption."""
        sized = sorted((item for item in items if item.kind == "rpm_package" and item.size_bytes), key=lambda item: item.size_bytes, reverse=True)
        if not sized: return
        top = sized[:8]; total = sum(item.size_bytes for item in sized); largest = top[0].size_bytes
        card = make_insight_card("Largest packages", make_insight_meta("Installed size"))
        rows = MeterList(); rows.set_rows([(item.name, item.size_bytes / largest, format_size(item.size_bytes), f"{item.name} {item.version or ''} · {format_size(item.size_bytes)}") for item in top])
        card.append(rows)
        share = sum(item.size_bytes for item in top) * 100 / total
        card.append(make_caption(f"These {len(top)} of {len(sized)} packages account for {share:.0f}% of the {format_size(total)} that installed packages report. "
                                 "Sizes are package metadata, not space you would get back by removing them (shared files and dependencies stay)."))
        self.summary.append(card)

    def _render(self) -> None:
        self._clear(self.summary); self._store.remove_all()
        if self._scan is None: return
        items = self._scan.items; rpm = sum(item.kind == "rpm_package" for item in items); flatpak = sum(item.kind == "flatpak_application" for item in items); desktop = sum(item.kind == "desktop_application" for item in items)
        overview = make_insight_card("Software overview"); overview.add_css_class("software-summary-card"); self.summary.append(overview)
        states = {source.name: source.state for source in self._scan.sources}
        complete = lambda state: state in ("ready", "empty")
        flatpak_complete = all(complete(states.get(name, '')) for name in ('Flatpak applications (user)', 'Flatpak applications (system)'))
        cards = CardRow(3, least_width=220, spacing=10)
        for label, count, icon_name, is_complete in (("System packages", rpm, "package-x-generic-symbolic", complete(states.get("RPM packages", ""))), ("Flatpak apps", flatpak, "application-x-executable-symbolic", flatpak_complete), ("Other app launchers", desktop, "preferences-desktop-apps-symbolic", complete(states.get("Desktop applications", "")))):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5); card.add_css_class("metric-summary"); card.add_css_class("software-summary-card")
            header = Gtk.Box(spacing=8); icon = Gtk.Image.new_from_icon_name(icon_name); icon.add_css_class("metric-icon"); header.append(icon)
            title_label = Gtk.Label(label=label, xalign=0); title_label.add_css_class("metric-label"); header.append(title_label); card.append(header)
            value = Gtk.Label(label=str(count), xalign=0); value.add_css_class("metric-summary-value"); card.append(value)
            state = Gtk.Label(label="Complete" if is_complete else "Incomplete: some could not be read", xalign=0); state.add_css_class("summary-detail"); card.append(state); cards.append(card)
        overview.append(cards)
        note = Gtk.Label(label="Sizes are what each package reports, not the space you would get back by removing it. Shared Flatpak components are not counted.", xalign=0, wrap=True); note.add_css_class("summary-detail"); overview.append(note)
        source_details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for source in self._scan.sources:
            label = Gtk.Label(label=f"{source.name}: {source.message}", xalign=0, wrap=True); label.add_css_class("summary-detail"); source_details.append(label)
        overview.append(make_detail_expander("Where this list comes from", source_details))
        self._show_largest(items)
        kinds = (("flatpak_application", "desktop_application"), ("rpm_package",), ("flatpak_application",))[self.view.get_selected()]
        order = ("name", "size", "date")[self.sort.get_selected()]
        visible = sort_items(tuple(filter_items(items, self.search.get_text(), kinds)), order)
        for item in visible: self._store.append(SoftwareRow(item))
        # The table is as tall as its rows need, up to a full list: with a handful of apps a fixed height left an empty box under them.
        self._table_scroll.set_min_content_height(min(420, 44 + 40 * max(1, len(visible))))

    def _selected(self, _selection: Gtk.SingleSelection, _property: object) -> None:
        row = self._selection.get_selected_item(); self._clear(self.details); self.details.set_visible(row is not None)
        if row is None: return
        item = row.item
        header = Gtk.Box(spacing=10); header.add_css_class("software-details-header")
        icon = Gtk.Image.new_from_gicon(row.icon); icon.set_pixel_size(26); icon.add_css_class("metric-icon"); header.append(icon)
        title = Gtk.Label(label=item.name, xalign=0, hexpand=True, wrap=True); title.add_css_class("summary-title"); header.append(title); self.details.append(header)
        primary = Gtk.Label(label=item.summary or item.identifier, xalign=0, wrap=True); primary.add_css_class("summary-detail"); self.details.append(primary)
        fields = (("Identifier", item.identifier), ("Version", item.version or "Unavailable"), ("Type", item.source), ("Architecture", item.architecture or "Unavailable"), ("Vendor or origin", item.vendor or "Unavailable"), ("Scope", item.scope or "Unavailable"), ("Installed size", format_size(item.size_bytes)), ("Installation date", item.installed_at.strftime("%Y-%m-%d %H:%M:%S") if item.installed_at else "Unavailable"), ("Description", item.summary or "Unavailable"))
        technical = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for name, value in fields:
            line = Gtk.Label(label=f"{name}: {value}", xalign=0, wrap=True, selectable=True); line.add_css_class("summary-detail"); technical.append(line)
        self.details.append(make_detail_expander("Technical details", technical))
        remove = Gtk.Button(label="Remove…", halign=Gtk.Align.START); remove.add_css_class("destructive-action"); remove.set_margin_top(6)
        remove.connect("clicked", lambda *_a: self._ask_remove(item)); self.details.append(remove)

    # ---- removing ---------------------------------------------------------------------------
    # ---- finding and installing ------------------------------------------------------------
    def _find(self, *_args: object) -> None:
        query = self.find_entry.get_text().strip()
        if not query or getattr(self, "_finding", False): return
        if refuse_if_busy(self): return   # the search reads the package list, which would only wait
        self._finding = True; self.find_button.set_sensitive(False); self.find_note.set_label(f"Searching for “{query}”…")
        child = self.find_results.get_first_child()   # the last search's results must not sit under "Searching for" something else
        while child: following = child.get_next_sibling(); self.find_results.remove(child); child = following
        self.find_results.set_visible(False)
        def work():
            try: result = search(query)
            except Exception as error:   # the button must come back whatever happens
                result = SearchResult(note=f"The search could not be finished ({type(error).__name__}). Try again.")
            GLib.idle_add(self._show_found, query, result)
        threading.Thread(target=work, daemon=True).start()

    def _show_found(self, query: str, result: SearchResult) -> bool:
        self._finding = False; self.find_button.set_sensitive(True)
        child = self.find_results.get_first_child()
        while child: following = child.get_next_sibling(); self.find_results.remove(child); child = following
        for candidate in result.candidates:
            row = Adw.ActionRow(title=GLib.markup_escape_text(candidate.name), subtitle=GLib.markup_escape_text(f"{candidate.summary} · {candidate.source}" if candidate.summary else candidate.source))
            row.set_title_lines(1); row.set_subtitle_lines(2)
            row.add_prefix(Gtk.Image.new_from_icon_name("application-x-executable-symbolic" if candidate.kind == "flatpak" else "package-x-generic-symbolic"))
            if candidate.installed:
                label = Gtk.Label(label="Installed"); label.add_css_class("metric-detail"); row.add_suffix(label)
            else:
                button = Gtk.Button(label="Install…", valign=Gtk.Align.CENTER)
                button.update_property([Gtk.AccessibleProperty.LABEL], [f"Install {candidate.name}"])
                button.connect("clicked", self._ask_install, candidate); row.add_suffix(button); row.install_buttons = (button,)
                if self.install_task.running: button.set_sensitive(False)
            self.find_results.append(row)
        self.find_results.set_visible(bool(result.candidates))
        count = len(result.candidates)
        installed, self._installed_note = getattr(self, "_installed_note", ""), ""
        self.find_note.set_label(installed + (result.note or f"{count} result{'s' if count != 1 else ''} for “{query}”."))
        return GLib.SOURCE_REMOVE

    def _ask_install(self, button: Gtk.Button, candidate: Candidate) -> None:
        """Look first (no password, nothing changes), then show what installing would bring and ask."""
        if self.task.running or self.install_task.running: return
        if refuse_if_busy(self): return
        button.set_sensitive(False); button.set_label("Checking…")
        def work():
            try: preview = install_preview(candidate)
            except Exception: preview = InstallPreview(problem="What installing it would do could not be checked, so nothing was changed. Try again.")
            GLib.idle_add(self._confirm_install, button, candidate, preview)
        threading.Thread(target=work, daemon=True).start()

    def _confirm_install(self, button: Gtk.Button, candidate: Candidate, preview: InstallPreview) -> bool:
        button.set_sensitive(True); button.set_label("Install…")
        if preview.problem:
            notice(self, f"{candidate.name} was not installed", preview.problem); return GLib.SOURCE_REMOVE
        step = install_step(candidate)
        if candidate.kind == "rpm": step = exact(step, preview.plan)   # runs only if dnf would still do what is shown
        asks = ("You will be asked for your password." if candidate.kind == "rpm" else "You may be asked for your password." if candidate.scope == "system"
                else "It is installed for your account only, so no password is needed.")
        body = ("\n".join(f"• {line}" for line in preview.lines) + (f"\n\n{preview.size[0].upper()}{preview.size[1:]}." if preview.size else "")
                + (f"\n\n{preview.warning}" if preview.warning else "") + f"\n\nFrom: {candidate.source}. {asks}" + offline_note([step]))
        def done(result) -> None:
            self.refresh(); self._find()   # the list below and the "Installed" marks follow what happened
            if result.ok: self._installed_note = f"{candidate.name} is installed. " + ("Open it from the app grid." if candidate.app else "It is a tool without a window of its own.")
        def go() -> None:
            gentle = FLATPAK_NOTE if candidate.kind == "flatpak" else None
            if not self.install_task.run(f"Installing {candidate.name}", [step], done, "install.log", note=gentle): return   # another change is running: the panel says so
            button.set_sensitive(False); button.set_label("Installing…")
            row = self.find_results.get_first_child()   # one install at a time: the other Install buttons wait
            while row:
                for other in getattr(row, "install_buttons", ()): other.set_sensitive(False)
                row = row.get_next_sibling()
            self.get_vadjustment().set_value(0)   # the progress is at the top of the page, with the search
        confirm(self, f"Install {candidate.name}?", body, "Install", go)
        return GLib.SOURCE_REMOVE

    def _ask_remove(self, item) -> None:
        if self.task.running: return
        if refuse_if_busy(self): return
        if item.kind == "flatpak_application":
            confirm(self, f"Remove {item.name}?", f"The Flatpak app {item.identifier} is removed. Its settings and files in your home folder are kept, so reinstalling restores them.",
                    "Remove", lambda: self.task.run(f"Removing {item.name}", [flatpak_removal_step(item.identifier, item.scope)], lambda _r: self.refresh(), "remove.log", note=FLATPAK_NOTE), destructive=True)
            return
        self.status.set_label(f"Checking what removing {item.name} would take away…")
        def work():
            try:
                name = item.identifier if item.kind != "desktop_application" else desktop_owner(item.identifier)
                preview = removal_preview(name) if name else RemovalPreview((), "", "it was not installed through Fedora's packages, so it cannot be removed here. Remove it the same way it was installed.")
            except Exception:
                name, preview = None, RemovalPreview((), "", "could not check what would be removed, so nothing was changed. Try again.")
            GLib.idle_add(self._confirm_remove, item, name, preview)
        threading.Thread(target=work, daemon=True).start()

    def _confirm_remove(self, item, name, preview) -> bool:
        if preview.problem or not preview.packages:
            self.status.set_label(f"{item.name} was not removed: {preview.problem or 'there is nothing to remove.'}"); return GLib.SOURCE_REMOVE
        self.status.set_label(f"Removing {name} takes away {len(preview.packages)} package{'s' if len(preview.packages) != 1 else ''}.")
        others = [package for package in preview.packages if package != name]
        body = (f"Removes the package {name}" + (f" and {len(others)} that depend on it or were installed only for it: {', '.join(others)}" if others else "")
                + "." + (f" Frees {preview.freed}." if preview.freed else "") + " Files in your home folder are kept. You will be asked for your password." + offline_note([package_removal_step(name)]))
        step = exact(package_removal_step(name), preview.plan)   # runs only if dnf would still remove exactly these
        confirm(self, f"Remove {item.name}?", body, "Remove", lambda: self.task.run(f"Removing {item.name}", [step], lambda _r: self.refresh(), "remove.log"),
                destructive=True)
        return GLib.SOURCE_REMOVE
