"""Settings: this version and its updates, attention thresholds, the background recorder and notifications, top bar and desktop widgets, and data."""
from __future__ import annotations

import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from px_center.activity_recorder import ActivityServiceManager
from px_center.activity_store import RETENTION_DAYS, ActivityStore
from px_center.notifications import CATEGORIES
from px_center.design_system import make_page_header, ListCard, PAGE_SIDE_MARGIN, make_page_container, esc, make_caption
from px_center.network_usage import state_directory
from px_center.settings import CHOICES, LIMITS, load_settings, settings_path, update_settings
from px_center.shell_extension import ExtensionStatus, ShellExtensionManager

# name -> (title, how it looks in the top bar)
PANEL_TITLES = {"cpu": ("CPU", "CPU 12%"), "memory": ("Memory", "MEM 33%"), "temperature": ("CPU temperature", "58°C"), "download": ("Download speed", "↓1.2M"),
                "upload": ("Upload speed", "↑90K"), "session": ("Internet used this session", "⇅1.4G"), "battery": ("Battery", "99%"), "power": ("Power use", "9.5W"), "storage": ("Main drive used", "DISK 43%"),
                "load": ("System load", "LOAD 1.2")}
SHELL_PACES = (1, 2, 5)   # seconds between readings offered for the top bar and widgets
SHELL_PACES_TITLES = ("Every second", "Every 2 seconds", "Every 5 seconds")
WIDGET_SIZES = ("Hidden", "Small", "Large")   # the choices for each desktop widget, in this order


def widget_size(settings, name: str) -> int:
    """0 hidden, 1 small, 2 large: how one desktop widget is saved."""
    if name not in settings.desktop_widgets: return 0
    return 1 if name in settings.desktop_widgets_small else 2


def widget_choice(settings, name: str, size: int) -> dict:
    """The two saved lists after one widget is set to hidden (0), small (1) or large (2); the other widgets stay as they are."""
    shown = set(settings.desktop_widgets) - {name} if size == 0 else set(settings.desktop_widgets) | {name}
    small = set(settings.desktop_widgets_small) | {name} if size == 1 else set(settings.desktop_widgets_small) - {name}
    return {"desktop_widgets": tuple(key for key in CHOICES["desktop_widgets"] if key in shown),
            "desktop_widgets_small": tuple(key for key in CHOICES["desktop_widgets_small"] if key in small)}


WIDGET_TITLES = {"cpu": "CPU", "memory": "Memory", "network": "Download and upload", "battery": "Battery", "storage": "Main drive", "temperature": "CPU temperature", "system": "System: uptime and load",
                 "apps": "Busiest app: what is using the processor most", "gpu": "Graphics card", "wifi": "Wi-Fi: network and signal",
                 "updates": "Updates waiting"}


