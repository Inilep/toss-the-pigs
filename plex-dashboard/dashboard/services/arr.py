"""Radarr and Sonarr: what they are fetching, what is stuck, and what they complain about.

The two are close relatives and answer the same questions the same way, so one class serves both.
"""

from __future__ import annotations

import re
import time
from collections.abc import Hashable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from urllib.parse import quote

from ..client import Client, ServiceError
from ..config import ServiceSettings

LIBRARY_EVERY = 900  # seconds; the whole library is a big answer
DISKS_EVERY = 60  # the list of disks is a small one
FOLDERS_EVERY = 6 * 3600  # asking about the folders can wake sleeping disks, and Radarr itself looks this often
FOLDERS_OFTEN = 300  # and how often when there's a reason to
LOOK_AGAIN = 60  # how soon to look a second time when one seems to be gone
REMEMBER = 600  # how long to remember a download that has left the queue


@dataclass(frozen=True)
class Item:
    """One download, the way Radarr or Sonarr sees it."""

    hash: str | None  # qBittorrent's id for it, or None while it waits to be sent there
    release: str  # the name of the torrent
    title: str | None  # the movie or show, if it was recognized
    year: int | None
    page: str
    tmdb: int | None = None
    tvdb: int | None = None
    seasons: dict[int, list[int]] = field(default_factory=dict)  # season -> episodes, for a show
    percent: float = 0
    state: str = "downloading"  # or "held", "importing", "stuck", or "gone" once it has left the queue
    why: str | None = None  # why it is stuck


@dataclass(frozen=True)
class Season:
    monitored: bool
    wanted: int  # episodes that have aired and are looked for, or are already there
    have: int
    total: int  # all of them, even the ones that haven't aired or aren't looked for


@dataclass(frozen=True)
class Title:
    """A movie or show in the library."""

    page: str
    monitored: bool
    out: bool = True  # for a movie: released yet?
    have: bool = False  # for a movie: is the file there?
    seasons: dict[int, Season] = field(default_factory=dict)  # for a show


@dataclass(frozen=True)
class Trouble:
    kind: str  # one of the values of KINDS, or the name of the check if it isn't listed there
    level: str  # "error" or "warning"
    message: str
    since: datetime


@dataclass(frozen=True)
class Disk:
    folder: str
    free: int
    total: int | None


@dataclass(frozen=True)
class Facts:
    items: list[Item]
    troubles: list[Trouble]
    disks: list[Disk]
    own: Disk | None  # where it keeps its own files
    mounts: list[tuple[int, int]]  # free and total space of every disk it can see
    library: dict[Hashable, Title] | None  # by ("tmdb", id) and ("tvdb", id); None if it couldn't be read
    library_read: datetime | None
    removed: dict[Hashable, datetime]  # what used to be in the library, and when the dashboard noticed it was gone
    outdated: bool


# Health checks that say the same thing in several ways become one trouble each.
KINDS = {
    "DownloadClientCheck": "client",
    "DownloadClientStatusCheck": "client",
    "IndexerStatusCheck": "indexers",
    "IndexerLongTermStatusCheck": "indexers",
    "IndexerRssCheck": "indexers",
    "IndexerSearchCheck": "indexers",
    "RootFolderCheck": "folder",
    "MountCheck": "mount",
    "RemotePathMappingCheck": "paths",
    "ImportMechanismCheck": "imports",
    "SystemTimeCheck": "clock",
}

# Advice and announcements, not trouble. An available update is shown separately.
QUIET = {
    "AllowedHostsCheck",
    "ApiKeyValidationCheck",
    "AppDataLocationCheck",
    "IndexerJackettAllCheck",
    "MetadataCheck",
    "PackageGlobalMessageCheck",
    "RemovedMovieCheck",
    "RemovedSeriesCheck",
    "ServerSideNotificationService",
    "UpdateCheck",
}


