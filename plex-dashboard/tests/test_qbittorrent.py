import time
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import Answer, dial, recorded

from dashboard.client import ServiceError

NAME, PASSWORD = "admin", "lab password+1"


class Torrents:
    """A stand-in for qBittorrent: signs people in the way version 5 or 4 does, then tells what changed."""

    def __init__(self, serve, *news, version=5):
        self.news, self.version = list(news), version
        self.valid, self.logins, self.answer = None, 0, None
        self.ends = "Fri, 25-Dec-2099 07:27:15 GMT"  # the sign-in
        self.server = serve(otherwise=self.reply)

    def reply(self, asked):
        path = urlsplit(asked.path).path
        if path == "/api/v2/auth/login":
            return self.answer or self.sign_in(parse_qs(asked.body, keep_blank_values=True))
        if not self.valid or self.valid not in asked.headers.get("Cookie", ""):
            return Answer("Forbidden", 403)
        if path == "/api/v2/log/main":
            return Answer(recorded("qbittorrent")["log"])
        return Answer(self.news.pop(0) if len(self.news) > 1 else self.news[0])

    def sign_in(self, form):
        self.logins += 1
        right = form.get("username") == [NAME] and form.get("password") == [PASSWORD]
        if self.version == 4:
            if not right:
                return Answer("Fails.")
            self.valid = f"SID=a/b+c{self.logins}"
            return Answer("Ok.", headers={"Set-Cookie": f"{self.valid}; HttpOnly; path=/"})
        if not right:
            return Answer("Unauthorized", 401)
        self.valid = f"QBT_SID_8080=a/b+c{self.logins}"
        return Answer(status=204, headers={"Set-Cookie": f"{self.valid}; HttpOnly; SameSite=Lax; expires={self.ends}; path=/"})

    def dial(self, password=PASSWORD, **settings):
        return dial(self.server, "qbittorrent", username=NAME, password=password, **settings)


def trouble(service):
    with pytest.raises(ServiceError) as caught:
        service.fetch()
    return caught.value


@pytest.fixture
def torrents(serve):
    news = recorded("qbittorrent")
    return lambda *names, **options: Torrents(serve, *[news[name] for name in names or ["usual"]], **options)


@pytest.mark.parametrize("version", [4, 5])
def test_signs_in_once_and_again_after_a_restart(torrents, version):
    qb = torrents(version=version)
    service = qb.dial()
    assert service.fetch().torrents and service.fetch().torrents
    assert qb.logins == 1
    qb.valid = "nothing"  # a restart forgets everyone
    assert service.fetch().torrents
    assert qb.logins == 2


@pytest.mark.parametrize("version", [4, 5])
def test_never_repeats_a_wrong_password(torrents, version):
    """Five wrong tries would get the address banned, and everything else that runs there."""
    qb = torrents(version=version)
    service = qb.dial(password="wrong")
    for _ in range(6):
        error = trouble(service)
    assert error.title == "refused the password" and error.certain
    assert qb.logins == 1


def test_a_wrong_clock_is_not_a_wrong_password(torrents):
    """A sign-in ends after an hour by qBittorrent's clock, which can be long ago by ours."""
    qb = torrents()
    qb.ends = "Thu, 25-Dec-2025 07:27:15 GMT"
    service = qb.dial()
    assert service.fetch().torrents and service.fetch().torrents
    assert qb.logins == 1


def test_a_proxy_in_trouble_is_not_a_wrong_password(torrents):
    qb = torrents()
    service = qb.dial()
    qb.answer = Answer("Bad gateway", 502)
    assert trouble(service).title == "is having trouble"
    qb.answer = None
    assert service.fetch().torrents


def test_a_ban_says_how_to_get_out_of_it(torrents):
    qb = torrents()
    qb.answer = Answer("Your IP address has been banned after too many failed authentication attempts.", 403)
    error = trouble(qb.dial())
    assert error.title == "has shut the dashboard out" and "an hour" in error.detail


def test_no_password_given(torrents):
    assert trouble(torrents().dial(password="")).title == "needs a user name and password"


