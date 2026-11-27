"""Shared data models returned by every site scraper.

Keeping one normalised shape means the HTTP layer (and any consumer)
does not need to know which site a result came from.
"""

from __future__ import annotations

import re as _re
from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass
class SearchResult:
    """One hit from a site search."""

    site: str
    title: str
    slug: str
    url: str
    poster: Optional[str] = None
    released: Optional[str] = None
    latest_episode: Optional[str] = None
    audio: Optional[str] = None  # "sub" | "dub" | None


@dataclass
class Episode:
    """One episode of a series."""

    number: str
    title: Optional[str] = None
    url: Optional[str] = None
    id: Optional[str] = None  # site-specific id needed later to resolve links
    released: Optional[str] = None
    filler: bool = False


@dataclass
class Server:
    """A playable/downloadable server offered for a series/episode."""

    id: str
    name: str
    kind: str = "embed"  # embed | hls | mp4
    has_download: bool = False


@dataclass
class MediaLink:
    """A concrete stream or download URL."""

    server: str
    url: str
    kind: str  # "stream" | "download"
    type: str = "embed"  # embed | hls | mp4 | external
    quality: Optional[str] = None
    label: Optional[str] = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class AnimeDetail:
    site: str
    title: str
    slug: str
    url: str
    poster: Optional[str] = None
    synopsis: Optional[str] = None
    genres: list[str] = field(default_factory=list)
    status: Optional[str] = None
    type: Optional[str] = None
    year: Optional[str] = None
    episodes: list[Episode] = field(default_factory=list)
    servers: list[Server] = field(default_factory=list)


@dataclass
class LinksResult:
    site: str
    slug: str
    episode: str
    streams: list[MediaLink] = field(default_factory=list)
    downloads: list[MediaLink] = field(default_factory=list)


def sort_episodes(episodes: list[Episode]) -> list[Episode]:
    """Sort episodes ascending by number.

    Sites list newest-first; consumers almost always want ascending order.
    Non-numeric episode labels ("sp3", "OVA") keep their relative order and
    sort after the numbered ones.
    """

    def key(ep: Episode):
        match = _re.match(r"\s*(\d+(?:\.\d+)?)", str(ep.number))
        return (0, float(match.group(1))) if match else (1, 0.0)

    return sorted(episodes, key=key)


def to_dict(obj: Any) -> Any:
    """Recursively convert dataclasses into plain JSON-safe structures."""

    if hasattr(obj, "__dataclass_fields__"):
        return {k: to_dict(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_dict(v) for v in obj]
    return obj
