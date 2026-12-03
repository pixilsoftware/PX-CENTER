// Run with: gjs -m tests/js/test_readings.js <extension folder>. Prints "ok" or throws.
import {agoText, arrangeCards, chartTone, largeCardsFit, shortDuration, nearestCell, snapCards, batteryPower, busiestApps, compact, findGpus, formatDegrees, formatSpeed, parseProcStat, readGpu, shortRate, formatMemory, connectionKind, cpuPercent, formatDuration, parseDiskstats, parseLoadavg, parseUptime, defaultInterface, describe, formatBytes, formatRate, parseCpu, parseMeminfo, parseNetDev, Sampler, addSession} from '../../shell-extension/px-center@pixilsoftware.github.io/readings.js';
import GLibForFiles from 'gi://GLib';

function equal(actual, expected, what) {
    if (JSON.stringify(actual) !== JSON.stringify(expected)) throw new Error(`${what}: ${JSON.stringify(actual)} != ${JSON.stringify(expected)}`);
}

const first = parseCpu('cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 1 2 3 4\n');
const second = parseCpu('cpu  150 0 150 900 0 0 0 0 0 0\n');
equal(cpuPercent(first, second), 50, 'CPU busy share');
equal(cpuPercent(null, second), null, 'no rate from a first reading');
equal(parseCpu('garbage'), null, 'unreadable CPU counters');
equal(parseMeminfo('MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 400 kB\nSwapTotal: 100 kB\nSwapFree: 75 kB\n'), {total: 1024000, used: 614400, swapTotal: 102400, swapUsed: 25600}, 'memory in use excludes reclaimable cache; swap');
equal(parseMeminfo('MemTotal: 1000 kB\n'), null, 'no MemAvailable, no guess');
equal(parseNetDev('h1\nh2\n  wlp2s0: 10 0 0 0 0 0 0 0 20 0 0 0 0 0 0 0\n')['wlp2s0'], {rx: 10, tx: 20}, 'interface counters');
equal(defaultInterface('Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\nwlp2s0\t00000000\t0101A8C0\t0003\t0\t0\t600\nenp0\t00000000\t0101A8C0\t0003\t0\t0\t100\nwlp2s0\t0001A8C0\t0\t1\t0\t0\t600\n'), 'enp0', 'lowest-metric default route');
equal(defaultInterface(''), null, 'offline');
equal([formatRate(512), formatRate(2048), formatRate(null)], ['512.0 B/s', '2.0 kB/s', '…'], 'rates match the app');
equal([formatBytes(512), formatBytes(1536), formatBytes(5 * 1024 ** 3)], ['512 B', '1.5 kB', '5.4 GB'], 'sizes match the app');
const rows = describe({cpu: null, memory: null, download: null, upload: null, connection: null, battery: {present: false}, temperature: null, drive: null,
    load: null, uptime: null, frequency: null, totals: null, diskRead: null, peak: null}, 8);
equal([rows.cpu.value, rows.network.value, rows.battery.value, rows.temperature.value, rows.system.value], ['…', 'Offline', 'No battery', 'Unavailable', '…'], 'missing values are never zero');
equal(parseLoadavg('1.73 2.36 1.93 4/1158 229203'), {one: 1.73, five: 2.36, fifteen: 1.93, processes: 1158}, 'load average');
equal(parseUptime('11234.56 4000.1'), 11234.56, 'uptime');
equal(parseDiskstats(' 259 0 nvme0n1 1 2 100 4 5 6 200 8 9\n 259 1 nvme0n1p1 1 2 999 4 5 6 999 8 9\n 7 0 loop0 1 2 999 4 5 6 999 8 9\n'), {read: 51200, written: 102400}, 'whole disks only');
equal(batteryPower({status: 'Charging\n', current_now: '1907000', voltage_now: '12914000', charge_now: '1438000', charge_full: '1511000'}).hours.toFixed(3), '0.038', 'charging time from charge files');
equal(Math.round(batteryPower({status: 'Discharging', power_now: '10000000', energy_now: '30000000', energy_full: '50000000'}).hours), 3, 'time left from energy files');
equal(batteryPower({status: 'Full', current_now: '0', voltage_now: '12000000', charge_now: '1', charge_full: '1'}), {watts: null, hours: null}, 'no power, no time');
equal([formatDuration(0.5), formatDuration(3.25), formatDuration(50), formatDuration(null)], ['30 min', '3 h 15 min', '2 d 2 h', null], 'durations');
const busy = {cpu: 42, frequency: 3.1, load: {one: 1.2, five: 1, fifteen: 0.9, processes: 400}, uptime: 7200, memory: {total: 100, used: 50, swapTotal: 0, swapUsed: 0},
    download: 10, upload: 5, connection: 'Wi-Fi', totals: {rx: 2048, tx: 1024}, battery: {present: true, percent: 10, status: 'Discharging', watts: 9.5, hours: 1.5},
    temperature: {celsius: 70, name: 'CPU package'}, peak: 88, drive: {usedPercent: 95, free: 1024, size: 4096}, diskRead: 0, diskWrite: 1024, history: {}};
