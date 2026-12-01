"""Storage & Cleanup: where space goes, and permanently deleting chosen Trash files after confirmation."""
from __future__ import annotations

from datetime import datetime
import threading
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from my_fedora_center.external_drives import ExternalDrive, eject, external_drives
from my_fedora_center.charts import LegendList, MeterBar, MeterList, SegmentedBar, tone_for
from my_fedora_center.design_system import make_page_header, PAGE_SIDE_MARGIN, LabeledButton, make_caption, make_insight_card, make_insight_meta, make_page_container, make_row_icon_button, esc

LOW_SPACE_PERCENT = 90


def _share(part: int, whole: int) -> str:
    percent = part * 100 / whole
    return "<1%" if 0 < percent < 1 else f"{percent:.0f}%"
from my_fedora_center.text import plural
from pathlib import Path
from my_fedora_center.storage_cleanup import DeletionResult, DetailItem, DetailReview, DirectoryScan, StorageCollector, StorageSpace, TrashTarget, drive_kind, format_bytes, parse_mounts

EXPLORE_ENTRIES = 3_000_000   # files one folder may hold and still be measured in full while exploring


def explore_title(root: Path, start: Path, start_name: str) -> str:
    """Where the explorer is, as a trail from its starting point: "Home folder › Projects › website"."""
    try: parts = root.relative_to(start).parts
    except ValueError: parts = ()
    return " › ".join((start_name, *parts))



