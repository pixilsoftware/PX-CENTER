"""The Backup page: copy the folders you choose to another drive, keep dated versions, and bring files back."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import threading
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from my_fedora_center import backup
from my_fedora_center.backup import BackupConfig, Destination, Job, Outcome, Plan, Record, Version
from my_fedora_center.backup_schedule import BackupSchedule
from my_fedora_center.design_system import LoadingBody, make_page_header, PAGE_SIDE_MARGIN, LabeledButton, esc, make_caption, make_insight_card, make_insight_meta, make_page_container
from my_fedora_center.storage_cleanup import format_bytes
from my_fedora_center.task_panel import confirm, notice
from my_fedora_center.text import plural


def version_title(version: Version) -> str:
    return f"{version.created:%-d %B %Y, %H:%M}"


def version_detail(version: Version) -> str:
    """One line under a version: what is in it, how much it added, and whether anything is missing."""
    what = plural(len(version.sources), "folder") + (f" and {plural(version.loose_files, 'file')} from the home folder itself" if version.loose_files else "")
    text = f"{what} · {version.files:,} files, {format_bytes(version.size)} · {format_bytes(version.copied)} new or changed"
    if not version.complete: text += f" · {plural(version.error_count, 'file')} could not be copied"
    return text


def status_text(place: Destination | None, versions: tuple[Version, ...], config: BackupConfig, record: Record | None = None) -> str:
    """The page's first sentence."""
    if not config.destination: return "No backup has been made yet. Choose where to keep the backups, then choose Back Up Now."
    if place is not None and not place.ok:   # the drive is away: what this computer remembers about the last backup still helps
        last = backup.last_success(config, record) if record is not None else None
        return (f"Last backup: {backup.age_text(last)}. " if last else "") + place.problem
    if not versions: return "No backup has been made in this folder yet."
    return f"Last backup: {backup.age_text(versions[0].created)}. {plural(len(versions), 'version')} kept."


def auto_text(config: BackupConfig, record: Record, running: bool) -> str:
    """The line under the automatic backup's switches."""
    if config.auto not in backup.AUTO_DAYS: return "Off: a backup is made only when you choose Back Up Now."
    if not running: return "The automatic backup could not be turned on on this computer. Choose Off and then the schedule again to retry."
    text = ("Once an hour, while you are signed in, the computer checks whether a backup is due. It runs only when the backup drive is connected; "
            "when the drive is away nothing happens, and the reminder tells you when the last backup gets old.")
    if record.auto_at is not None and record.auto_message:
        text += f" Last try, {backup.age_text(record.auto_at)}: {record.auto_message}"
    return text


USUAL_FOLDERS = ("Documents", "Pictures", "Music", "Videos", "Downloads", "Desktop")   # shown outright; other home folders wait behind one row


