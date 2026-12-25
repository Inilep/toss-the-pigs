"""The web server: one page, the data behind it, and posters, all behind the sign-in page."""

from __future__ import annotations

import mimetypes
from datetime import datetime, timezone

from flask import Flask, Response, abort, jsonify

from .config import Settings
from .signin import require_password
from .snapshot import snapshot
from .watcher import Watcher

# On some Windows PCs, another program has registered wrong types for these, and browsers then refuse the page.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")

# The page may only load its own files, plus posters from the site Ombi's pictures live on.
PAGE_POLICY = (
    "default-src 'self'; img-src 'self' https://image.tmdb.org; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'self'"
)


def create_app(settings: Settings, watcher: Watcher, services: dict) -> Flask:
    app = Flask(__name__)
    require_password(app, settings)

    @app.after_request
    def protect(response: Response) -> Response:
        response.headers["Content-Security-Policy"] = PAGE_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"  # keep it out of search engines
        return response

    @app.get("/")
    def page():
        return app.send_static_file("index.html")

    @app.get("/api/status")
    def status():
        response = jsonify(snapshot(settings, watcher.look(), datetime.now(timezone.utc)))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/poster/<name>")
    def poster(name: str):
        """Fetch a poster from Plex on the page's behalf, so the Plex token never reaches the browser."""
        picture = services["plex"].poster(name) if "plex" in services else None
        if picture is None:
            abort(404)
        content_type, body = picture
        return Response(body, content_type=content_type, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/healthz")
    def healthz():
        return "ok"

    return app
