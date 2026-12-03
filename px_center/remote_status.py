"""A read-only status of this computer for the owner's phone, reachable over Tailscale only (GTK-free).

Off until the person turns it on in Settings. A small background service then answers one address with a handful
of figures (the same ones the Dashboard shows) as JSON, for a home-screen widget on the phone.

What keeps it safe:
  * it listens only on this computer's Tailscale address, never on the Wi-Fi, the cable or the internet side: a
    device that is not signed in to the owner's Tailscale network cannot even open a connection;
  * the address contains a long random key, so another device on the same Tailscale network cannot read it either
    unless it was given the address;
  * it only answers reading requests for that one address. Nothing sent to it can change anything on this
    computer: there is no command, no parameter and no file access.
"""
from __future__ import annotations

from px_center.private_files import open_private, private_folder, write_private

from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import threading
import time
from typing import Callable

from px_center.network_usage import state_directory

PORT = 47631        # an uncommon number, so it does not clash with another program on this computer
SERVICE = "px-center-remote.service"
SAMPLE_SECONDS = 15            # between measurements while nobody is looking
LIVE_SECONDS = 2               # between measurements while the live page is open on the phone
LIVE_FOR = 20                  # seconds after the last request during which the faster pace is kept
QUIET_CATEGORIES = ("devices",)   # notifications that only report something that happened (a drive was plugged in): not a problem to show on the phone
TAILSCALE_RANGE = ipaddress.ip_network("100.64.0.0/10")    # the addresses Tailscale gives devices; nothing else is ever listened on
Runner = Callable[[list[str]], subprocess.CompletedProcess]