class StorageView(Gtk.ScrolledWindow):
    def __init__(self) -> None:
        super().__init__(vexpand=True)
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._collector = StorageCollector()
        self._busy = False
        self._cancel = threading.Event()
        self._selected_trash: set[TrashTarget] = set()
        self._trash_targets: dict[str, TrashTarget] = {}
        clamp = make_page_container(); self.set_child(clamp)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); clamp.set_child(content)
        content.append(make_page_header("Storage & Cleanup", "See how full your main drive is and which of your folders take the most space."))
        self.status = Gtk.Label(label="Your folders, app cache and Trash are measured when you open this page.", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)
        # Main drive: one headline number and one meter (no duplicate ring), plus what it means.
        self.space_meta = make_insight_meta()
        overview = make_insight_card("Main drive", self.space_meta); overview.add_css_class("hero-card"); content.append(overview)
        self.space_value = Gtk.Label(label="Loading storage information…", xalign=0, wrap=True); self.space_value.add_css_class("hero-value"); self.space_value.set_selectable(True); overview.append(self.space_value)
        self.space_detail = Gtk.Label(label="", xalign=0, wrap=True); self.space_detail.add_css_class("summary-detail"); overview.append(self.space_detail)
        self.space_meter = MeterBar(12); overview.append(self.space_meter)
        # After measuring: the whole drive as one bar (system and apps, your biggest folders, free space), replacing the plain meter.
        self.fill_bar = SegmentedBar(); self.fill_bar.set_visible(False); overview.append(self.fill_bar)
        self.fill_legend = LegendList(); self.fill_legend.set_visible(False); overview.append(self.fill_legend)
        self.space_caption = make_caption(); overview.append(self.space_caption)
        # External drives (USB disks, sticks, cards): what is on them, and removing them safely.
        self.external_card = make_insight_card("External drives", make_insight_meta("Eject before you unplug")); self.external_card.set_visible(False); content.append(self.external_card)
        self.external_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.external_list.add_css_class("boxed-list"); self.external_card.append(self.external_list)
        self.external_note = make_caption("Eject finishes writing and powers the drive down. Unplugging without it can damage the files on the drive.")
        self.external_card.append(self.external_note)
        self._volumes = Gio.VolumeMonitor.get()   # the same source the Files app uses; kept so its signals keep arriving
        for signal in ("drive-connected", "drive-disconnected", "drive-changed", "mount-added", "mount-removed", "volume-added", "volume-removed"):
            self._volumes.connect(signal, lambda *_args: self._show_external())
        self._show_external()
        self.scan_button = LabeledButton("Scan Storage", "system-search-symbolic"); self.scan_button.add_css_class("suggested-action"); self.scan_button.connect("clicked", self.scan); self.header_action = self.scan_button
        # Explore by size: every folder, largest first, one level at a time (what a disk usage analyzer does).
        explore = make_insight_card("Find what takes the space", make_insight_meta("Every folder, largest first")); content.append(explore)
        explore.append(make_caption("Open a folder to see what is inside it, sized and sorted, and keep going down until you find what is big. "
                                    "Nothing is changed or deleted here; use Open in Files to act on what you find."))
        starts = Gtk.Box(spacing=12)
        self.explore_home = LabeledButton("Explore Home Folder", "user-home-symbolic"); self.explore_home.connect("clicked", lambda *_a: self._begin_explore(self._collector.home, "Home folder"))
        self.explore_drive = LabeledButton("Explore Whole Drive", "drive-harddisk-symbolic"); self.explore_drive.connect("clicked", lambda *_a: self._begin_explore(Path("/"), "Whole drive"))
        starts.append(self.explore_home); starts.append(self.explore_drive); explore.append(starts)
        self._explore_start: Path | None = None; self._explore_name = ""; self._explore_kind = None
        self._explorer = StorageCollector(self._collector.home, max_entries=EXPLORE_ENTRIES)
        # After a scan: how much of the used space the scanned locations explain, then one row per location.
        self.share_meta = make_insight_meta("Share of used space")
        self.share_card = make_insight_card("What these folders hold", self.share_meta); self.share_card.set_visible(False); content.append(self.share_card)
        self.share_rows = MeterList(); self.share_card.append(self.share_rows)
        self.share_caption = make_caption(); self.share_card.append(self.share_caption)
        # The same titled card as every other list in the app; ``results_title`` is that card, shown once a scan has something to list.
        self.results_title = make_insight_card("Folders to review"); self.results_title.set_visible(False); content.append(self.results_title)
        self.results = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.results.add_css_class("boxed-list"); self.results.set_visible(False); self.results_title.append(self.results)
        self.detail_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); self.detail_section.add_css_class("glass-card")
        self.back_button = LabeledButton("Back to Storage Overview", "go-previous-symbolic"); self.back_button.set_halign(Gtk.Align.START); self.back_button.connect("clicked", self._close_detail); self.detail_section.append(self.back_button)
        self.explore_controls = Gtk.Box(spacing=12); self.explore_controls.set_visible(False); self.detail_section.append(self.explore_controls)
        self.up_button = LabeledButton("Up One Folder", "go-up-symbolic"); self.up_button.connect("clicked", lambda *_a: self._explore(self._explore_at.parent)); self.explore_controls.append(self.up_button)
        self.files_button = LabeledButton("Open in Files", "folder-open-symbolic"); self.files_button.connect("clicked", self._open_in_files); self.explore_controls.append(self.files_button)
        self._explore_at: Path = Path("/")
        self.detail_title = Gtk.Label(label="", xalign=0, wrap=True); self.detail_title.add_css_class("summary-title"); self.detail_section.append(self.detail_title)
        self.detail_status = Gtk.Label(label="", xalign=0, wrap=True); self.detail_status.add_css_class("summary-detail"); self.detail_section.append(self.detail_status)
        self.selection_status = Gtk.Label(label="", xalign=0, wrap=True); self.selection_status.add_css_class("summary-detail"); self.selection_status.add_css_class("selection-summary"); self.detail_section.append(self.selection_status)
        self.review_delete_button = LabeledButton("Review Permanent Deletion", "user-trash-symbolic"); self.review_delete_button.set_halign(Gtk.Align.START); self.review_delete_button.set_sensitive(False); self.review_delete_button.connect("clicked", self._review_deletion); self.detail_section.append(self.review_delete_button)
        self.detail_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4); self.detail_section.append(self.detail_rows)
        self.detail_section.set_visible(False); content.append(self.detail_section)
        note = Gtk.Label(label="Nothing is deleted unless you tick files in the Trash and confirm. App cache can only be viewed here, never deleted.", xalign=0, wrap=True)
        note.add_css_class("page-status"); content.append(note)
        self.refresh_space()

    # ---- external drives ------------------------------------------------------------------
    def _show_external(self, message: str | None = None) -> None:
        child = self.external_list.get_first_child()
        while child: following = child.get_next_sibling(); self.external_list.remove(child); child = following
        try: drives = external_drives(self._volumes)
        except Exception: drives = []   # the desktop's drive list is unavailable: the card simply stays hidden
        for item in drives:
            row = Adw.ActionRow(title=GLib.markup_escape_text(item.name), subtitle=GLib.markup_escape_text(item.detail)); row.set_subtitle_lines(3)   # a drive may be named "Photos & Videos"
            row.add_prefix(Gtk.Image.new_from_icon_name("drive-removable-media-symbolic"))
            button = LabeledButton("Eject", "media-eject-symbolic"); button.set_valign(Gtk.Align.CENTER)
            button.update_property([Gtk.AccessibleProperty.LABEL], [f"Eject {item.name}"])
            button.connect("clicked", self._eject, item); row.add_suffix(button); self.external_list.append(row)
        self.external_list.set_visible(bool(drives))
        if message is not None: self._external_message = message
        note = getattr(self, "_external_message", "")
        self.external_note.set_label(note or "Eject finishes writing and powers the drive down. Unplugging without it can damage the files on the drive.")
        self.external_card.set_visible(bool(drives) or bool(note))

    def _eject(self, button: Gtk.Button, item: ExternalDrive) -> None:
        button.set_sensitive(False); button.set_label("Ejecting…")
        def done(error: str | None) -> None:
            self._show_external(f"{item.name}: {error}" if error else f"{item.name} was ejected. It is safe to unplug it now.")
        try: eject(item.drive, Gtk.MountOperation.new(self.get_root()), done)
        except Exception as error:   # the button must come back whatever happens
            done(f"It could not be ejected: {error}. Do not unplug it yet.")

    def set_active(self, active: bool) -> None:
        if not active:
            self._cancel.set()
        elif not getattr(self, "_measured_once", False):
            # Measuring three folders takes about a second, so the page opens with its answer instead of an empty list.
            self._measured_once = True; self.scan()

    def refresh_space(self) -> None:
        threading.Thread(target=self._read_space, daemon=True).start()

    def _read_space(self) -> None:
        GLib.idle_add(self._show_space, self._collector.main_storage())

    def _show_space(self, space: StorageSpace) -> bool:
        self._space = space
        if space.state != "ready":
            self.space_value.set_label("Main storage is unavailable"); self.space_detail.set_label(space.detail); self.space_meter.set_fraction(None)
            self.space_meta.set_label(""); self.space_caption.set_label("")
        else:
            self.space_value.set_label(f"{format_bytes(space.available_bytes)} free")
            self.space_detail.set_label(f"{format_bytes(space.used_bytes)} used of {format_bytes(space.total_bytes)}")
            self.space_meta.set_label(f"{space.used_percent:.0f}% used" if space.used_percent is not None else "")
            self.space_meter.set_fraction(space.used_percent / 100 if space.used_percent is not None else None,
                                          f"{space.used_percent:.0f}% of the main drive is used" if space.used_percent is not None else "")
            if space.used_percent is not None and space.used_percent >= LOW_SPACE_PERCENT:
                self.space_caption.set_label("Less than 10% of the drive is free. Updates and apps need room to work; the folders below are the first places to look.")
            else:
                self.space_caption.set_label("There is comfortable free space.")
        return GLib.SOURCE_REMOVE

    def scan(self, *_args: object) -> None:
        if self._busy:
            return
        self._busy = True; self._cancel = threading.Event(); self.scan_button.set_sensitive(False)
        self.status.set_label("Measuring your folders, app cache and Trash…")
        threading.Thread(target=self._scan, daemon=True).start()

    def _scan(self) -> None:
        space = self._collector.main_storage()
        results = self._collector.scan_locations(self._cancel)
        GLib.idle_add(self._show_scan, space, results)

    def _show_scan(self, space: StorageSpace, results: tuple[DirectoryScan, ...]) -> bool:
        self._busy = False; self.scan_button.set_sensitive(True); self._show_space(space); self.results_title.set_visible(bool(results))
        child = self.results.get_first_child()
        while child:
            following = child.get_next_sibling(); self.results.remove(child); child = following
        partial = False
        icons = {"Downloads": "folder-download-symbolic", "User cache": "folder-symbolic", "Trash": "user-trash-symbolic"}
        self.results.set_visible(bool(results))
        for result in results:
            detail = result.detail
            if result.state == "partial":
                partial = True; detail = detail + " Some items could not be measured, so the size may be too low."
            elif result.state == "permission_denied":
                partial = True; detail = detail + " This folder could not be read."
            elif result.state == "unavailable":
                pass
            row = Adw.ActionRow(title=esc(result.name), subtitle=esc(detail)); row.set_subtitle_lines(3)
            row.add_prefix(Gtk.Image.new_from_icon_name(icons.get(result.name, "folder-symbolic")))
            size = Gtk.Label(label=format_bytes(result.bytes_used), xalign=1); size.add_css_class("location-size"); row.add_suffix(size)
            if result.name in ("User cache", "Trash") and result.state != "permission_denied":
                button = make_row_icon_button(f"Review {result.name}", "go-next-symbolic")
                button.set_valign(Gtk.Align.CENTER); button.add_css_class("flat")
                button.connect("clicked", lambda _button, name=result.name: self._open_review(name))
                row.add_suffix(button); row.set_activatable_widget(button)
            self.results.append(row)
        self._show_share(space, results); self._show_fill(space, results)
        timestamp = datetime.now().strftime("%H:%M")
        self.status.set_label(f"Measured at {timestamp}." + (" Some folders could not be read fully, so their sizes may be too low." if partial else "") + " Choose Scan Storage to measure again.")
        return GLib.SOURCE_REMOVE

    def _show_fill(self, space: StorageSpace, results: tuple[DirectoryScan, ...]) -> None:
        """What fills the drive, as parts of the whole: the three biggest measured folders by name, the other measured
        folders together, everything else that is in use (system, apps, other files), and free space."""
        ready = space.state == "ready" and space.total_bytes and space.used_bytes is not None
        measured = sorted((result for result in results if result.bytes_used), key=lambda result: result.bytes_used, reverse=True)
        show = bool(ready and measured)
        self.fill_bar.set_visible(show); self.fill_legend.set_visible(show); self.space_meter.set_visible(not show)
        if not show: return
        names = {"User cache": "App cache"}
        parts = [(names.get(result.name, result.name), result.bytes_used, role) for result, role in zip(measured[:3], ("muted1", "muted2", "muted3"))]
        others = sum(result.bytes_used for result in measured[3:])
        if others: parts.append(("Other measured folders", others, "muted3"))
        rest = max(0, space.used_bytes - sum(value for _name, value, _role in parts))
        parts = [("System, apps and other files", rest, tone_for(space.used_bytes * 100 / space.total_bytes if space.total_bytes else None) or "good")] + parts + [("Free", max(0, space.total_bytes - space.used_bytes), None)]
        self.fill_bar.set_parts(parts, space.total_bytes, format_bytes)
        self.fill_legend.set_parts([(name, role, f"{format_bytes(value)} · {_share(value, space.total_bytes)}") for name, value, role in parts])

    def _show_share(self, space: StorageSpace, results: tuple[DirectoryScan, ...]) -> None:
        measured = [result for result in results if result.bytes_used]
        used = space.used_bytes if space.state == "ready" and space.used_bytes else None
        self.share_card.set_visible(bool(measured) and used is not None)
        if not measured or used is None: return
        ranked = sorted(measured, key=lambda result: result.bytes_used, reverse=True)
        self.share_rows.set_rows([(result.name, result.bytes_used / used, f"{format_bytes(result.bytes_used)} · {_share(result.bytes_used, used)}",
                                   f"{result.name}: {format_bytes(result.bytes_used)} of {format_bytes(used)} used") for result in ranked])
        total = sum(result.bytes_used for result in measured)
        partial = any(result.state in ("partial", "permission_denied") for result in results)
        caption = (f"These folders hold {format_bytes(total)}, {total * 100 / used:.0f}% of the {format_bytes(used)} in use. "
                   "The rest is the system, installed apps and your other files.")
        if partial: caption += " Some sizes are partial, so the real figures can be larger."
        self.share_caption.set_label(caption)

    # ---- exploring by size ---------------------------------------------------------------
    def _begin_explore(self, start: Path, name: str) -> None:
        """Start exploring from the home folder or the whole drive. Folders on another part of the same partition
        (the home folder, on Fedora's usual layout) are counted; other drives and system-made folders are not."""
        try: mounts = parse_mounts(Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace"))
        except OSError: mounts = ()
        self._explore_start, self._explore_name = start, name
        self._explore_kind = (lambda path: drive_kind(path, start, mounts)) if mounts else None
        self._explore(start)

    def _explore(self, root: Path) -> None:
        start = self._explore_start
        if start is None or (root != start and start not in root.parents): return   # never above where exploring began
        self._start_review(root, explore_title(root, start, self._explore_name), start, exploring=True)

    def _open_in_files(self, *_args: object) -> None:
        try: Gio.AppInfo.launch_default_for_uri(self._explore_at.as_uri(), None)
        except GLib.Error as error: self.detail_status.set_label(f"The Files app could not be opened: {error.message}")

    def _open_review(self, name: str) -> None:
        locations = {location_name: path for location_name, _kind, path, _detail in self._collector.locations()}
        self._start_review(locations[name], "User Cache" if name == "User cache" else "Trash", locations["User cache"] if name == "User cache" else None)

    def _start_review(self, root, title: str, allowed_root=None, exploring: bool = False) -> None:
        if self._busy:
            return
        self._busy = True; self._cancel = threading.Event(); self.scan_button.set_sensitive(False)
        if not exploring: self._explore_start = None   # a cache or Trash review is not part of exploring
        for button in (self.explore_home, self.explore_drive, self.up_button): button.set_sensitive(False)
        self.detail_section.set_visible(True); self.detail_title.set_label(title)
        self.detail_status.set_label("Measuring every folder here… A large folder can take a minute; Back to Storage Overview stops it." if exploring else "Reading this folder…")
        threading.Thread(target=self._review, args=(root, title, allowed_root, exploring), daemon=True).start()

    def _review(self, root, title: str, allowed_root, exploring: bool = False) -> None:
        if exploring: review = self._explorer.review_children(root, title, self._cancel, allowed_root=allowed_root, kind_of=self._explore_kind)
        else: review = self._collector.review_children(root, title, self._cancel, allowed_root=allowed_root)
        GLib.idle_add(self._show_review, review, allowed_root)

    def _show_review(self, review: DetailReview, allowed_root) -> bool:
        self._busy = False; self.scan_button.set_sensitive(True); self.detail_title.set_label(review.title)
        exploring = self._explore_start is not None
        for button in (self.explore_home, self.explore_drive): button.set_sensitive(True)
        self.explore_controls.set_visible(exploring); self._explore_at = review.root
        self.up_button.set_sensitive(exploring and review.root != self._explore_start)
        prefix = ""
        note = " Folders that only an administrator may read are not counted." if exploring and review.state == "partial" else ""
        if exploring: note += " These are the files' own sizes; a drive that compresses or shares data, as Fedora's does by default, uses less than their sum."
        self.detail_status.set_label(prefix + review.detail + (f" Total measured: {format_bytes(review.total_bytes)}." if review.total_bytes is not None else "") + note)
        child = self.detail_rows.get_first_child()
        while child:
            following = child.get_next_sibling(); self.detail_rows.remove(child); child = following
        self._selected_trash.clear()
        self._trash_targets = {target.name: target for target in self._collector.trash_targets(review)}
        is_trash = review.title == "Trash"
        self.selection_status.set_visible(is_trash); self.review_delete_button.set_visible(is_trash)
        self._update_selection()
        regular_items = [item for item in review.items if (item.bytes_used or 0) >= 1024]
        small_items = [item for item in review.items if item not in regular_items]
        for item in regular_items:
            self._append_detail_item(item, review, allowed_root, is_trash)
        if small_items:
            more = Gtk.Button(label=f"Show More ({plural(len(small_items), 'small or unmeasured item')})")
            more.set_halign(Gtk.Align.START)
            more.connect("clicked", lambda button: self._show_small_items(button, small_items, review, allowed_root, is_trash))
            self.detail_rows.append(more)
        return GLib.SOURCE_REMOVE

    def _show_small_items(self, button, items, review, allowed_root, is_trash) -> None:
        self.detail_rows.remove(button)
        rows = []
        for item in items:
            rows.append(self._append_detail_item(item, review, allowed_root, is_trash))
        less = Gtk.Button(label="Show Less")
        less.set_halign(Gtk.Align.START)
        less.connect("clicked", lambda button: self._hide_small_items(button, rows, items, review, allowed_root, is_trash))
        self.detail_rows.append(less)

    def _hide_small_items(self, button, rows, items, review, allowed_root, is_trash) -> None:
        for item in items:
            target = self._trash_targets.get(item.name) if is_trash else None
            if target is not None:
                self._selected_trash.discard(target)
        self._update_selection()
        self.detail_rows.remove(button)
        for row in rows:
            self.detail_rows.remove(row)
        more = Gtk.Button(label=f"Show More ({plural(len(items), 'small or unmeasured item')})")
        more.set_halign(Gtk.Align.START)
        more.connect("clicked", lambda current: self._show_small_items(current, items, review, allowed_root, is_trash))
        self.detail_rows.append(more)

    def _append_detail_item(self, item: DetailItem, review: DetailReview, allowed_root, is_trash: bool) -> Gtk.Box:
        """One compact line per item: optional checkbox, name with kind/detail, a ranked bar, size, optional drill-in."""
        target = self._trash_targets.get(item.name) if is_trash else None
        row = Gtk.Box(spacing=12); row.add_css_class("storage-line")
        if target is not None:
            check = Gtk.CheckButton(); check.set_tooltip_text(f"Select {item.name} for permanent deletion"); check.set_valign(Gtk.Align.CENTER)
            check.update_property([Gtk.AccessibleProperty.LABEL], [f"Select {item.name} for permanent deletion"])
            check.connect("toggled", self._toggle_trash_target, target); row.append(check)
        icon = Gtk.Image.new_from_icon_name("folder-symbolic" if item.item_type == "Folder" else "text-x-generic-symbolic"); icon.set_valign(Gtk.Align.CENTER); row.append(icon)
        copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        name = Gtk.Label(label=item.name, xalign=0, ellipsize=3); name.add_css_class("storage-line-name"); name.set_tooltip_text(item.name); copy.append(name)
        kind = f"Hidden {item.item_type.lower()}" if item.name.startswith(".") and item.item_type in ("Folder", "File") else item.item_type
        meta = Gtk.Label(label=kind + (f" · {item.detail}" if item.detail else ""), xalign=0, ellipsize=3); meta.add_css_class("summary-detail"); copy.append(meta)
        row.append(copy)
        largest = max((other.bytes_used or 0 for other in review.items), default=0)
        exploring = self._explore_start is not None
        if largest and item.bytes_used and ((review.state == "ready" and item.state == "ready") or exploring):   # while exploring, a size that may be too low still ranks
            bar = MeterBar(6); bar.set_size_request(120, -1); bar.set_hexpand(False); bar.set_valign(Gtk.Align.CENTER)
            share = f" ({(item.bytes_used or 0) * 100 / review.total_bytes:.0f}% of {format_bytes(review.total_bytes)})" if review.total_bytes else ""
            bar.set_fraction((item.bytes_used or 0) / largest, f"{item.name}: {format_bytes(item.bytes_used)}{share}"); row.append(bar)
        size = Gtk.Label(label=format_bytes(item.bytes_used), xalign=1, width_chars=9); size.add_css_class("location-size"); size.set_valign(Gtk.Align.CENTER); row.append(size)
        if exploring and item.item_type == "Folder" and item.bytes_used is not None:
            button = make_row_icon_button(f"Open {item.name}", "go-next-symbolic"); button.add_css_class("flat"); button.set_valign(Gtk.Align.CENTER)
            button.connect("clicked", lambda _button, path=item.path: self._explore(path)); row.append(button)
        elif allowed_root is not None and item.item_type == "Folder" and item.state == "ready":
            button = make_row_icon_button("Review folder", "go-next-symbolic"); button.add_css_class("flat"); button.set_valign(Gtk.Align.CENTER)
            button.connect("clicked", lambda _button, path=item.path, name=item.name: self._start_review(path, f"User Cache · {name}", allowed_root))
            row.append(button)
        self.detail_rows.append(row)
        return row

    def _toggle_trash_target(self, checkbox, target: TrashTarget) -> None:
        if checkbox.get_active():
            self._selected_trash.add(target)
        else:
            self._selected_trash.discard(target)
        self._update_selection()

    def _update_selection(self) -> None:
        total = sum(target.size_bytes for target in self._selected_trash)
        self.selection_status.set_label(f"{plural(len(self._selected_trash), 'file')} selected, about {format_bytes(total)}. Deleted files cannot be recovered.")
        self.review_delete_button.set_sensitive(bool(self._selected_trash) and not self._busy)

    def _review_deletion(self, *_args: object) -> None:
        if not self._selected_trash or self._busy:
            return
        items = "\n".join(f"• {target.name} — {format_bytes(target.size_bytes)}" for target in sorted(self._selected_trash, key=lambda target: target.name))
        dialog = Adw.MessageDialog.new(self.get_root(), "Permanently delete these Trash files?", items + "\n\nDeleted files cannot be recovered.")
        dialog.add_response("cancel", "Cancel"); dialog.add_response("delete", "Permanently Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", self._deletion_response)
        dialog.present()

    def _deletion_response(self, _dialog, response: str) -> None:
        if response != "delete" or self._busy:
            return
        targets = tuple(self._selected_trash)
        self._busy = True; self.review_delete_button.set_sensitive(False); self.scan_button.set_sensitive(False)
        self.detail_status.set_label("Permanently deleting selected Trash files…")
        threading.Thread(target=self._delete, args=(targets,), daemon=True).start()

    def _delete(self, targets: tuple[TrashTarget, ...]) -> None:
        GLib.idle_add(self._show_deletion, self._collector.delete_trash_targets(targets))

    def _show_deletion(self, results: tuple[DeletionResult, ...]) -> bool:
        self._busy = False; self.scan_button.set_sensitive(True)
        counts = {state: sum(result.state == state for result in results) for state in ("deleted", "failed", "skipped")}
        left = counts["failed"] + counts["skipped"]
        message = f"Deleted {plural(counts['deleted'], 'file')}." if counts["deleted"] else "Nothing was deleted."
        if left: message += f" {plural(left, 'file')} {'was' if left == 1 else 'were'} left because {'it' if left == 1 else 'they'} changed, could not be removed or {'is' if left == 1 else 'are'} no longer in the Trash."
        self.status.set_label(message)
        self.refresh_space()
        self._open_review("Trash")
        return GLib.SOURCE_REMOVE

    def _close_detail(self, *_args: object) -> None:
        self._cancel.set(); self.detail_section.set_visible(False); self._explore_start = None
        for button in (self.explore_home, self.explore_drive): button.set_sensitive(True)
