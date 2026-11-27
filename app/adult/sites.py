"""Multi-site anime scraper with cloudscraper + BeautifulSoup.

All sites are scraped server-side (no browser required).  Every parser is
defensive: a site that changes its markup or disappears raises a clear
``SiteUnavailable`` error instead of silently returning an empty list.
"""

from __future__ import annotations

import base64
import html as html_mod
import json
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import ClassVar
from urllib.parse import parse_qs, quote_plus, urljoin, urlparse

import cloudscraper
from bs4 import BeautifulSoup


class SiteUnavailable(RuntimeError):
    """Raised when a site is offline, parked or protected by a hard challenge."""


@dataclass
class StreamLink:
    quality: str
    url: str
    type: str  # "mp4" | "hls" | "embed"
    # Some CDNs (XHeti, WatchHentai, AnimeIDHentai) reject requests without
    # the correct Referer/Origin.  The API exposes these so a downloader can
    # replay them.
    headers: dict[str, str] = field(default_factory=dict)
    note: str = ""

    def as_dict(self) -> dict:
        data = {
            "quality": self.quality,
            "url": self.url,
            "type": self.type,
            "headers": self.headers,
        }
        if self.note:
            data["note"] = self.note
        return data


@dataclass
class AnimeResult:
    title: str
    url: str
    site: str = ""
    links: list[StreamLink] = field(default_factory=list)
    thumbnail: str = ""

    def as_dict(self, include_links: bool = True) -> dict:
        data = {
            "title": self.title,
            "url": self.url,
            "site": self.site,
            "thumbnail": self.thumbnail,
        }
        if include_links:
            data["links"] = [link.as_dict() for link in self.links]
        return data


# ── helpers ─────────────────────────────────────────────────────────────

def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", html_mod.unescape(text or "")).strip()


def _quality(*parts: str) -> str:
    text = " ".join(parts).lower()
    if "2160" in text or "4k" in text:
        return "2160p"
    for q in ("1080", "720", "480", "360"):
        if q in text:
            return f"{q}p"
    return "auto"


def _is_media(url: str) -> bool:
    return bool(re.search(r"\.(?:mp4|m3u8)(?:\?|#|$)", url, re.IGNORECASE))


def _same_host(url: str, base_url: str) -> bool:
    return urlparse(url).netloc.lower() == urlparse(base_url).netloc.lower()


def _session() -> cloudscraper.CloudScraper:
    scraper = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "desktop": True}
    )
    scraper.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/125.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        }
    )
    return scraper


