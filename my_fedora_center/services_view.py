"""Read-only System Services page."""
from __future__ import annotations

import threading
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from my_fedora_center.text import plural
from my_fedora_center.service_control import ACTIONS, action_step, available_actions, protected_reason, short_name, startup_text
from my_fedora_center.task_panel import TaskPanel, confirm
from my_fedora_center.services import Service, ServiceCheck, ServiceCollector, ServiceDetails, service_state_category, service_state_counts, state_explanation
from my_fedora_center.charts import LegendList, SegmentedBar, legend_swatch, state_stripe
from my_fedora_center.design_system import LoadingBody, make_page_header, make_caption, make_insight_card, make_insight_meta, PAGE_SIDE_MARGIN, make_page_container, make_row_icon_button, LabeledButton, make_control_flow, make_detail_expander


# One colour per state, shared by the summary bar, its legend and every service row.
STATE_ROLES = {"running": "good", "completed": "muted1", "inactive": None, "failed": "bad", "other": "warn"}   # failed is the one that needs attention
SERVICE_FILTERS = (("All", None), ("Running now", "running"), ("Completed (exited)", "completed"), ("Inactive", "inactive"), ("Failed", "failed"), ("Other states", "other"))


ROWS_SHOWN = 40   # services listed per group before "Show the Other…"; searching or filtering narrows the list instead


