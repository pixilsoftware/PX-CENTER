"""Shared controls for an app or process: stop, force stop, pause/resume, restart, priority and limits.

Used by both the side panel and the full app page so the actions and safety rules are identical.
Every action that can lose work asks first; limits are runtime-only and removable.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
import threading
import time
from typing import Callable

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango

from my_fedora_center.app_control import ActionResult, ControlTarget, Controller
from my_fedora_center.app_processes import HZ, ProcessReading

MEMORY_LIMITS = (("No memory limit", None), ("512 MiB", 512 * 1024 ** 2), ("1 GiB", 1024 ** 3), ("2 GiB", 2 * 1024 ** 3), ("4 GiB", 4 * 1024 ** 3), ("8 GiB", 8 * 1024 ** 3))
RESTART_WAIT_SECONDS = 8


def is_running(pid: int, proc: Path = Path("/proc")) -> bool:
    """Exists and is not a zombie (a stopped process stays listed until its parent reaps it)."""
    try:
        stat = (proc / str(pid) / "stat").read_text()
    except OSError:
        return False
    return stat[stat.rfind(")") + 2:].split()[0] != "Z"


def process_details(reading: ProcessReading, proc: Path = Path("/proc")) -> list[tuple[str, str]]:
    base = proc / str(reading.pid)
    try: command = (base / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip() or "Not readable"
    except OSError: command = "Not readable"
    try: executable = os.readlink(base / "exe")
    except OSError: executable = "Not readable"
    started = "Unknown"
    try:
        boot = next(int(line.split()[1]) for line in (proc / "stat").read_text().splitlines() if line.startswith("btime"))
        started_at = datetime.fromtimestamp(boot + reading.start_ticks / HZ)
        age = datetime.now() - started_at
        started = f"{started_at:%a %H:%M} ({_age(age)} ago)"
    except (OSError, StopIteration, ValueError):
        pass
    state = {"R": "Running", "S": "Sleeping (waiting for work)", "D": "Waiting for disk", "T": "Paused", "t": "Paused by a debugger", "Z": "Exited"}.get(reading.state, reading.state or "Unknown")
    return [("Process ID", str(reading.pid)), ("State", state), ("Threads", str(reading.threads)), ("Started", started),
            ("Command", command), ("Executable", executable), ("Control group", reading.cgroup.rsplit("/", 1)[-1] or "—")]


def _age(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60: return f"{minutes} min"
    hours = minutes // 60
    return f"{hours} h {minutes % 60} min" if hours < 48 else f"{hours // 24} days"


class ControlsBox(Gtk.Box):
    """Buttons and limits for one ControlTarget. ``notify`` shows a result; ``changed`` asks the owner to resample."""

    def __init__(self, controller: Controller, notify: Callable[[str], None], changed: Callable[[], None]) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.controller = controller; self.notify = notify; self.changed = changed
        self.target: ControlTarget | None = None; self.app_info: Gio.AppInfo | None = None; self.paused = False
        self.blocked = Gtk.Box(spacing=8); self.blocked.add_css_class("control-blocked")
        self.blocked.append(Gtk.Image.new_from_icon_name("changes-prevent-symbolic"))
        self.blocked_label = Gtk.Label(xalign=0, wrap=True, hexpand=True); self.blocked.append(self.blocked_label); self.append(self.blocked)

        actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=8, row_spacing=8, min_children_per_line=2, max_children_per_line=4, homogeneous=True)
        self.stop_button = self._button("Stop", "media-playback-stop-symbolic", self._ask_stop, actions)
        self.force_button = self._button("Force Stop", "process-stop-symbolic", self._ask_force, actions); self.force_button.add_css_class("destructive-action")
        self.pause_button = self._button("Pause", "media-playback-pause-symbolic", self._toggle_pause, actions)
        self.restart_button = self._button("Restart", "view-refresh-symbolic", self._ask_restart, actions)
        self.append(actions)
        self.priority_button = Gtk.Button(label="Lower priority…"); self.priority_button.add_css_class("flat"); self.priority_button.set_halign(Gtk.Align.START)
        self.priority_button.connect("clicked", self._ask_priority); self.append(self.priority_button)

        self.limits = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); self.limits.add_css_class("control-limits"); self.append(self.limits)
        heading = Gtk.Label(label="Limits", xalign=0); heading.add_css_class("insight-title"); self.limits.append(heading)
        cpu_row = Gtk.Box(spacing=8)
        cpu_label = Gtk.Label(label="CPU", xalign=0, width_chars=7); cpu_row.append(cpu_label)
        self.cpu_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 5, 100, 5); self.cpu_scale.set_value(50); self.cpu_scale.set_hexpand(True)
        self.cpu_scale.set_format_value_func(lambda _scale, value: f"{value:.0f}%"); self.cpu_scale.set_draw_value(True)
        self.cpu_scale.update_property([Gtk.AccessibleProperty.LABEL], ["CPU limit, share of the whole processor"]); cpu_row.append(self.cpu_scale)
        self.cpu_apply = Gtk.Button(label="Apply", valign=Gtk.Align.CENTER); self.cpu_apply.connect("clicked", lambda *_args: self._run(lambda target: self.controller.limit_cpu(target, int(self.cpu_scale.get_value())))); cpu_row.append(self.cpu_apply)
        self.cpu_clear = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER); self.cpu_clear.add_css_class("flat"); self.cpu_clear.connect("clicked", lambda *_args: self._run(lambda target: self.controller.limit_cpu(target, None))); cpu_row.append(self.cpu_clear)
        self.limits.append(cpu_row)
        memory_row = Gtk.Box(spacing=8)
        memory_label = Gtk.Label(label="Memory", xalign=0, width_chars=7); memory_row.append(memory_label)
        self.memory_choice = Gtk.DropDown.new_from_strings([label for label, _value in MEMORY_LIMITS]); self.memory_choice.set_hexpand(True)
        self.memory_choice.update_property([Gtk.AccessibleProperty.LABEL], ["Memory limit"]); memory_row.append(self.memory_choice)
        self.memory_apply = Gtk.Button(label="Apply"); self.memory_apply.connect("clicked", lambda *_args: self._run(lambda target: self.controller.limit_memory(target, MEMORY_LIMITS[self.memory_choice.get_selected()][1]))); memory_row.append(self.memory_apply)
        self.limits.append(memory_row)
        self.current = Gtk.Label(xalign=0, wrap=True); self.current.add_css_class("insight-meta"); self.limits.append(self.current)
        self.limit_note = Gtk.Label(xalign=0, wrap=True); self.limit_note.add_css_class("insight-caption"); self.limits.append(self.limit_note)

    @staticmethod
    def _button(label: str, icon: str, handler, parent: Gtk.FlowBox) -> Gtk.Button:
        button = Gtk.Button(child=Adw.ButtonContent(label=label, icon_name=icon)); button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        button.connect("clicked", handler); parent.append(button); return button

    # ---- target -------------------------------------------------------------
    def set_target(self, target: ControlTarget | None, paused: bool = False, app_info: Gio.AppInfo | None = None) -> None:
        changed_target = self.target is None or target is None or (self.target.title, self.target.pids) != (target.title, target.pids)
        self.target = target; self.paused = paused; self.app_info = app_info
        allowed = target is not None and target.blocked is None and bool(target.pids)
        self.blocked.set_visible(target is not None and not allowed)
        reason = target.blocked if target and target.blocked else "Nothing here can be controlled"
        self.blocked_label.set_label(f"{reason}. Controls are turned off so it cannot be stopped by accident.")
        for button in (self.stop_button, self.force_button, self.pause_button, self.priority_button): button.set_sensitive(allowed)
        self.pause_button.get_child().set_label("Resume" if paused else "Pause"); self.pause_button.get_child().set_icon_name("media-playback-start-symbolic" if paused else "media-playback-pause-symbolic")
        self.restart_button.set_visible(target is not None and target.kind == "app"); self.restart_button.set_sensitive(allowed and app_info is not None)
        self.limits.set_visible(target is not None and target.kind == "app" and allowed)
        has_scope = bool(target and target.scopes)
        for widget in (self.cpu_scale, self.cpu_apply, self.cpu_clear, self.memory_choice, self.memory_apply): widget.set_sensitive(allowed and has_scope)
        self.limit_note.set_label(target.limit_note if target else "")
        if changed_target and allowed and has_scope: self._load_limits()
        elif not has_scope: self.current.set_label("")

    def _load_limits(self) -> None:
        target = self.target
        def work():
            cpu, memory = self.controller.current_limits(target)
            GLib.idle_add(self._show_limits, target, cpu, memory)
        threading.Thread(target=work, daemon=True).start()

    def _show_limits(self, target: ControlTarget, cpu: int | None, memory: int | None) -> bool:
        if target is not self.target: return GLib.SOURCE_REMOVE
        parts = [f"CPU limited to {cpu}% of the processor" if cpu is not None else "No CPU limit",
                 f"memory held near {memory / 1024 ** 3:.1f} GiB" if memory is not None else "no memory limit"]
        self.current.set_label("Now: " + ", ".join(parts) + ".")
        if cpu is not None: self.cpu_scale.set_value(cpu)
        self.memory_choice.set_selected(next((index for index, (_label, value) in enumerate(MEMORY_LIMITS) if value == memory), 0))
        return GLib.SOURCE_REMOVE

    # ---- actions -------------------------------------------------------------
    def _run(self, action: Callable[[ControlTarget], ActionResult], after: Callable[[ActionResult], None] | None = None) -> None:
        target = self.target
        if target is None: return
        def work():
            result = action(target)
            GLib.idle_add(self._finish, result, after)
        threading.Thread(target=work, daemon=True).start()

    def _finish(self, result: ActionResult, after) -> bool:
        self.notify(result.message)
        if after: after(result)
        self.changed()
        if self.target is not None and self.target.scopes: self._load_limits()
        return GLib.SOURCE_REMOVE

    def confirm(self, heading: str, body: str, action_label: str, on_confirm: Callable[[], None], destructive: bool = True) -> Adw.AlertDialog:
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("cancel", "Cancel"); dialog.add_response("confirm", action_label)
        dialog.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel"); dialog.set_close_response("cancel")
        dialog.connect("response", lambda _dialog, response: on_confirm() if response == "confirm" else None)
        dialog.present(self.get_root() if isinstance(self.get_root(), Gtk.Widget) else None)
        return dialog

    def _ask_stop(self, *_args) -> None:
        target = self.target
        self.confirm(f"Stop {target.title}?", "The app is told to close now. Most apps close at once without asking, so save your work in it first.",
                     "Stop", lambda: self._run(self.controller.stop))

    def _ask_force(self, *_args) -> None:
        target = self.target
        self.confirm(f"Force stop {target.title}?", "It closes immediately. Anything not saved is lost. Use this only when Stop does not work.",
                     "Force Stop", lambda: self._run(self.controller.force_stop))

    def _toggle_pause(self, *_args) -> None:
        if self.paused: self._run(self.controller.resume); return
        target = self.target
        self.confirm(f"Pause {target.title}?", "It stops responding until you choose Resume. If you close My Fedora Center first, it stays paused; "
                     "reopen this page to resume it.", "Pause", lambda: self._run(self.controller.pause), destructive=False)

    def _ask_priority(self, *_args) -> None:
        target = self.target
        self.confirm(f"Lower the priority of {target.title}?", "It gets less CPU time when the computer is busy. Without administrator rights this cannot be undone until the app restarts.",
                     "Lower Priority", lambda: self._run(self.controller.lower_priority), destructive=False)

    def _ask_restart(self, *_args) -> None:
        target = self.target; info = self.app_info
        if info is None: return
        self.confirm(f"Restart {target.title}?", "The app is told to close now and is then opened again. Most apps close without asking, so save your work in it first; if it does not close in time, it is not reopened.",
                     "Restart", lambda: self._run(lambda current: self._restart(current, info)))

    def _restart(self, target: ControlTarget, info: Gio.AppInfo) -> ActionResult:
        result = self.controller.stop(target)
        if not result.ok: return result
        deadline = time.monotonic() + RESTART_WAIT_SECONDS
        while time.monotonic() < deadline and any(is_running(pid) for pid in target.pids): time.sleep(0.25)
        if any(is_running(pid) for pid in target.pids):
            return ActionResult(False, f"{target.title} did not close within {RESTART_WAIT_SECONDS} seconds, so it was not reopened.")
        GLib.idle_add(lambda: (info.launch([], None), False)[1])  # launch from the main thread
        return ActionResult(True, f"Restarting {target.title}.")
