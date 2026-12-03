// Live readings for the top bar and desktop widgets, read straight from /proc and /sys.
// Only cheap kernel files are read: CPU and memory counters, network byte counters, the battery
// and the CPU's own thermal zone. GPU and drive sensors are never read, so a sleeping
// graphics card or disk is not woken up. Nothing here contacts a network.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

const decoder = new TextDecoder();

export function readText(path) {
    try {
        const [ok, bytes] = GLib.file_get_contents(path);
        return ok ? decoder.decode(bytes) : null;
    } catch {
        return null;
    }
}

const GPU_MAKERS = {'0x8086': 'Intel graphics', '0x1002': 'AMD Radeon', '0x10de': 'NVIDIA'};

// The graphics cards, found once: the one that drives the screen first.
// drm: the folder holding card0, card1… (/sys/class/drm); injectable for tests.
export function findGpus(drm = '/sys/class/drm') {
    const cards = [];
    let folder;
    try { folder = GLib.Dir.open(drm, 0); } catch { return cards; }
    for (let name = folder.read_name(); name !== null; name = folder.read_name()) {
        if (!/^card\d+$/.test(name)) continue;   // not a connector such as card1-HDMI-A-1
        const path = `${drm}/${name}`, maker = (readText(`${path}/device/vendor`) ?? '').trim();
        cards.push({path, maker, name: GPU_MAKERS[maker] ?? 'Graphics card', main: (readText(`${path}/device/boot_vga`) ?? '').trim() === '1'});
    }
    return cards.sort((a, b) => Number(b.main) - Number(a.main) || a.path.localeCompare(b.path));
}

// How busy one graphics card is. Only the card that drives the screen is measured: it is awake anyway.
// A second card is only asked whether it is asleep, because measuring it would wake it up and keep it awake,
// which costs battery. before: the last reading of the same card, for cards that count idle time (Intel).
export function readGpu(card, before, now) {
    const power = (readText(`${card.path}/device/power/runtime_status`) ?? '').trim();
    const reading = {name: card.name, main: card.main, asleep: power === 'suspended', busy: null, megahertz: null, idle: null, at: now};
    if (!card.main || reading.asleep) return reading;
    const number = file => { const text = readText(file); const value = text === null ? NaN : Number(text.trim()); return Number.isFinite(value) ? value : null; };
    reading.busy = number(`${card.path}/device/gpu_busy_percent`);   // AMD says it directly
    if (reading.busy === null) {
        // Intel counts the milliseconds it spent idle (RC6): the rest of the time it was busy.
        reading.idle = number(`${card.path}/gt/gt0/rc6_residency_ms`);
        const seconds = before ? now - before.at : 0;
        if (reading.idle !== null && before?.idle !== null && before?.idle !== undefined && seconds > 0)
            reading.busy = Math.max(0, Math.min(100, 100 * (1 - (reading.idle - before.idle) / (seconds * 1000))));
        reading.megahertz = number(`${card.path}/gt/gt0/rps_act_freq_mhz`);
    }
    return reading;
}

// Where each widget goes until the person places it: columns of large cards, small cards two to a row.
// cards: [{key, small}] in order; large and small: [width, height] of the two sizes; gap: the space between cards;
// maxHeight: how tall a column may grow. Returns each card's place from the top-left corner, and the room it all takes.
// The colour of a figure, the same rule as the app: green fine, orange worth a look, red act now; a figure nobody judges
// (a rate, a share of the processor) takes one calm colour that is not a state. Returns "good", "warn", "bad" or null.
export function chartTone(chart) {
    if (chart.meter !== undefined && chart.meter !== null) {
        if (chart.warnBelow !== undefined) return chart.meter <= chart.warnBelow ? 'bad' : chart.meter <= chart.warnBelow * 2 ? 'warn' : 'good';
        if (chart.warnAbove !== undefined) return chart.meter >= chart.warnAbove ? 'bad' : chart.meter >= chart.warnAbove - 0.15 ? 'warn' : 'good';
        return null;
    }
    if (chart.maximum === 100 && chart.points?.length) {   // a percentage, or degrees on the 0–100 scale
        const last = chart.points[chart.points.length - 1];
        return last >= 90 ? 'bad' : last >= 75 ? 'warn' : 'good';
    }
    return null;
}

// Short enough for the large figure of a card: "Up 18h 11m", "Up 3d 4h".
export function shortDuration(hours) {
    if (hours === null || hours === undefined || !Number.isFinite(hours)) return null;
    const minutes = Math.round(hours * 60);
    if (minutes < 60) return `${minutes}m`;
    if (minutes < 24 * 60) return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
    return `${Math.floor(minutes / 1440)}d ${Math.floor((minutes % 1440) / 60)}h`;
}

