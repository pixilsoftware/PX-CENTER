"""Checking whether the internet works, one step at a time, and measuring download speed (GTK-free).

Nothing here runs by itself: each check starts only when the person presses its button, because both contact
other computers. The connection check talks to the router, then to fedoraproject.org (the address Fedora itself
uses to notice a sign-in page), and to 1.1.1.1 only when names cannot be looked up. The speed measurement downloads
test data from speed.cloudflare.com and says how much data it used. No personal details are sent with either.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
import json
import os
import re
import socket
import subprocess
import time
from typing import Callable
import urllib.error
import urllib.request

CHECK_HOST = "fedoraproject.org"
CHECK_URL = f"http://{CHECK_HOST}/static/hotspot.txt"   # answers "OK"; anything else means a sign-in page is in the way
FALLBACK_ADDRESS = "1.1.1.1"                             # reached by number, only to tell "no names" from "no internet"
SPEED_HOST = "speed.cloudflare.com"
SPEED_BYTES = 10_000_000    # the most test data one measurement downloads
SPEED_SECONDS = 6           # and the longest it runs
SLOW_ROUTER_MS = 100
ADDRESS = re.compile(r"[0-9A-Fa-f:.]{3,45}")

Run = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True)
class CheckStep:
    name: str
    ok: bool | None     # None: not checked, because an earlier step already answered the question
    text: str


@dataclass(frozen=True)
class ConnectionCheck:
    working: bool
    verdict: str        # one sentence: does the internet work?
    advice: str         # what to do about it; empty when nothing needs doing
    steps: tuple[CheckStep, ...]


@dataclass(frozen=True)
class SpeedResult:
    megabits: float     # per second
    bytes_used: int
    seconds: float

    @property
    def text(self) -> str:
        return f"{self.megabits:.1f} Mbit/s ({self.megabits / 8:.1f} MB/s)" if self.megabits >= 1 else f"{self.megabits * 1000:.0f} kbit/s"


def _run(arguments: list[str], timeout: float = 12) -> subprocess.CompletedProcess:
    # English output whatever the desktop's language: "% packet loss" is read from it.
    return subprocess.run(arguments, capture_output=True, text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL,
                          env={**os.environ, "LC_ALL": "C.UTF-8"})


def connection_kind(device: str) -> str:
    """The kind of connection in plain words, from the device's name."""
    if device.startswith(("wl", "ww")): return "Wi-Fi" if device.startswith("wl") else "mobile broadband"
    if device.startswith(("en", "eth")): return "a network cable"
    if device.startswith(("tun", "tap", "wg", "tailscale", "ppp")): return "a VPN"
    return device


def default_route(run: Run = _run) -> tuple[str, str] | None:
    """(router address, device) of the connection in use, or None when this computer is not connected to a network."""
    try: routes = json.loads(run(["ip", "-j", "route", "show", "default"]).stdout or "[]")
    except (OSError, ValueError, subprocess.TimeoutExpired): return None
    for route in routes if isinstance(routes, list) else []:
        gateway, device = route.get("gateway"), route.get("dev")
        if isinstance(gateway, str) and isinstance(device, str) and ADDRESS.fullmatch(gateway): return gateway, device
    return None


def ping(address: str, run: Run = _run) -> tuple[float | None, int | None]:
    """(average answer time in milliseconds or None, share of pings lost in percent) for three pings. The share is None
    when nothing could be measured (no ping tool, an answer that cannot be read): that is not the same as all lost."""
    if not ADDRESS.fullmatch(address): return None, None
    try: output = run(["ping", "-n", "-c", "3", "-W", "2", address]).stdout
    except FileNotFoundError: return None, None
    except (OSError, subprocess.TimeoutExpired): return None, 100
    lost = re.search(r"(\d+)% packet loss", output or ""); times = re.search(r"= [\d.]+/([\d.]+)/", output or "")
    return (float(times.group(1)) if times else None), (int(lost.group(1)) if lost else None)


def resolve(host: str = CHECK_HOST, timeout: float = 5) -> float | None:
    """How long looking up a name took, in milliseconds, or None when it could not be looked up in time."""
    started = time.monotonic()
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        pool.submit(socket.getaddrinfo, host, 80).result(timeout=timeout)
        return (time.monotonic() - started) * 1000
    except (FutureTimeout, OSError):
        return None
    finally:
        pool.shutdown(wait=False)


