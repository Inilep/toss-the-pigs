"""What the page says in every situation. The facts here are made up; test_everything.py uses recorded ones."""

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from dashboard.client import ServiceError
from dashboard.config import RELOAD, SERVICES, ServiceSettings, Settings
from dashboard.services import arr, jackett, ombi, plex, qbittorrent
from dashboard.snapshot import season_names, snapshot
from dashboard.watcher import Report

NOW = datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc)
GB = 10**9


def past(**spell):
    return NOW - timedelta(**spell)


# ------------------------------------------------------------------ made-up facts

STREAM = plex.Stream(
    id="1", kind="movie", title="Charade", detail=None, year=1963, season=None, episode=None, who="maya",
    device="Living Room TV", state="playing", percent=40, left=3600, live=False, way="direct", quality="1080p",
    trouble=None, remote=False, poster="abc", page="#!/server/1/details?key=2",
)  # fmt: skip
TORRENT = qbittorrent.Torrent(
    hash="aa", name="Metropolis.1927.1080p-LAB", state="downloading", percent=35.7, left=600_000_000, speed=1_000_000,
    seeds=3, complete=True, category="radarr", added=past(hours=1), idle=timedelta(0), place=1,
)  # fmt: skip
ITEM = arr.Item(hash="aa", release="Metropolis.1927.1080p-LAB", title="Metropolis", year=1927, page="/movie/19", tmdb=19)
PACK = arr.Item(
    hash="bb", release="Robin.Hood.S02-LAB", title="Robin Hood", year=1955, page="/series/robin-hood", tvdb=73,
    seasons={2: [1, 2, 3, 4]},
)  # fmt: skip
REQUEST = ombi.Request(
    id="movie-1", kind="movie", title="Metropolis", year=1927, who="Maya", asked=past(hours=3), poster=None,
    page="/details/movie/19", tmdb=19,
)  # fmt: skip
SHOW = replace(REQUEST, id="tv-1", kind="tv", title="Robin Hood", tmdb=None, tvdb=73, seasons={2: dict.fromkeys(range(1, 5), False)})


def watching(*streams, outdated=False):
    return plex.Facts(server="Lab Plex", streams=list(streams), outdated=outdated)


def torrents(*downloads, **changes):
    facts = qbittorrent.Facts(list(downloads), speed=0, sharing=0, free=None, paused=False, slow_mode=False, cut_off_since=None)
    return replace(facts, **changes)


def library(*items, **changes):
    facts = arr.Facts(
        list(items), troubles=[], disks=[], own=None, mounts=[], library={}, library_read=NOW, removed={}, outdated=False
    )
    return replace(facts, **changes)


def asked(new=(), approved=(), **changes):
    facts = ombi.Facts(list(new), len(new), list(approved), len(approved), issues=[], issues_in_progress=0, unsent=[])
    return replace(facts, **changes)


def indexers(*broken, total=5):
    return jackett.Facts(total, [jackett.Broken(name, why) for name, why in broken], outdated=False)


def trouble(kind, level="error", message="Something is wrong", **spell):
    return arr.Trouble(kind, level, message, past(**(spell or {"hours": 5})))


def look(low_space_gb=None, **services):
    """The page, for services given as facts, as an error, or as a whole report."""
    addresses = {id: ServiceSettings(url=f"http://{id}", link=f"https://{id}.home") for id in SERVICES if id in services}
    reports = {
        id: facts if isinstance(facts, Report) else Report(error=facts) if isinstance(facts, ServiceError) else Report(facts)
        for id, facts in services.items()
    }
    page = snapshot(Settings(addresses, password="", low_space_gb=low_space_gb), reports, NOW)
    json.dumps(page)
    return page


def problems(**services):
    return [(problem["level"], problem["title"]) for problem in look(**services)["problems"]]


def state(page, id):
    return next(service["state"] for service in page["services"] if service["id"] == id)


# ------------------------------------------------------------------ the verdict


def test_nothing_set_up():
    page = look()
    assert (page["level"], page["verdict"]) == ("setup", "Nothing connected yet")
    assert ".env" in page["hint"] and page["watching"] is page["downloads"] is page["requests"] is page["space"] is None


def test_the_first_moments():
    page = look(plex=Report(), ombi=Report())
    assert (page["level"], page["verdict"]) == ("waiting", "Checking")
    assert page["watching"]["heading"] == "Checking who's watching"
    assert state(page, "plex") == "waiting" and state(page, "radarr") == "off"