class SettingsView(Gtk.ScrolledWindow):
    def __init__(self, recorder: ActivityServiceManager | None = None, extension: ShellExtensionManager | None = None, remote=None) -> None:
        super().__init__(vexpand=True); self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.recorder = recorder or ActivityServiceManager(); self.extension = extension or ShellExtensionManager(); self._syncing = False
        from px_center.remote_status import RemoteService
        self.remote = remote or RemoteService()
        container = make_page_container(); self.set_child(container)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(28); content.set_margin_bottom(32); content.set_margin_start(PAGE_SIDE_MARGIN); content.set_margin_end(PAGE_SIDE_MARGIN); container.set_child(content)
        content.append(make_page_header("Settings", "Choose when the Dashboard asks for your attention, whether PX-CENTER keeps watch while it is closed, and what shows in the top bar and on your desktop."))
        from px_center.version_card import VersionCard
        self.version_card = VersionCard(); content.append(self.version_card)
        settings = load_settings()

        thresholds = ListCard(title="Attention thresholds", description="The Dashboard lists an item when a reading crosses one of these.")
        self.storage = self._spin("Main drive is this full", "Percent of the drive in use", "storage_attention_percent", settings.storage_attention_percent)
        self.battery = self._spin("Battery health is below", "Percent of the original capacity it still holds", "battery_health_attention_percent", settings.battery_health_attention_percent)
        self.wifi = self._spin("Data allowance is nearly used at", "Percent of a tracked network's cycle allowance", "wifi_near_percent", settings.wifi_near_percent)
        for row in (self.storage, self.battery, self.wifi): thresholds.add(row)
        content.append(thresholds)

        notifications = ListCard(title="Notifications",
                                             description="What PX-CENTER tells you about. Each one is kept on the Notifications page. While the app is closed, only the drive, "
                                                         "service, drive-health and security-update ones can arrive, and only with background recording on (below).")
        self.notify_rows: dict[str, Adw.SwitchRow] = {}
        for _category, (label, _icon, field, _repeat) in CATEGORIES.items():
            row = Adw.SwitchRow(title=label, active=getattr(settings, field))
            row.connect("notify::active", lambda current, _p, field=field: self._save(**{field: current.get_active()})); notifications.add(row); self.notify_rows[field] = row
        self.notify_desktop = Adw.SwitchRow(title="Show on the desktop too", subtitle="Off: notifications only appear in the app's own list.", active=settings.notify_desktop)
        self.notify_desktop.connect("notify::active", lambda row, _p: self._save(notify_desktop=row.get_active())); notifications.add(self.notify_desktop)
        self.quiet_hours = Adw.SwitchRow(title="Quiet hours", subtitle="Between these hours notifications are listed but not shown on the desktop, except a drive that is failing.", active=settings.quiet_hours)
        self.quiet_hours.connect("notify::active", lambda row, _p: self._save(quiet_hours=row.get_active())); notifications.add(self.quiet_hours)
        self.quiet_from = self._spin("Quiet from", "Hour of the day, 0 to 23", "quiet_from", settings.quiet_from)
        self.quiet_to = self._spin("Quiet until", "Hour of the day, 0 to 23", "quiet_to", settings.quiet_to)
        notifications.add(self.quiet_from); notifications.add(self.quiet_to)
        content.append(notifications)

        opening = ListCard(title="When the app opens")
        from px_center import self_start
        self.open_at_login = Adw.SwitchRow(title="Open PX-CENTER when you log in", active=self_start.is_on(),
                                           subtitle="Recommended: its readings, history and reminders are there from the start.")
        self.open_at_login.connect("notify::active", self._toggle_login); opening.add(self.open_at_login)
        self.startup_checks = Adw.SwitchRow(title="Check updates, startup time and errors", active=settings.startup_checks,
                                            subtitle="Fills the Dashboard's Quick look once. Uses update data already on this computer; nothing is downloaded or installed.")
        self.startup_checks.connect("notify::active", lambda row, _p: self._save(startup_checks=row.get_active())); opening.add(self.startup_checks)
        self.check_new_fedora = Adw.SwitchRow(title="Check for a new Fedora version", active=settings.check_new_fedora,
                                              subtitle="Asks fedoraproject.org which versions are out, and shows a reminder on the Dashboard. This contacts the internet; nothing else is sent.")
        self.check_new_fedora.connect("notify::active", lambda row, _p: self._save(check_new_fedora=row.get_active())); opening.add(self.check_new_fedora)
        # The first-run window: what Fedora keeps for the person to allow (processor power, system messages) and the top bar extension.
        self.setup_ask = Adw.SwitchRow(title="Say when a permission is missing", active=not settings.setup_never_ask,
                                       subtitle="A small window lists what this app is not allowed to read yet, with one button to allow it all.")
        self.setup_ask.connect("notify::active", lambda row, _p: self._save(setup_never_ask=not row.get_active())); opening.add(self.setup_ask)
        check = Adw.ActionRow(title="Permissions and top bar", subtitle="See now what is missing, and allow it.")
        check_button = Gtk.Button(label="Check Now", valign=Gtk.Align.CENTER)
        check_button.connect("clicked", lambda button: button.get_root().get_application()._offer_setup(button.get_root(), forced=True))
        check.add_suffix(check_button); opening.add(check)
        content.append(opening)

        background = ListCard(title="Background activity",
                                          description="Off by default. When on, a small service of this app records CPU and memory every 10 seconds into the Dashboard's history, even while this window is closed, and can send notifications (drive nearly full, failed service, drive problem, security updates). It runs only for you, needs no administrator rights, and never contacts a network.")
        self.recording = Adw.SwitchRow(title="Record activity in the background", subtitle="Fills the Dashboard's 24-hour and 7-day history")
        self.recording.connect("notify::active", self._recording_changed); background.add(self.recording)
        self.recorder_state = Gtk.Label(xalign=0, wrap=True); self.recorder_state.add_css_class("insight-meta"); self.recorder_state.set_margin_top(6)
        content.append(background); content.append(self.recorder_state)

        shell = ListCard(title="Top bar and desktop widgets",
                                     description="Live figures in GNOME's top bar and as widgets on your desktop, behind your windows. They come from a small GNOME Shell extension that reads local files every few seconds and never contacts a network.")
        self.extension_row = Adw.ActionRow(title="GNOME Shell extension", subtitle="Checking…"); self.extension_row.set_subtitle_lines(3)
        self.extension_button = Gtk.Button(label="Install", valign=Gtk.Align.CENTER); self.extension_button.add_css_class("suggested-action"); self.extension_button.set_visible(False)
        self.extension_button.connect("clicked", self._install_extension); self.extension_row.add_suffix(self.extension_button); shell.add(self.extension_row)
        self.panel_switch = Adw.SwitchRow(title="Show figures in the top bar", subtitle="Click them for the rest and to open the app", active=settings.panel_indicator)
        self.panel_switch.connect("notify::active", lambda row, _p: self._save(panel_indicator=row.get_active())); shell.add(self.panel_switch)
        def choice(title_text: str, subtitle: str, options: tuple[str, ...], selected: int, save) -> Adw.ComboRow:
            row = Adw.ComboRow(title=title_text, subtitle=subtitle, model=Gtk.StringList.new(list(options)), selected=selected)
            row.connect("notify::selected", lambda combo, _p: save(combo.get_selected())); shell.add(row); return row
        self.position_row = choice("Place in the top bar", "Where the figures sit", ("Left", "Middle", "Right"), settings.panel_position,
                                   lambda index: self._save(panel_position=index))
        self.pace_row = choice("Update speed", "Faster is livelier; slower is easier on the battery", SHELL_PACES_TITLES, SHELL_PACES.index(settings.shell_interval) if settings.shell_interval in SHELL_PACES else 1,
                               lambda index: self._save(shell_interval=SHELL_PACES[index]))
        self.degrees_row = choice("Temperature", "In the top bar and on the widgets; the app's pages keep °C", ("Celsius (°C)", "Fahrenheit (°F)"), int(settings.shell_fahrenheit),
                                  lambda index: self._save(shell_fahrenheit=bool(index)))
        self.speed_row = choice("Network speed", "Internet plans are sold in bits; the app's pages keep bytes",
                                ("Bytes (MB/s)", "Bits (Mbit/s)"),
                                int(settings.shell_bits), lambda index: self._save(shell_bits=bool(index)))
        content.append(shell)
        panel = ListCard(title="Figures in the top bar",
                                     description="Choose what the top bar shows. The bar is small, so each figure is written as short as it can be; the full details are in its menu. You can also choose them from that menu.")
        self.panel_switches: dict[str, Adw.SwitchRow] = {}
        for name in CHOICES["panel_items"]:
            title_text, sample = PANEL_TITLES[name]
            row = Adw.SwitchRow(title=title_text, subtitle=f"Looks like {sample}", active=name in settings.panel_items)
            row.connect("notify::active", self._panel_toggled, name)
            panel.add(row); self.panel_switches[name] = row
        content.append(panel)
        phone = ListCard(title="This computer on your phone",
                                     description="Lets your own phone read a few figures from this computer (processor, memory, temperature, drive, battery, what needs attention) "
                                                 "while you are away, as a home-screen widget. It works only through Tailscale, the private network between your own devices: nothing is "
                                                 "opened to your Wi-Fi or to the internet, and nothing on this computer can be changed through it.")
        self.phone_switch = Adw.SwitchRow(title="Let my phone read this computer's status", subtitle="Checking…")
        self.phone_switch.set_subtitle_lines(4); self.phone_switch.connect("notify::active", self._phone_toggled); phone.add(self.phone_switch)
        self.phone_row = Adw.ActionRow(title="Widget for iPhone", subtitle="Uses the free app Scriptable. Copy the script here, paste it into a new script in Scriptable, then add a Scriptable widget to the home screen and choose that script. The script only reads this computer's figures; it never downloads or runs code. To get an improved widget later, copy and paste it again.")
        self.phone_row.set_subtitle_lines(5)
        self.phone_copy = Gtk.Button(label="Copy Script", valign=Gtk.Align.CENTER); self.phone_copy.connect("clicked", self._copy_phone_script); self.phone_row.add_suffix(self.phone_copy); phone.add(self.phone_row)
        self.phone_key_row = Adw.ActionRow(title="Make a new key", subtitle="The address your phone uses holds a secret key. A new key stops the old address at once: use it if the phone is lost, then copy the script again.")
        self.phone_key_row.set_subtitle_lines(4)
        self.phone_key = Gtk.Button(label="New Key…", valign=Gtk.Align.CENTER); self.phone_key.connect("clicked", self._ask_new_phone_key); self.phone_key_row.add_suffix(self.phone_key); phone.add(self.phone_key_row)
        content.append(phone); self._phone_setting = False; self._phone_host = None
        widgets = ListCard(title="Desktop widgets",
                                       description="Choose which widgets show on the desktop and at which size. Drag a widget to move it, click it to open its page, right-click it to switch its size. Tidy Widgets in the top bar menu lines them up again.")
        self.widget_rows: dict[str, Adw.ComboRow] = {}
        for name in CHOICES["desktop_widgets"]:
            row = Adw.ComboRow(title=WIDGET_TITLES[name], model=Gtk.StringList.new(list(WIDGET_SIZES)), selected=widget_size(settings, name))
            row.connect("notify::selected", self._widget_chosen, name)
            widgets.add(row); self.widget_rows[name] = row
        content.append(widgets)

        data = ListCard(title="Your data", description="Everything stays on this computer, readable only by you.")
        for title_text, path in (("Settings", settings_path()), ("Activity history", state_directory() / "activity.sqlite3"),
                                 ("Network usage (only if tracking is on)", state_directory() / "wifi-usage.sqlite3")):
            row = Adw.ActionRow(title=esc(title_text), subtitle=esc(path)); row.set_subtitle_selectable(True); data.add(row)
        self.clear_row = Adw.ActionRow(title="Delete saved activity history", subtitle=f"CPU and memory history, kept for {RETENTION_DAYS} days. Network usage history is kept separately and is not deleted here.")
        clear = Gtk.Button(label="Delete…", valign=Gtk.Align.CENTER); clear.add_css_class("destructive-action"); clear.connect("clicked", self._ask_clear)
        self.clear_row.add_suffix(clear); data.add(self.clear_row)
        content.append(data)
        self.toasts = Adw.ToastOverlay(); self.toasts.set_child(Gtk.Box()); content.append(self.toasts)
        # One long page became five tabs, each opening on a large title that says what it holds.
        sections = (
            ("general", "General", "preferences-system-symbolic", "This version and its updates, what happens when the app opens, and what it does while closed.",
             (self.version_card, opening, background, self.recorder_state)),
            ("alerts", "Alerts", "preferences-system-notifications-symbolic", "When the Dashboard asks for your attention, and which notifications you get.",
             (thresholds, notifications)),
            ("topbar", "Top Bar & Widgets", "view-grid-symbolic", "Live figures in GNOME's top bar and as widgets on your desktop.", (shell, panel, widgets)),
            ("phone", "Phone", "phone-symbolic", "See this computer's status from your phone, over your own Tailscale network.", (phone,)),
            ("data", "Your Data", "drive-harddisk-symbolic", "What PX-CENTER keeps on this computer, and deleting it.", (data,)),
        )
        self.sections = Adw.ViewStack(); self.sections.set_vhomogeneous(False)   # a short tab is short, not as tall as the longest
        for name, title, icon, about, cards in sections:
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
            heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            big = Gtk.Label(label=title, xalign=0); big.add_css_class("settings-section-title"); heading.append(big)
            heading.append(make_caption(about)); page.append(heading)
            for card in cards: content.remove(card); page.append(card)
            self.sections.add_titled_with_icon(page, name, title.split(" &")[0], icon)   # the tab's name short ("Top Bar"), the title in full
        switcher = Adw.InlineViewSwitcher(stack=self.sections, display_mode=Adw.InlineViewSwitcherDisplayMode.BOTH, halign=Gtk.Align.START)
        switcher.add_css_class("settings-tabs")
        content.remove(self.toasts); content.append(switcher); content.append(self.sections); content.append(self.toasts)
        self._watch_settings()

    def _toggle_login(self, row: Adw.SwitchRow, _pspec=None) -> None:
        from px_center import self_start
        if self._syncing: return
        wanted = row.get_active(); done = self_start.turn_on() if wanted else self_start.turn_off()
        if not done:   # the switch shows what is true, and says why it did not change
            self._syncing = True; row.set_active(self_start.is_on()); self._syncing = False
            self.toasts.add_toast(Adw.Toast(title="PX-CENTER's launcher was not found, so it cannot open at login." if wanted else "The startup entry could not be removed.", timeout=6))

    def _spin(self, title: str, subtitle: str, key: str, value: int) -> Adw.SpinRow:
        low, high = LIMITS[key]
        row = Adw.SpinRow.new_with_range(low, high, 1); row.set_title(title); row.set_subtitle(subtitle); row.set_value(value)
        row.connect("notify::value", lambda current, _p: self._save_later(key, int(current.get_value())))
        return row

    def _save_later(self, key: str, value: int) -> None:
        """Holding an arrow changes the number many times a second: save once it settles."""
        if self._syncing: return
        self._pending = {**getattr(self, "_pending", {}), key: value}
        if getattr(self, "_pending_source", None): GLib.source_remove(self._pending_source)
        def flush():
            self._pending_source = None; changes, self._pending = self._pending, {}
            self._save(**changes); return GLib.SOURCE_REMOVE
        self._pending_source = GLib.timeout_add(500, flush)

    def _save(self, **changes) -> None:
        if not self._syncing: update_settings(**changes)

    # ---- background recorder ------------------------------------------------------
    def set_active(self, active: bool) -> None:
        if active:
            self._read_recorder(); self._read_extension(); self._read_phone(); self._sync_choices()

    def _widget_chosen(self, row: Adw.ComboRow, _param, name: str) -> None:
        """Change only this widget in what is saved now, so a change made meanwhile from the desktop or the top bar is kept."""
        if self._syncing: return
        self._save(**widget_choice(load_settings(), name, row.get_selected()))

    def _panel_toggled(self, row: Adw.SwitchRow, _param, name: str) -> None:
        """Change only this figure in what is saved now, so a change made meanwhile from the top bar menu is kept."""
        if self._syncing: return
        current = load_settings().panel_items
        chosen = set(current) | {name} if row.get_active() else set(current) - {name}
        self._save(panel_items=tuple(key for key in CHOICES["panel_items"] if key in chosen))

    def _watch_settings(self) -> None:
        """The top bar menu writes the same file: follow it while this page exists."""
        from gi.repository import Gio
        folder = settings_path().parent
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._monitor = Gio.File.new_for_path(str(folder)).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
        except Exception:
            self._monitor = None; return
        def changed(_monitor, file, other, _event):
            if any(item is not None and item.get_basename() == "settings.json" for item in (file, other)): GLib.idle_add(lambda: (self._sync_choices(), GLib.SOURCE_REMOVE)[1])
        self._monitor.connect("changed", changed)

    def _sync_choices(self) -> None:
        """The top bar menu can change the widgets too; show what is saved now."""
        settings = load_settings(); self._syncing = True
        self.panel_switch.set_active(settings.panel_indicator)
        for name, row in self.widget_rows.items(): row.set_selected(widget_size(settings, name))
        for name, row in self.panel_switches.items(): row.set_active(name in settings.panel_items)
        self._syncing = False

    # ---- this computer on the phone --------------------------------------------------
    def _read_phone(self) -> None:
        def work():
            from px_center import remote_status
            address = remote_status.tailscale_address(); name = remote_status.tailscale_name() if address else None
            GLib.idle_add(self._show_phone, self.remote.active(), address, name)
        threading.Thread(target=work, daemon=True).start()

    def _show_phone(self, active: bool, address: str | None, name: str | None) -> bool:
        self._phone_host = name or address
        self._phone_setting = True; self.phone_switch.set_active(active); self._phone_setting = False
        self.phone_switch.set_sensitive(address is not None or active)
        if address is None: text = "Tailscale is not running on this computer (not installed, signed out, or stopped). Set it up first; this cannot work without it."
        elif active: text = f"On. Your devices on Tailscale can read it at {self._phone_host}. Install Tailscale on the phone with the same account."
        else: text = "Off. Nothing is listening."
        self.phone_switch.set_subtitle(text)
        for row in (self.phone_row, self.phone_key_row): row.set_sensitive(active and address is not None)
        return GLib.SOURCE_REMOVE

    def _phone_toggled(self, row: Adw.SwitchRow, _property: object) -> None:
        if self._phone_setting: return
        wanted = row.get_active(); row.set_sensitive(False)
        def work():
            try: self.remote.enable() if wanted else self.remote.disable()
            except Exception: pass
            GLib.idle_add(self._read_phone)
        threading.Thread(target=work, daemon=True).start()

    def _copy_phone_script(self, *_args: object) -> None:
        from px_center import remote_status
        token = remote_status.read_token(create=True)
        if not self._phone_host or not token: self.toasts.add_toast(Adw.Toast(title="The address is not known yet. Check that Tailscale is running, then try again.", timeout=6)); return
        self.get_clipboard().set(remote_status.phone_script(self._phone_host, token))
        self.toasts.add_toast(Adw.Toast(title="Script copied. Send it to your phone only in a way you trust: it holds the key to the address.", timeout=8))

    def _ask_new_phone_key(self, *_args: object) -> None:
        from px_center.task_panel import confirm
        def renew():
            from px_center import remote_status
            remote_status.new_token(); GLib.timeout_add(3000, lambda: (self._read_phone(), False)[1])   # the running service notices the new key by itself within seconds
            self.toasts.add_toast(Adw.Toast(title="New key made. The widget on your phone stops working until you copy the script again.", timeout=8))
        confirm(self, "Make a new key?", "The address your phone uses stops working at once. Copy the script again and replace the one in Scriptable.", "Make New Key", renew, destructive=True)

    # ---- GNOME Shell extension -------------------------------------------------------
    def _read_extension(self) -> None:
        threading.Thread(target=lambda: GLib.idle_add(self._show_extension, self.extension.status()), daemon=True).start()

    def _show_extension(self, status: ExtensionStatus) -> bool:
        self.extension_row.set_subtitle(status.summary); self._extensions_off = status.extensions_off and status.can_start and status.installed
        if not status.can_start: label = None   # nothing to press where it cannot run: the line says why
        elif not status.installed: label = "Install"
        elif not status.up_to_date: label = "Update"
        elif status.extensions_off: label = "Turn Extensions On"
        else: label = "Turn On" if not status.enabled else None
        self.extension_button.set_visible(label is not None)
        if label: self.extension_button.set_label(label); self.extension_button.set_sensitive(True)
        return GLib.SOURCE_REMOVE

    def _install_extension(self, button: Gtk.Button) -> None:
        button.set_sensitive(False); switch_on = getattr(self, "_extensions_off", False)
        def work():
            try: done = self.extension.turn_extensions_on() if switch_on else self.extension.install()
            except Exception: done = False  # for example the drive is full: the button comes back with a message
            GLib.idle_add(self._extension_done, done, switch_on)
        threading.Thread(target=work, daemon=True).start()

    def _extension_done(self, done: bool, switched_on: bool = False) -> bool:
        if switched_on: text = "Extensions are on. Log out and back in to see the top bar figures." if done else "Extensions could not be turned on from here."
        else: text = "Extension ready. Log out and back in to see it." if done else "The extension could not be set up. Check that the drive is not full, then try again."
        self.toasts.add_toast(Adw.Toast(title=text, timeout=6))
        self._read_extension(); return GLib.SOURCE_REMOVE

    def _read_recorder(self) -> None:
        def work():
            try: self.recorder.repair()  # the app moved or Python was upgraded: keep the unit pointing at the right place
            except Exception: pass
            GLib.idle_add(self._show_recorder, self.recorder.active())
        threading.Thread(target=work, daemon=True).start()

    def _show_recorder(self, active: bool) -> bool:
        self._syncing = True; self.recording.set_active(active); self._syncing = False
        pass  # the notification switches stay usable either way: the app's own list works without the recorder
        self.recorder_state.set_label("The background recorder is running." if active else "The background recorder is off; history is saved only while the Dashboard is open, and no notifications are sent.")
        return GLib.SOURCE_REMOVE

    def _recording_changed(self, row: Adw.SwitchRow, _param) -> None:
        if self._syncing: return
        wanted = row.get_active()
        def work():
            done = self.recorder.enable() if wanted else self.recorder.disable()
            GLib.idle_add(self._recorder_done, wanted, done)
        threading.Thread(target=work, daemon=True).start()

    def _recorder_done(self, wanted: bool, done: bool) -> bool:
        if not done: self.toasts.add_toast(Adw.Toast(title="Could not " + ("start" if wanted else "stop") + " the background recorder."))
        self._read_recorder(); return GLib.SOURCE_REMOVE

    # ---- data -------------------------------------------------------------------------
    def _ask_clear(self, *_args) -> None:
        dialog = Adw.AlertDialog(heading="Delete saved activity history?", body="The CPU and memory history behind the Dashboard's 24-hour and 7-day views is deleted. This cannot be undone.")
        dialog.add_response("cancel", "Cancel"); dialog.add_response("delete", "Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE); dialog.set_default_response("cancel"); dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, response: self._clear() if response == "delete" else None)
        dialog.present(self.get_root())

    def _clear(self) -> None:
        try:
            store = ActivityStore()
            try:
                removed = store.connection.execute("DELETE FROM minutes").rowcount; store.connection.commit()
            finally:
                store.close()
        except Exception:
            self.toasts.add_toast(Adw.Toast(title="The history could not be deleted. Close other PX-CENTER windows and try again.", timeout=6)); return
        self.toasts.add_toast(Adw.Toast(title=f"Deleted {removed} minute{'s' if removed != 1 else ''} of activity history."))
