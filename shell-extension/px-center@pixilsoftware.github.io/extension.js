// PX-CENTER for GNOME Shell: live figures in the top bar and as widgets on the desktop.
// What shows is chosen in PX-CENTER → Settings (settings.json); widget positions are kept
// in the app's state folder. Everything is read locally every 2 seconds while shown.
import Cairo from 'cairo';
import Clutter from 'gi://Clutter';
import GdkPixbuf from 'gi://GdkPixbuf';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

import {Sampler, arrangeCards, chartTone, compact, describe, largeCardsFit, nearestCell, snapCards} from './readings.js';

const APP_ID = 'io.github.pixilsoftware.PXCenter';
const POSITIONS = ['left', 'center', 'right'];   // panel_position in settings.json is an index into this
// The widest text each top bar figure usually has. Room for it is kept, so the bar does not shift every time a number
// gains or loses a digit; a rarer, wider value (100%) still fits, it just takes its extra room for that moment.
const WIDEST = {cpu: '99%', memory: '99%', temperature: '99°C', download: '↓999K', upload: '↑999K', session: '⇅99.9G', battery: '99%', power: '9.5W', storage: '99%', load: '9.9'};
const ORDER = ['cpu', 'memory', 'network', 'battery', 'storage', 'temperature', 'system', 'apps', 'gpu', 'wifi', 'updates'];
// The page of the app that a click on each widget opens.
const PAGES = {cpu: 'performance', memory: 'performance', network: 'network', battery: 'hardware', storage: 'storage', temperature: 'sensors',
    system: 'dashboard', apps: 'performance', gpu: 'performance', wifi: 'network', updates: 'updates'};
const FILES = ['extension.js', 'metadata.json', 'readings.js', 'stylesheet.css', 'LICENSE-phosphor.txt', 'icon-apps-symbolic.svg', 'icon-battery-symbolic.svg', 'icon-cpu-symbolic.svg', 'icon-gauge-symbolic.svg', 'icon-gpu-symbolic.svg', 'icon-memory-symbolic.svg', 'icon-network-symbolic.svg', 'icon-storage-symbolic.svg', 'icon-system-symbolic.svg', 'icon-temperature-symbolic.svg', 'icon-updates-symbolic.svg', 'icon-warning-symbolic.svg', 'icon-wifi-symbolic.svg'];   // every file of this extension, in this order for its fingerprint
const ONE_COLUMN_MAX = 4;   // the most large widgets in one column; more start another column
// Each widget's own icon (a Phosphor icon shipped beside this file, see glyph()) and colour (red, green, blue); its chart and icon chip use it. WARN marks a figure that needs attention.
const LOOK = {
    cpu: {icon: 'cpu', color: [0.04, 0.52, 1.00]},
    memory: {icon: 'memory', color: [0.75, 0.35, 0.95]},
    network: {icon: 'network', color: [0.19, 0.82, 0.35]},
    battery: {icon: 'battery', color: [0.39, 0.85, 0.42]},
    storage: {icon: 'storage', color: [1.00, 0.62, 0.04]},
    temperature: {icon: 'temperature', color: [1.00, 0.42, 0.21]},
    system: {icon: 'system', color: [0.39, 0.82, 1.00]},
    apps: {icon: 'apps', color: [0.45, 0.43, 0.96]},
    gpu: {icon: 'gpu', color: [0.95, 0.36, 0.62]},
    wifi: {icon: 'wifi', color: [0.20, 0.67, 0.96]},
    updates: {icon: 'updates', color: [0.96, 0.72, 0.10]},
};
// The icons are Phosphor's (MIT, see LICENSE-phosphor.txt), shipped beside this file as icon-NAME-symbolic.svg so they look
// the same as the app's own and need nothing installed. ICON_FOLDER is set when the extension is enabled.
let ICON_FOLDER = null;
function glyph(name) {
    return ICON_FOLDER ? Gio.FileIcon.new(Gio.File.new_for_path(GLib.build_filenamev([ICON_FOLDER, `icon-${name}-symbolic.svg`]))) : null;
}
const POWER_MODES = {'power-saver': 'Power Saver', balanced: 'Balanced', performance: 'Performance'};
const WARN = [1.00, 0.27, 0.23];
// The app's own colours for a chart: green fine, orange worth a look, red act now, and one calm colour for a plain figure.
const TONES = {good: [0.10, 0.62, 0.44], warn: [0.79, 0.52, 0.00], bad: [0.93, 0.20, 0.23]};
const NEUTRAL = [0.51, 0.63, 0.76];
const toneColor = chart => TONES[chartTone(chart)] ?? NEUTRAL;
const DETAIL_LINES = 2;   // every card keeps room for this many small lines
const BLUR_WIDTH = 40;   // the wallpaper is shrunk to this many pixels across to blur it; smaller is blurrier
const PANEL_ORDER = ['cpu', 'memory', 'temperature', 'download', 'upload', 'session', 'battery', 'power', 'storage', 'load'];
// What the top bar can show: its name in the menu, the short name written before its number in the bar (none where the
// number says what it is: 58°C, ↓1.2M, 9W), its small icon (only the battery, which everyone knows) and the reading it needs.
const PANEL = {
    cpu: {title: 'CPU', label: 'CPU', icon: null, needs: 'cpu-basic'},
    memory: {title: 'Memory', label: 'MEM', icon: null, needs: 'memory'},
    temperature: {title: 'Temperature', label: null, icon: null, needs: 'temperature'},
    download: {title: 'Download speed', label: null, icon: null, needs: 'network'},
    upload: {title: 'Upload speed', label: null, icon: null, needs: 'network'},
    session: {title: 'Internet this session', label: null, icon: null, needs: 'network'},
    battery: {title: 'Battery', label: null, icon: 'battery', needs: 'battery'},
    power: {title: 'Power use', label: null, icon: null, needs: 'battery'},
    storage: {title: 'Main drive', label: 'DISK', icon: null, needs: 'storage'},
    load: {title: 'System load', label: 'LOAD', icon: null, needs: 'system'},
};
const DEFAULTS = {panel_indicator: true, panel_items: ['cpu', 'memory'], desktop_widgets: ['cpu', 'memory', 'network'],
    panel_position: 2, shell_interval: 2, shell_fahrenheit: false, shell_bits: false, desktop_widgets_small: []};

const configDir = () => GLib.build_filenamev([GLib.get_user_config_dir(), 'px-center']);
const settingsPath = () => GLib.build_filenamev([configDir(), 'settings.json']);
const stateDir = () => GLib.build_filenamev([GLib.get_user_state_dir(), 'px-center']);
const positionsPath = () => GLib.build_filenamev([GLib.get_user_state_dir(), 'px-center', 'widgets.json']);

function readJson(path) {
    try {
        const [ok, bytes] = GLib.file_get_contents(path);
        const value = ok ? JSON.parse(new TextDecoder().decode(bytes)) : null;
        return value && typeof value === 'object' ? value : {};
    } catch {
        return {};
    }
}

