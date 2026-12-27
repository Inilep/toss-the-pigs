"""Jackett: which of the sites it searches have stopped working."""

from __future__ import annotations

import html
import logging
import re
import time
from dataclasses import dataclass

from ..client import Client, ServiceError
from ..config import ServiceSettings

log = logging.getLogger(__name__)

# Lists the indexers that lately failed or worked, from Jackett's memory. No indexer has a category 1,
# so Jackett answers without contacting any site. Mind the capital C: with a small one, Jackett ignores
# the category and searches every one of these sites for real.
RECENTLY = "/api/v2.0/indexers/status:{state}/results?apikey={key}&Query=&Category%5B%5D=1"

# Sites hiccup all the time. One is only called broken once it has been failing over this many
# seconds without a single success in between.
BROKEN_AFTER = 75 * 60
FORGET_AFTER = 6 * 3600

HTTP_CODES = {
    "BadGateway": 502, "Forbidden": 403, "GatewayTimeout": 504, "Gone": 410, "InternalServerError": 500, "NotFound": 404,
    "ServiceUnavailable": 503, "TooManyRequests": 429, "Unauthorized": 401,
}  # fmt: skip


@dataclass(frozen=True)
class Broken:
    name: str
    why: str | None


@dataclass(frozen=True)
class Facts:
    indexers: int  # how many are set up
    broken: list[Broken]
    outdated: bool


def explain(error: str) -> str | None:
    """One short line from an error that can be pages of HTML and may hold private keys in its addresses."""
    text = re.sub(r"^(Jackett\.Common\.IndexerException: )?Exception \([^)]*\): ", "", error).split("\n\n[v", 1)[0]
    if not text.strip():
        return None
    if code := re.search(r"Error Parsing Json Response: Status=(\w+)|failed \(Error (\w+)\)", text):
        word = code[1] or code[2]
        return f"The site answered with error {HTTP_CODES.get(word, word)}"
    if text.startswith("Test search in"):
        return "The last test found nothing"
    if "FlareSolverr" in text:
        return "Blocked by a Cloudflare check, needs FlareSolverr"
    if "HttpClient.Timeout" in text:
        return "The site didn't answer in time"
    if "certificate" in text or "SSL connection" in text:
        return "No secure connection to the site"
    if re.search(r"not resolve|not known|No such host", text):
        return "The site's address doesn't exist, or Jackett has no internet"
    if "Unexpected character encountered" in text:
        return "The site sent a web page instead of results"
    text = re.sub(r"<[^>]*>", " ", text)
    text = re.sub(r"https?://([^\s/?]+)\S*", r"\1", text)
    text = " ".join(html.unescape(text).split())
    text = re.sub(r"^(.+?): \1", r"\1", text)  # it often says everything twice
    text = re.sub(r"^Error: |: (Parse error|Error Parsing Json Response)$", "", text).rstrip(".")
    return text if len(text) <= 120 else f"{text[:119].rstrip()}…"


class SignedOut(Exception):
    pass


class Jackett(Client):
    id, name, every = "jackett", "Jackett", 60

    def __init__(self, settings: ServiceSettings, *, verify: bool = True):
        super().__init__(self.name, settings, verify=verify)
        self._password = settings.password
        self._bad: dict[str, tuple[float, float]] = {}  # indexer -> when it was first and last seen failing
        self._logged: dict[str, str | None] = {}  # indexer -> the reason found in Jackett's log
        self._recently: dict[str, tuple[float, set[str]]] = {}
        self._may_ask_recently = True

    # ------------------------------------------------------------------ signing in

    def check(self, response) -> None:
        if 300 <= response.status_code < 400 or response.status_code == 401:
            raise SignedOut
        super().check(response)

    def json(self, path: str, **options):
        for _ in range(2):
            try:
                return super().json(path, **options)
            except SignedOut:
                self._sign_in()
        raise ServiceError("keeps asking the dashboard to sign in", "Restarting Jackett may help.")

    def _sign_in(self) -> None:
        """Without an admin password, Jackett hands out its cookie to anyone who asks."""
        self.session.cookies.clear()
        if self.decode(self.request("GET", "/health")) != {"status": "OK"}:
            raise self.wrong_address("something other than Jackett answered")
        self.request("GET", "/UI/Login?cookiesChecked=1")
        if self.session.cookies.get("Jackett"):
            return
        if not self._password:
            raise ServiceError("needs its admin password", "Add it as JACKETT_PASSWORD.", certain=True)
        self.request("POST", "/UI/Dashboard", data={"password": self._password})
        if not self.session.cookies.get("Jackett"):
            raise ServiceError("refused the admin password", "Check JACKETT_PASSWORD.", certain=True)

    # ------------------------------------------------------------------ the news

    def fetch(self) -> Facts:
        indexers = self.json("/api/v2.0/indexers?configured=true")
        config = self.maybe("/api/v2.0/server/config", keep=3600) or {}
        failing, working = (self._seen(state, config.get("api_key")) for state in ("failing", "healthy"))
        broken = self._broken(indexers, failing, working)
        return Facts(
            indexers=len(indexers),
            broken=[Broken(row["name"], self._why(row)) for row in broken],
            outdated=any("very old" in notice for notice in config.get("notices") or []),
        )

    def _seen(self, state: str, key: str | None) -> set[str]:
        """The indexers that were lately "failing" or "healthy". Asked every five minutes, since each
        answer adds a line to Jackett's short log."""
        asked, ids = self._recently.get(state, (float("-inf"), set()))
        if time.monotonic() - asked < 290 or not key or not self._may_ask_recently:
            return ids
        response = self.request("GET", RECENTLY.format(state=state, key=key))
        rows = self.decode(response)["Indexers"] if response.ok else []  # 404 means none
        if any(row.get("Results") or row.get("Status") == 1 for row in rows):
            log.warning("Jackett searched the sites instead of listing them, so the dashboard won't ask again")
            self._may_ask_recently = False
        ids = {row["ID"] for row in rows}
        self._recently[state] = (time.monotonic(), ids)
        return ids

    def _broken(self, indexers: list[dict], failing: set[str], working: set[str]) -> list[dict]:
        now = time.monotonic()
        for row in indexers:
            first, last = self._bad.get(row["id"], (now, now))
            if row["id"] in working or now - last > FORGET_AFTER:
                self._bad.pop(row["id"], None)
                self._logged.pop(row["id"], None)
            elif row["id"] in failing or row["last_error"]:  # last_error is from the last time someone pressed Test
                self._bad[row["id"]] = (first, now)
        if len(indexers) > 1 and all(row["id"] in failing for row in indexers):
            return indexers  # all at once is no hiccup
        lasted = {id for id, (first, last) in self._bad.items() if last - first >= BROKEN_AFTER}
        return [row for row in indexers if row["id"] in lasted]

    def _why(self, row: dict) -> str | None:
        """The error of the last test, or else the one in Jackett's log, looked up once."""
        if row["last_error"]:
            return explain(row["last_error"])
        if row["id"] not in self._logged:
            needle = f"Exception ({row['id']}): "
            lines = self.maybe("/api/v2.0/server/logs", keep=60) or []
            found = next((line["Message"] for line in lines if line["Level"] == "Error" and needle in line["Message"]), "")
            self._logged[row["id"]] = explain(found)
        return self._logged[row["id"]]
