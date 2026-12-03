"""How good the internet connection is: speed both ways, delay idle and under load, jitter and lost packets, measured
against Cloudflare's public speed test servers (the ones speed.cloudflare.com uses), only when the person presses Test.

What is measured, and how:
- Delay: small requests on one open connection, each timed and the server's own processing time (its Server-Timing
  header) taken off. The middle value is the delay; jitter is how much one differs from the next, on average.
- Speed: files of growing size downloaded and uploaded; each gives a speed, and the reported one is the 90th percentile,
  as Cloudflare reports it. Larger files are only tried when the smaller ones were quick, so a slow line is not kept busy.
- Delay under load: the same small requests on a second connection while the files move. A line whose delay rises a
  lot when it is used ("bufferbloat") makes calls and games stutter even when its speed looks fine.
- Lost packets: Cloudflare's own page measures this through the browser (WebRTC), which an app cannot use. Here it is
  50 pings to Cloudflare's 1.1.1.1, a close stand-in, and it is said so.

Nothing about the person is sent. The public address Cloudflare sees is shown only on request and is not saved."""
from __future__ import annotations

from px_center.private_files import open_private, private_folder, write_private

import http.client
import json
import os
import re
import statistics
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

HOST = "speed.cloudflare.com"
HEADERS = {"User-Agent": "px-center-speed-test", "Referer": f"https://{HOST}/"}   # its meta answer needs the referrer
PING_TARGET = "1.1.1.1"
KEEP = 50   # results kept in the history
BUDGET = 15.0    # seconds each direction may take before it stops with what it has
LARGEST = 5.0    # a larger file is tried only if one would take at most this many seconds


class Cancelled(Exception):
    pass


@dataclass
class Result:
    when: str                       # ISO time
    download: float | None          # Mbit/s
    upload: float | None
    idle: float | None              # ms
    loaded: float | None            # ms, while the files moved
    jitter: float | None            # ms
    loss: float | None              # percent, from pings
    provider: str = ""
    server: str = ""                # "Marseille, FR"
    used: int = 0                   # bytes moved by the test
    address: str = field(default="", compare=False)   # shown on request, never saved
    # What happened during the test, for its charts: (seconds from the start, value). Kept for the newest test only.
    download_trace: list = field(default_factory=list)   # Mbit/s per file
    upload_trace: list = field(default_factory=list)
    idle_trace: list = field(default_factory=list)       # ms per small request, line idle
    loaded_trace: list = field(default_factory=list)     # ms per small request while the files moved


def percentile(values: list[float], share: float) -> float | None:
    """The value below which ``share`` of them fall (0.9: the 90th percentile), between neighbours like a spreadsheet."""
    values = sorted(values)
    if not values: return None
    at = (len(values) - 1) * share; low = int(at); high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (at - low)


def speed_of(measured: list[tuple[int, float]]) -> float | None:
    """The speed to report: the middle one of the largest files tried. Small files never reach a line's full speed,
    and one lucky reading should not stand for the whole test."""
    if not measured: return None
    largest = max(size for size, _speed in measured)
    return statistics.median(speed for size, speed in measured if size == largest)


def jitter_of(delays: list[float]) -> float | None:
    """The average change from one delay to the next."""
    return statistics.fmean(abs(b - a) for a, b in zip(delays, delays[1:])) if len(delays) > 1 else None


def server_time(header: str | None) -> float:
    """Milliseconds the server spent itself, from its Server-Timing header ("cfSpeedEdge;dur=4, cfSpeedWorker;dur=60")."""
    return sum(float(value) for value in re.findall(r"dur=([\d.]+)", header or "") if value) if header else 0.0


def loss_from_ping(text: str) -> float | None:
    match = re.search(r"([\d.]+)% packet loss", text or "")
    return float(match.group(1)) if match else None


# ---- what the figures mean ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Verdict:
    stars: int          # 1 to 5
    why: str            # one plain sentence


def _clamp(stars: float) -> int:
    return max(1, min(5, round(stars)))