def test_all_good():
    page = look(plex=watching(), qbittorrent=torrents(), ombi=asked(), radarr=library(), sonarr=library(), jackett=indexers())
    assert (page["level"], page["verdict"], page["problems"]) == ("ok", "All good", [])
    assert page["server"] == "Lab Plex"
    assert {service["state"] for service in page["services"]} == {"ok"}
    assert [page[part]["heading"] for part in ("watching", "downloads", "requests")] == [
        "Nobody watching",
        "Nothing downloading",
        "No new requests",
    ]


def test_a_service_that_is_down():
    down = ServiceError("isn't answering", "Nothing is listening at http://ombi")
    page = look(ombi=Report(error=down, since=past(minutes=12)), plex=watching())
    [problem] = page["problems"]
    assert (page["level"], page["verdict"]) == ("error", "1 problem")
    assert (problem["title"], problem["when"]) == ("Ombi isn't answering", "For 12 minutes.")
    assert problem["detail"] == "Nothing is listening at http://ombi."
    assert problem["link"] == {"text": "Open Ombi", "url": "https://ombi.home"}
    assert page["requests"] == {"heading": "Can't see requests", "items": [], "foot": "Ombi isn't answering."}
    assert (state(page, "ombi"), state(page, "plex")) == ("down", "ok")


def test_a_reminder_to_restart_after_changing_settings():
    down, refused = ServiceError("isn't answering", "Nothing there"), ServiceError("refused the key", "x", certain=True)
    restart = f"After changing a setting, {RELOAD}."
    assert look(ombi=Report(error=down))["hint"] == restart  # it never worked
    assert look(ombi=Report(error=refused, since=past(days=1)))["hint"] == restart
    assert look(ombi=Report(error=down, since=past(minutes=5)))["hint"] is None


def test_errors_come_before_warnings():
    page = look(
        ombi=asked(issues=[ombi.Issue("1", "Charade", "No sound", "Rosa", past(hours=10), "/issues/1")]),
        jackett=ServiceError("isn't answering", "Nothing there"),
    )
    assert [problem["level"] for problem in page["problems"]] == ["error", "warning"]
    assert page["verdict"] == "2 problems"


def test_only_things_to_check():
    issue = ombi.Issue("1", "Charade", "No sound", "Rosa", past(hours=10), "/issues/1")
    page = look(ombi=asked(issues=[issue]))
    assert (page["level"], page["verdict"]) == ("warning", "1 thing to check")
    [problem] = page["problems"]
    assert (problem["title"], problem["detail"], problem["when"]) == ("Rosa reported Charade", "No sound.", "10 hours ago.")
    assert problem["link"]["url"] == "https://ombi.home/issues/1"
    assert state(page, "ombi") == "warning"


def test_updates_are_a_footnote():
    page = look(plex=watching(outdated=True), radarr=library(outdated=True), sonarr=library())
    assert page["updates"] == "Updates ready for Plex and Radarr"
    assert page["verdict"] == "All good"


# ------------------------------------------------------------------ Radarr, Sonarr and Jackett


def test_the_same_complaint_is_said_once():
    message = "Unable to communicate with qBittorrent"
    facts = library(troubles=[trouble("client", message=message)])
    page = look(radarr=facts, sonarr=facts)
    assert [problem["title"] for problem in page["problems"]] == ["Radarr and Sonarr can't reach qBittorrent"]
    assert state(page, "radarr") == state(page, "sonarr") == "error"
    assert page["problems"][0]["link"]["url"] == "https://radarr.home/system/status"


def test_one_disk_with_movies_and_shows_has_gone():
    radarr, sonarr = (library(troubles=[trouble("folder", message=f"Missing or empty: /data/{name}")]) for name in ("movies", "tv"))
    [problem] = look(radarr=radarr, sonarr=sonarr)["problems"]
    assert problem["title"] == "Radarr and Sonarr can't find a library folder"
    assert problem["detail"] == (
        "Missing or empty: /data/movies. Missing or empty: /data/tv. "
        "Check that the disk or network share is connected. If it is, restart Radarr and Sonarr. "
        "If you emptied or deleted the folder yourself, delete its titles in Radarr and Sonarr too."
    )


def test_complaints_that_only_repeat_another_problem():
    down = ServiceError("isn't answering", "Nothing there")
    cannot_reach = library(troubles=[trouble("client"), trouble("indexers")])
    assert problems(radarr=cannot_reach, qbittorrent=down, jackett=down) == [
        ("error", "qBittorrent isn't answering"),
        ("error", "Jackett isn't answering"),
    ]
    refused = ServiceError("refused the password", "Check it", certain=True)  # says nothing about Radarr's own
    assert ("error", "Radarr can't reach the download client") in problems(radarr=cannot_reach, qbittorrent=refused)