def fetch(url: str = CHECK_URL, timeout: float = 6) -> str:
    """"ok" when the test page arrives as expected, "portal" when something else answers in its place, "failed" otherwise."""
    request = urllib.request.Request(url, headers={"User-Agent": "connection-check"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return "ok" if response.read(64).strip() == b"OK" else "portal"
    except urllib.error.HTTPError:
        return "portal"   # a page answered, but not the one asked for
    except (OSError, ValueError):
        return "failed"


def check_connection(run: Run = _run, look_up: Callable[[], float | None] = resolve, load: Callable[[], str] = fetch) -> ConnectionCheck:
    """Walk from this computer outwards (network, router, names, a web page) and say in plain words where it stops."""
    route = default_route(run)
    if route is None:
        return ConnectionCheck(False, "This computer is not connected to a network.", "Connect to Wi-Fi or plug in a network cable, then check again.",
                               (CheckStep("Network", False, "No connection is in use."),))
    gateway, device = route
    steps = [CheckStep("Network", True, f"Connected through {connection_kind(device)}.")]
    router_ms, router_lost = ping(gateway, run)
    router_ok = router_ms is not None and router_lost is not None and router_lost < 100
    if router_lost is None and router_ms is None:   # not measured: never reported as a router that does not answer
        steps.append(CheckStep("Router", None, "Not tried: the ping tool (package iputils) is not installed."))
    else:
        steps.append(CheckStep("Router", router_ok, f"Your router answers in {router_ms:.0f} ms." + (f" {router_lost}% of the test messages were lost." if router_lost else "")
                               if router_ok else "Your router did not answer the test messages."))
    names_ms = look_up()
    steps.append(CheckStep("Names", names_ms is not None, f"Website names are looked up in {names_ms:.0f} ms." if names_ms is not None else "Website names could not be looked up."))
    if names_ms is None:
        steps.append(CheckStep("Websites", None, "Not tried, because names could not be looked up."))
        outside_ms, outside_lost = ping(FALLBACK_ADDRESS, run)
        if outside_ms is not None and outside_lost is not None and outside_lost < 100:
            return ConnectionCheck(False, "The internet is reachable, but website names cannot be looked up.",
                                   "Restart your router. If it stays this way, the name service (DNS) of this network is not answering; your internet provider can help.", tuple(steps))
        if router_ok:
            return ConnectionCheck(False, "Your router is reachable, but the internet behind it is not.",
                                   "Restart your router. If that does not help, the problem is on your internet provider's side.", tuple(steps))
        if router_lost is None and router_ms is None:
            return ConnectionCheck(False, "Website names cannot be looked up.", "Restart your router. If it stays this way, your internet provider can help.", tuple(steps))
        return ConnectionCheck(False, "Your router is not answering.", "Move closer to the Wi-Fi or check the cable, then restart the router.", tuple(steps))
    page = load()
    if page == "ok":
        steps.append(CheckStep("Websites", True, "A test page loaded correctly."))
        weak = router_ok and (router_ms > SLOW_ROUTER_MS or (router_lost or 0) > 0)
        return ConnectionCheck(True, "The internet is working.",
                               "The link to your router is slow or losing messages: move closer to it, or use a cable." if weak else "", tuple(steps))
    if page == "portal":
        steps.append(CheckStep("Websites", False, "A different page answered instead of the test page."))
        return ConnectionCheck(False, "A sign-in page is in the way.",
                               "Open a web browser: this network (a hotel, café or guest network) wants you to sign in or accept its terms first.", tuple(steps))
    steps.append(CheckStep("Websites", False, "The test page did not load."))
    return ConnectionCheck(False, "Website names are found, but pages do not load.",
                           "Something between this computer and the internet is blocking it. Turn off any VPN and try again; then restart the router.", tuple(steps))


def measure_download(open_url=urllib.request.urlopen, clock: Callable[[], float] = time.monotonic,
                     limit: int = SPEED_BYTES, seconds: float = SPEED_SECONDS) -> SpeedResult:
    """Download test data for a few seconds and report the speed. Raises OSError with a plain message when it cannot."""
    request = urllib.request.Request(f"https://{SPEED_HOST}/__down?bytes={int(limit)}", headers={"User-Agent": "connection-check"})
    received = 0
    try:
        with open_url(request, timeout=10) as response:
            started = clock()
            while received < limit and clock() - started < seconds:
                block = response.read(65536)
                if not block: break
                received += len(block)
            elapsed = clock() - started
    except (OSError, ValueError) as error:
        raise OSError("The test server could not be reached. Check the connection first.") from error
    if received <= 0 or elapsed <= 0: raise OSError("No test data arrived.")
    return SpeedResult(received * 8 / elapsed / 1_000_000, received, elapsed)