// Whether every card fits the screen at its chosen size: when the large ones do not (a small or scaled screen), all are drawn
// small. Sizes are the cards' own sizes in the stylesheet, times the screen's scale; room is what the monitor leaves free.
export function largeCardsFit(cards, scale, room) {
    const large = [272 * scale, 176 * scale], small = [129 * scale, 82 * scale], gap = 14 * scale;
    const layout = arrangeCards(cards, large, small, gap, room[1]);
    return layout.width <= room[0] && layout.height <= room[1];
}

// ---- the grid the desktop cards sit on -------------------------------------------------------------------------------
// The desk is divided into equal cells from its top-left corner. A small card fills one cell and a large card a block of
// two by two, so cards line up with each other wherever they are put. grid: {x, y, cw, ch, columns, rows} in pixels.

// The cell whose corner is nearest to a point, kept far enough from the right and bottom edges for a card of ``span`` cells.
export function nearestCell(x, y, grid, span = 1) {
    // A large card takes only blocks that start on an even cell, so large cards always line up with each other and small
    // cards fill whole quarters of a block, never a strip between two large cards.
    const hold = (value, most) => Math.max(0, Math.min(span * Math.round(value / span), span * Math.floor(Math.max(0, most - span) / span)));
    return [hold((x - grid.x) / grid.cw, grid.columns), hold((y - grid.y) / grid.ch, grid.rows)];
}

// Give every card a place on the grid, near where it is wanted, with no two on the same cell. Cards are served in the
// order given: the first gets the cell it asks for, a later one whose cells are taken goes to the nearest free place.
// cards: [{key, x, y, span}] with x, y in pixels. Returns {key: [x, y]} in pixels.
export function snapCards(cards, grid) {
    const taken = new Set(), places = {};
    const free = (column, row, span) => {
        for (let dx = 0; dx < span; dx++) for (let dy = 0; dy < span; dy++) if (taken.has(`${column + dx},${row + dy}`)) return false;
        return true;
    };
    for (const card of cards) {
        const span = card.span ?? 1, [wantColumn, wantRow] = nearestCell(card.x, card.y, grid, span);
        let best = null;
        for (let column = 0; column <= Math.max(0, grid.columns - span); column += span) {
            for (let row = 0; row <= Math.max(0, grid.rows - span); row += span) {
                if (!free(column, row, span)) continue;
                const distance = (column - wantColumn) ** 2 + (row - wantRow) ** 2;
                if (best === null || distance < best[0]) best = [distance, column, row];
            }
        }
        const [column, row] = best ? [best[1], best[2]] : [wantColumn, wantRow];   // a desk too full for it: it overlaps rather than leaves the screen
        for (let dx = 0; dx < span; dx++) for (let dy = 0; dy < span; dy++) taken.add(`${column + dx},${row + dy}`);
        places[card.key] = [Math.round(grid.x + column * grid.cw), Math.round(grid.y + row * grid.ch)];
    }
    return places;
}

export function arrangeCards(cards, large, small, gap, maxHeight) {
    const places = {}, columnWidth = Math.max(large[0], 2 * small[0] + gap);
    const halves = [];   // the free right halves of rows that hold one small card so far; the next small card fills the first
    let column = 0, y = 0, width = 0, height = 0;
    for (const card of cards) {
        const [cardWidth, cardHeight] = card.small ? small : large;
        if (card.small && halves.length) {
            places[card.key] = halves.shift();
        } else {
            if (y > 0 && y + cardHeight > maxHeight) { column += 1; y = 0; }
            const x = column * (columnWidth + gap);
            places[card.key] = [x, y];
            if (card.small) halves.push([x + small[0] + gap, y]);
            y += cardHeight + gap;
        }
        const [x, top] = places[card.key];
        width = Math.max(width, x + cardWidth); height = Math.max(height, top + cardHeight);
    }
    return {places, width, height};
}

// How long ago a time was, in the words the widgets use.
export function agoText(iso, now = new Date()) {
    const then = new Date(iso);
    if (Number.isNaN(then.getTime())) return null;
    const days = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate()) - new Date(then.getFullYear(), then.getMonth(), then.getDate())) / 86400000);
    const clock = `${String(then.getHours()).padStart(2, '0')}:${String(then.getMinutes()).padStart(2, '0')}`;
    return days <= 0 ? `today at ${clock}` : days === 1 ? `yesterday at ${clock}` : `${days} days ago`;
}

// One process from /proc/<pid>/stat. Its name can hold spaces and brackets, so the fields are counted from the last ")".
export function parseProcStat(text) {
    const open = (text ?? '').indexOf('('), close = (text ?? '').lastIndexOf(')');
    if (open < 0 || close < open) return null;
    const rest = text.slice(close + 2).split(' ');
    const pid = Number(text.slice(0, open).trim()), parent = Number(rest[1]), ticks = Number(rest[11]) + Number(rest[12]), pages = Number(rest[21]);
    if (![pid, parent, ticks, pages].every(Number.isFinite)) return null;
    return {pid, name: text.slice(open + 1, close), parent, ticks, memory: pages * 4096};
}

