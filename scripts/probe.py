#!/usr/bin/env python3
"""Find a CPPP URL that actually returns tenders.

    python scripts\\probe.py

The landing page comes back as an empty shell, so this tries the known
GePNIC front-end pages, with and without waiting for JavaScript, and saves
every response under probe/ so it can be read rather than guessed at.

Takes a few minutes. Leave it running and paste the summary.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters.fetch import OlostepFetcher  # noqa: E402
from scripts.pull_corpus import load_dotenv  # noqa: E402

BASE = "https://eprocure.gov.in/eprocure/app"

# The standard GePNIC front-end pages. CPPP runs GePNIC, so these paths
# exist on every instance of it.
CANDIDATES = [
    ("latest-active", f"{BASE}?page=FrontEndLatestActiveTenders&service=page"),
    ("by-organisation", f"{BASE}?page=FrontEndTendersByOrganisation&service=page"),
    ("by-location", f"{BASE}?page=FrontEndTendersByLocation&service=page"),
    ("advanced-search", f"{BASE}?page=FrontEndAdvancedSearch&service=page"),
    ("tender-status", f"{BASE}?page=WebTenderStatusLists&service=page"),
    ("landing", BASE),
]

OUT = Path("probe")


def run(label: str, url: str, wait_ms: int, fetcher: OlostepFetcher) -> dict:
    t0 = time.time()
    fetcher.wait_ms = wait_ms
    r = fetcher.fetch(url)
    took = time.time() - t0

    name = f"{label}-wait{wait_ms}"
    row = {"label": label, "url": url, "wait_ms": wait_ms,
           "seconds": round(took, 1), "ok": r.ok, "error": r.error}

    if r.ok:
        md = r.markdown or ""
        html = r.html or ""
        (OUT / f"{name}.md").write_text(md, encoding="utf-8", errors="replace")
        (OUT / f"{name}.html").write_text(html, encoding="utf-8", errors="replace")
        row.update({
            "md_chars": len(md),
            "html_chars": len(html),
            "md_links": md.count("](http"),
            "html_links": html.lower().count("<a "),
        })
        print(f"  {name:<28} {took:6.1f}s  md={len(md):>7} links={row['md_links']:>4}  "
              f"html={len(html):>8} anchors={row['html_links']:>4}")
    else:
        print(f"  {name:<28} {took:6.1f}s  FAIL {r.error}")

    return row


def main() -> int:
    load_dotenv()
    OUT.mkdir(exist_ok=True)

    print("probing CPPP — responses saved under probe/\n")
    rows = []

    # Pass one: no wait, markdown + html, to see which pages exist at all.
    print("pass 1 — no wait")
    fetcher = OlostepFetcher(formats=("markdown", "html"), timeout=90, retries=1)
    for label, url in CANDIDATES:
        rows.append(run(label, url, 0, fetcher))

    # Pass two: wait for JavaScript, on whichever pages answered at all.
    alive = [r for r in rows if r.get("ok")]
    alive.sort(key=lambda r: r.get("html_chars", 0), reverse=True)
    top = alive[:3]

    if top:
        print("\npass 2 — waiting 10s for JavaScript, on the three biggest")
        for r in top:
            rows.append(run(r["label"], r["url"], 10000, fetcher))

    (OUT / "summary.json").write_text(json.dumps(rows, indent=2))

    print("\nbest results:")
    best = sorted([r for r in rows if r.get("ok")],
                  key=lambda r: r.get("html_links", 0), reverse=True)[:5]
    for r in best:
        print(f"  {r['html_links']:>4} anchors  {r['wait_ms']:>5}ms wait  {r['url']}")

    if not best or best[0].get("html_links", 0) < 5:
        print("\nNothing returned a real tender list. Tell me — we switch source.")
        return 2

    print("\nSaved under probe/. Tell me these numbers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