def _run(arguments: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(arguments, text=True, capture_output=True, timeout=10, check=False)


# ---- the address and the key ------------------------------------------------------------------
def tailscale_address(run: Runner = _run) -> str | None:
    """This computer's Tailscale address, or None when Tailscale is not installed, signed out or stopped."""
    try: result = run(["tailscale", "ip", "-4"])
    except (OSError, subprocess.TimeoutExpired): return None
    text = (result.stdout or "").strip().splitlines()[0].strip() if result.returncode == 0 and (result.stdout or "").strip() else ""
    try: return text if ipaddress.ip_address(text) in TAILSCALE_RANGE else None
    except ValueError: return None


def tailscale_name(run: Runner = _run) -> str | None:
    """The name other devices on the same Tailscale network use for this computer ("laptop.tail1234.ts.net")."""
    try: result = run(["tailscale", "status", "--json"])
    except (OSError, subprocess.TimeoutExpired): return None
    try: name = json.loads(result.stdout or "{}").get("Self", {}).get("DNSName", "")
    except (ValueError, AttributeError): return None
    name = name.rstrip(".") if isinstance(name, str) else ""
    return name if re.fullmatch(r"[A-Za-z0-9.-]+", name or "") else None


def token_path() -> Path:
    return state_directory() / "remote-key"


def read_token(path: Path | None = None, create: bool = False) -> str | None:
    """The random key in the address. Made once, kept in a file only this account can read."""
    path = path or token_path()
    try:
        text = path.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[A-Za-z0-9_-]{32,}", text): return text
    except OSError: pass
    if not create: return None
    token = secrets.token_urlsafe(32)
    private_folder(path.parent)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle: handle.write(token + "\n")
    return token


def new_token(path: Path | None = None) -> str:
    """A fresh key: the old address stops working at once (for a lost phone)."""
    path = path or token_path()
    try: path.unlink()
    except OSError: pass
    return read_token(path, create=True)


def status_path(token: str) -> str:
    return f"/status/{token}.json"


def status_url(host: str, token: str, port: int = PORT) -> str:
    return f"http://{host}:{port}{status_path(token)}"


def live_path(token: str) -> str:
    return f"/live/{token}"


def live_url(host: str, token: str, port: int = PORT) -> str:
    return f"http://{host}:{port}{live_path(token)}"


def widget_path(token: str) -> str:
    return f"/widget/{token}.js"


def widget_url(host: str, token: str, port: int = PORT) -> str:
    return f"http://{host}:{port}{widget_path(token)}"


def problems(items) -> list[str]:
    """Titles of unread notifications that are about something wrong, newest first; plain events are left out."""
    return [item.title for item in items if not item.read and item.category not in QUIET_CATEGORIES]


# ---- the figures ------------------------------------------------------------------------------
HISTORY_SECONDS = 300          # one point of the small charts covers this long (the average over it, so a short spike still shows)
HISTORY_POINTS = 72            # six hours of points
OUTSIDE_SECONDS = 5.0   # how often package work started outside the app is looked for
SLOW_SECONDS = 300             # between looks at what changes slowly or costs more to read (drive health, restart needed, data used)


def power_state(root: Path = Path("/sys/class/power_supply")) -> tuple[str, int | None]:
    """("mains" | "battery" | "", minutes the battery lasts at the present rate or None). "" on a computer without a battery."""
    try: supplies = sorted(root.iterdir())
    except OSError: return "", None
    def read(path: Path) -> str:
        try: return path.read_text(encoding="utf-8").strip()
        except OSError: return ""
    def number(path: Path) -> float | None:
        try: return float(read(path))
        except ValueError: return None
    batteries = [item for item in supplies if read(item / "type") == "Battery" and read(item / "scope") != "Device"]   # not a mouse's or a phone's battery
    if not batteries: return "", None
    battery = batteries[0]
    if read(battery / "status") != "Discharging": return "mains", None
    for stored, rate in (("energy_now", "power_now"), ("charge_now", "current_now")):
        have, use = number(battery / stored), number(battery / rate)
        if have is not None and use: return "battery", max(0, int(have / abs(use) * 60))
    return "battery", None


def slow_facts() -> dict:
    """Read every few minutes: each part is tried on its own, and one that cannot be read is simply left out."""
    facts: dict = {}
    try:
        from px_center.update_installer import updated_since_boot
        facts["restart_for"] = list(updated_since_boot()[:3])
    except Exception: pass
    try:
        from px_center.disk_health import DiskHealthCollector
        states = [drive.status.capitalize() for drive in DiskHealthCollector().scan().drives if not drive.removable and drive.status.upper() != "UNKNOWN"]
        if states: facts["drive_health"] = "Bad" if "Bad" in states else "Caution" if "Caution" in states else "Good"
    except Exception: pass
    try:
        from px_center.network_usage import UsageStore
        database = state_directory() / "wifi-usage.sqlite3"
        if database.exists():
            store = UsageStore(database)
            try:
                networks = store.networks()
                if networks:
                    bill = store.billing_usage(networks[0].profile_id, datetime.now())
                    facts["data_used_gb"] = round(bill.used.total_bytes / 1e9, 1); facts["data_limit_gb"] = round(bill.limit_bytes / 1e9, 1) if bill.limit_bytes else None; facts["data_network"] = networks[0].ssid
            finally: store.close()
    except Exception: pass
    return facts


def build_status(readings, now: datetime | None = None, boot: float | None = None, notifications: tuple[int, list[str]] = (0, []),
                 updates: dict | None = None, backup: datetime | None = None, name: str | None = None, power: tuple[str, int | None] = ("", None),
                 task: str = "", hottest_seen: float | None = None, slow: dict | None = None) -> dict:
    """What the phone gets: plain numbers and short words, nothing that identifies files, people or networks."""
    now = now or datetime.now()
    def number(value, digits=0): return round(float(value), digits) if value is not None else None
    uptime = int(now.timestamp() - boot) if boot else None
    return {
        "name": name or socket.gethostname(), "at": now.isoformat(timespec="seconds"),
        "cpu": number(readings.cpu), "memory": number(readings.memory),
        "temperature": number(readings.hottest[1]) if readings.hottest else None,
        "drive_used": number(readings.drive_used), "drive_free_gb": number(readings.drive_free / 1e9, 1) if readings.drive_free is not None else None,
        "battery": readings.battery if readings.has_battery else None, "battery_status": readings.battery_status if readings.has_battery else "",
        "online": readings.connection is not None, "uptime_seconds": uptime,
        "attention": notifications[0], "attention_titles": notifications[1][:3],
        "updates": (updates or {}).get("total"), "security_updates": (updates or {}).get("security"),
        "backup_days": (now - backup).days if backup else None,
        "power": power[0], "battery_minutes": power[1],            # "mains", "battery" or "" (no battery); minutes left at the present rate
        "task": task,                                              # a change still running: this app's ("Installing updates (Fedora packages)") or one started elsewhere ("dnf5 is updating packages, …")
        "connection": readings.connection or "",                   # "Ethernet", or the Wi-Fi network's name
        "temperature_peak": number(hottest_seen),                  # the highest since the status service started
        **{key: value for key, value in (slow or {}).items() if key in ("restart_for", "drive_health", "data_used_gb", "data_limit_gb", "data_network")},
    }


class History:
    """The last six hours of processor use and temperature, one averaged point every five minutes, kept in memory only."""

    def __init__(self, seconds: int = HISTORY_SECONDS, points: int = HISTORY_POINTS) -> None:
        self.seconds, self.points = seconds, points
        self._cpu: list[float | None] = []; self._heat: list[float | None] = []; self._started: float | None = None; self._sums = [0.0, 0, 0.0, 0]

    def add(self, now: float, cpu: float | None, heat: float | None) -> None:
        if self._started is None: self._started = now
        if cpu is not None: self._sums[0] += cpu; self._sums[1] += 1
        if heat is not None: self._sums[2] += heat; self._sums[3] += 1
        if now - self._started >= self.seconds:
            self._cpu.append(round(self._sums[0] / self._sums[1]) if self._sums[1] else None); self._heat.append(round(self._sums[2] / self._sums[3]) if self._sums[3] else None)
            del self._cpu[:-self.points]; del self._heat[:-self.points]
            self._started = now; self._sums = [0.0, 0, 0.0, 0]

    def series(self) -> dict:
        return {"minutes": self.seconds // 60, "cpu": list(self._cpu), "temperature": list(self._heat)}


class Reader:
    """Keeps the figures fresh in the background, so a request is answered at once and never starts a measurement."""

    def __init__(self) -> None:
        from px_center.quick_readings import QuickSampler
        self._sampler = QuickSampler(keep=2); self._lock = threading.Lock(); self._latest: dict | None = None; self._asked = 0.0
        self._peak: float | None = None; self._slow: dict = {}; self._slow_at = 0.0
        self._history = History()

    def pace(self, now: float | None = None) -> float:
        """Seconds until the next measurement: quick while somebody is watching the live page, slow otherwise."""
        with self._lock: recent = (time.monotonic() if now is None else now) - self._asked < LIVE_FOR
        return LIVE_SECONDS if recent else SAMPLE_SECONDS

    def refresh(self) -> None:
        from px_center import backup
        from px_center.notifications import NotificationCenter
        from px_center.update_installer import boot_time
        readings = self._sampler.sample()
        try:
            unread = problems(NotificationCenter().newest_first())
        except Exception: unread = []
        try: updates = json.loads((state_directory() / "updates.json").read_text(encoding="utf-8"))
        except (OSError, ValueError): updates = None
        try: last = backup.last_success(backup.load_config(), backup.load_record())
        except Exception: last = None
        if readings.hottest: self._peak = max(self._peak or 0.0, readings.hottest[1])
        if time.monotonic() - self._slow_at >= SLOW_SECONDS or not self._slow_at: self._slow = slow_facts(); self._slow_at = time.monotonic()
        try:
            from px_center.update_installer import running_change
            change = running_change(state_directory()); task = f"{change.title} ({change.step})" if change is not None else ""
            if change is None:   # package work started somewhere else (a terminal, the software centre) counts as much as our own
                if time.monotonic() - getattr(self, "_outside_at", -1e9) >= OUTSIDE_SECONDS:   # looked for at most this often, not on every reading
                    from px_center import outside_changes
                    self._outside_found = outside_changes.find(own={os.getpid()}); self._outside_at = time.monotonic()
                task = self._outside_found.short if self._outside_found is not None else ""
        except Exception: task = ""
        self._history.add(time.monotonic(), readings.cpu, readings.hottest[1] if readings.hottest else None)
        status = build_status(readings, boot=boot_time(), notifications=(len(unread), unread), updates=updates if isinstance(updates, dict) else None, backup=last,
                              power=power_state(), task=task, hottest_seen=self._peak, slow=self._slow)
        status["history"] = self._history.series()
        with self._lock: self._latest = status

    def latest(self) -> dict | None:
        with self._lock: self._asked = time.monotonic(); return dict(self._latest) if self._latest else None


# ---- the server -------------------------------------------------------------------------------
def make_handler(token: str, latest: Callable[[], dict | None]):
    wanted = status_path(token); page = live_path(token); code = widget_path(token)

    class Handler(BaseHTTPRequestHandler):
        server_version = "status"; sys_version = ""; protocol_version = "HTTP/1.0"
        timeout = 10   # a connection that sends nothing is closed, so idle connections cannot pile up

        def _answer(self, code: int, body: bytes = b"", kind: str = "text/plain") -> None:
            self.send_response(code); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store"); self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Referrer-Policy", "no-referrer")
            # The live page may run its own small script and read this same address; nothing from anywhere else can be loaded into it.
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'"); self.end_headers()
            if body and self.command != "HEAD": self.wfile.write(body)

        def do_GET(self) -> None:
            # One exact address is answered. The comparison takes the same time whatever was sent, so the key cannot be guessed piece by piece.
            asked = self.path.encode("utf-8", "replace")
            if hmac.compare_digest(asked, page.encode()): self._answer(200, LIVE_PAGE.replace("__STATUS__", json.dumps(wanted)).encode("utf-8"), "text/html; charset=utf-8"); return
            if hmac.compare_digest(asked, code.encode()):   # an older pasted script still asks for code here: it gets only a fixed note
                self._answer(200, PASTE_AGAIN.encode("utf-8"), "text/javascript; charset=utf-8"); return
            if not hmac.compare_digest(asked, wanted.encode()): self._answer(404); return
            status = latest()
            if status is None: self._answer(503, b"starting"); return
            self._answer(200, json.dumps(status).encode("utf-8"), "application/json")

        do_HEAD = do_GET

        def _refuse(self) -> None:
            self._answer(405)

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _refuse

        def log_message(self, *_arguments) -> None:   # nothing about who asked is written anywhere
            pass

    return Handler


def serve(address: str, token: str, latest: Callable[[], dict | None], port: int = PORT) -> ThreadingHTTPServer:
    """Listens on the given Tailscale address only; refuses any other address outright."""
    if ipaddress.ip_address(address) not in TAILSCALE_RANGE: raise ValueError("Only a Tailscale address may be listened on.")
    server = LimitedServer((address, port), make_handler(token, latest)); server.daemon_threads = True
    return server


MAX_CONNECTIONS = 8   # a phone widget needs one; more at once is not a phone


class LimitedServer(ThreadingHTTPServer):
    """Serves at most MAX_CONNECTIONS at a time; further ones are closed at once instead of each getting a thread."""
    def __init__(self, *arguments, **keywords) -> None:
        super().__init__(*arguments, **keywords); self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False): self.shutdown_request(request); return
        try: super().process_request(request, client_address)
        except Exception: self._slots.release(); raise

    def process_request_thread(self, request, client_address) -> None:
        try: super().process_request_thread(request, client_address)
        finally: self._slots.release()


