"""Plex: who is watching what."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from ..client import Client, ServiceError
from ..config import ServiceSettings

TOO_SLOW = 15  # seconds of falling behind before it counts: conversions start slowly


@dataclass(frozen=True)
class Stream:
    id: str
    kind: str  # "movie", "episode", "track" or another of Plex's words
    title: str  # the movie, show or song
    detail: str | None  # the episode's title, or the artist
    year: int | None
    season: int | None
    episode: int | None
    who: str | None
    device: str | None
    state: str  # "playing", "paused" or "buffering"
    percent: float | None  # None if nobody knows how long it is
    left: float | None  # seconds
    live: bool  # live TV
    way: str | None  # "video" or "sound" if Plex converts that for this device, "direct" if nothing, None if it doesn't say
    quality: str | None  # what the video is converted to, such as "720p"
    trouble: str | None  # "failed" if converting crashed, "slow" if it can't keep up
    remote: bool
    poster: str | None  # a name to give to poster()
    page: str  # where to find it in Plex's web app


@dataclass(frozen=True)
class Facts:
    server: str | None  # what the owner called it
    streams: list[Stream]
    outdated: bool


def quality(resolution: str | None) -> str | None:
    """Plex writes 1080, 720p, 4k and sd."""
    if not resolution:
        return None
    digits = resolution.lower().removesuffix("p")
    return f"{digits}p" if digits.isdigit() else resolution.upper()


class Plex(Client):
    id, name, every = "plex", "Plex", 5
    hung_up = (
        "It hung up without answering. In Plex, open Settings > Network, show the advanced settings "
        'and set "Secure connections" to "Preferred".'
    )

    def __init__(self, settings: ServiceSettings, *, verify: bool = True):
        super().__init__(self.name, settings, headers={"X-Plex-Token": settings.key}, verify=verify)
        self._key = settings.key
        self._posters: dict[str, str] = {}
        self._behind: dict[str, float] = {}  # stream -> since when it is converted too slowly

    def check(self, response) -> None:
        if response.status_code == 401 and not self._key:
            raise ServiceError("needs a token", "Add PLEX_TOKEN. The README says where to find it.", certain=True)
        if response.status_code == 401:
            detail = "Copy a new one to PLEX_TOKEN. The README says where to find it."
            raise ServiceError("refused the token", detail, certain=True)
        if response.status_code == 403:
            detail = "PLEX_TOKEN belongs to somebody else. It has to be the token of the server's owner."
            raise ServiceError("only shows this to its owner", detail, certain=True)
        if response.status_code == 503 and "json" in response.headers.get("Content-Type", ""):
            news = (self.decode(response).get("Response") or {}).get("status")
            raise ServiceError("is still starting up", news or "It should be ready in a few minutes.")
        super().check(response)

    def fetch(self) -> Facts:
        sessions = self.json("/status/sessions")["MediaContainer"].get("Metadata") or []
        about = (self.maybe("/", keep=3600) or {}).get("MediaContainer") or {}
        updates = (self.maybe("/updater/status", keep=3600) or {}).get("MediaContainer") or {}
        posters: dict[str, str] = {}
        streams = [self._stream(row, about.get("machineIdentifier"), posters) for row in sessions]
        streams.sort(key=lambda stream: (len(stream.id), stream.id))  # Plex sends them in any order
        self._posters = posters
        self._behind = {id: since for id, since in self._behind.items() if any(id == stream.id for stream in streams)}
        return Facts(
            server=about.get("friendlyName") or None,
            streams=streams,
            outdated=bool(updates.get("Release")),
        )

    def _stream(self, row: dict, server: str | None, posters: dict[str, str]) -> Stream:
        kind = row.get("type") or "video"
        player = row.get("Player") or {}
        session = row.get("Session") or {}
        convert = row.get("TranscodeSession") or {}
        media = row.get("Media") or [{}]
        media = next((version for version in media if version.get("selected")), media[0])
        live = media.get("origin") == "livetv"
        length, at = None if live else row.get("duration"), row.get("viewOffset") or 0
        show = row.get("grandparentTitle") if kind == "episode" else None
        artist = (row.get("originalTitle") or row.get("grandparentTitle")) if kind == "track" else None
        id = str(row.get("sessionKey") or session.get("id") or player.get("machineIdentifier"))
        return Stream(
            id=id,
            kind=kind,
            title=show or row.get("title") or "Something",
            detail=row.get("title") if show else artist,
            year=row.get("year"),
            season=row.get("parentIndex") if kind == "episode" else None,
            episode=row.get("index") if kind == "episode" else None,
            who=(row.get("User") or {}).get("title") or None,
            device=player.get("title") or player.get("device") or player.get("product") or None,
            state=player.get("state") or "playing",
            percent=min(100, 100 * at / length) if length else None,
            left=max(0, length - at) / 1000 if length else None,
            live=live,
            way=self._way(session, convert),
            quality=quality(media.get("videoResolution")),
            trouble=self._trouble(id, convert),
            remote=player.get("local") is False or session.get("location") == "wan",
            poster=self._remember_poster(row, posters),
            page=f"#!/server/{server}/details?key={quote(row['key'], safe='')}" if server and row.get("key") else "",
        )

    def _way(self, session: dict, convert: dict) -> str | None:
        if convert.get("videoDecision") == "transcode":
            return "video"
        if convert.get("audioDecision") == "transcode":
            return "sound"
        return "direct" if session or convert else None  # both are gone after some crashes, or once the player has left

    def _trouble(self, id: str, convert: dict) -> str | None:
        """Plex goes on saying "playing" when converting crashes or falls behind."""
        if convert.get("error"):
            return "failed"
        ahead = convert.get("throttled") or convert.get("complete")  # and resting, so its speed means nothing
        if ahead or not 0 < (convert.get("speed") or 0) < 1:
            self._behind.pop(id, None)
            return None
        since = self._behind.setdefault(id, time.monotonic())
        return "slow" if time.monotonic() - since >= TOO_SLOW else None

    # ------------------------------------------------------------------ posters

    def _remember_poster(self, row: dict, posters: dict[str, str]) -> str | None:
        """Only pictures of what is playing now can be asked for, and only by a name that gives nothing away."""
        path = row.get("grandparentThumb") or row.get("parentThumb") or row.get("thumb")
        if not path:
            return None
        name = hashlib.sha256(path.encode()).hexdigest()[:20]
        posters[name] = path
        return name

    def poster(self, name: str) -> tuple[str, bytes] | None:
        path = self._posters.get(name)
        if not path:
            return None
        size = urlencode({"width": 160, "height": 240, "minSize": 1, "upscale": 1, "url": path})
        try:
            picture = self.request("GET", f"/photo/:/transcode?{size}", timeout=(2, 6))
        except ServiceError:
            return None
        kind = picture.headers.get("Content-Type", "")
        return (kind, picture.content) if picture.ok and kind.startswith("image/") else None
