"""How busy the graphics card that drives the screen is, read the same way as the top bar (readings.js readGpu).

AMD says it directly (gpu_busy_percent). Intel counts the time it spent idle (RC6 residency): the rest of the time
between two readings was busy, so the first reading has no figure yet. A second card is only asked whether it is
asleep: reading it would wake it up and keep it awake, which costs battery."""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

MAKERS = {"0x8086": "Intel", "0x1002": "AMD", "0x10de": "NVIDIA"}


@dataclass(frozen=True)
class GpuLoad:
    maker: str              # "Intel", "AMD", "NVIDIA" or "Graphics"
    busy: float | None      # percent, None until known or when the driver does not say
    asleep: bool = False


def _text(path: Path) -> str | None:
    try: return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError): return None


def _number(path: Path) -> float | None:
    text = _text(path)
    try: return float(text) if text is not None else None
    except ValueError: return None


class GpuMeter:
    def __init__(self, drm: Path = Path("/sys/class/drm"), clock: Callable[[], float] = time.monotonic) -> None:
        self.drm = drm; self.clock = clock; self._idle: tuple[float, float] | None = None   # (idle ms, when)

    def main_card(self) -> Path | None:
        """The card that drives the screen (boot_vga), else the first one."""
        cards = sorted((card for card in self.drm.glob("card*") if card.name[4:].isdigit()), key=lambda card: int(card.name[4:]))
        return next((card for card in cards if _text(card / "device" / "boot_vga") == "1"), cards[0] if cards else None)

    def sample(self) -> GpuLoad | None:
        """None when this computer shows no graphics card at all."""
        card = self.main_card()
        if card is None: return None
        maker = MAKERS.get(_text(card / "device" / "vendor") or "", "Graphics")
        if _text(card / "device" / "power" / "runtime_status") == "suspended": self._idle = None; return GpuLoad(maker, None, True)
        busy = _number(card / "device" / "gpu_busy_percent")
        if busy is not None: return GpuLoad(maker, max(0.0, min(100.0, busy)))
        idle, now = _number(card / "gt" / "gt0" / "rc6_residency_ms"), self.clock()
        before, self._idle = self._idle, ((idle, now) if idle is not None else None)
        if idle is None or before is None or now <= before[1]: return GpuLoad(maker, None)
        return GpuLoad(maker, max(0.0, min(100.0, 100 * (1 - (idle - before[0]) / ((now - before[1]) * 1000)))))
