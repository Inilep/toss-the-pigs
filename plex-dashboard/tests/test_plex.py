import contextlib
import socket
import threading

import pytest
from conftest import Answer, dial

from dashboard.client import ServiceError
from dashboard.config import ServiceSettings
from dashboard.services import plex as module


def streams(connected, *situations):
    return {stream.device: stream for stream in connected("plex", *situations)[1].fetch().streams}


def test_who_is_watching_what(connected):
    found = streams(connected, "five users")
    phone = found["Dev iPhone"]
    assert (phone.title, phone.season, phone.episode, phone.who) == ("Pioneer One", 1, 1, "dev_k")
    assert phone.state == "playing" and phone.way == "direct" and not phone.remote
    assert round(phone.percent) == 15 and round(phone.left / 60) == 29
    assert found["Playroom Roku"].state == "buffering" and found["Living Room TV"].state == "paused"
    assert found["Rosa iPad"].remote
    film = found["Chrome"]
    assert (film.kind, film.title, film.year) == ("movie", "Night of the Living Dead", 1968)


def test_rows_do_not_jump_around(connected):
    """Plex lists the streams in no particular order."""
    server, plex = connected("plex")
    before = [stream.id for stream in plex.fetch().streams]
    server.answers["/status/sessions"]["MediaContainer"]["Metadata"].reverse()
    assert [stream.id for stream in plex.fetch().streams] == before == sorted(before, key=int)


def test_converting(connected):
    found = streams(connected)
    assert (found["Chrome"].way, found["Chrome"].quality) == ("video", "720p")
    assert found["Bedroom Roku"].way == "sound"
    assert found["Kitchen iPad"].way == "direct"


def test_a_conversion_that_vanished(connected):
    """After some crashes, Plex keeps the stream but forgets how it was sent, so "Direct play" would be a guess."""
    server, plex = connected("plex")
    for row in server.answers["/status/sessions"]["MediaContainer"]["Metadata"]:
        row.pop("Session"), row.pop("TranscodeSession", None)
    assert {stream.way for stream in plex.fetch().streams} == {None}


def test_music_and_clips(connected):
    found = streams(connected, "music and clips")
    song = found["Maya Pixel"]
    assert (song.kind, song.title, song.detail) == ("track", "The Entertainer", "Scott Joplin feat. Lab Band")
    assert found["Firefox"].title == "Beach day 2019"


def test_nobody_watching(connected):
    facts = connected("plex", "nobody")[1].fetch()
    assert facts.streams == [] and facts.server == "Lab Plex (claimed)"


def test_live_tv_has_no_end(connected):
    tuned = {"type": "episode", "title": "Evening news", "duration": 3600000, "Media": [{"origin": "livetv"}]}
    _, plex = connected("plex", answers={"/status/sessions": {"MediaContainer": {"size": 1, "Metadata": [tuned]}}})
    [stream] = plex.fetch().streams
    assert (stream.title, stream.live, stream.percent, stream.left) == ("Evening news", True, None, None)


def test_the_version_that_is_playing(connected):
    """Plex lists every version of a film, and the first one isn't always the one."""
    assert [stream.quality for stream in streams(connected, "two versions").values()] == ["SD"]


def test_a_crashed_conversion(connected):
    [stream] = streams(connected, "crashed").values()
    assert stream.state == "playing" and stream.trouble == "failed"


def test_a_conversion_that_cannot_keep_up(connected, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    server, plex = connected("plex", "too slow")
    convert = server.answers["/status/sessions"]["MediaContainer"]["Metadata"][0]["TranscodeSession"]

    def trouble(later=0, **changes):
        now[0] += later
        convert.update(changes)
        return plex.fetch().streams[0].trouble

    assert trouble() is None  # they all start slowly
    assert trouble(later=10) is None
    assert trouble(later=10) == "slow"
    assert trouble(speed=0.0) is None  # resting, or paused
    assert trouble(speed=0.4) is None
    assert trouble(later=20) == "slow"
    assert trouble(throttled=True) is None  # far enough ahead


def test_private_details_stay_out(connected):
    for situation in ("usual", "five users", "update"):
        assert "PRIVATE" not in repr(connected("plex", situation)[1].fetch())


def test_updates(connected):
    assert not connected("plex")[1].fetch().outdated
    assert connected("plex", "update")[1].fetch().outdated


def test_posters_only_for_what_is_playing(connected):
    server, plex = connected("plex", "five users")
    assert plex.poster("anything") is None
    picture = Answer(b"jpeg", headers={"Content-Type": "image/jpeg"})
    server.otherwise = picture
    names = {stream.poster for stream in plex.fetch().streams}
    asked = len(server.asked)
    for name in names:
        assert plex.poster(name) == ("image/jpeg", b"jpeg")
        assert "/" not in name and "thumb" not in name
    assert all(each.path.startswith("/photo/:/transcode?width=160&height=240") for each in server.asked[asked:])
    assert plex.poster("../../identity") is None and plex.poster("/library/metadata/1/thumb/1") is None
    server.otherwise = Answer("<html>", headers={"Content-Type": "text/html"})
    assert plex.poster(names.pop()) is None


@pytest.mark.parametrize("answer, key, title, certain", [
    (Answer("", 401), "", "needs a token", True),
    (Answer("", 401), "old", "refused the token", True),
    (Answer("", 403), "a-friend's", "only shows this to its owner", True),
    (Answer("", 404), "right", "isn't at that address", False),
])
def test_refusals(serve, answer, key, title, certain):
    with pytest.raises(ServiceError) as caught:
        dial(serve(otherwise=answer), "plex", key=key).fetch()
    assert (caught.value.title, caught.value.certain) == (title, certain)


def test_starting_up(connected):
    server, plex = connected("plex", "starting")
    body = server.answers["/status/sessions"]
    server.answers["/status/sessions"] = Answer(body, 503, {"Content-Type": "application/json"})
    with pytest.raises(ServiceError) as caught:
        plex.fetch()
    assert caught.value.title == "is still starting up" and "database migrations" in caught.value.detail


def test_a_server_that_insists_on_secure_connections():
    """Plex closes a plain connection without a word when its "Secure connections" setting is "Required"."""
    with socket.create_server(("127.0.0.1", 0)) as closed_door:

        def hang_up():
            with contextlib.suppress(OSError):
                while True:
                    visitor, _ = closed_door.accept()
                    visitor.recv(1000)
                    visitor.close()

        threading.Thread(target=hang_up, daemon=True).start()
        url = f"http://127.0.0.1:{closed_door.getsockname()[1]}"
        with pytest.raises(ServiceError) as caught:
            module.Plex(ServiceSettings(url=url, link=url, key="right")).fetch()
    assert '"Secure connections" to "Preferred"' in caught.value.detail


@pytest.mark.parametrize("resolution, words", [("1080", "1080p"), ("720p", "720p"), ("4k", "4K"), ("sd", "SD"), (None, None)])
def test_quality(resolution, words):
    assert module.quality(resolution) == words


def test_the_token_travels_in_a_header(connected):
    server, plex = connected("plex")
    plex.fetch()
    assert {asked.headers["X-Plex-Token"] for asked in server.asked} == {"PRIVATE-KEY"}
    assert not any("PRIVATE-KEY" in asked.path for asked in server.asked)
