"""The "This version" card in Settings: which version is running, and one button to check for a newer one and bring it in."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from px_center import BETA_NOTE, STAGE, __version__
from px_center import app_update as U
from px_center.design_system import ListCard, esc, make_caption
from px_center.exact_change import exact
from px_center.task_panel import TaskPanel, confirm, notice, refuse_if_busy

REOPEN = "Close PX-CENTER and open it again to use it: the open window keeps running the version it started with."


class VersionCard(ListCard):
    def __init__(self, project=U.PROJECT) -> None:
        self.folder = U.from_project_folder(project); self.project = project
        super().__init__(title="This version", description=(
            "Checking asks this project's repository for new commits. Nothing is brought in until you press the button again." if self.folder else
            "Checking asks GitHub for the newest release of PX-CENTER; nothing about you or this computer is sent. Nothing is downloaded until you choose to update."))
        self.append(make_caption(BETA_NOTE))
        self.row = Adw.ActionRow(title=f"PX-CENTER {__version__} {STAGE}", subtitle="From the project folder" if self.folder else "Installed package")
        self.row.set_subtitle_lines(3)
        self.button = Gtk.Button(label="Check for Updates", valign=Gtk.Align.CENTER); self.button.connect("clicked", self._clicked)
        self.row.add_suffix(self.button); self.add(self.row)
        from px_center import terms
        from px_center.settings import load_settings
        when = (load_settings().terms_accepted or "").split(" ")
        terms_row = Adw.ActionRow(title="Terms of use", subtitle=f"Accepted on {when[2]}" if len(when) == 3 and terms.accepted(load_settings()) else "Free software, without warranty; used at your own risk")
        read = Gtk.Button(label="Read", valign=Gtk.Align.CENTER); read.connect("clicked", lambda *_a: terms.TermsDialog().present(self))
        terms_row.add_suffix(read); self.add(terms_row)
        self.task = TaskPanel(); self.append(self.task)
        self._next = self._check   # what the button does now: check, then pull or update
        if self.folder: threading.Thread(target=self._read_folder, daemon=True).start()

    # ---- what the row says ------------------------------------------------------------------------------------------
    def _read_folder(self) -> None:
        state = U.folder_state(self.project, fetch=False)   # the commit only: asking the remote waits for the button
        if state.commit: GLib.idle_add(self.row.set_subtitle, esc(f"From the project folder · commit {state.commit}" + (f" on {state.branch}" if state.branch else "")))

    def _say(self, text: str, button: str | None = None, then=None) -> bool:
        self.row.set_subtitle(esc(text))
        self.button.set_sensitive(button is not None); self.button.set_label(button or "Check for Updates")
        self._next = then or self._check
        if button is None: GLib.timeout_add_seconds(1, self._ready_again)
        return GLib.SOURCE_REMOVE

    def _ready_again(self) -> bool:
        self.button.set_sensitive(True); return GLib.SOURCE_REMOVE

    def _busy(self, label: str) -> None:
        self.button.set_sensitive(False); self.button.set_label(label)

    def _clicked(self, _button: Gtk.Button) -> None:
        self._next()

    # ---- checking -------------------------------------------------------------------------------------------------
    def _check(self) -> None:
        self._busy("Checking…")
        def work() -> None:
            if self.folder:
                state = U.folder_state(self.project)
                where = f"Commit {state.commit}" + (f" on {state.branch}" if state.branch else "")
                if state.problem: GLib.idle_add(self._say, f"{where}. {state.problem}"); return
                if state.behind:
                    GLib.idle_add(self._say, f"{where}. {state.behind} new commit{'s' if state.behind != 1 else ''} on the repository.", f"Pull {state.behind} Commit{'s' if state.behind != 1 else ''}", self._pull)
                else:
                    GLib.idle_add(self._say, f"{where}. Up to date with the repository" + (f"; {state.ahead} commit{'s' if state.ahead != 1 else ''} here are not on it yet." if state.ahead else "."))
                return
            release = U.latest_release()
            if isinstance(release, str): GLib.idle_add(self._say, release); return
            if U.is_newer(release.version):
                GLib.idle_add(self._say, f"Version {release.version} is out ({release.size / 1e6:.1f} MB).", f"Update to {release.version}", lambda: self._update(release))
            else:
                GLib.idle_add(self._say, f"This is the newest version (the latest release is {release.version}).")
        threading.Thread(target=work, daemon=True).start()

    # ---- a project folder: pull -----------------------------------------------------------------------------------
    def _pull(self) -> None:
        def go() -> None:
            self._busy("Pulling…")
            def work() -> None:
                done, text = U.pull(self.project)
                GLib.idle_add(self._say, f"{text} {REOPEN}" if done else text)
            threading.Thread(target=work, daemon=True).start()
        confirm(self, "Bring in the new commits?", "They are added to the project folder only as a fast-forward: nothing changed by hand there is overwritten or merged. " + REOPEN, "Pull", go)

    # ---- the installed package: download, show, install --------------------------------------------------------------
    def _update(self, release: U.Release) -> None:
        if refuse_if_busy(self): return
        self._busy("Downloading…")
        def work() -> None:
            try:
                path = U.download(release, U.update_folder())
                preview = U.update_preview(path) if not isinstance(path, str) else None
            except Exception:
                path, preview = "The update could not be prepared. Nothing was changed.", None
            GLib.idle_add(self._confirm_update, release, path, preview)
        threading.Thread(target=work, daemon=True).start()

    def _confirm_update(self, release: U.Release, path, preview) -> bool:
        if isinstance(path, str) or preview is None or preview.problem:
            text = path if isinstance(path, str) else preview.problem
            self._say(text, f"Update to {release.version}", lambda: self._update(release))
            notice(self, "PX-CENTER was not updated", text); return GLib.SOURCE_REMOVE
        step = exact(U.update_step(path), preview.plan)   # runs only if dnf would still do exactly what is shown
        body = "\n".join(f"• {line}" for line in preview.lines) + (f"\n\n{preview.size[0].upper()}{preview.size[1:]}." if preview.size else "") + \
            "\n\nThe package came from GitHub and matches the fingerprint published with the release. You will be asked for your password."
        def done(result) -> None:
            if result.ok: self._say(f"Version {release.version} is installed. {REOPEN}")
            else: self._say("The update did not finish. The panel below says why.", f"Update to {release.version}", lambda: self._update(release))
        def go() -> None:
            if self.task.run(f"Updating PX-CENTER to {release.version}", [step], done, "app-update.log"): self._busy("Updating…")
            else: self._say(f"Version {release.version} is out.", f"Update to {release.version}", lambda: self._update(release))
        self._say(f"Version {release.version} is ready to install.", f"Update to {release.version}", lambda: self._update(release))
        confirm(self, f"Update PX-CENTER to {release.version}?", body, "Update", go)
        return GLib.SOURCE_REMOVE