// Programs that only start other programs: the session, shells, sandboxes and containers. What they start counts as its own app.
const STARTERS = new Set(['systemd', 'init', 'gnome-shell', 'gnome-session-b', 'gnome-session-i', 'plasmashell', 'kdeinit5', 'ksmserver', 'dbus-daemon', 'dbus-broker',
    'bwrap', 'flatpak-bwrap', 'conmon', 'podman', 'bash', 'zsh', 'fish', 'sh', 'sudo', 'su', 'login', 'sshd', 'tmux: server', 'screen']);
const TICKS_PER_SECOND = 100;   // the kernel's clock for process times on every common Linux build

// The apps that used the processor most between two readings of every process (maps of pid -> parseProcStat result).
// A process counts towards the app that started it: its oldest ancestor that was not started by another app.
// cpu is a share of the whole processor (every thread together), the same scale as the CPU figure.
export function busiestApps(before, after, seconds, threads, count = 3) {
    if (!before || !after || !(seconds > 0)) return null;
    const apps = new Map();
    for (const process of after.values()) {
        let root = process;
        for (let steps = 0; steps < 64; steps++) {   // a guard: a broken parent chain must not loop for ever
            const parent = after.get(root.parent);
            if (!parent || parent.pid === 1 || STARTERS.has(parent.name)) break;
            root = parent;
        }
        const earlier = before.get(process.pid);
        const used = Math.max(0, process.ticks - (earlier && earlier.name === process.name ? earlier.ticks : 0));
        const app = apps.get(root.name) ?? {name: root.name, cpu: 0, memory: 0};
        app.cpu += 100 * used / TICKS_PER_SECOND / seconds / Math.max(1, threads); app.memory += process.memory;
        apps.set(root.name, app);
    }
    return [...apps.values()].sort((a, b) => b.cpu - a.cpu || b.memory - a.memory).slice(0, count);
}

export function parseCpu(stat) {
    const line = (stat ?? '').split('\n').find(row => row.startsWith('cpu '));
    if (!line) return null;
    const values = line.trim().split(/\s+/).slice(1).map(Number);
    if (values.length < 4 || values.some(Number.isNaN)) return null;
    const idle = values[3] + (values[4] ?? 0);
    const total = values.slice(0, 8).reduce((sum, value) => sum + value, 0);
    return {total, idle};
}

export function cpuPercent(previous, current) {
    if (!previous || !current) return null;
    const total = current.total - previous.total;
    if (total <= 0) return null;
    return Math.min(100, Math.max(0, 100 * (total - (current.idle - previous.idle)) / total));
}

export function parseMeminfo(text) {
    const values = {};
    for (const row of (text ?? '').split('\n')) {
        const match = row.match(/^(\w+):\s+(\d+)\s*kB/);
        if (match) values[match[1]] = Number(match[2]) * 1024;
    }
    if (!values.MemTotal || values.MemAvailable === undefined) return null;
    const swapTotal = values.SwapTotal ?? 0;
    return {total: values.MemTotal, used: values.MemTotal - values.MemAvailable,
        swapTotal, swapUsed: swapTotal ? swapTotal - (values.SwapFree ?? swapTotal) : 0};
}

export function parseNetDev(text) {
    const counters = {};
    for (const row of (text ?? '').split('\n').slice(2)) {
        const [name, rest] = row.split(':');
        if (!rest) continue;
        const fields = rest.trim().split(/\s+/).map(Number);
        counters[name.trim()] = {rx: fields[0], tx: fields[8]};
    }
    return counters;
}

// The interface carrying the default IPv4 route (lowest metric), as /proc/net/route lists it.
export function defaultInterface(route) {
    let best = null;
    for (const row of (route ?? '').split('\n').slice(1)) {
        const fields = row.trim().split(/\s+/);
        if (fields.length < 7 || fields[1] !== '00000000') continue;
        const metric = Number(fields[6]);
        if (!best || metric < best.metric) best = {name: fields[0], metric};
    }
    return best?.name ?? null;
}

export function parseLoadavg(text) {
    const fields = (text ?? '').trim().split(/\s+/);
    if (fields.length < 4) return null;
    const [one, five, fifteen] = fields.slice(0, 3).map(Number);
    const processes = Number(fields[3].split('/')[1]);
    return [one, five, fifteen].some(Number.isNaN) ? null : {one, five, fifteen, processes: Number.isNaN(processes) ? null : processes};
}

export function parseUptime(text) {
    const seconds = Number((text ?? '').trim().split(/\s+/)[0]);
    return Number.isFinite(seconds) ? seconds : null;
}

// Bytes read and written on whole disks (not partitions, loop or RAM devices) since boot.
export function parseDiskstats(text) {
    let read = 0, written = 0, found = false;
    for (const row of (text ?? '').split('\n')) {
        const fields = row.trim().split(/\s+/);
        if (fields.length < 10 || !/^(nvme\d+n\d+|sd[a-z]+|vd[a-z]+|mmcblk\d+|hd[a-z]+)$/.test(fields[2])) continue;
        read += Number(fields[5]) * 512; written += Number(fields[9]) * 512; found = true;
    }
    return found ? {read, written} : null;
}

