"""qBittorrent: what is downloading, how fast, and what is stuck."""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from ..client import Client, ServiceError
from ..config import RELOAD, ServiceSettings

# Only what the dashboard needs is remembered. The rest includes private tracker addresses.
KEPT = (
    "added_on", "amount_left", "availability", "category", "dlspeed", "last_activity", "name",
    "num_complete", "num_seeds", "priority", "progress", "size", "state",
)  # fmt: skip

STATES = {
    "downloading": "downloading",
    "forcedDL": "downloading",
    "stalledDL": "downloading",  # comes and goes on any slow download, so it means nothing by itself
    "metaDL": "starting",
    "forcedMetaDL": "starting",
    "queuedDL": "queued",
    "stoppedDL": "paused",
    "pausedDL": "paused",  # before version 5
    "checkingDL": "checking",
    "checkingResumeData": "checking",
    "moving": "moving",
    "error": "error",
    "missingFiles": "missing",
}
SHARING = {"uploading", "stalledUP", "forcedUP", "queuedUP", "checkingUP"}

GAP = 600  # with no news for this long, either qBittorrent or this computer was off

WHY = "/api/v2/log/main?normal=false&info=false&warning=true&critical=true"


@dataclass(frozen=True)
class Torrent:
    """A download that isn't finished, or that has gone wrong."""

    hash: str
    name: str
    state: str  # one of the values of STATES
    percent: float
    left: int  # bytes
    speed: float  # bytes a second, averaged over the last half minute or so
    seeds: int
    complete: bool  # can everything that's missing be had from somebody?
    category: str
    added: datetime
    idle: timedelta  # for how long it has tried and got nothing
    place: int  # in qBittorrent's own order
    why: str | None = None  # for "error"


@dataclass(frozen=True)
class Facts:
    torrents: list[Torrent]
    speed: int
    sharing: int
    free: int | None  # bytes left where downloads are saved
    paused: bool  # everything, by the owner
    slow_mode: bool
    cut_off_since: datetime | None  # when it lost its internet connection