const full = describe(busy, 8);
equal(full.cpu.lines, ['3.10 GHz · 8 threads', 'Load 1.20 (15% of capacity)'], 'CPU details');
equal(full.battery.lines, ['Discharging · 9.5 W', '1 h 30 min left'], 'battery details');
equal([full.storage.meter, full.memory.lines[1], full.system.value], [0.95, 'No swap', 'Up 2h 0m'], 'drive, swap and uptime');
const live = new Sampler(); live.sample(); const state = live.sample();
if (state.memory === null || state.memory.total <= 0) throw new Error('live memory reading failed');
equal([connectionKind('tailscale0', '/nonexistent'), connectionKind('wlp2s0', '/nonexistent'), connectionKind('enp0s31f6', '/nonexistent')], ['VPN', 'Wi-Fi', 'Wired'], 'connection kinds');
equal([formatMemory(512), formatMemory(1536), formatMemory(5 * 1024 ** 3)], ['512 B', '1.5 KiB', '5.0 GiB'], 'memory in binary units');
equal([shortRate(null), shortRate(0), shortRate(640), shortRate(1500), shortRate(90400), shortRate(1.24e6), shortRate(48e6), shortRate(2.5e9)],
    ['…', '0B', '640B', '2K', '90K', '1.2M', '48M', '2.5G'], 'top bar speeds are very short');
const brief = compact(busy);
equal([brief.cpu.text, brief.memory.text, brief.temperature.text, brief.download.text, brief.upload.text, brief.battery.text, brief.power.text, brief.storage.text, brief.load.text],
    ['42%', '50%', '70°C', '↓10B', '↑5B', '10%', '9.5W', '95%', '1.2'], 'top bar figures');
equal([brief.battery.warn, brief.storage.warn, brief.cpu.warn, brief.temperature.warn], [true, true, false, false], 'top bar marks what needs attention');
const blank = compact({cpu: null, memory: null, download: null, upload: null, connection: null, battery: {present: false}, temperature: null, drive: null, load: null});
equal([blank.cpu.text, blank.download.text, blank.battery.text, blank.power.text, blank.temperature.text, blank.load.text], ['…', '↓–', '–', '–', '…', '…'], 'missing top bar figures are never zero');
equal(compact({...busy, battery: {present: true, percent: 100, status: 'Full', watts: null, hours: null}}).power.text, 'AC', 'no power figure when plugged in and full');
if (Object.values(compact(state)).some(item => item.text.length > 6)) throw new Error('a live top bar figure is too long');
equal(parseProcStat('4242 (Web Content (x)) S 4000 4000 4000 0 -1 4194560 100 0 0 0 30 12 0 0 20 0 5 0 900 1000000 2500 18446744073709551615 1 1 0 0 0 0 0 0 0 0 0 0 17 3 0 0 0 0 0'),
    {pid: 4242, name: 'Web Content (x)', parent: 4000, ticks: 42, memory: 2500 * 4096}, 'a process name may hold spaces and brackets');
equal(parseProcStat('garbage'), null, 'an unreadable process');
const proc = (pid, name, parent, ticks, pages = 10) => [pid, {pid, name, parent, ticks, memory: pages * 4096}];
const earlier = new Map([proc(1, 'systemd', 0, 50), proc(900, 'systemd', 1, 5), proc(1000, 'firefox', 900, 100), proc(1001, 'Web Content', 1000, 100),
    proc(1100, 'ptyxis-agent', 900, 10), proc(1101, 'bash', 1100, 0), proc(1102, 'cargo', 1101, 0)]);