// Battery power and time left from either energy (µWh, µW) or charge (µAh, µA) files.
export function batteryPower(files) {
    const number = name => { const value = Number((files[name] ?? '').trim()); return files[name] !== undefined && Number.isFinite(value) ? value : null; };
    const voltage = number('voltage_now');
    let watts = number('power_now') !== null ? number('power_now') / 1e6 : null;
    if (watts === null && number('current_now') !== null && voltage !== null) watts = number('current_now') * voltage / 1e12;
    let now = number('energy_now'), full = number('energy_full'), rate = number('power_now');
    if (now === null) { now = number('charge_now'); full = number('charge_full'); rate = number('current_now'); }
    const status = (files.status ?? '').trim();
    let hours = null;
    if (rate && rate > 0 && now !== null) {
        if (status === 'Discharging') hours = now / rate;
        else if (status === 'Charging' && full !== null) hours = Math.max(0, full - now) / rate;
    }
    return {watts: watts && watts > 0.05 ? watts : null, hours};
}

export function formatDuration(hours) {
    if (hours === null || hours === undefined || !Number.isFinite(hours)) return null;
    const minutes = Math.round(hours * 60);
    if (minutes < 60) return `${minutes} min`;
    if (minutes < 24 * 60) return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
    return `${Math.floor(minutes / 1440)} d ${Math.floor((minutes % 1440) / 60)} h`;
}

// The same units as the app: decimal for disks and networks (as GNOME Files shows them),
// binary GiB for memory (as GNOME's About page shows it).
function scaled(value, units, base) {
    if (value === null || value === undefined) return '…';
    let size = value;
    for (const unit of units) {
        if (size < base || unit === units[units.length - 1]) return unit === units[0] && !unit.endsWith('/s') ? `${Math.trunc(size)} ${unit}` : `${size.toFixed(1)} ${unit}`;
        size /= base;
    }
    return '…';
}

export function formatRate(value) { return scaled(value, ['B/s', 'kB/s', 'MB/s', 'GB/s'], 1000); }
// A network speed in the unit the person chose: bytes as file downloads show it, or bits as internet plans are sold.
export function formatSpeed(value, bits = false) {
    if (!bits) return formatRate(value);
    return scaled(value === null || value === undefined ? value : value * 8, ['bit/s', 'kbit/s', 'Mbit/s', 'Gbit/s'], 1000);
}
// A temperature in the unit the person chose; the readings themselves are always kept in °C.
export function formatDegrees(celsius, fahrenheit = false, gap = ' ') {
    return fahrenheit ? `${Math.round(celsius * 9 / 5 + 32)}${gap}°F` : `${Math.round(celsius)}${gap}°C`;
}
export function formatBytes(value) { return scaled(value, ['B', 'kB', 'MB', 'GB', 'TB'], 1000); }
export function formatMemory(value) { return scaled(value, ['B', 'KiB', 'MiB', 'GiB', 'TiB'], 1024); }

function listDirectory(path) {
    const names = [];
    try {
        const enumerator = Gio.File.new_for_path(path).enumerate_children('standard::name', Gio.FileQueryInfoFlags.NONE, null);
        let info;
        while ((info = enumerator.next_file(null)) !== null) names.push(info.get_name());
        enumerator.close(null);
    } catch {
        // missing on this computer
    }
    return names.sort();
}

function battery(root = '/sys/class/power_supply') {
    for (const name of listDirectory(root)) {
        if ((readText(`${root}/${name}/type`) ?? '').trim() !== 'Battery') continue;
        const capacity = Number((readText(`${root}/${name}/capacity`) ?? '').trim());
        const files = {};
        for (const file of ['status', 'power_now', 'current_now', 'voltage_now', 'energy_now', 'energy_full', 'charge_now', 'charge_full']) {
            const text = readText(`${root}/${name}/${file}`);
            if (text !== null) files[file] = text;
        }
        const status = (files.status ?? '').trim();
        return {present: true, percent: Number.isFinite(capacity) && capacity >= 0 ? capacity : null, status, ...batteryPower(files)};
    }
    return {present: false, percent: null, status: '', watts: null, hours: null};
}

// The CPU package zone when there is one, otherwise the warmest thermal zone. Zones at 0 °C are off.
function cpuTemperature(root = '/sys/class/thermal') {
    let warmest = null;
    for (const name of listDirectory(root)) {
        if (!name.startsWith('thermal_zone')) continue;
        const type = (readText(`${root}/${name}/type`) ?? '').trim();
        const celsius = Number((readText(`${root}/${name}/temp`) ?? '').trim()) / 1000;
        if (!Number.isFinite(celsius) || celsius <= 0) continue;
        if (type === 'x86_pkg_temp') return {celsius, name: 'CPU package'};
        if (!warmest || celsius > warmest.celsius) warmest = {celsius, name: type === 'acpitz' ? 'ACPI zone' : type};
    }
    return warmest;
}