def main() -> int:
    """The background service: waits for Tailscale, serves, and follows the address if it changes."""
    token = read_token(create=True); reader = Reader(); stop = threading.Event()
    import signal
    for number in (signal.SIGTERM, signal.SIGINT): signal.signal(number, lambda *_a: stop.set())
    def sampling():
        while not stop.is_set():
            try: reader.refresh()
            except Exception: pass
            waited = 0.0
            while not stop.is_set() and waited < reader.pace():   # looked at again every second, so opening the live page quickens the pace at once
                stop.wait(1); waited += 1
    threading.Thread(target=sampling, daemon=True).start()
    while not stop.is_set():
        address = tailscale_address()
        if address is None: stop.wait(30); continue
        try: server = serve(address, token, reader.latest)
        except OSError: stop.wait(30); continue
        threading.Thread(target=server.serve_forever, daemon=True).start()
        waited = 0
        # The key is looked at every two seconds, so a new key closes the old address almost at once without restarting anything;
        # the Tailscale address (which costs a command to read) once a minute.
        while not stop.is_set() and read_token() == token and (waited % 60 or tailscale_address() == address): stop.wait(2); waited += 2
        server.shutdown(); server.server_close()
        token = read_token(create=True)
    return 0


# ---- turning it on and off --------------------------------------------------------------------
class RemoteService:
    def __init__(self, project_root: Path | None = None, config_home: Path | None = None,
                 runner: Runner = lambda arguments: subprocess.run(arguments, text=True, capture_output=True, timeout=15, check=False)) -> None:
        self.project_root = project_root or Path(__file__).resolve().parents[1]
        self.config_home = config_home or Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")); self.runner = runner

    @property
    def unit_path(self) -> Path:
        return self.config_home / "systemd" / "user" / SERVICE

    def unit(self) -> str:
        from px_center.activity_recorder import unit_text
        return unit_text("PX-CENTER status for the owner's phone (Tailscale only)", self.project_root, "px_center.remote_status", 30, nice=10)

    def _run(self, *arguments: str) -> bool:
        try: return self.runner(["systemctl", "--user", *arguments]).returncode == 0
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return False

    def active(self) -> bool:
        try:
            result = self.runner(["systemctl", "--user", "is-active", SERVICE])
            return result.returncode == 0 and result.stdout.strip() == "active"
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError): return False

    def enable(self) -> bool:
        try:
            self.unit_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True); self.unit_path.write_text(self.unit(), encoding="utf-8"); self.unit_path.chmod(0o600)
        except OSError: return False
        return self._run("daemon-reload") and self._run("enable", "--now", SERVICE) and self.active()

    def disable(self) -> bool:
        if self.unit_path.exists(): self._run("disable", "--now", SERVICE)
        try: self.unit_path.unlink()
        except FileNotFoundError: pass
        except OSError: return False
        self._run("daemon-reload"); return not self.active()

    def restart(self) -> bool:
        """Also clears the system's "started too often" block, which a few restarts in a row would otherwise trip and leave the service stopped."""
        self._run("reset-failed", SERVICE)
        return self._run("restart", SERVICE) and self.active()


