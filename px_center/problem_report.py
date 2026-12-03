"""A problem report: one file a person sends to whoever is helping them, so nobody has to describe by hand what
the app showed. It holds a picture of every page as it looked on their computer, the plain-text system report,
how long each page took to fill in, and the errors the app itself ran into. Nothing is sent anywhere: the person
saves the file and decides what to do with it."""
from __future__ import annotations

from px_center.private_files import open_private, private_folder, write_private

import getpass
import os
import pwd
import socket
import sys
import threading
import time
import traceback
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Callable

from px_center import __version__
from px_center.system_report import scrub

ERROR_LOG_LIMIT = 200_000     # bytes kept of the app's own error log: the newest errors matter, old ones are dropped
PAGE_SETTLE = 1.2             # seconds a page must have been ready before its picture is taken
PAGE_PATIENCE = 20.0          # seconds a page may take to fill in before it is photographed as it is, still loading
TALLEST_PICTURE = 8000        # pixels: a longer page is cut here, which every graphics card can still draw


def state_directory(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    return Path(env.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "px-center"


def error_log_path(environ: dict[str, str] | None = None) -> Path:
    return state_directory(environ) / "errors.log"


_NETWORK_NAMES: tuple[str, ...] | None = None


def _identity() -> tuple[str, str, str, tuple[str, ...]]:
    try: user = pwd.getpwuid(os.getuid()).pw_name
    except Exception: user = ""
    try: host = socket.gethostname()
    except Exception: host = ""
    global _NETWORK_NAMES
    if _NETWORK_NAMES is None:   # asked once: errors can come often, and the saved networks rarely change
        from px_center.system_report import network_names
        _NETWORK_NAMES = network_names()
    return user, host, str(Path.home()), _NETWORK_NAMES


def record_error(text: str, path: Path | None = None, now: datetime | None = None, limit: int = ERROR_LOG_LIMIT) -> None:
    """Append one error to the app's own log, with what identifies the person taken out. Never raises:
    failing to note an error must not become a second error."""
    try:
        path = path or error_log_path()
        entry = f"--- {(now or datetime.now()):%Y-%m-%d %H:%M:%S} · version {__version__}\n{scrub(text.rstrip(), *_identity())}\n\n"
        old = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        kept = (old + entry)[-limit:]
        write_private(path, kept)
    except Exception:
        pass


def install_error_log(path: Path | None = None) -> None:
    """From now on, an error nobody caught is written to the app's log as well as printed. Without this a failure
    on someone else's computer leaves no trace: the page just stays empty and nobody can say why."""
    earlier_hook, earlier_thread_hook = sys.excepthook, threading.excepthook

    def on_error(kind, value, trace) -> None:
        record_error("".join(traceback.format_exception(kind, value, trace)), path); earlier_hook(kind, value, trace)

    def on_thread_error(arguments) -> None:
        record_error(f"In a background task ({getattr(arguments.thread, 'name', '?')}):\n" + "".join(traceback.format_exception(arguments.exc_type, arguments.exc_value, arguments.exc_traceback)), path)
        earlier_thread_hook(arguments)

    sys.excepthook = on_error; threading.excepthook = on_thread_error


def read_error_log(path: Path | None = None) -> str:
    try: return (path or error_log_path()).read_text(encoding="utf-8", errors="replace")
    except OSError: return ""


def suggested_name(now: datetime | None = None) -> str:
    return f"px-center-problem-report-{(now or datetime.now()):%Y-%m-%d-%H%M}.zip"


def about_text(facts: dict[str, str], timings: list[tuple[str, float, str]], now: datetime | None = None) -> str:
    """The first file to read: what this report is, what the window was like, and how each page behaved."""
    lines = [f"Problem report from PX-CENTER {__version__}", f"Made on {(now or datetime.now()):%Y-%m-%d at %H:%M}", "",
             "What is in this file", "--------------------",
             "pages/         one picture of each page, as it looked on this computer (the whole page, not only what fitted in the window)",
             "report.txt     the plain-text system report (user name, computer name, home folder, addresses and serial numbers left out)",
             "errors.txt     errors the app ran into by itself, newest last (same details left out)",
             "readings/      the small system files the hardware pages read: names of parts, temperatures, battery and power figures, drivers in use.",
             "               No serial numbers, network addresses or unique identifiers. They let the person helping you run the app on your readings.",
             "",
             "The pictures show what the pages show. That can include your name and user name (on the Security page), the name of your Wi-Fi network,",
             "the names of your folders and drives, and the names of the apps you have installed. Look through them before you send the file,",
             "and share it only with someone you trust: never attach it to a public issue or forum post.", "",
             "The window", "----------"]
    lines += [f"{name}: {value}" for name, value in facts.items()]
    lines += ["", "Each page", "---------"]
    for page, seconds, note in timings:
        lines.append(f"{page}: {seconds:.1f} s" + (f" · {note}" if note else ""))
    return "\n".join(lines) + "\n"


def write_bundle(path: Path, about: str, report: str, errors: str, pictures: list[tuple[str, bytes]],
                 readings: tuple[dict[str, str], list[str]] | None = None) -> None:
    """One zip the person can attach to a message, readable only by them until they send it. ``readings`` are the raw
    hardware readings (see readings_snapshot); left out, they are gathered now."""
    from px_center import readings_snapshot
    files, locked = readings_snapshot.gather() if readings is None else readings
    path = Path(path); temporary = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("READ-ME-FIRST.txt", about)
        bundle.writestr("report.txt", report)
        bundle.writestr("errors.txt", errors or "The app has not recorded any error of its own.\n")
        for index, (name, data) in enumerate(pictures):
            bundle.writestr(f"pages/{index + 1:02d}-{name}.png", data)
        readings_snapshot.add_to_bundle(bundle, files, locked, lambda text: scrub(text, *_identity()))
    temporary.chmod(0o600); os.replace(temporary, path)


# ---- the part that looks at the window ------------------------------------------------------------
def window_facts(window) -> dict[str, str]:
    """What decides how a page is laid out: the window's size, the screen's scaling, light or dark, and the toolkit's versions."""
    import gi
    gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk
    facts = {"Window size": f"{window.get_width()} × {window.get_height()} (maximized)" if window.is_maximized() else f"{window.get_width()} × {window.get_height()}",
             "Screen scaling": f"{window.get_scale_factor()}×",
             "Appearance": "dark" if Adw.StyleManager.get_default().get_dark() else "light",
             "GTK": f"{Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}",
             "libadwaita": f"{Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}",
             "Session": os.environ.get("XDG_SESSION_TYPE", "unknown"), "Desktop": os.environ.get("XDG_CURRENT_DESKTOP", "unknown")}
    try:
        surface = window.get_surface(); monitor = window.get_display().get_monitor_at_surface(surface) if surface is not None else None
        if monitor is not None: facts["Screen"] = f"{monitor.get_geometry().width} × {monitor.get_geometry().height} at {monitor.get_scale_factor()}×"
    except Exception:
        pass
    settings = Gtk.Settings.get_default()
    if settings is not None: facts["Font"] = str(settings.get_property("gtk-font-name"))
    return facts


def whole_page(view):
    """The widget that holds all of a page, not only the part in view: for a page that scrolls, what is inside the scroller."""
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk
    if isinstance(view, Gtk.ScrolledWindow):
        inner = view.get_child()
        if isinstance(inner, Gtk.Viewport) and inner.get_child() is not None: return inner.get_child()
        if inner is not None: return inner
    return view


def picture_of(widget) -> bytes | None:
    """A PNG of one widget, on the window's own background colour. None when it has no size yet or cannot be drawn."""
    import gi
    gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Graphene, Gtk
    width, height = widget.get_width(), min(widget.get_height(), TALLEST_PICTURE)
    native = widget.get_native()
    if width <= 0 or height <= 0 or native is None or native.get_renderer() is None: return None
    snapshot = Gtk.Snapshot(); area = Graphene.Rect().init(0, 0, width, height)
    shade = Gdk.RGBA(); shade.parse("#242424" if Adw.StyleManager.get_default().get_dark() else "#fafafa")
    snapshot.append_color(shade, area)   # a page is drawn on the window's background; without it the picture is see-through
    snapshot.push_clip(area); Gtk.WidgetPaintable.new(widget).snapshot(snapshot, width, widget.get_height()); snapshot.pop()
    node = snapshot.to_node()
    if node is None: return None
    try: return native.get_renderer().render_texture(node, area).save_to_png_bytes().get_data()
    except Exception: return None


def page_is_ready(view) -> bool:
    """False while a page is still reading: its grey cards are up, or it says it is busy."""
    loading = getattr(view, "loading", None)
    if loading is not None and not loading.loaded: return False
    return not (getattr(view, "_busy", False) or getattr(view, "_loading", False))


class PageWalker:
    """Opens each page of the window in turn, waits for it to fill in, and takes its picture. It works in the window the
    person is looking at, because a page that is not on screen is not laid out; they see the pages go by."""

    def __init__(self, window, progress: Callable[[int, int, str], None], finished: Callable[[list[tuple[str, bytes]], list[tuple[str, float, str]]], None],
                 settle: float = PAGE_SETTLE, patience: float = PAGE_PATIENCE) -> None:
        self.window = window; self.progress = progress; self.finished = finished; self.settle = settle; self.patience = patience
        self.pages = [(name, title, view) for name, title, view in window._pages]
        self.pictures: list[tuple[str, bytes]] = []; self.timings: list[tuple[str, float, str]] = []
        self.index = -1; self.started = 0.0; self.ready_since: float | None = None; self.before = window.stack.get_visible_child_name(); self.cancelled = False

    def start(self) -> None:
        self._next()

    def cancel(self) -> None:
        self.cancelled = True

    def _next(self) -> bool:
        from gi.repository import GLib
        self.index += 1
        if self.cancelled or self.index >= len(self.pages):
            self.window._navigate_to(self.before)
            if not self.cancelled: self.finished(self.pictures, self.timings)
            return GLib.SOURCE_REMOVE
        name, title, _view = self.pages[self.index]
        self.progress(self.index + 1, len(self.pages), title)
        self.window._navigate_to(name); self.started = time.monotonic(); self.ready_since = None
        GLib.timeout_add(250, self._look)
        return GLib.SOURCE_REMOVE

    def _look(self) -> bool:
        from gi.repository import GLib
        if self.cancelled: return self._next()
        name, title, view = self.pages[self.index]; now = time.monotonic(); waited = now - self.started
        ready = page_is_ready(view)
        # The picture is taken a moment after the page says it is ready, not at that instant: the grey cards are still
        # fading out then and the page has not yet taken its final height.
        if not ready: self.ready_since = None
        elif self.ready_since is None: self.ready_since = now
        settled = self.ready_since is not None and now - self.ready_since >= self.settle
        if not settled and waited < self.patience: return GLib.SOURCE_CONTINUE
        data = picture_of(whole_page(view))
        if data is None and waited < self.patience + 3: return GLib.SOURCE_CONTINUE   # mid-layout: look again on the next tick
        note = "" if ready else f"still loading after {self.patience:.0f} s; photographed as it was"
        if data is None: note = (note + "; " if note else "") + "the page could not be drawn"
        else: self.pictures.append((name, data))
        self.timings.append((title, waited, note))
        return self._next()
