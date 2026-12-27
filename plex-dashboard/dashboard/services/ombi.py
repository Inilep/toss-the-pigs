"""Ombi: who asked for what, and what people say is broken."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from urllib.parse import quote

from ..client import Client, ServiceError
from ..config import ServiceSettings
from .common import moment

PAGE = 200  # requests asked for at once
POSTERS = "https://image.tmdb.org/t/p/w300"  # where Ombi's own pages get them


@dataclass(frozen=True)
class Request:
    id: str
    kind: str  # "movie", "tv" or "album"
    title: str
    year: int | None
    who: str | None
    asked: datetime | None
    poster: str | None
    page: str  # where to find it in Ombi
    in_4k: bool = False
    tmdb: int | None = None
    tvdb: int | None = None
    seasons: dict[int, dict[int, bool]] = field(default_factory=dict)  # season -> episode -> already there?
    artist: str | None = None
    approved_since: datetime | None = None  # None if it was approved before the dashboard started


@dataclass(frozen=True)
class Issue:
    id: str
    title: str  # the movie or show
    words: str  # what the person wrote
    who: str | None
    reported: datetime | None
    page: str


@dataclass(frozen=True)
class Unsent:
    """An approved request that Ombi couldn't pass on to Radarr or Sonarr."""

    request: str  # the id of the request
    title: str
    kind: str
    why: str | None


@dataclass(frozen=True)
class Facts:
    new: list[Request]
    new_total: int
    approved: list[Request]
    approved_total: int
    issues: list[Issue]
    issues_in_progress: int
    unsent: list[Unsent]


def state(row: dict, version: str = "") -> str:
    """Ombi's own order: available wins, then denied, then approved."""
    if row.get(f"available{version}"):
        return "available"
    if row.get(f"denied{version}"):
        return "denied"
    return "approved" if row.get(f"approved{version}") else "new"


def name(person: dict | None, alias: str | None = None) -> str | None:
    """What to call someone. Ombi sends their email address and tokens along too; those stop here."""
    person = person or {}
    if alias and alias.strip():
        return alias.strip()
    if person.get("isSystemUser"):
        return "An app"
    for given in (person.get("alias"), person.get("userName")):
        if given and given.strip():
            return given.strip().partition("@")[0] or None
    return None


def year(text: str | None) -> int | None:
    then = moment(text)
    return then.year if then else None


def poster(path: str | None) -> str | None:
    return f"{POSTERS}{quote(path)}" if path and path.startswith("/") else None