# ---- the widget for the phone -----------------------------------------------------------------
def scriptable_script(url: str, live: str = "") -> str:
    """A widget for the iPhone app Scriptable. It only reads the address above and draws what it gets; a tap opens the live page."""
    code = SCRIPT.replace("__URL__", json.dumps(url)).replace("__LIVE__", json.dumps(live))
    return "try {\n" + code + "\n} catch (problem) {\n" + SCRIPT_FAILED + "\n}\n"


PASTE_AGAIN = '''const widget = new ListWidget(); widget.backgroundColor = new Color("#0f1626");
const title = widget.addText("Update this widget"); title.font = Font.boldSystemFont(15); title.textColor = Color.white();
const why = widget.addText("In PX-CENTER: Settings, Phone, Copy Script, then paste it here again."); why.font = Font.systemFont(11); why.textColor = new Color("#ffffff", 0.7);
// ListWidget
if (config.runsInWidget) Script.setWidget(widget); else await widget.presentMedium();
Script.complete();'''


def phone_script(host: str, token: str, port: int = PORT) -> str:
    """What is pasted into Scriptable once: the whole widget, fixed and readable. It only downloads figures (JSON) from
    this computer and draws them; it never downloads or runs code, so even a computer that was taken over cannot run
    anything on the phone through it. An improved widget is pasted again by hand."""
    return scriptable_script(status_url(host, token, port), live_url(host, token, port))