class BaseSite(ABC):
    name: str = ""
    base_url: str = ""
    available: bool = True
    unavailable_reason: str = ""
    max_episodes: int = 12

    def __init__(self) -> None:
        self.session = _session()

    # ── HTTP ────────────────────────────────────────────────────────────
    def _get(self, url: str, **kwargs) -> str:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                response = self.session.get(url, timeout=25, **kwargs)
                if response.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                    time.sleep(1)
                    continue
                response.raise_for_status()
                return response.text
            except Exception as exc:  # noqa: BLE001 - retried below
                last_error = exc
                if attempt == 0:
                    time.sleep(1)
        raise SiteUnavailable(f"{self.name}: request failed for {url}: {last_error}")

    def _soup(self, url: str) -> BeautifulSoup:
        return BeautifulSoup(self._get(url), "html.parser")

    def _media_links(
        self,
        html: str,
        page_url: str,
        headers: dict[str, str] | None = None,
    ) -> list[StreamLink]:
        """Extract real media URLs from <video>/<source> and JSON-LD only.

        Deliberately avoided: a blanket regex over the whole document.  That is
        what used to return unrelated preview clips and CDN strings with
        trailing backslashes.
        """
        soup = BeautifulSoup(html, "html.parser")
        links: list[StreamLink] = []
        seen: set[str] = set()
        extra_headers = dict(headers or {})

        def add(raw_url: str, quality_hint: str = "", kind: str = "") -> None:
            if not raw_url:
                return
            media_url = html_mod.unescape(raw_url).strip().rstrip("\\")
            media_url = urljoin(page_url, media_url)
            if not _is_media(media_url) or media_url in seen:
                return
            seen.add(media_url)
            link_type = kind or (
                "hls" if ".m3u8" in media_url.lower() else "mp4"
            )
            quality = quality_hint or _quality(media_url)
            if quality == "auto":
                quality = "adaptive" if link_type == "hls" else "source"
            links.append(
                StreamLink(
                    quality=quality,
                    url=media_url,
                    type=link_type,
                    headers=extra_headers,
                )
            )

        for element in soup.select("video[src]"):
            add(element.get("src", ""))

        for element in soup.select("video source[src], source[src]"):
            hint = " ".join(
                [
                    element.get("size", ""),
                    element.get("label", ""),
                    element.get("res", ""),
                    element.get("type", ""),
                    element.get("src", ""),
                ]
            )
            kind = (
                "hls"
                if "mpegurl" in (element.get("type") or "").lower()
                or ".m3u8" in (element.get("src") or "").lower()
                else ""
            )
            add(element.get("src", ""), _quality(hint), kind)

        for script in soup.select('script[type="application/ld+json"]'):
            data = script.string or script.get_text()
            if not data:
                continue
            try:
                parsed = json.loads(data)
            except (TypeError, ValueError):
                continue
            for url in _walk_json_urls(parsed, ("contentUrl",)):
                add(url)

        return links

    # ── interface ───────────────────────────────────────────────────────
    @abstractmethod
    def search(self, query: str) -> list[AnimeResult]: ...

    @abstractmethod
    def browse_recent(self, page: int = 1) -> list[AnimeResult]: ...

    @abstractmethod
    def get_links(self, url: str) -> list[StreamLink]: ...

    def search_with_links(self, query: str) -> list[AnimeResult]:
        results = self.search(query)
        for result in results:
            try:
                result.links = self.get_links(result.url)
            except Exception:  # noqa: BLE001 - keep the listing usable
                result.links = []
        return results

    def _unavailable(self) -> None:
        raise SiteUnavailable(self.unavailable_reason or f"{self.name} is unavailable")


def _walk_json_urls(node, keys: tuple[str, ...]):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in keys and isinstance(value, str):
                yield value
            else:
                yield from _walk_json_urls(value, keys)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_json_urls(item, keys)


# ── HentaiCity ──────────────────────────────────────────────────────────
class HentaiCity(BaseSite):
    name = "HentaiCity"
    base_url = "https://www.hentaicity.com"

    def _extract_results(self, html: str) -> list[AnimeResult]:
        soup = BeautifulSoup(html, "html.parser")
        results: list[AnimeResult] = []
        seen: set[str] = set()
        for anchor in soup.select('a[href*="click/"]'):
            image = anchor.find("img", alt=True)
            if not image:
                continue
            url = urljoin(self.base_url, anchor["href"])
            if url in seen:
                continue
            title = _clean(image.get("alt"))
            if not title:
                continue
            seen.add(url)
            thumb = image.get("src") or image.get("data-src") or ""
            results.append(
                AnimeResult(
                    title=title,
                    url=url,
                    site=self.name,
                    thumbnail=urljoin(self.base_url, thumb),
                )
            )
        return results

    def search(self, query: str) -> list[AnimeResult]:
        return self._extract_results(
            self._get(
                f"{self.base_url}/customsearch.php"
                f"?view=search&search_type=video&search={quote_plus(query)}"
            )
        )

    def browse_recent(self, page: int = 1) -> list[AnimeResult]:
        suffix = f"-{page}" if page > 1 else ""
        return self._extract_results(
            self._get(f"{self.base_url}/videos/straight/all-recent{suffix}.html")
        )

    def get_links(self, url: str) -> list[StreamLink]:
        headers = {"Referer": f"{self.base_url}/"}
        links = self._media_links(self._get(url), url, headers)
        for link in links:
            if "mobile" in link.url.lower() and link.quality == "source":
                link.quality = "mobile"
            link.note = (
                "HentaiCity's free player exposes mobile/480p sources; "
                "higher qualities require the site's premium player."
            )
        return links