// Average current clock of all CPUs, in GHz (cpufreq reports kHz).
function cpuFrequency(root = '/sys/devices/system/cpu') {
    const values = listDirectory(root).filter(name => /^cpu\d+$/.test(name))
        .map(name => Number((readText(`${root}/${name}/cpufreq/scaling_cur_freq`) ?? '').trim())).filter(value => value > 0);
    return values.length ? values.reduce((sum, value) => sum + value, 0) / values.length / 1e6 : null;
}

// "Wi-Fi", "VPN" or "Wired" for an interface: plainer than names such as wlp2s0.
export function connectionKind(name, root = '/sys/class/net') {
    if (/^(tun|tap|wg|tailscale|ppp|vpn)/.test(name)) return 'VPN';
    if (GLib.file_test(`${root}/${name}/wireless`, GLib.FileTest.IS_DIR) || /^(wl|wlan)/.test(name)) return 'Wi-Fi';
    return 'Wired';
}

function driveFrom(info) {
    const size = info.get_attribute_uint64('filesystem::size');
    const free = info.get_attribute_uint64('filesystem::free');
    return size > 0 ? {usedPercent: 100 * (size - free) / size, free, size} : null;
}

// The main drive's space, asked without waiting: a slow or failing drive must never stall the screen, so the answer
// arrives later and is shown at the next reading. done(drive or null) is called once.
function mainDriveLater(cancellable, done) {
    try {
        Gio.File.new_for_path('/').query_filesystem_info_async('filesystem::size,filesystem::free', GLib.PRIORITY_LOW, cancellable, (file, result) => {
            try { done(driveFrom(file.query_filesystem_info_finish(result))); } catch { done(null); }
        });
    } catch { done(null); }
}

// Internet used in this login session: what went in and out over the connection that carries the internet, added up
// reading by reading, so a change of connection (Wi-Fi to cable) keeps the count. GNOME turns extensions off while the
// screen is locked; store keeps the count (and the last counters) on disk, so it carries on after unlocking and the
// traffic during the lock counts too. A counter that went backwards (a reconnected interface) starts again from there.
export function addSession(session, name, counters) {
    if (!counters || !name) return session;
    const next = {...session};
    if (session.iface === name && counters.rx >= session.lastRx && counters.tx >= session.lastTx) {
        next.rx = session.rx + counters.rx - session.lastRx; next.tx = session.tx + counters.tx - session.lastTx;
    }
    next.iface = name; next.lastRx = counters.rx; next.lastTx = counters.tx;
    return next;
}

export class Sampler {
    constructor(store = null) {
        this._cpu = null; this._net = null; this._disk = null; this._at = 0; this._ticks = 0;
        this._store = store; this._savedAt = 0;
        this._session = store?.load() ?? {rx: 0, tx: 0, iface: null, lastRx: 0, lastTx: 0};
        this.interval = 2;   // seconds between readings, set by the extension from Settings
        this.threads = GLib.get_num_processors();
        this.state = {cpu: null, frequency: null, load: null, uptime: null, memory: null, download: null, upload: null,
            connection: null, totals: null, session: null, battery: null, temperature: null, peak: null, drive: null, diskRead: null, diskWrite: null,
            apps: null, gpus: null, wifi: null, updates: null, history: {cpu: [], memory: [], download: [], temperature: [], gpu: []}};
    }

    // Every process is looked at for the "busiest app" widget. That is a few hundred small files, so it is done a few
    // at a time between frames instead of all at once, and only every third reading.
    _scanApps() {
        if (this._scan) return;   // the last look is still going
        let folder;
        try { folder = GLib.Dir.open('/proc', 0); } catch { return; }
        const found = new Map(), at = GLib.get_monotonic_time() / 1e6;
        this._scan = GLib.idle_add(GLib.PRIORITY_LOW, () => {
            for (let read = 0; read < 40;) {
                const name = folder.read_name();
                if (name === null) {
                    if (this._processes) this.state.apps = busiestApps(this._processes.found, found, at - this._processes.at, this.threads);
                    this._processes = {found, at}; this._scan = 0;
                    return GLib.SOURCE_REMOVE;
                }
                if (name.charCodeAt(0) < 48 || name.charCodeAt(0) > 57) continue;   // not a process
                const process = parseProcStat(readText(`/proc/${name}/stat`)); read += 1;
                if (process && process.pid !== 2 && process.parent !== 2) found.set(process.pid, process);   // kernel threads are not apps
            }
            return GLib.SOURCE_CONTINUE;
        });
    }

