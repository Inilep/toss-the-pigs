"""Real sockets, so the wording is checked against what actually goes wrong on a network."""
import socket

import pytest
from conftest import Answer

from dashboard.client import Client, ServiceError
from dashboard.config import ServiceSettings


def client(url):
    return Client("Radarr", ServiceSettings(url=url, link=url))


def trouble(url, **options):
    with pytest.raises(ServiceError) as caught:
        client(url).request("GET", "/", **options) if options else client(url).json("/")
    return caught.value


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_nothing_listening():
    error = trouble(f"http://127.0.0.1:{free_port()}")
    assert error.title == "isn't answering"
    assert "Nothing is listening" in error.detail and "Check that Radarr is running" in error.detail
    assert not error.certain and not error.busy


def test_unknown_machine():
    assert "no machine called no-such-host.invalid" in trouble("http://no-such-host.invalid:7878").detail


def test_no_answer_in_time():
    with socket.socket() as silent:  # accepts the connection and then says nothing
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        error = trouble(f"http://127.0.0.1:{silent.getsockname()[1]}", timeout=0.2)
    assert "No answer from" in error.detail and error.busy


def test_no_answer_to_https():
    """qBittorrent doesn't even hang up when it is spoken to in HTTPS and doesn't expect it."""
    with socket.create_server(("127.0.0.1", 0)) as silent:
        error = trouble(f"https://127.0.0.1:{silent.getsockname()[1]}", timeout=0.2)
    assert "try http:// in RADARR_URL" in error.detail


def test_https_address_on_a_plain_http_port(serve):
    assert "Try http://" in trouble(serve().url.replace("http://", "https://")).detail


def test_web_page_instead_of_an_api(serve):
    error = trouble(serve({"/": Answer("<!doctype html><title>Something else</title>")}).url)
    assert error.title == "isn't at that address" and "RADARR_URL" in error.detail


@pytest.mark.parametrize("status, title, certain", [
    (401, "refused the dashboard", True), (403, "refused the dashboard", True),
    (404, "isn't at that address", False), (503, "is having trouble", False),
])
def test_refusals(serve, status, title, certain):
    error = trouble(serve({"/": Answer(status=status)}).url)
    assert (error.title, error.certain) == (title, certain)


def test_redirects_are_not_followed(serve):
    """A login page or another host must never be handed the key."""
    elsewhere = serve({"/": {"stolen": True}})
    here = serve({"/": Answer(status=302, headers={"Location": elsewhere.url})})
    assert trouble(here.url).title == "isn't at that address"
    assert not elsewhere.asked


def test_answers_can_be_kept(serve):
    server = serve({"/a": {"n": 1}, "/a?page=2": {"n": 2}})
    radarr = client(server.url)
    assert radarr.maybe("/a", keep=60) == radarr.maybe("/a", keep=60) == {"n": 1}
    assert radarr.maybe("/a?page=2", keep=60) == {"n": 2}
    radarr.maybe("/a", keep=0)
    assert server.paths() == ["/a", "/a?page=2", "/a"]


def test_what_is_only_nice_to_know_may_fail(serve, later):
    server = serve()
    radarr = client(server.url)
    assert radarr.maybe("/missing", keep=3600) is None and radarr.maybe("/missing", keep=3600) is None
    assert server.paths() == ["/missing"]  # and it isn't asked for over and over
    server.answers["/missing"] = {"n": 1}
    later(300)
    assert radarr.maybe("/missing", keep=3600) == {"n": 1}  # but soon enough again


def test_a_login_in_the_address_is_used_but_not_shown(serve):
    server = serve({"/": {"n": 1}})
    radarr = client(server.url.replace("//", "//owner:s3cret%40home@"))
    assert radarr.json("/") == {"n": 1}
    assert server.asked[0].headers["Authorization"] == "Basic b3duZXI6czNjcmV0QGhvbWU="  # owner:s3cret@home
    server.answers = {}
    with pytest.raises(ServiceError) as caught:
        radarr.json("/")
    assert "127.0.0.1" in caught.value.detail and "s3cret" not in caught.value.detail
