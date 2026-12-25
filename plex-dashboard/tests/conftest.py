"""Stand-ins for the services: small web servers that repeat what the real programs answered.

The answers were recorded on 25 December 2026 from Plex 1.43.6, qBittorrent 5.3.1, Ombi 4.53.10, Radarr 7.1.2,
Sonarr 4.0.20 and Jackett 0.25.267, running in a test lab. They are trimmed to the parts that matter. Names,
films and people are made up or in the public domain, and private values are replaced by words with PRIVATE in them.
"""

import http.server
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from dashboard.config import ServiceSettings
from dashboard.services import SERVICES

RECORDED = Path(__file__).parent / "recorded"
CLASSES = {service.id: service for service in SERVICES}


@dataclass
class Answer:
    body: object = b""  # bytes, text, or something to send as JSON
    status: int = 200
    headers: dict = field(default_factory=dict)

    @property
    def content(self) -> bytes:
        if isinstance(self.body, bytes):
            return self.body
        return self.body.encode() if isinstance(self.body, str) else json.dumps(self.body).encode()


@dataclass
class Asked:
    method: str
    path: str
    headers: dict
    body: str


class Server:
    """`answers` says what to answer at each address: JSON, an Answer, or a function that makes one."""

    def __init__(self, answers, otherwise=Answer(status=404)):
        self.answers, self.otherwise = answers, otherwise
        self.asked: list[Asked] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            wbufsize = -1  # send each answer in one piece, which is much faster

            def answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                asked = Asked(self.command, self.path, dict(self.headers), self.rfile.read(length).decode())
                outer.asked.append(asked)
                found = outer.answers.get(self.path, outer.otherwise)
                found = found(asked) if callable(found) else found
                if not isinstance(found, Answer):
                    found = Answer(found, headers={"Content-Type": "application/json"})
                self.send_response(found.status)
                for name, value in {"Content-Length": len(found.content), **found.headers}.items():
                    self.send_header(name, str(value))
                self.end_headers()
                self.wfile.write(found.content)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()

    def paths(self, method="GET"):
        return [asked.path for asked in self.asked if asked.method == method]

    def stop(self):
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def serve():
    servers = []

    def start(answers=None, otherwise=Answer(status=404)):
        servers.append(Server(answers or {}, otherwise))
        return servers[-1]

    yield start
    for server in servers:
        server.stop()


@pytest.fixture
def later(monkeypatch):
    """later(60) lets a minute go by."""
    clock, ahead = time.monotonic, []
    monkeypatch.setattr(time, "monotonic", lambda: clock() + sum(ahead))
    return ahead.append


def recorded(name, *situations):
    """What a service answered in the test lab, with the answers of any special situations laid over the usual ones."""
    answers = json.loads((RECORDED / f"{name}.json").read_text())
    if name == "qbittorrent":
        return answers
    return {path: body for situation in ("usual", *situations) for path, body in answers[situation].items()}


def dial(server, name, **settings):
    """The dashboard's own connector, pointed at a stand-in."""
    return CLASSES[name](ServiceSettings(url=server.url, link=server.url, **settings))


@pytest.fixture
def connected(serve):
    """A stand-in for a service, and the connector talking to it."""

    def start(name, *situations, answers=None, **settings):
        server = serve(recorded(name, *situations) | (answers or {}))
        return server, dial(server, name, **({"key": "PRIVATE-KEY"} | settings))

    return start
