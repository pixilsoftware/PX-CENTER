"""One card that runs confirmed system tasks: progress, live output, the outcome and what next."""
from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Callable

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango

from px_center.design_system import LabeledButton, make_caption, make_insight_card, make_insight_meta
from px_center import outside_changes
from px_center.network_usage import state_directory
from px_center.update_installer import InstallResult, ProgressTracker, Step, StepResult, UpdateInstaller, running_change, stall_text, stoppable

LOG_LINES = 400
# A Flatpak app is put in place only once it is complete, so its install or removal has nothing to damage halfway.
FLATPAK_NOTE = "You can keep using the computer while this runs. A Flatpak app is only put in place once it is complete, so nothing is left half done."
RUNNING_NOTE = "Keep the computer on and plugged in until this finishes. Stopping halfway could damage the system, so there is no Cancel button."


class ChangeLock:
    """One system change at a time across every page: two package transactions cannot run together,
    and closing the window can name what is still running. It also holds across closing the app: a step keeps
    running after the window is gone, and the record it left is honoured when the app is opened again."""

    WATCH_SECONDS = 3.0     # how often the watcher looks for package work started elsewhere
    FRESH_SECONDS = 8.0     # a watcher's answer older than this is not trusted; the question is asked again

    def __init__(self, directory: Path | None = None, finder: Callable[..., "outside_changes.OutsideChange | None"] | None = None) -> None:
        self.current: str | None = None; self._lock = threading.Lock(); self._directory = directory; self._finder = finder   # None: outside_changes.find, looked up when asked
        self.refused: str = ""   # why the last begin() said no, kept so the message cannot differ from the reason
        self._seen: "outside_changes.OutsideChange | None" = None; self._seen_at = 0.0
        self._listeners: list[Callable[[object, object], None]] = []; self._watching = False

    def _earlier(self) -> str | None:
        """A change started before (by an earlier run of the app) whose step is still at work."""
        try: change = running_change(self._directory or state_directory())
        except Exception: return None
        return change.text if change is not None else None

    def _look(self) -> "outside_changes.OutsideChange | None":
        """Ask now. Slow enough (it reads the list of running programs, and may ask the software centre) to be kept off the window's own thread."""
        if self.current is not None: return None   # our own change is at work: its programs must not be taken for a stranger's
        try:
            own = {os.getpid()}; change = running_change(self._directory or state_directory())
            if change is not None: own.add(change.pid)
            return (self._finder or outside_changes.find)(own=own)
        except Exception: return None

    def outside(self) -> "outside_changes.OutsideChange | None":
        """Package work running now that this app did not start (a terminal, the software centre, another program).
        While the watcher runs this is its latest answer, at most a few seconds old; otherwise the question is asked now."""
        if self.current is not None: return None
        if self._watching and time.monotonic() - self._seen_at <= self.FRESH_SECONDS: return self._seen
        self._seen = self._look(); self._seen_at = time.monotonic(); return self._seen

    def watch(self, listener: Callable[[object, object], None], deliver: Callable[[Callable[[], None]], None]) -> None:
        """Keep looking in the background for as long as the app runs, and tell ``listener(now, before)`` when package work
        from elsewhere starts or ends. ``deliver`` hands the call to the window's thread."""
        self._listeners.append(listener)
        if self._watching:
            # A page built after the work was first seen must hear of it too, not only of the next change.
            seen = self._seen
            if seen is not None: deliver(lambda: listener(seen, None))
            return
        self._watching = True; self._watch_run = run = object()
        def loop() -> None:
            while self._watching and self._watch_run is run:
                found = self._look()
                if not (self._watching and self._watch_run is run): return   # stopped while looking: this answer is nobody's
                before = self._seen; self._seen = found; self._seen_at = time.monotonic()
                if (found is None) != (before is None) or (found is not None and before is not None and found.pid != before.pid):
                    for each in list(self._listeners): deliver(lambda each=each, found=found, before=before: each(found, before))
                time.sleep(self.WATCH_SECONDS)
        threading.Thread(target=loop, daemon=True, name="outside-changes").start()

    def stop_watching(self) -> None:
        """End the background looking and forget what it saw and who was listening."""
        self._watching = False; self._watch_run = None; self._listeners.clear(); self._seen = None; self._seen_at = 0.0

    @property
    def holder(self) -> str | None:
        """What is running now, in words; None when nothing is."""
        if self.current: return self.current
        earlier = self._earlier()
        if earlier: return earlier
        found = self.outside()
        return found.text if found is not None else None

    def begin(self, label: str) -> bool:
        with self._lock:
            reason = self.current or self._earlier()
            if reason is None:
                found = self.outside(); reason = found.text if found is not None else None
            if reason is not None:
                self.refused = reason; return False
            # A real lock between processes, taken before anything starts: a second PX-CENTER window (or a second
            # session of the same person) cannot start a change while this one runs. Released at end() or when this
            # app exits; a step still running after that is known from its record (_earlier).
            if not self._take_file_lock():
                self.refused = "a change started in another PX-CENTER window"; return False
            self.current = label; self.refused = ""; return True

    def _take_file_lock(self) -> bool:
        import fcntl
        from px_center.private_files import private_folder
        try:
            folder = private_folder(self._directory or state_directory())
            descriptor = os.open(folder / "change.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError: return True   # the state folder cannot be used: the in-app lock and the record still guard
        try: fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: os.close(descriptor); return False
        self._file_lock = descriptor; return True

    def end(self) -> None:
        with self._lock:
            self.current = None
            descriptor = getattr(self, "_file_lock", None); self._file_lock = None
            if descriptor is not None:
                try: os.close(descriptor)   # closing releases the lock
                except OSError: pass


CHANGES = ChangeLock()


# Ticks for the changes that can leave a computer unusable (see confirm's ``require``).
BACKED_UP = "I have a backup of my important files, and I understand this can leave the computer unable to start."
KEEP_POWER = "I will keep the computer plugged in and on until it finishes, and I understand an interrupted firmware update can stop the device working."
UNDO_RISK = "I have read the list above and understand it can remove or roll back software the system uses."


def confirm(parent: Gtk.Widget, heading: str, body: str, action: str, on_yes: Callable[[], None], destructive: bool = False,
            extra: Gtk.Widget | None = None, require: str | None = None) -> Adw.AlertDialog:
    """The one confirmation every change goes through; Cancel is the default. It carries the beta note.
    ``require``: a sentence the person must tick first (for changes that can leave a computer unusable); the action
    stays off until it is ticked."""
    from px_center import BETA_NOTE
    dialog = Adw.AlertDialog(heading=heading, body=f"{body}\n\n{BETA_NOTE}")
    dialog.add_response("cancel", "Cancel"); dialog.add_response("go", action)
    dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE if destructive else Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response("cancel"); dialog.set_close_response("cancel")
    if require is not None:
        tick = Gtk.CheckButton(child=Gtk.Label(label=require, wrap=True, xalign=0)); dialog.tick = tick
        dialog.set_response_enabled("go", False)
        tick.connect("toggled", lambda button: dialog.set_response_enabled("go", button.get_active()))
        if extra is not None:
            both = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10); both.append(extra); both.append(tick); extra = both
        else: extra = tick
    if extra is not None: dialog.set_extra_child(extra)
    dialog.connect("response", lambda _d, response: on_yes() if response == "go" and (require is None or dialog.tick.get_active()) else None)
    dialog.present(parent.get_root()); return dialog


