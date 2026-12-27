"""The whole dashboard, from recorded answers to the page, the way it runs at home."""

import re
import time
from datetime import datetime, timezone

import pytest
from conftest import Answer, recorded

from dashboard import web
from dashboard.config import load
from dashboard.services import connect
from dashboard.watcher import Watcher

PASSWORD = "correct horse battery"
KEYS = {
    "PLEX_TOKEN": "PRIVATE-KEY", "QBITTORRENT_API_KEY": "PRIVATE-KEY", "OMBI_API_KEY": "PRIVATE-KEY",
    "RADARR_API_KEY": "PRIVATE-KEY", "SONARR_API_KEY": "PRIVATE-KEY", "JACKETT_PASSWORD": "PRIVATE-PASSWORD",
}  # fmt: skip


class RecordingDay(datetime):
    """The recordings are from the early hours of 25 December 2026, so for these tests it always is."""

    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 25, 3, 45, tzinfo=timezone.utc)


def answers(name):
    if name != "qbittorrent":
        return recorded(name)
    everything, later = recorded(name)["usual"], {"rid": 1}
    return {"/api/v2/sync/maindata?rid=0": everything, f"/api/v2/sync/maindata?rid={everything['rid']}": later}


class Home:
    """Every service running, and the dashboard watching them."""

    def __init__(self, serve):
        self.servers = {name: serve(answers(name)) for name in ("plex", "qbittorrent", "ombi", "radarr", "sonarr", "jackett")}
        addresses = {f"{name.upper()}_URL": server.url for name, server in self.servers.items()}
        settings = load({"DASHBOARD_PASSWORD": PASSWORD, **addresses, **KEYS})
        services = connect(settings)
        self.watcher = Watcher(list(services.values()))
        self.watcher.start()
        self.browser = web.create_app(settings, self.watcher, services).test_client()

    def sign_in(self):
        self.browser.post("/sign-in", data={"password": PASSWORD})

    def page(self):
        return self.browser.get("/api/status").json


@pytest.fixture
def home(serve, monkeypatch):
    monkeypatch.setattr(web, "datetime", RecordingDay)
    home = Home(serve)
    home.sign_in()
    return home


def test_the_whole_page(home):
    page = home.page()
    assert page["server"] == "Lab Plex (claimed)"
    assert [(problem["level"], problem["title"]) for problem in page["problems"]] == [
        ("warning", "Radarr can't import Nosferatu"),
        ("warning", "qBittorrent can't find the files of Big.Buck.Bunny.2008.1080p.WEB.x264-LAB"),
        ("warning", "Rosa reported Night of the Living Dead"),
    ]
    assert page["verdict"] == "3 things to check"
    assert {service["id"]: service["state"] for service in page["services"]} == {
        "plex": "ok", "qbittorrent": "warning", "ombi": "warning", "radarr": "warning", "sonarr": "ok", "jackett": "ok",
    }  # fmt: skip
    assert page["watching"]["heading"] == "4 watching"
    downloads = {row["title"]: row for row in page["downloads"]["items"]}
    assert (downloads["Metropolis"]["label"], downloads["Metropolis"]["who"]) == ("1927", "Maya")
    assert page["requests"]["heading"] == "4 new requests"
    assert ("Charade", "Rosa") in [(row["title"], row["who"]) for row in page["requests"]["items"]]
    assert page["requests"]["open"]["heading"] == "7 approved, not on Plex yet"
    assert {row["title"]: row["status"] for row in page["requests"]["open"]["items"]}["Nosferatu"] == "Stuck"


def test_nothing_private_reaches_the_browser(home):
    """No keys, email addresses, tokens, network addresses or file paths, though the services send them all."""
    page = home.browser.get("/api/status").text
    sent = "".join(str(server.answers) for server in home.servers.values())
    assert "PRIVATE" in sent and "PRIVATE" not in page
    assert "@" not in page and not re.search(r"\b\d+\.\d+\.\d+\.\d+\b", page.replace("//127.0.0.1", ""))


def test_only_ever_reads(home):
    home.page()
    assert all(asked.method == "GET" for server in home.servers.values() for asked in server.asked)


def test_posters_come_through_the_dashboard(home):
    home.servers["plex"].otherwise = Answer(b"a picture", headers={"Content-Type": "image/jpeg"})
    address = home.page()["watching"]["items"][0]["poster"]
    picture = home.browser.get(f"/{address}")
    assert (picture.status_code, picture.data, picture.content_type) == (200, b"a picture", "image/jpeg")
    assert "private" in picture.headers["Cache-Control"]
    assert home.browser.get("/poster/anything-else").status_code == 404


def test_the_news_is_never_stored(home):
    assert home.browser.get("/api/status").headers["Cache-Control"] == "no-store"


def test_nothing_without_signing_in(serve):
    browser = Home(serve).browser
    assert browser.get("/api/status").status_code == 401
    assert browser.get("/poster/x").status_code in (302, 401)
    assert browser.get("/").status_code == 302


def test_one_service_in_trouble_leaves_the_rest(home, monkeypatch):
    monkeypatch.setattr("dashboard.watcher.RECHECK", 0.02)
    home.page()
    home.servers["radarr"].answers.clear()
    home.servers["radarr"].otherwise = Answer(status=502)
    page, tries = home.page(), 0
    while page["services"][3]["state"] != "down" and tries < 100:
        for watched in home.watcher._watched:
            watched.wake.set()  # don't wait for the next round
        time.sleep(0.03)
        page, tries = home.page(), tries + 1
    assert page["problems"][0]["title"] == "Radarr is having trouble"
    assert page["problems"][0]["when"] == "For 1 minute."
    assert (page["level"], page["verdict"]) == ("error", "3 problems")
    # Without Radarr, its downloads go by the names qBittorrent knows, and the rest carries on as before.
    assert any(row["title"].startswith("Metropolis.1927") for row in page["downloads"]["items"])
    assert page["watching"]["heading"] == "4 watching"
