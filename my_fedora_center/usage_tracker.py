"""User-service entry point for passive network usage tracking (Wi-Fi and cable)."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
import signal
import subprocess
import time

from my_fedora_center.network import NetworkCollector
from my_fedora_center.network_usage import PassiveUsageTracker, UsageStore


def notify(title: str, body: str) -> bool:
    """Best-effort local desktop notification; never contacts a network service."""
    try:
        return subprocess.run(["notify-send", "--app-name=My Fedora Center", title, body], text=True, capture_output=True, timeout=3, check=False).returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


FULL_EVERY = 8  # samples: the connection itself (network, profile) is re-read about once a minute
SETTLE = 3      # full readings after a link changed: joining a network takes a few seconds after the cable or radio comes up


def settle_after(marks: dict | None, seen: dict, remaining: int) -> int:
    """How many more samples must read everything: SETTLE again whenever a link changed, else one fewer."""
    return SETTLE if marks is not None and seen != marks else max(0, remaining - 1)


def next_snapshot(collector, previous, ticks: int, changed: bool = False):
    """Byte counters every sample straight from /sys; the full NetworkManager reading only every
    FULL_EVERY samples, or when there is none yet. Keeps the tracker from starting nmcli and ip
    several times every 8 seconds, all day."""
    if previous is None or changed or ticks % FULL_EVERY == 0:   # changed: a cable was plugged or pulled, or Wi-Fi joined another network
        return collector.collect()
    counters = collector.counters(tuple(item.name for item in previous.interfaces))
    interfaces = tuple(replace(item, rx_bytes=counters.get(item.name, (None, None))[0], tx_bytes=counters.get(item.name, (None, None))[1])
                       for item in previous.interfaces)
    return replace(previous, checked_at=datetime.now(), interfaces=interfaces)


def main() -> int:
    running = True
    def stop(_signum, _frame):
        nonlocal running
        running = False
    signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
    store = UsageStore(); tracker = PassiveUsageTracker(store, notifier=notify)
    collector = NetworkCollector(); snapshot = None; ticks = 0; marks = None; settling = 0
    try:
        while running:
            try:
                seen = collector.link_marks(); settling = settle_after(marks, seen, settling); marks = seen
                snapshot = next_snapshot(collector, snapshot, ticks, changed=settling > 0); tracker.observe(snapshot)
            except OSError:
                snapshot = None
            ticks += 1
            for _ in range(8):
                if not running: break
                time.sleep(1)
    finally:
        tracker.stop(datetime.now()); store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