function writeJson(path, value) {
    const folder = GLib.path_get_dirname(path);
    GLib.mkdir_with_parents(folder, 0o700); GLib.chmod(folder, 0o700);   // mkdir leaves a folder that was already there as it was
    // Written in one step and created private (0600): never readable by others, never seen half written.
    GLib.file_set_contents_full(path, new TextEncoder().encode(JSON.stringify(value, null, 2)), GLib.FileSetContentsFlags.CONSISTENT, 0o600);
}

// A fingerprint of this extension's files. GNOME Shell reads an extension's code once per login, so the fingerprint taken
// when this file was loaded tells the app whether a copy updated since then is running yet (it is not, until the next login).
function fingerprint(folder) {
    const sum = new GLib.Checksum(GLib.ChecksumType.MD5);
    for (const name of FILES) {
        try {
            const [ok, bytes] = GLib.file_get_contents(GLib.build_filenamev([folder, name]));
            if (ok) { sum.update(new TextEncoder().encode(name)); sum.update(bytes); }
        } catch { /* a missing file simply does not count */ }
    }
    return sum.get_string();
}
const LOADED = fingerprint(GLib.path_get_dirname(GLib.filename_from_uri(import.meta.url)[0]));

// How many notifications in the app's notification center are unread, and the newest one's title.
function unreadNotifications() {
    const items = readJson(GLib.build_filenamev([stateDir(), 'notifications.json'])).items;
    const unread = Array.isArray(items) ? items.filter(item => item && typeof item === 'object' && !item.read && typeof item.title === 'string') : [];
    return {count: unread.length, title: unread.length ? unread[unread.length - 1].title : ''};
}

// The last update check the app made, in a few numbers (the app writes them; nothing is checked from here).
function updatesSummary() {
    const raw = readJson(GLib.build_filenamev([stateDir(), 'updates.json']));
    return typeof raw.checked_at === 'string' && Number.isInteger(raw.total) && raw.total >= 0
        ? {checked_at: raw.checked_at, total: raw.total, security: Number.isInteger(raw.security) ? raw.security : 0} : null;
}

// The Wi-Fi network and its signal, from NetworkManager: the same source the system's own Wi-Fi menu uses.
// It is only started when a Wi-Fi figure is shown, and loaded with care: a system without NetworkManager simply has none.
class Wifi {
    constructor() {
        this._client = null; this._NM = null; this._cancellable = new Gio.Cancellable();
        import('gi://NM').then(module => {
            if (this._cancellable.is_cancelled()) return;
            this._NM = module.default;
            this._NM.Client.new_async(this._cancellable, (_source, result) => {
                try { this._client = this._NM.Client.new_finish(result); } catch (error) { /* no NetworkManager running */ }
            });
        }).catch(() => { this.failed = true; });
    }

    read() {
        if (this.failed) return {missing: true};
        if (!this._client) return null;   // still starting
        const device = this._client.get_devices().find(item => item.get_device_type() === this._NM.DeviceType.WIFI);
        if (!device) return {missing: true};
        const point = device.get_active_access_point();
        if (!point) return {name: null};
        const ssid = point.get_ssid();
        return {name: ssid ? this._NM.utils_ssid_to_utf8(ssid.get_data()) : 'Hidden network', strength: point.get_strength(),
            megahertz: point.get_frequency(), kilobits: device.get_bitrate()};
    }

    destroy() { this._cancellable.cancel(); this._client = null; }
}

// The system's power modes (power saver, balanced, performance), from the same service the system's own menu uses.
class PowerModes {
    constructor(onChange) {
        this._proxy = null; this._cancellable = new Gio.Cancellable();
        Gio.DBusProxy.new_for_bus(Gio.BusType.SYSTEM, Gio.DBusProxyFlags.NONE, null, 'net.hadess.PowerProfiles', '/net/hadess/PowerProfiles',
            'net.hadess.PowerProfiles', this._cancellable, (_source, result) => {
                try {
                    this._proxy = Gio.DBusProxy.new_for_bus_finish(result);
                    this._changedId = this._proxy.connect('g-properties-changed', () => onChange());
                    onChange();
                } catch (error) { /* no such service: the menu simply has no power mode row */ }
            });
    }

    get active() { return this._proxy?.get_cached_property('ActiveProfile')?.unpack() ?? null; }

    get names() {
        const profiles = this._proxy?.get_cached_property('Profiles')?.recursiveUnpack() ?? [];
        return profiles.map(profile => profile.Profile).filter(name => name in POWER_MODES);
    }

    choose(name) {
        if (!this._proxy || !(name in POWER_MODES)) return;
        this._proxy.call('org.freedesktop.DBus.Properties.Set', new GLib.Variant('(ssv)', ['net.hadess.PowerProfiles', 'ActiveProfile', new GLib.Variant('s', name)]),
            Gio.DBusCallFlags.NONE, -1, null, (proxy, result) => {
                try { proxy.call_finish(result); } catch (error) { logError(error, 'PX-CENTER: could not change the power mode'); }
            });
    }

    destroy() {
        this._cancellable.cancel();
        if (this._proxy && this._changedId) this._proxy.disconnect(this._changedId);
        this._proxy = null;
    }
}

export function loadChoices() {
    const raw = readJson(settingsPath());
    const indicator = typeof raw.panel_indicator === 'boolean' ? raw.panel_indicator : DEFAULTS.panel_indicator;
    const widgets = Array.isArray(raw.desktop_widgets)
        ? [...new Set(raw.desktop_widgets.filter(name => ORDER.includes(name)))] : DEFAULTS.desktop_widgets;
    const panel = Array.isArray(raw.panel_items) ? PANEL_ORDER.filter(name => raw.panel_items.includes(name)) : DEFAULTS.panel_items;
    const whole = (value, low, high, fallback) => Number.isInteger(value) && value >= low && value <= high ? value : fallback;
    const small = Array.isArray(raw.desktop_widgets_small) ? ORDER.filter(name => raw.desktop_widgets_small.includes(name)) : DEFAULTS.desktop_widgets_small;
    return {indicator, widgets, panel, small,
        position: POSITIONS[whole(raw.panel_position, 0, 2, DEFAULTS.panel_position)],
        interval: whole(raw.shell_interval, 1, 5, DEFAULTS.shell_interval),
        fahrenheit: raw.shell_fahrenheit === true, bits: raw.shell_bits === true};
}

// Open the app: its main window, one of its launcher actions ("mini"), or straight on one page.
function launch(action = null, page = null, more = '') {
    const app = Gio.DesktopAppInfo.new(`${APP_ID}.desktop`);
    if (!app) { Main.notify('PX-CENTER', 'The app launcher is not installed.'); return; }
    const context = global.create_app_launch_context(0, -1);
    try {
        if (action) app.launch_action(action, context);
        else if (page) Gio.AppInfo.create_from_commandline(`${app.get_executable()} --page=${page}${more}`, 'PX-CENTER', Gio.AppInfoCreateFlags.NONE).launch([], context);
        else app.launch([], context);
    } catch (error) { logError(error, 'PX-CENTER: could not open the app'); }
}

