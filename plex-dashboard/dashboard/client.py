"""Talking to the services: one place that turns network trouble into words the owner can act on."""

from __future__ import annotations

import http.client
import logging
import os
import socket
import ssl
import time
from typing import Any
from urllib.parse import urlsplit

import requests

from .config import ServiceSettings, without_login

log = logging.getLogger(__name__)


class ServiceError(Exception):
    """A service can't be used right now. `title` finishes a sentence that starts with its name."""

    def __init__(self, title: str, detail: str, *, certain: bool = False, busy: bool = False):
        super().__init__(f"{title}: {detail}")
        self.title = title
        self.detail = detail
        self.certain = certain  # a refused key stays refused; a missed answer may be a blip
        self.busy = busy  # it was there, but took too long


class Client:
    """Read-only HTTP access to one service."""

    timeout = (4, 12)  # seconds to connect, seconds to wait for an answer
    rest = 10  # after an answer that took a second, leave the service alone for at least this many seconds
    hung_up = "It hung up without answering. If it expects HTTPS, use https:// in {variable}_URL."

    def __init__(self, name: str, settings: ServiceSettings, *, headers: dict | None = None, verify: bool = True):
        self.name = name
        self.variable = name.upper()  # RADARR in RADARR_URL
        self.base = without_login(settings.url)
        self.session = requests.Session()
        if self.base != settings.url:
            self.session.auth = requests.utils.get_auth_from_url(settings.url)
        self.session.trust_env = False  # home-network addresses never go through a proxy
        self.session.verify = verify
        self.session.headers.update({"Accept": "application/json", "User-Agent": "plex-dashboard", **(headers or {})})
        self._kept: dict[str, tuple[float, Any]] = {}

    def request(self, method: str, path: str, **options) -> requests.Response:
        """Send one request. Any HTTP status is returned; only a missing answer raises."""
        options.setdefault("timeout", self.timeout)
        options.setdefault("allow_redirects", False)
        try:
            return self.session.request(method, self.base + path, **options)
        except requests.RequestException as error:
            raise self._unreachable(error) from error

    def json(self, path: str, **options) -> Any:
        """GET some JSON."""
        response = self.request("GET", path, **options)
        self.check(response)
        return self.decode(response)

    def due(self, path: str, keep: float) -> bool:
        """Is it time for maybe() to ask again? After a miss it is in five minutes."""
        asked, answer = self._kept.get(path, (float("-inf"), None))
        return time.monotonic() - asked >= (300 if answer is None else keep)

    def maybe(self, path: str, *, keep: float, **options) -> Any:
        """Like json(), for what is only nice to know: None if it can't be had. Asks once in `keep` seconds."""
        if self.due(path, keep):
            try:
                answer = self.json(path, **options)
            except ServiceError as error:
                log.info("%s %s", self.name, error)
                answer = None
            self._kept[path] = (time.monotonic(), answer)
        return self._kept[path][1]

    def check(self, response: requests.Response) -> None:
        """Raise unless the answer is a success. Services override this to explain their own refusals."""
        if response.status_code < 300:
            return
        if response.status_code in (401, 403):
            raise ServiceError("refused the dashboard", f"Check the key or password for {self.name}.", certain=True)
        if response.status_code >= 500:
            raise ServiceError("is having trouble", f"It answered with error {response.status_code}.")
        raise self.wrong_address(f"it answered {response.status_code}")

    def decode(self, response: requests.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            raise self.wrong_address("the answer didn't come from its API") from None

    def wrong_address(self, reason: str) -> ServiceError:
        return ServiceError(
            "isn't at that address",
            f"Asked {self.base}, but {reason}. Check the port in {self.variable}_URL, and the URL base if you set one.",
        )

    def _unreachable(self, error: BaseException) -> ServiceError:
        cause = error
        while cause.__cause__ or cause.__context__:
            cause = cause.__cause__ or cause.__context__
        host = urlsplit(self.base).hostname or self.base
        if host in ("localhost", "127.0.0.1", "::1") and os.path.exists("/.dockerenv"):
            detail = (
                f"{self.variable}_URL says {host}, but inside Docker that usually means the dashboard itself. "
                "Use your server's address on the network, such as 192.168.1.10."
            )
        elif isinstance(cause, socket.gaierror):
            detail = f"There's no machine called {host} on the network. Check {self.variable}_URL."
        elif isinstance(cause, ssl.SSLCertVerificationError):
            detail = f"The certificate at {self.base} can't be verified. Use its http:// address, or set VERIFY_TLS=no."
        elif isinstance(cause, ssl.SSLError):
            detail = f"{self.base} doesn't speak HTTPS. Try http:// in {self.variable}_URL."
        elif isinstance(error, requests.Timeout) or isinstance(cause, TimeoutError):
            detail = f"No answer from {self.base} in time. The machine may be off, asleep or very busy."
            if self.base.startswith("https:"):
                detail = f"No answer from {self.base} in time. If it doesn't use HTTPS, try http:// in {self.variable}_URL."
        elif isinstance(cause, http.client.RemoteDisconnected):
            detail = self.hung_up.format(variable=self.variable)
        elif isinstance(cause, ConnectionRefusedError):
            detail = (
                f"Nothing is listening at {self.base}. "
                f"Check that {self.name} is running, and the address and port in {self.variable}_URL."
            )
        else:
            detail = f"Can't reach {self.base}. Check that the machine is on and {self.name} is running."
        busy = isinstance(cause, TimeoutError) and not isinstance(error, requests.ConnectTimeout)
        return ServiceError("isn't answering", detail, busy=busy)
