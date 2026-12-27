"""What the page says: joins the facts from all services and puts them into words.

The connectors only report facts, and the page only draws. Every heading, note and problem is written here.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import words
from .config import RELOAD, Settings
from .services import SERVICES, arr, ombi, plex, qbittorrent
from .watcher import Report

NAMES = {service.id: service.name for service in SERVICES}
WAITING = Report()

QUIET_SPELL = timedelta(minutes=10)  # a download without news for this long is called stuck
STUCK = timedelta(hours=24)  # and after this long, it's something to check
CUT_OFF = timedelta(seconds=45)  # qBittorrent says it's offline for a moment at every start
INDEXERS_FAILING = {"error": timedelta(minutes=15), "warning": timedelta(hours=1)}  # they come and go
HEARD_OF = timedelta(minutes=5)  # how long an approved request may take to turn up in Radarr or Sonarr

LEVELS = ("error", "warning")  # worst first
OWN = "App data"  # the disk with the programs' own files


@dataclass(frozen=True)
class Problem:
    id: str
    level: str
    services: tuple[str, ...]  # whose problem it is; the first one gets the link
    title: str
    detail: str
    when: str | None = None
    page: str = ""


def snapshot(settings: Settings, reports: dict[str, Report], now: datetime) -> dict:
    return Snapshot(settings, reports, now).everything()


class Snapshot:
    def __init__(self, settings: Settings, reports: dict[str, Report], now: datetime):
        self.settings = settings
        self.reports = reports
        self.now = now
        facts = {id: report.data for id, report in reports.items()}
        self.plex: plex.Facts | None = facts.get("plex")
        self.qbittorrent: qbittorrent.Facts | None = facts.get("qbittorrent")
        self.ombi: ombi.Facts | None = facts.get("ombi")
        self.arrs: dict[str, arr.Facts] = {id: facts[id] for id in ("radarr", "sonarr") if facts.get(id)}
        self.jackett = facts.get("jackett")

        self.torrents = {torrent.hash: torrent for torrent in self.qbittorrent.torrents} if self.qbittorrent else {}
        self.downloads = {  # what Radarr and Sonarr know about each torrent, and whose link to use
            item.hash: (id, item) for id, facts in self.arrs.items() for item in facts.items if item.hash
        }
        self.wanted_by = self._wanted_by()

    def everything(self) -> dict:
        if not self.settings.services:
            level, verdict = "setup", "Nothing connected yet"
            hint = f"Copy .env.example to .env, add the address and key of at least one service, then {RELOAD}."
            problems = []
        else:
            hint = f"After changing a setting, {RELOAD}." if self.misconfigured() else None
            problems = sorted(self.problems(), key=lambda problem: LEVELS.index(problem.level))
            level, verdict = self.verdict(problems)
        return {
            "server": (self.plex and self.plex.server) or "Plex dashboard",
            "now": self.now.isoformat(),
            "level": level,
            "verdict": verdict,
            "hint": hint,
            "services": [self.service(id, problems) for id in NAMES],
            "problems": [self.draw(problem) for problem in problems],
            "watching": self.section("plex", "who's watching", self.watching),
            "downloads": self.section("qbittorrent", "downloads", self.downloading),
            "requests": self.section("ombi", "requests", self.requests),
            "space": self.space(),
            "updates": self.updates(),
        }

    # ------------------------------------------------------------------ the verdict

    def verdict(self, problems: list[Problem]) -> tuple[str, str]:
        if any(problem.level == "error" for problem in problems):
            return "error", words.plural(len(problems), "problem")
        if problems:
            return "warning", words.plural(len(problems), "thing to check", "things to check")
        if any(report.waiting for report in self.reports.values()):
            return "waiting", "Checking"
        return "ok", "All good"

    def misconfigured(self) -> bool:
        """Has a service refused its key, or not worked even once since the dashboard started?"""
        return any(report.error and (report.error.certain or report.since is None) for report in self.reports.values())

    def service(self, id: str, problems: list[Problem]) -> dict:
        mine = [problem for problem in problems if id in problem.services]
        report = self.reports.get(id)
        if id not in self.settings.services:
            state, note = "off", "not set up"
        elif report is None or report.waiting:
            state, note = "waiting", "checking"
        elif report.error:
            state, note = "down", report.error.title
        elif any(problem.level == "error" for problem in mine):
            state, note = "error", words.plural(len(mine), "problem")
        elif mine:
            state, note = "warning", words.plural(len(mine), "thing to check", "things to check")
        else:
            state, note = "ok", "running"
        return {"id": id, "name": NAMES[id], "url": self.link(id), "state": state, "note": note}

    def link(self, id: str, page: str = "") -> str | None:
        service = self.settings.services.get(id)
        if not service:
            return None
        if id == "plex" and "app.plex.tv" not in service.link:  # Plex's own site needs nothing more
            page = f"/web/index.html{page}"
        return service.link + page

    def section(self, id: str, subject: str, draw: Callable[[], dict]) -> dict | None:
        """A part of the page that depends on one service."""
        if id not in self.settings.services:
            return None
        report = self.reports.get(id, WAITING)
        if report.data is not None:
            return draw()
        if report.waiting:
            return {"heading": f"Checking {subject}", "items": []}
        return {
            "heading": f"Can't see {subject}",
            "items": [],
            "foot": f"{NAMES[id]} {report.error.title}.",
        }

    def updates(self) -> str | None:
        behind = [NAMES[id] for id, report in self.reports.items() if getattr(report.data, "outdated", False)]
        if not behind:
            return None
        return f"{'Update' if len(behind) == 1 else 'Updates'} ready for {words.joined(behind)}"

    # ------------------------------------------------------------------ problems

    def draw(self, problem: Problem) -> dict:
        first = problem.services[0] if problem.services else None
        return {
            "id": problem.id,
            "level": problem.level,
            "title": problem.title,
            "detail": sentence(problem.detail),
            "when": problem.when,
            "link": {"text": f"Open {NAMES[first]}", "url": self.link(first, problem.page)} if first else None,
        }

    def problems(self) -> Iterable[Problem]:
        yield from self.unusable()
        yield from self.full_disks()
        yield from self.complaints()
        yield from self.struggling_streams()
        yield from self.broken_indexers()
        yield from self.stuck_imports()
        yield from self.bad_torrents()
        yield from self.unsent_requests()
        yield from self.reported()

    def unusable(self) -> Iterable[Problem]:
        for id, report in self.reports.items():
            if report.error:
                title = f"{NAMES[id]} {report.error.title}"
                yield Problem(f"{id}-down", "error", (id,), title, report.error.detail, self.lasted(report.since))

    def lasted(self, since: datetime | None) -> str | None:
        return f"For {words.lasting((self.now - since).total_seconds())}." if since else None

    def complaints(self) -> Iterable[Problem]:
        """What Radarr and Sonarr say is wrong. They often say the same thing, so say it once."""
        kinds: dict[str, dict[str, arr.Trouble]] = {}
        for id, facts in self.arrs.items():
            for trouble in facts.troubles:
                if not self.explained(trouble):
                    kinds.setdefault(trouble.kind, {})[id] = trouble
        for kind, by in kinds.items():
            level = min((trouble.level for trouble in by.values()), key=LEVELS.index)
            trouble = next(trouble for trouble in by.values() if trouble.level == level)
            names = words.joined([NAMES[id] for id in by])
            client = "qBittorrent" if "qbittorrent" in trouble.message.lower() else "the download client"
            title = {
                ("client", "error"): f"{names} can't reach {client}",
                ("client", "warning"): f"{names} can't use a download client",
                ("indexers", "error"): f"{names} can't search for new releases",
                ("indexers", "warning"): f"{names} can't use every indexer",
                ("folder", level): f"{names} can't find a library folder",
                ("mount", level): f"{names} can't write to a library folder",
                ("paths", level): f"{names} can't see where downloads are saved",
                ("imports", level): f"{names} won't import finished downloads",
                ("clock", level): f"{names} can't rely on the server's clock",
            }.get((kind, level), f"{names} {'has a problem' if len(by) == 1 else 'have a problem'}")
            detail = trouble.message
            if kind == "folder":  # movies and shows are mostly in different ones
                each = dict.fromkeys(sentence(trouble.message) for trouble in by.values())
                detail = (
                    f"{' '.join(each)} Check that the disk or network share is connected. If it is, restart {names}. "
                    f"If you emptied or deleted the folder yourself, delete its titles in {names} too"
                )
            yield Problem(f"arr-{kind}", level, tuple(by), title, detail, page="/system/status")

    def explained(self, trouble: arr.Trouble) -> bool:
        """Is this only the echo of another problem, or a hiccup so far?"""
        if trouble.kind == "client":
            return self.unreachable("qbittorrent")
        if trouble.kind == "indexers":
            fresh = self.now - trouble.since < INDEXERS_FAILING[trouble.level]
            known = trouble.level == "warning" and self.jackett and self.jackett.broken
            return bool(fresh or known or self.unreachable("jackett"))
        return False

    def unreachable(self, id: str) -> bool:
        error = self.reports.get(id, WAITING).error
        return error is not None and not error.certain

    def broken_indexers(self) -> Iterable[Problem]:
        broken = self.jackett.broken if self.jackett else []
        if not broken:
            return
        total = self.jackett.indexers
        reasons = [f"{indexer.name}: {indexer.why or 'No reason given'}" for indexer in broken]
        level = "warning"
        if len(broken) == 1:
            title, reasons = f"{broken[0].name} isn't working in Jackett", [broken[0].why or "Jackett doesn't say why"]
        elif len(broken) == total:
            title, level = f"None of Jackett's {total} indexers work", "error"
        else:
            title = f"{len(broken)} of Jackett's {total} indexers aren't working"
        yield Problem("indexers", level, ("jackett",), title, listed(reasons), page="/UI/Dashboard")

    def stuck_imports(self) -> Iterable[Problem]:
        for id, facts in self.arrs.items():
            stuck = [item for item in facts.items if item.state == "stuck"]
            if len(stuck) > 3:
                title = f"{NAMES[id]} can't import {len(stuck)} downloads"
                detail = listed([self.name(item) for item in stuck], ", ")
                yield Problem(f"{id}-stuck", "warning", (id,), title, detail, page="/activity/queue")
                continue
            for item in stuck:
                title = f"{NAMES[id]} can't import {self.name(item)}"
                detail = item.why or "Its queue has the details"
                yield Problem(f"stuck-{item.hash}", "warning", (id,), title, detail, page="/activity/queue")

    def bad_torrents(self) -> Iterable[Problem]:
        facts, mine = self.qbittorrent, ("qbittorrent",)
        if not facts:
            return
        if facts.cut_off_since and self.now - facts.cut_off_since > CUT_OFF:
            detail = "Nothing can download. If it goes through a VPN, check that first."
            title = "qBittorrent has no internet connection"
            yield Problem("cut-off", "error", mine, title, detail, self.lasted(facts.cut_off_since))
        for torrent in [torrent for torrent in facts.torrents if torrent.state == "error"][:3]:
            title = f"qBittorrent gave up on {self.torrent_name(torrent)}"
            yield Problem(f"failed-{torrent.hash}", "warning", mine, title, torrent.why or "Its log has the details")
        if missing := [torrent for torrent in facts.torrents if torrent.state == "missing"]:
            detail = "The files were moved or deleted, or a disk isn't connected."
            title = f"qBittorrent can't find {words.plural(len(missing), 'finished download')}"
            if len(missing) == 1:
                title = f"qBittorrent can't find the files of {self.torrent_name(missing[0])}"
            yield Problem("missing", "warning", mine, title, detail)
        if facts.paused or facts.cut_off_since:
            return
        if stuck := [torrent for torrent in facts.torrents if self.stuck(torrent) > STUCK]:
            stuck.sort(key=self.stuck, reverse=True)
            spells = [(self.torrent_name(torrent), self.spell(torrent)) for torrent in stuck]
            title = f"{len(stuck)} downloads are stuck"
            detail = listed([f"{name} for {spell}" for name, spell in spells], ", ")
            if len(stuck) == 1:
                title = f"{spells[0][0]} has been stuck for {spells[0][1]}"
                detail = "Nobody is sharing all of it" if not stuck[0].complete else "No data is arriving"
                detail += ". Another release may work better."
            yield Problem("stalled", "warning", mine, title, detail)

    def unsent_requests(self) -> Iterable[Problem]:
        """Approved requests that never arrived. Ombi keeps a list of them, but some get lost without a word."""
        if not self.ombi:
            return
        to = {"movie": "Radarr", "tv": "Sonarr", "album": "Lidarr"}
        titles, found = {}, {}
        approved = {request.id: request for request in self.ombi.approved}
        for row in self.ombi.unsent:
            # Ombi leaves them on its list, even after they got there another way.
            request = approved.get(row.request)
            if request is None and len(approved) >= self.ombi.approved_total:
                continue  # it's on Plex by now, or denied
            if request and self.library_status(request) not in (None, self.absent(request), "Not monitored"):
                continue
            title = f"Ombi couldn't send {row.title} to {to[row.kind]}"
            detail = f"{row.why or f'Check the {to[row.kind]} settings in Ombi'}. It tries again once a day"
            page = "/Settings/FailedRequests"
            titles[row.request] = row.title
            found[row.request] = Problem(f"unsent-{row.request}", "warning", ("ombi",), title, detail, page=page)
        for request in self.ombi.approved:
            if request.id in found or not request.approved_since or self.library_status(request) != self.absent(request):
                continue
            if self.taken_out(request):
                continue
            title = f"{request.title} never reached {to[request.kind]}"
            detail = f"It was approved {words.ago(request.approved_since, self.now)}"
            if request.kind == "movie":
                detail += ". The menu on its page in Ombi has Re-Process Request, which sends it again"
            titles[request.id] = request.title
            found[request.id] = Problem(f"unsent-{request.id}", "warning", ("ombi",), title, detail, page=request.page)
        if len(found) > 3:
            title = f"{len(found)} approved requests never reached Radarr or Sonarr"
            detail = listed(list(titles.values()), ", ")
            yield Problem("unsent", "warning", ("ombi",), title, detail, page="/Settings/FailedRequests")
        else:
            yield from found.values()

    def reported(self) -> Iterable[Problem]:
        for issue in self.ombi.issues if self.ombi else []:
            when = f"{words.ago(issue.reported, self.now).capitalize()}." if issue.reported else None
            title = f"{issue.who or 'Someone'} reported {issue.title}"
            yield Problem(f"issue-{issue.id}", "warning", ("ombi",), title, issue.words, when, issue.page)

    # ------------------------------------------------------------------ watching

    def struggling_streams(self) -> Iterable[Problem]:
        for stream in self.plex.streams if self.plex else []:
            if stream.trouble:
                device = stream.device or "their device"
                failed = stream.trouble == "failed"
                title = f"Plex {'failed to convert' if failed else 'is too slow converting'} {stream.title} for {device}"
                detail = "It may stop playing" if failed else "It may stutter. Picking a lower quality there helps"
                yield Problem(f"stream-{stream.id}", "warning", ("plex",), title, detail)

    def watching(self) -> dict:
        streams = self.plex.streams
        verb = "listening" if streams and all(stream.kind == "track" for stream in streams) else "watching"
        return {
            "heading": f"{len(streams)} {verb}" if streams else "Nobody watching",
            "items": [self.stream(stream) for stream in streams],
        }

    def stream(self, stream: plex.Stream) -> dict:
        note = [] if stream.state == "playing" else [stream.state.capitalize()]
        note += [f"{words.countdown(stream.left)} left"] if stream.left is not None else ["Live"] if stream.live else []
        way = {
            "video": f"Converting to {stream.quality}" if stream.quality else "Converting the video",
            "sound": "Converting the sound",
            "direct": "Direct play",
        }.get(stream.way)
        return {
            "id": stream.id,
            "title": stream.title,
            "label": self.stream_label(stream),
            "url": self.link("plex", stream.page),
            "who": stream.who or "Someone",
            "device": stream.device,
            "percent": stream.percent,
            "note": ", ".join(note) or "Playing",
            "how": (f"{way}, remote" if way else "Remote") if stream.remote else way,
            "poster": f"poster/{stream.poster}" if stream.poster else None,
        }

    def stream_label(self, stream: plex.Stream) -> str | None:
        if stream.kind == "episode" and stream.season is not None and stream.episode is not None:
            unnamed = not stream.detail or re.fullmatch(r"Episode \d+", stream.detail)
            place = words.episodes(stream.season, [stream.episode])
            return place if unnamed else f"{place} {stream.detail}"
        if stream.detail:
            return f"by {stream.detail}" if stream.kind == "track" else stream.detail
        return str(stream.year) if stream.year else None

    # ------------------------------------------------------------------ downloads

    def downloading(self) -> dict:
        facts = self.qbittorrent
        torrents = [torrent for torrent in facts.torrents if torrent.state != "missing" and torrent.percent < 100]
        torrents.sort(key=self.order)
        rate = f"{words.size(facts.speed)}/s" if facts.speed else None
        shown, more = first(torrents, 6)
        return {
            "heading": words.plural(len(torrents), "download") if torrents else "Nothing downloading",
            "aside": "Paused" if facts.paused else f"{rate}, slow mode" if rate and facts.slow_mode else rate,
            "items": [self.download(torrent) for torrent in shown],
            "more": {"text": f"and {more:,} more", "url": self.link("qbittorrent")} if more else None,
            "foot": f"Sharing {words.plural(facts.sharing, 'finished download')}" if facts.sharing else None,
        }

    def order(self, torrent: qbittorrent.Torrent) -> tuple:
        """What is getting somewhere comes first, and what is nearly done before that."""
        group = {"downloading": 1, "starting": 1, "checking": 1, "moving": 0, "queued": 2}.get(torrent.state, 3)
        if torrent.state == "downloading" and not self.stuck(torrent):
            group = 0
        return group, -torrent.percent, torrent.place, torrent.hash

    def stuck(self, torrent: qbittorrent.Torrent) -> timedelta:
        """How long it has been without news, or nothing if it is doing fine."""
        trying = torrent.state in ("downloading", "starting")
        return torrent.idle if trying and torrent.idle > QUIET_SPELL and torrent.speed < 1000 else timedelta(0)

    def spell(self, torrent: qbittorrent.Torrent) -> str:
        return words.lasting(self.stuck(torrent).total_seconds())

    def download(self, torrent: qbittorrent.Torrent) -> dict:
        id, item = self.downloads.get(torrent.hash, (None, None))
        known = item is not None and item.title is not None
        return {
            "id": torrent.hash,
            "title": item.title if known else torrent.name,
            "label": self.item_label(item) if known else None,
            "url": self.link(id, item.page) if known else self.link("qbittorrent"),
            "percent": torrent.percent,
            "figure": None if torrent.state == "starting" else f"{int(torrent.percent)}%",
            "moving": torrent.state == "downloading" and torrent.speed >= 1000 and not self.qbittorrent.paused,
            "note": self.progress(torrent),
            "who": words.joined(self.wanted_by.get(torrent.hash, [])) or None,
        }

    def progress(self, torrent: qbittorrent.Torrent) -> str:
        if self.qbittorrent.paused:
            return "Paused"
        if torrent.state == "downloading":
            if torrent.speed >= 1000:
                rate, left = f"{words.size(torrent.speed)}/s", torrent.left / torrent.speed
                return f"{words.countdown(left)} left at {rate}" if left < 60 * 86400 else f"Slowly, at {rate}"
            if not self.stuck(torrent):
                return "Waiting for data"
            return f"Stuck for {self.spell(torrent)}{'' if torrent.seeds else ', no seeds'}"
        if torrent.state == "starting":
            return f"No file details for {self.spell(torrent)}" if self.stuck(torrent) else "Getting file details"
        return {
            "queued": "Waiting its turn",
            "paused": "Paused",
            "checking": "Checking files",
            "moving": "Moving files",
            "error": "Stopped by an error",
        }[torrent.state]

    def torrent_name(self, torrent: qbittorrent.Torrent) -> str:
        _, item = self.downloads.get(torrent.hash, (None, None))
        return self.name(item) if item else torrent.name

    def name(self, item: arr.Item) -> str:
        """For use in a sentence: "Metropolis" or "Pioneer One S1 E5"."""
        if not item.title:
            return item.release
        return f"{item.title} {self.item_label(item)}" if item.seasons else item.title

    def item_label(self, item: arr.Item) -> str | None:
        if not item.seasons:
            return str(item.year) if item.year and not item.tvdb else None
        library = self.arrs["sonarr"].library or {}
        seasons = library[("tvdb", item.tvdb)].seasons if ("tvdb", item.tvdb) in library else {}
        sizes = {number: season.wanted for number, season in seasons.items()}
        return season_names({number: (episodes, sizes.get(number)) for number, episodes in item.seasons.items()})

    # ------------------------------------------------------------------ requests

    def requests(self) -> dict:
        facts = self.ombi
        new, more_new = first(facts.new, 8, facts.new_total)
        approved, more_approved = first(facts.approved, 6, facts.approved_total)
        busy = facts.issues_in_progress
        page = self.link("ombi", "/requests-list")
        return {
            "heading": words.plural(facts.new_total, "new request") if facts.new_total else "No new requests",
            "items": [self.request(request) for request in new],
            "more": {"text": f"and {more_new:,} more", "url": page} if more_new else None,
            "foot": f"{words.plural(busy, 'reported problem')} marked as in progress" if busy else None,
            "open": {
                "heading": f"{facts.approved_total:,} approved, not on Plex yet",
                "items": [{**self.request(request), "status": self.status(request)} for request in approved],
                "more": {"text": f"and {more_approved:,} more", "url": page} if more_approved else None,
            }
            if approved
            else None,
        }

    def request(self, request: ombi.Request) -> dict:
        label = [str(request.year)] if request.year else []
        if request.seasons:
            # Ombi doesn't say how long a season is, but someone who asks for episodes 1 to 8 wants all of it.
            whole = {
                number: len(episodes) if len(episodes) > 2 and min(episodes) == 1 and max(episodes) == len(episodes) else None
                for number, episodes in request.seasons.items()
            }
            label.append(season_names({number: (list(eps), whole[number]) for number, eps in request.seasons.items()}))
        if request.artist:
            label = [f"by {request.artist}"]
        if request.in_4k:
            label.append("in 4K")
        return {
            "id": request.id,
            "title": request.title,
            "label": ", ".join(label) or None,
            "who": request.who,
            "when": words.ago(request.asked, self.now) if request.asked else None,
            "poster": request.poster,
            "url": self.link("ombi", request.page),
        }

    def matches(self, request: ombi.Request) -> list[arr.Item]:
        """The downloads that will bring what was asked for."""
        if request.kind == "movie" and "radarr" in self.arrs:
            return [item for item in self.arrs["radarr"].items if item.tmdb and item.tmdb == request.tmdb]
        if request.kind == "tv" and "sonarr" in self.arrs:
            return [
                item
                for item in self.arrs["sonarr"].items
                if (item.tvdb == request.tvdb if request.tvdb else item.tmdb and item.tmdb == request.tmdb)
                and any(
                    not there and episode in item.seasons.get(season, ())
                    for season, episodes in request.seasons.items()
                    for episode, there in episodes.items()
                )
            ]
        return []

    def _wanted_by(self) -> dict[str, list[str]]:
        """Torrent -> the people who asked for it."""
        found: dict[str, list[str]] = {}
        for request in self.ombi.approved if self.ombi else []:
            for item in self.matches(request):
                names = found.setdefault(item.hash or "", [])
                if request.who and request.who not in names:
                    names.append(request.who)
        return found

    def status(self, request: ombi.Request) -> str | None:
        """How an approved request is getting on, in two or three words."""
        there = [there for episodes in request.seasons.values() for there in episodes.values()]
        items = self.matches(request)
        if any(item.state == "stuck" for item in items):
            return "Stuck"
        if any(there):
            return f"{sum(there)} of {len(there)} on Plex"
        states = [state for item in items if (state := self.item_status(item)) is not None]
        if states:
            shares = [state for state in states if isinstance(state, float)]
            return f"{int(sum(shares) / len(shares))}%" if shares else states[0]
        status = self.library_status(request)
        return None if status == "Not found yet" and (items or self.blind(request)) else status

    def blind(self, request: ombi.Request) -> bool:
        """Radarr and Sonarr forget what they are downloading while they can't reach qBittorrent."""
        facts = self.arrs["radarr" if request.kind == "movie" else "sonarr"]
        return self.unreachable("qbittorrent") or any(trouble.kind == "client" for trouble in facts.troubles)

    def item_status(self, item: arr.Item) -> float | str | None:
        torrent = self.torrents.get(item.hash or "")
        if torrent and torrent.percent < 100:
            if self.stuck(torrent) or torrent.state in ("error", "missing"):
                return "Stuck"
            names = {"starting": "Starting", "queued": "Queued", "paused": "Paused", "checking": "Checking"}
            return names.get(torrent.state) or float(torrent.percent)
        return {"held": "On hold", "importing": "Nearly there", "downloading": float(item.percent)}.get(item.state)

    def absent(self, request: ombi.Request) -> str:
        return f"Not in {'Radarr' if request.kind == 'movie' else 'Sonarr'}"

    def taken_out(self, request: ombi.Request) -> bool:
        """Did it reach Radarr or Sonarr, and did somebody remove it there since?"""
        removed = self.arrs["radarr" if request.kind == "movie" else "sonarr"].removed
        times = [removed[key] for key in (("tvdb", request.tvdb), ("tmdb", request.tmdb)) if key in removed]
        return any(time > request.approved_since for time in times)

    def library_status(self, request: ombi.Request) -> str | None:
        """What Radarr or Sonarr knows about something that isn't being downloaded."""
        facts = self.arrs.get({"movie": "radarr", "tv": "sonarr"}.get(request.kind))
        if facts is None or facts.library is None or request.in_4k:  # 4K often has a Radarr of its own
            return None
        title = facts.library.get(("tvdb", request.tvdb)) or facts.library.get(("tmdb", request.tmdb))
        if title is None:
            since = request.approved_since
            heard = since is None or (facts.library_read and facts.library_read - since > HEARD_OF)
            return self.absent(request) if heard else None
        seasons = [title.seasons[number] for number in request.seasons if number in title.seasons]
        if title.have or (seasons and all(season.have >= season.total > 0 for season in seasons)):
            return "Downloaded"
        if not title.monitored or (seasons and not any(season.monitored for season in seasons)):
            return "Not monitored"
        if not (title.out if request.kind == "movie" else any(season.wanted for season in seasons)):
            return "Not out yet"
        if seasons and all(season.have >= season.wanted for season in seasons):
            return "Up to date"  # the rest hasn't aired
        return "Not found yet"

    # ------------------------------------------------------------------ disks

    def disks(self) -> list[dict]:
        """The library and download disks. One disk often shows up under several names."""
        found: list[dict] = []
        mounts = {mount for facts in self.arrs.values() for mount in facts.mounts}

        def add(name: str, free: int, total: int | None, path: str = "", among: Iterable[tuple[int, int]] = ()) -> None:
            listed = free
            if not total:  # look which one of these has as much space left
                close = [mount for mount in among if near(mount[0], free, mount[1])]
                listed, total = min(close, key=lambda mount: abs(mount[0] - free), default=(free, None))
            disk = next((disk for disk in found if same_disk(disk, listed, total)), None)
            if disk is None:
                found.append(disk := {"names": {}, "free": free, "total": total})
            disk["names"].setdefault(name, path or name)
            disk["free"] = min(disk["free"], free)  # should they be two disks after all, the fuller one counts

        for id, facts in self.arrs.items():
            alone = len({(disk.free, disk.total) for disk in facts.disks}) == 1
            others = {mount for mount in mounts if mount[1] not in {total for _, total in facts.mounts}}
            for disk in facts.disks:
                path = disk.folder.rstrip("/\\") or disk.folder
                name = {"radarr": "Movies", "sonarr": "TV"}[id] if alone else re.split(r"[/\\]", path)[-1] or path
                add(name, disk.free, disk.total, path, others)  # Radarr lists network shares that Sonarr leaves out
        if self.qbittorrent and self.qbittorrent.free is not None:
            add("Downloads", self.qbittorrent.free, None, among=mounts)
        for own in [facts.own for facts in self.arrs.values() if facts.own]:
            if own.free < min(own.total / 50, 20e9):  # system disks are often rather full, so only mention the very end
                add(OWN, own.free, own.total)

        uses = Counter(name.casefold() for disk in found for name in disk["names"])
        for disk in found:  # with D:\Movies and E:\Movies, "Movies" won't do
            disk["names"] = [name if uses[name.casefold()] == 1 else path for name, path in disk["names"].items()]
        return found

    def fullness(self, disk: dict) -> str:
        total, low = disk["total"], self.settings.low_space_gb
        if low is not None:
            limit = low * 1e9
        else:
            limit = min(total / 10, 100e9) if total else 20e9
        return "error" if disk["free"] < limit / 5 else "warning" if disk["free"] < limit else "ok"

    def space(self) -> dict | None:
        disks = self.disks()
        if not disks:
            return None
        return {
            "heading": "Space left",
            "items": [
                {
                    "id": "-".join(disk["names"]),
                    "name": words.joined(disk["names"]),
                    "percent": 100 * (1 - disk["free"] / disk["total"]) if disk["total"] else None,
                    "note": f"{words.size(disk['free'])} free"
                    + (f" of {words.size(disk['total'])}" if disk["total"] else ""),
                    "level": self.fullness(disk),
                }
                for disk in disks
            ],
        }

    def full_disks(self) -> Iterable[Problem]:
        for disk in self.disks():
            level = self.fullness(disk)
            if level != "ok":
                name = words.joined(disk["names"])
                title = f"The disk for {name} is {'nearly full' if level == 'error' else 'filling up'}"
                stops = "Downloads and imports stop"
                if disk["names"] == [OWN]:
                    stops = "Radarr, Sonarr and others keep their own files there, and stop working"
                detail = f"{words.size(disk['free'])} left. {stops} when it runs out."
                yield Problem(f"full-{name}", level, (), title, detail)


