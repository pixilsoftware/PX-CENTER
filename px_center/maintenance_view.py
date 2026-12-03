"""Maintenance: firmware, freeing space, software sources and codecs, and new Fedora versions."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango

from px_center.design_system import LoadingBody, make_page_header, make_page_banner, PAGE_SIDE_MARGIN, LabeledButton, make_caption, make_detail_expander, make_insight_card, make_insight_meta, make_page_container, esc
from px_center.exact_change import exact
from px_center.maintenance import (CleanupItem, RemovalPreview, removal_preview, FirmwareUpdate, Repository, SoftwareSources, check_new_release, cleanup_items, fedora_release, offline_note, codec_steps, codec_preview, CodecPreview,
                                          firmware_install_step, firmware_refresh_step, firmware_updates, flathub_steps, offline_pending, offline_reboot_step, power_problem,
                                          repository_step, rpmfusion_step, software_sources, upgrade_download_step, download_rpmfusion, keys_package_step, rpmfusion_keys)
from px_center.charts import MeterList
from px_center.text import plural
from px_center.storage_cleanup import format_bytes
from px_center.task_panel import BACKED_UP, CHANGES, KEEP_POWER, make_outside_banner, refuse_if_busy, TaskPanel, confirm, notice


def _clear(widget: Gtk.Widget) -> None:
    child = widget.get_first_child()
    while child: following = child.get_next_sibling(); widget.remove(child); child = following


def _list() -> Gtk.ListBox:
    listing = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE); listing.add_css_class("boxed-list"); return listing


def running_title(label: str) -> str:
    """"Remove older kernels" -> "Removing older kernels": what a task is called while it runs."""
    verbs = {"Remove": "Removing", "Delete": "Deleting", "Add": "Adding", "Show": "Showing", "Install": "Installing", "Turn": "Turning", "Download": "Downloading", "Discard": "Discarding"}
    first, _, rest = label.partition(" ")
    return f"{verbs.get(first, first)} {rest}".strip()


def _button(label: str, callback, suggested: bool = False) -> Gtk.Button:
    button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
    if suggested: button.add_css_class("suggested-action")
    button.connect("clicked", lambda *_a: callback()); return button


def held_to(steps, preview) -> list:
    """The cleanup's steps, its package removal held to what the preview showed (exact_change)."""
    if preview is None: return list(steps)
    return [exact(step, preview.plan) if step.command[:3] == ("pkexec", "dnf5", "remove") else step for step in steps]

