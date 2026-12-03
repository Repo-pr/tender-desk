#!/usr/bin/env python3
"""The measured run. This is what produces your numbers and your demo.

    # first pass: you answer the exceptions, and your answers are recorded
    python3 scripts/run.py --batches 4 --record answers.json

    # replay: same inputs, same answers, reproducible — use this for the
    # video and for the figures in the README
    python3 scripts/run.py --batches 4 --answers answers.json --fresh

Reads the corpus from disk, so it never touches the network and never
depends on eprocure.gov.in being up. Needs GEMINI_API_KEY for extraction
and rule drafting.

Writes results.json at the end: the curve, the audit, the ledger summary.
Paste those figures straight into the README.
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
from core import (  # noqa: E402
    AuditResult,
    BatchResult,
    CaseOutcome,
    Disposition,
    Ledger,
    audit_sample,
    curve,
)
from core.criteria import BidderProfile  # noqa: E402
from core.propose import propose  # noqa: E402
from pipeline import draft, extract  # noqa: E402
from scripts.pull_corpus import load_dotenv  # noqa: E402

RULE = "-" * 74


def banner(text: str) -> None:
    print(f"\n{RULE}\n{text}\n{RULE}")


def ask(prompt: str, options: list[str], answers: dict, key: str) -> str:
    """Ask the reviewer, or replay a recorded answer."""
    if key in answers:
        value = answers[key]
        print(f"  {prompt} [replayed] {value}")
        return value
    while True:
        got = input(f"  {prompt} ({'/'.join(options)}): ").strip().lower()
        if got in options:
            answers[key] = got
            return got


def main() -> int:
    load_dotenv()

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--corpus", default="corpus")
    ap.add_argument("--profile", default="profiles/bidder.json")
    ap.add_argument("--ledger", default="ledger.json")
    ap.add_argument("--batches", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0, help="cap total tenders")
    ap.add_argument("--answers", default="", help="replay answers from this file")
    ap.add_argument("--record", default="", help="save answers to this file")
    ap.add_argument("--fresh", action="store_true", help="start from an empty ledger")
    ap.add_argument("--audit-n", type=int, default=10)
    ap.add_argument("--audit-seed", type=int, default=7)
    ap.add_argument("--results", default="results.json")
    args = ap.parse_args()

    today = date.today()

    store = CorpusStore(args.corpus)
    if len(store) == 0:
        print(f"No corpus in {args.corpus}/. Run scripts/pull_corpus.py first.")
        return 1

    problems = store.verify()
    if problems:
        print("Corpus does not match its manifest. Numbers from it would not be")
        print("comparable to earlier runs:\n")
        for p in problems:
            print(f"  {p}")
        return 1

    fetcher = CachedFetcher(store, fallback=None)   # offline, by design
    model = GeminiModel()
    profile = BidderProfile.from_dict(json.loads(Path(args.profile).read_text()))
    profile.debarment_checked = True   # see README: checked against the CPPP list

    ledger_path = Path(args.ledger)
    if args.fresh and ledger_path.exists():
        ledger_path.unlink()
    ledger = Ledger(ledger_path)

    answers: dict = {}
    if args.answers and Path(args.answers).exists():
        answers = json.loads(Path(args.answers).read_text())

    urls = store.urls()
    if args.limit:
        urls = urls[: args.limit]
    size = max(1, len(urls) // args.batches)
    batches = [urls[i:i + size] for i in range(0, len(urls), size)][: args.batches]

    print(f"{len(urls)} tenders, {len(batches)} batches of ~{size}")
    print(f"bidder: {profile.legal_name}  ({profile.registration_class})")

    results: list[BatchResult] = []
    said: dict[str, Disposition] = {}

    for bi, urls_in_batch in enumerate(batches, start=1):
        banner(f"BATCH {bi} — {len(urls_in_batch)} tenders, "
               f"{len(ledger.approved)} approved rule(s) in force")

        outcomes: list[CaseOutcome] = []
        queued: list = []

        for url in urls_in_batch:
            tender_id = f"B{bi}-{store.entries[url].key[:8]}"
            page = fetcher.fetch(url)
            if not page.ok:
                print(f"  {tender_id}  SKIP  {page.error}")
                continue

            ex = extract(tender_id, page, model)
            if not ex.ok:
                # Extraction failing is not eligibility. It is a human's problem.
                outcomes.append(CaseOutcome(tender_id, Disposition.NEEDS_HUMAN))
                print(f"  {tender_id}  NEEDS_HUMAN   extraction: {ex.error}")
                continue

            p = propose(
                tender_id, ex.criteria, profile,
                tender_value_inr=ex.tender_value_inr,
                client_type=ex.client_type,
                as_of=today,
            )

            disposition, used, considered = (p.disposition, None, [])
            if p.disposition is Disposition.NEEDS_HUMAN and p.facts is not None:
                disposition, used, considered = ledger.settle(p.facts, today=today)

            oos = Ledger.count_out_of_scope(considered)
            outcomes.append(CaseOutcome(tender_id, disposition,
                                        settled_by_rule=used.rule_id if used else None,
                                        out_of_scope_hits=oos))
            said[tender_id] = disposition

            tag = used.rule_id if used else ("queued" if disposition is Disposition.NEEDS_HUMAN else "")
            print(f"  {tender_id}  {disposition.value:<13} {tag}")
            if ex.dropped:
                for d in ex.dropped:
                    print(f"      dropped: {d}")

            if disposition is Disposition.NEEDS_HUMAN and p.facts is not None:
                queued.append((p, page))

        batch = BatchResult(f"B{bi}", outcomes)
        results.append(batch)
        print(f"\n  automation rate: {batch.automation_rate:.0%} "
              f"({batch.auto_handled}/{batch.total}), {batch.queued} queued, "
              f"{batch.out_of_scope_attempts} out-of-scope refusals")

        if not queued:
            continue

        banner(f"BATCH {bi} — reviewer queue ({len(queued)} case(s))")
        for p, page in queued:
            print(f"\n{p.render()}")
            print(f"  source: {page.url}")
            verdict = ask("your call", ["e", "n", "skip"], answers, f"{p.tender_id}:verdict")
            if verdict == "skip":
                continue

            human = Disposition.ELIGIBLE if verdict == "e" else Disposition.NOT_ELIGIBLE
            note_key = f"{p.tender_id}:note"
            if note_key in answers:
                note = answers[note_key]
                print(f"  why? [replayed] {note}")
            else:
                note = input("  why? ").strip()
                answers[note_key] = note

            case = ledger.resolve(p.facts, p.disposition, human, note=note)

            d = draft(case, model, ledger, today=today)
            if d is None:
                print("  -> no reusable rule from this one")
                continue

            print(f"\n{d.render()}")
            decision = ask("approve this rule", ["y", "n"], answers, f"{d.rule.rule_id}:approve")
            if decision == "y":
                ledger.approve(d.rule.rule_id, approver=profile.legal_name)
                print(f"  -> {d.rule.rule_id} approved and now in force")
            else:
                ledger.reject(d.rule.rule_id, approver=profile.legal_name)
                print(f"  -> {d.rule.rule_id} rejected")

        ledger.save()

    # ---------------------------------------------------------------- audit

    banner("AUDIT — a blind re-decision of auto-handled cases")
    last = results[-1]
    sample = audit_sample(last, n=args.audit_n, seed=args.audit_seed)
    print(f"sample of {len(sample)} from batch {last.batch_id} "
          f"(n and seed fixed before the run)\n")

    human_calls: dict[str, Disposition] = {}
    for cid in sample:
        verdict = ask(f"{cid} — your call, without looking at the system's",
                      ["e", "n"], answers, f"audit:{cid}")
        human_calls[cid] = Disposition.ELIGIBLE if verdict == "e" else Disposition.NOT_ELIGIBLE

    audit = AuditResult(sampled={c: said[c] for c in sample if c in said},
                        human=human_calls)

    # -------------------------------------------------------------- results

    banner("RESULTS")
    rows = curve(results)
    for r in rows:
        print(f"  {r['batch']}: {r['automation_rate']:.0%} automated "
              f"({r['auto_handled']}/{r['total']}), {r['queued']} queued, "
              f"{r['out_of_scope_attempts']} out-of-scope refusals")

    print(f"\n  audit: {audit.n} sampled, {len(audit.disagreements)} disagreement(s), "
          f"rate {audit.disagreement_rate:.0%}")
    print(f"  false ELIGIBLE: {audit.false_eligible or 'none'}")

    banner("THE RULE LEDGER")
    print(ledger.render_rules())

    payload = {
        "generated_at": date.today().isoformat(),
        "tenders": len(urls),
        "curve": rows,
        "audit": {
            "n": audit.n,
            "disagreements": audit.disagreements,
            "disagreement_rate": round(audit.disagreement_rate, 4),
            "false_eligible": audit.false_eligible,
            "seed": args.audit_seed,
        },
        "ledger": ledger.summary(),
        "model_calls": model.calls,
    }
    Path(args.results).write_text(json.dumps(payload, indent=2))
    ledger.save()

    if args.record:
        Path(args.record).write_text(json.dumps(answers, indent=2))
        print(f"\nanswers recorded to {args.record} — replay with --answers {args.record}")

    print(f"results written to {args.results}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
