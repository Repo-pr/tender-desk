#!/usr/bin/env python3
"""Pull the tender corpus from CPPP into local storage.

Two steps on purpose, so you can eyeball the URL list before spending
credits on it.

    # 1. find tender URLs on the listing pages
    python3 scripts/pull_corpus.py discover \
        --seed "https://eprocure.gov.in/eprocure/app" \
        --match "/eprocure/app?component=" \
        --out corpus/urls.txt

    # 2. fetch them into the corpus
    python3 scripts/pull_corpus.py pull --urls corpus/urls.txt --limit 200

    # check nothing drifted before a measured run
    python3 scripts/pull_corpus.py verify

Needs OLOSTEP_API_KEY in the environment or in .env. Costs 1 credit per URL,
so 200 tenders is 200 of your 5,000.

Run `discover` against the listing, the Debarment List and the Corrigendum
page separately — all three feed different parts of the decision.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters import CorpusStore, OlostepFetcher  # noqa: E402

DEFAULT_CORPUS = "corpus"

# Markdown link target, e.g. [text](https://...)
LINK = re.compile(r"\]\((https?://[^)\s]+)\)")


def load_dotenv(path: str = ".env") -> None:
    """Minimal .env reader so there is no dependency to install."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def cmd_discover(args: argparse.Namespace) -> int:
    fetcher = OlostepFetcher(max_age=args.max_age)
    found: list[str] = []
    seen: set[str] = set()

    for seed in args.seed:
        print(f"reading {seed}")
        result = fetcher.fetch(seed)
        if not result.ok:
            print(f"  FAILED: {result.error}")
            continue

        links = LINK.findall(result.markdown or "")
        kept = [u for u in links if args.match in u] if args.match else links
        for u in kept:
            if u not in seen:
                seen.add(u)
                found.append(u)
        print(f"  {len(links)} links, {len(kept)} matched, {len(found)} unique so far")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(found) + "\n")
    print(f"\nwrote {len(found)} URLs to {out}")
    print("Open it and check it looks like tenders before you run `pull`.")
    return 0 if found else 1


def cmd_pull(args: argparse.Namespace) -> int:
    urls = [
        line.strip()
        for line in Path(args.urls).read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    if args.limit:
        urls = urls[: args.limit]

    store = CorpusStore(args.corpus)
    todo = [u for u in urls if u not in store.entries] if args.skip_existing else urls

    print(f"{len(urls)} URLs, {len(todo)} to fetch, {len(store)} already in corpus")
    if args.dry_run:
        for u in todo[:10]:
            print(f"  would fetch {u}")
        if len(todo) > 10:
            print(f"  ... and {len(todo) - 10} more")
        print(f"\nwould cost ~{len(todo)} Olostep credits")
        return 0

    fetcher = OlostepFetcher(max_age=args.max_age)
    ok = failed = 0

    for i, url in enumerate(todo, 1):
        result = fetcher.fetch(url)
        if result.ok:
            entry = store.save(result)
            ok += 1
            print(f"[{i}/{len(todo)}] ok   {entry.bytes:>7}b  {url[:80]}")
        else:
            failed += 1
            print(f"[{i}/{len(todo)}] FAIL {result.error}  {url[:80]}")

        # Write the manifest as we go, so an interrupted pull is not wasted.
        if i % 10 == 0:
            store.write_manifest()
        if args.delay:
            time.sleep(args.delay)

    store.write_manifest()
    print(f"\ndone: {ok} stored, {failed} failed, {len(store)} in corpus")
    if failed:
        print("Re-run with --skip-existing to retry only what failed.")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    store = CorpusStore(args.corpus)
    problems = store.verify()
    print(f"{len(store)} entries in {args.corpus}")
    if not problems:
        print("all entries match their recorded hashes")
        return 0
    print(f"\n{len(problems)} problem(s) — numbers from this corpus are not")
    print("comparable to earlier runs until you fix them:\n")
    for p in problems:
        print(f"  {p}")
    return 1


def main() -> int:
    load_dotenv()

    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corpus", default=DEFAULT_CORPUS)
    sub = parser.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("discover", help="find tender URLs on listing pages")
    d.add_argument("--seed", action="append", required=True,
                   help="listing page URL; repeat for several")
    d.add_argument("--match", default="",
                   help="keep only links containing this substring")
    d.add_argument("--out", default="corpus/urls.txt")
    d.add_argument("--max-age", type=int, default=3600)
    d.set_defaults(func=cmd_discover)

    p = sub.add_parser("pull", help="fetch URLs into the corpus")
    p.add_argument("--urls", default="corpus/urls.txt")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--delay", type=float, default=0.0)
    p.add_argument("--max-age", type=int, default=604800)  # 7 days, the max
    p.add_argument("--skip-existing", action="store_true", default=True)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_pull)

    v = sub.add_parser("verify", help="check the corpus against its manifest")
    v.set_defaults(func=cmd_verify)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
