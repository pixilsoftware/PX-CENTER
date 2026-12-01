"""Small wording helpers shared by every page (GTK-free)."""
from __future__ import annotations


def plural(count: int, singular: str, many: str | None = None) -> str:
    """"1 update", "2 updates", "1 entry", "3 entries": a count with the right noun, never "(s)"."""
    return f"{count} {singular if count == 1 else (many or singular + 's')}"


def noun(count: int, singular: str, many: str | None = None) -> str:
    """Only the noun, for sentences that print the number elsewhere."""
    return singular if count == 1 else (many or singular + "s")
