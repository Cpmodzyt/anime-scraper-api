"""animefreak.it.com scraper.

Three quirks make this site harder than the other two:

1. **Cloudflare managed challenge.** Every request except ``/`` and ``/home``
   is challenged unless a ``Referer`` header is present. We always send one.
2. **Signed AJAX.** The site appends a ``_=<signature>`` parameter computed
   from the page's ``data-ts`` attribute. The server does *not* validate it,
   so we simply omit it.
3. **Two-hop player indirection.** ``/ajax/episode/info`` returns an
   ``echovideo.ru`` embed, which wraps a ``megaplay.buzz`` iframe, whose
   ``/stream/getSources`` payload is AES-256-CBC encrypted. Decrypting it
   yields the real ``master.m3u8``.

Flow
----
1. ``GET /search?keyword=<q>&page=<n>``            -> ``.film-list .item`` cards
2. ``GET /anime/<slug>``                           -> metadata
   ``GET /ajax/film/sv?id=<slug>``                 -> episodes + server tabs
3. ``GET /ajax/episode/info?epr=<slug>/<ep>/<srv>``-> embed target
   -> resolve embed -> ``master.m3u8``
"""

from __future__ import annotations

import base64
import re
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..http import Fetcher, ScraperError
from ..models import (
    AnimeDetail,
    Episode,
    LinksResult,
    MediaLink,
    SearchResult,
    Server,
    sort_episodes,
)
from .base import BaseScraper

BASE = "https://animefreak.it.com"
HOME = f"{BASE}/home"
MEGAPLAY = "https://megaplay.buzz"

# Key/IV shipped in megaplay's own front-end (lib/app.main.js).
MEGAPLAY_AES_KEY = "i?LMTAx0Q6,:}50U"
MEGAPLAY_AES_IV = "W0;27ToaUpl_P%'c"

_ANIME_RE = re.compile(r"^/anime/([^/]+)")
_EP_RE = re.compile(r"Ep\s*([0-9]+(?:\.[0-9]+)?|sp[0-9]+|[a-z]+)", re.I)


