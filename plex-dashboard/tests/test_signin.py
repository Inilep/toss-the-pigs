import hashlib
import re
import threading

import pytest
import requests
import waitress
from flask import Flask, jsonify
from flask.sessions import SecureCookieSessionInterface

from dashboard import signin
from dashboard.config import ServiceSettings, Settings

PASSWORD = "correct horse"


def make_settings(password=PASSWORD, key="0123456789abcdef0123456789abcdef"):
    return Settings(services={"radarr": ServiceSettings("http://nas:7878", "http://nas:7878", key=key)}, password=password)


def make_app(**changes):
    app = Flask("dashboard")
    signin.require_password(app, make_settings(**changes))
    app.get("/")(lambda: "the dashboard")
    app.get("/api/status", endpoint="status")(lambda: jsonify(private=True))
    app.get("/healthz", endpoint="healthz")(lambda: "ok")
    return app


def sign_in(client, password=PASSWORD, address="8.8.8.8", **headers):  # a public address, as Python sees it
    return client.post("/sign-in", data={"password": password}, headers=headers, environ_base={"REMOTE_ADDR": address})


@pytest.fixture
def client():
    return make_app().test_client()


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(signin.time, "monotonic", lambda: now[0])
    return now


def test_strangers_see_only_the_sign_in_page(client):
    home = client.get("/")
    assert (home.status_code, home.location) == (302, "sign-in")
    for path in ("/api/status", "/poster/abc", "/no-such-page", "/index.html"):
        assert client.get(path).status_code == 401
    for method in (client.post, client.put, client.delete, client.options):
        assert method("/api/status").status_code == 401
    page = client.get("/sign-in")
    assert page.status_code == 200 and b"Sign in" in page.data
    assert client.get("/static/app.css").status_code == 200  # the sign-in page needs it
    assert client.get("/healthz").data == b"ok"


def test_the_password_opens_the_dashboard(client):
    answer = sign_in(client)
    assert (answer.status_code, answer.location) == (303, "./")
    assert client.get("/").data == b"the dashboard"
    assert client.get("/api/status").json == {"private": True}
    assert client.get("/sign-in").location == "./"


@pytest.mark.parametrize("password", ["", "correct hors", "correct horse ", "CORRECT HORSE", "pässwörd", "x" * 5000])
def test_a_wrong_password_does_not(client, password):
    answer = sign_in(client, password)
    assert answer.status_code == 401 and b"isn't the password" in answer.data.replace(b"&#39;", b"'")
    assert "Set-Cookie" not in answer.headers
    assert client.get("/api/status").status_code == 401


def test_sending_no_password_at_all(client):
    assert client.post("/sign-in").status_code == 401
    assert client.post("/sign-in", json={"password": PASSWORD}).status_code == 401


def test_looking_at_the_page_is_not_a_wrong_password(client):
    for _ in range(signin.TRIES + 1):
        assert client.head("/sign-in").status_code == 200
    assert sign_in(client).status_code == 303


def test_signing_out(client):
    sign_in(client)
    assert client.post("/sign-out").location == "sign-in"
    assert client.get("/api/status").status_code == 401


def cookie_of(answer):
    return re.match(r"plex_dashboard=([^;]+)", answer.headers["Set-Cookie"])[1]


def status_with(app, cookie):
    client = app.test_client()
    client.set_cookie("plex_dashboard", cookie)
    return client.get("/api/status").status_code


def test_a_restart_keeps_devices_signed_in_but_a_new_password_does_not(client):
    cookie = cookie_of(sign_in(client))
    assert status_with(make_app(), cookie) == 200
    assert status_with(make_app(password="another password"), cookie) == 401
    assert status_with(make_app(key="f" * 32), cookie) == 401


def test_the_cookie_is_kept_out_of_reach(client):
    at_home = sign_in(client).headers["Set-Cookie"]
    assert "HttpOnly" in at_home and "SameSite=Lax" in at_home and "Secure" not in at_home
    assert "Expires=" in at_home  # outlives the browser window
    for proto in ("https", "HTTPS", "https, http"):
        assert "Secure" in sign_in(client, **{"X-Forwarded-Proto": proto}).headers["Set-Cookie"]
    assert PASSWORD not in at_home


def test_a_cookie_signed_with_the_password_alone_is_refused():
    """Otherwise guessed passwords could be tried on cookies, past the limit on wrong ones."""
    forger = Flask("forger")
    for salt in (b"", b"plex-dashboard sign-in"):
        forger.secret_key = hashlib.scrypt(PASSWORD.encode(), salt=salt, n=2**14, r=8, p=1)
        cookie = SecureCookieSessionInterface().get_signing_serializer(forger).dumps({"signed_in": True, "_permanent": True})
        assert status_with(make_app(), cookie) == 401
        assert status_with(make_app(key=""), cookie) == 401


def test_without_api_keys_the_signing_key_is_random():
    assert signin.signing_key(make_settings(key="")) != signin.signing_key(make_settings(key=""))
    assert signin.signing_key(make_settings()) == signin.signing_key(make_settings())


def test_guessing_is_slow(client, clock):
    for _ in range(signin.TRIES):
        assert sign_in(client, "wrong").status_code == 401
    blocked = sign_in(client)  # even the right password has to wait now
    assert blocked.status_code == 429 and b"Too many wrong passwords" in blocked.data
    assert sign_in(client, address="1.1.1.1").status_code == 303  # someone else isn't affected
    clock[0] += signin.WINDOW + 1
    assert sign_in(client).status_code == 303


