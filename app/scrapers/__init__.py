"""Site scrapers. One module per site.

``animefreak``   -> https://animefreak.it.com   (Cloudflare + signed AJAX + megaplay HLS)
``animepahe``    -> https://animepahe.ch        (WordPress, server-rendered embeds + gofile mirrors)
``animeheaven``  -> https://animeheaven.me      (direct MP4 mirrors behind a `key` cookie)
"""

from __future__ import annotations

from .animefreak import AnimeFreakScraper
from .animeheaven import AnimeHeavenScraper
from .animepahe import AnimePaheScraper
from .base import BaseScraper

SCRAPERS: dict[str, type[BaseScraper]] = {
    AnimeFreakScraper.site: AnimeFreakScraper,
    AnimePaheScraper.site: AnimePaheScraper,
    AnimeHeavenScraper.site: AnimeHeavenScraper,
}

# Instantiated once and reused (each keeps a warm connection pool).
_INSTANCES: dict[str, BaseScraper] = {}


def get_scraper(site: str) -> BaseScraper:
    key = site.lower().strip()
    if key not in SCRAPERS:
        raise KeyError(key)
    if key not in _INSTANCES:
        _INSTANCES[key] = SCRAPERS[key]()
    return _INSTANCES[key]


def all_sites() -> list[str]:
    return list(SCRAPERS.keys())


__all__ = [
    "AnimeFreakScraper",
    "AnimePaheScraper",
    "AnimeHeavenScraper",
    "BaseScraper",
    "SCRAPERS",
    "get_scraper",
    "all_sites",
]
