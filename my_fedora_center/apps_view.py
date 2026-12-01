"""Apps: running apps (expandable to their processes) above the remaining processes, with controls.

Select a row to open the side panel (live graphs, details, controls); "Open full page" shows a
larger view of one app with its processes. Controls only act on your own processes and refuse
the desktop session and this app itself (see app_control). Rows are long-lived objects updated
in place, so expanded groups and the selection survive each sample. Disk I/O is shown only where
the kernel lets you read it (your own processes); elsewhere the cell shows "—".
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import threading
import time

import gi
gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango

from my_fedora_center.app_control import ControlTarget, Controller, target_for_app, target_for_process
from my_fedora_center.app_controls_view import ControlsBox, process_details
from my_fedora_center.app_processes import AppGroup, ProcessReading, ProcessSampler, group_by_app, resolve_apps, with_proportional_memory
from my_fedora_center.charts import MeterBar, Sparkline, TimeSeriesChart, format_percent
from my_fedora_center.design_system import hold, release, esc
from my_fedora_center.monitoring import RepeatingTimer
from my_fedora_center.network import format_rate
from my_fedora_center.process_icons import ProcessIconResolver
from my_fedora_center.storage_cleanup import format_bytes, format_memory

try:
    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix
    _DesktopAppInfo = GioUnix.DesktopAppInfo
except (ValueError, ImportError):
    _DesktopAppInfo = Gio.DesktopAppInfo

HISTORY = 90  # samples (2 s apart): three minutes per app or process


def app_info(app_id: str) -> Gio.AppInfo | None:
    """The installed app entry for an app id, or None (GNOME services also run in app scopes)."""
    try:
        return _DesktopAppInfo.new(f"{app_id}.desktop")
    except TypeError:  # the constructor raises instead of returning None when there is no entry
        return None


class Entry(GObject.Object):
    """A table row: a section header, an app, or a process."""
    name = GObject.Property(type=str, default="")
    pid = GObject.Property(type=str, default="")
    cpu = GObject.Property(type=str, default="")
    cpu_fraction = GObject.Property(type=float, default=0.0)
    memory = GObject.Property(type=str, default="")
    swap = GObject.Property(type=str, default="")
    disk = GObject.Property(type=str, default="")
    status = GObject.Property(type=str, default="")

    def __init__(self, key: str, kind: str, icon: Gio.Icon | None = None) -> None:
        super().__init__()
        self.key = key; self.kind = kind; self.icon = icon
        self.children = Gio.ListStore.new(Entry) if kind in ("section", "app") else None
        self._by_key: dict[str, Entry] = {}
        self.values = (0.0, 0, 0.0, 0)  # cpu, memory, disk, pid: raw values for sorting

    def fill(self, name: str, cpu: float | None, memory: int | None, swap: int | None, disk: float | None, pid: int | None = None, status: str = "") -> None:
        self.name = name; self.pid = str(pid) if pid else ""; self.status = status
        self.cpu = f"{cpu:.1f}%" if cpu is not None else ""
        self.cpu_fraction = max(0.0, min(1.0, (cpu or 0) / 100))
        self.memory = format_memory(memory) if memory is not None else ""
        self.swap = format_memory(swap) if swap is not None else ""
        self.disk = (format_rate(disk) if disk is not None else "—") if self.kind != "section" else ""
        self.values = (cpu or 0.0, memory or 0, disk if disk is not None else -1.0, pid or 0)

    def sync_children(self, wanted: list["Entry"]) -> None:
        """Replace children only when the order or membership changed, keeping objects (and expansion)."""
        current = [self.children.get_item(index) for index in range(self.children.get_n_items())]
        if current != wanted: self.children.splice(0, len(current), wanted)

    def child(self, key: str, kind: str, icon: Gio.Icon | None) -> "Entry":
        entry = self._by_key.get(key)
        if entry is None: entry = self._by_key[key] = Entry(key, kind, icon)
        return entry

    def forget_except(self, keys: set[str]) -> None:
        for key in list(self._by_key):
            if key not in keys: del self._by_key[key]


def _ordering(left, right) -> Gtk.Ordering:
    return Gtk.Ordering.SMALLER if left < right else Gtk.Ordering.LARGER if left > right else Gtk.Ordering.EQUAL


def _sorter(key) -> Gtk.CustomSorter:
    """Sort siblings by one value (the column view reverses it for descending order)."""
    return Gtk.CustomSorter.new(lambda left, right, _data=None: _ordering(key(left), key(right)))


def _section_sorter() -> Gtk.CustomSorter:
    """Apps above Processes whatever the column direction: applied before the column sorter, never reversed."""
    def compare(left: Entry, right: Entry, _data=None) -> Gtk.Ordering:
        if left.kind == "section" and right.kind == "section":
            return _ordering(0 if left.key == "apps" else 1, 0 if right.key == "apps" else 1)
        return Gtk.Ordering.EQUAL
    return Gtk.CustomSorter.new(compare)


class AppsView(Gtk.Box):
    def __init__(self, controller: Controller | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self._sampler = ProcessSampler(); self._icons = ProcessIconResolver(); self.controller = controller or Controller()
        self._monitor = RepeatingTimer(GLib.timeout_add_seconds, GLib.source_remove)
        self._busy = False; self._names: dict[str, str | None] = {}; self._app_icons: dict[str, Gio.Icon | None] = {}
        self._last: tuple | None = None
        self.groups: dict[str, AppGroup] = {}; self.readings: dict[int, ProcessReading] = {}; self.owners: dict[int, str] = {}
        self.history: dict[str, deque] = {}
        self.selected_key: str | None = None; self.detail_key: str | None = None

        self.toasts = Adw.ToastOverlay(); self.append(self.toasts)
        self.navigation = Adw.NavigationView(vexpand=True); self.toasts.set_child(self.navigation)
        self.navigation.add(Adw.NavigationPage(title="Apps", tag="list", child=self._build_list()))
        self.detail_page = AppDetailPage(self)
        self.navigation.connect("popped", lambda *_args: setattr(self, "detail_key", None))

    # ---- list + side panel ----------------------------------------------------------
    def _build_list(self) -> Gtk.Widget:
        self.split = Adw.OverlaySplitView(sidebar_position=Gtk.PackType.END, show_sidebar=False, min_sidebar_width=340, max_sidebar_width=420, sidebar_width_fraction=0.3)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); content.set_margin_end(4)
        heading = Gtk.Box(spacing=12)
        copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        self.title = Gtk.Label(label="Running apps", xalign=0); self.title.add_css_class("dashboard-title"); copy.append(self.title)
        self.subtitle = Gtk.Label(label="Measuring…", xalign=0); self.subtitle.add_css_class("dashboard-subtitle"); copy.append(self.subtitle)
        heading.append(copy)
        self.search = Gtk.SearchEntry(placeholder_text="Search apps and processes"); self.search.set_valign(Gtk.Align.CENTER); self.search.set_size_request(260, -1)
        self.search.connect("search-changed", lambda *_args: self._rerender()); heading.append(self.search)
        content.append(heading)

        self.apps_section = Entry("apps", "section"); self.processes_section = Entry("processes", "section")
        self.apps_section.name = "Apps"; self.processes_section.name = "Processes"  # not blank rows while the first reading runs
        roots = Gio.ListStore.new(Entry); roots.append(self.apps_section); roots.append(self.processes_section)
        self.tree = Gtk.TreeListModel.new(roots, False, False, lambda item: item.children)
        self.table = Gtk.ColumnView(); self.table.add_css_class("performance-table"); self.table.set_vexpand(True)
        order = Gtk.MultiSorter(); order.append(_section_sorter()); order.append(self.table.get_sorter())
        self._row_sorter = Gtk.TreeListRowSorter.new(order)
        self.sorted = Gtk.SortListModel.new(self.tree, self._row_sorter)
        self.selection = Gtk.SingleSelection.new(self.sorted); self.selection.set_autoselect(False); self.selection.set_can_unselect(True)
        self.selection.connect("notify::selected-item", self._on_selected)
        self.table.set_model(self.selection)
        self.columns = {
            "name": self._column("Name", self._name_factory(), _sorter(lambda entry: entry.name.casefold()), expand=True),
            "pid": self._column("PID", self._text_factory("pid"), _sorter(lambda entry: entry.values[3]), fixed=80),
            "cpu": self._column("CPU", self._cpu_factory(), _sorter(lambda entry: entry.values[0]), fixed=170),
            "memory": self._column("Memory", self._text_factory("memory"), _sorter(lambda entry: entry.values[1]), fixed=110),
            "swap": self._column("Swap", self._text_factory("swap"), None, fixed=90),
            "disk": self._column("Disk", self._text_factory("disk"), _sorter(lambda entry: entry.values[2]), fixed=100),
            "menu": self._column("", self._menu_factory(), None, fixed=52),
        }
        for column in self.columns.values(): self.table.append_column(column)
        self.table.sort_by_column(self.columns["cpu"], Gtk.SortType.DESCENDING)
        delete = Gtk.ShortcutController(); delete.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("Delete"), Gtk.CallbackAction.new(lambda *_args: self._stop_selected() or True)))
        self.table.add_controller(delete)
        scroll = Gtk.ScrolledWindow(vexpand=True); scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC); scroll.set_child(self.table)   # a narrow window scrolls the table sideways instead of cutting columns off
        scroll.add_css_class("performance-table-frame"); content.append(scroll)
        note = Gtk.Label(label="Select a row for details and controls. CPU can go above 100% when an app uses more than one processor core. Memory is each app's fair share of what it uses. Disk is shown only for your own processes; others show “—”.", xalign=0, wrap=True)
        note.add_css_class("insight-caption"); content.append(note)
        self.split.set_content(content)
        self.panel = SidePanel(self); self.split.set_sidebar(self.panel)
        return self.split

    @staticmethod
    def _column(title: str, factory: Gtk.ListItemFactory, sorter: Gtk.Sorter | None, *, expand: bool = False, fixed: int = 0) -> Gtk.ColumnViewColumn:
        column = Gtk.ColumnViewColumn.new(title, factory); column.set_expand(expand)
        if sorter is not None: column.set_sorter(sorter)
        if fixed: column.set_fixed_width(fixed)
        return column

    def _name_factory(self) -> Gtk.SignalListItemFactory:
        factory = Gtk.SignalListItemFactory()
        def setup(_factory, item):
            expander = Gtk.TreeExpander(); box = Gtk.Box(spacing=10)
            image = Gtk.Image(pixel_size=20); box.append(image)
            label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, hexpand=True); box.append(label)
            status = Gtk.Label(xalign=1); status.add_css_class("row-status"); box.append(status)
            expander.set_child(box); item.set_child(expander)
        def bind(_factory, item):
            row = item.get_item(); entry = row.get_item(); expander = item.get_child(); expander.set_list_row(row)
            box = expander.get_child(); image = box.get_first_child(); label = image.get_next_sibling(); status = label.get_next_sibling()
            image.set_visible(entry.icon is not None)
            if entry.icon is not None: image.set_from_gicon(entry.icon)
            for css in ("table-section", "table-process-name"): label.remove_css_class(css)
            label.add_css_class("table-section" if entry.kind == "section" else "table-process-name")
            hold(item, entry.bind_property("name", label, "label", GObject.BindingFlags.SYNC_CREATE),
                 entry.bind_property("status", status, "label", GObject.BindingFlags.SYNC_CREATE))
        def unbind(_factory, item): release(item)
        factory.connect("setup", setup); factory.connect("bind", bind); factory.connect("unbind", unbind)
        return factory

    @staticmethod
    def _text_factory(name: str) -> Gtk.SignalListItemFactory:
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", lambda _f, item: item.set_child(Gtk.Label(xalign=1, css_classes=["numeric-cell"])))
        def bind(_factory, item):
            entry = item.get_item().get_item()
            hold(item, entry.bind_property(name, item.get_child(), "label", GObject.BindingFlags.SYNC_CREATE))
        def unbind(_factory, item): release(item)
        factory.connect("bind", bind); factory.connect("unbind", unbind)
        return factory

    @staticmethod
    def _cpu_factory() -> Gtk.SignalListItemFactory:
        factory = Gtk.SignalListItemFactory()
        def setup(_factory, item):
            box = Gtk.Box(spacing=10); bar = MeterBar(6); bar.set_hexpand(True); bar.set_valign(Gtk.Align.CENTER); box.append(bar)
            label = Gtk.Label(xalign=1, width_chars=7, css_classes=["numeric-cell"]); box.append(label); item.set_child(box)
        def bind(_factory, item):
            entry = item.get_item().get_item(); bar = item.get_child().get_first_child(); label = bar.get_next_sibling()
            sync = lambda *_args: (bar.set_visible(entry.kind != "section"), bar.set_fraction(entry.cpu_fraction, f"{entry.name} · {entry.cpu}"))
            handler = entry.connect("notify::cpu-fraction", sync); sync()
            hold(item, entry.bind_property("cpu", label, "label", GObject.BindingFlags.SYNC_CREATE), (entry, handler))
        def unbind(_factory, item): release(item)
        factory.connect("setup", setup); factory.connect("bind", bind); factory.connect("unbind", unbind)
        return factory

    def _menu_factory(self) -> Gtk.SignalListItemFactory:
        """A ⋯ menu per row: quick Stop / Force Stop / full page. Same confirmations as the panel."""
        factory = Gtk.SignalListItemFactory()
        def setup(_factory, item):
            button = Gtk.MenuButton(icon_name="view-more-symbolic"); button.add_css_class("flat"); button.set_tooltip_text("Actions")
            button.update_property([Gtk.AccessibleProperty.LABEL], ["Actions"]); item.set_child(button)
        def bind(_factory, item):
            entry = item.get_item().get_item(); button = item.get_child(); button.set_visible(entry.kind != "section")
            button.update_property([Gtk.AccessibleProperty.LABEL], [f"Actions for {entry.name}"]); button.set_tooltip_text(f"Actions for {entry.name}")
            button.set_create_popup_func(lambda menu_button, current=entry: menu_button.set_popover(self._row_menu(current)))
        factory.connect("setup", setup); factory.connect("bind", bind)
        return factory

    def _row_menu(self, entry: Entry) -> Gtk.Popover:
        target = self._target_for(entry.key)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2); popover = Gtk.Popover(child=box)
        def add(label: str, handler, enabled: bool, destructive: bool = False):
            button = Gtk.Button(label=label); button.add_css_class("flat"); button.set_sensitive(enabled)
            if destructive: button.add_css_class("destructive-action")
            button.connect("clicked", lambda *_args: (popover.popdown(), handler())); box.append(button)
        allowed = target is not None and target.blocked is None and bool(target.pids)
        add("Stop", lambda: self._quick(entry.key, "stop"), allowed)
        add("Force Stop", lambda: self._quick(entry.key, "force"), allowed, destructive=True)
        add("Open full page" if entry.kind == "app" else "Show details", lambda: self.open_detail(entry.key), True)
        if target is not None and target.blocked:
            reason = Gtk.Label(label=target.blocked, wrap=True, max_width_chars=28); reason.add_css_class("insight-meta"); box.append(reason)
        return popover

    def _quick(self, key: str, action: str) -> None:
        self.select_key(key)
        (self.panel.controls._ask_stop if action == "stop" else self.panel.controls._ask_force)()

    def _stop_selected(self) -> None:
        if self.selected_key and self.panel.controls.stop_button.get_sensitive(): self.panel.controls._ask_stop()

    # ---- sampling ---------------------------------------------------------------------
    def set_monitoring(self, active: bool) -> None:
        if active: self._monitor.start(2, self.refresh); self.refresh()
        else: self._monitor.stop(); self._sampler.reset()

    def refresh(self, *_args: object) -> None:
        if self._busy: return
        self._busy = True
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self) -> None:
        """Runs the read in a worker; an unexpected error clears the busy flag so sampling resumes."""
        try:
            self._work_body()
        except Exception:
            GLib.idle_add(lambda: (setattr(self, "_busy", False), GLib.SOURCE_REMOVE)[1])

    def _work_body(self) -> None:
        if not self._sampler.primed:  # a first sample alone would show every app at 0% CPU
            try: self._sampler.sample(); time.sleep(0.5)
            except OSError: pass
        try: readings = self._sampler.sample()
        except OSError: readings = []
        apps, others = group_by_app(readings, self._app_name)
        with_proportional_memory(apps)
        GLib.idle_add(self._show, readings, apps, others)

    def _app_name(self, app_id: str) -> str | None:
        if app_id not in self._names:
            info = app_info(app_id)
            self._names[app_id] = info.get_name() if info else None
            self._app_icons[app_id] = info.get_icon() if info else None
        return self._names[app_id]

    def _rerender(self) -> None:
        if self._last is not None: self._show(*self._last, record=False)

    def _matches(self, text: str, query: str) -> bool:
        return not query or query in text.casefold()

    def _show(self, readings: list[ProcessReading], apps: list[AppGroup], others: list[ProcessReading], record: bool = True) -> bool:
        self._busy = False; self._last = (readings, apps, others)
        self._updating = True  # re-sorting briefly clears the selection; that is not the user deselecting
        self.groups = {group.app_id: group for group in apps}
        self.readings = {reading.pid: reading for reading in readings}
        self.owners = {reading.pid: group.app_id for group in apps for reading in group.processes}
        if record: self._record(apps, others)
        query = self.search.get_text().strip().casefold()
        app_entries = []
        for group in apps:
            processes = group.processes if self._matches(group.name, query) else [item for item in group.processes if self._matches(item.name, query)]
            if not processes: continue
            entry = self.apps_section.child(group.app_id, "app", self._app_icons.get(group.app_id))
            paused = all(item.state == "T" for item in group.processes)
            entry.fill(group.name, group.cpu_percent, group.memory_bytes, group.swap_bytes, group.disk_rate, status="Paused" if paused else "")
            entry.sync_children([self._process_entry(entry, process) for process in processes])
            entry.forget_except({str(process.pid) for process in processes})
            app_entries.append(entry)
        self.apps_section.sync_children(app_entries); self.apps_section.forget_except({entry.key for entry in app_entries})
        shown_others = [process for process in others if self._matches(process.name, query)]
        process_entries = [self._process_entry(self.processes_section, process) for process in shown_others]
        self.processes_section.sync_children(process_entries); self.processes_section.forget_except({str(process.pid) for process in shown_others})
        self.apps_section.fill(f"Apps ({len(app_entries)})", None, None, None, None); self.processes_section.fill(f"Processes ({len(shown_others)})", None, None, None, None)
        total_cpu = sum(item.cpu_percent for item in readings)
        total_memory = sum(group.memory_bytes for group in apps) + sum(item.memory_bytes for item in others)
        self.title.set_label(f"{len(apps)} running app{'s' if len(apps) != 1 else ''}")
        self.subtitle.set_label(f"{len(readings)} running processes" + (f" · {len(app_entries)} apps and {len(shown_others)} processes match “{self.search.get_text().strip()}”" if query else ""))
        self.columns["cpu"].set_title(f"CPU · {total_cpu:.0f}%"); self.columns["memory"].set_title(f"Memory · {format_memory(total_memory)}")
        sorter = self.sorted.get_sorter()
        if sorter is not None: sorter.changed(Gtk.SorterChange.DIFFERENT)  # values changed: re-sort the current column
        if not getattr(self, "_expanded_once", False):
            for section in (self.processes_section, self.apps_section):
                for index in range(self.tree.get_n_items()):
                    row = self.tree.get_row(index)
                    if row is not None and row.get_item() is section: row.set_expanded(True); break
            self._expanded_once = True
        self._updating = False
        self._restore_selection(); self.panel.refresh(); self.detail_page.refresh()
        return GLib.SOURCE_REMOVE

    def _process_entry(self, parent: Entry, process: ProcessReading) -> Entry:
        entry = parent.child(str(process.pid), "process", self._icons.icon_for(process.name))
        disk = None if process.disk_read_rate is None else process.disk_read_rate + (process.disk_write_rate or 0)
        entry.fill(process.name, process.cpu_percent, process.memory_bytes, process.swap_bytes, disk, process.pid, "Paused" if process.state == "T" else "")
        return entry

    def _record(self, apps: list[AppGroup], others: list[ProcessReading]) -> None:
        now = datetime.now()
        keys = set()
        for group in apps:
            keys.add(group.app_id); self.history.setdefault(group.app_id, deque(maxlen=HISTORY)).append((now, group.cpu_percent, group.memory_bytes))
            for item in group.processes:
                if str(item.pid) in (self.selected_key, self.detail_key): keys.add(str(item.pid)); self.history.setdefault(str(item.pid), deque(maxlen=HISTORY)).append((now, item.cpu_percent, item.memory_bytes))
        for item in others:
            if str(item.pid) in (self.selected_key, self.detail_key): keys.add(str(item.pid)); self.history.setdefault(str(item.pid), deque(maxlen=HISTORY)).append((now, item.cpu_percent, item.memory_bytes))
        for key in list(self.history):
            if key not in keys and key not in (self.selected_key, self.detail_key): del self.history[key]

    # ---- selection --------------------------------------------------------------------
    def _on_selected(self, *_args) -> None:
        row = self.selection.get_selected_item()
        entry = row.get_item() if row is not None else None
        if entry is None and getattr(self, "_updating", False): return  # restored after the update
        if entry is not None and entry.kind == "section":
            return  # section headers are not controllable; keep the current panel
        if entry is None:
            self.selected_key = None; self.split.set_show_sidebar(False); return
        self.selected_key = entry.key; self.split.set_show_sidebar(True); self.panel.refresh()

    def _restore_selection(self) -> None:
        """Sorting moves rows; keep the same app or process selected rather than the same position."""
        if self.selected_key is None: return
        current = self.selection.get_selected_item()
        if current is not None and current.get_item().key == self.selected_key: return
        self.select_key(self.selected_key)

    def select_key(self, key: str) -> None:
        for index in range(self.sorted.get_n_items()):
            row = self.sorted.get_item(index)
            if row.get_item().key == key and row.get_item().kind != "section":
                self.selection.set_selected(index); return

    # ---- targets for controls ------------------------------------------------------
    def _target_for(self, key: str | None) -> ControlTarget | None:
        if key is None: return None
        if key in self.groups: return target_for_app(self.groups[key])
        if key.isdigit() and int(key) in self.readings: return target_for_process(self.readings[int(key)], self.owners.get(int(key)))
        return None

    def describe(self, key: str | None) -> tuple:
        """(title, subtitle, target, paused, app info, details) for the panel and the full page."""
        target = self._target_for(key)
        if target is None: return None
        if key in self.groups:
            group = self.groups[key]; main = min(group.processes, key=lambda item: item.start_ticks)  # the first process the app started
            paused = all(item.state == "T" for item in group.processes)
            subtitle = f"{len(group.processes)} process{'es' if len(group.processes) != 1 else ''} · {group.cpu_percent:.1f}% CPU · {format_memory(group.memory_bytes)}"
            details = [("App ID", group.app_id)] + [(name, value) for name, value in process_details(main) if name in ("Started", "Executable", "Command")]
            return group.name, subtitle, target, paused, app_info(group.app_id), details
        reading = self.readings[int(key)]
        owner = self.owners.get(reading.pid)
        subtitle = f"Process {reading.pid}" + (f" of {self._names.get(owner) or owner}" if owner else "") + f" · {reading.cpu_percent:.1f}% CPU · {format_memory(reading.memory_bytes)}"
        return reading.name, subtitle, target, reading.state == "T", None, process_details(reading)

    def open_detail(self, key: str) -> None:
        self.detail_key = key
        if self.navigation.get_visible_page() is not self.detail_page: self.navigation.push(self.detail_page)
        self.detail_page.refresh()

    def toast(self, message: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=message, timeout=4))


def _details_grid(rows: list[tuple[str, str]]) -> Gtk.Grid:
    grid = Gtk.Grid(column_spacing=14, row_spacing=6)
    for index, (name, value) in enumerate(rows):
        key = Gtk.Label(label=name, xalign=0); key.add_css_class("insight-meta"); key.set_valign(Gtk.Align.START)
        figure = Gtk.Label(label=value, xalign=0, selectable=True, ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=48, hexpand=True); figure.add_css_class("fact-value"); figure.set_tooltip_text(value)
        grid.attach(key, 0, index, 1, 1); grid.attach(figure, 1, index, 1, 1)
    return grid


class SidePanel(Gtk.ScrolledWindow):
    """Quick view of the selected app or process: live graphs, controls, and a few details."""

    def __init__(self, view: AppsView) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC); self.view = view
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); box.add_css_class("side-panel"); self.set_child(box)
        top = Gtk.Box(spacing=8)
        self.title = Gtk.Label(xalign=0, wrap=True, hexpand=True); self.title.add_css_class("insight-title"); top.append(self.title)
        close = Gtk.Button(icon_name="window-close-symbolic"); close.add_css_class("flat"); close.set_tooltip_text("Close panel")
        close.update_property([Gtk.AccessibleProperty.LABEL], ["Close panel"])
        close.connect("clicked", lambda *_args: (view.selection.unselect_all(), view.split.set_show_sidebar(False))); top.append(close); box.append(top)
        self.subtitle = Gtk.Label(xalign=0, wrap=True); self.subtitle.add_css_class("insight-meta"); box.append(self.subtitle)
        self.cpu = Sparkline(maximum=None, formatter=format_percent); self.cpu.set_content_height(54)
        self.memory = Sparkline(maximum=None, formatter=lambda value: format_memory(int(value))); self.memory.set_content_height(54)
        for label, chart in (("CPU", self.cpu), ("Memory", self.memory)):
            caption = Gtk.Label(label=label, xalign=0); caption.add_css_class("insight-meta"); box.append(caption); box.append(chart)
        self.controls = ControlsBox(view.controller, view.toast, view.refresh); box.append(self.controls)
        self.open_button = Gtk.Button(label="Open full page"); self.open_button.set_halign(Gtk.Align.START)
        self.open_button.connect("clicked", lambda *_args: view.selected_key and view.open_detail(view.selected_key)); box.append(self.open_button)
        self.details_holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL); box.append(self.details_holder)

    def refresh(self) -> None:
        described = self.view.describe(self.view.selected_key)
        if described is None:
            # Nothing (or nothing measured yet) to control: never show an empty panel with live buttons.
            self.view.split.set_show_sidebar(False); return
        self.view.split.set_show_sidebar(True)
        title, subtitle, target, paused, info, details = described
        self.title.set_label(title); self.subtitle.set_label(subtitle)
        points = list(self.view.history.get(self.view.selected_key, ()))
        self.cpu.set_points([(at, cpu) for at, cpu, _memory in points]); self.memory.set_points([(at, float(memory)) for at, _cpu, memory in points])
        self.controls.set_target(target, paused, info)
        child = self.details_holder.get_first_child()
        if child is not None: self.details_holder.remove(child)
        self.details_holder.append(_details_grid(details))


class AppDetailPage(Adw.NavigationPage):
    """Full page for one app or process: larger graphs, controls, details and its processes."""

    def __init__(self, view: AppsView) -> None:
        super().__init__(title="Details", tag="detail"); self.view = view
        scroll = Gtk.ScrolledWindow(vexpand=True); scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC); self.set_child(scroll)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16); box.set_margin_top(8); scroll.set_child(box)
        top = Gtk.Box(spacing=12)
        back = Gtk.Button(child=Adw.ButtonContent(label="Apps", icon_name="go-previous-symbolic")); back.add_css_class("flat")
        back.connect("clicked", lambda *_args: view.navigation.pop()); top.append(back)
        copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        self.heading = Gtk.Label(xalign=0); self.heading.add_css_class("dashboard-title"); copy.append(self.heading)
        self.subtitle = Gtk.Label(xalign=0, wrap=True); self.subtitle.add_css_class("dashboard-subtitle"); copy.append(self.subtitle)
        top.append(copy); box.append(top)
        charts = Gtk.Box(spacing=16, homogeneous=True); box.append(charts)
        self.cpu_chart = TimeSeriesChart(maximum=None, formatter=format_percent, height=220)
        self.memory_chart = TimeSeriesChart(maximum=None, formatter=lambda value: format_memory(int(value)), height=220)
        for title, chart in (("CPU", self.cpu_chart), ("Memory", self.memory_chart)):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); card.add_css_class("insight-card")
            label = Gtk.Label(label=f"{title} · last 3 minutes", xalign=0); label.add_css_class("insight-title"); card.append(label); card.append(chart); charts.append(card)
        lower = Gtk.Box(spacing=16, homogeneous=True); box.append(lower)
        controls_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); controls_card.add_css_class("insight-card")
        heading = Gtk.Label(label="Controls", xalign=0); heading.add_css_class("insight-title"); controls_card.append(heading)
        self.controls = ControlsBox(view.controller, view.toast, view.refresh); controls_card.append(self.controls); lower.append(controls_card)
        details_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); details_card.add_css_class("insight-card")
        heading = Gtk.Label(label="Details", xalign=0); heading.add_css_class("insight-title"); details_card.append(heading)
        self.details_holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL); details_card.append(self.details_holder); lower.append(details_card)
        self.processes_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); self.processes_card.add_css_class("insight-card"); box.append(self.processes_card)
        heading = Gtk.Label(label="Processes", xalign=0); heading.add_css_class("insight-title"); self.processes_card.append(heading)
        self.processes = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.processes.add_css_class("boxed-list"); self.processes_card.append(self.processes)

    def refresh(self) -> None:
        key = self.view.detail_key
        described = self.view.describe(key) if key else None
        if described is None:
            if key is not None: self.subtitle.set_label("This app or process is no longer running.")
            return
        title, subtitle, target, paused, info, details = described
        self.set_title(title); self.heading.set_label(title); self.subtitle.set_label(subtitle)
        points = list(self.view.history.get(key, ()))
        self.cpu_chart.set_series([("CPU", "series1", [(at, cpu) for at, cpu, _memory in points])])
        self.memory_chart.set_series([("Memory", "series2", [(at, float(memory)) for at, _cpu, memory in points])])
        self.controls.set_target(target, paused, info)
        child = self.details_holder.get_first_child()
        if child is not None: self.details_holder.remove(child)
        self.details_holder.append(_details_grid(details))
        group = self.view.groups.get(key)
        self.processes_card.set_visible(group is not None)
        child = self.processes.get_first_child()
        while child:
            following = child.get_next_sibling(); self.processes.remove(child); child = following
        for item in sorted(group.processes, key=lambda reading: reading.cpu_percent, reverse=True) if group else []:
            row = Adw.ActionRow(title=esc(item.name), subtitle=f"PID {item.pid}" + (" · Paused" if item.state == "T" else ""))
            figure = Gtk.Label(label=f"{item.cpu_percent:.1f}% · {format_memory(item.memory_bytes)}"); figure.add_css_class("numeric-cell"); row.add_suffix(figure)
            self.processes.append(row)
