"""animeheaven.me scraper.

Flow
----
1. ``GET /search.php?s=<q>``            -> ``.similarimg`` cards
2. ``GET /anime.php?<id>``              -> episode list (``a[onclick^=gatea]``)
3. ``GET /gate.php`` + ``key`` cookie   -> ``<source src=...>`` direct MP4 mirrors

Everything is plain server-rendered HTML; the only trick is that the
episode is selected through a ``key`` cookie rather than a query string.
"""

from __future__ import annotations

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

BASE = "https://animeheaven.me"
_ID_RE = re.compile(r"anime\.php\?([A-Za-z0-9]+)")


class AnimeHeavenScraper(BaseScraper):
    site = "animeheaven"
    base = BASE

    def make_fetcher(self) -> Fetcher:
        return Fetcher(BASE, site=self.site, headers={"Referer": f"{BASE}/"})

    # ------------------------------------------------------------------ search
    async def search(self, query: str, page: int = 1) -> list[SearchResult]:
        soup = await self.fetch.get_soup(
            "/search.php", params={"s": query}, headers={"Referer": f"{BASE}/"}
        )

        results: list[SearchResult] = []
        seen: set[str] = set()
        for card in soup.select("div.similarimg"):
            link = card.select_one("a[href^='anime.php?']")
            if link is None:
                continue
            match = _ID_RE.search(link.get("href", ""))
            if not match:
                continue
            anime_id = match.group(1)
            if anime_id in seen:
                continue
            seen.add(anime_id)

            name_el = card.select_one(".similarname a") or link
            img = card.select_one("img.coverimg") or card.select_one("img")
            results.append(
                SearchResult(
                    site=self.site,
                    title=_clean(name_el.get_text()),
                    slug=anime_id,
                    url=f"{BASE}/anime.php?{anime_id}",
                    poster=urljoin(BASE + "/", img.get("src")) if img and img.get("src") else None,
                )
            )
        return results

    # ------------------------------------------------------------------- anime
    async def anime(self, slug: str) -> AnimeDetail:
        anime_id = _normalise_slug(slug)
        page_url = f"{BASE}/anime.php?{anime_id}"
        soup = await self.fetch.get_soup(page_url)

        title = _first_text(soup, "div.infodetails div.linetitle") or _meta_title(soup)
        poster = None
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            poster = og["content"]
        else:
            img = soup.select_one("img.coverimg") or soup.select_one("div.thumb img")
            if img and img.get("src"):
                poster = urljoin(BASE + "/", img["src"])

        genres = [
            _clean(a.get_text())
            for a in soup.select("a[href^='tags.php?tag=']")
        ]

        episodes: list[Episode] = []
        for anchor in soup.select("a[onclick^='gatea']"):
            ep_id = anchor.get("id") or _id_from_onclick(anchor.get("onclick", ""))
            if not ep_id:
                continue
            num_el = anchor.select_one(".watch2")
            number = _clean(num_el.get_text()) if num_el else str(len(episodes) + 1)
            episodes.append(
                Episode(number=number, title=None, id=ep_id, url=f"{BASE}/gate.php")
            )

        status = None
        year = None
        info = soup.select_one("div.infoyear")
        if info:
            text = _clean(info.get_text(" "))
            year_match = re.search(r"Year:\s*(\d{4}(?:-\d{4})?)", text)
            if year_match:
                year = year_match.group(1)

        return AnimeDetail(
            site=self.site,
            title=title or anime_id,
            slug=anime_id,
            url=page_url,
            poster=poster,
            synopsis=None,
            genres=[g for g in genres if g],
            status=status,
            type="tv",
            year=year,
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
        anime_id = _normalise_slug(slug)
        if not episode_id:
            episode_id = await self._find_episode_id(anime_id, episode)
        if not episode_id:
            raise ScraperError(
                f"episode {episode!r} not found for {anime_id!r}",
                site=self.site,
                url=f"{BASE}/anime.php?{anime_id}",
            )

        resp = await self.fetch.get(
            "/gate.php",
            cookies={"key": episode_id},
            headers={"Referer": f"{BASE}/anime.php?{anime_id}"},
        )
        soup = BeautifulSoup(resp.text, "lxml")

        result = LinksResult(site=self.site, slug=anime_id, episode=str(episode))

        seen: set[str] = set()
        for index, source in enumerate(soup.select("source[src]")):
            url = source.get("src")
            if not url or url in seen:
                continue
            seen.add(url)
            # animeheaven rotates CDN subdomains (cy/ct/ck/ax/...); the first
            # few entries are the live mirrors, later ones are error fallbacks.
            if "error" in url:
                continue
            label = f"mirror {index + 1}"
            result.streams.append(
                MediaLink(
                    server="animeheaven",
                    url=url,
                    kind="stream",
                    type="mp4",
                    label=label,
                    headers={"Referer": f"{BASE}/"},
                )
            )
            result.downloads.append(
                MediaLink(
                    server="animeheaven",
                    url=url,
                    kind="download",
                    type="mp4",
                    label=label,
                    headers={"Referer": f"{BASE}/"},
                )
            )
        return result

    # ------------------------------------------------------------- helpers
    async def _find_episode_id(self, anime_id: str, episode: str) -> Optional[str]:
        soup = await self.fetch.get_soup(f"{BASE}/anime.php?{anime_id}")
        wanted = _episode_key(episode)
        for anchor in soup.select("a[onclick^='gatea']"):
            num_el = anchor.select_one(".watch2")
            if num_el and _episode_key(num_el.get_text()) == wanted:
                return anchor.get("id") or _id_from_onclick(anchor.get("onclick", ""))
        return None


def _normalise_slug(slug: str) -> str:
    match = _ID_RE.search(slug)
    return match.group(1) if match else slug.strip()


def _episode_key(value: str) -> str:
    text = str(value).strip()
    try:
        return str(int(float(text)))
    except ValueError:
        return text


def _id_from_onclick(onclick: str) -> Optional[str]:
    match = re.search(r"([a-f0-9]{16,})", onclick)
    return match.group(1) if match else None


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _first_text(soup: BeautifulSoup, selector: str) -> Optional[str]:
    el = soup.select_one(selector)
    return _clean(el.get_text()) if el else None


def _meta_title(soup: BeautifulSoup) -> Optional[str]:
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        return _clean(og["content"])
    if soup.title:
        return _clean(soup.title.get_text().split("|")[0])
    return None