const later = new Map([proc(1, 'systemd', 0, 50), proc(900, 'systemd', 1, 5), proc(1000, 'firefox', 900, 300, 100), proc(1001, 'Web Content', 1000, 300, 200),
    proc(1100, 'ptyxis-agent', 900, 10), proc(1101, 'bash', 1100, 0), proc(1102, 'cargo', 1101, 800), proc(1200, 'new-tool', 900, 40)]);
const apps = busiestApps(earlier, later, 2, 8);
equal(apps.map(app => [app.name, Math.round(app.cpu), app.memory / 4096]), [['cargo', 50, 10], ['firefox', 25, 300], ['new-tool', 3, 10]],
    'child processes count towards the app that started them; what a shell runs is its own app');
equal([busiestApps(null, later, 2, 8), busiestApps(earlier, later, 0, 8)], [null, null], 'no busiest app from a first reading');
const widget = describe({...busy, apps}, 8).apps;
equal([widget.value, widget.meter, widget.lines], ['cargo', 0.5, ['50% of the processor · 40.0 KiB', 'firefox 25% · new-tool 3%']], 'busiest app widget');
equal([describe(busy, 8).apps.value, describe(busy, 8).apps.lines], ['…', ['Measuring…']], 'busiest app before the first measurement');
equal([formatSpeed(125000, true), formatSpeed(125000), formatSpeed(null, true), formatSpeed(50, true)], ['1.0 Mbit/s', '125.0 kB/s', '…', '400.0 bit/s'], 'network speed in bits or bytes');
equal([shortRate(125000, true), shortRate(1.2e6, true), shortRate(50, true), shortRate(null, true)], ['1.0Mb', '9.6Mb', '400b', '…'], 'top bar speeds in bits');
equal([formatDegrees(70), formatDegrees(70, true), formatDegrees(100, true, '')], ['70 °C', '158 °F', '212°F'], 'temperature units');
const american = {fahrenheit: true, bits: true};
equal([compact(busy, american).temperature.text, compact(busy, american).download.text, compact(busy, american).temperature.warn], ['158°F', '↓80b', false], 'top bar in the chosen units');
const converted = describe(busy, 8, american);
equal([converted.temperature.value, converted.temperature.lines[1], converted.network.value, converted.storage.lines[1]],
    ['158 °F', 'Highest since login 190 °F', '80.0 bit/s', 'Disk read 0.0 B/s · write 1.0 kB/s'], 'widgets in the chosen units; disk speeds stay in bytes');