def should_announce(window_active: bool | None, desktop_notifications: bool) -> bool:
    """A finished task is announced on the desktop only when the person is looking elsewhere (and has not turned desktop notifications off)."""
    return window_active is False and desktop_notifications


def announce(widget: Gtk.Widget, task: str, outcome: str) -> bool:
    """Tells the person a task they started has ended while they were in another app. True when a notification was sent."""
    try:
        from px_center.settings import load_settings
        window = widget.get_root(); application = window.get_application() if window is not None else None
        if application is None or not should_announce(window.is_active(), load_settings().notify_desktop): return False
        note = Gio.Notification.new(task); note.set_body(outcome)
        application.send_notification(f"task-{abs(hash(task)) % 100000}", note); return True
    except Exception: return False   # never lets a missing notification service spoil the result of the task itself


def busy_reason() -> str | None:
    """Why a package change or a look at what one would do cannot start now; None when it can."""
    if CHANGES.current: return CHANGES.current
    earlier = CHANGES._earlier()
    if earlier: return earlier
    found = CHANGES.outside()
    return found.text if found is not None else None


def refuse_if_busy(parent: Gtk.Widget) -> bool:
    """Say so and return True when another package change is running. Asked at the click, before anything is looked up:
    a look at what a change would do reads the package list, and that read would only wait behind the other change."""
    reason = busy_reason()
    if reason is None: return False
    notice(parent, "Another change is still running", f"Wait until this has finished: {reason}.\n\nTwo package changes cannot run together, so nothing was started.")
    return True