@pytest.mark.parametrize("level, spell, shown", [
    ("error", {"minutes": 10}, []),
    ("error", {"minutes": 20}, [("error", "Sonarr can't search for new releases")]),
    ("warning", {"minutes": 50}, []),
    ("warning", {"minutes": 70}, [("warning", "Sonarr can't use every indexer")]),
])
def test_indexers_get_time_to_recover(level, spell, shown):
    assert problems(sonarr=library(troubles=[trouble("indexers", level, **spell)])) == shown


def test_a_kind_of_complaint_nobody_thought_of():
    facts = library(troubles=[trouble("TeleportCheck", "warning", "The teleporter is cold")])
    [problem] = look(radarr=facts)["problems"]
    assert (problem["title"], problem["detail"]) == ("Radarr has a problem", "The teleporter is cold.")


def test_broken_indexers():
    one, two, three = ("Alpha", "The site answered with error 503"), ("Beta", None), ("Gamma", "No answer")
    page = look(jackett=indexers(one), radarr=library(troubles=[trouble("indexers", "warning")]))
    [problem] = page["problems"]  # Radarr's own complaint would only repeat it
    assert (problem["title"], problem["detail"]) == ("Alpha isn't working in Jackett", "The site answered with error 503.")
    [problem] = look(jackett=indexers(one, two))["problems"]
    assert problem["title"] == "2 of Jackett's 5 indexers aren't working"
    assert problem["detail"] == "Alpha: The site answered with error 503. Beta: No reason given."
    assert problems(jackett=indexers(one, two, three, total=3)) == [("error", "None of Jackett's 3 indexers work")]


def test_stuck_imports():
    stuck = replace(ITEM, state="stuck", why="Not an upgrade for existing movie file")
    page = look(radarr=library(stuck), sonarr=library(replace(PACK, state="stuck")))
    assert [(problem["title"], problem["detail"]) for problem in page["problems"]] == [
        ("Radarr can't import Metropolis", "Not an upgrade for existing movie file."),
        ("Sonarr can't import Robin Hood S2 E1 to E4", "Its queue has the details."),
    ]
    many = [replace(stuck, hash=str(number), title=f"Film {number}") for number in range(6)]
    [problem] = look(radarr=library(*many))["problems"]
    assert problem["title"] == "Radarr can't import 6 downloads"
    assert problem["detail"] == "Film 0, Film 1, Film 2 and 3 more."


# ------------------------------------------------------------------ watching


def test_streams():
    episode = replace(STREAM, kind="episode", title="Pioneer One", detail="Earthfall", season=1, episode=1, state="paused")
    page = look(plex=watching(STREAM, episode))
    assert page["watching"]["heading"] == "2 watching"
    film, show = page["watching"]["items"]
    assert (film["title"], film["label"], film["who"], film["device"]) == ("Charade", "1963", "maya", "Living Room TV")
    assert (film["note"], film["how"], film["poster"]) == ("1 h left", "Direct play", "poster/abc")
    assert (show["label"], show["note"]) == ("S1 E1 Earthfall", "Paused, 1 h left")


@pytest.mark.parametrize("changes, note, how", [
    ({"way": "video", "quality": "720p"}, "1 h left", "Converting to 720p"),
    ({"way": "video", "quality": None}, "1 h left", "Converting the video"),
    ({"way": "sound", "remote": True}, "1 h left", "Converting the sound, remote"),
    ({"way": None}, "1 h left", None),
    ({"way": None, "remote": True}, "1 h left", "Remote"),
    ({"state": "buffering"}, "Buffering, 1 h left", "Direct play"),
    ({"left": None, "percent": None, "live": True}, "Live", "Direct play"),
    ({"left": None, "percent": None}, "Playing", "Direct play"),
    ({"left": None, "percent": None, "state": "paused"}, "Paused", "Direct play"),
])
def test_how_a_stream_is_doing(changes, note, how):
    [stream] = look(plex=watching(replace(STREAM, **changes)))["watching"]["items"]
    assert (stream["note"], stream["how"]) == (note, how)


@pytest.mark.parametrize("link, expected", [
    ("http://nas:32400", "http://nas:32400/web/index.html#!/server/1/details?key=2"),
    ("https://app.plex.tv/desktop", "https://app.plex.tv/desktop#!/server/1/details?key=2"),
])
def test_links_to_plex(link, expected):
    settings = Settings({"plex": ServiceSettings(url="http://nas:32400", link=link)}, password="")
    page = snapshot(settings, {"plex": Report(watching(STREAM))}, NOW)
    assert page["watching"]["items"][0]["url"] == expected
    assert page["services"][0]["url"] == expected.partition("#")[0]