equal(describe(busy, 8).temperature.value, '70 °C', 'degrees Celsius unless chosen otherwise');
// Graphics: a made-up /sys/class/drm with an Intel card on the screen and a sleeping AMD card beside it.
const drm = GLibForFiles.dir_make_tmp('mfc-drm-XXXXXX');
const put = (file, text) => { GLibForFiles.mkdir_with_parents(GLibForFiles.path_get_dirname(`${drm}/${file}`), 0o700); GLibForFiles.file_set_contents(`${drm}/${file}`, text); };
put('card0/device/vendor', '0x1002\n'); put('card0/device/boot_vga', '0\n'); put('card0/device/power/runtime_status', 'suspended\n'); put('card0/device/gpu_busy_percent', '55\n');
put('card1/device/vendor', '0x8086\n'); put('card1/device/boot_vga', '1\n'); put('card1/device/power/runtime_status', 'active\n');
put('card1/gt/gt0/rc6_residency_ms', '1000\n'); put('card1/gt/gt0/rps_act_freq_mhz', '350\n'); put('card1-HDMI-A-1/status', 'connected\n');
const cards = findGpus(drm);
equal(cards.map(card => [card.name, card.main]), [['Intel graphics', true], ['AMD Radeon', false]], 'the card that drives the screen comes first; connectors are not cards');
const firstLook = readGpu(cards[0], undefined, 100);
equal([firstLook.busy, firstLook.megahertz, firstLook.idle], [null, 350, 1000], 'no busy share from a first reading');
put('card1/gt/gt0/rc6_residency_ms', '2500\n');
equal(Math.round(readGpu(cards[0], firstLook, 102).busy), 25, 'busy is the time not spent idle');
const sleeper = readGpu(cards[1], undefined, 100);
equal([sleeper.asleep, sleeper.busy], [true, null], 'a second card is never measured: that would wake it');
put('card0/device/power/runtime_status', 'active\n');
equal([readGpu(cards[1], undefined, 100).asleep, readGpu(cards[1], undefined, 100).busy], [false, null], 'even awake, the second card is only asked whether it sleeps');
const shown = describe({...busy, gpus: [{...firstLook, busy: 25}, sleeper]}, 8).gpu;
equal([shown.value, shown.lines], ['25%', ['Intel graphics · 350 MHz', 'AMD Radeon: asleep, saving power']], 'graphics widget');
equal([describe(busy, 8).gpu.value, describe({...busy, gpus: []}, 8).gpu.value], ['…', 'No card found'], 'graphics before a reading and without a card');
const noon = new Date(2026, 10, 17, 12, 0);
equal([agoText('2026-11-17T09:05', noon), agoText('2026-11-16T23:59', noon), agoText('2026-11-10T08:00', noon), agoText('nonsense', noon)], ['today at 09:05', 'yesterday at 23:59', '7 days ago', null], 'how long ago');
const net = describe({...busy, wifi: {name: 'Home network with a long name', strength: 62, megahertz: 5180, kilobits: 433300}, updates: {checked_at: '2026-11-17T09:05', total: 12, security: 2}}, 8, {now: noon});
equal([net.wifi.value, net.wifi.meter, net.wifi.lines], ['Home network wi…', 0.62, ['Signal 62% · good', '5 GHz · link 433 Mbit/s']], 'Wi-Fi widget');
equal([net.updates.value, net.updates.lines], ['12 waiting', ['2 of them for security', 'Checked today at 09:05']], 'updates widget');
const quiet = describe({...busy, wifi: {name: null}, updates: {checked_at: '2026-11-16T09:05', total: 0, security: 0}}, 8, {now: noon});
equal([quiet.wifi.value, quiet.wifi.meter, quiet.updates.value, quiet.updates.lines], ['Not connected', null, 'Up to date', ['Nothing to install', 'Checked yesterday at 09:05']], 'not connected, nothing to install');
equal([describe({...busy, wifi: {missing: true}}, 8).wifi.value, describe(busy, 8).updates.lines], ['No Wi-Fi', ['Open PX-CENTER once to check']], 'no adapter, never checked');
// Arranging the widgets: large cards are 272x178, small ones 129x82, 14 apart, in columns no taller than four large cards.
const order = (...names) => names.map(name => ({key: name.replace('*', ''), small: name.endsWith('*')}));
const tall = 4 * 178 + 3 * 14;
equal(arrangeCards(order('a', 'b', 'c', 'd', 'e'), [272, 178], [129, 82], 14, tall),
    {places: {a: [0, 0], b: [0, 192], c: [0, 384], d: [0, 576], e: [286, 0]}, width: 558, height: 754}, 'a fifth large card starts a second column');
equal(arrangeCards(order('a*', 'b*', 'c*', 'd', 'e*'), [272, 178], [129, 82], 14, tall).places,
    {a: [0, 0], b: [143, 0], c: [0, 96], d: [0, 192], e: [143, 96]}, 'small cards sit two to a row, and a later one fills a half left free; a large card takes a row of its own');
equal(arrangeCards(order('a*', 'b*', 'c*', 'd*'), [0, 0], [129, 82], 14, 500), {places: {a: [0, 0], b: [143, 0], c: [0, 96], d: [143, 96]}, width: 272, height: 178},
    'four small cards take the room of one large card');