// The top bar: the figures the person chose, each as short as it can be, and a menu with everything.
const Indicator = GObject.registerClass(
class Indicator extends PanelMenu.Button {
    _init(extension) {
        super._init(0.5, 'PX-CENTER');
        this._extension = extension;
        const line = new St.BoxLayout({style_class: 'panel-status-menu-box mfc-panel-line'});
        // A small dot that shows while the app's notification center has something unread.
        this._dot = new St.Widget({style_class: 'mfc-panel-dot', y_align: Clutter.ActorAlign.CENTER, visible: false});
        this._box = new St.BoxLayout({style_class: 'mfc-panel'});
        line.add_child(this._dot); line.add_child(this._box);
        this.add_child(line);
        this._items = {}; this._shown = null;
        this._syncing = false;   // only a person's click saves: updating a switch from code also emits "toggled"
        this.menu.box.add_style_class_name('mfc-menu');
        this._attention = new PopupMenu.PopupImageMenuItem('', glyph('warning'), {style_class: 'mfc-menu-attention'});
        this._attention.connect('activate', () => launch(null, 'notifications'));
        this._attention.visible = false; this.menu.addMenuItem(this._attention);
        this._rows = {};
        for (const key of ORDER) {
            const item = new PopupMenu.PopupBaseMenuItem({reactive: false, style_class: 'mfc-menu-row'});
            const [red, green, blue] = LOOK[key].color.map(part => Math.round(part * 255));
            const chip = new St.Bin({style_class: 'mfc-widget-chip', style: `background-color: rgb(${red}, ${green}, ${blue});`, y_align: Clutter.ActorAlign.CENTER,
                child: new St.Icon({gicon: glyph(LOOK[key].icon), style_class: 'mfc-widget-icon'})});
            const words = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, x_expand: true, y_align: Clutter.ActorAlign.CENTER});
            const title = new St.Label({style_class: 'mfc-menu-title'}), detail = new St.Label({style_class: 'mfc-menu-detail'});
            words.add_child(title); words.add_child(detail);
            const value = new St.Label({style_class: 'mfc-menu-value', y_align: Clutter.ActorAlign.CENTER});
            item.add_child(chip); item.add_child(words); item.add_child(value);
            this._rows[key] = {title, detail, value}; this.menu.addMenuItem(item);
        }
        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        // Choosing what the top bar shows, right where it shows. The menu stays open so several can be changed at once.
        const chooser = new PopupMenu.PopupSubMenuMenuItem('Show in the top bar');
        this._panelSwitches = {};
        for (const key of PANEL_ORDER) {
            const item = new PopupMenu.PopupSwitchMenuItem(PANEL[key].title, false);
            item.activate = () => { if (item._switch.mapped) item.toggle(); };
            item.connect('toggled', (_item, state) => { if (!this._syncing) this._extension.setPanelItem(key, state); });
            chooser.menu.addMenuItem(item); this._panelSwitches[key] = item;
        }
        this.menu.addMenuItem(chooser);
        // Power mode, right here: the same three choices as the system's own menu. Hidden where the system has none.
        this._powerMenu = new PopupMenu.PopupSubMenuMenuItem('Power mode'); this._powerMenu.visible = false; this._powerItems = {};
        for (const [name, title] of Object.entries(POWER_MODES)) {
            const item = new PopupMenu.PopupMenuItem(title);
            item.connect('activate', () => this._power.choose(name));
            this._powerMenu.menu.addMenuItem(item); this._powerItems[name] = item;
        }
        this.menu.addMenuItem(this._powerMenu);
        this._power = new PowerModes(() => this._showPower());
        this.connect('destroy', () => this._power.destroy());
        this._widgetsSwitch = new PopupMenu.PopupSwitchMenuItem('Desktop widgets', false);
        this._widgetsSwitch.connect('toggled', (_item, state) => { if (!this._syncing) this._extension.setWidgetsShown(state); });
        this.menu.addMenuItem(this._widgetsSwitch);
        this._tidy = this.menu.addAction('Tidy Widgets', () => this._extension.tidyWidgets());
        this.menu.addAction('Check for Updates', () => launch(null, 'updates', ' --check-updates'));
        this.menu.connect('open-state-changed', (_menu, open) => { if (open) this._extension._tick(); });  // fill every row at once
        this.menu.addAction('Open PX-CENTER', () => launch());
        this.setItems([]);
    }

    _showPower() {
        const names = this._power.names, active = this._power.active;
        this._powerMenu.visible = names.length > 1 && active in POWER_MODES;
        if (!this._powerMenu.visible) return;
        this._powerMenu.label.text = `Power mode: ${POWER_MODES[active]}`;
        for (const [name, item] of Object.entries(this._powerItems)) {
            item.visible = names.includes(name);
            item.setOrnament(name === active ? PopupMenu.Ornament.CHECK : PopupMenu.Ornament.NONE);
        }
    }

    // Show or hide the attention dot and the menu's first row, which opens the app's Notifications page.
    setAttention({count, title}) {
        this._dot.visible = count > 0; this._attention.visible = count > 0;
        this._attention.label.text = count > 1 ? `${title}  ·  and ${count - 1} more` : title;
        this._attentionCount = count;
    }

    // Put the chosen figures in the bar: a short, dimmer name where the number alone would not say what it is.
    setItems(keys) {
        this._syncing = true;
        for (const [key, item] of Object.entries(this._panelSwitches)) if (item.state !== keys.includes(key)) item.setToggleState(keys.includes(key));
        this._syncing = false;
        if (JSON.stringify(keys) === JSON.stringify(this._shown)) return;
        this._shown = [...keys]; this._items = {};
        this._box.destroy_all_children();
        // With nothing chosen the icon alone stays, so the menu can still be opened.
        if (!keys.length) this._box.add_child(new St.Icon({gicon: glyph('gauge'), style_class: 'system-status-icon'}));
        for (const key of keys) {
            const item = new St.BoxLayout({style_class: 'mfc-panel-item', y_align: Clutter.ActorAlign.CENTER});
            if (PANEL[key].icon) item.add_child(new St.Icon({gicon: glyph(PANEL[key].icon), style_class: 'mfc-panel-icon', y_align: Clutter.ActorAlign.CENTER}));
            const name = PANEL[key].label ? new St.Label({text: PANEL[key].label, y_align: Clutter.ActorAlign.CENTER, style_class: 'mfc-panel-name', opacity: 165}) : null;
            if (name) item.add_child(name);
            const label = new St.Label({text: '…', y_align: Clutter.ActorAlign.CENTER, style_class: 'mfc-panel-label'});
            item.add_child(label); this._box.add_child(item); this._items[key] = {item, label, name, roomFor: null};
        }
    }

    // Keep room for a figure's usual widest text, measured in the bar's own font, so the bar holds still.
    _keepRoom(key, entry, units) {
        const widest = key === 'temperature' && units.fahrenheit ? '199°F' : (key === 'download' || key === 'upload') && units.bits ? `${WIDEST[key]}b` : WIDEST[key];
        if (typeof widest !== 'string' || entry.roomFor === widest || !entry.label.get_stage()) return;   // a figure without a width set aside keeps its own size
        entry.label.style = null; entry.label.text = widest;
        const [, natural] = entry.label.get_preferred_width(-1);
        // The room is kept through the label's own style: forcing a size on the actor instead makes the shell stop with an error.
        entry.label.style = `min-width: ${Math.ceil(natural / St.ThemeContext.get_for_stage(global.stage).scale_factor)}px;`; entry.roomFor = widest;
    }

    // On a narrow or scaled screen the bar's side has less room than the chosen figures need: the short names go first, then
    // figures from the end of the list, so the bar never runs off the screen or squeezes its words to nothing. All of
    // them stay in the menu. Only visibility is changed here; sizing an actor by hand once stopped the whole shell.
    _fit() {
        const panel = Main.panel, side = this.container.get_parent(), entries = Object.values(this._items);
        if (!panel || !side || !entries.length) return;
        for (const entry of entries) { entry.item.visible = true; if (entry.name) entry.name.visible = true; }
        const width = actor => actor.get_preferred_width(-1)[1];
        const others = width(side) - width(this.container), center = width(panel._centerBox);
        const room = side === panel._centerBox
            ? panel.width - 2 * Math.max(width(panel._leftBox), width(panel._rightBox)) - others
            : (panel.width - center) / 2 - others;
        if (width(this.container) <= room) { this._hidden = 0; return; }
        for (const entry of entries) if (entry.name) entry.name.visible = false;
        let hidden = 0;
        for (let index = entries.length - 1; index > 0 && width(this.container) > room; index--) { entries[index].item.visible = false; hidden++; }
        this._hidden = hidden;
    }

    show(state, widgetsShown, units = {}) {
        const short = compact(state, units);
        for (const [key, entry] of Object.entries(this._items)) {
            const {item, label} = entry;
            this._keepRoom(key, entry, units);
            label.text = short[key].text;
            if (short[key].warn) item.add_style_class_name('mfc-panel-warn'); else item.remove_style_class_name('mfc-panel-warn');
        }
        this._fit();
        this.accessible_name = (this._shown.map(key => `${PANEL[key].title} ${short[key].text}`).join(', ') || 'PX-CENTER') +
            (this._attentionCount ? `, ${this._attentionCount} unread notifications` : '');
        const rows = describe(state, undefined, units);
        for (const key of ORDER) {
            const {title, value, lines} = rows[key], row = this._rows[key];
            row.title.text = title; row.value.text = value; row.detail.text = lines.join(' · '); row.detail.visible = lines.length > 0;
        }
        this._tidy.visible = widgetsShown;
        if (this._widgetsSwitch.state !== widgetsShown) {
            this._syncing = true; this._widgetsSwitch.setToggleState(widgetsShown); this._syncing = false;
        }
    }
});