def test_music():
    song = replace(STREAM, kind="track", title="The Entertainer", detail="Scott Joplin", who=None)
    page = look(plex=watching(song))
    assert page["watching"]["heading"] == "1 listening"
    assert (page["watching"]["items"][0]["label"], page["watching"]["items"][0]["who"]) == ("by Scott Joplin", "Someone")


def test_streams_in_trouble():
    slow, failed = replace(STREAM, trouble="slow"), replace(STREAM, id="2", device=None, trouble="failed")
    assert problems(plex=watching(slow, failed)) == [
        ("warning", "Plex is too slow converting Charade for Living Room TV"),
        ("warning", "Plex failed to convert Charade for their device"),
    ]


# ------------------------------------------------------------------ downloads


def drawn(torrent, **services):
    [download] = look(qbittorrent=torrents(torrent), **services)["downloads"]["items"]
    return download


def test_a_download_gets_its_name_from_radarr_and_the_person_from_ombi():
    download = drawn(TORRENT, radarr=library(ITEM), ombi=asked(approved=[REQUEST, replace(REQUEST, id="2", who="Dev")]))
    assert (download["title"], download["label"], download["who"]) == ("Metropolis", "1927", "Maya and Dev")
    assert (download["figure"], download["note"], download["moving"]) == ("35%", "10 min left at 1.0 MB/s", True)
    assert download["url"] == "https://radarr.home/movie/19"


def test_a_download_nobody_knows_about():
    download = drawn(TORRENT, radarr=library(replace(ITEM, title=None)))
    assert (download["title"], download["label"], download["who"]) == ("Metropolis.1927.1080p-LAB", None, None)
    assert download["url"] == "https://qbittorrent.home"


@pytest.mark.parametrize("wanted, label", [(4, "season 2"), (13, "S2 E1 to E4"), (None, "S2 E1 to E4")])
def test_a_season_pack(wanted, label):
    seasons = {2: arr.Season(True, wanted, 0, 13)} if wanted else {}
    shows = {("tvdb", 73): arr.Title("/series/robin-hood", True, seasons=seasons)}
    assert drawn(replace(TORRENT, hash="bb"), sonarr=library(PACK, library=shows))["label"] == label


QUIET = {"speed": 0, "idle": timedelta(minutes=2)}
DEAD = {"speed": 0, "idle": timedelta(hours=5)}


@pytest.mark.parametrize("changes, note, figure", [
    ({"speed": 5000, "left": 60 * GB}, "Slowly, at 5 kB/s", "35%"),
    (QUIET, "Waiting for data", "35%"),
    (DEAD, "Stuck for 5 hours", "35%"),
    (DEAD | {"seeds": 0}, "Stuck for 5 hours, no seeds", "35%"),
    (QUIET | {"state": "starting"}, "Getting file details", None),
    (DEAD | {"state": "starting"}, "No file details for 5 hours", None),
    (DEAD | {"state": "queued"}, "Waiting its turn", "35%"),
    (DEAD | {"state": "paused"}, "Paused", "35%"),
    ({"state": "checking"}, "Checking files", "35%"),
    ({"state": "moving"}, "Moving files", "35%"),
    ({"state": "error"}, "Stopped by an error", "35%"),
])
def test_how_a_download_is_doing(changes, note, figure):
    download = drawn(replace(TORRENT, **changes))
    assert (download["note"], download["figure"]) == (note, figure)


def test_what_moves_comes_first():
    names = [
        TORRENT,
        replace(TORRENT, name="nearly done", percent=98),
        replace(TORRENT, name="stuck", percent=99, **DEAD),
        replace(TORRENT, name="paused", percent=99.5, state="paused"),
        replace(TORRENT, name="second in line", percent=0, state="queued", place=5),
        replace(TORRENT, name="first in line", percent=0, state="queued", place=4),
    ]
    order = [row["title"] for row in look(qbittorrent=torrents(*names))["downloads"]["items"]]
    assert order == ["nearly done", TORRENT.name, "stuck", "first in line", "second in line", "paused"]


def test_the_downloads_heading():
    many = [replace(TORRENT, hash=str(number)) for number in range(9)]
    part = look(qbittorrent=torrents(*many, speed=8_400_000, slow_mode=True, sharing=212))["downloads"]
    assert (part["heading"], part["aside"]) == ("9 downloads", "8.4 MB/s, slow mode")
    assert len(part["items"]) == 6 and part["more"]["text"] == "and 3 more"
    assert part["foot"] == "Sharing 212 finished downloads"
    part = look(qbittorrent=torrents(*many[:7], paused=True))["downloads"]
    assert part["aside"] == "Paused" and len(part["items"]) == 7 and part["more"] is None  # never "and 1 more"
    assert {row["note"] for row in part["items"]} == {"Paused"}


