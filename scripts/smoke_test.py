#!/usr/bin/env python3
"""Find out which part is broken, in about a minute.

    python scripts\\smoke_test.py

Three checks, in order, because each one only makes sense if the previous
one passed:

  1. Is the .env file readable and are both keys present?
  2. Does Olostep work at all, on an easy page?
  3. Does eprocure.gov.in respond through Olostep?

A failure at step 2 means the key or the account. A pass at 2 and a failure
at 3 means the government portal is slow or blocking, and the fix is a
different seed URL, not a different key.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.pull_corpus import load_dotenv  # noqa: E402

EASY = "https://example.com"
TARGETS = [
    "https://eprocure.gov.in/eprocure/app",
    "https://eprocure.gov.in/cppp",
    "https://eprocure.gov.in",
]


def main() -> int:
    load_dotenv()

    print("1. keys")
    olostep = os.environ.get("OLOSTEP_API_KEY", "")
    gemini = os.environ.get("GEMINI_API_KEY", "")

    for name, value in (("OLOSTEP_API_KEY", olostep), ("GEMINI_API_KEY", gemini)):
        if not value:
            print(f"   {name:<18} MISSING — is .env saved in D:\\tender-agent ?")
        elif value.startswith("paste_"):
            print(f"   {name:<18} still the placeholder — edit .env")
        else:
            print(f"   {name:<18} present ({value[:7]}…, {len(value)} chars)")

    if not olostep or olostep.startswith("paste_"):
        print("\nFix .env first, then run this again.")
        return 1

    from adapters.fetch import OlostepFetcher  # after the key check

    print("\n2. olostep, on an easy page")
    fetcher = OlostepFetcher(timeout=60, retries=1)
    t0 = time.time()
    r = fetcher.fetch(EASY)
    took = time.time() - t0
    if r.ok:
        print(f"   OK in {took:.1f}s — {len(r.content)} chars back")
    else:
        print(f"   FAILED in {took:.1f}s — {r.error}")
        print("\n   The key or the account is the problem, not the target site.")
        print("   Check the key is the full string, with no spaces or quotes.")
        return 1

    print("\n3. eprocure.gov.in, through olostep")
    slow = OlostepFetcher(timeout=150, retries=1)
    any_ok = False
    for url in TARGETS:
        t0 = time.time()
        r = slow.fetch(url)
        took = time.time() - t0
        if r.ok:
            links = (r.markdown or "").count("](http")
            print(f"   OK   {took:6.1f}s  {len(r.content):>7} chars, ~{links} links  {url}")
            any_ok = True
        else:
            print(f"   FAIL {took:6.1f}s  {r.error}  {url}")

    print()
    if any_ok:
        print("Olostep can reach the portal. Use whichever URL came back with")
        print("the most links as your --seed, and tell me the numbers above.")
        return 0

    print("Olostep works but cannot reach eprocure.gov.in right now.")
    print("Open https://eprocure.gov.in/eprocure/app in your browser — if it")
    print("does not load for you either, the portal is down and we switch")
    print("to a different source. Tell me either way.")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