// A pill: a bar with fully rounded ends.
function pill(cr, x, y, width, height) {
    const radius = height / 2;
    cr.newSubPath();
    cr.arc(x + width - radius, y + radius, radius, -Math.PI / 2, Math.PI / 2);
    cr.arc(x + radius, y + radius, radius, Math.PI / 2, 3 * Math.PI / 2);
    cr.closePath();
}

// A small smooth chart of recent readings, or a pill meter for a share of a whole, in the widget's own colour.
function drawChart(area, chart) {
    const cr = area.get_context();
    const [width, height] = area.get_surface_size();
    if (chart.meter !== undefined && chart.meter !== null) {
        const [red, green, blue] = toneColor(chart);
        const barHeight = Math.min(8, height), y = (height - barHeight) / 2;   // the small size has a slimmer chart
        pill(cr, 0, y, width, barHeight); cr.setSourceRGBA(1, 1, 1, 0.18); cr.fill();
        const filled = Math.max(barHeight, width * Math.min(1, Math.max(0, chart.meter)));
        const fill = new Cairo.LinearGradient(0, 0, filled, 0);
        fill.addColorStopRGBA(0, red, green, blue, 0.70); fill.addColorStopRGBA(1, red, green, blue, 1);
        pill(cr, 0, y, filled, barHeight); cr.setSource(fill); cr.fill();
        if (barHeight >= 8) { pill(cr, 2, y + 1, filled - 4, 3); cr.setSourceRGBA(1, 1, 1, 0.28); cr.fill(); }   // the gloss along the top
    } else if (chart.points?.length > 1) {
        const [red, green, blue] = toneColor(chart);
        const top = chart.maximum ?? Math.max(...chart.points, 1) * 1.15;
        const right = width - 5, step = right / 29, start = right - step * (chart.points.length - 1);
        const slim = height < 20;   // the small size: no room for the halo around the newest reading
        const at = (index, value) => [start + step * index, height - 2 - (height - (slim ? 4 : 7)) * Math.min(value, top) / top];
        const spots = chart.points.map((value, index) => at(index, value));
        cr.moveTo(...spots[0]);
        for (let index = 1; index < spots.length; index++) {   // a curve through the middle of each pair keeps the line smooth
            const [x0, y0] = spots[index - 1], [x1, y1] = spots[index], middle = (x0 + x1) / 2;
            cr.curveTo(middle, y0, middle, y1, x1, y1);
        }
        cr.setSourceRGB(red, green, blue); cr.setLineWidth(slim ? 1.6 : 2); cr.setLineCap(Cairo.LineCap.ROUND); cr.setLineJoin(Cairo.LineJoin.ROUND); cr.strokePreserve();
        cr.lineTo(right, height); cr.lineTo(start, height); cr.closePath();
        const fade = new Cairo.LinearGradient(0, 0, 0, height);
        fade.addColorStopRGBA(0, red, green, blue, 0.42); fade.addColorStopRGBA(1, red, green, blue, 0);
        cr.setSource(fade); cr.fill();
        const [x, y] = spots[spots.length - 1];
        if (!slim) { cr.arc(x, y, 4.5, 0, 2 * Math.PI); cr.setSourceRGBA(red, green, blue, 0.35); cr.fill(); }   // the newest reading, with a soft halo
        cr.arc(x, y, slim ? 1.8 : 2.4, 0, 2 * Math.PI); cr.setSourceRGB(1, 1, 1); cr.fill();
    }
    cr.$dispose();
}

// The blurred copy of the wallpaper that shows through the glass cards.
// St cannot blur what lies behind an actor inside rounded corners. The widgets sit directly on the wallpaper, so
// a blurred picture of it, lined up with the real one, looks the same as blurring it live and costs nothing at rest.
class Backdrop {
    constructor(onChange) {
        this.image = null;   // {uri, width, height} of the blurred picture, or null: the cards then use a plain tint
        this._onChange = onChange;
        this._background = new Gio.Settings({schema_id: 'org.gnome.desktop.background'});
        this._interface = new Gio.Settings({schema_id: 'org.gnome.desktop.interface'});
        this._ids = [[this._background, this._background.connect('changed', () => this._load())],
            [this._interface, this._interface.connect('changed::color-scheme', () => this._load())]];
        this._load();
    }

