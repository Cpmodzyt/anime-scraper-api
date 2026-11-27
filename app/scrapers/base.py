"""Base class every site scraper implements."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from typing import Optional

from ..http import Fetcher
from ..models import AnimeDetail, LinksResult, SearchResult


class BaseScraper(ABC):
    """Contract for a single anime site.

    Each concrete scraper owns its own :class:`Fetcher` so per-site
    headers (notably ``Referer``) stay isolated.
    """

    site: str = ""
    base: str = ""

    def __init__(self) -> None:
        self._fetcher: Optional[Fetcher] = None
        self._loop: object | None = None

    @property
    def fetch(self) -> Fetcher:
        # Scrapers are cached process-wide, but curl_cffi's AsyncSession is
        # bound to the event loop that created it.  Serverless platforms and
        # test clients can run handlers on different loops, so rebuild the
        # session when the loop changes instead of reusing a closed one.
        try:
            loop: object | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if self._fetcher is not None and loop is not self._loop:
            self._fetcher = None
        if self._fetcher is None:
            self._fetcher = self.make_fetcher()
            self._loop = loop
        return self._fetcher

    @abstractmethod
    def make_fetcher(self) -> Fetcher:
        """Build the HTTP client for this site."""

    @abstractmethod
    async def search(self, query: str, page: int = 1) -> list[SearchResult]:
        """Search the site."""

    @abstractmethod
    async def anime(self, slug: str) -> AnimeDetail:
        """Series details + episode list."""

    @abstractmethod
    async def links(
        self,
        slug: str,
        episode: str,
        *,
        server: Optional[str] = None,
        episode_id: Optional[str] = None,
        episode_url: Optional[str] = None,
    ) -> LinksResult:
        """Resolve stream and download links for one episode."""

    async def aclose(self) -> None:
        if self._fetcher is not None:
            try:
                await self._fetcher.aclose()
            except Exception:  # noqa: BLE001 - loop may already be closed
                pass
            self._fetcher = None
            self._loop = None
