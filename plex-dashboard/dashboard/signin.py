"""The sign-in page: one password, remembered by each device.

Nothing is stored. A signed-in device holds a signed cookie, and the signing key is made from the
settings, so a restart keeps everyone signed in and a new password signs everyone out.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import os
import threading
import time
from collections import deque
from datetime import timedelta
from typing import NamedTuple

from flask import Flask, abort, redirect, render_template, request, session
from flask.sessions import SecureCookieSessionInterface

from .config import Settings

log = logging.getLogger(__name__)

REMEMBER = timedelta(days=90)  # counted from the last visit
WINDOW = 15 * 60  # seconds over which wrong passwords are counted
TRIES = 5  # wrong passwords allowed from one visitor in that time
TRIES_OVERALL = 50  # and from everyone together, in case one visitor poses as many

OPEN = {"static", "healthz", "sign_in"}  # what a visitor may see without signing in

# What this page needs from the web server.
SERVER = {
    "clear_untrusted_proxy_headers": False,  # or waitress would hide what a reverse proxy says about the visitor
    "max_request_body_size": 10_000,  # the only thing anyone sends is a password
}


def signing_key(settings: Settings) -> bytes:
    """Made from the password and the services' API keys.

    With the password alone, a stranger could sign cookies with guessed passwords and see which one
    works, without ever meeting the limit on wrong passwords. The API keys can't be guessed.
    """
    unguessable = [service.key for service in settings.services.values() if service.key] or [os.urandom(32).hex()]
    return hashlib.scrypt(settings.password.encode(), salt="\n".join(unguessable).encode(), n=2**14, r=8, p=1)


class Visitor(NamedTuple):
    address: str
    at_home: bool  # did they come straight from the home network, not through a proxy?


class WrongTries:
    """Remembers recent wrong passwords, so that guessing is slow. Devices already signed in are unaffected."""

    def __init__(self) -> None:
        self._recent: deque[tuple[float, Visitor]] = deque()
        self._lock = threading.Lock()

    def too_many(self, visitor: Visitor) -> bool:
        with self._lock:
            while self._recent and self._recent[0][0] < time.monotonic() - WINDOW:
                self._recent.popleft()
            mine = sum(1 for _, who in self._recent if who == visitor)
            # Strangers guessing outside can't lock anyone out at home.
            return mine >= TRIES or (len(self._recent) >= TRIES_OVERALL and not visitor.at_home)

    def add(self, visitor: Visitor) -> None:
        with self._lock:
            self._recent.append((time.monotonic(), visitor))

    def forgive(self, visitor: Visitor) -> None:
        with self._lock:
            self._recent = deque(entry for entry in self._recent if entry[1] != visitor)


class Cookies(SecureCookieSessionInterface):
    def get_cookie_secure(self, app: Flask) -> bool:
        """Keep the cookie to HTTPS when that's how the visitor came. At home it may be plain http://."""
        outside = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
        return request.is_secure or outside == "https"


def ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Read an address as a proxy may write it: 1.2.3.4, 1.2.3.4:5678 or [2001:db8::1]:5678."""
    text = text.strip()
    if text.startswith("["):
        text = text[1:].partition("]")[0]
    elif text.count(":") == 1:
        text = text.partition(":")[0]
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def visitor() -> Visitor:
    """Who is it? Through a reverse proxy at home, the address is the last one the proxy noted down."""
    direct = ip(request.remote_addr or "")
    near = bool(direct and not direct.is_global)
    noted = ip(request.headers.get("X-Forwarded-For", "").rpartition(",")[2])
    return Visitor(str(noted if noted and near else direct), near and "X-Forwarded-For" not in request.headers)


def require_password(app: Flask, settings: Settings) -> None:
    """Put the whole app behind the sign-in page."""
    app.secret_key = signing_key(settings)
    app.session_interface = Cookies()
    app.config.update(
        PERMANENT_SESSION_LIFETIME=REMEMBER,
        SESSION_COOKIE_NAME="plex_dashboard",
        SESSION_COOKIE_SAMESITE="Lax",
    )
    wrong_tries = WrongTries()

    @app.before_request
    def check():
        if request.endpoint in OPEN or session.get("signed_in"):
            return None
        if request.path == "/":
            return redirect("sign-in")  # relative, so it also works under a path such as /dash/
        abort(401)

    @app.route("/sign-in", methods=["GET", "POST"])
    def sign_in():
        if request.method != "POST":  # some programs that watch over others ask with HEAD
            return redirect("./") if session.get("signed_in") else render_template("sign-in.html")
        who = visitor()
        if wrong_tries.too_many(who):
            message = f"Too many wrong passwords. Try again in {WINDOW // 60} minutes."
            return render_template("sign-in.html", message=message), 429
        if not hmac.compare_digest(request.form.get("password", "").encode(), settings.password.encode()):
            wrong_tries.add(who)
            log.warning("Wrong dashboard password from %s", who.address)
            return render_template("sign-in.html", message="That isn't the password. Try again."), 401
        wrong_tries.forgive(who)
        session.permanent = True
        session["signed_in"] = True
        return redirect("./", 303)

    @app.post("/sign-out")
    def sign_out():
        session.clear()
        return redirect("sign-in", 303)