def test_an_api_key_needs_no_signing_in(serve):
    server = serve(otherwise=Answer(recorded("qbittorrent")["usual"]))
    assert dial(server, "qbittorrent", key="qbt_lab").fetch().torrents
    [asked] = server.asked
    assert asked.headers["Authorization"] == "Bearer qbt_lab"
    assert trouble(dial(serve(otherwise=Answer("Forbidden", 403)), "qbittorrent", key="old")).title == "refused the API key"


@pytest.mark.parametrize("answer, title", [
    (Answer("Unauthorized", 401), "doesn't accept that address"),
    (Answer("", 401), "isn't at that address"),  # Radarr or Sonarr
    (Answer("Not Found", 404), "isn't at that address"),
    (Answer("<!DOCTYPE html>"), "isn't at that address"),
])
def test_a_wrong_address(serve, answer, title):
    assert trouble(dial(serve(otherwise=answer), "qbittorrent", password="x")).title == title


def test_leaves_the_port_out_of_the_host_header(torrents):
    """Or qBittorrent turns us away when Docker publishes its page on another port."""
    qb = torrents()
    qb.dial().fetch()
    assert {asked.headers["Host"] for asked in qb.server.asked} == {"127.0.0.1"}


def test_what_is_downloading(torrents):
    facts = torrents().dial().fetch()
    metropolis = next(torrent for torrent in facts.torrents if torrent.name.startswith("Metropolis"))
    assert metropolis.state == "downloading" and 35 < metropolis.percent < 36 and metropolis.complete
    assert facts.speed == 645883 and facts.sharing == 4 and facts.free == 49536409600
    assert not facts.paused and facts.cut_off_since is None


def test_changes_are_added_to_what_is_known(torrents):
    qb = torrents("usual", "changes")
    service = qb.dial()
    before = {torrent.hash: torrent for torrent in service.fetch().torrents}
    after = {torrent.hash: torrent for torrent in service.fetch().torrents}
    robin = "96758145fd415d7777fab435a5a19a90d60e59f6"
    assert before.keys() == after.keys()
    assert after[robin].percent > before[robin].percent and after[robin].name == before[robin].name
    assert [path.partition("=")[2] for path in qb.server.paths() if "maindata" in path] == ["0", "0", "1"]


def test_removed_torrents_go_away(serve):
    news = recorded("qbittorrent")["usual"]
    gone = next(iter(news["torrents"]))
    qb = Torrents(serve, news, {"rid": 2, "torrents_removed": [gone]})
    service = qb.dial()
    service.fetch()
    assert gone not in {torrent.hash for torrent in service.fetch().torrents}


def test_every_state(torrents):
    facts = torrents("every state").dial().fetch()
    states = {}
    for torrent in facts.torrents:
        states.setdefault(torrent.state, []).append(torrent.name.split(".")[0])
    assert {state: len(names) for state, names in states.items()} == {
        "downloading": 3,
        "starting": 2,
        "queued": 3,
        "paused": 1,
        "error": 1,
        "missing": 1,
    }
    assert facts.sharing == 8


def test_a_state_from_the_future(serve):
    news = recorded("qbittorrent")["usual"]
    for torrent in news["torrents"].values():
        torrent["state"] = "teleporting"
    assert {torrent.state for torrent in Torrents(serve, news).dial().fetch().torrents} == {"downloading"}


def test_the_log_says_what_went_wrong(serve):
    news = recorded("qbittorrent")["usual"]
    first, second = list(news["torrents"].values())[:2]
    first.update(name="The.General.1926.480p.WEB.x264-LAB", state="error")
    second.update(name="Not.In.The.Log", state="error")
    qb = Torrents(serve, news)
    service = qb.dial()
    service.fetch()
    found = {torrent.name: torrent.why for torrent in service.fetch().torrents if torrent.state == "error"}
    assert found == {"The.General.1926.480p.WEB.x264-LAB": "No space left on device", "Not.In.The.Log": None}
    assert sum("log/main" in path for path in qb.server.paths()) == 1