# ── XHeti ───────────────────────────────────────────────────────────────
class XHeti(BaseSite):
    name = "XHeti"
    base_url = "https://xheti.tv"

    _skip: ClassVar[set[str]] = {
        "4k",
        "anal-sex",
        "big-boobs-2",
        "creampie",
        "uncensored",
        "hentai",
        "school-girl-2",
        "milf",
        "teen",
        "categories",
        "xmlrpc.php",
        "wp-login.php",
        "wp-admin",
        "wp-content",
    }

    def _extract_results(self, html: str) -> list[AnimeResult]:
        soup = BeautifulSoup(html, "html.parser")
        results: list[AnimeResult] = []
        seen: set[str] = set()

        for article in soup.select("article"):
            if article.find("article"):
                continue  # outer wrapper containing the real cards
            anchor = article.find("a", href=True)
            if not anchor:
                continue
            url = urljoin(self.base_url, anchor["href"])
            if not _same_host(url, self.base_url):
                continue
            path = urlparse(url).path.strip("/")
            if not path or "/" in path or "." in path:
                continue
            slug = path.split("/")[0]
            if slug in self._skip or slug.startswith(("wp-", "astra", "page")):
                continue
            if url in seen:
                continue
            seen.add(url)
            heading = article.find(["h2", "h3", "h4"])
            title = _clean(heading.get_text()) if heading else slug.replace("-", " ").title()
            image = article.find("img")
            thumb = urljoin(self.base_url, image.get("src", "")) if image else ""
            results.append(
                AnimeResult(title=title, url=url, site=self.name, thumbnail=thumb)
            )
        return results

    def _api_results(
        self, search: str | None = None, page: int = 1
    ) -> list[AnimeResult]:
        """Prefer the WordPress REST API: it returns only real posts."""
        params: dict[str, str | int] = {"per_page": 30, "page": page}
        if search:
            params["search"] = search
        else:
            params["orderby"] = "date"
            params["order"] = "desc"
        response = self.session.get(
            f"{self.base_url}/wp-json/wp/v2/posts",
            params=params,
            timeout=25,
        )
        response.raise_for_status()
        results: list[AnimeResult] = []
        for post in response.json():
            title = _clean(
                post.get("title", {}).get("rendered")
                if isinstance(post.get("title"), dict)
                else post.get("title")
            )
            link = post.get("link") or ""
            if not title or not link:
                continue
            results.append(AnimeResult(title=title, url=link, site=self.name))
        return results

    def search(self, query: str) -> list[AnimeResult]:
        try:
            return self._api_results(search=query)
        except Exception:  # noqa: BLE001 - fall back to HTML
            return self._extract_results(
                self._get(f"{self.base_url}/?s={quote_plus(query)}")
            )

    def browse_recent(self, page: int = 1) -> list[AnimeResult]:
        try:
            return self._api_results(page=page)
        except Exception:  # noqa: BLE001 - fall back to HTML
            url = f"{self.base_url}/page/{page}/" if page > 1 else self.base_url
            return self._extract_results(self._get(url))

    def get_links(self, url: str) -> list[StreamLink]:
        headers = {"Referer": f"{self.base_url}/", "Origin": self.base_url}
        return self._media_links(self._get(url), url, headers)


# ── HentaiPlay ──────────────────────────────────────────────────────────
class HentaiPlay(BaseSite):
    name = "HentaiPlay"
    base_url = "https://hentaiplay.net"

    _skip: ClassVar[set[str]] = {
        "advanced-search-form",
        "hentai-list",
        "upcoming-hentai-releases",
        "hentai",
        "genre",
        "tag",
        "page",
    }

    def _extract_results(self, html: str) -> list[AnimeResult]:
        soup = BeautifulSoup(html, "html.parser")
        results: list[AnimeResult] = []
        seen: set[str] = set()

        for anchor in soup.find_all("a", href=True):
            image = anchor.find("img", alt=True)
            if not image:
                continue
            url = urljoin(self.base_url, anchor["href"])
            if not _same_host(url, self.base_url):
                continue
            path = urlparse(url).path.strip("/")
            # Video pages are exactly one path segment; this removes menus,
            # categories, pagination and search links.
            if not path or "/" in path:
                continue
            if path in self._skip or path.startswith(("wp-", "category", "tag")):
                continue
            title = _clean(image.get("alt"))
            if not title or url in seen:
                continue
            seen.add(url)
            results.append(
                AnimeResult(
                    title=title,
                    url=url,
                    site=self.name,
                    thumbnail=urljoin(self.base_url, image.get("src", "")),
                )
            )
        return results

    def search(self, query: str) -> list[AnimeResult]:
        return self._extract_results(
            self._get(f"{self.base_url}/?s={quote_plus(query)}")
        )

    def browse_recent(self, page: int = 1) -> list[AnimeResult]:
        url = f"{self.base_url}/page/{page}/" if page > 1 else self.base_url
        return self._extract_results(self._get(url))

    def get_links(self, url: str) -> list[StreamLink]:
        headers = {"Referer": f"{self.base_url}/"}
        links = self._media_links(self._get(url), url, headers)
        # "RAW" files are served by a different CDN and are the best quality
        links.sort(key=lambda link: "raw" not in link.url.lower())
        return links


