"""FastAPI application exposing the three scrapers over HTTP.

Run with::

    uvicorn app.main:app --reload

Endpoints
---------
``GET /``                          service metadata + site list
``GET /sites``                     supported site ids
``GET /{site}/search?q=&page=``    search one site
``GET /{site}/anime?slug=``        series detail + episodes + servers
``GET /{site}/links?slug=&ep=``    stream + download links for an episode
``GET /search?q=``                 fan-out search across every site
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import __version__
from .adult.routes import router as adult_router
from .adult.sites import SITES as ADULT_SITES
from .adult.sites import SiteUnavailable
from .http import ScraperError
from .models import to_dict
from .scrapers import all_sites, get_scraper

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("anime-api")

app = FastAPI(
    title="AniDL API",
    version=__version__,
    description=(
        "Unified anime + adult scraper API. Anime: animefreak.it.com, "
        "animepahe.ch, animeheaven.me. Adult: xheti.tv, hentaiplay.net, "
        "watchhentai.net, hentaihaven.xxx, animeidhentai.com."
    ),
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register /api/* before the dynamic /{site}/* routes below, otherwise
# /api/search and /api/links would be captured by /{site}/search|links.
app.include_router(adult_router)


@app.exception_handler(SiteUnavailable)
async def _site_unavailable(_request, exc: SiteUnavailable):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


# --------------------------------------------------------------------- caching
class TTLCache:
    """Tiny in-process TTL cache to avoid hammering the upstreams."""

    def __init__(self, ttl: float = 300.0, max_items: int = 512) -> None:
        self.ttl = ttl
        self.max_items = max_items
        self._store: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any:
        entry = self._store.get(key)
        if entry is None:
            return None
        expires, value = entry
        if expires < time.time():
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any) -> None:
        if len(self._store) >= self.max_items:
            # Drop the oldest ~10% to keep memory bounded.
            for old in sorted(self._store, key=lambda k: self._store[k][0])[: self.max_items // 10]:
                self._store.pop(old, None)
        self._store[key] = (time.time() + self.ttl, value)


cache = TTLCache()


def _check_site(site: str) -> str:
    key = site.lower().strip()
    if key not in all_sites():
        raise HTTPException(
            status_code=404,
            detail=f"unknown site {site!r}; available: {', '.join(all_sites())}",
        )
    return key


def _scraper_error(exc: ScraperError, site: str) -> HTTPException:
    # A "not found" from a scraper is a client-visible 404; everything else
    # (Cloudflare blocks, upstream 5xx, network failures) is a 502.
    status = 404 if exc.status == 404 else 502
    return HTTPException(status_code=status, detail={"site": site, "error": str(exc)})


# -------------------------------------------------------------------- routes
@app.get("/", tags=["meta"])
async def root() -> dict[str, Any]:
    return {
        "name": "AniDL API",
        "version": __version__,
        "anime_sites": all_sites(),
        "adult_sites": list(ADULT_SITES),
        "endpoints": {
            "anime": [
                "/sites",
                "/{site}/search?q=",
                "/{site}/anime?slug=",
                "/{site}/links?slug=&ep=",
                "/search?q=",
            ],
            "adult": [
                "/api/sites",
                "/api/search?q=&site=all&links=false",
                "/api/recent?site=all&page=1&links=false",
                "/api/links?site=xheti&url=",
                "/api/download?site=xheti&url=",
            ],
        },
    }


@app.get("/health", tags=["meta"])
async def health() -> dict[str, object]:
    return {
        "status": "ok",
        "anime_sites": len(all_sites()),
        "adult_sites": len(ADULT_SITES),
    }


@app.get("/sites", tags=["meta"])
async def sites() -> dict[str, list[str]]:
    return {
        "sites": all_sites(),  # backwards compatible: anime site ids
        "anime": all_sites(),
        "adult": list(ADULT_SITES),
    }


@app.get("/search", tags=["search"])
async def search_all(
    q: str = Query(..., min_length=1, description="search query"),
    sites: Optional[str] = Query(None, description="comma separated site ids"),
    limit: int = Query(10, ge=1, le=50, description="max results per site"),
) -> dict[str, Any]:
    chosen = [s.strip() for s in sites.split(",") if s.strip()] if sites else all_sites()
    chosen = [_check_site(s) for s in chosen]

    async def one(site: str) -> tuple[str, Any]:
        try:
            results = await get_scraper(site).search(q)
            return site, {"count": len(results[:limit]), "results": to_dict(results[:limit])}
        except Exception as exc:  # noqa: BLE001 - degrade per-site, never fail the fan-out
            log.warning("search failed for %s: %s", site, exc)
            return site, {"error": str(exc), "results": []}

    pairs = await asyncio.gather(*(one(s) for s in chosen))
    return {"query": q, "sites": dict(pairs)}


@app.get("/{site}/search", tags=["search"])
async def search_site(
    site: str,
    q: str = Query(..., min_length=1),
    page: int = Query(1, ge=1),
) -> dict[str, Any]:
    key = _check_site(site)
    cache_key = f"search:{key}:{q}:{page}"
    if (hit := cache.get(cache_key)) is not None:
        return hit
    try:
        results = await get_scraper(key).search(q, page=page)
    except ScraperError as exc:
        raise _scraper_error(exc, key) from exc
    payload = {"site": key, "query": q, "page": page, "results": to_dict(results)}
    cache.set(cache_key, payload)
    return payload


@app.get("/{site}/anime", tags=["anime"])
async def anime_detail(site: str, slug: str = Query(..., min_length=1)) -> dict[str, Any]:
    key = _check_site(site)
    cache_key = f"anime:{key}:{slug}"
    if (hit := cache.get(cache_key)) is not None:
        return hit
    try:
        detail = await get_scraper(key).anime(slug)
    except ScraperError as exc:
        raise _scraper_error(exc, key) from exc
    payload = {"site": key, "anime": to_dict(detail)}
    cache.set(cache_key, payload)
    return payload


@app.get("/{site}/links", tags=["links"])
async def episode_links(
    site: str,
    slug: str = Query(..., min_length=1, description="series slug / id"),
    ep: str = Query(..., min_length=1, description="episode number"),
    server: Optional[str] = Query(None, description="specific server id"),
    episode_id: Optional[str] = Query(None, description="site specific episode id"),
    episode_url: Optional[str] = Query(None, description="exact episode page URL"),
) -> dict[str, Any]:
    key = _check_site(site)
    cache_key = f"links:{key}:{slug}:{ep}:{server}:{episode_id or episode_url or ''}"
    if (hit := cache.get(cache_key)) is not None:
        return hit
    try:
        result = await get_scraper(key).links(
            slug,
            ep,
            server=server,
            episode_id=episode_id,
            episode_url=episode_url,
        )
    except ScraperError as exc:
        raise _scraper_error(exc, key) from exc
    payload = {"site": key, "links": to_dict(result)}
    cache.set(cache_key, payload)
    return payload
