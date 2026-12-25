"""One connector for each service. They only read, and return plain facts; snapshot.py finds the words."""

from __future__ import annotations

from ..config import Settings
from .arr import Radarr, Sonarr
from .jackett import Jackett
from .ombi import Ombi
from .plex import Plex
from .qbittorrent import QBittorrent

SERVICES = (Plex, QBittorrent, Ombi, Radarr, Sonarr, Jackett)  # in the order the page lists them


def connect(settings: Settings) -> dict:
    """The services that have an address, by id."""
    return {
        service.id: service(settings.services[service.id], verify=settings.verify_tls)
        for service in SERVICES
        if service.id in settings.services
    }