def test_torrents_in_trouble():
    full = replace(TORRENT, state="error", why="No space left on device")
    lost = replace(TORRENT, hash="cc", state="missing", percent=100)
    assert problems(qbittorrent=torrents(full, lost), radarr=library(ITEM)) == [
        ("warning", "qBittorrent gave up on Metropolis"),
        ("warning", "qBittorrent can't find the files of Metropolis.1927.1080p-LAB"),
    ]
    assert problems(qbittorrent=torrents(lost, replace(lost, hash="dd"))) == [
        ("warning", "qBittorrent can't find 2 finished downloads"),
    ]


def test_downloads_that_got_nowhere_for_a_day():
    dead = replace(TORRENT, speed=0, idle=timedelta(days=3), complete=False)
    [problem] = look(qbittorrent=torrents(dead, replace(TORRENT, hash="ok", **DEAD)))["problems"]
    assert problem["title"] == "Metropolis.1927.1080p-LAB has been stuck for 3 days"
    assert problem["detail"] == "Nobody is sharing all of it. Another release may work better."
    [problem] = look(qbittorrent=torrents(dead, replace(dead, hash="b", name="Other", idle=timedelta(days=9))))["problems"]
    assert problem["title"] == "2 downloads are stuck"
    assert problem["detail"] == "Other for 9 days, Metropolis.1927.1080p-LAB for 3 days."
    assert problems(qbittorrent=torrents(dead, paused=True)) == []


def test_no_internet_connection():
    assert problems(qbittorrent=torrents(cut_off_since=past(seconds=20))) == []
    [problem] = look(qbittorrent=torrents(cut_off_since=past(minutes=6)))["problems"]
    assert (problem["level"], problem["title"]) == ("error", "qBittorrent has no internet connection")
    assert problem["when"] == "For 6 minutes."


# ------------------------------------------------------------------ requests


def test_new_requests():
    part = look(ombi=asked([REQUEST, replace(SHOW, who=None)], issues_in_progress=2))["requests"]
    assert part["heading"] == "2 new requests" and part["open"] is None
    film, show = part["items"]
    assert (film["title"], film["label"], film["who"], film["when"]) == ("Metropolis", "1927", "Maya", "3 hours ago")
    assert film["url"] == "https://ombi.home/details/movie/19"
    assert show["label"] == "1927, season 2" and show["who"] is None
    assert part["foot"] == "2 reported problems marked as in progress"


@pytest.mark.parametrize("changes, label", [
    ({"in_4k": True}, "1927, in 4K"),
    ({"year": None}, None),
    ({"kind": "album", "artist": "Kimiko Ishizaka"}, "by Kimiko Ishizaka"),
    ({"seasons": {1: {5: False}}}, "1927, S1 E5"),
    ({"seasons": {1: {1: False, 2: False}, 2: {1: False}, 3: {1: False}}}, "1927, seasons 1 to 3"),
])
def test_what_was_asked_for(changes, label):
    [row] = look(ombi=asked([replace(REQUEST, **changes)]))["requests"]["items"]
    assert row["label"] == label


def test_long_lists_of_requests():
    many = [replace(REQUEST, id=str(number)) for number in range(30)]
    part = look(ombi=asked(many, many, new_total=1234, approved_total=45))["requests"]
    assert part["heading"] == "1,234 new requests" and part["more"]["text"] == "and 1,226 more"
    assert part["open"]["heading"] == "45 approved, not on Plex yet" and part["open"]["more"]["text"] == "and 39 more"


def status(request, **services):
    return look(ombi=asked(approved=[request]), **services)["requests"]["open"]["items"][0]["status"]


def film(**changes):
    return {("tmdb", 19): arr.Title("/movie/19", **({"monitored": True} | changes))}


@pytest.mark.parametrize("facts, words", [
    (library(replace(ITEM, state="stuck")), "Stuck"),
    (library(replace(ITEM, state="held")), "On hold"),
    (library(replace(ITEM, state="importing")), "Nearly there"),
    (library(replace(ITEM, hash=None, percent=12.5)), "12%"),
    (library(replace(ITEM, state="gone"), library=film(have=True)), "Downloaded"),
    (library(library=film(have=True)), "Downloaded"),
    (library(library=film()), "Not found yet"),
    (library(library=film(out=False)), "Not out yet"),
    (library(library=film(monitored=False)), "Not monitored"),
    (library(library=film(monitored=False, have=True)), "Downloaded"),
    (library(library={}), "Not in Radarr"),
    (library(library=None), None),
])
def test_how_a_film_is_getting_on(facts, words):
    assert status(REQUEST, radarr=facts) == words


