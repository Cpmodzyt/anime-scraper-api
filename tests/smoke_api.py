"""Live HTTP smoke test for the merged AniDL API.

Run with::

    python tests/smoke_api.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)
failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if ok else 'FAIL'}] {label} {detail}")
    if not ok:
        failures.append(label)


def get_json(path: str, **kwargs):
    response = client.get(path, **kwargs)
    check(path, response.status_code == 200, f"({response.status_code})")
    if response.status_code != 200:
        print("      ", response.text[:200])
        return {}
    return response.json()


def main() -> int:
    root = get_json("/")
    check("meta/anime", root.get("anime_sites") == ["animefreak", "animepahe", "animeheaven"])
    check("meta/adult", "xheti" in root.get("adult_sites", []))

    get_json("/health")

    anime = get_json("/animeheaven/search?q=naruto")
    check("anime/search", bool(anime.get("results")))

    adult_sites = get_json("/api/sites")
    check("adult/sites", bool(adult_sites.get("sites")))

    adult = get_json("/api/search?q=brandish&site=xheti&limit=2")
    check("adult/search", bool(adult.get("results")))

    links = get_json(
        "/api/links?site=xheti&url=https://xheti.tv/brandish-1/"
    )
    check("adult/links", bool(links.get("links")))

    response = client.get(
        "/api/download",
        params={
            "site": "hentaiplay",
            "url": "https://hentaiplanet.info/Sister-Breeder-Episode-6-RAW.mp4",
        },
        headers={"Range": "bytes=0-1023"},
    )
    check(
        "adult/download",
        response.status_code == 206 and len(response.content) == 1024,
        f"({response.status_code}, {len(response.content)} bytes)",
    )

    print("\n" + "=" * 60)
    if failures:
        print(f"FAILED: {len(failures)} -> {failures}")
        return 1
    print("ALL API CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