class MaintenanceView(Gtk.ScrolledWindow):
    def __init__(self) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._loaded = False; self._sources: SoftwareSources | None = None; self._new_release: int | None = None
        # Last results, read by the Dashboard; on_loaded tells it they changed.
        self.last_firmware: list[FirmwareUpdate] | None = None; self.last_cleanup: list[CleanupItem] | None = None
        self.latest_release: int | None = None; self.on_loaded = lambda: None; self.on_held = lambda: None
        container = make_page_container(); self.set_child(container)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); container.set_child(content)
        content.append(make_page_header("Maintenance", "Firmware updates, space you can free safely, where software comes from, and new Fedora versions. Each change is listed and confirmed first, and system changes ask for your password."))
        self._held = False   # a read was not started because another program was changing packages; done when that ends
        self.outside_banner = make_outside_banner("Space to free and software sources are read when it ends, and changes from this page wait until then.", self._outside_ended)
        content.append(self.outside_banner)
        self.refresh_button = LabeledButton("Refresh", "view-refresh-symbolic"); self.refresh_button.connect("clicked", lambda *_a: self.load()); self.header_action = self.refresh_button
        self.pending = make_page_banner("Updates are ready and will be installed the next time you restart.", "Restart and Install")
        self.pending.connect("button-clicked", lambda *_a: self._restart_and_install()); content.append(self.pending)
        self.task = TaskPanel(); content.append(self.task)

        # Firmware
        self.firmware_meta = make_insight_meta("Built-in device software")
        self.firmware_card = make_insight_card("Firmware", self.firmware_meta); content.append(self.firmware_card)
        self.firmware_note = make_caption("Reading…"); self.firmware_card.append(self.firmware_note)
        self.firmware_list = _list(); self.firmware_card.append(self.firmware_list)
        online = LabeledButton("Check Online", "network-transmit-receive-symbolic"); online.set_halign(Gtk.Align.START); online.set_tooltip_text("Downloads the latest list of firmware updates from your device makers")
        online.connect("clicked", lambda *_a: self.task.run("Checking firmware online", [firmware_refresh_step()], lambda _r: self.load())); self.firmware_card.append(online)

        # Free up space
        self.cleanup_meta = make_insight_meta("")
        self.cleanup_card = make_insight_card("Free up space", self.cleanup_meta); content.append(self.cleanup_card)
        self.cleanup_total = Gtk.Label(xalign=0); self.cleanup_total.add_css_class("metric-summary-value"); self.cleanup_card.append(self.cleanup_total)
        self.cleanup_bars = MeterList(); self.cleanup_bars.set_visible(False); self.cleanup_card.append(self.cleanup_bars)
        self.cleanup_list = _list(); self.cleanup_card.append(self.cleanup_list)
        self.cleanup_card.append(make_caption("Sizes that start with “about” are estimates. Open an item to see exactly what will be removed before you confirm."))

        # Software sources
        self.sources_card = make_insight_card("Software sources and codecs", make_insight_meta("Where software comes from"))
        content.append(self.sources_card)
        self.sources_list = _list(); self.sources_card.append(self.sources_list)
        self.sources_card.append(make_caption("RPM Fusion and the codecs come from outside Fedora; Fedora does not ship them for legal reasons."))
        self.sources_note = Gtk.Label(xalign=0, wrap=True); self.sources_note.add_css_class("status-strip"); self.sources_note.set_visible(False); self.sources_card.append(self.sources_note)
        self._codec_checking = False
        # Every source with a switch is for people who know what a repository is: folded away, so nobody turns Fedora's own off by accident.
        self.repos_list = _list()
        repos_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); repos_box.set_margin_top(8)
        repos_box.append(make_caption("Each source (repository) is a place Fedora downloads software and updates from. Turning one off keeps its installed software but stops its updates. Leave these as they are unless you know why one must change."))
        repos_box.append(self.repos_list)
        self.repos_expander = make_detail_expander("Advanced: every software source", repos_box); self.sources_card.append(self.repos_expander)

        # Fedora version
        self.release_card = make_insight_card("Fedora version", make_insight_meta(""))
        content.append(self.release_card)
        self.release_note = Gtk.Label(xalign=0, wrap=True); self.release_note.add_css_class("summary-title"); self.release_card.append(self.release_note)
        self.release_detail = make_caption("Checking asks fedoraproject.org which versions are out; nothing else is sent."); self.release_card.append(self.release_detail)
        row = Gtk.Box(spacing=8); self.release_card.append(row)
        self.release_check = LabeledButton("Check for a New Version", "network-transmit-receive-symbolic"); self.release_check.connect("clicked", lambda *_a: self._check_release()); row.append(self.release_check)
        self.release_download = LabeledButton("Download", "folder-download-symbolic"); self.release_download.add_css_class("suggested-action"); self.release_download.set_visible(False)
        self.release_download.connect("clicked", lambda *_a: self._ask_download()); row.append(self.release_download)
        self.release_spinner = Gtk.Spinner(); self.release_spinner.set_visible(False); row.append(self.release_spinner)   # turns while fedoraproject.org is asked
        self.task.on_finished = lambda _result: self._refresh_pending()
        self.loading = LoadingBody(content, self.task, (2, 4, 4, 2))   # grey cards hold the page's place until its first figures arrive

    # ---- loading --------------------------------------------------------------------------
    def set_active(self, active: bool) -> None:
        if active and not self._loaded: self.load()
        if active: self._refresh_pending()

    def _outside_ended(self) -> None:
        if self._held or self._loaded: self.load()   # only what was held back or already shown; a page never opened stays unread

    def load(self) -> None:
        found = CHANGES.outside()
        if found is not None:   # reading now would only wait behind it: the banner says so, and the read is done when it ends
            self._held = True; self.outside_banner.show_change(found, None); self.on_held(); return
        self._held = False
        self._loaded = True; self.refresh_button.set_sensitive(False)
        self.firmware_note.set_label("Reading…"); self.cleanup_total.set_label("Measuring…")
        def work():
            def safe(read, fallback):
                try: return read()
                except Exception: return fallback
            firmware = safe(firmware_updates, ([], "Firmware information could not be read."))
            cleanup = safe(cleanup_items, []); sources = safe(software_sources, SoftwareSources())
            GLib.idle_add(self._show, firmware, cleanup, sources)
        threading.Thread(target=work, daemon=True).start()

    def _show(self, firmware, cleanup: list[CleanupItem], sources: SoftwareSources) -> bool:
        self.refresh_button.set_sensitive(True); self.loading.done()
        self.last_firmware = list(firmware[0]); self.last_cleanup = list(cleanup)
        self._show_firmware(*firmware); self._show_cleanup(cleanup); self._show_sources(sources)
        self.release_card.get_first_child().get_last_child().set_label(f"Fedora {sources.fedora}" if sources.fedora else "")
        if not self._new_release: self.release_note.set_label(f"You have Fedora {sources.fedora}." if sources.fedora else "Fedora version unknown.")
        self._refresh_pending(); self.on_loaded()
        return GLib.SOURCE_REMOVE

    def _refresh_pending(self) -> None:
        self.pending.set_revealed(offline_pending())

    # ---- firmware -------------------------------------------------------------------------
    def _show_firmware(self, updates: list[FirmwareUpdate], note: str) -> None:
        _clear(self.firmware_list); self.firmware_list.set_visible(bool(updates))
        self.firmware_note.set_label(note or f"{plural(len(updates), 'firmware update')} from your device makers. Firmware is the software built into parts such as the main board, drives and docks.")
        self.firmware_meta.set_label(f"{len(updates)} available" if updates else "Built-in device software")
        for update in updates:
            row = Adw.ExpanderRow(title=update.name, subtitle=f"{update.current} → {update.available}" + (f" · {update.summary}" if update.summary else ""))
            if update.needs_reboot:
                badge = Gtk.Label(label="Restart", valign=Gtk.Align.CENTER); badge.add_css_class("update-badge"); badge.add_css_class("badge-restart"); row.add_suffix(badge)
            row.add_suffix(_button("Install", lambda update=update: self._ask_firmware(update), True))
            notes = Gtk.Label(label=update.notes or "No release notes.", xalign=0, wrap=True); notes.add_css_class("metric-detail")
            notes.set_margin_top(8); notes.set_margin_bottom(8); notes.set_margin_start(12); notes.set_margin_end(12); row.add_row(notes)
            self.firmware_list.append(row)

    def _ask_firmware(self, update: FirmwareUpdate) -> None:
        problem = power_problem()
        if problem: notice(self, "Plug in the computer first", problem); return
        body = (f"{update.name} goes from {update.current} to {update.available}. The firmware comes from the device's maker, through Fedora's "
                "firmware service (fwupd). You may be asked for your password. "
                + ("It finishes during the next restart: keep the computer plugged in and do not turn it off while it restarts." if update.needs_reboot else "Keep the computer plugged in until it finishes."))
        confirm(self, f"Install firmware for {update.name}?", body, "Install",
                lambda: self.task.run(f"Installing firmware for {update.name}", [firmware_install_step(update)], lambda _r: self.load(),
                                      "firmware.log", restart_when=lambda result: result.ok and update.needs_reboot), destructive=True, require=KEEP_POWER)

    # ---- cleanup --------------------------------------------------------------------------
    def _show_cleanup(self, items: list[CleanupItem]) -> None:
        _clear(self.cleanup_list); self.cleanup_list.set_visible(bool(items))
        total = sum(item.size or 0 for item in items)
        self._total_text = f"About {format_bytes(total)} can be freed" if items else "Nothing to clean up"
        self.cleanup_total.set_label(self._total_text)
        self.cleanup_meta.set_label(f"{len(items)} item{'s' if len(items) != 1 else ''}" if items else "")
        sized = sorted((item for item in items if item.size), key=lambda item: item.size, reverse=True)
        self.cleanup_bars.set_visible(len(sized) > 1)  # with two or more, show at a glance which one frees the most
        if len(sized) > 1:
            self.cleanup_bars.set_rows([(item.title, item.size / sized[0].size, format_bytes(item.size), f"{item.title}: {format_bytes(item.size)}") for item in sized])
        for item in items:
            size = ("about " if item.estimate else "") + format_bytes(item.size) if item.size else "size unknown"
            row = Adw.ExpanderRow(title=item.title, subtitle=f"{size} · {item.detail}"); row.set_subtitle_lines(3)
            row.add_suffix(_button("Remove…", lambda item=item: self._ask_cleanup(item)))
            # Every item opens to say exactly what happens: what goes (where it can be listed) and the command that runs.
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            body.set_margin_top(10); body.set_margin_bottom(10); body.set_margin_start(12); body.set_margin_end(12)
            if item.items:
                heading = Gtk.Label(label=f"What will be removed ({len(item.items)})", xalign=0); heading.add_css_class("metric-label"); body.append(heading)
                listing = Gtk.Label(label=", ".join(item.items), xalign=0, wrap=True, selectable=True); listing.add_css_class("metric-detail"); body.append(listing)
            heading = Gtk.Label(label="Technical details: the command that runs", xalign=0); heading.add_css_class("metric-label"); body.append(heading)
            for step in item.steps:
                admin = step.command[:1] == ("pkexec",)
                command = Gtk.Label(label=" ".join(step.command[1:] if admin else step.command) + ("   (you will be asked for your password)" if admin else ""),
                                    xalign=0, wrap=True, selectable=True); command.add_css_class("monospace"); command.add_css_class("metric-detail"); body.append(command)
            if item.caution:
                caution = Gtk.Label(label=item.caution, xalign=0, wrap=True); caution.add_css_class("metric-detail"); body.append(caution)
            row.add_row(body)
            self.cleanup_list.append(row)

    def _ask_cleanup(self, item: CleanupItem) -> None:
        if refuse_if_busy(self): return
        if item.packages:  # ask dnf first exactly what this removal would take, and refuse surprises
            self.cleanup_total.set_label("Checking what would be removed…")
            def work():
                try: preview = removal_preview(list(item.packages), allow=("kernel*",) if item.key == "kernels" else ())
                except Exception: preview = RemovalPreview((), "", "Could not check what would be removed, so nothing was changed. Try again.")
                GLib.idle_add(self._confirm_cleanup, item, preview)
            threading.Thread(target=work, daemon=True).start(); return
        self._confirm_cleanup(item, None)

    def _confirm_cleanup(self, item: CleanupItem, preview) -> bool:
        if preview is not None:
            extra = [package for package in preview.packages if package not in item.packages]
            if preview.problem or extra:
                self.cleanup_total.set_label("Not removed: " + (preview.problem or f"this would also remove {', '.join(extra[:6])}, which you may need. Nothing was changed."))
                return GLib.SOURCE_REMOVE
            self.cleanup_total.set_label(self._total_text)
        listed = (" It removes: " + ", ".join(item.items[:12]) + (f" and {len(item.items) - 12} more." if len(item.items) > 12 else ".")) if item.items else ""
        label = item.steps[0].label if len(item.steps) == 1 else item.steps[0].label.split(" (")[0]  # two steps (yours, system-wide): one question
        password = " You will be asked for your password." if any(step.command[:1] == ("pkexec",) for step in item.steps) else ""
        confirm(self, f"{label}?", f"{item.detail}{listed} This cannot be undone from here.{password}{offline_note(item.steps)}", label.split()[0],
                lambda: self.task.run(running_title(label), held_to(item.steps, preview), lambda _r: self.load(), "cleanup.log"), destructive=True)
        return GLib.SOURCE_REMOVE

    # ---- sources and codecs -----------------------------------------------------------------
    def _status_row(self, title: str, subtitle: str, ok: bool, action: str | None = None, callback=None, sensitive: bool = True) -> Adw.ActionRow:
        row = Adw.ActionRow(title=esc(title), subtitle=esc(subtitle)); row.set_subtitle_lines(3)
        icon = Gtk.Image.new_from_icon_name("object-select-symbolic" if ok else "dialog-information-symbolic"); icon.add_css_class("health-good" if ok else "health-unknown"); row.add_prefix(icon)
        if action and callback:
            button = _button(action, callback); button.set_sensitive(sensitive); row.add_suffix(button)
        return row

    def _show_sources(self, sources: SoftwareSources) -> None:
        self._sources = sources; _clear(self.sources_list); _clear(self.repos_list)
        # Fedora itself ships two narrow RPM Fusion repositories (NVIDIA driver, Steam); they do not provide the codecs.
        partial = not sources.rpmfusion and any(repo.id.startswith("rpmfusion-") for repo in sources.repositories)
        self.sources_list.append(self._status_row("RPM Fusion", "On: extra software Fedora cannot include, such as codecs and some drivers." if sources.rpmfusion
                                                  else ("Partly on: only the NVIDIA driver and Steam sources that Fedora sets up. The full RPM Fusion sources, needed for codecs, are off." if partial
                                                        else "Off. Turn it on to install video codecs and some drivers; it adds two software sources run by the RPM Fusion project."),
                                                  sources.rpmfusion, None if sources.rpmfusion else "Turn On", self._ask_rpmfusion, bool(sources.fedora)))
        if sources.flathub_system and sources.flathub_filtered: flathub = ("Limited: Fedora shows only part of Flathub's apps.", False, "Show All Apps")
        elif sources.flathub_system or sources.flathub_user: flathub = ("On: every Flathub app is available.", True, None)
        else: flathub = ("Off. Flathub is the largest source of apps for Linux.", False, "Add Flathub")
        self.sources_list.append(self._status_row("Flathub", flathub[0], flathub[1], flathub[2], self._ask_flathub))
        hardware = {"intel": "Intel", "amd": "AMD", "nvidia": "NVIDIA"}
        gpus = " and ".join(hardware[vendor] for vendor in sources.gpu_vendors) or "this computer's"
        if sources.full_ffmpeg and sources.hardware_video: codecs = ("Installed: this computer plays the common video and audio formats, and the graphics chip decodes video.", True, None)
        else: codecs = (("Limited: only open video and audio formats play. " if not sources.full_ffmpeg else "")
                        + ("" if sources.hardware_video else f"Video decoding by the {gpus} graphics chip is not installed, so videos use more battery. ")
                        + ("" if sources.rpmfusion else "Turn on RPM Fusion first."), False, "Install")
        self.sources_list.append(self._status_row("Multimedia codecs", codecs[0].strip(), codecs[1], codecs[2], self._ask_codecs, sources.rpmfusion))
        for repo in sources.repositories:
            row = Adw.ActionRow(title=esc(repo.name), subtitle=esc(f"{repo.group} · {repo.id}")); row.set_title_lines(1)
            switch = Gtk.Switch(active=repo.enabled, valign=Gtk.Align.CENTER); switch.update_property([Gtk.AccessibleProperty.LABEL], [f"{repo.name} enabled"])
            switch.connect("state-set", self._repo_toggled, repo); row.add_suffix(switch); row.set_activatable_widget(switch)
            self.repos_list.append(row)

    def _repo_toggled(self, switch: Gtk.Switch, state: bool, repo: Repository) -> bool:
        if state == repo.enabled: return False
        def revert(): switch.handler_block_by_func(self._repo_toggled); switch.set_active(repo.enabled); switch.handler_unblock_by_func(self._repo_toggled)
        GLib.idle_add(lambda: (revert(), GLib.SOURCE_REMOVE)[1])  # the switch moves only once the change is made
        body = (f"{repo.name} will be used for installs and updates." if state else f"Software already installed from {repo.name} stays, but it gets no more updates from there.")
        if state and any(word in repo.id for word in ("testing", "rawhide")):
            body += " This is a test source: its packages are not finished and can break the system, and turning it off again later does not bring the stable versions back. Leave it off unless you are testing Fedora on purpose."
        if not state and repo.id in ("fedora", "updates"):
            body += " This is one of Fedora's own sources: with it off, Fedora stops receiving security fixes and bug fixes, and installing software can fail. Keep it on unless you know why it must be off."
        try: step = repository_step(repo, state)
        except ValueError as error: notice(self, f"{repo.name} was not changed", f"{str(error)[0].upper()}{str(error)[1:]}."); return True
        confirm(self, f"{'Turn on' if state else 'Turn off'} {repo.name}?", body + " You will be asked for your password.", "Turn On" if state else "Turn Off",
                lambda: self.task.run(f"{'Turning on' if state else 'Turning off'} {repo.name}", [step], lambda _r: self.load(), "sources.log"))
        return True

    def _ask_rpmfusion(self) -> None:
        """Download RPM Fusion's two setup packages and ask dnf what installing them would do (no password), then confirm.
        The administrator step checks the downloaded files against the keys Fedora itself ships for RPM Fusion before
        anything is installed, so a changed or forged file is refused (verified_install)."""
        version = self._sources.fedora if self._sources else 0
        self.sources_note.set_label("Getting RPM Fusion's setup packages and checking what installing them would do…"); self.sources_note.set_visible(True)
        def work() -> None:
            from px_center.app_update import update_folder
            from px_center.update_installer import plan_preview
            keys_missing = not all(path.is_file() for path in rpmfusion_keys(version).values())
            keys_plan = plan_preview(["dnf5", "install", "--refresh", "--assumeno", "distribution-gpg-keys"]) if keys_missing else ()
            files = download_rpmfusion(version, update_folder() / "rpmfusion")
            plan = plan_preview(["dnf5", "install", "--refresh", "--assumeno", *map(str, files.values())]) if isinstance(files, dict) else ()
            GLib.idle_add(self._confirm_rpmfusion, version, files, plan, keys_missing, keys_plan)
        threading.Thread(target=work, daemon=True).start()

    def _confirm_rpmfusion(self, version: int, files, plan, keys_missing: bool, keys_plan) -> bool:
        self.sources_note.set_visible(False)
        problem = files if isinstance(files, str) else ("" if plan else "What installing RPM Fusion's setup packages would do could not be read. Nothing was changed.")
        if not problem and keys_missing and not keys_plan: problem = "Fedora's copy of RPM Fusion's keys (distribution-gpg-keys) could not be found. Nothing was changed."
        if problem: notice(self, "RPM Fusion was not turned on", problem); return GLib.SOURCE_REMOVE
        steps = ([exact(keys_package_step(), keys_plan)] if keys_missing else []) + [rpmfusion_step(version, files, plan)]
        confirm(self, "Turn on RPM Fusion?", "RPM Fusion is a community source of extra software that Fedora cannot include, such as video codecs and some drivers. "
                "Turning it on adds it as a place to get software and updates; nothing else is installed yet.\n\n"
                f"Its two setup packages for Fedora {version} were downloaded from mirrors.rpmfusion.org. Before they are installed, they are checked "
                "against RPM Fusion's signing keys as Fedora itself ships them" + (" (Fedora's package of those keys is installed first)" if keys_missing else "")
                + "; a file that does not match is refused. Everything from RPM Fusion afterwards is checked against the same keys. You will be asked for your password."
                + offline_note(steps), "Turn On",
                lambda: self.task.run("Turning on RPM Fusion", steps, lambda _r: self.load(), "sources.log"))
        return GLib.SOURCE_REMOVE

    def _ask_flathub(self) -> None:
        steps = flathub_steps(self._sources) if self._sources else []
        if not steps: return
        confirm(self, steps[0].label + "?", "Flathub is the largest source of apps for Linux. After this, all of its apps appear in the Software app. You may be asked for your password.",
                "Add Flathub" if steps[0].label == "Add Flathub" else "Show All Apps",
                lambda: self.task.run(running_title(steps[0].label), steps, lambda _r: self.load(), "sources.log"))

    def _ask_codecs(self) -> None:
        """This step may swap packages, so dnf is asked first exactly what it would do; it is offered only when nothing unexpected goes away."""
        if not self._sources or self._codec_checking: return
        if refuse_if_busy(self): return
        self._codec_checking = True; sources = self._sources
        self.sources_note.set_label("Checking what installing the codecs would change… Nothing is installed yet."); self.sources_note.set_visible(True)
        def work():
            try: preview = codec_preview(sources)
            except Exception: preview = CodecPreview(problem="Could not check what installing the codecs would change, so nothing was changed. Try again.")
            GLib.idle_add(self._confirm_codecs, sources, preview)
        threading.Thread(target=work, daemon=True).start()

    def _confirm_codecs(self, sources: SoftwareSources, preview: CodecPreview) -> bool:
        self._codec_checking = False
        if preview.problem or preview.nothing:
            self.sources_note.set_label(("Not installed: " if preview.problem else "") + preview.summary); self.sources_note.set_visible(True)
            if preview.nothing: self.load()
            return GLib.SOURCE_REMOVE
        self.sources_note.set_visible(False)
        steps = [exact(step, preview.plan) for step in codec_steps(sources)]   # runs only if dnf would still do what is shown
        confirm(self, "Install multimedia codecs?", "Lets this computer play more video and audio formats, and lets the graphics chip do the video work so playback uses less battery.\n\n"
                + preview.summary + "\n\nYou will be asked for your password." + (f"\n\n{preview.warning}" if preview.warning else ""), "Install",
                lambda: self.task.run("Installing multimedia codecs", steps, lambda _r: self.load(), "codecs.log"))
        return GLib.SOURCE_REMOVE

    # ---- Fedora version ---------------------------------------------------------------------
    def _check_release(self) -> None:
        self.release_check.set_sensitive(False); self.release_note.set_label("Asking fedoraproject.org…")
        self.release_spinner.set_visible(True); self.release_spinner.start()
        threading.Thread(target=lambda: GLib.idle_add(self._show_release, check_new_release()), daemon=True).start()

    def check_release_quietly(self) -> None:
        """The opt-in check at opening: ask fedoraproject.org once, without touching the page's buttons."""
        def work():
            latest = check_new_release(); current = fedora_release()
            GLib.idle_add(self._quiet_release, latest, current)
        threading.Thread(target=work, daemon=True).start()

    def _quiet_release(self, latest: int | None, current: int) -> bool:
        if latest is None or not current: return GLib.SOURCE_REMOVE
        self.latest_release = latest if latest > current else None; self.on_loaded()
        if self._sources is not None and self.release_check.get_sensitive(): self._show_release(latest)
        return GLib.SOURCE_REMOVE

    def _show_release(self, latest: int | None) -> bool:
        self.release_check.set_sensitive(True)
        self.release_spinner.stop(); self.release_spinner.set_visible(False)
        current = self._sources.fedora if self._sources else 0
        if latest is None:
            self.release_note.set_label("Could not reach fedoraproject.org. Check the connection and try again."); return GLib.SOURCE_REMOVE
        if current: self.latest_release = latest if latest > current else None; self.on_loaded()
        if latest > current:
            self._new_release = current + 1  # one version at a time is the supported path
            self.release_note.set_label(f"Fedora {latest} is available. You have Fedora {current}.")
            self.release_detail.set_label(f"Upgrading goes to Fedora {self._new_release}" + (" first; repeat for later versions." if latest > current + 1 else ".")
                                          + " Install all updates and back up your files first. The download can be several gigabytes; nothing changes until you restart to upgrade.")
            self.release_download.set_label(f"Download Fedora {self._new_release}"); self.release_download.set_visible(True)
        else:
            self.release_note.set_label(f"Fedora {current} is the newest version."); self.release_download.set_visible(False)
        return GLib.SOURCE_REMOVE

    def _ask_download(self) -> None:
        version = self._new_release
        if not version: return
        confirm(self, f"Download Fedora {version}?", f"Downloads every package for Fedora {version} and checks that they fit together; this can take a long time and several gigabytes. "
                "Nothing changes until you choose Restart and Install in the banner at the top of this page. You will be asked for your password.\n\n"
                "A new Fedora version replaces the whole system. Back up your important files before you install it.", "Download",
                lambda: self.task.run(f"Downloading Fedora {version}", [upgrade_download_step(version)], lambda _r: self._refresh_pending(), "fedora-upgrade.log"))

    def _restart_and_install(self) -> None:
        problem = power_problem()
        if problem: notice(self, "Plug in the computer first", problem); return
        confirm(self, "Restart and install now?", "The computer restarts, installs the updates or the new Fedora version, then starts normally. "
                "Save your work first, keep it plugged in and do not turn it off; a Fedora version upgrade can take half an hour or more.",
                "Restart and Install", lambda: self.task.run("Restarting to install", [offline_reboot_step()], None, "offline.log"), destructive=True, require=BACKED_UP)
