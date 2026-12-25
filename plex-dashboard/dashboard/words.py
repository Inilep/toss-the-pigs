"""Turning numbers and times into the short phrases the page shows."""

from __future__ import annotations

from datetime import datetime


def plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else many or one + 's'}"


def joined(names: list[str]) -> str:
    """["Maya", "Dev", "Rosa"] -> "Maya, Dev and Rosa"."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def lasting(seconds: float) -> str:
    """A rough length of time: "3 minutes", "2 hours", "9 days"."""
    minutes = seconds / 60
    if minutes < 59.5:
        return plural(max(1, round(minutes)), "minute")
    if minutes < 23.5 * 60:
        return plural(round(minutes / 60), "hour")
    return plural(round(minutes / 1440), "day")


def ago(then: datetime, now: datetime) -> str:
    seconds = (now - then).total_seconds()
    return "just now" if seconds < 90 else f"{lasting(seconds)} ago"


def countdown(seconds: float) -> str:
    """Time left, a little more exact than lasting(): "38 min", "2 h 15 min", "3 days"."""
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    if hours < 10 and rest:
        return f"{hours} h {rest} min"
    return f"{hours} h" if hours < 48 else plural(round(hours / 24), "day")


def size(count: float) -> str:
    """Bytes in the units drive makers and network speeds use: "1.4 MB", "212 GB"."""
    units = ["B", "kB", "MB", "GB", "TB", "PB"]
    unit = 0
    while count >= 999.5 and unit < len(units) - 1:
        count /= 1000
        unit += 1
    return f"{count:.1f} {units[unit]}" if unit > 1 and count < 9.95 else f"{count:.0f} {units[unit]}"


def episodes(season: int, numbers: list[int], season_size: int | None = None) -> str:
    """Name a set of episodes: "S1 E5", "S1 E5 and E6", "S2 E1 to E8", "season 2"."""
    numbers = sorted(set(numbers))
    name = "Specials" if season == 0 else f"S{season}"
    if not numbers or (season_size and len(numbers) >= season_size > 1):
        return "specials" if season == 0 else f"season {season}"
    if len(numbers) == 1:
        return f"{name} E{numbers[0]}"
    if len(numbers) == 2:
        return f"{name} E{numbers[0]} and E{numbers[1]}"
    if numbers == list(range(numbers[0], numbers[-1] + 1)):
        return f"{name} E{numbers[0]} to E{numbers[-1]}"
    return f"{name}, {len(numbers)} episodes"