def make_outside_banner(waits: str, on_end: Callable[[], None] | None = None) -> Gtk.Box:
    """The strip a page shows while package work started outside the app is running. ``waits`` says what on this page is
    waiting; ``on_end`` is called when that work has ended, for the page to read again what it held back."""
    banner = Gtk.Box(spacing=12); banner.add_css_class("health-banner"); banner.add_css_class("health-attention"); banner.set_visible(False)
    spinner = Gtk.Spinner(); spinner.set_valign(Gtk.Align.START); banner.append(spinner)
    words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True); banner.append(words)
    title = Gtk.Label(xalign=0, wrap=True); title.add_css_class("summary-title"); words.append(title)
    words.append(make_caption(f"It was started outside this app, so it cannot be followed or stopped from here. {waits}"))
    def changed(found, before) -> None:
        if found is not None:
            title.set_label(found.sentence); spinner.start(); banner.set_visible(True)
        else:
            spinner.stop(); banner.set_visible(False)
            if before is not None and on_end is not None: on_end()
    banner.show_change = changed   # for a page that learns of the work itself, before the watcher's next look
    CHANGES.watch(changed, lambda call: GLib.idle_add(lambda: (call(), GLib.SOURCE_REMOVE)[1]))
    return banner


def notice(parent: Gtk.Widget, heading: str, body: str) -> Adw.AlertDialog:
    """A message that stops an action and says why; one button, nothing changes."""
    dialog = Adw.AlertDialog(heading=heading, body=body)
    dialog.add_response("close", "OK"); dialog.set_default_response("close"); dialog.set_close_response("close")
    dialog.present(parent.get_root()); return dialog


def restart_computer(parent: Gtk.Widget, body: str = "Save your work first: open apps are closed and the computer restarts.") -> None:
    confirm(parent, "Restart now?", body, "Restart", lambda: subprocess.Popen(["systemctl", "reboot"], start_new_session=True), destructive=True)