class ServicesView(Gtk.ScrolledWindow):
    def __init__(self) -> None:
        super().__init__(vexpand=True)
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._collector = ServiceCollector(); self._all_rows = False; self._busy = False; self._cancel = threading.Event(); self._sources = ()
        clamp = make_page_container(); self.set_child(clamp)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); clamp.set_child(content)
        content.append(make_page_header("System Services", "Services are background programs that run without a window. Choose one to see what it is doing, start or stop it, or decide whether it starts with the computer. Services the computer needs are protected and cannot be changed here."))
        controls = make_control_flow(max_children=3)
        # Same categories as the summary cards, so every counted service can be reached by a filter.
        self.filter = Gtk.DropDown.new_from_strings([label for label, _category in SERVICE_FILTERS]); self.filter.connect("notify::selected", lambda *_args: self._render()); controls.append(self.filter)
        self.search = Gtk.SearchEntry(placeholder_text="Search services"); self.search.set_hexpand(True); self.search.connect("search-changed", lambda *_args: self._render()); controls.append(self.search)
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.connect("clicked", self.refresh); self.header_action = self.refresh_button; content.append(controls)
        self.status = Gtk.Label(label="Reading the services…", xalign=0, wrap=True); self.status.add_css_class("page-status"); content.append(self.status)
        self.task = TaskPanel(); content.append(self.task)   # starting, stopping and the rest report here, like every other change
        self.open_logs = lambda _service: None               # set by the window: opens Diagnostics & Logs filtered to one service
        # One whole split by state: a segmented bar with every count beside it (same categories as the filter).
        self.summary = make_insight_card("Service states", make_insight_meta("Each service counted once")); self.summary.set_visible(False); content.append(self.summary)
        self.state_bar = SegmentedBar(); self.summary.append(self.state_bar)
        self.state_legend = LegendList(); self.summary.append(self.state_legend)
        self.state_caption = make_caption(); self.summary.append(self.state_caption)
        self.summary_note = Gtk.Label(label="", xalign=0, wrap=True); self.summary_note.add_css_class("service-summary-note"); self.summary_note.set_visible(False); content.append(self.summary_note)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12); content.append(self.rows)
        self.details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6); self.details.add_css_class("performance-summary"); self.details.set_visible(False); content.append(self.details)
        self.loading = LoadingBody(content, self.status, (4, 6))   # grey cards hold the page's place until its first figures arrive

    def set_active(self, active: bool) -> None:
        if active and not self._sources:
            self.refresh()
        elif not active:
            self._cancel.set()

    def refresh(self, *_args: object) -> None:
        if self._busy:
            return
        self._busy = True; self._cancel = threading.Event(); self.refresh_button.set_sensitive(False); self.status.set_label("Reading the services…")
        threading.Thread(target=self._check, daemon=True).start()

    def _check(self) -> None:
        try: check = self._collector.check(self._cancel)
        except Exception:
            def failed() -> bool:
                self._busy = False; self.loading.done(); self.refresh_button.set_sensitive(True)
                self.status.set_label("The services could not be read. Choose Refresh to try again."); return GLib.SOURCE_REMOVE
            GLib.idle_add(failed); return
        GLib.idle_add(self._show, check)

    def _show(self, check: ServiceCheck) -> bool:
        self._busy = False; self.loading.done(); self.refresh_button.set_sensitive(True); self._sources = check.sources
        self.status.set_label(f"Updated at {check.checked_at.strftime('%H:%M')}.")
        self._render_summary()
        self._render()
        return GLib.SOURCE_REMOVE

    def _matching(self, service: Service) -> bool:
        query = self.search.get_text().casefold()
        if query and query not in service.name.casefold() and query not in service.description.casefold():
            return False
        category = SERVICE_FILTERS[self.filter.get_selected()][1]
        return category is None or service_state_category(service) == category

    def _render(self) -> None:
        child = self.rows.get_first_child()
        while child:
            following = child.get_next_sibling(); self.rows.remove(child); child = following
        for source in self._sources:
            section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0); section.add_css_class("service-section")
            heading = Gtk.Label(label=source.manager, xalign=0); heading.add_css_class("service-section-heading"); section.append(heading)
            if source.state != "ready":
                message = Gtk.Label(label=source.message, xalign=0, wrap=True); message.add_css_class("summary-detail"); section.append(message)
            else:
                matches = [service for service in source.services if self._matching(service)]
                if not matches:
                    empty = Gtk.Label(label="No services match the current filter.", xalign=0); empty.add_css_class("summary-detail"); section.append(empty)
                # A few hundred rows in one page made it very long and slow to draw; the first ones are shown and the rest are one press away.
                hidden = 0 if self._all_rows or len(matches) <= ROWS_SHOWN else len(matches) - ROWS_SHOWN
                for service in (matches[:ROWS_SHOWN] if hidden else matches):
                    row = Gtk.Box(spacing=12); row.add_css_class("service-row")
                    role = STATE_ROLES[service_state_category(service)]
                    row.append(state_stripe(role))
                    icon = Gtk.Image.new_from_icon_name(self._state_icon(service)); icon.add_css_class("service-state-icon"); row.append(icon)
                    copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
                    name = Gtk.Label(label=service.name, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END); name.add_css_class("service-row-name"); copy.append(name)
                    description = Gtk.Label(label=service.description, xalign=0, ellipsize=Pango.EllipsizeMode.END); description.add_css_class("summary-detail"); copy.append(description); row.append(copy)
                    state_box = Gtk.Box(spacing=7, valign=Gtk.Align.CENTER); state_box.append(legend_swatch(role))
                    state = Gtk.Label(label=self._state_label(service), xalign=1, ellipsize=Pango.EllipsizeMode.END); state.add_css_class("service-state"); state_box.append(state); row.append(state_box)
                    button = make_row_icon_button("Details", "go-next-symbolic"); button.connect("clicked", lambda _button, item=service: self._show_details(item)); row.append(button)
                    section.append(row)
                if hidden:
                    more = Gtk.Button(label=f"Show the Other {hidden} Services", halign=Gtk.Align.START); more.add_css_class("flat"); more.set_margin_top(8); more.set_margin_bottom(10); more.set_margin_start(14)
                    more.connect("clicked", lambda *_a: (setattr(self, "_all_rows", True), self._render())); section.append(more)
            self.rows.append(section)

    def _render_summary(self) -> None:
        services = [service for source in self._sources if source.state == "ready" for service in source.services]
        self.summary.set_visible(bool(services))
        self.summary_note.set_visible(False)   # its sentence now closes the card's own caption
        if not services:
            self.summary_note.set_label("")
            return
        counts = service_state_counts(services); total = len(services)
        parts = [(label, counts[category], STATE_ROLES[category]) for label, category in SERVICE_FILTERS if category]
        self.state_bar.set_parts([part for part in parts if part[1]], total, lambda value: plural(value, "service"))
        self.state_legend.set_parts([(name, role, f"{value} · {value * 100 / total:.0f}%") for name, value, role in parts])
        failed = counts["failed"]
        self.state_caption.set_label(f"{plural(total, 'service')}: {counts['running']} running now, {counts['completed']} finished their job, {counts['inactive']} not started. "
                                     + ("None reported a failure." if not failed else f"{failed} reported a failure — choose Failed in the filter to see {'it' if failed == 1 else 'them'}."))
        self.state_caption.set_label(self.state_caption.get_label() + " Other states are in-between states such as starting, stopping or reloading; they are not assumed to be completed or inactive.")

    @staticmethod
    def _state_label(service: Service) -> str:
        category = service_state_category(service)
        if category == "failed":
            return "Failed"
        if category == "running":
            return "Running now"
        if category == "completed":
            return "Completed (exited)"
        if category == "inactive":
            return "Inactive"
        return f"Other: {service.active_state} · {service.sub_state}"

    @staticmethod
    def _state_icon(service: Service) -> str:
        category = service_state_category(service)
        if category == "failed":
            return "dialog-error-symbolic"
        if category == "running":
            return "media-playback-start-symbolic"
        if category == "completed":
            return "object-select-symbolic"
        if category == "inactive":
            return "media-playback-stop-symbolic"
        return "dialog-question-symbolic"


    def _show_details(self, service: Service) -> None:
        if self._busy:
            return
        self._busy = True; self.refresh_button.set_sensitive(False); self.details.set_visible(True)
        self._clear_details(); self.details.append(Gtk.Label(label="Loading service details…", xalign=0))
        threading.Thread(target=self._detail_worker, args=(service,), daemon=True).start()

    def _detail_worker(self, service: Service) -> None:
        GLib.idle_add(self._present_details, self._collector.details(service, self._cancel))

    def _clear_details(self) -> None:
        child = self.details.get_first_child()
        while child:
            following = child.get_next_sibling(); self.details.remove(child); child = following

    def _present_details(self, detail: ServiceDetails) -> bool:
        """One service in a dialog: what it is doing, whether it starts with the computer, and what can be done with it."""
        self._busy = False; self.loading.done(); self.refresh_button.set_sensitive(True); self._clear_details(); self.details.set_visible(False)
        service = detail.service; properties = dict(detail.properties); unit_state = properties.get("UnitFileState") or None
        dialog = Adw.Dialog(title=short_name(service), content_width=520)
        toolbar = Adw.ToolbarView(); toolbar.add_top_bar(Adw.HeaderBar())
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10); body.set_margin_top(4); body.set_margin_bottom(18); body.set_margin_start(18); body.set_margin_end(18)
        if service.description:
            about = Gtk.Label(label=service.description, xalign=0, wrap=True); about.add_css_class("summary-title"); body.append(about)
        primary = Gtk.Label(label=self._state_label(service), xalign=0); primary.add_css_class("metric-summary-value"); body.append(primary)
        for text in (detail.message, startup_text(unit_state) if detail.state == "ready" else ""):
            if text and text.rstrip(".") != self._state_label(service):   # "Running now." under "Running now" says nothing new
                line = Gtk.Label(label=text, xalign=0, wrap=True); line.add_css_class("summary-detail"); body.append(line)
        reason = protected_reason(service)
        actions = available_actions(service, unit_state) if detail.state == "ready" else []
        if reason:
            note = Gtk.Label(label=reason, xalign=0, wrap=True); note.add_css_class("status-strip"); body.append(note)
        elif actions:
            buttons = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=8, row_spacing=8, max_children_per_line=3); buttons.set_margin_top(4)
            for action in actions:
                button = Gtk.Button(label=ACTIONS[action][0] + ("…" if ACTIONS[action][5] else ""))
                if action == "stop": button.add_css_class("destructive-action")
                elif action == "start": button.add_css_class("suggested-action")
                button.connect("clicked", lambda _button, action=action: (dialog.close(), self._ask_action(service, action))); buttons.append(button)
            body.append(buttons)
            password = Gtk.Label(label="You will be asked for your password." if service.manager != "User services" else "This is one of your own services, so no password is needed.", xalign=0, wrap=True)
            password.add_css_class("metric-detail"); body.append(password)
        logs = Gtk.Button(label="Open Its Log Messages", halign=Gtk.Align.START); logs.add_css_class("flat")
        logs.connect("clicked", lambda *_a: (dialog.close(), self.open_logs(short_name(service)))); body.append(logs)
        raw = [(key, value) for key, value in detail.properties if key in ("Description", "LoadState", "ActiveState", "SubState", "UnitFileState")]
        if raw:
            technical = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            for key, value in raw:
                item = Gtk.Label(label=f"{key}: {value}", xalign=0, wrap=True, selectable=True); item.add_css_class("summary-detail"); technical.append(item)
            body.append(make_detail_expander("Technical details", technical))
        toolbar.set_content(body); dialog.set_child(toolbar); dialog.present(self.get_root())
        return GLib.SOURCE_REMOVE

    def _ask_action(self, service: Service, action: str) -> None:
        """Run one action on a service: the ones that interrupt something ask first; every one reports in the task card."""
        label, question, meaning, _running, _done, asks = ACTIONS[action]; name = short_name(service)
        def run() -> None:
            try: step = action_step(service, action)
            except ValueError as error:
                self.status.set_label(f"{name} was not changed: {error}"); return
            self.task.run(step.label, [step], lambda _result: self.refresh(), "services.log")
        if asks:
            confirm(self, question.format(name=name), meaning + ("" if service.manager == "User services" else " You will be asked for your password."), label.split(" with")[0] if action != "disable" else "Turn Off",
                    run, destructive=action == "stop")
        else: run()