    _load() {
        this._cancellable?.cancel();
        const cancellable = this._cancellable = new Gio.Cancellable();
        const dark = this._interface.get_string('color-scheme') === 'prefer-dark';
        const uri = this._background.get_string(dark ? 'picture-uri-dark' : 'picture-uri');
        const done = image => { if (!cancellable.is_cancelled()) { this.image = image; this._onChange(); } };
        // Only a picture that fills the screen ("zoom", the default) is lined up; anything else gets the plain tint.
        if (!uri || this._background.get_string('picture-options') !== 'zoom') return void done(null);
        const file = Gio.File.new_for_uri(uri);
        file.query_info_async('time::modified,standard::size', Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_LOW, cancellable, (_file, result) => {
            try {
                const info = file.query_info_finish(result);
                const name = GLib.compute_checksum_for_string(GLib.ChecksumType.MD5, `${uri} ${info.get_attribute_uint64('time::modified')} ${info.get_size()} ${BLUR_WIDTH}`, -1);
                const folder = GLib.build_filenamev([GLib.get_user_cache_dir(), 'px-center']);
                const target = GLib.build_filenamev([folder, `glass-${name}.png`]);
                const [format, width, height] = GdkPixbuf.Pixbuf.get_file_info(target);
                if (format) return void done({uri: GLib.filename_to_uri(target, null), width, height});   // made before
                file.read_async(GLib.PRIORITY_LOW, cancellable, (_source, opened) => {
                    try {
                        // Decoding runs in a worker thread, so a large wallpaper never stalls the desktop.
                        GdkPixbuf.Pixbuf.new_from_stream_at_scale_async(file.read_finish(opened), BLUR_WIDTH * 4, -1, true, cancellable, (_stream, loaded) => {
                            try {
                                const picture = GdkPixbuf.Pixbuf.new_from_stream_finish(loaded);
                                const tiny = picture.scale_simple(BLUR_WIDTH, Math.max(1, Math.round(BLUR_WIDTH * picture.height / picture.width)), GdkPixbuf.InterpType.BILINEAR);
                                const soft = tiny.scale_simple(tiny.width * 8, tiny.height * 8, GdkPixbuf.InterpType.BILINEAR);
                                soft.saturate_and_pixelate(soft, 1.45, false);   // glass makes colours behind it a little richer
                                GLib.mkdir_with_parents(folder, 0o700);
                                Backdrop._forgetOthers(folder);
                                soft.savev(target, 'png', [], []);
                                done({uri: GLib.filename_to_uri(target, null), width: soft.width, height: soft.height});
                            } catch (error) { if (!cancellable.is_cancelled()) { logError(error, 'PX-CENTER: could not blur the wallpaper'); done(null); } }
                        });
                    } catch (error) { done(null); }
                });
            } catch (error) { done(null); }   // a wallpaper that is not a readable file (a slideshow, a missing picture): plain tint
        });
    }

    // Only the current wallpaper's blurred copy is kept.
    static _forgetOthers(folder) {
        try {
            const children = Gio.File.new_for_path(folder).enumerate_children('standard::name', Gio.FileQueryInfoFlags.NONE, null);
            for (let info = children.next_file(null); info; info = children.next_file(null))
                if (/^glass-[0-9a-f]+\.png$/.test(info.get_name())) children.get_child(info).delete(null);
        } catch (error) { /* nothing to tidy */ }
    }

    destroy() {
        this._cancellable?.cancel();
        for (const [settings, id] of this._ids) settings.disconnect(id);
        this._ids = []; this._onChange = () => {};
    }
}

// The desktop widgets: one glass card per chosen figure, behind every window. Each card is its own thing: drag one to
// move it, click it to open its page in the app, right-click it to switch between its large and small size.
class DesktopWidgets {
    constructor(choices, small = []) {
        this.keys = choices; this.small = small.filter(key => choices.includes(key));
        this.signature = JSON.stringify([this.keys, this.small]);   // what is shown and at which size; a change rebuilds the widgets
        this.onResize = () => {};   // set by the extension: the person asked for the other size of one widget
        // A bare holder: the cards are its children, each at its own place on the screen.
        this.actor = new St.Widget({accessible_name: 'PX-CENTER desktop widgets'});
        this._cards = {}; this._dragging = null;
        for (const key of choices) this._cards[key] = this._build(key, this.small.includes(key));
        // _backgroundGroup is private Shell API, but it is the only layer below every window and
        // above the wallpaper; desktop widgets cannot exist without it.
        Main.layoutManager._backgroundGroup.add_child(this.actor);
        // The cards are placed a blink later, and again whenever their size changes: their real size is only known once
        // the shell has applied this extension's style, which at login happens after they are built. Until the first
        // placing they stay unseen instead of flashing in the corner.
        this.actor.opacity = 0;
        this._monitorsId = Main.layoutManager.connect('monitors-changed', () => this._queueBackdrop());
        this._backdrop = new Backdrop(() => this._queueBackdrop());
        this._queueBackdrop();
    }

