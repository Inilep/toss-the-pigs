import json
import re

import pytest
from conftest import RECORDED, Answer, dial

from dashboard.client import ServiceError
from dashboard.services import jackett as module

SAMPLES = json.loads((RECORDED / "jackett-errors.json").read_text())
FAILING, HEALTHY = (module.RECENTLY.format(state=state, key="PRIVATE-KEY") for state in ("failing", "healthy"))


@pytest.fixture
def clock(monkeypatch):
    """Lets a test skip ahead in time."""

    class Clock:
        now = 1000.0

        def skip(self, minutes):
            self.now += minutes * 60

    clock = Clock()
    monkeypatch.setattr(module.time, "monotonic", lambda: clock.now)
    return clock


def state(*ids):
    return {"Results": [], "Indexers": [{"ID": id, "Name": id, "Status": 2, "Results": 0} for id in ids]}


def broken(jackett):
    return [indexer.name for indexer in jackett.fetch().broken]


def test_never_searches_the_sites_for_real():
    """With another category, or "category" in small letters, Jackett would contact every one of them."""
    assert module.RECENTLY.endswith("&Query=&Category%5B%5D=1")


def test_a_failing_indexer_gets_time_to_recover(connected, clock):
    server, jackett = connected("jackett")
    assert broken(jackett) == []
    clock.skip(40)
    assert broken(jackett) == []
    clock.skip(40)
    assert broken(jackett) == ["Cinema Attic", "Internet Archive", "LinuxTracker", "Reel Keepers"]
    server.answers[HEALTHY] = state("cinemaattic", "internetarchive", "reelkeepers")
    server.answers[FAILING] = state("linuxtracker")
    clock.skip(6)
    assert broken(jackett) == ["LinuxTracker"]


def test_one_success_in_between_starts_the_clock_again(connected, clock):
    server, jackett = connected("jackett")
    jackett.fetch()
    clock.skip(60)
    server.answers[HEALTHY], server.answers[FAILING] = state("linuxtracker"), state()
    jackett.fetch()
    clock.skip(20)
    server.answers[HEALTHY], server.answers[FAILING] = state(), state("linuxtracker")
    assert "LinuxTracker" not in broken(jackett)
    clock.skip(80)
    assert "LinuxTracker" in broken(jackett)


def test_all_failing_at_once_is_reported_at_once(connected, clock):
    server, jackett = connected("jackett")
    ids = [row["id"] for row in server.answers["/api/v2.0/indexers?configured=true"]]
    server.answers[FAILING], server.answers[HEALTHY] = state(*ids), Answer("Indexer is not configured", 404)
    facts = jackett.fetch()
    assert len(facts.broken) == facts.indexers == 7


def test_asks_for_the_recent_results_only_now_and_then(connected, clock):
    server, jackett = connected("jackett")
    for _ in range(5):
        jackett.fetch()
        clock.skip(1)
    assert server.paths().count(FAILING) == 1


def test_stops_asking_if_jackett_did_search(connected, clock):
    server, jackett = connected("jackett")
    server.answers[FAILING] = {"Results": [{}], "Indexers": [{"ID": "linuxtracker", "Status": 1, "Results": 12}]}
    jackett.fetch()
    clock.skip(10)
    jackett.fetch()
    assert server.paths().count(FAILING) == 1


@pytest.mark.parametrize("cause, words", [
    ("JSON site answers HTTP 503 with an HTML page", "The site answered with error 503"),
    ("Cloudflare challenge page", "Blocked by a Cloudflare check, needs FlareSolverr"),
    ("site never answers (100 s)", "The site didn't answer in time"),
    ("site rejects the saved login", "Username or password incorrect"),
    ("site name does not resolve", "The site's address doesn't exist, or Jackett has no internet"),
    ("site down, and its passkey is in the URL", "The site answered with error 502"),
])
def test_explains_errors(cause, words):
    assert module.explain(next(sample["last_error"] for sample in SAMPLES if sample["cause"] == cause)) == words


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda sample: sample["cause"])
def test_errors_become_one_short_line_without_secrets(sample):
    words = module.explain(sample["last_error"])
    assert words and len(words) <= 120
    assert not re.search(r"sekret|<|\n", words)


def test_a_key_may_also_be_in_the_path():
    error = "Exception (demo): Wrong format at https://tracker.test/rss/sekret123/list?passkey=sekret456 (line 3)"
    assert module.explain(error) == "Wrong format at tracker.test (line 3)"


def test_looks_up_a_missing_reason_in_the_log(connected, clock):
    _, jackett = connected("jackett")
    jackett.fetch()
    clock.skip(80)
    found = {indexer.name: indexer.why for indexer in jackett.fetch().broken}
    assert found["LinuxTracker"]


def test_an_outdated_version(connected):
    assert not connected("jackett")[1].fetch().outdated
    assert connected("jackett", "outdated")[1].fetch().outdated


# ---------------------------------------------------------------- signing in


def guarded(connected, password, tried):
    """Jackett with an admin password: everything but its health page asks for a cookie first."""
    server, jackett = connected("jackett", password=tried)
    open_pages = dict(server.answers)

    def guard(body):
        return lambda asked: body if "Jackett=good" in asked.headers.get("Cookie", "") else Answer(status=302)

    for path in list(server.answers):
        if path != "/health":
            server.answers[path] = guard(open_pages[path])

    def sign_in(asked):
        cookie = {"Set-Cookie": "Jackett=good; path=/"} if asked.body == f"password={password}" else {}
        return Answer(status=302, headers={"Location": "/UI/Dashboard", **cookie})

    server.answers["/UI/Dashboard"] = sign_in
    server.answers["/UI/Login?cookiesChecked=1"] = Answer("<title>Login</title>")
    return server, jackett


def test_signs_in_with_the_admin_password(connected):
    server, jackett = guarded(connected, "lab-secret", "lab-secret")
    assert jackett.fetch().indexers == 7
    jackett.fetch()
    assert len(server.paths("POST")) == 1


@pytest.mark.parametrize("tried, title", [("", "needs its admin password"), ("wrong", "refused the admin password")])
def test_without_the_right_password(connected, tried, title):
    with pytest.raises(ServiceError) as caught:
        guarded(connected, "lab-secret", tried)[1].fetch()
    assert caught.value.title == title and caught.value.certain


def test_a_cookie_for_the_asking_without_a_password(connected):
    server, jackett = guarded(connected, "unused", "")
    server.answers["/UI/Login?cookiesChecked=1"] = Answer(status=302, headers={"Set-Cookie": "Jackett=good; path=/"})
    assert jackett.fetch().indexers == 7
    assert not server.paths("POST")


def test_something_else_at_that_address(serve):
    page = Answer("<!doctype html><title>Radarr</title>")
    with pytest.raises(ServiceError) as caught:
        dial(serve({"/health": page}, otherwise=Answer(status=401)), "jackett").fetch()
    assert caught.value.title == "isn't at that address"
