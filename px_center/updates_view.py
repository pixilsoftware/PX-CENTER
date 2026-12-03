"""System Updates: check for Fedora and Flatpak updates, then install all of them or the ones chosen."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import threading
import time
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from px_center.exact_change import exact
from px_center.updates import TYPE_ORDER, TYPE_TITLES, UpdateCheck, UpdateCollector, UpdateItem, UpdateSourceResult, display_version, total_download, save_summary
from px_center.text import plural
from px_center.storage_cleanup import format_bytes
from px_center.task_panel import CHANGES, UNDO_RISK, TaskPanel, confirm, notice, announce, refuse_if_busy
from px_center.maintenance import undo_preview, undo_step, undo_summary
from px_center.update_installer import HistoryEntry, InstallPlan, InstallResult, StepResult, ProgressTracker, UpdateInstaller, UpgradePreview, read_history, steps_for, stall_text, stoppable, upgrade_preview
from px_center.charts import LegendList, MeterList, SegmentedBar
from px_center.design_system import LoadingBody, make_page_header, make_page_banner, PAGE_SIDE_MARGIN, LabeledButton, make_caption, make_insight_card, make_insight_meta, make_page_container, esc

SHORT_SOURCE_NAMES = {"Fedora packages": "Fedora", "Flatpak applications": "Flatpak", "Apps in containers": "Containers"}
VISIBLE_ROWS = 12  # longer lists fold the rest behind "Show more"
INSTALL_SOURCES = {"Fedora packages": "fedora", "Flatpak applications": "flatpak", "Apps in containers": "containers"}
LOG_LINES = 400  # lines kept in the on-page install log
TYPE_ROLES = {"security": "bad", "bugfix": "warn", "enhancement": "good", "newpackage": "muted1", "": None}   # security fixes are the urgent ones
FILTERS = (("All updates", None), ("Security", "security"), ("Bug fixes", "bugfix"), ("Enhancements", "enhancement"),
           ("Apps with a launcher", "app"), ("Needs a restart", "restart"))
SORTS = ("Name", "Download size", "Type")
VERSION_CHARS = 38  # wide enough for versions such as 9.18.51^git20261102.973d8646-3.fc44
VERSION_MIN_CHARS = 14   # in a narrow window a long version is shortened in the middle rather than widening the window
CATEGORY_ICONS = {"Application": "application-x-executable-symbolic", "Kernel and boot": "application-x-firmware-symbolic", "Firmware": "application-x-firmware-symbolic",
                  "Graphics and drivers": "video-display-symbolic", "Font": "font-x-generic-symbolic", "Developer files": "text-x-generic-symbolic",
                  "Programming language": "utilities-terminal-symbolic", "System service": "emblem-system-symbolic", "Library": "application-x-addon-symbolic",
                  "Desktop": "user-desktop-symbolic", "Runtime": "application-x-addon-symbolic", "Command-line tool or component": "utilities-terminal-symbolic"}


def matches(item: UpdateItem, kind: str | None, text: str) -> bool:
    if kind == "app" and not item.icon: return False
    if kind == "restart" and not item.restart: return False
    if kind not in (None, "app", "restart") and item.kind != kind: return False
    text = text.strip().lower()
    return not text or text in item.name.lower() or text in item.summary.lower() or text in item.title.lower()


def sort_items(items, order: str) -> list[UpdateItem]:
    if order == "Download size": return sorted(items, key=lambda item: -(item.download_size or 0))
    if order == "Type": return sorted(items, key=lambda item: (TYPE_ORDER.index(item.kind) if item.kind in TYPE_ORDER else len(TYPE_ORDER), item.name.lower()))
    return sorted(items, key=lambda item: item.display_name.lower())


def type_text(item: UpdateItem) -> str:
    if not item.kind: return ""
    return TYPE_TITLES[item.kind] + (f" · {item.severity}" if item.kind == "security" and item.severity else "")


def web_address(url: str | None) -> bool:
    """Only web links (http or https) are offered: the address comes from repository metadata, not from this app."""
    return bool(url) and url.lower().startswith(("https://", "http://"))



def checking_text(fresh: bool, seconds: float) -> str:
    """What a running check says: which kind, and for how long so far, so a slow one does not look stuck."""
    spent = f"{int(seconds)} s" if seconds < 60 else f"{int(seconds // 60)} min {int(seconds % 60):02d} s"
    if not fresh: return f"Reading the saved update list… {spent}"
    return f"Checking online: downloading the latest update list… {spent}" + (" On a slow connection this can take several minutes." if seconds >= 20 else "")


def check_result_text(fresh: bool, at: datetime, successful: bool, total: int, seconds: float | None = None) -> tuple[str, bool]:
    """(what the finished check found, whether it worked). Always says that it ended and when."""
    took = f" (took {int(seconds)} s)" if seconds is not None and seconds >= 3 else ""
    if not successful:
        return ("Online check" if fresh else "Reading the saved list") + f" ended at {at:%H:%M}{took} without a usable result. The reason is below.", False
    found = "no updates" if total == 0 else plural(total, "update")
    if fresh: return f"Online check finished at {at:%H:%M}{took}: {found}.", True
    return f"Saved list read at {at:%H:%M}{took}: {found}. The saved list can be out of date: choose Check Online for the latest.", True


def held_steps(plan: InstallPlan, held: tuple[tuple[str, str], ...]) -> list:
    """The install's steps, with the Fedora packages held to what was shown. Raises ValueError when Fedora packages are
    in the plan but nothing was shown to hold them to: then nothing is installed."""
    steps = steps_for(plan)
    if any(step.command[:2] == ("pkexec", "dnf5") for step in steps) and not held: raise ValueError("what installing would change was not checked first")
    return [exact(step, held) if step.command[:2] == ("pkexec", "dnf5") else step for step in steps]


class UpdatesView(Gtk.ScrolledWindow):
    def __init__(self) -> None:
        super().__init__(vexpand=True)
        self.last_check = None  # read by the Dashboard; set after each check
        self.on_result = lambda: None  # set by the window to refresh the Dashboard's Quick look
        self._background = False
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._collector = UpdateCollector()
        self._busy = False; self._cancel = threading.Event()
        self._last_successful = None
        self._last_fresh = False
        self.installer = UpdateInstaller(); self.installing = False
        self.selected: set[tuple[str, str]] = set()   # (source, name) chosen with the row check boxes
        self._checks: dict[tuple[str, str], Gtk.CheckButton] = {}; self._syncing = False
        clamp = make_page_container(); self.set_child(clamp)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); clamp.set_child(content)
        content.append(make_page_header("System Updates", "See the updates for Fedora and your Flatpak apps, then install all of them or only the ones you choose. Checking never installs anything; installing asks for your password first."))
        # One card for looking for updates: the two ways sit side by side, with one sentence on how they differ.
        # Shown while a terminal, the software centre or another program is changing packages: this page did not start it,
        # cannot stop it, and must not start a second change on top of it.
        self.outside_banner = Gtk.Box(spacing=12); self.outside_banner.add_css_class("health-banner"); self.outside_banner.add_css_class("health-attention"); self.outside_banner.set_visible(False)
        self.outside_spinner = Gtk.Spinner(); self.outside_spinner.set_valign(Gtk.Align.START); self.outside_banner.append(self.outside_spinner)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True); self.outside_banner.append(words)
        self.outside_title = Gtk.Label(xalign=0, wrap=True); self.outside_title.add_css_class("summary-title"); words.append(self.outside_title)
        words.append(make_caption("It was started outside this app, so it cannot be followed or stopped from here. Installing and checking for updates wait until it ends, "
                                  "because two package changes cannot run together. This list is from before it started and is read again when it ends."))
        content.append(self.outside_banner)
        self._outside = None
        methods = make_insight_card("Look for updates", make_insight_meta("Nothing is installed by checking")); content.append(methods)
        methods.append(make_caption("Check Online downloads the latest update list from your update servers (recommended). "
                                    "Check Saved List uses the list already on this computer: fast, but it may be out of date."))
        buttons = Gtk.Box(spacing=12)
        self.online_button = LabeledButton("Check Online", "network-transmit-receive-symbolic"); self.online_button.add_css_class("suggested-action")
        self.online_button.set_tooltip_text("Contacts your update servers to download the latest update list."); self.online_button.connect("clicked", lambda *_args: self.check(True)); buttons.append(self.online_button)
        self.cached_button = LabeledButton("Check Saved List", "view-refresh-symbolic"); self.cached_button.set_tooltip_text("Uses the update list already saved on this computer.")
        self.cached_button.connect("clicked", lambda *_args: self.check(False)); buttons.append(self.cached_button); methods.append(buttons)
        # While a check runs: a turning wheel, a moving bar and the seconds so far, right under the button that was pressed.
        # A line of text alone did not look like work in progress, and vanished when the check ended.
        self.checking = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6); self.checking.set_visible(False)
        line = Gtk.Box(spacing=8); self.checking_spinner = Gtk.Spinner(); line.append(self.checking_spinner)
        self.checking_label = Gtk.Label(xalign=0, wrap=True, hexpand=True); self.checking_label.add_css_class("summary-title"); line.append(self.checking_label); self.checking.append(line)
        self.checking_bar = Gtk.ProgressBar(); self.checking_bar.set_pulse_step(0.08); self.checking.append(self.checking_bar)
        self.checking.append(make_caption("The list below is the previous one. It is replaced when the new one arrives; nothing is installed meanwhile."))
        methods.append(self.checking)
        # After a check: when it ended and what it found, kept here until the next one.
        self.check_result = Gtk.Box(spacing=8); self.check_result.set_visible(False)
        self.check_result_icon = Gtk.Image(); self.check_result.append(self.check_result_icon)
        self.check_result_label = Gtk.Label(xalign=0, wrap=True, hexpand=True); self.check_result.append(self.check_result_label); methods.append(self.check_result)
        self._check_started = 0.0; self._check_fresh = False; self._check_ticker = 0
        self.status = Gtk.Label(label="Choose Check Online to see the latest updates, or Check Saved List for a quick look. Nothing is installed until you choose Install.", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)
        # Summary: how many updates, from where, and what the numbers can and cannot say.
        self.summary_meta = make_insight_meta()
        self.summary = make_insight_card("Available updates", self.summary_meta); self.summary.add_css_class("hero-card"); self.summary.set_visible(False); content.append(self.summary)
        self.summary_count = Gtk.Label(label="", xalign=0); self.summary_count.add_css_class("hero-value"); self.summary.append(self.summary_count)
        self.summary_size = Gtk.Label(label="", xalign=0, wrap=True); self.summary_size.add_css_class("metric-summary-value"); self.summary.append(self.summary_size)
        self.type_bar = SegmentedBar(); self.summary.append(self.type_bar)
        self.type_legend = LegendList(); self.summary.append(self.type_legend)
        self.restart_note = Gtk.Label(label="", xalign=0, wrap=True); self.restart_note.add_css_class("insight-caption"); self.summary.append(self.restart_note)
        sources_title = Gtk.Label(label="Where they come from", xalign=0); sources_title.add_css_class("metric-label"); sources_title.set_margin_top(6); self.summary.append(sources_title)
        self.summary_sources = MeterList(); self.summary.append(self.summary_sources)
        self.summary_caption = make_caption(); self.summary.append(self.summary_caption)
        self.untracked_note = make_caption(); self.untracked_note.set_visible(False); self.summary.append(self.untracked_note)   # programs no software source knows about
        self._show_untracked()
        actions = Adw.WrapBox(child_spacing=8, line_spacing=8); actions.set_margin_top(4)   # the buttons go onto a second line in a narrow window
        self.install_all_button = LabeledButton("Install All", "software-update-available-symbolic"); self.install_all_button.add_css_class("suggested-action")
        self.install_all_button.connect("clicked", lambda *_a: self._ask_install(all_updates=True)); actions.append(self.install_all_button)
        self.install_selected_button = LabeledButton("Install Selected", "object-select-symbolic"); self.install_selected_button.set_sensitive(False)
        self.install_selected_button.connect("clicked", lambda *_a: self._ask_install(all_updates=False)); actions.append(self.install_selected_button)
        self.security_button = Gtk.Button(label="Select Security Updates"); self.security_button.add_css_class("flat")
        self.security_button.connect("clicked", self._select_security); actions.append(self.security_button)
        self.selection_note = Gtk.Label(label="Tick updates below to install only those.", xalign=0, hexpand=True, wrap=True); self.selection_note.add_css_class("metric-detail"); actions.append(self.selection_note)
        self.summary.append(actions)
        # Install progress and outcome
        self.progress_meta = make_insight_meta("")
        self.progress = make_insight_card("Installing updates", self.progress_meta); self.progress.set_visible(False); content.append(self.progress)
        self.progress_step = Gtk.Label(label="", xalign=0, wrap=True); self.progress_step.add_css_class("summary-title"); self.progress.append(self.progress_step)
        self.progress_bar = Gtk.ProgressBar(); self.progress.append(self.progress_bar)
        self.progress_line = Gtk.Label(label="", xalign=0, ellipsize=Pango.EllipsizeMode.END); self.progress_line.add_css_class("metric-detail"); self.progress.append(self.progress_line)
        self.progress_note = make_caption("Keep the computer on and plugged in until this finishes. Stopping halfway could damage the system, so there is no Cancel button."); self.progress.append(self.progress_note)
        self.stop_button = Gtk.Button(label="Stop", halign=Gtk.Align.START); self.stop_button.set_tooltip_text("Stop updating the Flatpak apps. Nothing is left half done.")
        self.stop_button.set_visible(False); self.stop_button.connect("clicked", self._stop_install); self.progress.append(self.stop_button)
        self._install_steps: list = []; self._current_step = None; self._quiet_since = time.monotonic(); self._saw_output = False; self._stalled = False
        self.log_buffer = Gtk.TextBuffer(); log_view = Gtk.TextView(buffer=self.log_buffer, editable=False, cursor_visible=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        log_view.add_css_class("startup-technical-output"); log_scroll = Gtk.ScrolledWindow(min_content_height=180, max_content_height=320); log_scroll.set_child(log_view); self._log_view = log_view
        self.log_expander = Gtk.Expander(label="Show output"); self.log_expander.set_child(log_scroll); self.progress.append(self.log_expander)
        self.changes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4); self.changes.set_visible(False)
        self.progress.insert_child_after(self.changes, self.progress_note)  # what changed comes before the raw output
        after = Gtk.Box(spacing=8)
        self.restart_button = LabeledButton("Restart Now", "system-reboot-symbolic"); self.restart_button.set_visible(False)
        self.restart_button.connect("clicked", self._ask_restart); after.append(self.restart_button)
        self.retry_button = LabeledButton("Try Again", "view-refresh-symbolic"); self.retry_button.set_visible(False)
        self.retry_button.connect("clicked", lambda *_a: self._check_then_confirm(replace(self._last_plan, offline=False), False) if getattr(self, "_last_plan", None) else None); after.append(self.retry_button)
        self.progress.append(after)
        self.offline_task = TaskPanel(self.installer); content.append(self.offline_task)
        self.toasts = Adw.ToastOverlay(); self.toasts.set_child(Gtk.Box()); content.append(self.toasts)
        # Updates prepared for the next restart: say so, and offer to restart or to cancel them.
        self.offline_banner = make_page_banner("Updates are ready and will be installed the next time you restart.", "Discard…")
        self.offline_banner.connect("button-clicked", lambda *_a: self._ask_cancel_offline()); content.insert_child_after(self.offline_banner, content.get_first_child())
        self.list_tools = Gtk.Box(spacing=10); self.list_tools.set_visible(False); content.append(self.list_tools)
        self.search = Gtk.SearchEntry(placeholder_text="Search updates by name or description", hexpand=True); self.search.connect("search-changed", lambda *_a: self._render_lists()); self.list_tools.append(self.search)
        self.filter = Gtk.DropDown.new_from_strings([label for label, _kind in FILTERS]); self.filter.update_property([Gtk.AccessibleProperty.LABEL], ["Show"])
        self.filter.connect("notify::selected", lambda *_a: self._render_lists()); self.list_tools.append(self.filter)
        self.sort = Gtk.DropDown.new_from_strings(list(SORTS)); self.sort.update_property([Gtk.AccessibleProperty.LABEL], ["Sort by"])
        self.sort.connect("notify::selected", lambda *_a: self._render_lists()); self.list_tools.append(self.sort)
        self.showing = Gtk.Label(label="", xalign=1); self.showing.add_css_class("metric-detail"); self.list_tools.append(self.showing)
        self.results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); content.append(self.results)
        # What changed on this computer recently, from dnf5's own history
        self.history_card = make_insight_card("Recent package changes", make_insight_meta("From dnf5 history"))
        self.history_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.history_list.add_css_class("boxed-list"); self.history_card.append(self.history_list)
        self.history_card.append(make_caption("Includes changes made by the Software app or other tools. Each row shows how many packages changed. "
                                              "Undo first checks with Fedora's servers and shows what it would do; large updates usually cannot be undone, because the older versions are no longer offered."))
        self.undo_task = TaskPanel(self.installer); self.history_card.append(self.undo_task)
        self.history_card.set_visible(False); content.append(self.history_card)
        self._history_loaded = False
        CHANGES.watch(self._outside_changed, lambda call: GLib.idle_add(lambda: (call(), GLib.SOURCE_REMOVE)[1]))   # one watcher for the whole app
        self.loading = LoadingBody(content, self.status, (4, 6), waiting=False)   # grey cards while a first read is under way; nothing is read until asked

    def set_active(self, active: bool) -> None:
        if not active and not self._background:  # the app's own check at opening keeps running
            self._cancel.set()
        if active and not self._history_loaded: self.load_history()

    def _outside_changed(self, found, before) -> None:
        """Called on the window's thread when package work started elsewhere begins or ends, whichever page is open."""
        self._outside = found
        if found is not None:
            self.outside_title.set_label(found.sentence); self.outside_spinner.start(); self.outside_banner.set_visible(True)
            if self.last_check is None:   # nothing listed yet: the usual invitation to press a button would point at buttons that are waiting
                self.status.set_label("The update list is read by itself as soon as the other program has finished."); self.status.set_visible(True)
        else:
            self.outside_spinner.stop(); self.outside_banner.set_visible(False)
        self._update_install_buttons()
        if not self._busy and not self.installing:
            for button in (self.online_button, self.cached_button): button.set_sensitive(found is None)   # a check now would only wait behind it
        if found is None and before is not None and not self.installing:
            self.toasts.add_toast(Adw.Toast(title=f"{before.tool} has finished. Reading the update list again…", timeout=6))
            # What was available before is not what is available now. Read like the check at opening, so leaving the page does not cancel it.
            if self._busy: self._recheck_after_install = True
            else: self.check_in_background()

    # ---- history ---------------------------------------------------------------------------
    def load_history(self) -> None:
        self._history_loaded = True
        threading.Thread(target=lambda: GLib.idle_add(self._show_history, read_history()), daemon=True).start()

    def _show_history(self, entries: list[HistoryEntry]) -> bool:
        child = self.history_list.get_first_child()
        while child: following = child.get_next_sibling(); self.history_list.remove(child); child = following
        today = datetime.now().date()
        for entry in entries:
            when = f"Today {entry.when:%H:%M}" if entry.when.date() == today else f"{entry.when:%-d %b %Y, %H:%M}"
            row = Adw.ActionRow(title=esc(entry.summary), subtitle=esc(when + ("" if entry.ok else " · did not finish")))
            row.set_title_lines(1)
            count = Gtk.Label(label=f"{entry.changed} package{'s' if entry.changed != 1 else ''}"); count.add_css_class("metric-detail"); row.add_suffix(count)
            if not entry.ok: row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
            if entry.id and entry.ok:   # a finished change can be asked to be undone; a preview says first what that would do
                undo = Gtk.Button(label="Undo…", valign=Gtk.Align.CENTER); undo.add_css_class("flat")
                undo.update_property([Gtk.AccessibleProperty.LABEL], [f"Undo: {entry.summary}"])
                undo.connect("clicked", self._ask_undo, entry); row.add_suffix(undo)
            self.history_list.append(row)
        self.history_card.set_visible(bool(entries))
        return GLib.SOURCE_REMOVE

    def _ask_undo(self, button: Gtk.Button, entry: HistoryEntry) -> None:
        """Look first (no password, nothing changes), then show exactly what undoing would do and ask."""
        if refuse_if_busy(self): return
        button.set_sensitive(False); button.set_label("Checking…")
        def work(): GLib.idle_add(self._undo_checked, button, entry, undo_preview(entry.id))
        threading.Thread(target=work, daemon=True).start()

    def _undo_checked(self, button: Gtk.Button, entry: HistoryEntry, preview) -> bool:
        button.set_sensitive(True); button.set_label("Undo…")
        if preview.problem:
            notice(self, "This change cannot be undone here", preview.problem); return GLib.SOURCE_REMOVE
        body = (f"Undoing “{entry.summary}” will:\n{undo_summary(preview)}\n\n" + (preview.warning + "\n\n" if preview.warning else "")
                + "You will be asked for your password. Apps that were removed keep their settings and files in your home folder.")
        def go():
            self.undo_task.run(f"Undoing: {entry.summary}", [exact(undo_step(entry.id), preview.plan)], lambda _result: (self.load_history(), self.check(False)), log_name="undo.log")
        confirm(self, "Undo this change?", body, "Undo", go, destructive=True, require=UNDO_RISK)
        return GLib.SOURCE_REMOVE

    def check_in_background(self) -> None:
        """The check the app runs once when it opens: cached data only, nothing downloaded."""
        if self._busy: return
        self._background = True; self.check(False)

    def check(self, fresh: bool) -> None:
        if self._busy:
            return
        # Reading the list while another program changes packages does not fail: it waits behind that program, for as long as it
        # takes. So no check is started then; the list is read by itself when the other program has finished.
        found = CHANGES.outside()
        if found is not None:
            self._background = False
            if self._outside is None or self._outside.pid != found.pid: self._outside_changed(found, self._outside)
            return
        self._busy = True; self._cancel = threading.Event(); self.loading.start()
        self.cached_button.set_sensitive(False); self.online_button.set_sensitive(False); self._update_install_buttons()  # no install from a list being replaced
        self.status.set_visible(False)   # the card above says what is going on while it runs
        self._check_started = time.monotonic(); self._check_fresh = fresh
        self.check_result.set_visible(False); self.checking.set_visible(True); self.checking_spinner.start(); self._tick_check()
        if not self._check_ticker: self._check_ticker = GLib.timeout_add(200, self._tick_check)
        threading.Thread(target=self._check, args=(fresh,), daemon=True).start()

    def _tick_check(self) -> bool:
        if not self._busy:
            self._check_ticker = 0; return GLib.SOURCE_REMOVE
        self.checking_bar.pulse(); self.checking_label.set_label(checking_text(self._check_fresh, time.monotonic() - self._check_started))
        return GLib.SOURCE_CONTINUE

    def _show_check_result(self, check: UpdateCheck, successful: bool, total: int) -> None:
        self.checking_spinner.stop(); self.checking.set_visible(False)
        text, good = check_result_text(check.fresh, check.checked_at, successful, total, time.monotonic() - self._check_started if self._check_started else None)
        self.check_result_icon.set_from_icon_name("object-select-symbolic" if good else "dialog-warning-symbolic")
        self.check_result_label.set_label(text); self.check_result.set_visible(True)

    def _check(self, fresh: bool) -> None:
        try:
            check = self._collector.check(fresh, self._cancel)
            if not self._cancel.is_set(): save_summary(check)   # the desktop widget shows these numbers
        except Exception as error:  # an unexpected failure must not leave the page "checking" forever
            check = UpdateCheck(datetime.now(), fresh, (UpdateSourceResult("Fedora packages", "failed", f"The check stopped unexpectedly: {error}"),))
        GLib.idle_add(self._show, check)

    def _show(self, check: UpdateCheck) -> bool:
        self.last_check = check; self._background = False; self.on_result()
        self._busy = False; self.loading.done()
        for button in (self.cached_button, self.online_button): button.set_sensitive(not self.installing)  # never check while installing
        if self._outside is not None:
            for button in (self.cached_button, self.online_button): button.set_sensitive(False)   # a check now would only wait behind the change that is running
        self._refresh_offline()
        if getattr(self, "_recheck_after_install", False) and not self.installing:
            self._recheck_after_install = False; GLib.idle_add(lambda: (self.check(False), GLib.SOURCE_REMOVE)[1])
        available = {(source.source, item.name) for source in check.sources for item in source.updates}
        self.selected &= available
        total = sum(len(source.updates) for source in check.sources)
        successful = any(source.state in ("updates_available", "no_updates") for source in check.sources)
        if successful:
            self._last_successful = check.checked_at; self._last_fresh = check.fresh
        self._render_lists()
        self._show_summary(check, successful, total); self._update_install_buttons()
        self._show_check_result(check, successful, total)
        if not successful:
            if self._last_successful is None:
                self.status.set_label("The update list could not be read. Choose Check Online to download a fresh one.")
            else:
                checked = self._last_successful.strftime("%H:%M")
                origin = "online check" if self._last_fresh else "saved list"
                self.status.set_label(f"This check did not return usable update data. The list below is from the {origin} at {checked}.")
        else:
            incomplete = [source.source for source in check.sources if source.state not in ("updates_available", "no_updates")]
            suffix = f" {plural(total, 'update')} listed."
            if incomplete:
                suffix += " Other source results are unavailable or incomplete."
            if check.fresh:
                checked = check.checked_at.strftime("%H:%M")
                self.status.set_label(f"Checked online at {checked}.{suffix}")
            else:
                checked = check.checked_at.strftime("%H:%M")
                cached_limit = "No updates in the saved list does not confirm that the computer is up to date. Choose Check Online to be sure."
                self.status.set_label(f"Checked the saved list at {checked}.{suffix}" + (f" {cached_limit}" if total == 0 else ""))
            # The summary card already states count and freshness; keep the strip only when it adds a caveat.
            self.status.set_visible(bool(incomplete) or total == 0)
            return GLib.SOURCE_REMOVE
        self.status.set_visible(True)
        return GLib.SOURCE_REMOVE

    def _show_summary(self, check: UpdateCheck, successful: bool, total: int) -> None:
        self.summary.set_visible(successful)
        if not successful: return
        items = [item for source in check.sources for item in source.updates]
        self.summary_count.set_label(("Up to date" if check.fresh else "No updates in the saved list") if total == 0 else plural(total, "update"))
        self.summary_meta.set_label(f"{'Online check' if check.fresh else 'Saved list'} · {check.checked_at:%H:%M}")
        download = total_download(items); installed = sum(item.install_size or 0 for item in items)
        unknown = sum(1 for item in items if item.download_size is None)
        self.summary_size.set_label(f"{format_bytes(download)} to download" + (f" · {format_bytes(installed)} once installed" if installed else "")
                                    + (f" · size not reported for {unknown}" if unknown else "") if download else "")
        self.summary_size.set_visible(bool(download))
        counts = {kind: sum(1 for item in items if item.kind == kind) for kind in TYPE_ORDER}
        urgent = sum(1 for item in items if item.kind == "security" and item.severity in ("Critical", "Important"))
        parts = [(TYPE_TITLES[kind] if kind else "No advisory", counts[kind], TYPE_ROLES[kind]) for kind in TYPE_ORDER if counts[kind]]
        self.type_bar.set_parts(parts, total or 1, lambda value: plural(value, "update"))
        # The split by kind is shown when there is something to split: with no advisory on any update it was one grey bar that said nothing.
        split = any(role for _name, _count, role in parts); self.type_bar.set_visible(split); self.type_legend.set_visible(split)
        self.type_legend.set_parts([(name + (f" ({urgent} critical or important)" if role == "bad" and urgent else ""), role, str(value)) for name, value, role in parts])
        restart = [item.display_name for item in items if item.restart]
        self.restart_note.set_label(f"{len(restart)} of these usually need{'s' if len(restart) == 1 else ''} a restart to take effect: {', '.join(restart[:5])}{' and more' if len(restart) > 5 else ''}." if restart else "")
        self.restart_note.set_visible(bool(restart))
        repositories: dict[str, int] = {}
        for source in check.sources:
            for item in source.updates:
                short = SHORT_SOURCE_NAMES.get(source.source, source.source)
                key = f"{short} · {item.source}" if item.source else short
                repositories[key] = repositories.get(key, 0) + 1
        ranked = sorted(repositories.items(), key=lambda pair: pair[1], reverse=True)
        largest = ranked[0][1] if ranked else 1
        self.summary_sources.set_rows([(name, count / largest, str(count), f"{plural(count, 'update')} from {name}") for name, count in ranked[:5]])
        self.summary_sources.set_visible(bool(ranked))
        per_source = [f"{len(source.updates)} from {source.source}" for source in check.sources if source.updates]
        caption = ("; ".join(per_source) + ". ") if per_source else ""
        caption += "Types and severities come from Fedora's update advisories. "
        caption += "Nothing is installed until you choose Install." if check.fresh else "Cached data can be out of date; Check Online asks your update servers for fresh metadata."
        self.summary_caption.set_label(caption)

    # ---- the lists ------------------------------------------------------------------------
    def _render_lists(self) -> None:
        child = self.results.get_first_child()
        while child:
            following = child.get_next_sibling(); self.results.remove(child); child = following
        self._checks = {}
        # Every row's version and size columns share one width, so they line up down the list.
        self._version_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL); self._size_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        check = self.last_check
        if check is None: return
        kind = FILTERS[self.filter.get_selected()][1]; text = self.search.get_text(); order = SORTS[self.sort.get_selected()]
        total = shown = 0
        for source in check.sources:
            items = sort_items([item for item in source.updates if matches(item, kind, text)], order)
            total += len(source.updates); shown += len(items)
            self.results.append(self._source_card(source, items, bool(kind or text.strip())))
        self.list_tools.set_visible(total > 0)
        self.showing.set_label(f"Showing {shown} of {total}" if shown != total else plural(total, "update"))

    def _source_card(self, source: UpdateSourceResult, items: list | None = None, filtered: bool = False) -> Gtk.Box:
        items = list(source.updates) if items is None else items
        size = total_download(items)
        meta = self._source_summary(source) + (f" · {format_bytes(size)} to download" if size else "")
        card = make_insight_card(source.source, make_insight_meta(meta))
        if source.state != "updates_available":  # with updates, the count in the header already says it
            message = Gtk.Label(label=source.message, xalign=0, wrap=True); message.add_css_class("summary-detail"); card.append(message)
        if not source.updates:
            return card
        if not items:
            empty = Gtk.Label(label="No updates here match the search or filter.", xalign=0); empty.add_css_class("summary-detail"); card.append(empty)
            return card
        if source.source in INSTALL_SOURCES:
            every = Gtk.CheckButton(label=f"Select all {len(items)}" + (" shown" if filtered else "")); every.add_css_class("metric-detail")
            every.connect("toggled", self._select_items, source.source, items); card.append(every)
        card.append(self._update_list(items[:VISIBLE_ROWS], source.source))
        hidden = items[VISIBLE_ROWS:]
        if hidden:
            more = Gtk.Expander(label=f"Show {len(hidden)} more"); more.set_child(self._update_list(hidden, source.source)); card.append(more)
        return card

    def _icon(self, item: UpdateItem) -> Gtk.Widget:
        theme = Gtk.IconTheme.get_for_display(self.get_display()) if self.get_display() else None
        if item.icon and theme is not None and theme.has_icon(item.icon):
            image = Gtk.Image.new_from_icon_name(item.icon); image.set_pixel_size(32); return image
        image = Gtk.Image.new_from_icon_name(CATEGORY_ICONS.get(item.category, "package-x-generic-symbolic")); image.add_css_class("update-icon-well")
        return image

    def _update_list(self, items, source: str = "") -> Gtk.ListBox:
        listing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); listing.add_css_class("boxed-list")
        listing.connect("row-activated", lambda _list, row: self._show_details(row.get_child().item))  # click a row for its details
        for item in items:
            row = Gtk.Box(spacing=12); row.add_css_class("update-line")
            if source in INSTALL_SOURCES:
                key = (source, item.name)
                check = Gtk.CheckButton(active=key in self.selected, valign=Gtk.Align.CENTER)
                check.update_property([Gtk.AccessibleProperty.LABEL], [f"Select {item.display_name}"])
                check.connect("toggled", self._toggled, key); self._checks[key] = check; row.append(check)
            icon = self._icon(item); icon.set_valign(Gtk.Align.CENTER); row.append(icon)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
            heading = Gtk.Box(spacing=8)
            name = Gtk.Label(label=item.display_name, xalign=0, ellipsize=Pango.EllipsizeMode.END); name.add_css_class("update-line-name"); heading.append(name)
            label = type_text(item)
            if label:
                badge = Gtk.Label(label=label, ellipsize=Pango.EllipsizeMode.END); badge.add_css_class("update-badge"); badge.add_css_class(f"badge-{item.kind}"); badge.set_tooltip_text(label); heading.append(badge)   # shortens in a narrow window instead of widening it
            if item.restart:
                badge = Gtk.Label(label="Restart", ellipsize=Pango.EllipsizeMode.END); badge.add_css_class("update-badge"); badge.add_css_class("badge-restart"); badge.set_tooltip_text("Usually takes effect only after a restart"); heading.append(badge)
            text.append(heading)
            detail = " · ".join(part for part in ((item.name if item.title and item.title != item.name else ""), item.summary or item.category) if part)
            line = Gtk.Label(label=detail, xalign=0, ellipsize=Pango.EllipsizeMode.END); line.add_css_class("metric-detail"); text.append(line)
            row.append(text)
            versions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
            installed = self._version_value(item.installed_version, installed=True)
            for text, css in ((display_version(item.available_version) if item.available_version != "Version unavailable" else "Version not reported", "update-version-new"),
                              (f"from {display_version(installed)}" if installed != "Not reported by the update source." else "installed version not reported", "update-line-version")):
                label = Gtk.Label(label=text, xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, width_chars=VERSION_MIN_CHARS, max_width_chars=VERSION_CHARS)
                label.add_css_class(css); label.set_tooltip_text(text); versions.append(label)
            row.append(versions)
            if getattr(self, "_version_column", None): self._version_column.add_widget(versions)
            sizes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER); sizes.set_size_request(110, -1)
            if getattr(self, "_size_column", None): self._size_column.add_widget(sizes)
            down = Gtk.Label(label=format_bytes(item.download_size) if item.download_size is not None else "—", xalign=1); down.add_css_class("update-size"); sizes.append(down)
            disk = Gtk.Label(label=f"{format_bytes(item.install_size)} installed" if item.install_size else "download", xalign=1); disk.add_css_class("update-line-version"); sizes.append(disk)
            row.append(sizes)
            tooltip = [item.display_name, f"Package: {item.name}{'.' + item.arch if item.arch else ''}", f"Installed: {installed}", f"New: {item.available_version}",
                       f"Repository: {item.source}"]
            if item.kind: tooltip.append(f"Advisory: {item.advisory} ({type_text(item)})")
            if item.download_size is not None: tooltip.append(f"Download: {format_bytes(item.download_size)}")
            if item.install_size: tooltip.append(f"Installed size: {format_bytes(item.install_size)}")
            if item.url: tooltip.append(item.url)
            row.set_tooltip_text("\n".join(tooltip))
            row.item = item; listing.append(row)
        return listing

    # ---- choosing and installing ---------------------------------------------------------
    def _installable(self) -> dict[str, list[str]]:
        check = self.last_check
        found: dict[str, list[str]] = {"fedora": [], "flatpak": [], "containers": []}
        for source in (check.sources if check else ()):
            kind = INSTALL_SOURCES.get(source.source)
            if kind: found[kind].extend(item.name for item in source.updates)
        return found

    def _toggled(self, check: Gtk.CheckButton, key: tuple[str, str]) -> None:
        (self.selected.add if check.get_active() else self.selected.discard)(key)
        if not self._syncing: self._update_install_buttons()

    def _select_items(self, every: Gtk.CheckButton, source: str, items) -> None:
        self._syncing = True
        for item in items:
            key = (source, item.name)
            if key in self._checks: self._checks[key].set_active(every.get_active())
            else: (self.selected.add if every.get_active() else self.selected.discard)(key)
        self._syncing = False; self._update_install_buttons()

    def _select_security(self, *_args) -> None:
        check = self.last_check
        self._syncing = True
        for source in (check.sources if check else ()):
            for item in source.updates:
                if item.kind == "security" and source.source in INSTALL_SOURCES:
                    key = (source.source, item.name); self.selected.add(key)
                    if key in self._checks: self._checks[key].set_active(True)
        self._syncing = False; self._update_install_buttons()

    def _selected_items(self) -> list:
        check = self.last_check
        return [item for source in (check.sources if check else ()) for item in source.updates if (source.source, item.name) in self.selected]

    def _update_install_buttons(self) -> None:
        total = sum(len(names) for names in self._installable().values())
        chosen = len({name for _source, name in self.selected})
        every = [item for source in (self.last_check.sources if self.last_check else ()) for item in source.updates]
        size = total_download(every); chosen_size = total_download(self._selected_items())
        self.install_all_button.set_label(f"Install All ({total}{' · ' + format_bytes(size) if size else ''})" if total else "Install All")
        self.install_all_button.set_sensitive(total > 0 and not self.installing and not self._busy and self._outside is None)
        self.install_selected_button.set_label(f"Install Selected ({chosen}{' · ' + format_bytes(chosen_size) if chosen_size else ''})" if chosen else "Install Selected")
        security = sum(1 for item in every if item.kind == "security")
        self.security_button.set_label(f"Select Security Updates ({security})"); self.security_button.set_visible(security > 0)
        self.install_selected_button.set_sensitive(chosen > 0 and not self.installing and not self._busy and self._outside is None)
        self.selection_note.set_label(f"{chosen} chosen, {format_bytes(chosen_size)} to download." if chosen and chosen_size else f"{chosen} chosen below." if chosen else "Tick updates below to install only those.")

    def _show_untracked(self) -> None:
        """Says which programs this page cannot follow, so "no updates" is never read as "everything is up to date"."""
        from px_center.container_apps import untracked_apps, untracked_text
        try: text = untracked_text(untracked_apps())
        except Exception: text = ""
        self.untracked_note.set_label(text); self.untracked_note.set_visible(bool(text))

    def plan(self, all_updates: bool) -> InstallPlan:
        found = self._installable()
        if all_updates:   # every update that was shown, by name: never an open-ended "upgrade everything"
            return InstallPlan(tuple(dict.fromkeys(found["fedora"])), tuple(dict.fromkeys(found["flatpak"])), containers=tuple(found["containers"]))
        chosen = {kind: tuple(name for source, name in sorted(self.selected) if INSTALL_SOURCES.get(source) == kind) for kind in ("fedora", "flatpak", "containers")}
        return InstallPlan(chosen["fedora"], chosen["flatpak"], containers=chosen["containers"])

    def _ask_install(self, all_updates: bool) -> None:
        self._check_then_confirm(self.plan(all_updates), all_updates)

    def _check_then_confirm(self, plan: InstallPlan, all_updates: bool) -> None:
        if plan.empty or self.installing: return
        if not plan.fedora: self._confirm_install(plan, all_updates, None); return
        # Fedora packages: ask dnf first what installing them would change (no password), show that, and hold the
        # install to it, so it never does more than was shown.
        self.status.set_label("Checking what installing would change…"); self.status.set_visible(True)
        for button in (self.install_all_button, self.install_selected_button): button.set_sensitive(False)
        def work() -> None:
            try: preview = upgrade_preview(plan.fedora)
            except Exception: preview = UpgradePreview(problem="What installing would change could not be worked out. Nothing was changed.")
            GLib.idle_add(self._previewed, plan, all_updates, preview)
        threading.Thread(target=work, daemon=True).start()

    def _previewed(self, plan: InstallPlan, all_updates: bool, preview) -> bool:
        self.status.set_label(""); self._update_install_buttons()
        if preview.problem: notice(self, "The updates were not installed", preview.problem); return GLib.SOURCE_REMOVE
        self._confirm_install(plan, all_updates, preview)
        return GLib.SOURCE_REMOVE

    def _confirm_install(self, plan: InstallPlan, all_updates: bool, preview) -> None:
        found = self._installable()
        fedora = len(found["fedora"]) if plan.fedora is None else len(plan.fedora or ())
        flatpak = len(found["flatpak"]) if plan.flatpak is None else len(plan.flatpak or ())
        contained = len(plan.containers)
        parts = [text for text in (f"{fedora} Fedora package{'s' if fedora != 1 else ''}" if fedora else "", f"{flatpak} Flatpak app{'s' if flatpak != 1 else ''}" if flatpak else "",
                                   f"{contained} app{'s' if contained != 1 else ''} in a container" if contained else "") if text]
        changes = ""
        if preview is not None:
            shown = list(preview.lines[:12]); more = len(preview.lines) - len(shown)
            changes = "\n\nFedora packages, exactly this:\n" + "\n".join(f"• {line}" for line in shown) + (f"\n• and {more} more" if more > 0 else "") + \
                      (f"\n\nThis would remove or roll back {', '.join(preview.taken_away[:5])}." if preview.taken_away else "") + \
                      "\n\nIf the servers change in the meantime, nothing is installed and you are told."
        body = "The updates are downloaded and installed now. Keep the computer on until it finishes; if a restart is needed afterwards, you will be told." + changes + \
               (" A Flatpak app may ask for new permissions with its update; the Software app shows them." if flatpak else "") + \
               (" An app in a container is updated by the container's own package tool; close and reopen that app afterwards to use the new version." if contained else "") + \
               (" You will be asked for your password." if fedora else "")
        dialog = Adw.AlertDialog(heading=f"Install {' and '.join(parts)}?", body=body)
        dialog.add_response("cancel", "Cancel"); dialog.add_response("install", "Install")
        dialog.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED); dialog.set_default_response("cancel"); dialog.set_close_response("cancel")
        offline = None
        if fedora:
            # System components are safest replaced while nothing runs: offered, and ticked when the choice includes them.
            chosen = [item for source in (self.last_check.sources if self.last_check else ()) for item in source.updates
                      if source.source == "Fedora packages" and (plan.fedora is None or item.name in plan.fedora)]
            core = any(item.restart for item in chosen)
            offline = Gtk.CheckButton(label="Install Fedora packages during the next restart (safer for system updates)", active=core)
            offline.set_tooltip_text("Everything is downloaded now and installed while the computer restarts, when no app is using the files.")
            dialog.set_extra_child(offline)
        dialog.connect("response", lambda _d, response: self.install(replace(plan, offline=bool(offline and offline.get_active())), preview.plan if preview else ()) if response == "install" else None)
        dialog.present(self.get_root())

    def install(self, plan: InstallPlan, held: tuple[tuple[str, str], ...] = ()) -> None:
        """``held``: what dnf said it would do for the Fedora packages; the install runs only while that is still so."""
        if self.installing or plan.empty: return
        try: steps_now = held_steps(plan, held)
        except ValueError as error:
            notice(self, "The updates were not installed", f"{str(error)[0].upper()}{str(error)[1:]}. Check again, then install."); return
        if not CHANGES.begin("Installing updates"):
            self.toasts.add_toast(Adw.Toast(title=f"Another change is still running: {CHANGES.refused}. Try again when it has finished.", timeout=8)); return
        self._last_plan = plan; self._tracker = ProgressTracker(steps=max(1, len(steps_for(plan))))
        self.installing = True; self._update_install_buttons(); self.cached_button.set_sensitive(False); self.online_button.set_sensitive(False)
        self.results.set_sensitive(False)  # the choice is fixed once installing starts
        self.log_buffer.set_text(""); self._log_lines = 0
        for widget in (self.restart_button, self.retry_button, self.changes): widget.set_visible(False)
        self.progress_note.set_visible(True); self.progress_bar.set_fraction(0.0)
        self.progress_line.set_ellipsize(Pango.EllipsizeMode.END); self.progress_line.set_wrap(False)
        self.progress_meta.set_label(f"Started {datetime.now():%H:%M}")
        self.progress.set_visible(True); self.progress_step.set_label("Starting…"); self.progress_line.set_label("Waiting for your password…" if plan.fedora != () else "Starting the Flatpak update…" if plan.flatpak != () else "Starting the update inside the container…")
        self._install_steps = steps_now; steps = len(self._install_steps)
        self._current_step = None; self._quiet_since = time.monotonic(); self._saw_output = False; self._stalled = False
        self.stop_button.set_visible(False); self.stop_button.set_sensitive(True); self.stop_button.set_label("Stop")
        GLib.timeout_add(1000, self._watch_quiet)
        def on_step(index: int, label: str) -> None:
            verb = "Preparing" if plan.offline and label == "Fedora packages" else "Installing"
            GLib.idle_add(self._step_started, index, f"{verb} {label}" + (" for the next restart" if verb == "Preparing" else "") + (f" (step {index + 1} of {steps})" if steps > 1 else "") + "…")
        def work():
            try:
                result = self.installer.run(steps_now, lambda line: GLib.idle_add(self._log, line), on_step, "update-install.log", "update install")
            except Exception as error:  # always report back, so the page never stays "installing"
                result = InstallResult([StepResult("Updates", False, f"Stopped unexpectedly: {error}")])
            GLib.idle_add(self._installed, result)
        threading.Thread(target=work, daemon=True).start()

    def _step_started(self, index: int, text: str) -> bool:
        self._tracker.start_step(index); self.progress_step.set_label(text); self.progress_bar.set_fraction(self._tracker.fraction)
        self._current_step = self._install_steps[index] if 0 <= index < len(self._install_steps) else None
        self._quiet_since = time.monotonic(); self._saw_output = False
        self.stop_button.set_visible(stoppable(self._current_step))   # only the Flatpak step is safe to stop
        return GLib.SOURCE_REMOVE

    def _watch_quiet(self, now: float | None = None) -> bool:
        """A step that has gone quiet is explained (waiting for the password, a lock, a slow server); it is never ended by the app."""
        if not self.installing: return GLib.SOURCE_REMOVE
        quiet = (time.monotonic() if now is None else now) - self._quiet_since
        text = stall_text(quiet, self._current_step, self._saw_output, "another package manager" in self._tracker.text.lower(), self._tracker.phase == "transaction")
        if text is not None and text != self.progress_line.get_label():
            self._stalled = True; self.progress_line.set_ellipsize(Pango.EllipsizeMode.NONE); self.progress_line.set_wrap(True); self.progress_line.set_label(text)
        return GLib.SOURCE_CONTINUE

    def _stop_install(self, *_args: object) -> None:
        if self.installing and self.installer.stop(): self.stop_button.set_sensitive(False); self.stop_button.set_label("Stopping…")

    def _log(self, line: str) -> bool:
        if not line.startswith(("$ ", "→ ")):
            self._quiet_since = time.monotonic(); self._saw_output = True
            if self._stalled: self._stalled = False; self.progress_line.set_ellipsize(Pango.EllipsizeMode.END); self.progress_line.set_wrap(False)
            self._tracker.feed(line); self.progress_line.set_label(self._tracker.text); self.progress_bar.set_fraction(self._tracker.fraction)
        end = self.log_buffer.get_end_iter(); self.log_buffer.insert(end, line + "\n"); self._log_lines += 1
        if self._log_lines > LOG_LINES:
            start = self.log_buffer.get_start_iter(); cut = self.log_buffer.get_iter_at_line(self._log_lines - LOG_LINES)[1]
            self.log_buffer.delete(start, cut); self._log_lines = LOG_LINES
        self._log_view.scroll_to_iter(self.log_buffer.get_end_iter(), 0, False, 0, 1)
        return GLib.SOURCE_REMOVE

    def _installed(self, result: InstallResult) -> bool:
        CHANGES.end()
        self.installing = False; self.results.set_sensitive(True); self.progress_note.set_visible(False); self.stop_button.set_visible(False); self._current_step = None
        self.progress_bar.set_fraction(1.0 if result.ok else self._tracker.fraction)
        self.progress_meta.set_label(f"{self.progress_meta.get_label()} · finished {datetime.now():%H:%M}")
        updated = [change for change in result.changes if change[0] != "Removing"]
        if result.ok:
            title = f"Installed {len(updated)} update{'s' if len(updated) != 1 else ''}." if updated else "Updates installed."
        elif result.stopped:
            title = "Stopped. Apps that had already finished updating stay updated; the rest were not changed."
        else:
            title = "Some updates were not installed." if any(step.ok for step in result.steps) else "Nothing was installed."
        if result.restart_recommended:
            names = ", ".join(result.restart_packages[:4]) + (" and more" if len(result.restart_packages) > 4 else "")
            title += f" Restart to finish: {names} {'was' if len(result.restart_packages) == 1 else 'were'} updated since the computer started and take effect only after a restart."
        self.progress_step.set_label(title)
        announce(self, "Installing updates", title)
        self.progress_line.set_label("\n".join(f"{step.label}: {step.message}" for step in result.steps) + ("\nThe full record is under “Show output” below." if result.log_path else ""))
        self.progress_line.set_ellipsize(Pango.EllipsizeMode.NONE); self.progress_line.set_wrap(True)
        child = self.changes.get_first_child()
        while child: following = child.get_next_sibling(); self.changes.remove(child); child = following
        for action, name, version in updated[:10]:
            line = Gtk.Label(label=f"{name}  →  {version}" + ("  (needed by your choice)" if action.startswith("Installing dep") else ""), xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
            line.add_css_class("update-line-version"); self.changes.append(line)
        if len(updated) > 10:
            more = Gtk.Label(label=f"and {len(updated) - 10} more; see the output", xalign=0); more.add_css_class("metric-detail"); self.changes.append(more)
        self.changes.set_visible(bool(updated))
        offline_ready = result.ok and self._last_plan.offline and any(step.label == "Fedora packages" and step.ok for step in result.steps)
        self._offline_ready = offline_ready
        self.restart_button.set_label("Restart and Install" if offline_ready else "Restart Now")
        if offline_ready: self.progress_step.set_label("Prepared. The updates are installed during the next restart; choose Restart and Install when you are ready.")
        self.restart_button.set_visible(result.restart_recommended or offline_ready)
        self.retry_button.set_visible(not result.ok)
        if offline_ready: toast = "Updates are ready. They are installed the next time you restart."
        elif result.ok: toast = title.split(" Restart")[0]
        elif any(step.ok for step in result.steps): toast = "Some updates were not installed. See the details on the page."
        elif any("password dialog" in step.message for step in result.steps): toast = "Installation cancelled. Nothing was changed."
        else: toast = "Nothing was installed. See the details on the page."
        self.toasts.add_toast(Adw.Toast(title=toast, timeout=6))
        self.selected.clear()
        if self._busy: self._recheck_after_install = True  # a check started meanwhile: list again when it ends
        else: self.check(False)  # list what is still available
        self.load_history()
        return GLib.SOURCE_REMOVE

    def _refresh_offline(self) -> None:
        from px_center.maintenance import offline_pending
        self.offline_banner.set_revealed(offline_pending())

    def _ask_cancel_offline(self) -> None:
        from px_center.maintenance import offline_cancel_step
        from px_center.task_panel import confirm
        confirm(self, "Discard the prepared updates?", "They are not installed at the next restart, and the downloaded files are removed, including a downloaded Fedora version upgrade. You can prepare or install them again at any time.",
                "Discard Updates", lambda: self.offline_task.run("Cancelling prepared updates", [offline_cancel_step()], lambda _r: (self._refresh_offline(), self.check(False)), "offline.log"),
                destructive=True)

    def _ask_restart(self, *_args) -> None:
        from px_center.maintenance import offline_reboot_step
        from px_center.task_panel import confirm
        if getattr(self, "_offline_ready", False):
            from px_center.maintenance import power_problem
            from px_center.task_panel import notice
            problem = power_problem()
            if problem: notice(self, "Plug in the computer first", problem); return
            confirm(self, "Restart and install now?", "The computer restarts, installs the updates, then starts normally. Save your work first, keep it plugged in and do not turn it off.",
                    "Restart and Install", lambda: self.offline_task.run("Restarting to install", [offline_reboot_step()], log_name="offline.log"),
                    destructive=True)  # shown in a task panel, so a refused password or an error is visible
            return
        confirm(self, "Restart now?", "Save your work first: open apps are closed and the computer restarts to finish the updates.", "Restart", self._restart, destructive=True)

    # ---- one update's details ----------------------------------------------------------------
    def _show_details(self, item: UpdateItem) -> None:
        dialog = Adw.Dialog(title=item.display_name, content_width=560, content_height=560)
        toolbar = Adw.ToolbarView(); toolbar.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage(); toolbar.set_content(page); dialog.set_child(toolbar)
        facts = Adw.PreferencesGroup(title=item.display_name, description=item.summary or None)
        installed = self._version_value(item.installed_version, installed=True)
        for title, value in (("Package", f"{item.name}{'.' + item.arch if item.arch else ''}"), ("Installed version", display_version(installed)),
                             ("New version", display_version(item.available_version)), ("Download", format_bytes(item.download_size) if item.download_size is not None else "Not reported"),
                             ("Size once installed", format_bytes(item.install_size) if item.install_size else "Not reported"), ("Repository", item.source),
                             ("Kind", item.category or "Package"), ("Restart", "Usually needed after this update" if item.restart else "Not needed")):
            row = Adw.ActionRow(title=esc(title), subtitle=esc(value)); row.set_subtitle_selectable(True); facts.add(row)
        self._advisory_group = Adw.PreferencesGroup(title="Fedora advisory", description="Reading…" if item.advisory else "This update has no advisory: it was published without notes.")
        page.add(self._advisory_group)  # what it fixes comes first
        facts.set_title("Package"); page.add(facts)
        if item.url:
            if web_address(item.url):
                link = Adw.PreferencesGroup(); link.add(Gtk.LinkButton(uri=item.url, label="Project website", halign=Gtk.Align.START)); page.add(link)
        dialog.present(self.get_root())
        if item.advisory:
            from px_center.updates import advisory_details
            group = self._advisory_group
            threading.Thread(target=lambda: GLib.idle_add(self._show_advisory, group, advisory_details(item.advisory)), daemon=True).start()

    @staticmethod
    def _show_advisory(group: Adw.PreferencesGroup, details) -> bool:
        if details is None:
            group.set_description("The advisory could not be read from the update information on this computer."); return GLib.SOURCE_REMOVE
        kind = TYPE_TITLES.get(details.kind, details.kind.title()) + (f" · {details.severity}" if details.severity else "")
        group.set_description(f"{details.advisory} · {kind}" + (f" · published {details.issued:%-d %b %Y}" if details.issued else ""))
        text = Gtk.Label(label=details.description or details.title, xalign=0, wrap=True, selectable=True); text.add_css_class("metric-detail")
        text.set_margin_bottom(6); group.add(text)
        for kind_name, ident, title, url in details.references[:12]:
            label = (ident if kind_name == "cve" else f"Bug {ident}") + (f": {title}" if title and title != ident else "")
            row = Adw.ActionRow(title=label, subtitle="Security issue (CVE)" if kind_name == "cve" else "Bug report"); row.set_title_lines(2)
            if web_address(url): row.add_suffix(Gtk.LinkButton(uri=url, label="Open", valign=Gtk.Align.CENTER))
            group.add(row)
        group.add(Gtk.LinkButton(uri=details.web_page, label="View this update on Fedora's update site", halign=Gtk.Align.START))
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _restart() -> None:
        import subprocess
        subprocess.Popen(["systemctl", "reboot"], start_new_session=True)

    @staticmethod
    def _version_value(value: str, *, installed: bool) -> str:
        if value == "Installed version unavailable":
            return "Not reported by the update source." if installed else value
        if value == "Version unavailable":
            return "Not reported by the update source."
        return value

    @staticmethod
    def _source_summary(source: UpdateSourceResult) -> str:
        if source.state == "updates_available":
            return f"{len(source.updates)} available"
        if source.state == "no_updates":
            return "No cached updates" if "cached metadata" in source.message else "No updates found"
        if source.state == "cancelled":
            return "Cancelled"
        return "Unavailable"
