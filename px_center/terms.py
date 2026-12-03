"""The terms of use the person accepts once, before PX-CENTER is used, and can read again from Settings.

The same words are in the README ("Terms of use"). When they change in substance, raise TERMS_VERSION: everyone is
asked again, once. What was accepted (the terms' version, PX-CENTER's version and the date) is kept in the settings.
"""
from __future__ import annotations

from datetime import date

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from px_center import __version__

TERMS_VERSION = "1"

TERMS = (
    ("Free software, without warranty",
     'PX-CENTER is free software under the MIT License, provided "as is", without warranty of any kind.'),
    ("In beta",
     "It is still being tested. It reads your computer and, only when you ask, changes it: installs and removes software, "
     "applies updates, cleans up files and changes settings. Any change to a computer can go wrong, including lost data "
     "or a computer that does not start."),
    ("Your decisions",
     "Every change is shown to you first and runs only when you confirm it. You are responsible for the changes you "
     "confirm. Back up anything important before making changes."),
    ("No liability",
     "To the fullest extent the law allows, Pixil Software and the people who contribute to PX-CENTER are not liable "
     "for any damage, data loss or other harm that comes from using it."),
    ("Independent",
     "PX-CENTER is an independent project. It is not affiliated with, endorsed or sponsored by the Fedora Project, "
     "Red Hat, the GNOME Foundation or Cloudflare. Their names belong to their owners and are used only to say what "
     "PX-CENTER works with."),
)
AGREE = "I have read these terms and accept them. I use PX-CENTER at my own risk."


def accepted(settings) -> bool:
    """True when these terms (this version of them) were accepted."""
    return (settings.terms_accepted or "").split(" ")[0] == TERMS_VERSION


def record(today: date | None = None) -> str:
    """What is kept when they are accepted: "terms-version app-version date", e.g. "1 0.6.0 2026-12-03"."""
    return f"{TERMS_VERSION} {__version__} {(today or date.today()).isoformat()}"


class TermsDialog(Adw.Dialog):
    """The terms. Asking (on_accept given): it cannot be dismissed, Accept stays off until the box is ticked, and Quit
    closes the app. Reading again (no on_accept): one Close button."""

    def __init__(self, on_accept=None, on_quit=None) -> None:
        super().__init__(title="Terms of Use", content_width=560)
        asking = on_accept is not None
        self.set_can_close(not asking)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        body.set_margin_top(20); body.set_margin_bottom(8); body.set_margin_start(22); body.set_margin_end(22)
        heading = Gtk.Label(label="Before you start" if asking else "Terms of use", xalign=0, wrap=True); heading.add_css_class("title-3"); body.append(heading)
        for title, text in TERMS:
            part = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            name = Gtk.Label(label=title, xalign=0, wrap=True); name.add_css_class("heading"); part.append(name)
            words = Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=70); words.add_css_class("body"); part.append(words)
            body.append(part)
        # The box and the buttons stay below the words, always in view, whatever the window's height.
        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        bottom.set_margin_top(12); bottom.set_margin_bottom(16); bottom.set_margin_start(22); bottom.set_margin_end(22)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        if asking:
            self.agree = Gtk.CheckButton(child=Gtk.Label(label=AGREE, wrap=True, xalign=0, hexpand=True))
            bottom.append(self.agree)
            quit_button = Gtk.Button(label="Quit"); quit_button.connect("clicked", lambda *_a: (self.force_close(), (on_quit or (lambda: None))()))
            self.accept = Gtk.Button(label="Accept and Continue", sensitive=False); self.accept.add_css_class("suggested-action")
            self.agree.connect("toggled", lambda button: self.accept.set_sensitive(button.get_active()))
            self.accept.connect("clicked", lambda *_a: self.agree.get_active() and (self.force_close(), on_accept()))
            buttons.append(quit_button); buttons.append(self.accept)
        else:
            close = Gtk.Button(label="Close"); close.connect("clicked", lambda *_a: self.close()); buttons.append(close)
        bottom.append(buttons)
        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, vexpand=True)
        scroller.set_child(body)
        toolbar = Adw.ToolbarView(bottom_bar_style=Adw.ToolbarStyle.RAISED_BORDER)
        toolbar.add_top_bar(Adw.HeaderBar(show_end_title_buttons=not asking))
        toolbar.set_content(scroller); toolbar.add_bottom_bar(bottom); self.set_child(toolbar)