@pytest.mark.parametrize("changes, words", [
    ({}, "35%"), ({"percent": 0.0}, "0%"), (DEAD, "Stuck"), ({"state": "error"}, "Stuck"),
    ({"state": "queued"}, "Queued"), ({"state": "starting"}, "Starting"),
])  # fmt: skip
def test_qbittorrent_knows_the_progress_best(changes, words):
    assert status(REQUEST, radarr=library(ITEM), qbittorrent=torrents(replace(TORRENT, **changes))) == words


def test_several_downloads_for_one_request():
    parts = [replace(PACK, hash=None, release=str(episode), seasons={2: [episode]}, percent=percent)
             for episode, percent in ((1, 80.0), (2, 0.0), (3, 0.0), (4, 0.0))]  # fmt: skip
    assert status(SHOW, sonarr=library(*parts)) == "20%"


def test_no_guessing_while_qbittorrent_is_down():
    """Radarr's queue is empty then, so a film that was half done would seem to be nowhere."""
    facts = library(library=film())
    assert status(REQUEST, radarr=facts, qbittorrent=torrents()) == "Not found yet"
    assert status(REQUEST, radarr=facts, qbittorrent=ServiceError("isn't answering", "It's off")) is None
    assert status(REQUEST, radarr=replace(facts, troubles=[trouble("client")])) is None
    assert status(REQUEST, radarr=replace(facts, items=[replace(ITEM, state="gone")])) is None


def test_a_film_in_4k_may_be_in_another_radarr():
    assert status(replace(REQUEST, in_4k=True), radarr=library()) is None
    assert status(replace(REQUEST, in_4k=True), radarr=library(library=film(have=True))) is None


def test_a_request_approved_a_moment_ago():
    """Radarr's list of films is read every few minutes, so it may not have it yet."""
    fresh = replace(REQUEST, approved_since=past(minutes=1))
    assert status(fresh, radarr=library()) is None
    assert status(replace(REQUEST, approved_since=past(minutes=9)), radarr=library()) == "Not in Radarr"


def test_how_a_show_is_getting_on():
    def shows(have, monitored=True, wanted=4, total=4):
        seasons = {2: arr.Season(monitored, wanted, have, total)}
        return library(library={("tvdb", 73): arr.Title("/series/x", True, seasons=seasons)})

    partly = replace(SHOW, seasons={2: {1: True, 2: True, 3: False, 4: False}})
    assert status(partly, sonarr=shows(2)) == "2 of 4 on Plex"
    assert status(SHOW, sonarr=shows(0)) == "Not found yet"
    assert status(SHOW, sonarr=shows(4)) == "Downloaded"
    assert status(SHOW, sonarr=shows(4, monitored=False)) == "Downloaded"
    assert status(SHOW, sonarr=shows(3, wanted=3)) == "Up to date"
    assert status(SHOW, sonarr=shows(0, wanted=0)) == "Not out yet"
    assert status(SHOW, sonarr=shows(0, monitored=False)) == "Not monitored"
    assert status(SHOW, sonarr=library(replace(PACK, percent=50.0))) == "50%"
    other_season = replace(PACK, seasons={1: [1]}, percent=50.0)
    assert status(SHOW, sonarr=replace(shows(0), items=[other_season])) == "Not found yet"


def test_without_radarr_there_is_no_status():
    assert status(REQUEST) is None


def test_requests_ombi_could_not_pass_on():
    unsent = ombi.Unsent("movie-1", "Metropolis", "movie", "Connection refused (radarr:7878)")
    [problem] = look(ombi=asked(approved=[REQUEST], unsent=[unsent]))["problems"]
    assert problem["title"] == "Ombi couldn't send Metropolis to Radarr"
    assert problem["detail"] == "Connection refused (radarr:7878). It tries again once a day."
    [problem] = look(ombi=asked(approved=[REQUEST], unsent=[replace(unsent, why=None)]))["problems"]
    assert problem["detail"] == "Check the Radarr settings in Ombi. It tries again once a day."
    many = [replace(unsent, request=f"movie-{number}") for number in range(5)]
    approved = [replace(REQUEST, id=each.request) for each in many]
    [problem] = look(ombi=asked(approved=approved, unsent=many))["problems"]
    assert problem["title"] == "5 approved requests never reached Radarr or Sonarr"
    assert problem["detail"] == "Metropolis, Metropolis, Metropolis and 2 more."