    // Stop work that is still queued (the extension is being turned off).
    stop() {
        if (this._scan) GLib.source_remove(this._scan);
        this._scan = 0;
        this._driveAsk?.cancel(); this._driveAsk = null;
    }

    // wanted: the figures on screen ('cpu-basic' for the top bar, or widget names); null reads all.
    // Every read runs in the compositor, so nothing hidden is read: an open menu or the desktop
    // widgets ask for more, the top bar alone needs only CPU and memory.
    sample(wanted = null) {
        const s = this.state;
        const want = key => wanted === null || wanted.has(key);
        const now = GLib.get_monotonic_time() / 1e6, seconds = now - this._at;
        const cpu = parseCpu(readText('/proc/stat'));
        s.cpu = cpuPercent(this._cpu, cpu); this._cpu = cpu;
        s.memory = parseMeminfo(readText('/proc/meminfo'));
        if (want('cpu') || want('system')) s.load = parseLoadavg(readText('/proc/loadavg'));
        if (want('system')) s.uptime = parseUptime(readText('/proc/uptime'));
        if (want('network')) this._network(s, now, seconds);
        if (want('storage')) this._storage(s, now, seconds);
        // Slow-changing figures are read about this many seconds apart, whatever the reading interval is.
        const due = seconds => this._ticks % Math.max(1, Math.round(seconds / this.interval)) === 0;
        // Each core's clock is a separate read that can touch the hardware: every few seconds is enough.
        if (want('cpu') && (due(4) || s.frequency === null)) s.frequency = cpuFrequency();
        if (want('apps') && due(6)) this._scanApps();
        if (due(10)) {
            if (want('battery')) s.battery = battery();
            if (want('temperature')) {
                s.temperature = cpuTemperature();
                if (s.temperature) {
                    s.peak = Math.max(s.peak ?? 0, s.temperature.celsius);
                    s.history.temperature = [...s.history.temperature, s.temperature.celsius].slice(-30);
                }
            }
        }
        if (want('storage') && (due(60) || !s.drive) && !this._driveAsk) {
            const ask = this._driveAsk = new Gio.Cancellable();
            mainDriveLater(ask, drive => { if (this._driveAsk === ask) { this._driveAsk = null; if (drive) this.state.drive = drive; } });
        }
        if (want('gpu')) {
            this._gpuCards ??= findGpus();
            s.gpus = this._gpuCards.map((card, index) => readGpu(card, s.gpus?.[index], now));
            if (s.gpus[0]?.busy !== null && s.gpus[0]?.busy !== undefined) s.history.gpu = [...s.history.gpu, s.gpus[0].busy].slice(-30);
        }
        const memoryPercent = s.memory ? 100 * s.memory.used / s.memory.total : null;
        for (const [key, value] of [['cpu', s.cpu], ['memory', memoryPercent], ['download', s.download]]) {
            if (value !== null) s.history[key] = [...s.history[key], value].slice(-30);
        }
        this._at = now; this._ticks += 1;
        return s;
    }

    _network(s, now, seconds) {
        const name = defaultInterface(readText('/proc/net/route'));
        const counters = name ? parseNetDev(readText('/proc/net/dev'))[name] : null;
        s.connection = name ? connectionKind(name) : null;
        s.totals = counters ? {rx: counters.rx, tx: counters.tx} : null;
        seconds = this._netAt ? now - this._netAt : 0;
        if (counters && this._net?.name === name && seconds > 0 && seconds < 30) {
            s.download = Math.max(0, (counters.rx - this._net.rx) / seconds);
            s.upload = Math.max(0, (counters.tx - this._net.tx) / seconds);
        } else {
            s.download = null; s.upload = null;   // first reading, or the connection changed: no rate yet
        }
        this._net = counters ? {name, ...counters} : null;
        this._netAt = now;
        this._session = addSession(this._session, name, counters);
        s.session = {rx: this._session.rx, tx: this._session.tx};
        if (this._store && now - this._savedAt >= 30) { this._store.save(this._session); this._savedAt = now; }
    }

    _storage(s, now, seconds) {
        const disk = parseDiskstats(readText('/proc/diskstats'));
        seconds = this._diskAt ? now - this._diskAt : 0; this._diskAt = now;
        if (disk && this._disk && seconds > 0 && seconds < 30) {
            s.diskRead = Math.max(0, (disk.read - this._disk.read) / seconds);
            s.diskWrite = Math.max(0, (disk.written - this._disk.written) / seconds);
        } else {
            s.diskRead = null; s.diskWrite = null;
        }
        this._disk = disk;
    }
}

// The shortest readable form of a speed, for the top bar: 0B, 12K, 1.5M, 12M, 1.2G (bytes per second),
// or in bits with a small "b" after it: 640b, 12Kb, 9.6Mb.
export function shortRate(value, bits = false) {
    if (value === null || value === undefined) return '…';
    const amount = bits ? value * 8 : value, tail = bits ? 'b' : '';
    if (amount < 1000) return `${Math.round(amount)}${bits ? 'b' : 'B'}`;
    for (const [unit, size] of [['K', 1e3], ['M', 1e6]]) {
        const scaledAmount = amount / size;
        if (scaledAmount < 999.5) return `${unit !== 'K' && scaledAmount < 10 ? scaledAmount.toFixed(1) : Math.round(scaledAmount)}${unit}${tail}`;
    }
    return `${(amount / 1e9).toFixed(1)}G${tail}`;
}

