#!/usr/bin/env python3
"""Run one tender all the way through, to prove the chain works.

    python scripts\\try_one.py

Reads one tender from the corpus, extracts its criteria with Gemini,
proposes a disposition, and compares that against the answer key. Thirty
seconds, one model call, and it tells us whether tomorrow's full run will
work before tomorrow arrives.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters import CachedFetcher, CorpusStore  # noqa: E402
from adapters.model import GeminiModel  # noqa: E402
from core.criteria import BidderProfile  # noqa: E402
from core.propose import propose  # noqa: E402
from pipeline import extract  # noqa: E402
from scripts.pull_corpus import load_dotenv  # noqa: E402


def main() -> int:
    load_dotenv()

    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default="corpus")
    ap.add_argument("--profile", default="profiles/bidder.json")
    ap.add_argument("--index", type=int, default=0, help="which tender")
    args = ap.parse_args()

    store = CorpusStore(args.corpus)
    if len(store) == 0:
        print(f"No corpus in {args.corpus}/. Run scripts/make_corpus.py first.")
        return 1

    keys = {k["url"]: k for k in json.loads(
        Path(args.corpus, "answer_key.json").read_text())}

    url = store.urls()[args.index % len(store)]
    expected = keys.get(url, {})

    page = CachedFetcher(store, fallback=None).fetch(url)
    print(f"tender : {expected.get('ref', url)}")
    print(f"from   : {expected.get('organisation', '?')} ({expected.get('client_type', '?')})")
    print(f"value  : Rs. {expected.get('tender_value_inr', 0):,}")
    print(f"chars  : {len(page.content)}")

    print("\ncalling gemini…")
    model = GeminiModel()
    ex = extract("TRY-1", page, model)

    if not ex.ok:
        print(f"\nEXTRACTION FAILED: {ex.error}")
        print("Paste this whole output and I will fix it.")
        return 1

    print(f"\nextracted {len(ex.criteria)} criteria "
          f"(tender value read as {ex.tender_value_inr}, client {ex.client_type})")
    for c in ex.criteria:
        state = json.dumps(c.parsed) if c.parsed else f"UNPARSED — {c.unparsed_reason}"
        print(f"  [{c.criterion_id}] {c.kind:<14} {state}")
        print(f"       “{c.raw_text[:88]}…”")
    for d in ex.dropped:
        print(f"  dropped: {d}")

    profile = BidderProfile.from_dict(json.loads(Path(args.profile).read_text()))
    profile.debarment_checked = True

    p = propose("TRY-1", ex.criteria, profile,
                tender_value_inr=ex.tender_value_inr,
                client_type=ex.client_type, as_of=date.today())

    print(f"\nproposed : {p.disposition.value}")
    for r in p.reasons:
        print(f"  - {r}")

    want = expected.get("expected")
    print(f"\nanswer key says: {want}  ({expected.get('why', '')})")
    if want == p.disposition.value:
        print("MATCH — the whole chain works. Nothing to fix tonight.")
        return 0

    print("MISMATCH — not necessarily broken, but worth a look.")
    print("Paste this whole output.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