def test_a_blocked_visitor_does_not_sign_out_other_devices(client):
    sign_in(client)
    stranger = make_app()
    for _ in range(signin.TRIES + 1):
        sign_in(stranger.test_client(), "wrong")
        sign_in(client.application.test_client(), "wrong")
    assert client.get("/api/status").status_code == 200


def test_signing_in_forgives_earlier_typos(client):
    for _ in range(3):
        for _ in range(signin.TRIES - 1):
            sign_in(client, "wrong")
        assert sign_in(client).status_code == 303


@pytest.mark.parametrize("proxy", ["127.0.0.1", "192.168.1.5", "172.18.0.2", "100.101.102.103", "::1", "fd00::5"])
def test_visitors_behind_a_proxy_are_told_apart(client, proxy):
    for port in range(signin.TRIES):  # some proxies add the port, which differs every time
        sign_in(client, "wrong", proxy, **{"X-Forwarded-For": f"9.9.9.9:{50000 + port}"})
    assert sign_in(client, address=proxy, **{"X-Forwarded-For": "9.9.9.9"}).status_code == 429
    assert sign_in(client, address=proxy, **{"X-Forwarded-For": "9.9.9.10"}).status_code == 303


def test_a_visitor_cannot_pose_as_many(client):
    made_up = ({"X-Forwarded-For": f"198.51.100.{n}"} for n in range(200))
    for _ in range(signin.TRIES):  # from the internet, the header is ignored
        assert sign_in(client, "wrong", "8.8.8.8", **next(made_up)).status_code == 401
    assert sign_in(client, "wrong", "8.8.8.8", **next(made_up)).status_code == 429
    # through a proxy, only the entry the proxy added counts, which comes last
    for n in range(signin.TRIES):
        sign_in(client, "wrong", "127.0.0.1", **{"X-Forwarded-For": f"198.51.100.{n}, 8.8.4.4"})
    assert sign_in(client, "wrong", "127.0.0.1", **{"X-Forwarded-For": "198.51.100.99, 8.8.4.4"}).status_code == 429
    # and if someone gets around both, there's an overall limit
    answers = {sign_in(client, "wrong", "172.17.0.1", **next(made_up)).status_code for _ in range(signin.TRIES_OVERALL)}
    assert answers == {401, 429}
    assert sign_in(client, address="1.1.1.1").status_code == 429  # which holds for everyone outside
    assert sign_in(client, address="172.17.0.1", **{"X-Forwarded-For": "192.168.1.20"}).status_code == 429
    assert sign_in(client, address="192.168.1.20").status_code == 303  # but not at home, where nobody can pose


def test_at_home_guessing_is_slow_too(client):
    for n in range(signin.TRIES_OVERALL):
        sign_in(client, "wrong", f"8.8.8.{n}")
    for _ in range(signin.TRIES):
        assert sign_in(client, "wrong", "192.168.1.20").status_code == 401
    assert sign_in(client, address="192.168.1.20").status_code == 429


def test_nobody_outside_can_use_up_the_tries_at_home(client):
    """Some proxies believe visitors who claim to come from an address at home."""
    for _ in range(signin.TRIES):
        sign_in(client, "wrong", "172.18.0.2", **{"X-Forwarded-For": "192.168.1.20"})
    assert sign_in(client, address="172.18.0.2", **{"X-Forwarded-For": "192.168.1.20"}).status_code == 429
    assert sign_in(client, address="192.168.1.20").status_code == 303


@pytest.mark.parametrize("written, expected", [
    ("1.2.3.4", "1.2.3.4"), (" 1.2.3.4:5678 ", "1.2.3.4"), ("2001:db8::1", "2001:db8::1"),
    ("[2001:db8::1]:5678", "2001:db8::1"), ("[2001:db8::1]", "2001:db8::1"),
    ("", "None"), ("unknown", "None"), ("1.2.3.4\n", "1.2.3.4"), ("<script>", "None"),
])
def test_reading_addresses(written, expected):
    assert str(signin.ip(written)) == expected


@pytest.fixture
def address():
    """The sign-in page on the web server the dashboard really runs on."""
    server = waitress.create_server(make_app(), host="127.0.0.1", port=0, **signin.SERVER)
    threading.Thread(target=server.run, daemon=True).start()
    yield f"http://127.0.0.1:{server.effective_port}"
    server.close()


def test_the_web_server_passes_on_what_a_proxy_says(address):
    browser = requests.Session()
    browser.trust_env = False

    def through_proxy(visitor, password):
        told = {"X-Forwarded-For": visitor, "X-Forwarded-Proto": "https"}
        return browser.post(f"{address}/sign-in", {"password": password}, headers=told, allow_redirects=False)

    for _ in range(signin.TRIES):
        assert through_proxy("8.8.8.8", "wrong").status_code == 401
    assert through_proxy("8.8.8.8", PASSWORD).status_code == 429
    answer = through_proxy("9.9.9.9", PASSWORD)
    assert answer.status_code == 303 and "Secure" in answer.headers["Set-Cookie"]
    assert browser.post(f"{address}/sign-in", {"password": "x" * 20_000}).status_code == 413