def watching(r: Result) -> Verdict:
    down = r.download or 0
    stars = 5 if down >= 25 else 4 if down >= 15 else 3 if down >= 8 else 2 if down >= 4 else 1
    if (r.loss or 0) > 2: stars -= 1
    why = ("4K plays smoothly" if stars >= 5 else "HD plays smoothly; 4K may pause to load" if stars >= 3 else
           "HD may pause to load; lower quality plays" if stars == 2 else "Even standard quality may pause to load")
    return Verdict(_clamp(stars), why)


def gaming(r: Result) -> Verdict:
    stars = 5.0; reasons = []
    delay = r.loaded if r.loaded is not None else r.idle
    if delay is not None and delay > 100: stars -= 2; reasons.append("delay")
    elif delay is not None and delay > 50: stars -= 1; reasons.append("delay")
    if r.jitter is not None and r.jitter > 30: stars -= 2; reasons.append("jitter")
    elif r.jitter is not None and r.jitter > 10: stars -= 1; reasons.append("jitter")
    if r.loss is not None and r.loss > 1: stars -= 1; reasons.append("lost packets")
    why = "Fine for online play" if not reasons else f"{_join(reasons).capitalize()} too high for fast online games"
    return Verdict(_clamp(stars), why)


def calls(r: Result) -> Verdict:
    stars = 5.0; problems = []
    if r.upload is not None and r.upload < 1.5: stars -= 2; problems.append("your video may look blurry to others")
    elif r.upload is not None and r.upload < 3: stars -= 1; problems.append("HD video may drop to lower quality")
    if (r.loaded or r.idle or 0) > 150 or (r.jitter or 0) > 30: stars -= 1.5; problems.append("expect short freezes")
    if (r.loss or 0) > 1: stars -= 1; problems.append("sound may cut out")
    why = "Smooth HD calls" if not problems else _join(problems)[0].upper() + _join(problems)[1:]
    return Verdict(_clamp(stars), why)


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def headline(r: Result) -> str:
    """One sentence on the speed, against what everyday use needs."""
    down, up = r.download or 0, r.upload or 0
    speed = ("Slow for today's use" if down < 10 else "Enough for everyday use" if down < 25 else "Good" if down < 100 else "Fast")
    need = "a 4K film needs about 25 Mbit/s, an HD video call about 3 Mbit/s each way"
    tighter = " Upload is the tighter one." if up < 3 and up < down / 3 else ""
    return f"{speed}: {need}.{tighter}"


def quality_notes(r: Result) -> dict[str, tuple[str, str]]:
    """For each figure: (tone: good / caution / bad, a short note)."""
    notes = {}
    if r.idle is not None:
        notes["idle"] = ("good" if r.idle < 50 else "caution" if r.idle < 120 else "bad", "How long a request takes to come back")
    if r.loaded is not None and r.idle:
        # Judged by the delay added while the line is busy, in ms (as bufferbloat grades are): a rise from 11 to 24 ms is
        # twice as much but nobody notices it, while 40 to 200 ms makes calls lag.
        added = max(0.0, r.loaded - r.idle)
        if added < 30 or r.loaded / r.idle < 1.5:
            notes["loaded"] = ("good", "Stays steady when the line is used" if added < 5 else f"Up {added:.0f} ms when the line is used: hardly noticed")
        elif added < 100:
            notes["loaded"] = ("caution", f"Up {added:.0f} ms when the line is used: calls may lag while something downloads")
        else:
            notes["loaded"] = ("bad", f"Up {added:.0f} ms when the line is used: the line chokes under load")
    if r.jitter is not None:
        notes["jitter"] = ("good" if r.jitter < 10 else "caution" if r.jitter < 30 else "bad", "How much the delay jumps around")
    if r.loss is not None:
        notes["loss"] = ("good" if r.loss == 0 else "caution" if r.loss <= 1 else "bad",
                         "None lost" if r.loss == 0 else "Above 1% calls and games stutter" if r.loss > 1 else "A few lost; usually unnoticed")
    return notes