LIVE_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="theme-color" content="#000000"><title>Computer status</title>
<style>
:root{color-scheme:dark}body{margin:0;font:16px -apple-system,system-ui,sans-serif;background:linear-gradient(160deg,#2c2c2e,#000 55%) fixed;color:#fff;min-height:100vh}
main{max-width:560px;margin:0 auto;padding:calc(18px + env(safe-area-inset-top)) 16px 28px}
h1{font-size:22px;margin:0}#when{color:#ffffffa0;font-size:13px;margin:4px 0 16px}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}.card{background:#ffffff12;border:1px solid #ffffff1f;border-radius:18px;padding:14px 16px;backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px)}
.label{font-size:12px;font-weight:700;color:#8e8e93;letter-spacing:.4px}.value{font-size:30px;font-weight:800;margin-top:2px;font-variant-numeric:tabular-nums}
.detail{font-size:12px;color:#ffffffa0;margin-top:2px}.bar{height:6px;border-radius:99px;background:#ffffff22;margin-top:10px;overflow:hidden}.bar i{display:block;height:100%;border-radius:99px;width:0;transition:width .6s}
.good{color:#fff}.warn{color:#ffd60a}.bad{color:#ff453a}.good i{background:#30d158}.warn i{background:#ffd60a}.bad i{background:#ff453a}
#notes{margin-top:14px}.note{background:#ffc85722;border:1px solid #ffc85755;border-radius:14px;padding:10px 14px;margin-top:8px;font-size:14px;color:#ffe2a0}
#lost{display:none;background:#ff6b6b22;border:1px solid #ff6b6b66;border-radius:14px;padding:12px 14px;margin-bottom:14px;font-size:14px}
</style></head><body><main>
<div id="lost">This computer is asleep or off, so it cannot answer. If it is on, check that Tailscale is running on this phone. Trying again…</div>
<h1 id="name">Computer</h1><div id="when">Connecting…</div><div class="grid" id="grid"></div><div id="notes"></div>
</main><script>
const STATUS = __STATUS__;
const tone = (v, warn, bad) => v == null ? "" : v >= bad ? "bad" : v >= warn ? "warn" : "good";
const show = v => v == null ? "\u2013" : v;
function card(label, value, detail, cls, percent) {
  return '<div class="card ' + cls + '"><div class="label">' + label + '</div><div class="value">' + value + '</div><div class="detail">' + detail + '</div>' +
         (percent == null ? "" : '<div class="bar"><i style="width:' + Math.max(0, Math.min(100, percent)) + '%"></i></div>') + '</div>';
}
function safe(text) { const span = document.createElement("span"); span.textContent = text; return span.innerHTML; }
function uptime(seconds) { if (seconds == null) return ""; const d = Math.floor(seconds / 86400), h = Math.floor(seconds % 86400 / 3600), m = Math.floor(seconds % 3600 / 60); return "Up " + (d ? d + " d " : "") + h + " h " + m + " min"; }
let misses = 0;
async function tick() {
  try {
    const reply = await fetch(STATUS, {cache: "no-store"}); if (!reply.ok) throw new Error(reply.status);
    const d = await reply.json(); misses = 0; document.getElementById("lost").style.display = "none";
    document.getElementById("name").textContent = d.name;
    document.getElementById("when").textContent = "Live \u00b7 " + new Date(d.at).toLocaleTimeString() + (d.online ? "" : " \u00b7 the computer has no internet") + " \u00b7 " + uptime(d.uptime_seconds);
    let cards = card("PROCESSOR", show(d.cpu) + "%", "in use now", tone(d.cpu, 70, 90), d.cpu) + card("MEMORY", show(d.memory) + "%", "in use", tone(d.memory, 75, 90), d.memory)
              + card("TEMPERATURE", show(d.temperature) + "\u00b0C", d.temperature_peak == null ? "warmest part" : "highest so far " + d.temperature_peak + "\u00b0C", tone(d.temperature, 75, 90), null) + card("MAIN DRIVE", show(d.drive_used) + "%", show(d.drive_free_gb) + " GB free", tone(d.drive_used, 80, 92), d.drive_used);
    const lasts = d.battery_minutes == null ? "" : " \u00b7 " + (d.battery_minutes >= 60 ? Math.floor(d.battery_minutes / 60) + " h " + (d.battery_minutes % 60) + " min left" : d.battery_minutes + " min left");
    if (d.battery != null) cards += card("BATTERY", d.battery + "%", d.power === "battery" ? "On battery" + lasts : "Plugged in", d.battery <= 15 ? "bad" : d.power === "battery" ? "warn" : "good", d.battery);
    if (d.updates != null) cards += card("UPDATES", d.updates, d.security_updates ? d.security_updates + " for security" : "waiting", d.security_updates ? "warn" : "", null);
    if (d.backup_days != null) cards += card("LAST BACKUP", d.backup_days + " d", "ago", d.backup_days >= 14 ? "warn" : "good", null);
    if (d.drive_health) cards += card("DRIVE HEALTH", safe(d.drive_health), "the drive's own report", d.drive_health === "Good" ? "good" : d.drive_health === "Caution" ? "warn" : "bad", null);
    if (d.connection) cards += card("CONNECTION", "Online", safe(d.connection), "good", null);
    if (d.data_used_gb != null) cards += card("DATA THIS CYCLE", d.data_used_gb + " GB", (d.data_limit_gb ? "of " + d.data_limit_gb + " GB" : "counted") + (d.data_network ? " \u00b7 " + safe(d.data_network) : ""),
                                             d.data_limit_gb && d.data_used_gb >= d.data_limit_gb * 0.8 ? "warn" : "", d.data_limit_gb ? d.data_used_gb / d.data_limit_gb * 100 : null);
    document.getElementById("grid").innerHTML = cards;
    const banners = (d.task ? ['Working now: ' + d.task] : []).concat(d.restart_for && d.restart_for.length ? ['A restart is needed to finish updates (' + d.restart_for.join(", ") + ')'] : []);
    document.getElementById("notes").innerHTML = banners.map(text => '<div class="note">' + safe(text) + '</div>').join("") + d.attention_titles.map(title => '<div class="note">' + safe(title) + '</div>').join("") + (d.attention > d.attention_titles.length ? '<div class="note">and ' + (d.attention - d.attention_titles.length) + ' more</div>' : "");
  } catch (error) { if (++misses >= 2) document.getElementById("lost").style.display = "block"; }
}
tick(); setInterval(() => { if (!document.hidden) tick(); }, 2000); document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
</script></body></html>
"""


SCRIPT_FAILED = r'''  // Said on the widget itself, so a mistake in this code is seen and reported instead of leaving an old picture in place.
  const broken = new ListWidget(); broken.backgroundColor = new Color("#3a1c1c");
  const head = broken.addText("Widget error"); head.font = Font.boldSystemFont(14); head.textColor = Color.white();
  const what = broken.addText(String(problem) + (problem && problem.line ? " (line " + problem.line + ")" : "")); what.font = Font.systemFont(11); what.textColor = new Color("#ffffff", 0.85);
  if (config.runsInWidget) Script.setWidget(broken); else await broken.presentMedium();
  Script.complete();'''


SCRIPT = r'''// PX-CENTER: this computer's status as a home-screen widget (Scriptable).
// It reads one address over Tailscale and shows what it gets. It sends nothing else anywhere.
const URL = __URL__;
const LIVE = __LIVE__;   // tapping the widget opens this page, where the figures move every two seconds

const store = FileManager.local(); const lastFile = store.joinPath(store.documentsDirectory(), "my-computer-last.json");
async function load() {
  const request = new Request(URL); request.timeoutInterval = 8;
  try { const data = await request.loadJSON(); if (data && data.at) { store.writeString(lastFile, JSON.stringify(data)); return data; } } catch (error) {}
  return null;
}
function lastSeen() { try { return store.fileExists(lastFile) ? JSON.parse(store.readString(lastFile)) : null; } catch (error) { return null; } }
function left(minutes) { return minutes === null || minutes === undefined ? "" : minutes >= 60 ? Math.floor(minutes / 60) + " h " + (minutes % 60) + " min left" : minutes + " min left"; }
function colorFor(value, warn, bad) {
  if (value === null || value === undefined) return Color.gray();
  return value >= bad ? new Color("#ff453a") : value >= warn ? new Color("#ffd60a") : Color.white();
}
// One figure on a small "glass" tile: a light, slightly see-through panel with a thin bright edge, an SF Symbol and a rounded number.
// The width a medium or large widget has on this phone (points), by screen width; Apple fixes these per model.
const WIDE = {430: 364, 428: 364, 414: 360, 402: 348, 393: 341, 390: 341, 375: 329, 360: 329, 320: 292};
const INNER = (WIDE[Math.round(Device.screenSize().width)] || Math.round(Device.screenSize().width) - 56) - 28;   // less the card's own padding
const GAP = 7;
// A row of tiles that share the card's width evenly, so every row lines up with the one above it.
function tiles(specs) {
  const row = widget.addStack(); row.spacing = GAP;
  const each = Math.floor((INNER - GAP * (specs.length - 1)) / specs.length);
  for (const spec of specs) figure(row, spec[0], spec[1], spec[2], spec[3], each);
}
// A small line chart on a glass tile. top: the value at the top of the chart, or null to fit the data.
function chart(stack, title, values, top, color, width, unit) {
  const tile = stack.addStack(); tile.layoutVertically(); tile.setPadding(7, 9, 7, 9); tile.cornerRadius = 13; tile.size = new Size(width, 74);
  tile.backgroundColor = new Color("#ffffff", 0.08); tile.borderWidth = 0.5; tile.borderColor = new Color("#ffffff", 0.16);
  const head = tile.addStack(); const name = head.addText(title); name.font = Font.semiboldSystemFont(9); name.textColor = new Color("#8e8e93"); name.lineLimit = 1; name.minimumScaleFactor = 0.7; head.addSpacer();
  tile.addSpacer(4);
  const w = width - 18, h = 42, scale = 3; const known = values.filter(v => v !== null);
  const high = top !== null ? top : Math.max(...known) + 3, low = top !== null ? 0 : Math.min(...known) - 3;
  const draw = new DrawContext(); draw.size = new Size(w * scale, h * scale); draw.opaque = false; draw.respectScreenScale = false;
  const x = i => (values.length === 1 ? 0.5 : i / (values.length - 1)) * (w * scale - 4) + 2, y = v => (1 - (v - low) / Math.max(1, high - low)) * (h * scale - 6) + 3;
  const line = new Path(); let started = false;
  values.forEach((v, i) => { if (v === null) return; const point = new Point(x(i), y(v)); if (started) line.addLine(point); else { line.move(point); started = true; } });
  draw.addPath(line); draw.setStrokeColor(color); draw.setLineWidth(2 * scale); draw.strokePath();
  const picture = tile.addImage(draw.getImage()); picture.imageSize = new Size(w, h);
}
function figure(stack, label, text, color, symbol, width) {
  const tile = stack.addStack(); tile.layoutVertically(); tile.setPadding(7, 9, 7, 9); tile.cornerRadius = 13;
  if (width) tile.size = new Size(width, 52);
  tile.backgroundColor = new Color("#ffffff", 0.08); tile.borderWidth = 0.5; tile.borderColor = new Color("#ffffff", 0.16);
  const top = tile.addStack(); top.centerAlignContent(); top.spacing = 3;
  if (symbol) { try { const image = top.addImage(SFSymbol.named(symbol).image); image.imageSize = new Size(10, 10); image.tintColor = new Color("#8e8e93"); } catch (error) {} }
  const name = top.addText(label); name.font = Font.semiboldSystemFont(9); name.textColor = new Color("#8e8e93"); name.lineLimit = 1; name.minimumScaleFactor = 0.7;   // a long label shrinks a little instead of being cut
  const value = tile.addText(text); value.font = Font.boldRoundedSystemFont(17); value.textColor = color; value.minimumScaleFactor = 0.5; value.lineLimit = 1;
  if (width) { top.addSpacer(); }   // text starts at the tile's left edge
}
function ago(iso) {
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  return minutes < 1 ? "just now" : minutes < 60 ? minutes + " min ago" : Math.round(minutes / 60) + " h ago";
}
const show = v => (v === null || v === undefined) ? "–" : String(v);

// Inside the Scriptable app there is no widget size yet: the large one is shown there, so the preview holds everything.
const family = config.runsInWidget ? (config.widgetFamily || "medium") : "large";
const data = await load();
const widget = new ListWidget();
// A widget cannot see the wallpaper behind it, so real glass is not possible here; this is the nearest look: a soft light from the top left over a deep tint.
widget.backgroundGradient = (() => { const g = new LinearGradient(); g.colors = [new Color("#3a3a3c"), new Color("#1c1c1e"), new Color("#000000")]; g.locations = [0, 0.35, 1];   // Apple's own dark greys: a faint light at the top left falling to black
  g.startPoint = new Point(0, 0); g.endPoint = new Point(1, 1); return g; })();
widget.setPadding(14, 14, 12, 14);

if (data === null) {
  const before = lastSeen();
  const title = widget.addText("Asleep or off"); title.font = Font.boldRoundedSystemFont(18); title.textColor = new Color("#ffd60a");
  widget.addSpacer(4);
  const seen = widget.addText(before ? "Last seen " + ago(before.at) + (before.power === "battery" ? ", on battery at " + before.battery + "%" : "") : "It has not answered yet.");
  seen.font = Font.semiboldSystemFont(12); seen.textColor = Color.white();
  widget.addSpacer(4);
  const why = widget.addText("Nothing is wrong with the widget: a sleeping computer cannot answer. If it is on, check that Tailscale is running on this phone."); why.font = Font.systemFont(11); why.textColor = new Color("#ffffff", 0.7);
} else {
  // A widget is redrawn only now and then, so it shows what changes slowly. The processor and memory move every second: they are on the live page.
  const trouble = data.attention > 0;
  const head = widget.addStack(); head.centerAlignContent();
  try { const icon = head.addImage(SFSymbol.named("laptopcomputer").image); icon.imageSize = new Size(14, 14); icon.tintColor = new Color("#8e8e93"); head.addSpacer(5); } catch (error) {}
  const name = head.addText(data.name); name.font = Font.semiboldRoundedSystemFont(13); name.textColor = new Color("#8e8e93"); name.lineLimit = 1;
  head.addSpacer();
  const dot = head.addText("●"); dot.font = Font.boldSystemFont(11); dot.textColor = trouble ? new Color("#ffd60a") : new Color("#30d158");
  widget.addSpacer(4);
  const state = widget.addText(trouble ? (data.attention === 1 ? "1 thing needs attention" : data.attention + " things need attention") : "On and all good");
  state.font = Font.boldRoundedSystemFont(family === "small" ? 15 : 20); state.textColor = trouble ? new Color("#ffd60a") : Color.white(); state.minimumScaleFactor = 0.7; state.lineLimit = 1;
  // One line under the headline, the most pressing thing first: running on battery, a task at work, a restart waiting, then the first problem.
  const line = data.power === "battery" ? "On battery" + (left(data.battery_minutes) ? " · " + left(data.battery_minutes) : "")
             : data.task ? "Working: " + data.task
             : (data.restart_for && data.restart_for.length) ? "Restart needed to finish updates"
             : (trouble && data.attention_titles.length) ? data.attention_titles[0] : "";
  if (line && family !== "small") {
    const note = widget.addText(line); note.font = Font.systemFont(11); note.textColor = data.power === "battery" ? new Color("#ffd60a") : new Color("#ffffff", 0.8); note.lineLimit = 1;
  }
  widget.addSpacer(8);
  const first = [["TEMP", show(data.temperature) + "°", colorFor(data.temperature, 75, 90), "thermometer.medium"], ["DISK", show(data.drive_used) + "%", colorFor(data.drive_used, 80, 92), "internaldrive"]];
  if (data.battery !== null && data.battery !== undefined) first.push(["BATT", data.battery + "%", data.battery <= 15 ? new Color("#ff453a") : data.power === "battery" ? new Color("#ffd60a") : Color.white(), data.power === "battery" ? "battery.50" : "battery.100.bolt"]);
  if (family !== "small" && data.updates !== null && data.updates !== undefined) first.push(["UPDATES", String(data.updates), data.security_updates > 0 ? new Color("#ffd60a") : Color.white(), "arrow.down.circle"]);
  if (family === "small") { const row = widget.addStack(); row.spacing = GAP; for (const spec of first) figure(row, spec[0], spec[1], spec[2], spec[3]); }
  else if (family !== "large") tiles(first);
  else {
    // The large size is laid out like the live page: two columns of cards, each with a figure, a line of detail and, where it helps, a bar.
    const white = Color.white(), yellow = new Color("#ffd60a"), red = new Color("#ff453a"), green = new Color("#30d158");
    const none = v => v === null || v === undefined;
    const cards = [
      ["TEMPERATURE", show(data.temperature) + "°C", none(data.temperature_peak) ? "warmest part" : "highest so far " + data.temperature_peak + "°C", colorFor(data.temperature, 75, 90), null, null],
      ["MAIN DRIVE", show(data.drive_used) + "%", show(data.drive_free_gb) + " GB free", colorFor(data.drive_used, 80, 92), data.drive_used, data.drive_used >= 92 ? red : data.drive_used >= 80 ? yellow : green],
    ];
    if (!none(data.battery)) cards.push(["BATTERY", data.battery + "%", data.power === "battery" ? "On battery" + (left(data.battery_minutes) ? " · " + left(data.battery_minutes) : "") : "Plugged in",
                                         data.battery <= 15 ? red : data.power === "battery" ? yellow : white, data.battery, data.battery <= 15 ? red : data.power === "battery" ? yellow : green]);
    if (!none(data.updates)) cards.push(["UPDATES", String(data.updates), data.security_updates > 0 ? data.security_updates + " for security" : "waiting", data.security_updates > 0 ? yellow : white, null, null]);
    if (!none(data.data_used_gb)) { const share = data.data_limit_gb ? data.data_used_gb / data.data_limit_gb * 100 : null;
      cards.push(["DATA THIS CYCLE", data.data_used_gb + " GB", (data.data_limit_gb ? "of " + data.data_limit_gb + " GB" : "counted") + (data.connection ? " · " + data.connection : ""), share !== null && share >= 80 ? yellow : white, share, share !== null && share >= 80 ? yellow : green]); }
    else if (data.drive_health) cards.push(["DRIVE HEALTH", data.drive_health, "the drive's own report", data.drive_health === "Bad" ? red : data.drive_health === "Caution" ? yellow : white, null, null]);
    cards.push(["LAST BACKUP", none(data.backup_days) ? "None yet" : data.backup_days + " d ago", none(data.backup_days) ? "nothing copied so far" : "of your folders", none(data.backup_days) || data.backup_days >= 14 ? yellow : white, null, null]);
    const half = Math.floor((INNER - GAP) / 2);
    for (let index = 0; index < Math.min(6, cards.length); index += 2) {
      if (index) widget.addSpacer(GAP);
      const pair = widget.addStack(); pair.spacing = GAP;
      for (const card of cards.slice(index, index + 2)) {
        const box = pair.addStack(); box.layoutVertically(); box.setPadding(8, 11, 8, 11); box.cornerRadius = 15; box.size = new Size(half, 76);
        box.backgroundColor = new Color("#ffffff", 0.08); box.borderWidth = 0.5; box.borderColor = new Color("#ffffff", 0.16);
        const top = box.addStack(); const label = top.addText(card[0]); label.font = Font.boldSystemFont(8.5); label.textColor = new Color("#8e8e93"); label.lineLimit = 1; top.addSpacer();
        const value = box.addText(card[1]); value.font = Font.heavyRoundedSystemFont(21); value.textColor = card[3]; value.lineLimit = 1; value.minimumScaleFactor = 0.6;
        const detail = box.addText(card[2]); detail.font = Font.systemFont(9.5); detail.textColor = new Color("#8e8e93"); detail.lineLimit = 1; detail.minimumScaleFactor = 0.8;
        box.addSpacer();
        if (card[4] !== null && card[4] !== undefined) {
          const track = box.addStack(); const full = half - 22; track.size = new Size(full, 4); track.cornerRadius = 2; track.backgroundColor = new Color("#ffffff", 0.14);
          const wide = Math.max(4, Math.round(full * Math.max(0, Math.min(100, card[4])) / 100));
          const fill = track.addStack(); fill.size = new Size(wide, 4); fill.cornerRadius = 2; fill.backgroundColor = card[5];
          // The rest is given its exact length: a spacer left to size itself keeps a least width of its own, which pushed a full bar out of place and left a gap at its end.
          if (full - wide > 0) track.addSpacer(full - wide);
        }
      }
    }
  }
  widget.addSpacer();
  const foot = widget.addText("As of " + ago(data.at) + (data.online ? "" : " · no internet") + (LIVE ? " · tap for live" : "")); foot.font = Font.systemFont(10); foot.textColor = new Color("#636366"); foot.lineLimit = 1;
}
if (LIVE) widget.url = LIVE;
// iOS decides when a widget is redrawn; this asks for five minutes, and iOS may still wait longer. The live page is for "right now".
widget.refreshAfterDate = new Date(Date.now() + 5 * 60 * 1000);
if (config.runsInWidget) Script.setWidget(widget); else await widget.presentLarge();
Script.complete();
'''


if __name__ == "__main__":
    raise SystemExit(main())
