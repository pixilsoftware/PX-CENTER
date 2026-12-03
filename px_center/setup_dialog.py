"""The small window that lists what a fresh computer is missing (see setup_check) and gives it in one go."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from px_center import BETA_NOTE, setup_check
from px_center.design_system import make_caption
from px_center.task_panel import TaskPanel


class SetupDialog(Adw.Dialog):
    def __init__(self, gaps: list[setup_check.Gap], on_never: callable = lambda: None) -> None:
        super().__init__(title="Finish setting up", content_width=520)
        self.gaps = gaps; self.on_never = on_never; self._password_ok = False
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        body.set_margin_top(20); body.set_margin_bottom(20); body.set_margin_start(22); body.set_margin_end(22)
        self.heading = Gtk.Label(label="A few things need your permission", xalign=0, wrap=True); self.heading.add_css_class("title-3"); body.append(self.heading)
        body.append(make_caption("Nothing is wrong with the app: Fedora keeps these for you to allow. Allow them here once, or later from Settings. "
                                 "Without them the pages still work and say what is missing."))
        self.rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); self.rows.add_css_class("boxed-list"); body.append(self.rows)
        self.marks: dict[str, Gtk.Label] = {}
        for gap in gaps:
            row = Adw.ActionRow(title=GLib.markup_escape_text(gap.title), subtitle=GLib.markup_escape_text(gap.explanation)); row.set_subtitle_lines(3)   # rows read markup: "&" must be escaped
            row.add_prefix(Gtk.Image.new_from_icon_name(gap.icon))
            mark = Gtk.Label(label="Password" if gap.password else "", ellipsize=Pango.EllipsizeMode.END); mark.add_css_class("dim-label"); row.add_suffix(mark)
            if gap.key == "login":   # a suggestion, not a need: its own switch, on unless the person turns it off
                self.login_switch = Gtk.Switch(active=True, valign=Gtk.Align.CENTER); row.add_suffix(self.login_switch); row.set_activatable_widget(self.login_switch)
                self.login_switch.update_property([Gtk.AccessibleProperty.LABEL], [gap.title])
            self.marks[gap.key] = mark; self.rows.append(row)
        # The person allows these knowingly: Allow stays off until they say they take responsibility for them.
        self.agree = Gtk.CheckButton(child=Gtk.Label(label="I understand what these permissions allow, and I take responsibility for giving them.", wrap=True, xalign=0))
        self.agree.connect("toggled", lambda button: self.allow.set_sensitive(button.get_active()))
        body.append(self.agree)
        beta = make_caption(BETA_NOTE); beta.add_css_class("beta-note"); body.append(beta)
        self.task = TaskPanel(); body.append(self.task)
        self.note = make_caption(""); self.note.set_visible(False); body.append(self.note)
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.never = Gtk.Button(label="Don't Ask Again"); self.never.add_css_class("flat"); self.never.connect("clicked", self._never); buttons.append(self.never)
        self.later = Gtk.Button(label="Not Now"); self.later.connect("clicked", lambda *_a: self.close()); buttons.append(self.later)
        self.allow = Gtk.Button(label="Allow All", sensitive=False); self.allow.add_css_class("suggested-action"); self.allow.connect("clicked", self._allow); buttons.append(self.allow)
        body.append(buttons)
        toolbar = Adw.ToolbarView(); toolbar.add_top_bar(Adw.HeaderBar()); toolbar.set_content(body); self.set_child(toolbar)

    def _never(self, *_args) -> None:
        self.on_never(); self.close()

    def _allow(self, *_args) -> None:
        if not self.agree.get_active(): return
        for button in (self.allow, self.later, self.never, self.agree): button.set_sensitive(False)
        self.skipped = {"login"} if hasattr(self, "login_switch") and not self.login_switch.get_active() else set()
        if hasattr(self, "login_switch"): self.login_switch.set_sensitive(False)
        self.gaps = [gap for gap in self.gaps if gap.key not in self.skipped]
        def work() -> None:
            quiet = setup_check.give_without_password(self.gaps)   # the extension: no password
            GLib.idle_add(self._then_password, quiet)
        threading.Thread(target=work, daemon=True).start()

    def _then_password(self, quiet: dict[str, bool]) -> bool:
        for key, done in quiet.items(): self.marks[key].set_label("Done" if done else "Not done")
        step = setup_check.password_step(self.gaps)
        if step is None: self._finished(); return GLib.SOURCE_REMOVE
        if not self.task.run("Giving what this app needs", [step], self._password_done, "setup.log", note="You will be asked for your password once."):
            self._finished()
        return GLib.SOURCE_REMOVE

    def _password_done(self, result) -> None:
        self._password_ok = bool(result.ok); self._finished()

    def _finished(self) -> None:
        """Look again, so each row says what is really in place now, not what was meant to happen."""
        def work() -> None:
            left = {gap.key for gap in setup_check.find_gaps()}
            GLib.idle_add(self._show_result, left)
        threading.Thread(target=work, daemon=True).start()

    def _show_result(self, left: set[str]) -> bool:
        relogin = False
        for key in getattr(self, "skipped", ()): self.marks[key].set_label("Skipped")
        for gap in self.gaps:
            # Looked at again: gone means given. A new group and a new extension count only from the next login, so for those
            # the step having worked is what says so.
            given = gap.key not in left or (gap.key == "journal" and self._password_ok) or (gap.key in ("extension", "extensions_off") and self.marks[gap.key].get_label() == "Done")
            self.marks[gap.key].set_label("Done" if given else "Not done"); relogin = relogin or (given and gap.relogin)
        missing = [gap.title for gap in self.gaps if self.marks[gap.key].get_label() != "Done"]
        text = ("Some could not be given: " + ", ".join(missing) + ". You can try again from Settings." if missing else "All set.")
        if relogin: text += " Log out and back in for the top bar and the system messages."
        self.note.set_label(text); self.note.set_visible(True)
        self.heading.set_label("Some are still missing" if missing else "Everything is allowed")
        self.never.set_visible(False); self.later.set_visible(False)
        self.allow.set_label("Close"); self.allow.set_sensitive(True)
        self.allow.disconnect_by_func(self._allow); self.allow.connect("clicked", lambda *_a: self.close())
        return GLib.SOURCE_REMOVE
