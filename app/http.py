"""Shared, retrying async HTTP client built on curl_cffi.

curl_cffi impersonates a real browser's TLS/JA3 fingerprint, which is what
lets us past Cloudflare's managed challenge on the sites that use it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from curl_cffi.requests import AsyncSession

log = logging.getLogger("anime-api.http")

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_UA,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
}


class ScraperError(RuntimeError):
    """Raised when a site returns something we cannot use."""

    def __init__(self, message: str, *, site: str = "", url: str = "", status: int = 0):
        super().__init__(message)
        self.site = site
        self.url = url
        self.status = status


class Fetcher:
    """Thin async wrapper around an ``AsyncSession`` bound to one site."""

    def __init__(
        self,
        base_url: str,
        *,
        site: str = "",
        headers: Optional[dict[str, str]] = None,
        impersonate: str = "chrome",
        timeout: int = 30,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.site = site
        self._session = AsyncSession(
            impersonate=impersonate,
            timeout=timeout,
            headers={**DEFAULT_HEADERS, **(headers or {})},
            allow_redirects=True,
        )

    async def aclose(self) -> None:
        try:
            await self._session.close()
        except Exception:  # pragma: no cover - best effort cleanup
            pass

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        data: Optional[Any] = None,
        headers: Optional[dict[str, str]] = None,
        cookies: Optional[dict[str, str]] = None,
        retries: int = 3,
    ):
        last: Optional[Exception] = None
        for attempt in range(1, retries + 1):
            try:
                resp = await self._session.request(
                    method,
                    url,
                    params=params,
                    data=data,
                    headers=headers,
                    cookies=cookies,
                )
            except Exception as exc:  # network / TLS failure
                last = exc
                log.warning("[%s] %s failed (attempt %d): %s", self.site, url, attempt, exc)
                await asyncio.sleep(0.5 * attempt)
                continue

            status = resp.status_code
            text = resp.text or ""

            # Cloudflare's interstitial shows up as 403/503 with this marker.
            if status in (403, 503) and "Just a moment" in text:
                last = ScraperError(
                    "blocked by Cloudflare challenge", site=self.site, url=url, status=status
                )
                log.warning("[%s] blocked (attempt %d) %s", self.site, attempt, url)
                await asyncio.sleep(1.0 * attempt)
                continue

            if status >= 400:
                last = ScraperError(
                    f"HTTP {status}", site=self.site, url=url, status=status
                )
                # 404 is definitive, do not retry it.
                if status == 404:
                    raise last
                await asyncio.sleep(0.4 * attempt)
                continue

            return resp

        assert last is not None
        raise last

    async def get(self, url: str, **kwargs):
        if not url.startswith("http"):
            url = f"{self.base_url}{url}"
        return await self._request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs):
        if not url.startswith("http"):
            url = f"{self.base_url}{url}"
        return await self._request("POST", url, **kwargs)

    async def get_text(self, url: str, **kwargs) -> str:
        resp = await self.get(url, **kwargs)
        return resp.text

    async def get_prefix(
        self, url: str, limit: int = 8192, **kwargs
    ) -> str:
        """Read only the first ``limit`` bytes of a streaming response.

        Some players keep the connection open after the useful HTML, which
        would otherwise hit the request timeout.  The data we need (the
        player token) is in the first few KB.
        """
        if not url.startswith("http"):
            url = f"{self.base_url}{url}"
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.setdefault("Range", f"bytes=0-{limit - 1}")
        response = await self._session.request(
            "GET", url, headers=headers, stream=True, **kwargs
        )
        try:
            if response.status_code >= 400:
                raise ScraperError(
                    f"HTTP {response.status_code}",
                    site=self.site,
                    url=url,
                    status=response.status_code,
                )
            data = bytearray()
            async for chunk in response.aiter_content():
                data.extend(chunk)
                if len(data) >= limit:
                    break
            return bytes(data[:limit]).decode("utf-8", "replace")
        finally:
            try:
                await response.aclose()
            except Exception:  # pragma: no cover - best effort
                pass

    async def get_json(self, url: str, **kwargs) -> Any:
        resp = await self.get(url, **kwargs)
        try:
            return resp.json()
        except Exception as exc:
            raise ScraperError(
                f"expected JSON, got non-JSON body: {exc}", site=self.site, url=url
            ) from exc

    async def get_soup(self, url: str, **kwargs):
        from bs4 import BeautifulSoup

        resp = await self.get(url, **kwargs)
        return BeautifulSoup(resp.text, "lxml")
