"""Bounded, read-only Diagnostics & Logs page."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango

from px_center.diagnostics import JournalCollector, JournalEvent, JournalScan, matches_event, group_repeats
from px_center.charts import MeterList
from px_center.dashboard_insights import journal_breakdown, journal_caption
from px_center.text import plural
from px_center.system_report import build_report, save_report, suggested_name
from px_center import problem_report
from px_center.task_panel import confirm
from px_center.error_explain import ATTENTION, HARMLESS, LEVEL_WORDS, explain, summarize
from px_center.design_system import CardRow, LoadingBody, make_page_header, esc, PAGE_SIDE_MARGIN, make_caption, make_insight_card, make_insight_meta, make_page_container, LabeledButton, make_detail_expander


def toggled_event(expanded: JournalEvent | None, event: JournalEvent) -> JournalEvent | None:
    """Keep one inline disclosure open, using object identity for the clicked row."""
    return None if event is expanded else event


def expanded_event_is_visible(expanded: JournalEvent | None, events: list[JournalEvent]) -> bool:
    return any(event is expanded for event in events)


class DiagnosticsView(Gtk.ScrolledWindow):
    def __init__(self) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._collector = JournalCollector(); self._loaded_service = ""; self._active = False; self._busy = False; self._cancel = threading.Event(); self._scan: JournalScan | None = None; self._expanded: JournalEvent | None = None; self._limit = 100
        self._background = False; self.on_result = lambda: None  # set by the window to refresh the Dashboard's Quick look
        clamp = make_page_container(); self.set_child(clamp)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); clamp.set_child(content)
        content.append(make_page_header("Diagnostics & Logs", "Messages that Fedora and your apps wrote to the system log. A message says what happened, not why, and an error here is not always a real problem."))
        report = make_insight_card("System report", make_insight_meta("For someone who is helping you"))
        self.report_note = make_caption("One text file that describes this computer: its parts, the system, storage, updates, failed services and recent error messages. "
                                        "Your user name, the computer's name, network addresses and serial numbers are left out. Nothing is sent; you choose where to save it.")
        report.append(self.report_note)
        self.report_button = LabeledButton("Save System Report…", "document-save-symbolic"); self.report_button.set_halign(Gtk.Align.START)
        self.report_button.connect("clicked", self._make_report)
        self.problem_button = LabeledButton("Save Problem Report…", "camera-photo-symbolic"); self.problem_button.set_halign(Gtk.Align.START)
        self.problem_button.set_tooltip_text("A picture of every page, the system report, the readings the hardware pages use and the app's own errors, in one file")
        self.problem_button.connect("clicked", self._ask_problem_report)
        report_buttons = Gtk.Box(spacing=12); report_buttons.append(self.report_button); report_buttons.append(self.problem_button); report.append(report_buttons)
        self.problem_note = make_caption("Something looks wrong on this computer? Save Problem Report makes one file with a picture of every page as it looks here, "
                                         "so the person helping you sees exactly what you see. Nothing is sent; you choose where to save it. "
                                         "Its pictures can show your name, Wi-Fi network and folder names: share it only with someone you trust, never in a public place such as a public issue.")
        report.append(self.problem_note); content.append(report)
        controls = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=10, row_spacing=10, min_children_per_line=1, max_children_per_line=3, homogeneous=True); content.append(controls)   # three equal filters across the page
        self.severity = Gtk.DropDown.new_from_strings(["All available severities", "Errors and critical", "Warnings", "Informational"]); controls.append(self._filter_group("Severity", self.severity))
        self.time_range = Gtk.DropDown.new_from_strings(["Current boot", "Last 24 hours", "Last 7 days"]); controls.append(self._filter_group("Time range", self.time_range))
        self.source = Gtk.DropDown.new_from_strings(["Both", "System journal", "User journal"]); controls.append(self._filter_group("Log", self.source))
        self.load_button = LabeledButton("Load Recent Events", "view-refresh-symbolic"); self.load_button.add_css_class("suggested-action"); self.load_button.connect("clicked", self.load); self.header_action = self.load_button
        filters = Gtk.Box(spacing=10)
        for dropdown in (self.severity, self.time_range, self.source): dropdown.connect("notify::selected", self._query_changed)
        self.service = Gtk.Entry(placeholder_text="Only from this service (optional), for example bluetooth"); self.service.set_hexpand(True); self.service.connect("activate", self.load); self.service.connect("changed", self._service_typed); filters.append(self.service)
        self.search = Gtk.SearchEntry(placeholder_text="Search the loaded messages"); self.search.set_hexpand(True); self.search.connect("search-changed", lambda *_args: self._render()); filters.append(self.search); content.append(filters)
        self.status = Gtk.Label(label="Choose Load Recent Events to read the newest log messages.", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)
        # What the loaded messages mean, in plain words: the ones that need attention first, repeats counted together.
        self.navigate = lambda _page: None   # set by the window: opens the page that helps with a message
        self.meaning_card = make_insight_card("What these messages mean", make_insight_meta("Known messages, in plain words")); self.meaning_card.set_visible(False); content.append(self.meaning_card)
        self.meaning_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.meaning_list.add_css_class("boxed-list"); self.meaning_card.append(self.meaning_list)
        self.meaning_more = Gtk.Button(halign=Gtk.Align.START); self.meaning_more.add_css_class("flat"); self.meaning_more.connect("clicked", self._toggle_meanings); self.meaning_card.append(self.meaning_more)
        self.meaning_note = make_caption(); self.meaning_card.append(self.meaning_note); self._all_meanings = False
        # Overview of the retrieved sample: counts per severity and the busiest sources, side by side when wide.
        self.summary = CardRow(2, least_width=340, spacing=14)
        self.summary.set_visible(False); content.append(self.summary)
        self.summary_meta = make_insight_meta()
        severity_card = make_insight_card("In this sample", self.summary_meta)
        self.severity_rows = MeterList(); severity_card.append(self.severity_rows)
        self.summary_caption = make_caption(); severity_card.append(self.summary_caption)
        sources_card = make_insight_card("Busiest sources", make_insight_meta("Events written"))
        self.source_rows = MeterList(); sources_card.append(self.source_rows)
        self.source_empty = make_caption(); self.source_empty.set_label("No program wrote a message in this sample, so there is nothing to rank."); sources_card.append(self.source_empty)
        for card in (severity_card, sources_card): card.set_valign(Gtk.Align.FILL); self.summary.append(card)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0); self.rows.add_css_class("row-list"); content.append(self.rows)
        self.more_button = LabeledButton("Load More", "go-down-symbolic"); self.more_button.connect("clicked", self._load_more); self.more_button.set_visible(False); content.append(self.more_button)
        self.loading = LoadingBody(content, self.status, (5, 6), waiting=False)   # grey cards while a first read is under way; nothing is read until asked

    @property
    def last_scan(self) -> JournalScan | None:
        return getattr(self, "_scan", None)

    def set_active(self, active: bool) -> None:
        self._active = active
        if not active and not self._background: self._cancel.set()

    def load_in_background(self) -> None:
        """The check the app runs once when it opens: errors and critical events from this boot."""
        if self._busy or self._scan is not None: return
        self.severity.set_selected(1)  # "Errors and critical", so the count means something
        self._background = True; self.load()

    @staticmethod
    def _choice(dropdown: Gtk.DropDown) -> str:
        return dropdown.get_model().get_string(dropdown.get_selected())

    @staticmethod
    def _filter_group(title: str, control: Gtk.Widget) -> Gtk.Box:
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5); group.add_css_class("filter-group")
        label = Gtk.Label(label=title, xalign=0); label.add_css_class("filter-group-title"); group.append(label); group.append(control)
        return group

    def load(self, *_args: object) -> None:
        if self._busy: return
        self._busy = True; self._cancel = threading.Event(); self.load_button.set_sensitive(False); self.more_button.set_sensitive(False); self.status.set_label("Reading the system log…"); self.loading.start()
        self._expanded = None
        self._loaded_service = self.service.get_text().strip()
        arguments = (self._choice(self.time_range), self._choice(self.severity), self._choice(self.source), self.service.get_text(), self._limit, self._cancel)
        threading.Thread(target=self._worker, args=arguments, daemon=True).start()

    def _query_changed(self, *_args: object) -> None:
        """Severity, time range and source decide what journalctl returns, so a change re-reads the journal."""
        if self._scan is not None and self._active: self.load()

    def _service_typed(self, *_args: object) -> None:
        if self._scan is None: return
        typed = self.service.get_text().strip()
        if typed != self._loaded_service:
            self.status.set_label(f"Press Enter to load events for “{typed}”." if typed else "Press Enter to load events for all units.")

    def _load_more(self, *_args: object) -> None:
        self._limit = min(self._limit + 100, 300); self.load()

    def _worker(self, *arguments: object) -> None:
        scan = self._collector.scan(*arguments)
        GLib.idle_add(self._present, scan, arguments[-1])

    def _present(self, scan: JournalScan, cancelled: threading.Event) -> bool:
        self._busy = False; self.load_button.set_sensitive(True); self.loading.done()
        background = self._background; self._background = False
        if cancelled.is_set() or not (self._active or background):
            return GLib.SOURCE_REMOVE
        self._scan = scan; self._expanded = None
        events = scan.events
        # A source that could not be read says why (no permission, tool missing, bad service name); a working one needs no status word.
        problems = " ".join(f"{source.name}: {source.message}" for source in scan.sources if source.state not in ("ready", "empty", "partial"))
        self.status.set_label(f"Loaded {plural(len(events), 'message')} at {scan.checked_at.strftime('%H:%M')}." + (f" {problems}" if problems else ""))
        self.more_button.set_visible(bool(events) and self._limit < 300); self.more_button.set_sensitive(bool(events) and self._limit < 300)
        self._render(); self.on_result(); return GLib.SOURCE_REMOVE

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

    def _render(self) -> None:
        self._clear(self.rows); self.rows.set_visible(self._scan is not None)  # no empty list frame before the first load
        self.summary.set_visible(self._scan is not None)
        if self._scan is None: return
        sample = self._scan.events
        severity, busiest = journal_breakdown(sample)
        whole = max(1, len(sample))
        marks = {"Errors and critical": "bad", "Warnings": "warn"}   # the kinds of message that are a judgement in themselves
        self.severity_rows.set_rows([(name, count / whole, f"{count}", f"{name}: {count} of {len(sample)} events", marks.get(name) if count else None) for name, count in severity])
        top = busiest[0][1] if busiest else 1
        self.source_rows.set_visible(bool(busiest)); self.source_empty.set_visible(not busiest)
        self.source_rows.set_rows([(name, count / top, f"{count}", f"{name} wrote {count} of {len(sample)} events") for name, count in busiest])
        self.summary_meta.set_label(f"{len(sample)} events · {self._scan.checked_at:%H:%M}")
        caption = journal_caption(sample) + " Errors mean the journal recorded a failure; on their own they do not identify a cause."
        severity_counts = dict(severity)
        if self._scan.severity_filter == "All available severities" and not severity_counts.get("Errors and critical") and len(sample) >= self._limit:
            caption += f" This sample holds only the newest {len(sample)} events, so older errors may not appear: choose Errors and critical to search the whole time range."
        self.summary_caption.set_label(caption)
        # The sample was fetched with these filters; only the message search is applied locally.
        self._show_meanings(sample)
        severity = self._choice(self.severity); service = self._loaded_service; search = self.search.get_text()
        events = [event for event in self._scan.events if matches_event(event, severity, service, search)]
        if not expanded_event_is_visible(self._expanded, events):
            self._expanded = None
        if not events:
            self.rows.append(self._label("No retrieved events match the current filters. This does not mean the system is healthy or that inaccessible logs are empty.", True)); return
        # A message that repeats is listed once, with how often it came: fifty copies of one line buried the others.
        def kind(event: JournalEvent) -> str | None:
            known = explain(event.identifier or event.unit, event.message, event.severity)
            return known.title if known is not None else None
        for event, times, first in group_repeats(events, kind):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); card.add_css_class("diagnostic-event")
            row = Gtk.Grid(column_spacing=12, row_spacing=4, hexpand=True)
            icon = Gtk.Image.new_from_icon_name(self._severity_icon(event)); icon.add_css_class(self._severity_css(event)); icon.set_valign(Gtk.Align.START); row.attach(icon, 0, 0, 1, 1)
            copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
            when = event.timestamp.strftime("%Y-%m-%d %H:%M:%S %Z") if event.timestamp else "Timestamp unavailable"
            repeats = "" if times == 1 else f" · {times} times" + (f", first at {first:%H:%M:%S}" if first is not None and event.timestamp is not None and first.date() == event.timestamp.date() else f", first on {first:%Y-%m-%d}" if first is not None else "")
            title = self._label(f"{event.severity_label} · {when}{repeats}"); title.add_css_class("diagnostic-event-title"); copy.append(title)
            origin = " · ".join(part for part in (event.source, event.unit, event.identifier, f"PID {event.process_id}" if event.process_id else None) if part)
            copy.append(self._label(origin or "Source details unavailable", True))
            preview = self._label(event.message.replace("\n", " ")[:500], True); preview.set_ellipsize(Pango.EllipsizeMode.END); preview.set_lines(2); copy.append(preview)
            known = explain(event.identifier or event.unit, event.message, event.severity)
            if known is not None:   # the same message in plain words, with whether it matters
                meaning = self._label(f"{LEVEL_WORDS[known.level]}: {known.title}."); meaning.add_css_class("health-attention" if known.level == ATTENTION else "health-good" if known.level == HARMLESS else "summary-detail"); copy.append(meaning)
            row.attach(copy, 1, 0, 1, 1)
            expanded = event is self._expanded
            button = Gtk.Button(icon_name="pan-down-symbolic" if expanded else "pan-end-symbolic"); button.set_valign(Gtk.Align.START); button.set_halign(Gtk.Align.END); button.set_focusable(True)
            self._set_disclosure_accessibility(button, expanded)
            button.connect("clicked", lambda _button, item=event: self._toggle_details(item)); row.attach(button, 2, 0, 1, 1)
            card.append(row)
            if expanded:
                card.append(self._event_details(event))
            self.rows.append(card)

    @staticmethod
    def _severity_icon(event: JournalEvent) -> str:
        if event.severity is not None and event.severity <= 3: return "dialog-error-symbolic"
        if event.severity == 4: return "dialog-warning-symbolic"
        return "dialog-information-symbolic"

    @staticmethod
    def _severity_css(event: JournalEvent) -> str:
        if event.severity is not None and event.severity <= 3: return "diagnostic-severity-error"
        if event.severity == 4: return "diagnostic-severity-warning"
        return "diagnostic-severity-neutral"

    @staticmethod
    def _set_disclosure_accessibility(button: Gtk.Button, expanded: bool) -> None:
        label = "Collapse event details" if expanded else "Show event details"
        button.set_tooltip_text(label)
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        button.update_state([Gtk.AccessibleState.EXPANDED], [int(expanded)])  # GTK reads this state as an int

    def _toggle_details(self, event: JournalEvent) -> None:
        self._expanded = toggled_event(self._expanded, event)
        self._render()

    def _event_details(self, event: JournalEvent) -> Gtk.Box:
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6); details.add_css_class("diagnostic-event-details")
        title = self._label("Event details"); title.add_css_class("summary-title"); details.append(title)
        timestamp = event.timestamp.isoformat(sep=" ") if event.timestamp else "Unavailable"
        for line in (f"Timestamp: {timestamp}", f"Severity: {event.severity_label}" + (f" ({event.severity})" if event.severity is not None else ""), f"Source: {event.source}", f"Unit: {event.unit or 'Unavailable'}", f"Identifier: {event.identifier or 'Unavailable'}", f"Process ID: {event.process_id or 'Unavailable'}"):
            details.append(self._label(line, True))
        known = explain(event.identifier or event.unit, event.message, event.severity)
        if known is not None:
            details.append(self._label(f"What it means: {known.meaning}"))
            if known.action: details.append(self._label(f"What to do: {known.action}"))
        else:
            details.append(self._label("There is no plain explanation for this message here, so it is shown as it was written.", True))
        message = self._label("Original message: " + event.message); message.set_selectable(True); details.append(message)
        if event.metadata:
            metadata = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            for key, value in event.metadata: metadata.append(self._label(f"{key}: {value}", True))
            details.append(make_detail_expander("Additional event metadata", metadata))
        return details

    # ---- what the messages mean ----------------------------------------------------------
    PAGE_NAMES = {"disk_health": "Disk Health", "storage": "Storage & Cleanup", "maintenance": "Maintenance", "performance": "Performance", "sensors": "Sensors",
                  "updates": "System Updates", "network": "Network", "startup_apps": "Startup Applications", "services": "System Services"}
    MEANINGS_SHOWN = 6

    def _toggle_meanings(self, *_args: object) -> None:
        self._all_meanings = not self._all_meanings
        if self._scan is not None: self._show_meanings(self._scan.events)

    def _show_meanings(self, sample) -> None:
        groups, unexplained = summarize(sample)
        child = self.meaning_list.get_first_child()
        while child: following = child.get_next_sibling(); self.meaning_list.remove(child); child = following
        self.meaning_card.set_visible(bool(groups))
        if not groups: return
        shown = groups if self._all_meanings else groups[:self.MEANINGS_SHOWN]
        for group in shown:
            known = group.explanation
            times = f" · {group.count} times" if group.count > 1 else ""
            # The verdict opens the explanation ("Harmless. The sound driver…") instead of sitting beside it, where it and the button squeezed the text into a narrow column.
            row = Adw.ActionRow(title=esc(known.title + times), subtitle=esc(f"{LEVEL_WORDS[known.level]}. {known.meaning}" + (f" What to do: {known.action}" if known.action else ""))); row.set_subtitle_lines(6)
            icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic" if known.level == ATTENTION else "object-select-symbolic" if known.level == HARMLESS else "dialog-information-symbolic")
            icon.add_css_class("health-attention" if known.level == ATTENTION else "health-good" if known.level == HARMLESS else "health-unknown"); icon.set_valign(Gtk.Align.START); icon.set_margin_top(12); row.add_prefix(icon)
            if known.page in self.PAGE_NAMES:
                button = Gtk.Button(label=f"Open {self.PAGE_NAMES[known.page]}", valign=Gtk.Align.CENTER); button.connect("clicked", lambda _button, page=known.page: self.navigate(page)); row.add_suffix(button)
            self.meaning_list.append(row)
        self.meaning_more.set_visible(len(groups) > self.MEANINGS_SHOWN)
        self.meaning_more.set_label("Show Fewer" if self._all_meanings else f"Show All {len(groups)} Kinds")
        explained = sum(group.count for group in groups); attention = sum(1 for group in groups if group.explanation.level == ATTENTION)
        headline = f"{attention} kind{'s' if attention != 1 else ''} of message need{'s' if attention == 1 else ''} attention; the rest are harmless or usually harmless." if attention else "None of the known messages needs attention."
        parts = [headline, f"{explained} of the {len(list(sample))} loaded messages are explained here."]
        if unexplained: parts.append(f"The other {unexplained} are shown below as they were written: no guess is made about them.")
        self.meaning_note.set_label(" ".join(parts + ["Only warnings and errors are explained."]))

    # ---- problem report -----------------------------------------------------------------
    def _ask_problem_report(self, *_args: object) -> None:
        confirm(self, "Make a problem report?",
                "The app opens each of its pages in turn and takes a picture of it; this takes about a minute, and you will see the pages go by. "
                "The pictures show what the pages show, which can include your name and user name, the name of your Wi-Fi network and the names of your folders, drives and apps. "
                "Only the text parts leave out your user name, the computer's name, addresses and serial numbers. Nothing is sent: you get one file to save.",
                "Make the Report", self._make_problem_report)

    def _make_problem_report(self) -> None:
        window = self.get_root(); self.problem_button.set_sensitive(False)
        waiting = Adw.Dialog(title="Making the problem report", content_width=380, can_close=False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); box.set_margin_top(22); box.set_margin_bottom(22); box.set_margin_start(22); box.set_margin_end(22)
        heading = Gtk.Label(label="Taking a picture of each page…", xalign=0, wrap=True); heading.add_css_class("summary-title"); box.append(heading)
        bar = Gtk.ProgressBar(); box.append(bar)
        line = Gtk.Label(label="", xalign=0, ellipsize=Pango.EllipsizeMode.END); line.add_css_class("metric-detail"); box.append(line)
        stop = Gtk.Button(label="Stop", halign=Gtk.Align.END); box.append(stop)
        waiting.set_child(box); waiting.present(window)
        gathered: dict[str, object] = {}
        def close() -> None:
            waiting.set_can_close(True); waiting.close(); self.problem_button.set_sensitive(True)
        def progress(done: int, total: int, title: str) -> None:
            bar.set_fraction((done - 1) / total); line.set_label(f"{title} · page {done} of {total}")
        def text_ready(text: str) -> bool:
            gathered["report"] = text; finish(); return GLib.SOURCE_REMOVE
        def pages_ready(pictures, timings) -> None:
            gathered["pictures"] = pictures; gathered["timings"] = timings; bar.set_fraction(1.0); line.set_label("Putting the file together…"); finish()
        def finish() -> None:
            if "report" not in gathered or "pictures" not in gathered: return   # the pictures and the text are gathered side by side; wait for both
            facts = problem_report.window_facts(window)
            about = problem_report.about_text(facts, gathered["timings"]); close()
            self._save_problem_report(about, gathered["report"], gathered["pictures"])
        walker = problem_report.PageWalker(window, progress, pages_ready)
        def stopped(*_a) -> None:
            walker.cancel(); close(); self.problem_note.set_label("Stopped. No report was made.")
        stop.connect("clicked", stopped)
        def work():
            try: text = build_report()
            except Exception as failure:   # the pictures are still worth having without the text
                text = f"The system report could not be made ({type(failure).__name__})."
            GLib.idle_add(text_ready, text)
        threading.Thread(target=work, daemon=True).start()
        walker.start()

    def _save_problem_report(self, about: str, report: str, pictures) -> None:
        dialog = Gtk.FileDialog(title="Save Problem Report", initial_name=problem_report.suggested_name())
        documents = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOCUMENTS)
        if documents: dialog.set_initial_folder(Gio.File.new_for_path(documents))
        def chosen(source, result):
            try: target = source.save_finish(result)
            except GLib.Error:
                self.problem_note.set_label("The report was not saved: no place was chosen."); return
            try:
                from pathlib import Path
                problem_report.write_bundle(Path(target.get_path()), about, report, problem_report.read_error_log(), pictures)
                self.problem_note.set_label(f"Saved to {target.get_path()}: {plural(len(pictures), 'picture')} and the report. Look through it before you send it, and never post it publicly.")
            except (OSError, TypeError) as failure:
                self.problem_note.set_label(f"The report could not be saved there: {failure}. Choose another folder.")
        dialog.save(self.get_root(), None, chosen)

    # ---- system report ------------------------------------------------------------------
    def _make_report(self, *_args: object) -> None:
        """Gather the report in the background (it reads drives, services and the log), then ask where to save it."""
        self.report_button.set_sensitive(False); self.report_button.set_label("Gathering…")
        def work():
            try: text, error = build_report(), None
            except Exception as failure:   # the button must come back whatever happens
                text, error = None, str(failure)
            GLib.idle_add(self._report_ready, text, error)
        threading.Thread(target=work, daemon=True).start()

    def _report_ready(self, text: str | None, error: str | None) -> bool:
        self.report_button.set_sensitive(True); self.report_button.set_label("Save System Report…")
        if text is None:
            self.report_note.set_label(f"The report could not be made: {error}. Nothing was saved."); return GLib.SOURCE_REMOVE
        dialog = Gtk.FileDialog(title="Save System Report", initial_name=suggested_name())
        documents = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOCUMENTS)
        if documents: dialog.set_initial_folder(Gio.File.new_for_path(documents))
        def chosen(source, result):
            try: target = source.save_finish(result)
            except GLib.Error: return   # the dialog was closed: nothing to save
            try:
                from pathlib import Path
                save_report(text, Path(target.get_path())); self.report_note.set_label(f"Saved to {target.get_path()}. Read it before you send it: it is plain text.")
            except (OSError, TypeError) as failure:
                self.report_note.set_label(f"The report could not be saved there: {failure}. Choose another folder.")
        dialog.save(self.get_root(), None, chosen)
        return GLib.SOURCE_REMOVE
