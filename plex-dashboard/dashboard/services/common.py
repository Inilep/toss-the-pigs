"""Small things several services need."""

from __future__ import annotations

from datetime import datetime, timezone


def moment(text: str | None) -> datetime | None:
    """Read a service's date. Some leave out that they mean UTC, and some write year 1 for "never"."""
    try:
        then = datetime.fromisoformat(text or "")
    except ValueError:
        return None
    if then.year < 1800:
        return None
    return then if then.tzinfo else then.replace(tzinfo=timezone.utc)