def reason(record: dict) -> str | None:
    """Why a finished download isn't imported. The same message comes once per file and per episode."""
    notes = record.get("statusMessages") or []
    texts = [text for note in notes for text in note.get("messages") or []] or [note["title"] for note in notes]
    texts = list(dict.fromkeys(texts)) or [record.get("errorMessage") or ""]
    return ". ".join(text.strip().rstrip(".") for text in texts[:3]) or None


def state(record: dict) -> str:
    status = record.get("status")
    if status in ("delay", "downloadClientUnavailable"):
        return "held"
    texts = [text for note in record.get("statusMessages") or [] for text in note.get("messages") or []]
    if status == "completed" and texts and all("recently aired" in text for text in texts):
        return "held"  # Sonarr waits up to two days for the episode's title, then imports it by itself
    if status == "completed":
        return "stuck" if record.get("trackedDownloadStatus") in ("warning", "error") else "importing"
    if status == "warning" and record.get("size") and not record.get("sizeleft") and record.get("errorMessage"):
        return "stuck"  # finished, but saved somewhere Radarr won't take it from
    return "downloading"  # any trouble on the way is qBittorrent's to explain


def holds(mount: str, folder: str) -> bool:
    """Is this folder on the disk mounted there? Works for /movies and for D:\\Movies."""
    mount = mount.rstrip("/\\")
    return folder.rstrip("/\\") == mount or folder.startswith((f"{mount}/", f"{mount}\\"))