def test_losing_the_internet_connection(serve):
    news = recorded("qbittorrent")["usual"]
    news["server_state"]["connection_status"] = "disconnected"
    back = {"rid": 3, "server_state": {"connection_status": "firewalled"}}
    service = Torrents(serve, news, {"rid": 2}, back).dial()
    since = service.fetch().cut_off_since
    assert since and service.fetch().cut_off_since == since
    assert service.fetch().cut_off_since is None


def test_private_tracker_addresses_are_not_even_remembered(torrents):
    service = torrents().dial()
    facts = service.fetch()
    assert "PRIVATE" in str(recorded("qbittorrent")["usual"])
    assert "PRIVATE" not in repr(facts) and "PRIVATE" not in repr(service._torrents)


# ------------------------------------------------------------------ how long nothing has arrived

DAY = 24 * 60  # minutes


class Download:
    """One download that was added two days ago, and got its last data yesterday."""

    def __init__(self, serve, later, server=None, **changes):
        news = recorded("qbittorrent")["usual"]
        self.hash, row = next((hash, row) for hash, row in news["torrents"].items() if row["progress"] < 1)
        row |= {"state": "stalledDL", "amount_left": 5000}
        row |= {"added_on": int(time.time()) - 2 * 86400, "last_activity": int(time.time()) - 86400}
        news["torrents"] = {self.hash: row | changes}
        news["server_state"] |= server or {}
        self.qb = Torrents(serve, news)
        self.service, self.later = self.qb.dial(), later

    def idle(self):
        """In minutes."""
        [torrent] = [torrent for torrent in self.service.fetch().torrents if torrent.hash == self.hash]
        return round(torrent.idle.total_seconds() / 60)

    def next(self, server=None, **changes):
        """Five minutes later."""
        self.qb.news = [{"rid": 2, "torrents": {self.hash: changes}, "server_state": server or {}}]
        self.later(300)
        return self.idle()


def test_how_long_nothing_has_arrived(serve, later):
    download = Download(serve, later)
    assert download.idle() == download.next() == 0  # the computer may only just have been switched on
    assert download.next() == DAY
    assert download.next() == DAY + 5
    assert download.next(last_activity=int(time.time())) == DAY + 10  # it only sent something to somebody
    assert download.next(amount_left=4000) == 0
    assert download.next() == 5
    for state in ("queuedDL", "stoppedDL", "checkingDL", "moving"):
        assert download.next(state=state) == 5  # nothing can arrive now
    assert download.next(state="stalledDL") == 10
    assert download.next({"session_state": True}) == 10  # the owner paused everything
    assert download.next({"session_state": False, "connection_status": "disconnected"}) == 10
    assert download.next({"connection_status": "connected"}) == 15
    later(8 * 3600)  # the computer was asleep
    assert download.next() == 15


@pytest.mark.parametrize("row, server, idle", [
    # Its turn may have come right after the first look, which was ten minutes ago.
    ({"state": "queuedDL"}, {}, 10), ({"state": "stoppedDL"}, {}, 10), ({}, {"session_state": True}, 10),
    # These two are normal for a moment when qBittorrent starts.
    ({"state": "checkingResumeData"}, {}, DAY), ({}, {"connection_status": "disconnected"}, DAY),
])  # fmt: skip
def test_waiting_for_its_turn_is_not_being_stuck(serve, later, row, server, idle):
    download = Download(serve, later, server, **row)
    assert download.idle() == 0
    download.next({"session_state": False, "connection_status": "connected"}, state="stalledDL")
    assert download.next() == idle


def test_the_computer_with_qbittorrent_was_off(serve, later):
    """While the dashboard, on another one, had only just been started."""
    download = Download(serve, later)
    download.idle()
    later(2 * 86400)
    assert download.next() == download.next() == 0
    assert download.next() == DAY


def test_a_new_download_has_all_its_time_ahead(serve, later):
    """Even if qBittorrent's clock is behind, so that it seems to be an old one."""
    download = Download(serve, later)
    download.idle()
    old, download.hash = download.qb.news[0]["torrents"][download.hash], "new"
    assert download.next(**old) == 5