    _build(key, small) {
        // Two layers make the glass: the blurred wallpaper behind, then a lit, tinted pane holding the figures.
        const actor = new St.Widget({layout_manager: new Clutter.BinLayout(), style_class: small ? 'mfc-widget mfc-small' : 'mfc-widget', reactive: true, track_hover: true});
        const back = new St.Widget({style_class: 'mfc-glass-back', x_expand: true, y_expand: true});
        const pane = new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, style_class: 'mfc-glass', x_expand: true, y_expand: true});
        const [red, green, blue] = LOOK[key].color.map(part => Math.round(part * 255));
        const chip = new St.Bin({style_class: 'mfc-widget-chip', style: `background-color: rgb(${red}, ${green}, ${blue});`, y_align: Clutter.ActorAlign.CENTER,
            child: new St.Icon({gicon: glyph(LOOK[key].icon), style_class: 'mfc-widget-icon'})});
        // Every label starts with some text: an empty one has no height, and the card would be measured too short.
        const title = new St.Label({style_class: 'mfc-widget-title', y_align: Clutter.ActorAlign.CENTER, x_expand: true, text: '…'});
        const heading = new St.BoxLayout({style_class: 'mfc-widget-heading'});
        heading.add_child(chip); heading.add_child(title);
        const value = new St.Label({style_class: 'mfc-widget-value', text: '…'});
        const chart = new St.DrawingArea({style_class: 'mfc-widget-chart', x_expand: true});
        chart.data = {color: LOOK[key].color};
        chart.connect('repaint', area => drawChart(area, area.data));
        pane.add_child(heading); pane.add_child(value); pane.add_child(chart);
        // The small size keeps the name, the figure and a slim chart; the details are a click away.
        const lines = small ? null : new St.BoxLayout({orientation: Clutter.Orientation.VERTICAL, style_class: 'mfc-widget-lines', y_expand: true, y_align: Clutter.ActorAlign.END});
        if (lines) {
            pane.add_child(lines);
            // The detail lines exist from the start, so a card already has its final size when it is first placed.
            for (let index = 0; index < DETAIL_LINES; index++) lines.add_child(new St.Label({style_class: 'mfc-widget-detail', text: ' '}));
        }
        actor.add_child(back); actor.add_child(pane);
        this.actor.add_child(actor);
        back.connect('notify::allocation', () => this._queueBackdrop());
        actor.connect('button-press-event', (_actor, event) => this._press(key, event));
        actor.connect('motion-event', (_actor, event) => this._move(event));
        actor.connect('button-release-event', () => this._release());
        return {key, small, actor, title, value, chart, lines, back, color: LOOK[key].color};
    }

    // The monitor that holds a point, or the primary one when that monitor is gone (unplugged).
    static _monitorAt(x, y) {
        return Main.layoutManager.monitors.find(m => x >= m.x && x < m.x + m.width && y >= m.y && y < m.y + m.height) ?? Main.layoutManager.primaryMonitor;
    }

    static _size(actor) {
        const [, width] = actor.get_preferred_width(-1);
        const [, height] = actor.get_preferred_height(width);
        return [width, height];
    }

    // Keep one card wholly on the monitor it is on.
    _clamp(card, x, y) {
        const monitor = DesktopWidgets._monitorAt(x, y), [width, height] = DesktopWidgets._size(card.actor);
        return [Math.round(Math.max(monitor.x, Math.min(x, monitor.x + monitor.width - width))),
            Math.round(Math.max(monitor.y, Math.min(y, monitor.y + monitor.height - Math.min(height, monitor.height))))];
    }

    // The grid of the monitor that holds a point: equal cells from the top-left of the free area (below the top bar), one
    // small card to a cell and a large card to a block of two by two. See snapCards in readings.js.
    _grid(x, y) {
        const monitor = DesktopWidgets._monitorAt(x, y), index = Main.layoutManager.monitors.indexOf(monitor);
        const area = index >= 0 ? Main.layoutManager.getWorkAreaForMonitor(index) : monitor;
        const gap = 14 * St.ThemeContext.get_for_stage(global.stage).scale_factor, cards = Object.values(this._cards);
        const large = cards.find(card => !card.small), small = cards.find(card => card.small);
        const [cw, ch] = large ? DesktopWidgets._size(large.actor).map(side => (side + gap) / 2) : DesktopWidgets._size(small.actor).map(side => side + gap);
        return {index, x: area.x + gap, y: area.y + gap, cw, ch,
            columns: Math.max(1, Math.floor((area.width - gap) / cw)), rows: Math.max(1, Math.floor((area.height - gap) / ch))};
    }

    // Move every card onto its grid. ``first`` (the card just dropped) keeps the cell it was dropped on; the others keep
    // theirs unless it is taken. Cards are handled monitor by monitor, each by the middle of the card.
    _snap(first = null) {
        const cards = Object.values(this._cards).filter(card => card.actor.get_stage());
        if (!cards.length) return;
        const ordered = first ? [first, ...cards.filter(card => card !== first)] : cards, groups = new Map();
        for (const card of ordered) {
            const [width, height] = DesktopWidgets._size(card.actor), grid = this._grid(card.actor.x + width / 2, card.actor.y + height / 2);
            if (!groups.has(grid.index)) groups.set(grid.index, {grid, cards: []});
            groups.get(grid.index).cards.push({key: card.key, x: card.actor.x, y: card.actor.y, span: card.small ? 1 : 2});
        }
        for (const {grid, cards: group} of groups.values()) {
            const places = snapCards(group, grid);
            for (const [key, [x, y]] of Object.entries(places)) this._cards[key].actor.set_position(x, y);
        }
    }

    // Put every card where the person left it. Cards never placed by hand are arranged neatly: all of them at first
    // (top right, or where the whole group was left by an earlier version), later only the newly added ones.
    _place() {
        const saved = readJson(positionsPath()), cards = Object.values(this._cards);
        const kept = saved.cards && typeof saved.cards === 'object' ? saved.cards : {};
        const placed = cards.filter(card => Array.isArray(kept[card.key]) && kept[card.key].length === 2 && kept[card.key].every(Number.isFinite));
        const fresh = cards.filter(card => !placed.includes(card));
        for (const card of placed) card.actor.set_position(...this._clamp(card, ...kept[card.key]));
        if (!fresh.length) { this._snap(); return; }
        const primary = Main.layoutManager.primaryMonitor, gap = 14 * St.ThemeContext.get_for_stage(global.stage).scale_factor;
        const sizeOf = wanted => { const card = cards.find(item => item.small === wanted); return card ? DesktopWidgets._size(card.actor) : [0, 0]; };
        const large = sizeOf(false), small = sizeOf(true);
        const room = primary.height - Main.panel.height - 96;
        const tallest = large[1] ? Math.min(room, ONE_COLUMN_MAX * large[1] + (ONE_COLUMN_MAX - 1) * gap) : room;
        const layout = arrangeCards(fresh.map(card => ({key: card.key, small: card.small})), large, small, gap, tallest);
        let x, y;
        if (placed.length) {   // newcomers go under the cards already placed, when there is room there
            const boxes = placed.map(card => [card.actor.x, card.actor.y, ...DesktopWidgets._size(card.actor)]);
            x = Math.min(...boxes.map(box => box[0])); y = Math.max(...boxes.map(box => box[1] + box[3])) + gap;
            const monitor = DesktopWidgets._monitorAt(x, Math.max(primary.y, y - gap - 1));
            if (y + layout.height > monitor.y + monitor.height || x + layout.width > monitor.x + monitor.width) [x, y] = [NaN, NaN];
        } else {
            [x, y] = [saved.x, saved.y];
        }
        if (!Number.isFinite(x) || !Number.isFinite(y)) [x, y] = [primary.x + primary.width - layout.width - 48, primary.y + Main.panel.height + 48];
        const monitor = DesktopWidgets._monitorAt(x, y);   // the whole arrangement stays on its monitor
        x = Math.max(monitor.x, Math.min(x, monitor.x + monitor.width - layout.width));
        y = Math.max(monitor.y, Math.min(y, monitor.y + monitor.height - Math.min(layout.height, monitor.height)));
        for (const card of fresh) card.actor.set_position(Math.round(x + layout.places[card.key][0]), Math.round(y + layout.places[card.key][1]));
        this._snap();   // onto the grid, so cards arranged by the app and cards moved by hand line up with each other
    }

    // Forget where the cards were dragged and arrange them neatly again, starting where the top-left card is now.
    tidy() {
        const cards = Object.values(this._cards);
        if (!cards.length) return;
        const saved = readJson(positionsPath()); delete saved.cards;
        saved.x = Math.min(...cards.map(card => card.actor.x)); saved.y = Math.min(...cards.map(card => card.actor.y));
        try { writeJson(positionsPath(), saved); } catch (error) { logError(error, 'PX-CENTER: could not save the widget positions'); }
        this._place(); this._showBackdrop();
    }

    // The widget under a point on the screen, or null between two cards.
    _cardAt(x, y) {
        for (const [key, card] of Object.entries(this._cards)) {
            const [left, top] = card.back.get_transformed_position(), [width, height] = card.back.get_transformed_size();
            if (x >= left && x < left + width && y >= top && y < top + height) return key;
        }
        return null;
    }

    // Line each card's piece of the blurred wallpaper up with the real wallpaper behind it.
    _showBackdrop() {
        const image = this._backdrop?.image;
        const scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        for (const card of Object.values(this._cards)) {
            let style = null;
            if (image) {
                const [x, y] = card.back.get_transformed_position();
                const monitor = DesktopWidgets._monitorAt(x, y);
                const zoom = Math.max(monitor.width / image.width, monitor.height / image.height);   // the wallpaper covers the monitor, centred
                const [width, height] = [image.width * zoom, image.height * zoom];
                const px = value => `${Math.round(value / scale)}px`;
                style = `background-image: url("${image.uri}"); background-size: ${px(width)} ${px(height)}; ` +
                    `background-position: ${px(monitor.x + (monitor.width - width) / 2 - x)} ${px(monitor.y + (monitor.height - height) / 2 - y)};`;
            }
            if (card.back.style !== style) card.back.style = style;
            if (card.back.has_style_class_name('mfc-glass-plain') === Boolean(image)) {
                if (image) card.back.remove_style_class_name('mfc-glass-plain'); else card.back.add_style_class_name('mfc-glass-plain');
            }
        }
    }

    // Layout settles first: the cards' places on screen are only known after it.
    _queueBackdrop() {
        if (this._backdropId) return;
        this._backdropId = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._backdropId = 0;
            if (!this._dragging) this._place();
            this.actor.opacity = 255;
            this._showBackdrop();
            return GLib.SOURCE_REMOVE;
        });
    }

    _press(key, event) {
        const card = this._cards[key];
        if (event.get_button() === Clutter.BUTTON_SECONDARY) { this.onResize(key, !card.small); return Clutter.EVENT_STOP; }   // the other size
        if (event.get_button() !== Clutter.BUTTON_PRIMARY || this._dragging) return Clutter.EVENT_PROPAGATE;
        const [x, y] = event.get_coords();
        this._dragging = {card, pressed: [x, y], moved: false, offset: [x - card.actor.x, y - card.actor.y], grab: global.stage.grab(card.actor)};
        this.actor.set_child_above_sibling(card.actor, null);   // the card in hand passes over the others
        return Clutter.EVENT_STOP;
    }

    _move(event) {
        const drag = this._dragging;
        if (!drag) return Clutter.EVENT_PROPAGATE;
        const [x, y] = event.get_coords();
        // A press that barely moves is a click, not a drag: the card stays where it is.
        if (!drag.moved && Math.hypot(x - drag.pressed[0], y - drag.pressed[1]) < 8) return Clutter.EVENT_STOP;
        drag.moved = true;
        // The card in hand moves from cell to cell, not pixel by pixel: where it will sit is seen while it is carried.
        const [width, height] = DesktopWidgets._size(drag.card.actor), left = x - drag.offset[0], top = y - drag.offset[1];
        const grid = this._grid(left + width / 2, top + height / 2), [column, row] = nearestCell(left, top, grid, drag.card.small ? 1 : 2);
        drag.card.actor.set_position(Math.round(grid.x + column * grid.cw), Math.round(grid.y + row * grid.ch));
        this._showBackdrop();   // the glass keeps showing what is behind it while it moves
        return Clutter.EVENT_STOP;
    }

    _release() {
        const drag = this._dragging;
        if (!drag) return Clutter.EVENT_PROPAGATE;
        drag.grab.dismiss(); this._dragging = null;
        if (!drag.moved) {   // a click: open the page that shows this widget's figure in full
            launch(null, PAGES[drag.card.key]);
            return Clutter.EVENT_STOP;
        }
        this._snap(drag.card); this._showBackdrop();   // it keeps the cell it was dropped on; a card already there moves to the nearest free one
        // From the first move on, every card's place is remembered, so the others do not shuffle to fill the gap.
        const cards = Object.fromEntries(Object.values(this._cards).map(card => [card.key, [card.actor.x, card.actor.y]]));
        try { writeJson(positionsPath(), {...readJson(positionsPath()), cards}); } catch (error) { logError(error, 'PX-CENTER: could not save the widget positions'); }
        return Clutter.EVENT_STOP;
    }

    show(state, units = {}) {
        const rows = describe(state, undefined, units);
        for (const [key, card] of Object.entries(this._cards)) {
            const row = rows[key];
            card.title.text = row.title; card.value.text = card.small ? row.brief ?? row.value : row.value;
            card.chart.data = row.series ? {points: state.history[row.series], maximum: row.maximum, color: card.color}
                : {meter: row.meter, warnAbove: row.meterWarnAbove, warnBelow: row.meterWarnBelow, color: card.color};
            // A card without a chart or with one line keeps the room for them, so every card of a size is the same size.
            card.chart.opacity = Boolean(row.series) || (row.meter !== undefined && row.meter !== null) ? 255 : 0;
            card.chart.queue_repaint();
            if (!card.lines) continue;
            const labels = card.lines.get_children();
            const shown = [...row.lines, ...Array(Math.max(0, DETAIL_LINES - row.lines.length)).fill(' ')];
            shown.forEach((text, index) => {
                if (!labels[index]) { labels[index] = new St.Label({style_class: 'mfc-widget-detail'}); card.lines.add_child(labels[index]); }
                labels[index].text = text; labels[index].visible = true;
            });
            labels.slice(shown.length).forEach(label => { label.visible = false; });
        }
    }

    destroy() {
        if (this._monitorsId) Main.layoutManager.disconnect(this._monitorsId);
        this._dragging?.grab.dismiss(); this._dragging = null;
        if (this._backdropId) GLib.source_remove(this._backdropId);
        this._backdropId = 0;
        this._backdrop?.destroy(); this._backdrop = null;
        this.actor.destroy();
    }
}

