"""animepahe.ch scraper.

Note: this is the WordPress/"dramastream" front-end that markets itself as
Animepahe, not the original Laravel app. It is fully server-rendered.

Flow
----
1. ``GET /?s=<q>``              -> ``li .imgseries / .leftseries`` cards
2. ``GET /series/<slug>/``      -> ``.eplister ul li`` episode rows
3. ``GET /<slug>-episode-N-...``-> player iframes (stream) + ``.dlbox`` rows (download)
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..http import Fetcher, ScraperError
from ..models import (
    AnimeDetail,
    Episode,
    LinksResult,
    MediaLink,
    SearchResult,
    sort_episodes,
)
from .base import BaseScraper

BASE = "https://animepahe.ch"
_SERIES_RE = re.compile(r"/series/([^/]+)/")


class AnimePaheScraper(BaseScraper):
    site = "animepahe"
    base = BASE

    def make_fetcher(self) -> Fetcher:
        return Fetcher(BASE, site=self.site, headers={"Referer": f"{BASE}/"})

    # ------------------------------------------------------------------ search
    async def search(self, query: str, page: int = 1) -> list[SearchResult]:
        soup = await self.fetch.get_soup("/", params={"s": query})

        results: list[SearchResult] = []
        seen: set[str] = set()
        for link in soup.select("a.series[href*='/series/']"):
            match = _SERIES_RE.search(link.get("href", ""))
            if not match:
                continue
            slug = match.group(1)
            if slug in seen:
                continue
            title = _clean(link.get_text())
            if not title:
                continue
            seen.add(slug)

            card = link.find_parent("li")
            poster = None
            if card is not None:
                img = card.select_one("img")
                if img and img.get("src"):
                    poster = urljoin(BASE + "/", img["src"])

            results.append(
                SearchResult(
                    site=self.site,
                    title=title,
                    slug=slug,
                    url=f"{BASE}/series/{slug}/",
                    poster=poster,
                    latest_episode=(card.select_one("div.ctr").get_text().strip()
                                    if card is not None and card.select_one("div.ctr") else None),
                )
            )
        return results

    # ------------------------------------------------------------------- anime
    async def anime(self, slug: str) -> AnimeDetail:
        series_slug = _normalise_slug(slug)
        page_url = f"{BASE}/series/{series_slug}/"
        soup = await self.fetch.get_soup(page_url)

        title = _first_text(soup, "h1.entry-title") or _first_text(soup, "h1") or series_slug
        poster = None
        img = soup.select_one("img.ts-post-image") or soup.select_one("div.thumb img")
        if img and img.get("src"):
            poster = urljoin(BASE + "/", img["src"])

        genres = [_clean(a.get_text()) for a in soup.select("a[href*='/genres/']")]

        synopsis = _first_text(soup, "div[itemprop='description'] p") or _first_text(
            soup, ".entry-content p"
        )

        episodes: list[Episode] = []
        for row in soup.select(".eplister ul li"):
            link = row.select_one("a[href]")
            if link is None:
                continue
            num_el = row.select_one(".epl-num") or row.select_one("span")
            title_el = row.select_one(".epl-title")
            date_el = row.select_one(".epl-date")
            number = _clean(num_el.get_text()) if num_el else str(len(episodes) + 1)
            episodes.append(
                Episode(
                    number=number,
                    title=_clean(title_el.get_text()) if title_el else None,
                    url=link["href"],
                    released=_clean(date_el.get_text()) if date_el else None,
                )
            )

        return AnimeDetail(
            site=self.site,
            title=title,
            slug=series_slug,
            url=page_url,
            poster=poster,
            synopsis=synopsis,
            genres=_dedupe(genres),
            type="tv",
            episodes=sort_episodes(episodes),
        )

    # ------------------------------------------------------------------- links
    async def links(
        self,
        slug: str,
        episode: str,
        *,
        server: Optional[str] = None,
        episode_id: Optional[str] = None,
        episode_url: Optional[str] = None,
    ) -> LinksResult:
        series_slug = _normalise_slug(slug)
        url = await self._resolve_episode_url(series_slug, episode, episode_url)
        if not url:
            raise ScraperError(
                f"episode {episode!r} not available for {series_slug!r} "
                "(the site only caches recent episodes for long-running series)",
                site=self.site,
                status=404,
            )

        soup = await self.fetch.get_soup(url)
        result = LinksResult(site=self.site, slug=series_slug, episode=str(episode))

        # ---- streams: player <iframe> plus every base64-encoded mirror ----
        seen: set[str] = set()

        def add_stream(src: str, label: str) -> None:
            if not src or src in seen:
                return
            seen.add(src)
            result.streams.append(
                MediaLink(
                    server=label,
                    url=src,
                    kind="stream",
                    type="embed",
                    label=label,
                    headers={"Referer": f"{BASE}/"},
                )
            )

        active = soup.select_one("div[itemprop='video'] iframe") or soup.select_one(
            "div.player-content iframe"
        )
        if active and active.get("src"):
            add_stream(active["src"], "default")

        for index, span in enumerate(soup.select("span.gov-the-embed")):
            onclick = span.get("onclick", "")
            decoded = _decode_putmi(onclick)
            if not decoded:
                continue
            inner = BeautifulSoup(decoded, "lxml")
            frame = inner.find("iframe")
            if frame and frame.get("src"):
                label = _clean(span.get_text()) or f"mirror {index + 1}"
                add_stream(frame["src"], label)

        # ---- downloads: the "Server / Quality / Links" table ----
        for row in soup.select(".dlbox ul li"):
            if "head" in (row.get("class") or []):
                continue
            link = row.select_one("span.e a[href]") or row.select_one("a[href]")
            if link is None or not link.get("href"):
                continue
            server_el = row.select_one("span.q b") or row.select_one("span.q")
            quality_el = row.select_one("span.w")
            name = _clean(server_el.get_text()) if server_el else "download"
            result.downloads.append(
                MediaLink(
                    server=name,
                    url=link["href"],
                    kind="download",
                    type="external",
                    quality=_clean(quality_el.get_text()) if quality_el else None,
                    label=name,
                    headers={"Referer": f"{BASE}/"},
                )
            )

        # The site keeps dead mirror rows around; drop the ones that 404.
        # Probed with the site's own fetcher (async curl_cffi, correct Referer).
        # 404/410 are definitive; any other problem keeps the mirror usable.
        alive = []
        for link in result.streams:
            if link.type not in ("embed", "external"):
                alive.append(link)
                continue
            try:
                # Fetcher._request takes no extra kwargs; a plain GET is
                # enough (these mirrors are small HTML pages).
                probe = await self.fetch.get(link.url)
                if probe.status_code in (404, 410):
                    continue
            except ScraperError as exc:
                if exc.status in (404, 410):
                    continue
            except Exception:  # noqa: BLE001 - unknown stays usable
                pass
            alive.append(link)
        result.streams = alive
        return result

    async def _resolve_episode_url(
        self, series_slug: str, episode: str, episode_url: Optional[str]
    ) -> Optional[str]:
        """Find the episode page URL.

        Preferred order: caller-supplied URL, the series listing, then a
        guessed permalink (the theme uses ``<series>-episode-<n>-...``).
        """

        if episode_url:
            return episode_url

        found = await self._find_episode_url(series_slug, episode)
        if found:
            return found

        for guess in _guess_episode_urls(series_slug, episode):
            if await self._page_exists(guess):
                return guess
        return None

    async def _page_exists(self, url: str) -> bool:
        """True when a guessed permalink is a real episode page.

        Non-existent permalinks silently redirect to the homepage, so we
        verify the response actually carries a player/download table.
        """

        try:
            soup = await self.fetch.get_soup(url)
        except ScraperError:
            return False
        if soup.select_one(".dlbox, span.gov-the-embed, div[itemprop='video']"):
            return True
        return False

    async def _find_episode_url(self, series_slug: str, episode: str) -> Optional[str]:
        wanted = _episode_key(episode)
        soup = await self.fetch.get_soup(f"{BASE}/series/{series_slug}/")
        for row in soup.select(".eplister ul li"):
            num_el = row.select_one(".epl-num")
            link = row.select_one("a[href]")
            if num_el is not None and link is not None:
                if _episode_key(num_el.get_text()) == wanted:
                    return link["href"]
        return None


def _guess_episode_urls(series_slug: str, episode: str) -> list[str]:
    """Plausible permalinks for an episode page on this theme."""

    number = str(episode).strip()
    return [
        f"{BASE}/{series_slug}-episode-{number}-english-subbed/",
        f"{BASE}/{series_slug}-episode-{number}/",
        f"{BASE}/{series_slug}-dub-episode-{number}/",
    ]


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _normalise_slug(slug: str) -> str:
    match = _SERIES_RE.search(slug)
    if match:
        return match.group(1)
    return slug.strip().strip("/")


def _episode_key(value: str) -> str:
    text = str(value).strip()
    try:
        return str(int(float(text)))
    except ValueError:
        return text


def _decode_putmi(onclick: str) -> Optional[str]:
    """``onclick="putMi(this, '<base64 html>')"`` -> decoded HTML."""

    match = re.search(r"putMi\s*\(\s*this\s*,\s*['\"]([^'\"]+)['\"]", onclick)
    if not match:
        return None
    payload = match.group(1)
    try:
        raw = base64.b64decode(payload + "=" * (-len(payload) % 4))
        return raw.decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        return None


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _first_text(soup: BeautifulSoup, selector: str) -> Optional[str]:
    el = soup.select_one(selector)
    return _clean(el.get_text()) if el else None
