from datetime import datetime, timezone

import pytest
from conftest import Answer

from dashboard.client import ServiceError
from dashboard.services.ombi import name

PENDING = "/api/v2/Requests/{}/pending/200/0/requestedDate/{}"


def test_who_asked_for_what(connected):
    server, ombi = connected("ombi")
    facts = ombi.fetch()
    assert [(request.title, request.who) for request in facts.new] == [
        ("Open Goldberg Variations", "Maya"),
        ("Sherlock Holmes", "Rosa"),
        ("Charade", "Rosa"),
        ("The General", "theo"),
    ]
    charade = facts.new[2]
    assert (charade.kind, charade.year, charade.tmdb) == ("movie", 1963, 4808)
    assert charade.asked == datetime(2026, 12, 25, 1, 51, 11, 101293, timezone.utc)
    assert charade.poster == "https://image.tmdb.org/t/p/w300/lab-4808.jpg"
    assert facts.new_total == 4 and facts.approved_total == len(facts.approved) == 7
    assert set(server.paths("POST")) == set()


def test_shows_say_which_episodes_are_there_already(connected):
    pioneer = next(request for request in connected("ombi")[1].fetch().approved if request.title == "Pioneer One")
    assert pioneer.seasons == {1: {1: True, 2: True, 3: True, 4: True, 5: False, 6: False}}
    assert (pioneer.tvdb, pioneer.tmdb) == (170551, 32968)


def test_private_details_stay_out(connected):
    facts = connected("ombi", "in 4k", "hidden requests")[1].fetch()
    assert "PRIVATE" not in repr(facts) and "@" not in repr(facts)


def test_requests_that_ombi_hides_behind_another_for_the_same_show(connected):
    facts = connected("ombi", "hidden requests")[1].fetch()
    shows = {(request.title, request.who, *request.seasons) for request in facts.new if request.kind == "tv"}
    assert shows == {
        ("Pioneer One", "Dev", 1),
        ("Pioneer One", "rosa", 1),
        ("The Adventures of Robin Hood", "Dev", 3),
        ("The Adventures of Robin Hood", "Maya", 4),
    }


def test_normal_and_4k_are_judged_separately(connected):
    facts = connected("ombi", "in 4k")[1].fetch()
    new = {request.title: request for request in facts.new if request.kind == "movie"}
    assert {title: request.in_4k for title, request in new.items()} == {
        "Big Buck Bunny": False,
        "Night of the Living Dead": True,  # approved in normal quality, still new in 4K
        "Charade": False,  # the other way round
        "Carnival of Souls": True,
    }
    assert new["Carnival of Souls"].asked.year == 2026
    assert new["Carnival of Souls"].who == "Dev"
    assert new["Night of the Living Dead"].who is None  # Ombi names only whoever asked first
    assert new["Big Buck Bunny"].who == "Living Room Tablet"
    approved = {request.title: request.in_4k for request in facts.approved if request.kind == "movie"}
    assert approved["Detour"] and approved["Nosferatu"] and not approved["Metropolis"]


@pytest.mark.parametrize("person, alias, expected", [
    ({"alias": "Maya", "userName": "maya77"}, None, "Maya"),
    ({"alias": "  ", "userName": "junebug55"}, None, "junebug55"),
    ({"alias": None, "userName": "someone@mail.test"}, None, "someone"),
    ({"alias": None, "userName": "Api", "isSystemUser": True}, None, "An app"),
    ({"alias": None, "userName": "Api", "isSystemUser": True}, "Kitchen Tablet", "Kitchen Tablet"),
    (None, None, None),
])
def test_names(person, alias, expected):
    assert name(person, alias) == expected


def test_reported_problems(connected):
    [issue] = connected("ombi")[1].fetch().issues
    assert (issue.title, issue.who) == ("Night of the Living Dead", "Rosa")
    assert issue.words == "Sound cuts out about ten minutes in"
    assert issue.page == "/issues/tt0063350"


def test_requests_that_never_reached_radarr_or_sonarr(connected):
    facts = connected("ombi", "unsent")[1].fetch()
    assert [(row.request, row.title) for row in facts.unsent] == [("movie-14", "A Trip to the Moon"), ("tv-9061", "Sherlock Holmes")]
    assert facts.unsent[0].why == "Connection refused (lab-tmp-ombi-tmdb:81)"


@pytest.mark.parametrize("gibberish", [
    "Value cannot be null. (Parameter 'source')",  # what a wrong key for Radarr gives
    "The input string '/tv' was not in a correct format.",  # and a missing folder for Sonarr
    None,
])
def test_errors_only_a_programmer_could_love(connected, gibberish):
    row = {"requestId": 3, "type": 1, "title": "Charade", "error": gibberish}
    [unsent] = connected("ombi", answers={"/api/v1/RequestRetry": [row]})[1].fetch().unsent
    assert unsent.why is None


def test_a_broken_retry_list_is_left_alone_for_a_while(connected):
    server, ombi = connected("ombi", answers={"/api/v1/RequestRetry": Answer(status=500)})
    assert ombi.fetch().unsent == [] and ombi.fetch().unsent == []
    assert server.paths().count("/api/v1/RequestRetry") == 1


def test_when_a_request_was_approved(connected):
    server, ombi = connected("ombi")
    path = "/api/v2/Requests/movie/processing/200/0/requestedDate/desc"
    everything = server.answers[path]
    server.answers[path] = everything | {"collection": everything["collection"][1:]}
    late = everything["collection"][0]["title"]
    assert all(request.approved_since is None for request in ombi.fetch().approved)  # who knows how long ago
    server.answers[path] = everything
    facts = ombi.fetch()
    assert [request.title for request in facts.approved if request.approved_since] == [late]
    first = next(request.approved_since for request in facts.approved if request.title == late)
    assert next(request.approved_since for request in ombi.fetch().approved if request.title == late) == first


@pytest.mark.parametrize("answer, key, title, certain", [
    (Answer("Invalid API Key", 401), "wrong", "refused the API key", True),
    (Answer("", 401), "", "needs an API key", True),
    (Answer("", 401), "some-key", "isn't at that address", False),  # Radarr and Sonarr answer like this
    (Answer("<!DOCTYPE html><title>Ombi</title>"), "some-key", "isn't at that address", False),
])
def test_refusals(serve, answer, key, title, certain):
    from conftest import dial

    with pytest.raises(ServiceError) as caught:
        dial(serve(otherwise=answer), "ombi", key=key).fetch()
    assert (caught.value.title, caught.value.certain) == (title, certain)