class TaskPanel(Gtk.Box):
    """Shows one running task at a time. ``run`` returns False if another task is still running."""

    def __init__(self, installer: UpdateInstaller | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.installer = installer or UpdateInstaller(); self.running = False; self._last: tuple | None = None
        self.meta = make_insight_meta("")
        self.card = make_insight_card("Working", self.meta); self.append(self.card); self.set_visible(False)
        self.title = Gtk.Label(xalign=0, wrap=True); self.title.add_css_class("summary-title"); self.card.append(self.title)
        self.bar = Gtk.ProgressBar(); self.card.append(self.bar)
        self.line = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END); self.line.add_css_class("metric-detail"); self.card.append(self.line)
        self.note = make_caption(RUNNING_NOTE)
        self.card.append(self.note)
        self.stop = Gtk.Button(label="Stop", halign=Gtk.Align.START); self.stop.set_tooltip_text("Stop this step. Nothing is left half done."); self.stop.set_visible(False)
        self.stop.connect("clicked", self._stop); self.card.append(self.stop)
        self._steps: list[Step] = []; self._current: Step | None = None; self._quiet_since = time.monotonic(); self._saw_output = False; self._stalled = False
        self.buffer = Gtk.TextBuffer(); view = Gtk.TextView(buffer=self.buffer, editable=False, cursor_visible=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        view.add_css_class("startup-technical-output"); scroll = Gtk.ScrolledWindow(min_content_height=160, max_content_height=300); scroll.set_child(view); self._view = view
        expander = Gtk.Expander(label="Show output"); expander.set_child(scroll); self.card.append(expander)
        after = Gtk.Box(spacing=8)
        self.retry = LabeledButton("Try Again", "view-refresh-symbolic"); self.retry.connect("clicked", lambda *_a: self.run(*self._last) if self._last else None); after.append(self.retry)
        self.restart = LabeledButton("Restart Now", "system-reboot-symbolic"); self.restart.connect("clicked", lambda *_a: restart_computer(self)); after.append(self.restart)
        self.card.append(after)
        self.on_finished: Callable[[InstallResult], None] = lambda _result: None

    def run(self, title: str, steps: list[Step], done: Callable[[InstallResult], None] | None = None, log_name: str = "task.log",
            restart_when: Callable[[InstallResult], bool] | None = None, note: str | None = None) -> bool:
        """note replaces the usual "keep the computer on" warning for a task that is safe to interrupt (a Flatpak app)."""
        if not steps: return False
        if self.running:  # say so instead of ignoring the click
            self.note.set_label("Wait for this task to finish before starting another. " + RUNNING_NOTE); return False
        if not CHANGES.begin(title):
            self.set_visible(True); self._heading("Not started"); self.bar.set_fraction(0)
            self.title.set_label(f"Another change is still running: {CHANGES.refused}.")
            self.line.set_label("Try again when it has finished. Only one change runs at a time, so they cannot get in each other's way.")
            self.note.set_visible(False); self.retry.set_visible(False); self.restart.set_visible(False)
            return False
        self._last = (title, steps, done, log_name, restart_when, note)
        self._steps = list(steps); self._current = None; self._quiet_since = time.monotonic(); self._saw_output = False; self._stalled = False
        self.stop.set_visible(False); self.stop.set_sensitive(True); self.stop.set_label("Stop")
        self.running = True; self.set_visible(True)
        self._heading(title)
        self.tracker = ProgressTracker(steps=len(steps)); self.bar.set_fraction(0); self.buffer.set_text(""); self._lines = 0
        self.title.set_label("Starting…"); self.line.set_label("You may be asked for your password."); self.note.set_label(note or RUNNING_NOTE)
        self.line.set_ellipsize(Pango.EllipsizeMode.END); self.line.set_wrap(False)
        self.note.set_visible(True); self.retry.set_visible(False); self.restart.set_visible(False)
        self.meta.set_label(f"Started {datetime.now():%H:%M}")
        self._pulse = GLib.timeout_add(200, self._pulse_if_idle)
        def on_step(index: int, label: str) -> None: GLib.idle_add(self._step, index, label, len(steps))
        def work():
            try:
                result = self.installer.run(steps, lambda line: GLib.idle_add(self._log, line), on_step, log_name, title.lower())
            except Exception as error:  # always report back, so the panel never stays "running"
                result = InstallResult([StepResult(title, False, f"Stopped unexpectedly: {error}")])
            GLib.idle_add(self._finished, result, done, restart_when)
        threading.Thread(target=work, daemon=True).start()
        self.grab_focus(); return True

    def _heading(self, text: str) -> None:
        header = self.card.get_first_child()  # make_insight_card: header box first, title label first in it
        label = header.get_first_child() if header is not None else None
        if isinstance(label, Gtk.Label): label.set_label(text)

    def _pulse_if_idle(self) -> bool:
        if not self.running: return GLib.SOURCE_REMOVE
        if self.tracker.fraction <= self.tracker.step / max(1, self.tracker.steps) + 0.001: self.bar.pulse()  # no measurable progress yet
        self._say_if_quiet()
        return GLib.SOURCE_CONTINUE

    def _say_if_quiet(self, now: float | None = None) -> None:
        """A step that has gone quiet is explained (waiting for the password, a lock, a slow server); it is never ended by the app."""
        quiet = (time.monotonic() if now is None else now) - self._quiet_since
        text = stall_text(quiet, self._current, self._saw_output, "another package manager" in self.tracker.text.lower(), self.tracker.phase == "transaction")
        if text is not None and text != self.line.get_label():
            self._stalled = True; self.line.set_ellipsize(Pango.EllipsizeMode.NONE); self.line.set_wrap(True); self.line.set_label(text)

    def _stop(self, *_args: object) -> None:
        if self.running and self.installer.stop(): self.stop.set_sensitive(False); self.stop.set_label("Stopping…")

    def _step(self, index: int, label: str, count: int) -> bool:
        # With one step the card's heading already says what is being done; the line under it then says how far along it is.
        self.tracker.start_step(index); self.title.set_label(f"{label} (step {index + 1} of {count})…" if count > 1 else "Starting…")
        self._single = count == 1
        self._current = self._steps[index] if 0 <= index < len(self._steps) else None
        self._quiet_since = time.monotonic(); self._saw_output = False
        self.stop.set_visible(stoppable(self._current))   # only a step that is safe to stop gets the button
        return GLib.SOURCE_REMOVE

    def _log(self, line: str) -> bool:
        if not line.startswith(("$ ", "→ ")):
            self._quiet_since = time.monotonic(); self._saw_output = True
            if self._stalled: self._stalled = False; self.line.set_ellipsize(Pango.EllipsizeMode.END); self.line.set_wrap(False)
            self.tracker.feed(line); known = self.tracker.text != "Starting…"
            if getattr(self, "_single", False): self.title.set_label(self.tracker.text if known else "Working…"); self.line.set_label(line)
            else: self.line.set_label(self.tracker.text if known else line)
            if self.tracker.fraction > self.tracker.step / max(1, self.tracker.steps): self.bar.set_fraction(self.tracker.fraction)
        self.buffer.insert(self.buffer.get_end_iter(), line + "\n"); self._lines += 1
        if self._lines > LOG_LINES:
            self.buffer.delete(self.buffer.get_start_iter(), self.buffer.get_iter_at_line(self._lines - LOG_LINES)[1]); self._lines = LOG_LINES
        self._view.scroll_to_iter(self.buffer.get_end_iter(), 0, False, 0, 1)
        return GLib.SOURCE_REMOVE

    def _finished(self, result: InstallResult, done, restart_when) -> bool:
        self.running = False; CHANGES.end(); self.stop.set_visible(False); self._current = None
        if getattr(self, "_pulse", None): GLib.source_remove(self._pulse); self._pulse = None
        self.bar.set_fraction(1.0 if result.ok else self.tracker.fraction); self.note.set_visible(False)
        self.meta.set_label(f"{self.meta.get_label()} · finished {datetime.now():%H:%M}")
        untouched = all(step.untouched for step in result.steps if not step.ok)  # "nothing was changed" only when that is known
        self.title.set_label("Done." if result.ok else "Stopped." if result.stopped else ("Partly done." if any(step.ok for step in result.steps) else ("Nothing was changed." if untouched else "It did not finish.")))
        self.line.set_label("\n".join(f"{step.label}: {step.message}" for step in result.steps) + ("\nThe full record is under “Show output” below." if result.log_path else ""))
        self.line.set_ellipsize(Pango.EllipsizeMode.NONE); self.line.set_wrap(True)
        self.retry.set_visible(not result.ok)
        restart = result.restart_recommended or bool(restart_when and restart_when(result))
        self.restart.set_visible(restart)
        if result.restart_recommended:
            self.title.set_label(self.title.get_label() + f" Restart to finish: {', '.join(result.restart_packages[:4])} changed since the computer started.")
        announce(self, self._last[0] if self._last else "Task", self.title.get_label())
        if done: done(result)
        self.on_finished(result)
        return GLib.SOURCE_REMOVE