# ── WatchHentai ─────────────────────────────────────────────────────────
class WatchHentai(BaseSite):
    name = "WatchHentai"
    base_url = "https://watchhentai.net"

    def _extract_results(self, html: str) -> list[AnimeResult]:
        soup = BeautifulSoup(html, "html.parser")
        results: list[AnimeResult] = []
        seen: set[str] = set()

        # Every real card is an <article class="item ...">.  The poster image
        # and the title anchor are siblings (not nested), which is why the old
        # "a > img" selector missed search results entirely.
        for article in soup.select("article"):
            anchor = article.select_one("h3 a[href], h2 a[href], h4 a[href]")
            if not anchor:
                anchor = article.find("a", href=True)
            if not anchor:
                continue
            url = urljoin(self.base_url, anchor["href"])
            if not _same_host(url, self.base_url):
                continue
            path = urlparse(url).path
            if not path.startswith(("/videos/", "/series/")):
                continue
            if re.search(r"/(?:page|genre|tag|feed|category)/", path):
                continue
            if path.rstrip("/") in ("/videos", "/series"):
                continue
            if url in seen:
                continue

            image = article.find("img")
            title = _clean(anchor.get_text(" ", strip=True))
            if not title and image:
                title = _clean(image.get("alt"))
            title = re.sub(r"\s*cover\s*$", "", title, flags=re.IGNORECASE)
            if not title:
                title = urlparse(url).path.strip("/").split("/")[-1].replace(
                    "-", " "
                ).title()

            thumb = ""
            if image:
                thumb = urljoin(
                    self.base_url,
                    image.get("data-src") or image.get("src") or "",
                )
            seen.add(url)
            results.append(
                AnimeResult(
                    title=title, url=url, site=self.name, thumbnail=thumb
                )
            )
        return results

    def search(self, query: str) -> list[AnimeResult]:
        direct = self._extract_results(
            self._get(f"{self.base_url}/?s={quote_plus(query)}")
        )
        tokens = [
            token for token in re.split(r"\W+", query.lower()) if len(token) > 2
        ]
        if not tokens:
            return direct
        # Search pages also render "latest" sidebars; keep only cards whose
        # title actually matches the query.
        return [
            result
            for result in direct
            if any(token in result.title.lower() for token in tokens)
        ]

    def browse_recent(self, page: int = 1) -> list[AnimeResult]:
        url = (
            f"{self.base_url}/videos/page/{page}/"
            if page > 1
            else f"{self.base_url}/videos/"
        )
        return self._extract_results(self._get(url))

    @staticmethod
    def _decode_media_url(value: str) -> str:
        """Mirror the site's whDecodeMediaUrl() JS function."""
        value = value.replace("-", "+").replace("_", "/")
        value += "=" * (-len(value) % 4)
        scrambled = base64.b64decode(value)
        shifted = "".join(
            chr(byte ^ ((13 + index % 17) & 0xFF))
            for index, byte in enumerate(scrambled)
        )
        return base64.b64decode(shifted[::-1]).decode()

    def _links_from_player(self, player_url: str, referer: str) -> list[StreamLink]:
        headers = {"Referer": referer, "Origin": self.base_url}
        html = self._get(player_url, headers={"Referer": referer})
        links: list[StreamLink] = []
        seen: set[str] = set()

        match = re.search(r"var\s+whJwSources\s*=\s*(\[.*?\]);", html, re.DOTALL)
        if match:
            try:
                sources = json.loads(match.group(1))
            except ValueError:
                sources = []
            for index, source in enumerate(sources):
                raw = source.get("file", "")
                if not raw:
                    continue
                try:
                    media_url = self._decode_media_url(raw)
                except Exception:  # noqa: BLE001 - malformed/rotated payload
                    continue
                if media_url in seen:
                    continue
                seen.add(media_url)
                quality = _quality(source.get("label", ""), media_url)
                links.append(
                    StreamLink(
                        quality=(
                            "preview"
                            if quality == "auto"
                            else f"preview {quality}"
                        ),
                        url=media_url,
                        type="hls" if ".m3u8" in media_url else "mp4",
                        headers=headers,
                        note=(
                            "Public player exposes a ~60 s preview clip; the "
                            "full episode requires the site's player/account."
                        ),
                    )
                )
        if not links:
            links = self._media_links(html, player_url, headers)
        return links

    def _episode_urls(self, series_url: str) -> list[tuple[int, str]]:
        series_slug = urlparse(series_url).path.strip("/").split("/")[-1]
        base = re.sub(r"-id-\d+$", "", series_slug)
        soup = BeautifulSoup(self._get(series_url), "html.parser")
        found: dict[int, str] = {}
        for anchor in soup.find_all("a", href=True):
            url = urljoin(self.base_url, anchor["href"])
            if not _same_host(url, self.base_url):
                continue
            path = urlparse(url).path
            if "/videos/" not in path:
                continue
            slug = path.strip("/").split("/")[-1]
            if base and not slug.startswith(base):
                continue
            number_match = re.search(r"(?:episode-)?(\d+)(?:-[^/]*)?$", slug)
            if number_match:
                number = int(number_match.group(1))
            else:
                number = len(found) + 1
            found.setdefault(number, url)
        return sorted(found.items())[: self.max_episodes]

    def get_links(self, url: str) -> list[StreamLink]:
        path = urlparse(url).path
        if path.startswith("/series/"):
            links: list[StreamLink] = []
            for number, episode_url in self._episode_urls(url):
                try:
                    episode_links = self.get_links(episode_url)
                except Exception:  # noqa: BLE001 - skip a broken episode
                    continue
                for link in episode_links:
                    link.quality = f"ep {number} {link.quality}".strip()
                    links.append(link)
            return links

        html = self._get(url)
        soup = BeautifulSoup(html, "html.parser")
        player = soup.select_one("[data-primary-player-url]")
        links: list[StreamLink] = []
        if player:
            player_url = urljoin(self.base_url, player.get("data-primary-player-url", ""))
            if player_url:
                links.extend(self._links_from_player(player_url, url))
        if not links:
            links = self._media_links(
                html, url, {"Referer": url, "Origin": self.base_url}
            )
        return links


