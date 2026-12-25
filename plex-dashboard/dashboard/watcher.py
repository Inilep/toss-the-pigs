"""Keeps the latest news from every service, so that opening the page never waits on a slow one.

Each service is asked on its own thread: often while someone has the page open, and only
every few minutes when nobody does.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .client import ServiceError

log = logging.getLogger(__name__)

AWAY_AFTER = 60  # seconds without a page refresh before we assume nobody is looking
AWAY_EVERY = 300  # seconds between checks while nobody is looking, or while a password is refused
RECHECK = 3  # seconds before a second try when a healthy service misses a beat
# The same when it took too long, and between further tries. Plex needs this much: a token it doesn't know
# makes it wait 45 seconds for plex.tv if that is down, and two such requests at once stop all of Plex.
BUSY = 45
MOST = 600  # longest rest after a slow answer
PATIENCE = 2.5  # longest a returning viewer waits for fresh news


@dataclass(frozen=True)
class Report:
    """What is known about one service right now."""

    data: Any = None  # what the service said, or None if it isn't usable
    error: ServiceError | None = None
    since: datetime | None = None  # when the trouble began, if the dashboard saw it begin

    @property
    def waiting(self) -> bool:
        return self.data is None and self.error is None


class Watched:
    def __init__(self, service, news: threading.Condition):
        self.service = service
        self.report = Report()
        self.checks = 0
        self.wake = threading.Event()
        self._news = news
        self._worked = False  # has it ever answered?
        self._missed_since: datetime | None = None

    def check(self) -> float:
        """Ask the service once. Returns how many seconds to wait before asking again."""
        began, clock = datetime.now(timezone.utc), time.monotonic()
        try:
            report = Report(data=self.service.fetch())
            wait = max(self.service.every, min(self.service.rest * (time.monotonic() - clock), MOST))
            self._worked = True
            self._missed_since = None
        except ServiceError as error:
            report, wait = self._missed(error, began)
        except Exception:
            log.exception("Could not make sense of the answer from %s", self.service.name)
            error = ServiceError(
                "sent an answer the dashboard didn't understand",
                "The dashboard's log has the details. It may need an update for this version.",
            )
            report, wait = self._missed(error, began)
        with self._news:
            self.report = report
            self.checks += 1
            self._news.notify_all()
        return wait

    def _missed(self, error: ServiceError, began: datetime) -> tuple[Report, float]:
        """One missed answer is often just a restart: keep the last good news and look again shortly
        before raising the alarm."""
        first_miss = self._missed_since is None
        self._missed_since = self._missed_since or began
        if first_miss and self.report.data is not None and not error.certain:
            return self.report, BUSY if error.busy else RECHECK
        report = Report(error=error, since=self._missed_since if self._worked else None)
        return report, AWAY_EVERY if error.certain else max(self.service.every, BUSY if error.busy else 0)


class Watcher:
    def __init__(self, services: list):
        self._news = threading.Condition()
        self._watched = [Watched(service, self._news) for service in services]
        self._last_look = float("-inf")

    def start(self) -> None:
        for watched in self._watched:
            threading.Thread(target=self._run, args=(watched,), name=watched.service.id, daemon=True).start()

    def _run(self, watched: Watched) -> None:
        while True:
            wait = watched.check()
            looking = time.monotonic() - self._last_look < AWAY_AFTER
            watched.wake.wait(wait if looking or wait == RECHECK else max(wait, AWAY_EVERY))
            watched.wake.clear()

    def look(self) -> dict[str, Report]:
        """The latest reports, for someone looking at the page now."""
        now = time.monotonic()
        returning = now - self._last_look > AWAY_AFTER
        self._last_look = now
        with self._news:
            if returning:
                seen = {watched: watched.checks for watched in self._watched}
                for watched in self._watched:
                    watched.wake.set()
                self._news.wait_for(lambda: all(w.checks > seen[w] for w in self._watched), PATIENCE)
            return {watched.service.id: watched.report for watched in self._watched}
