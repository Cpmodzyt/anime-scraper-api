"""Adult-site API: search, recent, link extraction and download proxy.

Mounted at ``/api`` by :mod:`app.main`.  Kept separate from the anime
scrapers because these sites are synchronous (cloudscraper/requests) while
the anime scrapers are async (curl_cffi).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

import requests
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .sites import SITES, AnimeResult, SiteUnavailable, get_site

router = APIRouter(prefix="/api", tags=["adult"])

# Hosts we are willing to proxy.  Prevents /api/download from becoming an
# open SSRF proxy.
MEDIA_HOSTS = {
    "media2.xheti.com",
    "hentaiplanet.info",
    "hstorage.xyz",
    "octopusmanifest.org",
    "r2.1hanime.com",
    "nhplayer.com",
    "www.hentaicity.com",
    "hentaicity.com",
    "hls.hentaicity.com",
    "animeheaven.me",
    "animefreak.it.com",
    "animepahe.ch",
}

# Suffix allow-list: CDN subdomains rotate (cz./rt./cy.animeheaven.me …).
MEDIA_SUFFIXES = (
    ".animeheaven.me",
    ".echovideo.to",
    ".echovideo.ru",
    ".hentaicity.com",
    ".hentaiplanet.info",
    ".hstorage.xyz",
    ".octopusmanifest.org",
    ".xheti.com",
    ".megaplay.buzz",
    ".nhplayer.com",
    ".blogger.com",
    ".flixcloud.cc",
)


def _host_allowed(host: str) -> bool:
    host = (host or "").lower()
    # suffix entries may name an apex domain (flixcloud.cc) or a subdomain
    # (cz.animeheaven.me); accept both forms.
    return host in MEDIA_HOSTS or any(
        host == sfx[1:] or host.endswith(sfx) for sfx in MEDIA_SUFFIXES
    )


def _site_for_host(host: str) -> str:
    host = (host or "").lower()
    if host in HOST_SITE:
        return HOST_SITE[host]
    for marker, key in (
        ("animeheaven.me", "animeheaven"),
        ("echovideo", "animefreak"),
        ("megaplay.buzz", "animefreak"),
        ("hentaicity.com", "hentaicity"),
        ("hentaiplanet.info", "hentaiplay"),
        ("hstorage.xyz", "watchhentai"),
        ("octopusmanifest.org", "hentaihaven"),
        ("xheti.com", "xheti"),
        ("nhplayer.com", "animeidhentai"),
        ("1hanime.com", "animeidhentai"),
    ):
        if marker in host:
            return key
    return ""

# Host -> site key, used when the caller omits ?site=.
HOST_SITE = {
    "xheti.tv": "xheti",
    "hentaiplay.net": "hentaiplay",
    "watchhentai.net": "watchhentai",
    "hentaihaven.xxx": "hentaihaven",
    "animeidhentai.com": "animeidhentai",
    "nhplayer.com": "animeidhentai",
    "r2.1hanime.com": "animeidhentai",
    "media2.xheti.com": "xheti",
    "hentaiplanet.info": "hentaiplay",
    "hstorage.xyz": "watchhentai",
    "octopusmanifest.org": "hentaihaven",
    "www.hentaicity.com": "hentaicity",
    "hentaicity.com": "hentaicity",
    "hls.hentaicity.com": "hentaicity",
}


def _site_or_404(key: str):
    try:
        site = get_site(key)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not site.available:
        raise HTTPException(
            status_code=503,
            detail={
                "site": site.name,
                "available": False,
                "reason": site.unavailable_reason,
            },
        )
    return site


def _attach_links(api, results: list[AnimeResult]) -> None:
    """Fetch links for already-limited result pages concurrently."""
    if not results:
        return
    with ThreadPoolExecutor(max_workers=min(8, len(results))) as pool:
        futures = {
            pool.submit(api.get_links, result.url): result for result in results
        }
        for future in as_completed(futures):
            result = futures[future]
            try:
                result.links = future.result()
            except Exception:  # noqa: BLE001 - keep the listing usable
                result.links = []


def _run_one(
    site_key: str,
    action: str,
    query: str,
    page: int,
    limit: int,
    links: bool,
) -> dict:
    try:
        api = _site_or_404(site_key)
        results = api.search(query) if action == "search" else api.browse_recent(page)
        results = results[:limit]
        if links:
            _attach_links(api, results)
        return {
            "site": site_key,
            "name": api.name,
            "results": [result.as_dict(include_links=links) for result in results],
        }
    except HTTPException as exc:
        return {
            "site": site_key,
            "error": exc.detail if isinstance(exc.detail, str) else "unavailable",
            "results": [],
        }
    except SiteUnavailable as exc:
        return {"site": site_key, "error": str(exc), "results": []}
    except Exception as exc:  # noqa: BLE001 - one site must not break the API
        return {
            "site": site_key,
            "error": f"{type(exc).__name__}: {exc}",
            "results": [],
        }


def _collect(
    site: str,
    action: str,
    query: str,
    page: int,
    limit: int,
    links: bool,
) -> dict:
    if site.lower() != "all":
        payload = _run_one(site.lower(), action, query, page, limit, links)
        if "error" in payload:
            raise HTTPException(status_code=502, detail=payload["error"])
        return payload

    keys = list(SITES)
    payloads: list[dict] = []
    with ThreadPoolExecutor(max_workers=len(keys)) as pool:
        futures = {
            pool.submit(_run_one, key, action, query, page, limit, links): key
            for key in keys
        }
        for future in as_completed(futures):
            payloads.append(future.result())

    order = {key: index for index, key in enumerate(keys)}
    payloads.sort(key=lambda item: order.get(item["site"], 999))
    errors = {
        item["site"]: item["error"] for item in payloads if item.get("error")
    }
    results = [result for item in payloads for result in item["results"]]
    return {
        "site": "all",
        "results": results,
        "sites": payloads,
        **({"errors": errors} if errors else {}),
    }


@router.get("")
def adult_root() -> dict:
    return {
        "name": "AniDL adult API",
        "adult": True,
        "sites": list(SITES),
        "endpoints": [
            "/api/sites",
            "/api/search?q=hentai&site=all&links=false&limit=20",
            "/api/recent?site=all&page=1&links=false&limit=20",
            "/api/links?site=xheti&url=https://xheti.tv/brandish-1/",
            "/api/download?site=xheti&url=https://media2.xheti.com/...",
        ],
    }


@router.get("/sites")
def adult_sites() -> dict:
    return {
        "sites": [
            {
                "key": key,
                "name": cls.name,
                "base_url": cls.base_url,
                "available": cls.available,
                "reason": cls.unavailable_reason or None,
            }
            for key, cls in SITES.items()
        ]
    }


@router.get("/search")
def adult_search(
    q: str = Query(..., min_length=1, max_length=200),
    site: str = Query("all"),
    links: bool = Query(False),
    limit: int = Query(20, ge=1, le=100),
) -> JSONResponse:
    payload = _collect(site, "search", q, 1, limit, links)
    payload["query"] = q
    return JSONResponse(payload)


@router.get("/recent")
def adult_recent(
    site: str = Query("all"),
    page: int = Query(1, ge=1, le=50),
    links: bool = Query(False),
    limit: int = Query(20, ge=1, le=100),
) -> JSONResponse:
    return JSONResponse(_collect(site, "recent", "", page, limit, links))


@router.get("/links")
def adult_links(
    url: str = Query(..., min_length=8),
    site: str | None = Query(None),
) -> JSONResponse:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="url must be http(s)")
    key = (site or HOST_SITE.get(parsed.netloc.lower(), "")).lower()
    if not key:
        raise HTTPException(
            status_code=400, detail="Unknown host; pass ?site= explicitly"
        )
    api = _site_or_404(key)
    try:
        links = api.get_links(url)
    except SiteUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return JSONResponse(
        {
            "site": key,
            "url": url,
            "count": len(links),
            "links": [link.as_dict() for link in links],
        }
    )


@router.get("/download", response_model=None)
def adult_download(
    request: Request,
    url: str = Query(..., min_length=8),
    site: str | None = Query(None),
) -> StreamingResponse:
    """Proxy a media URL with the Referer/Origin the CDN requires.

    Serverless platforms cap response size/time.  For very large files use the
    direct URL from /api/links together with its ``headers``.
    """
    parsed = urlparse(url)
    if parsed.scheme != "https" or not _host_allowed(parsed.netloc):
        raise HTTPException(status_code=400, detail="Unsupported media host")

    key = (site or _site_for_host(parsed.netloc)).lower()
    referers = {
        "xheti": ("https://xheti.tv/", "https://xheti.tv"),
        "hentaiplay": ("https://hentaiplay.net/", ""),
        "watchhentai": ("https://watchhentai.net/", "https://watchhentai.net"),
        "hentaihaven": ("https://hentaihaven.xxx/", ""),
        "animeidhentai": ("https://nhplayer.com/", ""),
        "hentaicity": ("https://www.hentaicity.com/", ""),
        "animeheaven": ("https://animeheaven.me/", ""),
        "animefreak": ("https://play2.echovideo.ru/", ""),
        "animepahe": ("https://animepahe.ch/", ""),
    }
    referer, origin = referers.get(key, ("", ""))
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
        "Referer": referer,
    }
    if origin:
        headers["Origin"] = origin
    if request.headers.get("range"):
        headers["Range"] = request.headers["range"]

    requested_range = request.headers.get("range")
    upstream = requests.get(url, headers=headers, stream=True, timeout=60)

    # A few CDNs intermittently ignore Range and return the entire file.
    # Retry once, then refuse rather than streaming hundreds of MB to a
    # client that asked for a small slice.
    if requested_range and upstream.status_code == 200:
        upstream.close()
        upstream = requests.get(url, headers=headers, stream=True, timeout=60)
    if requested_range and upstream.status_code == 200:
        upstream.close()
        raise HTTPException(
            status_code=502,
            detail=(
                "Upstream ignored the Range header. Retry, or use the direct "
                "URL from /api/links with your own downloader."
            ),
        )

    if upstream.status_code >= 400:
        upstream.close()
        if upstream.status_code == 403 and parsed.netloc == "r2.1hanime.com":
            raise HTTPException(
                status_code=502,
                detail=(
                    "This CDN is behind Cloudflare and rejects server-side "
                    "downloads. Use the embed link from /api/links, or open "
                    "the direct URL in a browser."
                ),
            )
        raise HTTPException(
            status_code=502,
            detail=f"Upstream returned {upstream.status_code}",
        )

    size = int(upstream.headers.get("content-length") or 0)
    if (
        upstream.status_code == 200
        and not requested_range
        and size > 100 * 1024 * 1024
    ):
        upstream.close()
        raise HTTPException(
            status_code=413,
            detail=(
                "File is larger than 100 MB. Send a Range header or use the "
                "direct URL returned by /api/links."
            ),
        )

    passthrough = {
        name: upstream.headers[name]
        for name in ("content-type", "content-length", "content-range")
        if name in upstream.headers
    }
    passthrough["accept-ranges"] = upstream.headers.get("accept-ranges", "bytes")
    passthrough["cache-control"] = "no-store"
    passthrough["vary"] = "Range"
    if upstream.headers.get("content-disposition"):
        passthrough["content-disposition"] = upstream.headers[
            "content-disposition"
        ]

    def chunks():
        try:
            for chunk in upstream.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
        finally:
            upstream.close()

    return StreamingResponse(
        chunks(),
        status_code=upstream.status_code,
        headers=passthrough,
        media_type=upstream.headers.get("content-type", "application/octet-stream"),
    )