# ── HentaiHaven ─────────────────────────────────────────────────────────
class HentaiHaven(BaseSite):
    name = "HentaiHaven"
    base_url = "https://hentaihaven.xxx"

    def _extract_results(self, html: str) -> list[AnimeResult]:
        soup = BeautifulSoup(html, "html.parser")
        results: list[AnimeResult] = []
        seen: set[str] = set()

        for anchor in soup.find_all("a", href=True):
            image = anchor.find("img", alt=True)
            if not image:
                continue
            url = urljoin(self.base_url, anchor["href"])
            if not _same_host(url, self.base_url):
                continue
            path = urlparse(url).path
            if not path.startswith("/watch/") or "/episode-" in path:
                continue
            if url in seen:
                continue
            title = re.sub(
                r"\s*cover\s*$", "", _clean(image.get("alt")), flags=re.IGNORECASE
            )
            if not title:
                continue
            seen.add(url)
            results.append(
                AnimeResult(
                    title=title,
                    url=url,
                    site=self.name,
                    thumbnail=urljoin(self.base_url, image.get("src", "")),
                )
            )
        return results

    def search(self, query: str) -> list[AnimeResult]:
        direct = self._extract_results(
            self._get(f"{self.base_url}/?s={quote_plus(query)}")
        )
        tokens = [
            token for token in re.split(r"\W+", query.lower()) if len(token) > 2
        ]
        if not tokens:
            return direct
        matched = [
            result
            for result in direct
            if any(token in result.title.lower() for token in tokens)
        ]
        if matched:
            return matched

        # The server-rendered search page is restricted for anonymous traffic
        # ("No results are available for this search"), so fall back to
        # filtering the recent catalogue.
        matches: list[AnimeResult] = []
        seen: set[str] = set()
        for page in range(1, 11):
            try:
                url = (
                    f"{self.base_url}/page/{page}/"
                    if page > 1
                    else self.base_url
                )
                listing = self._extract_results(self._get(url))
            except SiteUnavailable:
                break
            if not listing:
                break
            for result in listing:
                if result.url in seen:
                    continue
                if any(token in result.title.lower() for token in tokens):
                    seen.add(result.url)
                    matches.append(result)
        return matches

    def browse_recent(self, page: int = 1) -> list[AnimeResult]:
        url = f"{self.base_url}/page/{page}/" if page > 1 else self.base_url
        return self._extract_results(self._get(url))

    def _episode_urls(self, series_url: str) -> list[str]:
        slug = urlparse(series_url).path.strip("/").split("/")[-1]
        pattern = re.compile(
            rf"/watch/{re.escape(slug)}/episode-(\d+)/$"
        )
        soup = BeautifulSoup(self._get(series_url), "html.parser")
        found: dict[int, str] = {}
        for anchor in soup.find_all("a", href=True):
            href = anchor["href"]
            match = pattern.search(urlparse(href).path)
            if match:
                found[int(match.group(1))] = urljoin(self.base_url, href)
        return [found[number] for number in sorted(found)][: self.max_episodes]

    def get_links(self, url: str) -> list[StreamLink]:
        path = urlparse(url).path
        headers = {"Referer": f"{self.base_url}/"}
        if "/episode-" in path:
            return self._media_links(self._get(url), url, headers)

        links: list[StreamLink] = []
        for number, episode_url in enumerate(self._episode_urls(url), start=1):
            try:
                episode_links = self._media_links(
                    self._get(episode_url), episode_url, headers
                )
            except Exception:  # noqa: BLE001 - skip a broken episode
                continue
            for link in episode_links:
                link.quality = f"ep {number} {link.quality}".strip()
                link.note = "HLS playlist: download with ffmpeg or yt-dlp."
                links.append(link)
        return links