class Arr(Client):
    every = 20
    queue: str  # the address of the download queue
    titles: str  # the address of the library

    def __init__(self, settings: ServiceSettings, *, verify: bool = True):
        super().__init__(self.name, settings, headers={"X-Api-Key": settings.key}, verify=verify)
        self._key = settings.key
        self._queue: dict[str, Item] = {}
        self._recent: dict[str, tuple[float, Item]] = {}
        self._library: dict[Hashable, Title] | None = None
        self._library_read: datetime | None = None
        self._removed: dict[Hashable, datetime] = {}
        self._paths: dict[str, bool] = {}  # the folder of each movie or show, and whether there are files in it
        self._library_asked = float("-inf")
        self._library_stale = False
        self._trouble_since: dict[str, datetime] = {}
        self._mounts: list[dict] = []
        self._folders: list[dict] = []
        self._judged_by: tuple | None = None  # what was known when the folders were last looked at
        self._disk_of: dict[str, str | None] = {}  # folder -> where its disk is mounted; None if it's not in the list
        self._doubts: dict[str, float] = {}  # the folders that seem to be gone, and since when
        self._missing: list[str] = []  # the ones that are gone for sure

    # ------------------------------------------------------------------ refusals

    def check(self, response) -> None:
        if response.status_code == 401:
            raise self._refused()
        if response.status_code == 400 and "Invalid Hostname" in response.text:
            detail = f"Add the name in {self.variable}_URL to Allowed Hosts, on {self.name}'s General settings page."
            raise ServiceError("doesn't accept that address", detail, certain=True)
        if 300 <= response.status_code < 400:
            place = response.headers.get("Location", "").partition("/api/")[0]
            raise self.wrong_address(f"it pointed to {place or 'another page'}")
        super().check(response)

    def _refused(self) -> ServiceError:
        """A wrong key and a swapped address look the same, but the sign-in page says who lives there."""
        page = re.search(r"<title>Login - (\w+)</title>", self.request("GET", "/login").text)
        if page and page[1] != self.name:
            return self.wrong_address(f"{page[1]} answered")
        if not self._key:
            detail = f"Add {self.variable}_API_KEY. It's on {self.name}'s General settings page."
            return ServiceError("needs an API key", detail, certain=True)
        detail = f"Check {self.variable}_API_KEY against the one on {self.name}'s General settings page."
        return ServiceError("refused the API key", detail, certain=True)

    # ------------------------------------------------------------------ the news

    def fetch(self) -> Facts:
        items = self._items(self.json(self.queue))
        health = self.json("/api/v3/health")
        library = self._titles()
        self._look_at_disks(complaint=any(note["source"] == "RootFolderCheck" for note in health))
        return Facts(
            items=items,
            troubles=self._troubles(health),
            disks=self._disks(),
            own=self._own_disk(),
            mounts=[(mount["freeSpace"], mount["totalSpace"]) for mount in self._mounts],
            library=library,
            library_read=self._library_read,
            removed=self._removed,
            outdated=any(note["source"] == "UpdateCheck" for note in health),
        )

    def _items(self, records: list[dict]) -> list[Item]:
        groups: dict[Hashable, list[dict]] = {}
        for record in records:  # a season pack comes as one record per episode
            groups.setdefault((record.get("downloadId") or "").lower() or record["id"], []).append(record)
        items = [self._item(group) for group in groups.values()]

        # The queue empties for a minute when either side restarts. Remember what was in it, so that
        # downloads keep their proper names meanwhile.
        now = time.monotonic()
        queue = {item.hash: item for item in items if item.hash}
        self._library_stale = self._library_stale or bool(self._queue.keys() - queue.keys())
        self._queue = queue
        self._recent |= {hash: (now, item) for hash, item in queue.items()}
        self._recent = {hash: seen for hash, seen in self._recent.items() if now - seen[0] < REMEMBER}
        gone = [replace(item, state="gone", why=None) for hash, (_, item) in self._recent.items() if hash not in queue]
        return items + gone

    def _item(self, group: list[dict]) -> Item:
        record = group[0]
        size, left = record.get("size") or 0, record.get("sizeleft") or 0
        return Item(
            hash=(record.get("downloadId") or "").lower() or None,
            release=record.get("title") or "Unnamed download",
            percent=100 * (size - left) / size if size else 0,
            state=(now := state(record)),
            why=reason(record) if now == "stuck" else None,
            **self._about(group),
        )

    def _about(self, group: list[dict]) -> dict:
        raise NotImplementedError

    def _troubles(self, health: list[dict]) -> list[Trouble]:
        now = datetime.now(timezone.utc)
        found: dict[str, dict] = {}
        for note in sorted(health, key=lambda note: note["type"] != "error"):
            if note["source"] in QUIET or note["type"] not in ("error", "warning"):
                continue
            if note["source"] == "RootFolderCheck" and self._all_there(note["message"]):
                continue
            found.setdefault(KINDS.get(note["source"], note["source"]), note)
        if self._missing:  # which Radarr itself can take hours to notice
            found.setdefault("folder", {"type": "error", "message": f"Missing or empty: {', '.join(self._missing)}"})
        self._trouble_since = {kind: self._trouble_since.get(kind, now) for kind in found}
        return [Trouble(kind, note["type"], self._words(note), self._trouble_since[kind]) for kind, note in found.items()]

    def _words(self, note: dict) -> str:
        """Some versions forgot to translate a message and send its bare name."""
        text = note["message"].strip()
        return text if " " in text else "Its System page has the details"

    def _all_there(self, message: str) -> bool:
        """The health page can be hours behind on missing folders, so look before raising the alarm. The ones
        it names may not even be in the list, if somebody took them off with movies still in them."""
        folders = self.maybe("/api/v3/rootfolder", keep=FOLDERS_OFTEN) or []
        there = {folder["path"].rstrip("/\\") for folder in folders if folder.get("accessible", True)}
        named = re.split(r"[:\uff1a]\s*", message, maxsplit=1)[-1].split(" | ")
        return {path.strip().rstrip("/\\") for path in named} <= there

    # ------------------------------------------------------------------ disks

    def _look_at_disks(self, complaint: bool) -> None:
        """Find out how full the library's disks are, and notice when one has gone.

        /rootfolder says how much is free where each folder really is, but not how big the disk is, and asking
        can wake it up. /diskspace knows both, but leaves out many network shares. So follow /diskspace for the
        disks it knows, and ask about the folders themselves when it's time, or when something is up with one.
        """
        began = time.monotonic()
        mounts = self.maybe("/api/v3/diskspace", keep=DISKS_EVERY)  # this hangs when a disk does
        self._mounts = mounts or self._mounts
        changed = mounts and self._known() != self._judged_by
        if changed:
            keep = 0
        elif self._doubts.keys() - set(self._missing):
            keep = LOOK_AGAIN
        elif complaint or self._missing or not mounts or None in self._disk_of.values():
            keep = FOLDERS_OFTEN
        else:
            keep = FOLDERS_EVERY
        if not self.due("/api/v3/rootfolder", keep):
            return
        # In this order: /diskspace waits for a disk to wake up, while /rootfolder calls it gone after 5 seconds.
        # And right after each other, because the free space tells which folder is on which disk.
        mounts = self.maybe("/api/v3/diskspace", keep=1)
        self._mounts = mounts or self._mounts
        folders = self.maybe("/api/v3/rootfolder", keep=0, timeout=(4, 60))
        if folders is None:
            return  # better old news than none

        self._folders, self._missing = folders, []
        self._judged_by = self._known() if mounts else None
        before, self._disk_of = self._disk_of, {}
        doubts, self._doubts = self._doubts, {}
        for folder in folders:
            path, disk = folder["path"], self._match(folder)
            if folder.get("accessible", True) and not (disk and self._deserted(path, path in doubts)):
                # A share that isn't in the list can still happen to have as much space left as another disk.
                self._disk_of[path] = disk if changed or before.get(path, disk) else None
            elif any(holds(path, title) for title in self._paths):  # nobody misses an old folder with nothing in it
                if path not in doubts:
                    self._library_stale = True  # its titles may have moved since they were read
                self._doubts[path] = doubts.get(path, time.monotonic())
                if began - self._doubts[path] >= LOOK_AGAIN:  # before that, it may only have been slow
                    self._missing.append(path)

    def _known(self) -> tuple:
        """When this changes, there's more to tell about the folders: a disk came or went, or the library is there.
        Going by the names isn't enough, because Docker puts an empty folder in the place of a disk that is away."""
        mounts = [
            (folder["path"], mount["path"], f"{mount['totalSpace']:.1e}")  # roughly, as some sizes drift
            for folder in self._folders
            for mount in self._above(folder["path"])
        ]
        return mounts, self._library is not None

    def _above(self, folder: str) -> list[dict]:
        """The disks that a folder can be on, going by the names. The likeliest comes first."""
        found = [mount for mount in self._mounts if holds(mount["path"], folder)]
        return sorted(found, key=lambda mount: len(mount["path"]), reverse=True)

    def _match(self, folder: dict) -> str | None:
        """The disk that a folder is on, if it's in the list. Then the free space agrees as well."""
        for mount in self._above(folder["path"])[:1]:
            if abs(mount["freeSpace"] - folder.get("freeSpace", 0)) <= 0.01 * mount["totalSpace"]:
                return mount["path"]
        return None

    def _deserted(self, folder: str, doubted: bool) -> bool:
        """Is nothing left of what should be in this folder?

        When a disk goes, the empty folder it was mounted on stays behind, and looks fine to Radarr. New downloads
        may end up in there. So once a folder is in doubt, half of the titles have to be back.
        """
        top = folder.rstrip("/") + "/"  # on Windows nothing starts with that, but there a folder goes with its disk
        wanted = {path[len(top) :].partition("/")[0] for path, files in self._paths.items() if files and path.startswith(top)}
        if not wanted:
            return False
        inside = self.maybe(f"/api/v3/filesystem?path={quote(top)}", keep=0, timeout=(4, 60))
        if inside is None:
            return doubted
        found = wanted & {row["name"] for row in inside["directories"]}
        return len(found) < (len(wanted) / 2 if doubted else 1)

    def _disks(self) -> list[Disk]:
        """The disks the library is on."""
        mounts = {mount["path"]: mount for mount in self._mounts}
        disks = []
        for folder in self._folders:
            if (path := folder["path"]) in self._disk_of:
                disk = mounts.get(self._disk_of[path], folder)
                if disk.get("freeSpace") is not None:
                    disks.append(Disk(path, disk["freeSpace"], disk.get("totalSpace")))
        return disks

    def _own_disk(self) -> Disk | None:
        """Where the program keeps its own files, mostly next to those of the others."""
        folder = (self.maybe("/api/v3/system/status", keep=FOLDERS_EVERY) or {}).get("appData")
        for mount in self._above(folder or "")[:1]:
            return Disk(folder, mount["freeSpace"], mount["totalSpace"])
        return None

    # ------------------------------------------------------------------ the library

    def _titles(self) -> dict[Hashable, Title] | None:
        """Everything in the library, reread every quarter of an hour, or soon after a download is done."""
        age = time.monotonic() - self._library_asked
        if age > LIBRARY_EVERY or (self._library_stale and age > 60):
            self._library_asked = time.monotonic()
            self._library_stale = False
            began = datetime.now(timezone.utc)
            rows = self.maybe(self.titles, keep=0, timeout=(4, 40))
            if rows is not None:
                before, self._library = self._library or {}, {key: title for row in rows for key, title in self._title(row)}
                self._library_read = began
                self._removed = {**self._removed, **dict.fromkeys(before.keys() - self._library.keys(), began)}
                self._paths = {
                    row["path"]: bool(row.get("hasFile") or (row.get("statistics") or {}).get("episodeFileCount"))
                    for row in rows
                    if row.get("path")
                }
        return self._library

    def _title(self, row: dict) -> list[tuple[Hashable, Title]]:
        raise NotImplementedError