# ---- the history -------------------------------------------------------------------------------------------------------
def history_path() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "px-center" / "speed-tests.json"


def load_history(path: Path | None = None) -> list[Result]:
    try: raw = json.loads((path or history_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError): return []
    names = set(Result.__dataclass_fields__) - {"address"}
    return [Result(**{key: item.get(key) for key in names if key in item}) for item in raw if isinstance(item, dict) and "when" in item][-KEEP:]


def save_result(result: Result, path: Path | None = None) -> None:
    path = path or history_path()
    kept = [asdict(item) for item in load_history(path)] + [asdict(result)]
    for item in kept:
        item.pop("address", None)
        if item is not kept[-1]:
            for key in ("download_trace", "upload_trace", "idle_trace", "loaded_trace"): item[key] = []   # the file stays small
    write_private(path, json.dumps(kept[-KEEP:]))


PING_TIMEOUT = 40          # seconds the 50 pings may take on a bad line; waited for in full
MAX_ANSWER = 30_000_000    # bytes read from one answer at most: the largest file asked for is 25 MB


# ---- measuring ---------------------------------------------------------------------------------------------------------
class SpeedTest:
    """One run. ``progress(fraction, words)`` is called from the worker thread; ``cancelled()`` stops it between steps."""

    def __init__(self, connect: Callable[[], http.client.HTTPConnection] | None = None, ping: Callable[[], str] | None = None,
                 clock: Callable[[], float] = time.perf_counter) -> None:
        self.connect = connect or (lambda: http.client.HTTPSConnection(HOST, timeout=30))
        self.ping = ping or (lambda: subprocess.run(["ping", "-c", "50", "-i", "0.2", "-W", "2", "-q", PING_TARGET],
                                                    capture_output=True, text=True, timeout=PING_TIMEOUT).stdout)
        self.clock = clock; self.used = 0; self._began = 0.0; self._trace: dict[str, list] = {}
        self.on_sample: Callable[[str, float, float], None] = lambda _kind, _seconds, _value: None   # each reading as it comes, for live charts

    def _request(self, connection, method: str, path: str, body: bytes | None = None) -> tuple[float, float, float, dict, bytes]:
        """(seconds to the answer's first line, seconds to its end, server ms, headers, body)."""
        start = self.clock()
        connection.request(method, path, body=body, headers=HEADERS)
        response = connection.getresponse(); first = self.clock()
        data = response.read(MAX_ANSWER + 1); end = self.clock()
        if len(data) > MAX_ANSWER: raise OSError("the speed server sent far more than was asked for")
        if response.status != 200: raise OSError(f"the speed server answered {response.status}")
        self.used += len(data) + len(body or b"")
        headers = {key.lower(): value for key, value in response.getheaders()}
        return first - start, end - start, server_time(response.getheader("Server-Timing")), headers, data

    def delays(self, connection, count: int, cancelled: Callable[[], bool], gap: float = 0.0, trace: str = "idle") -> list[float]:
        found = []
        for _ in range(count):
            if cancelled(): raise Cancelled()
            first, _end, server, _h, _d = self._request(connection, "GET", "/__down?bytes=0")
            found.append(max(0.1, first * 1000 - server))
            self._trace.setdefault(trace, []).append((round(self.clock() - self._began, 2), round(found[-1], 1))); self.on_sample(trace, *self._trace[trace][-1])
            if gap: time.sleep(gap)
        return found

    def run(self, progress: Callable[[float, str], None] = lambda *_a: None, cancelled: Callable[[], bool] = lambda: False) -> Result:
        self.used = 0; self._began = self.clock(); self._trace = {}
        main = self.connect(); loaded: list[float] = []; stop = threading.Event()
        lost: list[float | None] = [None]
        pinger = threading.Thread(target=lambda: lost.__setitem__(0, self._loss()), daemon=True); pinger.start()
        try:
            progress(0.02, "Finding the test server…")
            meta = {}
            try:
                main.request("GET", "/meta", headers=HEADERS); answer = main.getresponse(); text = answer.read(64_000)
                meta = json.loads(text) if answer.status == 200 else {}
                if not isinstance(meta, dict): meta = {}
            except (OSError, ValueError): meta = {}
            progress(0.06, "Measuring the delay…")
            idle = self.delays(main, 20, cancelled)

            def watch() -> None:   # the delay on a second connection while the files move
                side = self.connect()
                try:
                    while not stop.is_set():
                        try: loaded.extend(self.delays(side, 1, lambda: stop.is_set(), gap=0.25, trace="loaded"))
                        except (Cancelled, OSError): break
                finally: side.close()
            watcher = threading.Thread(target=watch, daemon=True); watcher.start()
            trip = statistics.median(idle) / 1000   # one round trip, taken off each file's time
            downs = self._transfer(main, "down", progress, cancelled, 0.10, 0.62, trip)
            ups = self._transfer(main, "up", progress, cancelled, 0.62, 0.92, trip)
            stop.set(); watcher.join(5)
            progress(0.95, "Counting lost packets…"); pinger.join(PING_TIMEOUT + 5)   # longer than ping may take, or its figure is lost
        finally:
            stop.set(); main.close()
        colo = meta.get("colo") if isinstance(meta.get("colo"), dict) else {}
        progress(1.0, "Done")
        return Result(datetime.now().isoformat(timespec="seconds"), speed_of(downs), speed_of(ups),
                      statistics.median(idle) if idle else None, statistics.median(loaded) if loaded else None, jitter_of(idle), lost[0],
                      str(meta.get("asOrganization") or ""), ", ".join(str(part) for part in (colo.get("city"), colo.get("cca2")) if part),
                      self.used, str(meta.get("clientIp") or ""), self._trace.get("down", []), self._trace.get("up", []),
                      self._trace.get("idle", []), self._trace.get("loaded", []))

    def _loss(self) -> float | None:
        try: return loss_from_ping(self.ping())
        except (OSError, subprocess.TimeoutExpired): return None

    def _transfer(self, connection, way: str, progress, cancelled, start: float, end: float, trip: float) -> list[tuple[int, float]]:
        """(file size, Mbit/s) for files of growing size; a size is only tried when the one before was quick. A file's time
        is from asking to the end of its answer, less one round trip (the time the first byte takes to arrive)."""
        # 100 kB files only warm the connection up (they never reach full speed); 1 MB files are always measured.
        plan = [(100_000, 3), (1_000_000, 5), (10_000_000, 3), (25_000_000, 2)] if way == "down" else [(100_000, 3), (1_000_000, 4), (10_000_000, 2)]
        speeds: list[tuple[int, float]] = []; steps = sum(count for _size, count in plan); done = 0; began = self.clock()
        for index, (size, count) in enumerate(plan):
            took = []
            for _ in range(count):
                if cancelled(): raise Cancelled()
                if self.clock() - began > BUDGET and sum(1 for measured, _s in speeds if measured >= 1_000_000) >= 2: return speeds   # enough measured: a slow line is not kept busy
                progress(start + (end - start) * done / steps, f"{'Download' if way == 'down' else 'Upload'} · {size // 1000 if size < 1_000_000 else size // 1_000_000} {'kB' if size < 1_000_000 else 'MB'}")
                if way == "down":
                    _first, total, _server, _h, _d = self._request(connection, "GET", f"/__down?bytes={size}")
                else:   # the server answers once it has the whole file
                    total, _end, _server, _h, _d = self._request(connection, "POST", "/__up", body=b"0" * size)
                seconds = max(total - trip, total * 0.25, 1e-3)   # never less than a quarter of what was seen
                speeds.append((size, size * 8 / seconds / 1e6)); took.append(seconds); done += 1
                self._trace.setdefault(way, []).append((round(self.clock() - self._began, 2), round(speeds[-1][1], 2))); self.on_sample(way, *self._trace[way][-1])
            following = plan[index + 1][0] if index + 1 < len(plan) else None
            if following is None or (size >= 1_000_000 and statistics.median(took) * following / size > LARGEST): break   # the next size would take too long
        return speeds