class QBittorrent(Client):
    id, name, every = "qbittorrent", "qBittorrent", 5

    def __init__(self, settings: ServiceSettings, *, verify: bool = True):
        # A Host header without the port gets past qBittorrent's check of it, which fails whenever
        # Docker publishes the web page on another port.
        headers = {"Host": re.sub(r":\d+$", "", urlsplit(settings.url).netloc.rpartition("@")[2])}
        if settings.key:
            headers["Authorization"] = f"Bearer {settings.key}"
        super().__init__(self.name, settings, headers=headers, verify=verify)
        self._settings = settings
        self._refused: ServiceError | None = None
        self._rid = 0
        self._torrents: dict[str, dict] = {}
        self._server: dict = {}
        self._speeds: dict[str, float] = {}
        self._idle: dict[str, tuple[int, float | None]] | None = None  # hash -> bytes left, seconds without getting any
        self._checked = self._running_since = time.monotonic()
        self._cut_off_since: datetime | None = None

    # ------------------------------------------------------------------ signing in

    def check(self, response) -> None:
        if response.status_code == 401 and response.text.strip() == "Unauthorized":
            host = urlsplit(self.base).hostname
            detail = f"In qBittorrent's Web UI options, add {host} to the server domains."
            raise ServiceError("doesn't accept that address", detail, certain=True)
        if response.status_code == 401:
            raise self.wrong_address("something else answered")
        if response.status_code == 403:  # only with an API key, since a password gets another chance first
            detail = "Copy the current one from qBittorrent's Web UI options to QBITTORRENT_API_KEY. It needs version 5.2."
            raise ServiceError("refused the API key", detail, certain=True)
        super().check(response)

    def _sign_in(self) -> None:
        if self._refused:
            raise self._refused
        if not self._settings.password:
            detail = "Add QBITTORRENT_USERNAME and QBITTORRENT_PASSWORD."
            raise ServiceError("needs a user name and password", detail, certain=True)
        self.session.cookies.clear()  # with a live cookie, any password would seem right
        answer = self.request(
            "POST",
            "/api/v2/auth/login",
            data={"username": self._settings.username, "password": self._settings.password},
        )
        if answer.status_code == 403:
            detail = "Too many wrong passwords came from it. The ban ends after an hour, or when qBittorrent restarts."
            raise ServiceError("has shut the dashboard out", detail, certain=True)
        if answer.status_code == 401 or answer.text.startswith("Fails"):
            # Five wrong tries get the address banned, along with any other app there. So never repeat one.
            detail = f"Check QBITTORRENT_USERNAME and QBITTORRENT_PASSWORD, then {RELOAD}."
            self._refused = ServiceError("refused the password", detail, certain=True)
            raise self._refused
        self.check(answer)
        # Keep the cookie but not its end date. That's an hour from now by qBittorrent's clock, which can be long
        # ago by ours.
        self.session.cookies.clear()
        for cookie in answer.raw.headers.getlist("Set-Cookie"):
            self.session.cookies.set(*cookie.partition(";")[0].partition("=")[::2])

    # ------------------------------------------------------------------ the news

    def fetch(self) -> Facts:
        answer = self._changes()
        if answer.status_code == 403 and not self._settings.key:
            self._sign_in()
            answer = self._changes()
        self.check(answer)
        self._merge(self.decode(answer))
        return self._facts()

    def _changes(self):
        """Only what changed since the last time, which is next to nothing even with thousands of torrents."""
        return self.request("GET", "/api/v2/sync/maindata", params={"rid": self._rid})

    def _merge(self, news: dict) -> None:
        if news.get("full_update"):
            self._torrents, self._server = {}, {}
        for hash, changes in (news.get("torrents") or {}).items():
            self._torrents.setdefault(hash, {}).update({name: changes[name] for name in KEPT if name in changes})
        for hash in news.get("torrents_removed") or []:
            self._torrents.pop(hash, None)
        self._server.update(news.get("server_state") or {})
        self._rid = news["rid"]

        # Speeds jump about, and the time left with them, so average them a little.
        passed = time.monotonic() - self._checked
        self._checked += passed
        weight = 1 - math.exp(-passed / 20)
        speeds = {hash: row["dlspeed"] for hash, row in self._torrents.items() if STATES.get(row["state"]) == "downloading"}
        self._speeds = {hash: self._speeds.get(hash, speed) * (1 - weight) + speed * weight for hash, speed in speeds.items()}

        if self._server.get("connection_status") != "disconnected":
            self._cut_off_since = None
        else:
            self._cut_off_since = self._cut_off_since or datetime.now(timezone.utc)

        self._count_idle(passed)

    def _count_idle(self, passed: float) -> None:
        """How long has each one tried and got nothing?

        At first, last_activity is a good guess. But it also counts what is sent to others, and not the days a
        download had to wait for its turn. So from then on keep the time, for as long as it really tries.
        And the computer may have been off for days, so give everything ten minutes to find its sources again.
        """
        waiting = self._server.get("session_state")  # all of them, because the owner paused everything
        before, self._idle = self._idle, {}
        if before is None or passed >= GAP:
            self._running_since = self._checked
        for hash, row in self._torrents.items():
            state = STATES.get(row["state"], "downloading")
            left, idle = (before or {}).get(hash, (row["amount_left"], None if before is None else 0))
            if left != row["amount_left"]:
                idle = 0
            elif waiting or state in ("queued", "paused"):
                idle = idle or 0
            elif state in ("downloading", "starting") and not self._cut_off_since:
                if idle is None and self._checked - self._running_since >= GAP:
                    idle = max(0, time.time() - max(row["added_on"], row["last_activity"]))
                elif idle is not None and passed < GAP:
                    idle += passed
            self._idle[hash] = row["amount_left"], idle

    def _facts(self) -> Facts:
        shown = {
            hash: row
            for hash, row in self._torrents.items()
            if row["state"] in ("error", "missingFiles") or (row["progress"] < 1 and row["state"] not in SHARING)
        }
        return Facts(
            torrents=[self._torrent(hash, row) for hash, row in shown.items()],
            speed=self._server.get("dl_info_speed", 0),
            sharing=sum(row["state"] in SHARING for row in self._torrents.values()),
            free=self._server.get("free_space_on_disk"),
            paused=self._server.get("session_state", False),
            slow_mode=self._server.get("use_alt_speed_limits", False),
            cut_off_since=self._cut_off_since,
        )

    def _torrent(self, hash: str, row: dict) -> Torrent:
        state = STATES.get(row["state"], "downloading")
        return Torrent(
            hash=hash,
            name=row["name"],
            state=state,
            percent=100 * row["progress"],
            left=row["amount_left"],
            speed=self._speeds.get(hash, 0),
            seeds=row["num_seeds"],
            complete=row["num_seeds"] > 0 or row["num_complete"] > 0 or row["availability"] >= 1,
            category=row["category"],
            added=datetime.fromtimestamp(row["added_on"], timezone.utc),
            idle=timedelta(seconds=self._idle[hash][1] or 0),
            place=row["priority"],
            why=self._why(row["name"]) if state == "error" else None,
        )

    def _why(self, name: str) -> str | None:
        """What went wrong is only in the log."""
        for line in reversed(self.maybe(WHY, keep=60) or []):
            if f'Torrent: "{name}"' in line["message"]:
                found = re.search(r'Reason: "(?:.*error: )?(.*)"', line["message"])
                return found[1] if found else None
        return None