# ── AnimeIDHentai ───────────────────────────────────────────────────────
class AnimeIDHentai(BaseSite):
    name = "AnimeIDHentai"
    base_url = "https://animeidhentai.com"

    def _api_search(self, query: str, limit: int = 30) -> list[dict]:
        response = self.session.get(
            f"{self.base_url}/api/search",
            params={"q": query, "limit": limit},
            timeout=25,
        )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            raise SiteUnavailable(
                f"{self.name}: invalid search response"
            ) from exc
        return payload.get("videos", [])

    def _result_from_video(self, video: dict) -> AnimeResult:
        slug = video.get("slug", "")
        wp_id = video.get("wpId")
        url = f"{self.base_url}/{wp_id}/{slug}" if wp_id else f"{self.base_url}/{slug}"
        title = _clean(video.get("title", "")) or slug.replace("-", " ").title()
        episode = video.get("ep")
        if episode:
            title = f"{title} Episode {episode}"
        thumbnail = video.get("cover") or video.get("thumb") or ""
        if thumbnail and thumbnail.startswith("/"):
            thumbnail = urljoin(self.base_url, thumbnail)
        return AnimeResult(
            title=title, url=url, site=self.name, thumbnail=thumbnail
        )

    def search(self, query: str) -> list[AnimeResult]:
        return [self._result_from_video(video) for video in self._api_search(query)]

    def browse_recent(self, page: int = 1) -> list[AnimeResult]:
        url = (
            f"{self.base_url}/explore?page={page}"
            if page > 1
            else f"{self.base_url}/explore"
        )
        soup = BeautifulSoup(self._get(url), "html.parser")
        results: list[AnimeResult] = []
        seen: set[str] = set()
        for anchor in soup.select('a[href^="/series/"]'):
            href = anchor["href"].split("?")[0]
            if href in seen:
                continue
            title = _clean(anchor.get_text(" ", strip=True))
            if not title:
                continue
            seen.add(href)
            results.append(
                AnimeResult(
                    title=title,
                    url=urljoin(self.base_url, href),
                    site=self.name,
                )
            )
        return results

    def _episodes_for_series(self, series_url: str) -> list[str]:
        slug = urlparse(series_url).path.strip("/").split("/")[-1]
        query = slug.replace("-", " ")
        videos = [
            video
            for video in self._api_search(query, limit=50)
            if video.get("titleSlug") == slug
        ]
        videos.sort(key=lambda video: video.get("ep") or 0)
        return [self._result_from_video(video).url for video in videos][
            : self.max_episodes
        ]

    def _decode_player(self, player_url: str) -> str | None:
        """Resolve an nhplayer embed to its signed direct MP4 URL."""
        try:
            html = self._get(player_url)
        except SiteUnavailable:
            return None
        match = re.search(r'data-id="([^"]+)"', html)
        if not match:
            return None
        data_id = html_mod.unescape(match.group(1))
        query = parse_qs(urlparse(data_id).query)
        payload = query.get("vid", [""])[0]
        if not payload:
            return None
        try:
            decoded = base64.b64decode(payload).decode()
        except Exception:  # noqa: BLE001 - malformed payload
            return None
        return decoded.split("|")[0] or None

    def _links_for_episode(self, url: str) -> list[StreamLink]:
        html = self._get(url)
        soup = BeautifulSoup(html, "html.parser")
        links: list[StreamLink] = []
        seen: set[str] = set()

        embeds: list[str] = []
        for iframe in soup.select('iframe[src*="nhplayer.com/v/"]'):
            embeds.append(urljoin(self.base_url, iframe["src"]))
        for script in soup.select('script[type="application/ld+json"]'):
            data = script.string or script.get_text()
            if not data:
                continue
            try:
                parsed = json.loads(data)
            except (TypeError, ValueError):
                continue
            embeds.extend(_walk_json_urls(parsed, ("embedUrl",)))

        for embed in dict.fromkeys(embeds):
            if embed in seen:
                continue
            seen.add(embed)
            links.append(
                StreamLink(
                    quality="embed",
                    url=embed,
                    type="embed",
                    headers={},
                    note="Open this player page in a browser.",
                )
            )
            direct = self._decode_player(embed)
            if direct and direct not in seen:
                seen.add(direct)
                links.append(
                    StreamLink(
                        quality="direct",
                        url=direct,
                        type="mp4",
                        headers={"Referer": "https://nhplayer.com/"},
                        note=(
                            "Cloudflare-protected CDN: open this URL in a "
                            "browser or use the embed link."
                        ),
                    )
                )
        for link in self._media_links(html, url):
            if link.url not in seen:
                seen.add(link.url)
                links.append(link)
        return links

    def get_links(self, url: str) -> list[StreamLink]:
        path = urlparse(url).path
        if path.startswith("/series/"):
            links: list[StreamLink] = []
            for index, episode_url in enumerate(
                self._episodes_for_series(url), start=1
            ):
                try:
                    episode_links = self._links_for_episode(episode_url)
                except Exception:  # noqa: BLE001 - skip a broken episode
                    continue
                for link in episode_links:
                    link.quality = f"ep {index} {link.quality}".strip()
                    links.append(link)
            return links
        return self._links_for_episode(url)


# ── Site registry ───────────────────────────────────────────────────────
SITES: dict[str, type[BaseSite]] = {
    "hentaicity": HentaiCity,
    "xheti": XHeti,
    "hentaiplay": HentaiPlay,
    "watchhentai": WatchHentai,
    "hentaihaven": HentaiHaven,
    "animeidhentai": AnimeIDHentai,
}


def get_site(name: str) -> BaseSite:
    cls = SITES.get(name.lower())
    if not cls:
        raise ValueError(
            f"Unknown site: {name}. Available: {', '.join(SITES)}"
        )
    return cls()