# ---------------------------------------------------------------------- small helpers


def first(items: list, limit: int, total: int = 0) -> tuple[list, int]:
    """The first few, and how many more there are. Never leaves out just one."""
    total = max(total, len(items))
    shown = items if total <= limit + 1 else items[:limit]
    return shown, total - len(shown)


def listed(parts: list[str], between: str = ". ") -> str:
    shown, more = first(parts, 3)
    return between.join(shown) + (f" and {more} more" if more else "")


def sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?", "…")) else f"{text}."


def season_names(seasons: dict[int, tuple[list[int], int | None]]) -> str:
    """{season: (episodes, episodes in the whole season)} -> "S1 E5", "season 2", "seasons 1 to 3"."""
    if len(seasons) == 1:
        [(number, (episodes, size))] = seasons.items()
        return words.episodes(number, episodes, size)
    numbers = sorted(seasons)
    if numbers == list(range(numbers[0], numbers[-1] + 1)) and len(numbers) > 2:
        return f"seasons {numbers[0]} to {numbers[-1]}"
    return f"seasons {words.joined([str(number) for number in numbers])}"


def near(one: int, other: int, total: int) -> bool:
    """Two programs never read the free space at quite the same moment, and a fast download moves 7 GB in a minute."""
    return abs(one - other) <= max(total / 100, min(total / 20, 50e9))


def same_disk(disk: dict, free: int, total: int | None) -> bool:
    if total and disk["total"]:
        return abs(total - disk["total"]) <= total / 100 and near(free, disk["free"], total)
    return total == disk["total"] and near(free, disk["free"], free)
