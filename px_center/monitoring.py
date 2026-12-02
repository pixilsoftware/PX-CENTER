"""Small lifecycle guard for GLib-backed periodic monitoring."""
from __future__ import annotations

from collections.abc import Callable


class RepeatingTimer:
    """Own at most one scheduled callback and remove it deterministically."""

    def __init__(self, add_seconds: Callable[[int, Callable[[], bool]], int], remove: Callable[[int], None]) -> None:
        self._add_seconds = add_seconds
        self._remove = remove
        self._source_id: int | None = None

    @property
    def active(self) -> bool:
        return self._source_id is not None

    def start(self, seconds: int, callback: Callable[[], None]) -> None:
        if self._source_id is not None:
            return

        def run() -> bool:
            callback()
            return True

        self._source_id = self._add_seconds(seconds, run)

    def stop(self) -> None:
        if self._source_id is not None:
            self._remove(self._source_id)
            self._source_id = None
