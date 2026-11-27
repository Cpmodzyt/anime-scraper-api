"""Live smoke test: exercises every scraper against the real sites.

Run with::

    python tests/smoke.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.http import ScraperError  # noqa: E402
from app.models import to_dict  # noqa: E402
from app.scrapers import all_sites, get_scraper  # noqa: E402

QUERIES = {
    "animefreak": ("naruto", None),
    "animepahe": ("one piece", None),
    "animeheaven": ("naruto", None),
}

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {label} {detail}")
    if not ok:
        failures.append(label)


async def test_site(site: str, query: str) -> None:
    print(f"\n=== {site} ===")
    scraper = get_scraper(site)

    # 1. search ------------------------------------------------------------
    try:
        results = await scraper.search(query)
    except ScraperError as exc:
        check("search", False, f"<- {exc}")
        return
    check("search", bool(results), f"({len(results)} hits)")
    if not results:
        return
    for r in results[:3]:
        print(f"      - {r.title}  [{r.slug}]")
    target = results[0]

    # 2. anime detail ------------------------------------------------------
    try:
        detail = await scraper.anime(target.slug)
    except ScraperError as exc:
        check("anime", False, f"<- {exc}")
        return
    check("anime", bool(detail.title), f"({detail.title!r}, {len(detail.episodes)} episodes)")
    if not detail.episodes:
        check("links", False, "no episodes to test")
        return

    # Pick a low-numbered episode: always present and usually resolvable.
    def sort_key(ep):
        try:
            return (0, float(ep.number))
        except (TypeError, ValueError):
            return (1, 0.0)

    ep = sorted(detail.episodes, key=sort_key)[0]
    print(f"      episode under test: #{ep.number} id={ep.id}")

    # 3. links -------------------------------------------------------------
    try:
        links = await scraper.links(
            target.slug, ep.number, episode_id=ep.id, episode_url=ep.url
        )
    except ScraperError as exc:
        check("links", False, f"<- {exc}")
        return

    check("streams", bool(links.streams), f"({len(links.streams)})")
    for s in links.streams[:4]:
        print(f"        > [{s.type}] {s.label}: {s.url[:120]}")
    embeds_only = bool(links.streams) and all(
        stream.type == "embed" for stream in links.streams
    )
    check(
        "downloads",
        bool(links.downloads) or embeds_only,
        f"({len(links.downloads)} direct, embeds_only={embeds_only})",
    )
    for d in links.downloads[:4]:
        print(f"        v [{d.type}] {d.label}: {d.url[:120]}")

    await scraper.aclose()


async def main() -> int:
    print("sites:", ", ".join(all_sites()))
    for site, (query, _) in QUERIES.items():
        await test_site(site, query)

    print("\n" + "=" * 60)
    if failures:
        print(f"FAILED: {len(failures)} -> {failures}")
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