// The top bar's figures: as short as they can be and still be understood, because the bar is small.
// warn marks a figure that needs attention; a figure that is not known yet is "…", one that does not exist is "–".
// units: {fahrenheit, bits}, what the person chose in Settings.
export function compact(s, units = {}) {
    const memory = s.memory ? 100 * s.memory.used / s.memory.total : null;
    const battery = s.battery?.present ? s.battery : null;
    const percent = value => value === null || value === undefined ? '…' : `${Math.round(value)}%`;
    // Plugged in with a full battery, a laptop reports no power figure: "AC" says why there is none.
    const watts = battery?.watts ? `${battery.watts < 10 ? battery.watts.toFixed(1) : Math.round(battery.watts)}W`
        : battery && battery.status !== 'Discharging' ? 'AC' : '–';
    return {
        cpu: {text: percent(s.cpu), warn: false},
        memory: {text: percent(memory), warn: memory !== null && memory >= 90},
        temperature: {text: s.temperature ? formatDegrees(s.temperature.celsius, units.fahrenheit, '') : '…', warn: Boolean(s.temperature) && s.temperature.celsius >= 90},
        download: {text: `↓${s.connection ? shortRate(s.download, units.bits) : '–'}`, warn: false},
        upload: {text: `↑${s.connection ? shortRate(s.upload, units.bits) : '–'}`, warn: false},
        session: {text: `⇅${s.session ? shortRate(s.session.rx + s.session.tx) : '…'}`, warn: false},
        battery: {text: !s.battery ? '…' : battery && battery.percent !== null ? `${battery.percent}%` : '–',
            warn: Boolean(battery) && battery.percent !== null && battery.percent <= 15 && battery.status !== 'Charging'},
        power: {text: !s.battery ? '…' : watts, warn: false},
        storage: {text: s.drive ? percent(s.drive.usedPercent) : '…', warn: Boolean(s.drive) && s.drive.usedPercent >= 90},
        load: {text: s.load ? s.load.one.toFixed(1) : '…', warn: false},
    };
}

