"""Settings, read once at start from environment variables and, if there is one, a .env file."""

from __future__ import annotations

import os
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import takewhile
from urllib.parse import urlsplit

PASSWORD_LENGTH = 10  # the shortest allowed, since the sign-in page may face the internet
# A container keeps the settings it was made with, so restarting it changes nothing.
IN_DOCKER = os.path.exists("/.dockerenv")
RELOAD = "run docker compose up -d again" if IN_DOCKER else "restart the dashboard"
SERVICES = ("plex", "qbittorrent", "ombi", "radarr", "sonarr", "jackett")
# How the services' own pages begin, such as the settings page the API key is copied from.
PAGES = {"activity", "add", "calendar", "discover", "login", "requests-list", "settings", "system", "ui", "wanted", "web"}


@dataclass(frozen=True)
class ServiceSettings:
    url: str  # where the dashboard finds the service
    link: str  # where your browser finds it, usually the same
    key: str = field(default="", repr=False)
    username: str = ""
    password: str = field(default="", repr=False)


@dataclass(frozen=True)
class Settings:
    services: dict[str, ServiceSettings]
    password: str = field(repr=False)
    port: int = 8484
    low_space_gb: float | None = None  # None means a tenth of the disk, but no more than 100 GB
    verify_tls: bool = True


class SettingsError(Exception):
    """A setting that can't be used, in words that say which one and why."""


def web_address(name: str, value: str) -> str:
    """Tidy an address the way people paste them: no scheme, a trailing slash, a page from the address bar."""
    value = value.strip()
    if not value:
        return ""
    if "://" not in value:
        value = f"http://{value}"
    if re.search(r"//.*[/?#\s].*@", value):  # the address would end there, and the rest of the password show up in the log
        raise SettingsError(f"{name} has a password in it. There, write %2F for /, %3F for ?, %23 for # and %20 for a space")
    try:
        parts = urlsplit(value)
        parts.port  # raises ValueError if it isn't a number
    except ValueError:
        parts = None
    if parts is None or parts.scheme not in ("http", "https") or not parts.hostname or " " in value:
        raise SettingsError(f"{name} should be an address such as http://192.168.1.10:7878, not {without_login(value)!r}")
    base = takewhile(lambda part: part.lower() not in PAGES, parts.path.split("/"))  # "/radarr" stays, "/settings" goes
    return f"{parts.scheme}://{parts.netloc}{'/'.join(base).rstrip('/')}"


def without_login(address: str) -> str:
    """An address can hold a user name and password, for a proxy. Those aren't for everyone on the page."""
    return re.sub(r"//[^/]*@", "//", address)


def number(env: Mapping[str, str], name: str, default: float | None) -> float | None:
    value = env.get(name, "").strip()
    try:
        return float(value) if value else default
    except ValueError:
        raise SettingsError(f"{name} should be a number, not {value!r}") from None


def load(env: Mapping[str, str] = os.environ) -> Settings:
    def text(name: str) -> str:
        return env.get(name, "").strip()

    password = text("DASHBOARD_PASSWORD")
    if len(password) < PASSWORD_LENGTH:
        raise SettingsError(
            f"set DASHBOARD_PASSWORD to at least {PASSWORD_LENGTH} characters. "
            f"Here is a strong one you could use: {secrets.token_urlsafe(12)}"
        )
    services = {}
    for service in SERVICES:
        prefix = service.upper()
        url = web_address(f"{prefix}_URL", text(f"{prefix}_URL"))
        if not url:
            continue
        services[service] = ServiceSettings(
            url=url,
            link=web_address(f"{prefix}_LINK", text(f"{prefix}_LINK")) or without_login(url),
            key=text(f"{prefix}_TOKEN") or text(f"{prefix}_API_KEY"),
            username=text(f"{prefix}_USERNAME"),
            password=text(f"{prefix}_PASSWORD"),
        )
    return Settings(
        services=services,
        port=int(number(env, "DASHBOARD_PORT", Settings.port)),
        password=password,
        low_space_gb=number(env, "LOW_SPACE_GB", Settings.low_space_gb),
        verify_tls=text("VERIFY_TLS").lower() not in ("no", "false", "0", "off"),
    )