class AnimeFreakScraper(BaseScraper):
    site = "animefreak"
    base = BASE

    def make_fetcher(self) -> Fetcher:
        return Fetcher(BASE, site=self.site, headers={"Referer": HOME})

    # ------------------------------------------------------------------ search
    async def search(self, query: str, page: int = 1) -> list[SearchResult]:
        soup = await self.fetch.get_soup("/search", params={"keyword": query, "page": page})

        results: list[SearchResult] = []
        for item in soup.select(".film-list .item"):
            link = item.select_one("a.name") or item.select_one("a.poster[href]")
            if link is None:
                continue
            href = link.get("href", "")
            match = _ANIME_RE.match(href)
            if not match:
                continue
            slug = match.group(1)

            name_el = item.select_one("a.name")
            title = _clean(name_el.get_text()) if name_el else slug
            if not title:
                continue

            poster = None
            img = item.select_one("img")
            if img is not None:
                src = img.get("data-src") or img.get("src")
                if src:
                    poster = urljoin(BASE + "/", src)

            audio = None
            badge = item.select_one(".status span.sub, .status span.dub")
            if badge is not None:
                text = _clean(badge.get_text()).lower()
                audio = text if text in ("sub", "dub") else None

            latest = None
            ep_el = item.select_one(".status .ep")
            if ep_el is not None:
                ep_match = _EP_RE.search(_clean(ep_el.get_text()))
                latest = ep_match.group(1) if ep_match else _clean(ep_el.get_text())

            results.append(
                SearchResult(
                    site=self.site,
                    title=title,
                    slug=slug,
                    url=f"{BASE}/anime/{slug}",
                    poster=poster,
                    latest_episode=latest,
                    audio=audio,
                )
            )
        return results

    # ------------------------------------------------------------------- anime
    async def anime(self, slug: str) -> AnimeDetail:
        series = _normalise_slug(slug)
        page_url = f"{BASE}/anime/{series}"
        soup = await self.fetch.get_soup(page_url)

        info = soup.select_one(".widget.info") or soup

        title = _first_text(info, "h2.title") or _first_text(info, "h1") or series
        synopsis = _first_text(info, "div.desc")

        genres = [_clean(a.get_text()) for a in info.select("a[href^='/genere/']")]

        meta = _parse_meta(info)
        poster = None
        img = info.select_one("div.thumb img")
        if img is not None:
            src = img.get("data-src") or img.get("src")
            if src:
                poster = urljoin(BASE + "/", src)

        detail = AnimeDetail(
            site=self.site,
            title=title,
            slug=series,
            url=page_url,
            poster=poster,
            synopsis=synopsis,
            genres=[g for g in genres if g],
            status=meta.get("Status"),
            type=meta.get("Type"),
            year=meta.get("Released"),
        )

        # Episodes + server tabs come from the AJAX widget payload.
        try:
            detail.episodes, detail.servers = await self._episodes_and_servers(series)
        except ScraperError:
            pass

        if not detail.episodes:
            # Fall back to whatever the static page exposes (movies/specials).
            detail.episodes = _episodes_from_page(soup, series)

        detail.episodes = sort_episodes(detail.episodes)
        return detail

    async def _episodes_and_servers(self, series: str) -> tuple[list[Episode], list[Server]]:
        payload = await self.fetch.get_json("/ajax/film/sv", params={"id": series})
        html = payload.get("html") or ""
        if not html:
            return [], []
        soup = BeautifulSoup(html, "lxml")

        episodes: list[Episode] = []
        for anchor in soup.select("ul.episodes li a[data-id]"):
            data_id = anchor.get("data-id", "")
            number = _clean(anchor.get_text())
            if not number:
                continue
            tip = anchor.get("data-original-title") or ""
            released = None
            tip_lines = [ln.strip() for ln in tip.splitlines() if ln.strip()]
            if tip_lines and re.match(r"^\d{4}-\d{2}-\d{2}$", tip_lines[-1]):
                released = tip_lines.pop()
            episodes.append(
                Episode(
                    number=number,
                    title=_clean(" - ".join(tip_lines)) or None,
                    id=data_id,
                    url=f"{BASE}/anime/{data_id}",
                    released=released,
                    filler="Blink" in tip or "filler" in (anchor.get("class") or []),
                )
            )

        # De-duplicate while preserving order (each range <ul> repeats nothing,
        # but the mass container can be nested).
        seen: set[str] = set()
        unique: list[Episode] = []
        for ep in episodes:
            key = ep.id or ep.number
            if key in seen:
                continue
            seen.add(key)
            unique.append(ep)

        servers: list[Server] = []
        for tab in soup.select("span.tab[data-name]"):
            sid = tab.get("data-name", "")
            if not sid:
                continue
            label = _clean(tab.get_text()) or f"server {sid}"
            hint = tab.get("data-original-title") or ""
            servers.append(
                Server(
                    id=sid,
                    name=label,
                    kind="hls" if "HLS" in hint else "embed",
                    has_download="Download" in hint,
                )
            )
        return unique, servers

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
        series = _normalise_slug(slug)
        ep = str(episode)
        result = LinksResult(site=self.site, slug=series, episode=ep)

        # Resolve the available server tabs once, so we can both pick ids and
        # label the results with the site's own server names.
        labels: dict[str, str] = {}
        try:
            _, servers = await self._episodes_and_servers(series)
            labels = {s.id: s.name for s in servers}
        except ScraperError:
            pass

        server_ids = [server] if server else list(labels) or ["0"]

        for sid in server_ids:
            label = labels.get(sid, f"server {sid}")
            try:
                payload = await self.fetch.get_json(
                    "/ajax/episode/info",
                    params={"epr": f"{series}/{ep}/{sid}", "ts": ep},
                    headers={"Referer": f"{BASE}/anime/{series}/episode/{ep}"},
                )
            except ScraperError:
                continue

            target = payload.get("target")
            if not target:
                continue

            streams, downloads, _ = await self._resolve_target(target, series, ep, label)
            result.streams.extend(streams)
            result.downloads.extend(downloads)

        result.streams = _dedupe(result.streams)
        result.downloads = _dedupe(result.downloads)

        if not result.streams:
            href = episode_url or f"{BASE}/anime/{series}/episode/{ep}"
            raise ScraperError("no playable source found", site=self.site, url=href)
        return result

    # --------------------------------------------------------- embed resolution
    async def _resolve_target(
        self, target: str, series: str, ep: str, label: str
    ) -> tuple[list[MediaLink], list[MediaLink], Optional[str]]:
        """Follow target -> embed -> megaplay -> decrypted m3u8."""

        streams: list[MediaLink] = []
        downloads: list[MediaLink] = []

        direct = _as_direct_media(target)
        if direct is not None:
            direct.label = label
            direct.server = label
            streams.append(direct)
            downloads.append(_as_download(direct))

        # One level of iframe indirection (echovideo.ru -> megaplay.buzz).
        embed_url = target
        name = None
        try:
            soup = await self.fetch.get_soup(target, headers={"Referer": f"{BASE}/"})
            frame = soup.find("iframe", src=True)
            if frame:
                embed_url = urljoin(target, frame["src"])
        except ScraperError:
            return streams, downloads, name

        if "megaplay." in embed_url:
            file_url, _ = await self._megaplay(embed_url)
            if file_url:
                streams.append(
                    MediaLink(
                        server=label,
                        url=file_url,
                        kind="stream",
                        type="hls",
                        label=label,
                        headers={"Referer": f"{MEGAPLAY}/"},
                    )
                )
                downloads.append(
                    MediaLink(
                        server=label,
                        url=file_url,
                        kind="download",
                        type="hls",
                        label=label,
                        headers={"Referer": f"{MEGAPLAY}/"},
                    )
                )
            return streams, downloads, name

        # echovideo.ru player: the iframe src is empty and the source is
        # fetched by /hs/getSources.  Reproduce that two-step lookup.
        if "echovideo." in target:
            hs_links = await self._echovideo(target, soup, label)
            if hs_links:
                streams.extend(hs_links)
                downloads.extend(_as_download(link) for link in hs_links)
                return streams, downloads, name

        if not streams:
            streams.append(
                MediaLink(
                    server=label,
                    url=embed_url,
                    kind="stream",
                    type="embed",
                    label=label,
                    headers={"Referer": f"{BASE}/"},
                )
            )
        return streams, downloads, name

    async def _echovideo(
        self, target: str, soup: BeautifulSoup, label: str
    ) -> list[MediaLink]:
        """Resolve an echovideo.ru embed through /hs/getSources."""
        match = re.search(r"zrpart2\s*=\s*'([^']+)'", str(soup))
        if not match:
            return []
        parsed = urlparse(target)
        base = f"{parsed.scheme}://{parsed.netloc}"
        hs_url = f"{base}/hs/{match.group(1)}"
        try:
            page = await self.fetch.get_prefix(
                hs_url, limit=8192, headers={"Referer": target}
            )
            ids = re.findall(r"[a-f0-9]{90,}", page)
            if not ids:
                return []
            payload = await self.fetch.get_json(
                f"{base}/hs/getSources",
                params={"id": ids[0]},
                headers={
                    "Referer": hs_url,
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
        except ScraperError:
            return []
        file_url = payload.get("sources") or payload.get("file")
        if not file_url:
            return []
        return [
            MediaLink(
                server=label,
                url=file_url,
                kind="stream",
                type="hls",
                label=label,
                headers={"Referer": hs_url},
            )
        ]

    async def _megaplay(self, embed_url: str) -> tuple[Optional[str], Optional[str]]:
        """Resolve a megaplay embed page to its decrypted ``master.m3u8``."""

        try:
            soup = await self.fetch.get_soup(embed_url, headers={"Referer": f"{BASE}/"})
        except ScraperError:
            return None, None

        name = _clean(soup.title.get_text()) if soup.title else None
        player = soup.select_one("#megaplay-player[data-id]")
        if player is None:
            return None, name
        media_id = player.get("data-id")

        try:
            payload = await self.fetch.get_json(
                f"{MEGAPLAY}/stream/getSources",
                params={"id": media_id},
                headers={"Referer": embed_url, "X-Requested-With": "XMLHttpRequest"},
            )
        except ScraperError:
            return None, name

        enc = payload.get("enc")
        if not enc:
            # Unencrypted payload: the file sits at the top level.
            return payload.get("file") or payload.get("url"), name

        raw = _decrypt_megaplay(enc)
        if raw is None:
            return None, name
        return raw.get("file") or raw.get("url"), name


# --------------------------------------------------------------------- helpers
def _decrypt_megaplay(enc: str) -> Optional[dict[str, Any]]:
    """AES-256-CBC decrypt megaplay's ``enc`` blob (mirrors their JS)."""

    import json

    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    def pad(value: str, size: int) -> bytes:
        data = value.encode()[:size]
        return data + b"\x00" * (size - len(data))

    try:
        blob = enc.replace("-", "+").replace("_", "/")
        blob += "=" * (-len(blob) % 4)
        ciphertext = base64.b64decode(blob)

        decryptor = Cipher(
            algorithms.AES(pad(MEGAPLAY_AES_KEY, 32)),
            modes.CBC(pad(MEGAPLAY_AES_IV, 16)),
        ).decryptor()
        plain = decryptor.update(ciphertext) + decryptor.finalize()
    except Exception:
        return None

    # The payload is PKCS#7 padded; strip it before parsing as JSON.
    if plain:
        last = plain[-1]
        if 1 <= last <= 16 and plain.endswith(bytes([last]) * last):
            plain = plain[:-last]

    text = plain.decode("utf-8", "replace").strip("\x00 \t\r\n")
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _as_direct_media(url: str) -> Optional[MediaLink]:
    lower = url.lower()
    if ".m3u8" in lower:
        return MediaLink(server="direct", url=url, kind="stream", type="hls", label="direct")
    if ".mp4" in lower:
        return MediaLink(
            server="direct", url=url, kind="stream", type="mp4", label="direct",
            headers={"Referer": f"{BASE}/"},
        )
    return None


def _dedupe(links: list[MediaLink]) -> list[MediaLink]:
    """Keep only the first link seen for each URL."""
    seen: set[str] = set()
    out: list[MediaLink] = []
    for link in links:
        if link.url in seen:
            continue
        seen.add(link.url)
        out.append(link)
    return out


def _as_download(link: MediaLink) -> MediaLink:
    return MediaLink(
        server=link.server,
        url=link.url,
        kind="download",
        type=link.type,
        quality=link.quality,
        label=link.label,
        headers=dict(link.headers),
    )


def _episodes_from_page(soup: BeautifulSoup, series: str) -> list[Episode]:
    episodes: list[Episode] = []
    for anchor in soup.select("a[href*='/episode/']"):
        href = anchor.get("href", "")
        match = re.search(r"/episode/([^/?#]+)", href)
        if not match:
            continue
        episodes.append(
            Episode(number=match.group(1), id=f"{series}/{match.group(1)}", url=urljoin(BASE, href))
        )
    seen: set[str] = set()
    unique: list[Episode] = []
    for ep in episodes:
        if ep.number in seen:
            continue
        seen.add(ep.number)
        unique.append(ep)
    return unique


def _parse_meta(scope: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for dl in scope.select("dl.meta"):
        for dt in dl.find_all("dt"):
            dd = dt.find_next_sibling("dd")
            if dd is not None:
                out[_clean(dt.get_text()).rstrip(":")] = _clean(dd.get_text())
    return out


def _normalise_slug(slug: str) -> str:
    slug = slug.strip()
    match = _ANIME_RE.match(slug)
    if match:
        return match.group(1)
    if slug.startswith(f"{BASE}/anime/"):
        return slug[len(f"{BASE}/anime/"):].split("/")[0]
    return slug.strip("/")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _first_text(soup: Any, selector: str) -> Optional[str]:
    el = soup.select_one(selector)
    return _clean(el.get_text()) if el else None