// The count of internet used in this login session, kept on disk so a screen lock (which turns extensions off) does not
// reset it. A login is told apart by its session number and the computer's boot, so a new login starts from zero.
function sessionStore() {
    let boot = '';
    try { const [ok, bytes] = GLib.file_get_contents('/proc/sys/kernel/random/boot_id'); if (ok) boot = new TextDecoder().decode(bytes).trim(); } catch { /* none */ }
    const id = `${boot}/${GLib.getenv('XDG_SESSION_ID') ?? ''}`, path = GLib.build_filenamev([stateDir(), 'session-usage.json']);
    return {
        load() { const saved = readJson(path); return saved.id === id && Number.isFinite(saved.rx) ? saved : null; },
        save(session) { try { writeJson(path, {...session, id}); } catch (error) { logError(error, 'PX-CENTER: could not keep the session count'); } },
    };
}

export default class PXCenterExtension extends Extension {
    enable() {
        ICON_FOLDER = this.path;
        this._sampler = new Sampler(sessionStore());
        this._choices = null;
        // The app saves by renaming a temporary file over settings.json, so a rename counts too. Watching can fail (no inotify
        // watches left); the extension then still works and picks up settings at the next login.
        try {
            this._monitor = Gio.File.new_for_path(configDir()).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, null);
            this._monitorId = this._monitor.connect('changed', (_monitor, file, otherFile) => {
                if ([file, otherFile].some(item => item?.get_basename() === 'settings.json')) this._apply();
            });
        } catch (error) { this._monitor = null; logError(error, 'PX-CENTER: settings are not watched'); }
        // The app's state folder: say which copy of this extension is loaded, and follow the notification center.
        try { writeJson(GLib.build_filenamev([stateDir(), 'extension.json']), {loaded: LOADED}); } catch (error) { logError(error, 'PX-CENTER: could not note the loaded version'); }
        try {
            this._stateMonitor = Gio.File.new_for_path(stateDir()).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, null);
            this._stateMonitorId = this._stateMonitor.connect('changed', (_monitor, file, otherFile) => {
                if ([file, otherFile].some(item => item?.get_basename() === 'notifications.json')) this._showAttention();
                if ([file, otherFile].some(item => item?.get_basename() === 'updates.json')) this._updates = updatesSummary();
            });
        } catch (error) { this._stateMonitor = null; }
        this._updates = updatesSummary();
        this._apply();   // also starts the timer, at the pace chosen in Settings
        try { this._tick(); } catch (error) { logError(error, 'PX-CENTER: the first reading failed'); }
    }

    disable() {
        ICON_FOLDER = null;
        if (this._monitorsWatch) Main.layoutManager.disconnect(this._monitorsWatch);
        this._monitorsWatch = null;
        if (this._timer) GLib.source_remove(this._timer);
        this._timer = null; this._pace = null; this._position = null;
        if (this._monitor) { this._monitor.disconnect(this._monitorId); this._monitor.cancel(); }
        this._monitor = null;
        if (this._stateMonitor) { this._stateMonitor.disconnect(this._stateMonitorId); this._stateMonitor.cancel(); }
        this._stateMonitor = null;
        this._indicator?.destroy(); this._indicator = null;
        this._widgets?.destroy(); this._widgets = null;
        this._wifi?.destroy(); this._wifi = null; this._updates = null;
        this._sampler?.stop(); this._sampler = null; this._choices = null;
    }

    // Show what settings.json asks for; called at start and whenever the app saves settings.
    _apply() {
        let choices = loadChoices();
        const same = JSON.stringify(choices) === JSON.stringify(this._choices);
        this._choices = choices;
        if (same) return;
        if (choices.interval !== this._pace) {   // read at the chosen pace: faster is livelier, slower is easier on the battery
            if (this._timer) { GLib.source_remove(this._timer); this._timer = null; }
            this._pace = choices.interval; if (this._sampler) this._sampler.interval = choices.interval;
            this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, choices.interval, () => {
                // One failed reading must never stop the timer: an exception here would remove the source for good.
                try { this._tick(); } catch (error) { logError(error, 'PX-CENTER: a reading failed'); }
                return GLib.SOURCE_CONTINUE;
            });
        }
        if (this._indicator && choices.position !== this._position) { this._indicator.destroy(); this._indicator = null; }   // it moves to another part of the bar
        if (choices.indicator && !this._indicator) {
            const indicator = new Indicator(this); this._indicator = indicator;
            // The shell may destroy the panel (for example at logout) before disable() runs.
            indicator.connect('destroy', () => { if (this._indicator === indicator) this._indicator = null; });
            // On the right it sits before the system's own icons; on the left and in the middle, after what is already there.
            Main.panel.addToStatusArea(this.uuid, indicator, choices.position === 'right' ? 0 : -1, choices.position);
            this._position = choices.position;
        } else if (!choices.indicator && this._indicator) {
            this._indicator.destroy(); this._indicator = null;
        }
        this._indicator?.setItems(choices.panel);
        this._showAttention();
        const ordered = ORDER.filter(name => choices.widgets.includes(name));
        // On a screen too small for the large cards (a small laptop, or 200% scaling) every card is drawn small, so all of
        // them stay on the screen; the chosen sizes are kept and come back on a larger screen.
        const monitor = Main.layoutManager.primaryMonitor, scale = St.ThemeContext.get_for_stage(global.stage).scale_factor;
        const fits = !monitor || largeCardsFit(ordered.map(key => ({key, small: choices.small.includes(key)})), scale,
            [monitor.width - 96 * scale, monitor.height - Main.panel.height - 96 * scale]);
        choices = {...choices, small: fits ? choices.small : [...ordered]};
        if (!this._monitorsWatch) this._monitorsWatch = Main.layoutManager.connect('monitors-changed', () => { this._choices = null; this._apply(); });   // a new screen may change what fits
        const wanted = JSON.stringify([ordered, choices.small.filter(name => ordered.includes(name))]);
        if (wanted !== (this._widgets?.signature ?? JSON.stringify([[], []]))) {   // a change to the top bar leaves the widgets alone
            this._widgets?.destroy(); this._widgets = null;
            if (ordered.length) {
                const widgets = new DesktopWidgets(ordered, choices.small); this._widgets = widgets;
                widgets.onResize = (key, small) => this.setWidgetSmall(key, small);
                widgets.actor.connect('destroy', () => { if (this._widgets === widgets) this._widgets = null; });
            }
        }
        if (this._sampler) this._show(this._sampler.state);
    }

    _showAttention() {
        this._indicator?.setAttention(unreadNotifications());
    }

    // Add one figure to the top bar or take it out, from the menu's own switches.
    setPanelItem(key, shown) {
        const raw = readJson(settingsPath());
        const chosen = new Set(loadChoices().panel); if (shown) chosen.add(key); else chosen.delete(key);
        raw.panel_items = PANEL_ORDER.filter(name => chosen.has(name));
        try { writeJson(settingsPath(), raw); } catch (error) { logError(error, 'PX-CENTER: could not save settings'); }
        this._apply();
    }

    // Show one widget at its small or its large size (a right-click on it asks for the other one).
    setWidgetSmall(key, small) {
        const raw = readJson(settingsPath());
        const chosen = new Set(loadChoices().small); if (small) chosen.add(key); else chosen.delete(key);
        raw.desktop_widgets_small = ORDER.filter(name => chosen.has(name));
        try { writeJson(settingsPath(), raw); } catch (error) { logError(error, 'PX-CENTER: could not save settings'); }
        this._apply();
    }

    tidyWidgets() {
        this._widgets?.tidy();
    }

    setWidgetsShown(shown) {
        const raw = readJson(settingsPath()); const remembered = readJson(positionsPath());
        // The chosen widgets are remembered on disk, so turning them back on after a restart brings the same ones.
        const last = Array.isArray(remembered.lastWidgets) && remembered.lastWidgets.length ? remembered.lastWidgets : DEFAULTS.desktop_widgets;
        raw.desktop_widgets = shown ? last : [];
        if (!shown && this._choices?.widgets?.length) {
            try { writeJson(positionsPath(), {...remembered, lastWidgets: this._choices.widgets}); } catch (error) { logError(error, 'PX-CENTER: could not remember the widgets'); }
        }
        try { writeJson(settingsPath(), raw); } catch (error) { logError(error, 'PX-CENTER: could not save settings'); }
        this._apply();
    }

    _tick() {
        if (!this._indicator && !this._widgets) return;   // nothing shown: read nothing
        const wanted = new Set();
        if (this._indicator) {
            if (this._indicator.menu.isOpen) { this._wifi ??= new Wifi(); return void this._show(this._sampler.sample(null)); }  // the menu shows everything
            for (const key of this._choices?.panel ?? []) wanted.add(PANEL[key].needs);
        }
        for (const key of this._widgets?.keys ?? []) wanted.add(key);
        if (wanted.has('wifi')) this._wifi ??= new Wifi();
        this._show(this._sampler.sample(wanted));
    }

    _show(state) {
        const units = {fahrenheit: Boolean(this._choices?.fahrenheit), bits: Boolean(this._choices?.bits)};
        state.wifi = this._wifi?.read() ?? null; state.updates = this._updates ?? null;   // these two do not come from /proc
        this._indicator?.show(state, Boolean(this._widgets), units);
        this._widgets?.show(state, units);
    }
}