def test_requests_that_got_there_another_way():
    """Ombi leaves them on its list of failures for good."""
    unsent = [ombi.Unsent("movie-1", "Metropolis", "movie", None)]
    failed = [("warning", "Ombi couldn't send Metropolis to Radarr")]
    assert problems(ombi=asked(unsent=unsent)) == []  # it isn't approved any more, so it's on Plex or was denied
    assert problems(ombi=asked(unsent=unsent, approved_total=300)) == failed  # or only further down the list
    there = {("tmdb", 19): arr.Title("/movie/19", monitored=True)}
    assert problems(ombi=asked(approved=[REQUEST], unsent=unsent), radarr=library(library=there)) == []
    assert problems(ombi=asked(approved=[REQUEST], unsent=unsent), radarr=library()) == failed
    ignored = {("tmdb", 19): arr.Title("/movie/19", monitored=False)}
    assert problems(ombi=asked(approved=[REQUEST], unsent=unsent), radarr=library(library=ignored)) == failed


def test_requests_that_got_lost_without_a_word():
    lost = replace(REQUEST, approved_since=past(minutes=12))
    [problem] = look(ombi=asked(approved=[lost]), radarr=library())["problems"]
    assert problem["title"] == "Metropolis never reached Radarr"
    assert problem["detail"].startswith("It was approved 12 minutes ago. ")
    assert problem["link"]["url"] == "https://ombi.home/details/movie/19"
    assert problems(ombi=asked(approved=[REQUEST]), radarr=library()) == []  # the owner may have removed it long ago
    assert problems(ombi=asked(approved=[replace(lost, approved_since=past(minutes=2))]), radarr=library()) == []
    assert problems(ombi=asked(approved=[lost]), radarr=library(removed={("tmdb", 19): past(minutes=3)})) == []
    assert problems(ombi=asked(approved=[lost]), radarr=library(removed={("tmdb", 19): past(days=3)}))  # before the request
    known = [ombi.Unsent("movie-1", "Metropolis", "movie", None)]
    assert problems(ombi=asked(approved=[lost], unsent=known), radarr=library()) == [
        ("warning", "Ombi couldn't send Metropolis to Radarr")
    ]
    [problem] = look(ombi=asked(approved=[replace(SHOW, approved_since=past(hours=2))]), sonarr=library())["problems"]
    assert (problem["title"], problem["detail"]) == ("Robin Hood never reached Sonarr", "It was approved 2 hours ago.")


# ------------------------------------------------------------------ disks


def disks(*rows, mounts=()):
    return library(disks=[arr.Disk(*row) for row in rows], mounts=list(mounts))


def space(**services):
    return [(disk["name"], disk["note"], disk["level"]) for disk in look(**services)["space"]["items"]]


def test_one_disk_for_everything_is_shown_once():
    radarr = disks(("/movies", 500 * GB, 4000 * GB), mounts=[(500 * GB, 4000 * GB), (20 * GB, 100 * GB)])
    sonarr = disks(("/tv", 501 * GB, 4000 * GB))
    assert space(radarr=radarr, sonarr=sonarr, qbittorrent=torrents(free=499 * GB)) == [
        ("Movies, TV and Downloads", "499 GB free of 4.0 TB", "ok"),
    ]


def test_one_network_share_that_only_radarr_knows_the_size_of():
    radarr = disks(("/movies", 3000 * GB, 8000 * GB), mounts=[(3000 * GB, 8000 * GB), (40 * GB, 250 * GB)])
    sonarr = disks(("/tv", 3001 * GB, None), mounts=[(40 * GB, 250 * GB)])
    assert space(radarr=radarr, sonarr=sonarr) == [("Movies and TV", "3.0 TB free of 8.0 TB", "ok")]


def test_a_network_share_with_as_much_space_left_as_the_system_disk():
    sonarr = disks(("/tv", 40 * GB, None), mounts=[(40 * GB, 250 * GB)])
    assert space(sonarr=sonarr) == [("TV", "40 GB free", "ok")]


def test_the_lists_are_a_little_older_when_something_downloads_fast():
    radarr = disks(("/data/movies", 110 * GB, 1000 * GB), mounts=[(110 * GB, 1000 * GB)])
    sonarr = disks(("/data/tv", 95 * GB, 1000 * GB), mounts=[(95 * GB, 1000 * GB)])
    assert space(radarr=radarr, sonarr=sonarr, qbittorrent=torrents(free=80 * GB)) == [
        ("Movies, TV and Downloads", "80 GB free of 1.0 TB", "warning"),
    ]


def test_downloads_on_a_disk_of_their_own():
    """Another disk can have nearly as much space left."""
    radarr = disks(("/movies", 900 * GB, 4000 * GB), mounts=[(92 * GB, 250 * GB), (90 * GB, 1000 * GB), (900 * GB, 4000 * GB)])
    assert space(radarr=radarr, qbittorrent=torrents(free=90 * GB))[1] == ("Downloads", "90 GB free of 1.0 TB", "warning")