class BackupView(Gtk.ScrolledWindow):
    def __init__(self, home: Path | None = None, config_path: Path | None = None, schedule: BackupSchedule | None = None, record_path: Path | None = None) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.home = home or Path.home(); self._config_path = config_path or backup.config_path()
        self.config = backup.load_config(self._config_path, self.home)
        self.schedule = schedule or BackupSchedule(); self._record_path = record_path; self._record = Record(); self._timer_on = self.config.auto in backup.AUTO_DAYS; self._setting_auto = False
        self._place: Destination | None = None; self._versions: tuple[Version, ...] = (); self._job: Job | None = None; self._loading = False; self._loaded = False; self._goal = 0; self._pulse = 0; self._result = ""; self._told = 0.0
        container = make_page_container(); self.set_child(container)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); container.set_child(content)
        content.append(make_page_header("Backup", "Copies the folders you choose to another drive and keeps dated versions, so a file you lost or changed can be brought back. "
                                   "Only your own files are read; no password is needed."))
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.connect("clicked", lambda *_a: self.refresh()); self.header_action = self.refresh_button
        self.status = Gtk.Label(label="Looking for backups…", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)

        # ---- what
        self.folders_meta = make_insight_meta("")
        folders = make_insight_card("Folders to back up", self.folders_meta); content.append(folders)
        self.folder_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.folder_list.add_css_class("boxed-list"); folders.append(self.folder_list)
        self.add_button = LabeledButton("Add Another Folder…", "list-add-symbolic"); self.add_button.set_halign(Gtk.Align.START); self.add_button.connect("clicked", self._choose_folder); folders.append(self.add_button)
        folders.append(make_caption("The folders in your home folder are listed. Hidden app settings are not part of the backup."))

        # ---- where
        place = make_insight_card("Where to keep the backups"); content.append(place)
        self.place_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.place_list.add_css_class("boxed-list"); place.append(self.place_list)
        self.place_row = Adw.ActionRow(title="No folder chosen"); self.place_row.set_subtitle_lines(4)
        self.place_row.add_prefix(Gtk.Image.new_from_icon_name("drive-removable-media-symbolic"))
        self.place_button = Gtk.Button(label="Choose Folder…", valign=Gtk.Align.CENTER); self.place_button.connect("clicked", self._choose_place); self.place_row.add_suffix(self.place_button)
        self.place_list.append(self.place_row)
        self.keep_row = Adw.ComboRow(title="Versions to keep", subtitle="After a finished backup, older versions beyond this number are removed.")
        self.keep_row.set_model(Gtk.StringList.new([str(count) for count in backup.KEEP_CHOICES])); self.keep_row.set_selected(backup.KEEP_CHOICES.index(self.config.keep))
        self.keep_row.connect("notify::selected", self._keep_changed); self.place_list.append(self.keep_row)
        self.place_note = make_caption(""); self.place_note.set_visible(False); place.append(self.place_note)

        # ---- by itself
        automatic = make_insight_card("Automatic backup and reminder"); content.append(automatic)
        self.auto_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.auto_list.add_css_class("boxed-list"); automatic.append(self.auto_list)
        self.auto_row = Adw.ComboRow(title="Back up by itself", subtitle="When a backup is due and the backup drive is connected.")
        self.auto_row.set_model(Gtk.StringList.new([label for _name, label in backup.AUTO_CHOICES])); self.auto_row.set_selected([name for name, _label in backup.AUTO_CHOICES].index(self.config.auto))
        self.auto_row.connect("notify::selected", self._auto_changed); self.auto_list.append(self.auto_row)
        self.remind_row = Adw.ComboRow(title="Remind me when the last backup is older", subtitle="Shown on the Dashboard and as a notification.")
        self.remind_row.set_model(Gtk.StringList.new([label for _days, label in backup.REMIND_CHOICES])); self.remind_row.set_selected([days for days, _label in backup.REMIND_CHOICES].index(self.config.remind_days))
        self.remind_row.connect("notify::selected", self._remind_changed); self.auto_list.append(self.remind_row)
        self.auto_note = make_caption(auto_text(self.config, self._record, self._timer_on)); automatic.append(self.auto_note)

        # ---- do it
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10); content.append(actions)
        self.backup_button = LabeledButton("Back Up Now…", "document-save-symbolic"); self.backup_button.add_css_class("suggested-action"); self.backup_button.connect("clicked", self._ask_backup); actions.append(self.backup_button)
        self.work = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); self.work.add_css_class("card"); self.work.set_visible(False); content.append(self.work)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); inner.set_margin_top(14); inner.set_margin_bottom(14); inner.set_margin_start(16); inner.set_margin_end(16); self.work.append(inner)
        self.work_title = Gtk.Label(xalign=0, wrap=True); self.work_title.add_css_class("summary-title"); inner.append(self.work_title)
        self.work_bar = Gtk.ProgressBar(); inner.append(self.work_bar)
        self.work_detail = Gtk.Label(xalign=0, wrap=True); self.work_detail.add_css_class("summary-detail"); inner.append(self.work_detail)
        self.stop_button = Gtk.Button(label="Stop", halign=Gtk.Align.START); self.stop_button.connect("clicked", self._stop); inner.append(self.stop_button)

        # ---- versions
        self.versions_meta = make_insight_meta("")
        self.versions_card = make_insight_card("Versions", self.versions_meta); content.append(self.versions_card)
        self.version_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.version_list.add_css_class("boxed-list"); self.versions_card.append(self.version_list)
        self.versions_note = make_caption(""); self.versions_card.append(self.versions_note)
        self._show_folders(); self._show_place(); self._update_buttons()
        self.loading = LoadingBody(content, self.status, (5, 3, 3))   # grey cards hold the page's place until its first figures arrive

    # ---- lifecycle --------------------------------------------------------------------------
    @property
    def working(self) -> bool:
        return self._job is not None

    def set_active(self, active: bool) -> None:
        if active and not self.working: self.refresh()

    def shutdown(self) -> None:
        """The window is closing: a running copy is stopped cleanly rather than left running unseen."""
        if self._job is not None: self._job.cancel()

    def refresh(self) -> None:
        """Looks at the backup folder again (the drive may have been connected or removed)."""
        if self._loading or self.working: return
        self._loading = True; self.refresh_button.set_sensitive(False)
        config = self.config
        def work():
            place = backup.check_destination(config.destination, self.home, config.sources) if config.destination else None
            versions = backup.list_versions(backup.backup_root(place.path)) if place is not None and place.ok else ()
            if versions: backup.note_success(config.destination, versions[0].created, self._record_path)   # the drive knows best when the last backup was
            timer_on = self._settle_timer(config.auto in backup.AUTO_DAYS)
            GLib.idle_add(self._loaded_state, config, place, versions, backup.load_record(self._record_path), timer_on)
        threading.Thread(target=work, daemon=True).start()

    def _settle_timer(self, wanted: bool) -> bool:
        """Makes the timer match the choice (it may be missing after the home folder was restored or the app moved); True when it is on."""
        try:
            self.schedule.repair(); on = self.schedule.enabled()
            if wanted and not on: return self.schedule.enable()
            if not wanted and on: return not self.schedule.disable()
            return on
        except Exception: return False

    def _loaded_state(self, config: BackupConfig, place: Destination | None, versions: tuple[Version, ...], record: Record | None = None, timer_on: bool | None = None) -> bool:
        self._loading = False; self.refresh_button.set_sensitive(True); self.loading.done()
        if config != self.config: self.refresh(); return GLib.SOURCE_REMOVE   # a choice changed while reading: read again
        self._place, self._versions, self._loaded = place, versions, True
        if record is not None: self._record = record
        if timer_on is not None: self._timer_on = timer_on
        self.status.set_label(self._result or status_text(place, versions, config, self._record))   # the result of the last action stays until the next one
        self.auto_note.set_label(auto_text(config, self._record, self._timer_on))
        self._show_place(); self._show_versions(); self._update_buttons()
        return GLib.SOURCE_REMOVE

    def _save(self, config: BackupConfig) -> None:
        self.config = replace(config, chosen=True)
        try: backup.save_config(self.config, self._config_path)
        except OSError as error: self.status.set_label(f"The choice could not be saved: {error.strerror or error}.")

    def _update_buttons(self) -> None:
        idle = not self.working
        ready = idle and bool(self.config.sources or self.config.loose) and self._place is not None and self._place.ok
        self.backup_button.set_sensitive(ready)
        self.backup_button.set_tooltip_text("" if ready or not idle else ("Choose at least one folder to back up." if not (self.config.sources or self.config.loose) else "Choose a usable folder to keep the backups in first."))
        for widget in (self.folder_list, self.add_button, self.place_button, self.keep_row, self.version_list): widget.set_sensitive(idle)

    @staticmethod
    def _clear(listing: Gtk.ListBox) -> None:
        child = listing.get_first_child()
        while child: following = child.get_next_sibling(); listing.remove(child); child = following

    # ---- folders ----------------------------------------------------------------------------
    def _show_folders(self) -> None:
        self._clear(self.folder_list)
        listed = backup.home_folders(self.home); chosen = set(self.config.sources)
        # The folders people keep their own things in, and any already chosen, are shown outright. The rest of the home
        # folder (often dozens of project and app folders) waits behind one row, so the steps below stay within reach.
        shown = [name for name in listed if name in USUAL_FOLDERS or name in chosen or any(other != name and Path(other).parts[0] == name for other in chosen)]
        rest = [name for name in listed if name not in shown]
        def folder_row(name: str) -> Adw.SwitchRow:
            row = Adw.SwitchRow(title=esc(name)); row.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic")); row.set_active(name in chosen)
            covered = next((other for other in chosen if other != name and Path(other).parts[0] == name), None)
            if covered: row.set_subtitle(esc("Only part of it is chosen below. Turn this on to back up all of it."))
            row.connect("notify::active", self._folder_toggled, name); return row
        for name in shown: self.folder_list.append(folder_row(name))
        if rest:
            more = Adw.ExpanderRow(title="Other folders in your home folder", subtitle=f"{plural(len(rest), 'folder')}, none of them chosen")
            more.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic")); more.set_expanded(getattr(self, "_more_open", False))
            more.connect("notify::expanded", lambda row, _p: setattr(self, "_more_open", row.get_expanded()))
            for name in rest: more.add_row(folder_row(name))
            self.folder_list.append(more)
        for source in self.config.sources:
            if source in listed: continue
            row = Adw.ActionRow(title=esc(source), subtitle="Added by you"); row.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic"))
            remove = Gtk.Button(icon_name="list-remove-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Stop backing up this folder"); remove.add_css_class("flat")
            remove.update_property([Gtk.AccessibleProperty.LABEL], [f"Stop backing up {source}"]); remove.connect("clicked", self._remove_folder, source); row.add_suffix(remove)
            self.folder_list.append(row)
        if not listed and not self.config.sources:
            self.folder_list.append(Adw.ActionRow(title="No folders were found in your home folder", subtitle="Use Add Another Folder to choose one."))
        loose = len(backup.home_files(self.home))
        self.loose_row = Adw.SwitchRow(title=backup.LOOSE_TITLE, subtitle=f"{plural(loose, 'file')} that {'is' if loose == 1 else 'are'} not inside any folder" if loose else "There are none right now")
        self.loose_row.add_prefix(Gtk.Image.new_from_icon_name("text-x-generic-symbolic")); self.loose_row.set_active(self.config.loose)
        self.loose_row.connect("notify::active", self._loose_toggled); self.folder_list.append(self.loose_row)
        self.folders_meta.set_label(f"{plural(len(self.config.sources), 'folder')} chosen")

    def _set_sources(self, sources: list[str]) -> None:
        self._save(replace(self.config, sources=backup.normalize_sources(self.home, sources)))
        self._show_folders(); self.refresh(); self._update_buttons()

    def _folder_toggled(self, row: Adw.SwitchRow, _property: object, name: str) -> None:
        if row.get_active() == (name in self.config.sources): return
        self._set_sources([*self.config.sources, name] if row.get_active() else [source for source in self.config.sources if source != name])

    def _loose_toggled(self, row: Adw.SwitchRow, _property: object) -> None:
        if row.get_active() != self.config.loose: self._save(replace(self.config, loose=row.get_active())); self._update_buttons()

    def _remove_folder(self, _button: Gtk.Button, source: str) -> None:
        self._set_sources([item for item in self.config.sources if item != source])

    def _choose_folder(self, *_args: object) -> None:
        dialog = Gtk.FileDialog(title="Choose a Folder to Back Up"); dialog.set_initial_folder(Gio.File.new_for_path(str(self.home)))
        def chosen(source, result):
            try: folder = source.select_folder_finish(result)
            except GLib.Error: return
            self.add_folder(Path(folder.get_path()) if folder.get_path() else None)
        dialog.select_folder(self.get_root(), None, chosen)

    def add_folder(self, folder: Path | None) -> None:
        relative = backup.relative_to_home(self.home, folder) if folder is not None else None
        if relative is None:
            notice(self, "That folder cannot be added", "Choose a folder inside your home folder. Hidden folders and shortcuts to other places cannot be backed up from here."); return
        inside = next((source for source in self.config.sources if Path(relative).is_relative_to(Path(source))), None)
        if inside is not None:
            notice(self, "Already part of the backup", f"“{relative}” is {'already chosen' if inside == relative else f'inside “{inside}”, which is already chosen'}."); return
        self._set_sources([*self.config.sources, relative])

    # ---- place ------------------------------------------------------------------------------
    def _show_place(self) -> None:
        if not self.config.destination:
            self.place_row.set_title("No folder chosen"); self.place_row.set_subtitle("Choose a folder on an external drive formatted for Linux."); (self.place_note.set_label(""), self.place_note.set_visible(False)); return
        self.place_row.set_title(esc(self.config.destination))
        place = self._place
        if place is None: self.place_row.set_subtitle(""); (self.place_note.set_label(""), self.place_note.set_visible(False)); return
        self.place_row.set_subtitle(esc(f"{format_bytes(place.free)} free" if place.ok and place.free is not None else ("Ready" if place.ok else "Cannot be used right now")))
        self.place_note.set_label(place.advice); self.place_note.set_visible(bool(place.advice))   # an empty note still took a line's room at the foot of the card

    def _choose_place(self, *_args: object) -> None:
        dialog = Gtk.FileDialog(title="Choose Where to Keep the Backups")
        def chosen(source, result):
            try: folder = source.select_folder_finish(result)
            except GLib.Error: return
            if folder.get_path(): self.set_place(Path(folder.get_path()))
        dialog.select_folder(self.get_root(), None, chosen)

    def set_place(self, folder: Path) -> None:
        """Accepts a folder only when backups can really be kept there; otherwise says why and keeps the earlier choice."""
        place = backup.check_destination(folder, self.home, self.config.sources)
        if not place.ok: notice(self, "Backups cannot be kept there", place.problem); return
        self._save(replace(self.config, destination=str(place.path))); self._place = place; self._show_place(); self.refresh()

    def _keep_changed(self, *_args: object) -> None:
        keep = backup.KEEP_CHOICES[self.keep_row.get_selected()]
        if keep != self.config.keep: self._save(replace(self.config, keep=keep))

    # ---- automatic --------------------------------------------------------------------------
    def _auto_changed(self, *_args: object) -> None:
        choice = backup.AUTO_CHOICES[self.auto_row.get_selected()][0]
        if self._setting_auto or choice == self.config.auto: return
        self.auto_row.set_sensitive(False); self.auto_note.set_label("Turning the automatic backup on…" if choice in backup.AUTO_DAYS else "Turning the automatic backup off…")
        def work():
            try: done = self.schedule.enable() if choice in backup.AUTO_DAYS else self.schedule.disable()
            except Exception: done = False
            GLib.idle_add(self._auto_set, choice, done)
        threading.Thread(target=work, daemon=True).start()

    def _auto_set(self, choice: str, done: bool) -> bool:
        self.auto_row.set_sensitive(True)
        if done:
            self._save(replace(self.config, auto=choice)); self._timer_on = choice in backup.AUTO_DAYS
            self.auto_note.set_label(auto_text(self.config, self._record, self._timer_on))
        else:   # the choice goes back to what is really in force, and the reason is said
            self._setting_auto = True; self.auto_row.set_selected([name for name, _label in backup.AUTO_CHOICES].index(self.config.auto)); self._setting_auto = False
            self.auto_note.set_label("The automatic backup could not be turned " + ("on" if choice in backup.AUTO_DAYS else "off") + " (the system's timer service did not accept the change). Nothing was changed.")
        return GLib.SOURCE_REMOVE

    def _remind_changed(self, *_args: object) -> None:
        days = backup.REMIND_CHOICES[self.remind_row.get_selected()][0]
        if days != self.config.remind_days: self._save(replace(self.config, remind_days=days))

    # ---- versions ---------------------------------------------------------------------------
    def _show_versions(self) -> None:
        self._clear(self.version_list)
        versions = self._versions
        self.versions_meta.set_label(plural(len(versions), "version") if versions else "")
        self.version_list.set_visible(bool(versions))
        if not versions:
            self.versions_note.set_label("Versions appear here after the first backup." if self._place is None or self._place.ok else "Connect the backup drive, then choose Refresh, to see its versions.")
            return
        self.versions_note.set_label("Every version is a full copy you can open in Files. Restore copies a folder into “Restored from backup” in your home folder; your current files are never overwritten.")
        for version in versions:
            row = Adw.ActionRow(title=esc(version_title(version)), subtitle=esc(version_detail(version))); row.set_subtitle_lines(3)
            icon = Gtk.Image.new_from_icon_name("object-select-symbolic" if version.complete else "dialog-warning-symbolic"); icon.add_css_class("health-good" if version.complete else "health-attention"); row.add_prefix(icon)
            if not version.complete:
                missed = Gtk.Button(label="What Was Missed", valign=Gtk.Align.CENTER); missed.connect("clicked", self._show_missed, version); row.add_suffix(missed)
            opener = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Open in Files"); opener.add_css_class("flat")
            opener.update_property([Gtk.AccessibleProperty.LABEL], [f"Open the version of {version_title(version)} in Files"]); opener.connect("clicked", self._open, version.path); row.add_suffix(opener)
            restore = Gtk.Button(label="Restore…", valign=Gtk.Align.CENTER); restore.update_property([Gtk.AccessibleProperty.LABEL], [f"Restore from the version of {version_title(version)}"])
            restore.connect("clicked", self._ask_restore, version); row.add_suffix(restore)
            delete = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Delete this version"); delete.add_css_class("flat")
            delete.update_property([Gtk.AccessibleProperty.LABEL], [f"Delete the version of {version_title(version)}"]); delete.connect("clicked", self._ask_delete, version); row.add_suffix(delete)
            self.version_list.append(row)

    def _open(self, _button: Gtk.Button | None, path: Path) -> None:
        try: Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)
        except GLib.Error as error: self.status.set_label(f"The folder could not be opened: {error.message}")

    def _show_missed(self, _button: Gtk.Button, version: Version) -> None:
        lines = [f"{Path(name).name}: {reason}\n{name}" for name, reason in version.errors[:30]]
        more = version.error_count - min(len(version.errors), 30)
        notice(self, f"{plural(version.error_count, 'file')} could not be copied", "\n\n".join(lines) + (f"\n\n…and {more:,} more." if more > 0 else "") + "\n\nEverything else is in this version.")

    def _ask_delete(self, _button: Gtk.Button, version: Version) -> None:
        last = len(self._versions) == 1
        confirm(self, f"Delete the version of {version_title(version)}?", ("This is your only version: after this there is no backup in this folder.\n\n" if last else "") +
                "Files that only this version holds are removed from the backup drive for good. Other versions and your current files are not touched.", "Delete", lambda: self._delete(version), destructive=True)

    def _delete(self, version: Version) -> None:
        if self.working: return
        self._begin("Deleting the version…", "", stoppable=False)
        root = version.path.parent
        def work():
            try: backup.delete_version(root, version); message = f"The version of {version_title(version)} was deleted."
            except (OSError, ValueError) as error: message = f"The version could not be deleted: {getattr(error, 'strerror', None) or error}."
            GLib.idle_add(self._finish, message)
        threading.Thread(target=work, daemon=True).start()

    # ---- running something ------------------------------------------------------------------
    def _begin(self, title: str, detail: str, stoppable: bool = True) -> Job:
        self._job = job = Job(); self._goal = 0; self._result = ""
        if self._pulse: GLib.source_remove(self._pulse)
        self.work.set_visible(True); self.work_title.set_label(title); self.work_detail.set_label(detail); self.work_bar.set_fraction(0); self.work_bar.pulse()
        self.stop_button.set_visible(stoppable); self.stop_button.set_sensitive(True); self.stop_button.set_label("Stop")
        self._pulse = GLib.timeout_add(250, self._pulsing); self._update_buttons()
        return job

    def _pulsing(self) -> bool:
        if not self.working or self._goal: self._pulse = 0; return GLib.SOURCE_REMOVE
        self.work_bar.pulse(); return GLib.SOURCE_CONTINUE

    def _progress(self, done: int, _percent: int) -> None:
        """Called from the copying thread for every file: the page is told at most five times a second."""
        now = time.monotonic()
        if now - self._told >= 0.2: self._told = now; GLib.idle_add(self._show_progress, done)

    def _show_progress(self, done: int) -> bool:
        if self.working and self._goal:
            self.work_bar.set_fraction(min(1.0, done / self._goal))
            self.work_detail.set_label(f"{format_bytes(min(done, self._goal))} of {format_bytes(self._goal)} copied")
        return GLib.SOURCE_REMOVE

    def _stop(self, *_args: object) -> None:
        if self._job is not None: self._job.cancel(); self.stop_button.set_sensitive(False); self.stop_button.set_label("Stopping…")

    def _finish(self, message: str) -> bool:
        self._job = None; self.work.set_visible(False); self._update_buttons()
        self._result = message; self.status.set_label(message); self.refresh()
        return GLib.SOURCE_REMOVE

    # ---- back up ----------------------------------------------------------------------------
    def _ask_backup(self, *_args: object) -> None:
        if self.working: return
        config = self.config; job = self._begin("Checking what changed since the last backup…", "Nothing is copied yet.")
        def work():
            plan = backup.plan_backup(config, self.home, job)
            GLib.idle_add(self._planned, config, plan, job)
        threading.Thread(target=work, daemon=True).start()

    def _planned(self, config: BackupConfig, plan: Plan, job: Job) -> bool:
        self._job = None; self.work.set_visible(False); self._update_buttons()
        if job.cancelled: self.status.set_label("Stopped. Nothing was copied."); return GLib.SOURCE_REMOVE
        if not plan.ok: notice(self, "The backup cannot start", plan.problem); self.status.set_label(plan.problem); return GLib.SOURCE_REMOVE
        place = self._place
        body = plan.summary + (f"\n\nFree on the backup drive: {format_bytes(plan.free)}." if plan.free is not None else "") + (f"\n\n{place.advice}" if place is not None and place.same_drive else "") + \
            "\n\nYou can keep using the computer while it runs, and stop it at any time."
        confirm(self, "Back up now?", body, "Back Up", lambda: self._run_backup(config, plan))
        return GLib.SOURCE_REMOVE

    def _run_backup(self, config: BackupConfig, plan: Plan) -> None:
        if self.working: return
        job = self._begin("Backing up…", "Reading the folders…"); self._goal = plan.stats.copied
        def work():
            outcome = backup.run_backup(config, self.home, job, self._progress)
            GLib.idle_add(self._backed_up, outcome)
        threading.Thread(target=work, daemon=True).start()

    def _backed_up(self, outcome: Outcome) -> bool:
        message = outcome.message + (f" {plural(outcome.removed, 'older version')} {'was' if outcome.removed == 1 else 'were'} removed." if outcome.removed else "")
        return self._finish(message)

    # ---- restore ----------------------------------------------------------------------------
    def _ask_restore(self, _button: Gtk.Button, version: Version) -> None:
        if self.working or not version.restorable: return
        chooser = Gtk.DropDown.new_from_strings([source or backup.LOOSE_TITLE for source in version.restorable]); chooser.update_property([Gtk.AccessibleProperty.LABEL], ["Folder to restore"])
        confirm(self, f"Restore from {version_title(version)}", "Choose the folder to bring back. It is copied into “Restored from backup” in your home folder, so nothing you have now is overwritten. "
                "For a single file, Open in Files is quicker: copy it from the version yourself.", "Continue", lambda: self._plan_restore(version, version.restorable[chooser.get_selected()]), extra=chooser)

    def _plan_restore(self, version: Version, source: str) -> None:
        if self.working: return
        job = self._begin(f"Checking “{source or backup.LOOSE_TITLE}” in the version…", "Nothing is copied yet.")
        def work():
            plan = backup.plan_restore(version, source, self.home, job)
            GLib.idle_add(self._restore_planned, version, source, plan, job)
        threading.Thread(target=work, daemon=True).start()

    def _restore_planned(self, version: Version, source: str, plan: Plan, job: Job) -> bool:
        self._job = None; self.work.set_visible(False); self._update_buttons()
        if job.cancelled: self.status.set_label("Stopped. Nothing was copied."); return GLib.SOURCE_REMOVE
        if not plan.ok: notice(self, "The folder cannot be restored", plan.problem); return GLib.SOURCE_REMOVE
        target = backup.restore_target(self.home, version, source); name = source or backup.LOOSE_TITLE
        confirm(self, f"Copy “{name}” back?", f"{plan.stats.copied_files:,} files ({format_bytes(plan.stats.copied)}) will be copied to:\n{target}\n\n" +
                (f"Your current “{source}” folder is not changed." if source else "The files you have now are not changed."), "Copy",
                lambda: self._run_restore(version, source, plan, target))
        return GLib.SOURCE_REMOVE

    def _run_restore(self, version: Version, source: str, plan: Plan, target: Path) -> None:
        if self.working: return
        job = self._begin(f"Copying “{source or backup.LOOSE_TITLE}” back…", "Reading the version…"); self._goal = plan.stats.copied
        def work():
            outcome = backup.run_restore(version, source, self.home, job, self._progress)
            GLib.idle_add(self._restored, outcome, target)
        threading.Thread(target=work, daemon=True).start()

    def _restored(self, outcome: Outcome, target: Path) -> bool:
        self._finish(outcome.message)
        if outcome.ok: confirm(self, "The copy is ready", outcome.message, "Open Folder", lambda: self._open(None, target))
        return GLib.SOURCE_REMOVE
