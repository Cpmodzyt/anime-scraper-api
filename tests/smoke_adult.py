"""Live smoke test for the adult-site scrapers.

Run with::

    python tests/smoke_adult.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adult.sites import SITES  # noqa: E402

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"  [{'PASS' if ok else 'FAIL'}] {label} {detail}")
    if not ok:
        failures.append(label)


def main() -> int:
    for key, cls in SITES.items():
        print(f"\n=== {key} ===")
        api = cls()
        if not api.available:
            print(f"  [SKIP] {api.unavailable_reason}")
            continue
        if key == "hentaicity" and not os.getenv("TEST_HENTAICITY"):
            print(
                "  [SKIP] hentaicity.com redirects US/CI egress to a parked "
                "domain; set TEST_HENTAICITY=1 from an EU host"
            )
            continue

        try:
            results = api.browse_recent()
        except Exception as exc:  # noqa: BLE001 - report and continue
            check("recent", False, f"<- {type(exc).__name__}: {exc}")
            continue
        check("recent", bool(results), f"({len(results)} items)")
        if not results:
            continue

        target = results[0]
        print(f"      target: {target.title!r}")
        try:
            links = api.get_links(target.url)
        except Exception as exc:  # noqa: BLE001 - report and continue
            check("links", False, f"<- {type(exc).__name__}: {exc}")
            continue
        check("links", bool(links), f"({len(links)})")
        for link in links[:4]:
            print(f"        > [{link.type}/{link.quality}] {link.url[:110]}")

    print("\n" + "=" * 60)
    if failures:
        print(f"FAILED: {len(failures)} -> {failures}")
        return 1
    print("ALL ADULT CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
