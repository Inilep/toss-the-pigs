from datetime import datetime, timedelta, timezone

import pytest

from dashboard import words

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("seconds, expected", [
    (5, "just now"), (89, "just now"), (120, "2 minutes ago"), (40 * 60, "40 minutes ago"),
    (59 * 60, "59 minutes ago"), (60 * 60, "1 hour ago"), (26 * 3600, "1 day ago"), (9 * 86400, "9 days ago"),
    (-300, "just now"),  # a clock a few minutes ahead must not say "-5 minutes ago"
])
def test_ago(seconds, expected):
    assert words.ago(NOW - timedelta(seconds=seconds), NOW) == expected


@pytest.mark.parametrize("seconds, expected", [
    (10, "1 min"), (2280, "38 min"), (3599, "1 h"), (8100, "2 h 15 min"), (11 * 3600 + 900, "11 h"),
    (47 * 3600, "47 h"), (3 * 86400, "3 days"),
])
def test_countdown(seconds, expected):
    assert words.countdown(seconds) == expected


@pytest.mark.parametrize("count, expected", [
    (0, "0 B"), (999, "999 B"), (999.6, "1 kB"), (120_000, "120 kB"), (1_400_000, "1.4 MB"), (9_960_000, "10 MB"),
    (212e9, "212 GB"), (1.21e12, "1.2 TB"), (8e12, "8.0 TB"),
])
def test_size(count, expected):
    assert words.size(count) == expected


def test_joined():
    assert words.joined([]) == ""
    assert words.joined(["Maya"]) == "Maya"
    assert words.joined(["Maya", "Dev"]) == "Maya and Dev"
    assert words.joined(["Maya", "Dev", "Rosa"]) == "Maya, Dev and Rosa"


@pytest.mark.parametrize("season, numbers, season_size, expected", [
    (1, [5], None, "S1 E5"), (1, [6, 5], None, "S1 E5 and E6"), (2, [1, 2, 3], None, "S2 E1 to E3"),
    (2, [1, 3, 7], None, "S2, 3 episodes"), (2, [1, 2, 3], 3, "season 2"), (2, [], None, "season 2"),
    (0, [4], None, "Specials E4"), (0, [], None, "specials"), (1, [1], 1, "S1 E1"),
])
def test_episodes(season, numbers, season_size, expected):
    assert words.episodes(season, numbers, season_size) == expected