// brief, where a row has one, is a shorter value for the small size of a widget.
// What each widget shows, in the same words the app uses. lines are the small rows under the value;
// meter is a 0–1 share drawn as a bar; series names a history drawn as a small line chart.
export function describe(s, threads = GLib.get_num_processors(), units = {}) {
    const memoryPercent = s.memory ? 100 * s.memory.used / s.memory.total : null;
    const lines = items => items.filter(Boolean);
    const share = value => `${value < 10 ? value.toFixed(1) : Math.round(value)}%`;
    const short = (name, most = 13) => name.length > most ? `${name.slice(0, most - 1)}…` : name;
    const [busiest, ...others] = s.apps ?? [];
    const [gpu, extraGpu] = s.gpus ?? [];
    const wifi = s.wifi, news = s.updates, checked = news ? agoText(news.checked_at, units.now ?? new Date()) : null;
    const signal = strength => strength >= 75 ? 'excellent' : strength >= 50 ? 'good' : strength >= 30 ? 'fair' : 'weak';
    const band = megahertz => megahertz < 3000 ? '2.4 GHz' : megahertz < 5925 ? '5 GHz' : '6 GHz';
    const battery = s.battery;
    const batteryLine = battery?.present ? lines([battery.status, battery.watts ? `${battery.watts.toFixed(1)} W` : null]).join(' · ') : null;
    const timeLeft = battery?.present && formatDuration(battery.hours)
        ? (battery.status === 'Charging' ? `Full in ${formatDuration(battery.hours)}` : `${formatDuration(battery.hours)} left`) : null;
    return {
        cpu: {title: 'CPU', value: s.cpu === null ? '…' : `${Math.round(s.cpu)}%`, series: 'cpu', maximum: 100,
            lines: lines([s.frequency ? `${s.frequency.toFixed(2)} GHz · ${threads} threads` : `${threads} threads`,
                s.load ? `Load ${s.load.one.toFixed(2)} (${Math.round(100 * s.load.one / threads)}% of capacity)` : null])},
        memory: {title: 'Memory', value: memoryPercent === null ? 'Unavailable' : `${Math.round(memoryPercent)}%`,
            meter: memoryPercent === null ? null : memoryPercent / 100, meterWarnAbove: 0.9,
            lines: s.memory ? lines([`${formatMemory(s.memory.used)} of ${formatMemory(s.memory.total)}`,
                s.memory.swapTotal ? `Swap ${formatMemory(s.memory.swapUsed)} of ${formatMemory(s.memory.swapTotal)}` : 'No swap']) : []},
        network: {title: 'Download', value: s.connection ? formatSpeed(s.download, units.bits) : 'Offline', series: 'download',
            lines: s.connection ? lines([s.upload === null ? s.connection : `Upload ${formatSpeed(s.upload, units.bits)} · ${s.connection}`,
                s.session ? `This session ↓ ${formatBytes(s.session.rx)} ↑ ${formatBytes(s.session.tx)}` : null]) : ['No default connection']},
        battery: {title: 'Battery', value: !battery ? '…' : !battery.present ? 'No battery' : battery.percent === null ? 'Unavailable' : `${battery.percent}%`,
            meter: battery?.percent !== null && battery?.percent !== undefined ? battery.percent / 100 : null, meterWarnBelow: 0.15,
            lines: lines([batteryLine, timeLeft])},
        storage: {title: 'Main drive', value: s.drive ? `${Math.round(s.drive.usedPercent)}% used` : '…', brief: s.drive ? `${Math.round(s.drive.usedPercent)}%` : '…',
            meter: s.drive ? s.drive.usedPercent / 100 : null, meterWarnAbove: 0.9,
            lines: lines([s.drive ? `${formatBytes(s.drive.free)} free of ${formatBytes(s.drive.size)}` : null,
                s.diskRead !== null ? `Disk read ${formatRate(s.diskRead)} · write ${formatRate(s.diskWrite)}` : null])},
        temperature: {title: 'Temperature', value: s.temperature ? formatDegrees(s.temperature.celsius, units.fahrenheit) : 'Unavailable',
            series: 'temperature', maximum: 100,
            lines: s.temperature ? lines([s.temperature.name, s.peak ? `Highest since login ${formatDegrees(s.peak, units.fahrenheit)}` : null]) : ['No active sensor']},
        apps: {title: 'Busiest app', value: busiest ? short(busiest.name) : '…', brief: busiest ? short(busiest.name, 10) : '…', meter: busiest ? Math.min(1, busiest.cpu / 100) : null,
            lines: busiest ? lines([`${share(busiest.cpu)} of the processor · ${formatMemory(busiest.memory)}`,
                // two more apps, short enough for the card's width: a name cut at nine letters and a whole percentage
                others.length ? others.map(app => `${short(app.name, 9)} ${Math.round(app.cpu)}%`).join(' · ') : null]) : ['Measuring…']},
        gpu: {title: 'Graphics', value: !gpu ? (s.gpus ? 'No card found' : '…') : gpu.asleep ? 'Asleep' : gpu.busy === null ? 'Not reported' : `${Math.round(gpu.busy)}%`,
            series: 'gpu', maximum: 100,
            lines: gpu ? lines([gpu.megahertz ? `${gpu.name} · ${Math.round(gpu.megahertz)} MHz` : gpu.name,
                extraGpu ? `${extraGpu.name}: ${extraGpu.asleep ? 'asleep, saving power' : 'awake'}` : gpu.busy === null && !gpu.asleep ? 'This card does not say how busy it is' : null]) : []},
        wifi: {title: 'Wi-Fi', value: !wifi ? '…' : wifi.missing ? 'No Wi-Fi' : !wifi.name ? 'Not connected' : short(wifi.name, 16),
            brief: !wifi ? '…' : wifi.missing ? 'None' : !wifi.name ? 'Off' : short(wifi.name, 10),
            meter: wifi?.name ? wifi.strength / 100 : null, meterWarnBelow: 0.3,
            lines: !wifi ? [] : wifi.missing ? ['No Wi-Fi adapter was found'] : !wifi.name ? ['Not connected to a Wi-Fi network']
                : lines([`Signal ${wifi.strength}% · ${signal(wifi.strength)}`, lines([wifi.megahertz ? band(wifi.megahertz) : null, wifi.kilobits ? `link ${Math.round(wifi.kilobits / 1000)} Mbit/s` : null]).join(' · ') || null])},
        updates: {title: 'Updates', value: !news ? '…' : news.total === 0 ? 'Up to date' : `${news.total} waiting`, brief: !news ? '…' : news.total === 0 ? 'None' : String(news.total),
            lines: !news ? ['Open PX-CENTER once to check'] : lines([news.total === 0 ? 'Nothing to install' : news.security ? `${news.security} of them for security` : 'None of them for security',
                checked ? `Checked ${checked}` : null])},
        system: {title: 'System', value: s.uptime === null ? '…' : `Up ${shortDuration(s.uptime / 3600)}`, brief: s.uptime === null ? '…' : shortDuration(s.uptime / 3600),
            lines: lines([s.load ? `Load ${s.load.one.toFixed(2)} · ${s.load.five.toFixed(2)} · ${s.load.fifteen.toFixed(2)}` : null,
                s.load?.processes ? `${s.load.processes} processes and threads` : null])},
    };
}
