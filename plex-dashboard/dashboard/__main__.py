"""Start the dashboard: python -m dashboard"""

import logging
import sys
from pathlib import Path

import waitress
from dotenv import load_dotenv

from . import signin
from .config import IN_DOCKER, SettingsError, load
from .services import connect
from .watcher import Watcher
from .web import create_app


def main() -> None:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
    file = Path(__file__).resolve().parent.parent / ".env"
    # Real environment variables win over the file, and a $ in a password is just a $.
    load_dotenv(file, interpolate=False)
    try:
        settings = load()
    except SettingsError as error:
        lost = "" if file.exists() or IN_DOCKER else f"\nThere is no file {file}. Did your editor save it as .env.txt?"
        sys.exit(f"The dashboard can't start: {error}{lost}")
    services = connect(settings)
    watcher = Watcher(list(services.values()))
    watcher.start()
    names = ", ".join(service.name for service in services.values()) or "nothing yet (see README.md)"
    logging.info("Watching %s", names)
    logging.info("Open http://localhost:%d", settings.port)
    app = create_app(settings, watcher, services)
    waitress.serve(app, host="0.0.0.0", port=settings.port, threads=8, ident=None, **signin.SERVER)


if __name__ == "__main__":
    main()