class Radarr(Arr):
    id, name = "radarr", "Radarr"
    queue = "/api/v3/queue/details?includeMovie=true"
    titles = "/api/v3/movie"

    def _about(self, group: list[dict]) -> dict:
        movie = group[0].get("movie") or {}
        return {
            "title": movie.get("title"),
            "year": movie.get("year") or None,
            "tmdb": movie.get("tmdbId") or None,
            "page": f"/movie/{movie['titleSlug']}" if movie.get("titleSlug") else "/activity/queue",
        }

    def _title(self, row: dict) -> list[tuple[Hashable, Title]]:
        title = Title(
            page=f"/movie/{row['titleSlug']}",
            monitored=row["monitored"],
            out=row.get("isAvailable", True),
            have=row.get("hasFile", False),
        )
        return [(("tmdb", row["tmdbId"]), title)]


class Sonarr(Arr):
    id, name = "sonarr", "Sonarr"
    queue = "/api/v3/queue/details?includeSeries=true&includeEpisode=true"
    titles = "/api/v3/series"

    def _about(self, group: list[dict]) -> dict:
        show = group[0].get("series") or {}
        seasons: dict[int, list[int]] = {}
        for record in group:
            if episode := record.get("episode"):
                seasons.setdefault(episode["seasonNumber"], []).append(episode["episodeNumber"])
        return {
            "title": show.get("title"),
            "year": show.get("year") or None,
            "tmdb": show.get("tmdbId") or None,
            "tvdb": show.get("tvdbId") or None,
            "seasons": seasons,
            "page": f"/series/{show['titleSlug']}" if show.get("titleSlug") else "/activity/queue",
        }

    def _title(self, row: dict) -> list[tuple[Hashable, Title]]:
        seasons = {}
        for season in row.get("seasons") or []:
            count = season.get("statistics") or {}
            seasons[season["seasonNumber"]] = Season(
                monitored=season["monitored"],
                wanted=count.get("episodeCount", 0),
                have=count.get("episodeFileCount", 0),
                total=count.get("totalEpisodeCount", 0),
            )
        title = Title(page=f"/series/{row['titleSlug']}", monitored=row["monitored"], seasons=seasons)
        return [((name, row[f"{name}Id"]), title) for name in ("tvdb", "tmdb") if row.get(f"{name}Id")]