class Ombi(Client):
    id, name, every = "ombi", "Ombi", 60
    timeout = (4, 25)  # it takes its time over a long list of shows
    # While Ombi reads us a list, it can't save anything, and a request someone makes at that moment is
    # lost. So ask for one thing at a time, and stay away for at least 99% of the time.
    rest = 100

    def __init__(self, settings: ServiceSettings, *, verify: bool = True):
        super().__init__(self.name, settings, headers={"ApiKey": settings.key}, verify=verify)
        self._key = settings.key
        self._approved_since: dict[str, datetime | None] | None = None
        self._ask_unsent_after = 0.0

    def check(self, response) -> None:
        if response.status_code == 401 and not self._key:
            raise ServiceError("needs an API key", "Add OMBI_API_KEY. It's on Ombi's settings page.", certain=True)
        if response.status_code == 401 and response.text.strip() != "Invalid API Key":
            raise self.wrong_address("something other than Ombi answered")
        if response.status_code == 401:
            detail = "Check OMBI_API_KEY against the one on Ombi's settings page."
            raise ServiceError("refused the API key", detail, certain=True)
        super().check(response)

    def fetch(self) -> Facts:
        new, new_total = self._requests("pending", "new")
        approved, approved_total = self._requests("processing", "approved")
        issues = self.json(f"/api/v1/Issues/{PAGE}/0/0")
        in_progress = self.json(f"/api/v1/Issues/{PAGE}/0/1")
        return Facts(
            new=new,
            new_total=new_total,
            approved=self._remember(approved),
            approved_total=approved_total,
            issues=[self._issue(row) for row in issues],
            issues_in_progress=len(in_progress),
            unsent=self._unsent(),
        )

    def _requests(self, listed_as: str, wanted: str) -> tuple[list[Request], int]:
        movies, movie_total = self._page("movie", listed_as)
        series, series_total = self._series(listed_as, wanted)
        albums, album_total = self._page("album", listed_as)
        found = [*(self._movie(row, wanted) for row in movies), *series, *(self._album(row) for row in albums)]
        found.sort(key=lambda request: request.asked or datetime.max.replace(tzinfo=timezone.utc), reverse=True)
        return found, max(movie_total + series_total + album_total, len(found))

    def _page(self, kind: str, listed_as: str, order: str = "desc") -> tuple[list[dict], int]:
        page = self.json(f"/api/v2/Requests/{kind}/{listed_as}/{PAGE}/0/requestedDate/{order}")
        return page["collection"], page["total"]

    def _movie(self, row: dict, wanted: str) -> Request:
        # A movie can be asked for in normal quality, in 4K or in both, and each is approved separately.
        normal = row.get("requestCombination") != 1 and state(row) == wanted
        in_4k = bool(row.get("has4KRequest")) and state(row, "4K") == wanted and not normal
        only_4k = row.get("requestCombination") == 1
        return Request(
            id=f"movie-{row['id']}",
            kind="movie",
            title=row["title"],
            year=year(row.get("releaseDate")),
            # When both were asked for, Ombi doesn't say who wanted the 4K one.
            who=name(row.get("requestedUser"), row.get("requestedByAlias")) if only_4k or not in_4k else None,
            asked=moment(row.get("requestedDate4k") if in_4k else row.get("requestedDate")),
            poster=poster(row.get("posterPath")),
            page=f"/details/movie/{row['theMovieDbId']}",
            in_4k=in_4k,
            tmdb=row["theMovieDbId"] or None,
        )

    def _series(self, listed_as: str, wanted: str) -> tuple[list[Request], int]:
        """Ombi lists one request per show title and hides the others inside it, or leaves them out."""
        found: dict[int, Request] = {}
        for order in ("desc", "asc"):
            rows, total = self._page("tv", listed_as, order)
            for row in rows:
                show = row.get("parentRequest") or {}
                for request in (row, *(show.get("childRequests") or [])):
                    if request is row or state(request) == wanted:
                        found.setdefault(request["id"], self._show(request, show))
            if len(found) >= total:
                break
        return list(found.values()), max(total, len(found))

    def _show(self, row: dict, show: dict) -> Request:
        tmdb = show.get("externalProviderId") or None
        return Request(
            id=f"tv-{row['id']}",
            kind="tv",
            title=show.get("title") or row["title"],
            year=year(show.get("releaseDate")),
            who=name(row.get("requestedUser"), row.get("requestedByAlias")),
            asked=moment(row.get("requestedDate")),
            poster=poster(show.get("posterPath")),
            page=f"/details/tv/{tmdb}" if tmdb else "/requests-list",
            tmdb=tmdb,
            tvdb=show.get("tvDbId") or None,
            seasons={
                season["seasonNumber"]: {episode["episodeNumber"]: episode["available"] for episode in season["episodes"]}
                for season in row.get("seasonRequests") or []
            },
        )

    def _album(self, row: dict) -> Request:
        return Request(
            id=f"album-{row['id']}",
            kind="album",
            title=row["title"],
            year=year(row.get("releaseDate")),
            who=name(row.get("requestedUser"), row.get("requestedByAlias")),
            asked=None,  # Ombi's clock is wrong for albums, by as much as the time zone
            poster=None,  # covers live on sites the page isn't allowed to load from
            page="/requests-list",
            artist=row.get("artistName") or None,
        )

    def _issue(self, row: dict) -> Issue:
        category = (row.get("issueCategory") or {}).get("value")
        words = (row.get("subject"), row.get("description"), category)
        return Issue(
            id=str(row["id"]),
            title=row["title"],
            words=next((text.strip() for text in words if text and text.strip()), "No details given"),
            who=name(row.get("userReported")),
            reported=moment(row.get("createdDate")),
            page=f"/issues/{quote(str(row['providerId']), safe='')}" if row.get("providerId") else "/issues",
        )

    def _unsent(self) -> list[Unsent]:
        """Once a queued request has been deleted, Ombi can only answer this with an error, and logs a
        page of text each time. So after an error, leave it alone for an hour."""
        if time.monotonic() < self._ask_unsent_after:
            return []
        try:
            rows = self.json("/api/v1/RequestRetry")
        except ServiceError:
            self._ask_unsent_after = time.monotonic() + 3600
            return []
        return [self._failure(row, {0: "tv", 1: "movie"}.get(row["type"], "album")) for row in rows]

    def _failure(self, row: dict, kind: str) -> Unsent:
        # Ombi keeps the raw error. If it isn't about the connection, it's gibberish: a wrong key, for
        # instance, gives "Value cannot be null. (Parameter 'source')".
        error = row.get("error") or ""
        plain = re.search(r"refused|timed? ?out|unreachable|resolve|not known|no such host|ssl|certificate", error, re.I)
        return Unsent(f"{kind}-{row['requestId']}", row["title"], kind, error if plain else None)

    def _remember(self, approved: list[Request]) -> list[Request]:
        """Note when each one was first seen approved, since Radarr and Sonarr take a moment to hear of it."""
        first = None if self._approved_since is None else datetime.now(timezone.utc)
        before = self._approved_since or {}
        self._approved_since = {request.id: before.get(request.id, first) for request in approved}
        return [replace(request, approved_since=self._approved_since[request.id]) for request in approved]