equal(arrangeCards([], [272, 178], [129, 82], 14, tall), {places: {}, width: 0, height: 0}, 'no widgets');
const sizes = describe({...busy, apps, drive: {usedPercent: 95, free: 1024, size: 4096}, uptime: 7200, updates: {checked_at: '2026-11-17T09:05', total: 12, security: 2}}, 8);
equal([sizes.storage.brief, sizes.system.brief, sizes.apps.brief, sizes.updates.brief, sizes.cpu.brief], ['95%', '2h 0m', 'cargo', '12', undefined], 'shorter figures for the small size');
// one colour rule with the app: green fine, orange worth a look, red act now, nothing for a figure nobody judges
equal([chartTone({meter: 0.49, warnAbove: 0.9}), chartTone({meter: 0.8, warnAbove: 0.9}), chartTone({meter: 0.95, warnAbove: 0.9})], ['good', 'warn', 'bad'], 'a share that fills up');
equal([chartTone({meter: 1, warnBelow: 0.15}), chartTone({meter: 0.25, warnBelow: 0.15}), chartTone({meter: 0.1, warnBelow: 0.15})], ['good', 'warn', 'bad'], 'a charge that runs out');
equal([chartTone({meter: 0.4}), chartTone({points: [1, 2], maximum: undefined}), chartTone({points: [10, 95], maximum: 100}), chartTone({points: [80], maximum: 100})], [null, null, 'bad', 'warn'], 'plain figures and percentages');
equal([shortDuration(0.5), shortDuration(18.2), shortDuration(75), shortDuration(null)], ['30m', '18h 12m', '3d 3h', null], 'uptime short enough for a card');
const eight = 'abcdefgh'.split('').map(key => ({key, small: false}));
equal([largeCardsFit(eight, 1, [1824, 936]), largeCardsFit(eight, 2, [1728, 868]), largeCardsFit(eight, 1, [1270, 640])], [true, false, true], 'large cards fit a full HD screen, not one at 200%');
// the grid: cells of 143 by 96 from (14, 46), 12 columns and 10 rows
const grid = {x: 14, y: 46, cw: 143, ch: 96, columns: 12, rows: 10};
equal([nearestCell(14, 46, grid), nearestCell(90, 100, grid), nearestCell(5000, 5000, grid), nearestCell(5000, 5000, grid, 2), nearestCell(-50, -50, grid)],
    [[0, 0], [1, 1], [11, 9], [10, 8], [0, 0]], 'the nearest cell, kept on the desk');
equal([nearestCell(100, 100, grid, 2), nearestCell(300, 238, grid, 2), nearestCell(14, 46, {...grid, columns: 13}, 2), nearestCell(5000, 46, {...grid, columns: 13}, 2)], [[0, 0], [2, 2], [0, 0], [10, 0]], 'a large card starts only on an even cell');
equal(snapCards([{key: 'a', x: 20, y: 50, span: 2}, {key: 'b', x: 30, y: 60, span: 2}, {key: 'c', x: 10, y: 40, span: 1}], grid),
    {a: [14, 46], b: [14, 238], c: [300, 46]}, 'a card dropped on another keeps the cell; the others go to the nearest free place');
equal(snapCards([{key: 'a', x: 157, y: 142, span: 1}, {key: 'b', x: 157, y: 142, span: 1}], grid), {a: [157, 142], b: [14, 142]}, 'two small cards never share a cell');
equal(snapCards([{key: 'a', x: 0, y: 0, span: 2}, {key: 'b', x: 0, y: 0, span: 2}], {x: 0, y: 0, cw: 10, ch: 10, columns: 2, rows: 2}), {a: [0, 0], b: [0, 0]}, 'a desk too full: it overlaps, it does not leave the screen');
print('ok');

// Internet this session: added up across readings and a change of connection; a counter that went backwards starts again.
let session = {rx: 0, tx: 0, iface: null, lastRx: 0, lastTx: 0};
session = addSession(session, 'wlp2s0', {rx: 1000, tx: 100});           // first reading: nothing counted yet
session = addSession(session, 'wlp2s0', {rx: 4000, tx: 600});
session = addSession(session, 'enp0', {rx: 50, tx: 5});                 // cable now: the new counters are the starting point
session = addSession(session, 'enp0', {rx: 1050, tx: 105});
session = addSession(session, 'enp0', {rx: 10, tx: 1});                 // reconnected: counters reset, nothing negative
equal([session.rx, session.tx], [4000, 600], 'internet used this session');
equal(compact({session: {rx: 1.2e9, tx: 0.3e9}, battery: null}).session.text, '⇅1.5G', 'session total in the top bar');