def test_downloads_on_one_of_two_equal_disks():
    rows = ("/mnt/one/Movies", 100 * GB, 4000 * GB), ("/mnt/two/Kids", 160 * GB, 4000 * GB)
    radarr = disks(*rows, mounts=[(free, total) for _, free, total in rows])
    assert [name for name, _, _ in space(radarr=radarr, qbittorrent=torrents(free=132 * GB))] == ["Movies", "Kids and Downloads"]


def test_two_disks_that_look_like_one():
    """The same size and nearly as full, so there is no telling them apart. Then the fuller one counts."""
    movies, tv = disks(("/movies", 130 * GB, 16_000 * GB)), disks(("/tv", 0, 16_000 * GB))
    assert space(radarr=movies, sonarr=tv) == [("Movies and TV", "0 B free of 16 TB", "error")]


def test_folders_with_the_same_name():
    radarr = disks(("D:\\Movies", 5 * GB, 4000 * GB), ("E:\\movies", 2600 * GB, 4000 * GB), ("F:\\Kids", 900 * GB, 1000 * GB))
    sonarr = disks(("G:\\Kids", 1500 * GB, 2000 * GB), ("H:\\TV\\", 2500 * GB, 3000 * GB))
    assert [name for name, _, _ in space(radarr=radarr, sonarr=sonarr)] == [
        "D:\\Movies", "E:\\movies", "F:\\Kids", "G:\\Kids", "TV",
    ]  # fmt: skip


@pytest.mark.parametrize("free, total, limit, shown", [
    (0, 250, None, True), (4, 250, None, True), (6, 250, None, False), (19, 2000, None, True), (21, 2000, None, False),
    (60, 250, 500, False),  # the owner's own limit is meant for the big disks
])  # fmt: skip
def test_the_disk_with_the_programs_own_files(free, total, limit, shown):
    """System disks are often rather full, so it only counts when it's really running out."""
    page = look(radarr=replace(disks(("/movies", 900 * GB, 4000 * GB)), own=arr.Disk("/config", free * GB, total * GB)), low_space_gb=limit)
    assert [disk["name"] for disk in page["space"]["items"]] == ["Movies"] + ["App data"] * shown
    assert [problem["title"] for problem in page["problems"]] == ["The disk for App data is nearly full"] * shown


def test_separate_disks():
    radarr = disks(("/mnt/films", 500 * GB, 4000 * GB), ("/mnt/kids/", 30 * GB, 1000 * GB))
    assert space(radarr=radarr, qbittorrent=torrents(free=25 * GB)) == [
        ("films", "500 GB free of 4.0 TB", "ok"),
        ("kids", "30 GB free of 1.0 TB", "warning"),
        ("Downloads", "25 GB free", "ok"),
    ]
    assert space(radarr=disks(("D:\\Movies", 500 * GB, 4000 * GB), ("E:\\", 400 * GB, 500 * GB)))[0][0] == "Movies"


@pytest.mark.parametrize("free, total, limit, level", [
    (90, 1000, None, "warning"),  # less than a tenth
    (150, 8000, None, "ok"),  # a tenth of a big disk is still a lot
    (90, 8000, None, "warning"),
    (15, 8000, None, "error"),
    (90, 8000, 50, "ok"),  # the owner's own limit
    (45, 8000, 50, "warning"),
    (15, None, None, "warning"),
    (3, None, None, "error"),
])
def test_full_disks(free, total, limit, level):
    page = look(radarr=disks(("/movies", free * GB, total and total * GB)), low_space_gb=limit)
    assert page["space"]["items"][0]["level"] == level
    assert [problem["level"] for problem in page["problems"]] == ([] if level == "ok" else [level])


def test_words_for_a_full_disk():
    [problem] = look(radarr=disks(("/movies", 5 * GB, 4000 * GB)))["problems"]
    assert problem["title"] == "The disk for Movies is nearly full" and problem["link"] is None
    assert problem["detail"] == "5.0 GB left. Downloads and imports stop when it runs out."


@pytest.mark.parametrize("seasons, words", [
    ({1: ([5], None)}, "S1 E5"), ({2: ([1, 2, 3], 3)}, "season 2"), ({1: ([1], 9), 3: ([1], 9)}, "seasons 1 and 3"),
    ({1: ([1], 9), 2: ([1], 9), 3: ([1], 9)}, "seasons 1 to 3"),
])  # fmt: skip
def test_season_names(seasons, words):
    assert season_names(seasons) == words
