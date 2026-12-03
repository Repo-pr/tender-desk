#!/usr/bin/env python3
"""Generate a synthetic tender corpus in CPPP's format.

    python scripts\\make_corpus.py --count 60

Why this exists: CPPP (eprocure.gov.in) went into emergency maintenance
during the build window, so no live corpus could be pulled. The hackathon
rules require data to be open or synthetic, and this is the synthetic
route. `adapters/fetch.py` still holds the live Olostep path, verified
working against the portal, and `probe/` holds the maintenance page that
forced the switch.

What this gives you that a live pull would not: a controlled distribution.
Real tenders cluster around the easy cases. These are deliberately spread
across clear decisions, judgment calls, boundary cases and broken documents,
so the learning loop has something to learn and the measured run has a
curve worth plotting.

Writes into the same CorpusStore the live pull uses, so nothing downstream
changes. Also writes corpus/answer_key.json — what each tender should come
out as, and why. That file is the test set.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adapters.corpus import CorpusStore  # noqa: E402
from adapters.fetch import FetchResult  # noqa: E402

ORGS = [
    ("Ranchi Municipal Corporation", "municipal"),
    ("Dhanbad Municipal Corporation", "municipal"),
    ("Jamshedpur Notified Area Committee", "municipal"),
    ("Jharkhand State PWD", "state"),
    ("Jharkhand Urban Infrastructure Development Company", "state"),
    ("Drinking Water and Sanitation Department, Jharkhand", "state"),
    ("Steel Authority of India Ltd, Bokaro", "psu"),
    ("Central Coalfields Limited", "psu"),
    ("National Highways Authority of India, Ranchi PIU", "central"),
]

WORKS = [
    ("stormwater drain construction", ["drainage", "stormwater"]),
    ("sewerage line rehabilitation", ["drainage", "sewerage"]),
    ("bitumen road resurfacing", ["roads", "resurfacing"]),
    ("rural water supply pipeline", ["water supply", "pipeline"]),
    ("box culvert construction", ["minor bridges", "culvert"]),
    ("roadside storm drain with kerb channel", ["drainage"]),
    ("overhead water tank construction", ["water supply"]),
    ("internal colony roads", ["roads"]),
]

TEMPLATE = """# NOTICE INVITING TENDER

**Tender Reference Number:** {ref}
**Organisation Chain:** {org}
**Tender Type:** Open Tender
**Tender Category:** Works
**Form of Contract:** Item Rate

---

## Work Item Details

**Title:** {title}
**Work Description:** {description}
**Tender Value (Rs.):** {value_str}
**Earnest Money Deposit (Rs.):** {emd_str}
**Location:** {location}, Jharkhand
**Period of Completion:** {months} months

---

## Critical Dates

**Published Date:** {published}
**Bid Submission Start Date:** {published}
**Bid Submission End Date:** {closes}
**Bid Opening Date:** {opens}

---

## Eligibility Criteria

{criteria}

---

## Tender Documents

**NIT Document:** {ref}_NIT.pdf
**Bill of Quantities:** {ref}_BOQ.xls

*Bidders are advised to read the complete tender document before
submitting their bid. Queries may be addressed to the Tender Inviting
Authority through the portal.*
"""


def rupees(n: int) -> str:
    """Indian digit grouping: 50000000 -> 5,00,00,000."""
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def clause_registration(cls: str) -> str:
    return (f"1. The bidder shall be registered as a {cls} contractor with the "
            f"State Public Works Department or an equivalent authority, and the "
            f"registration shall be valid as on the bid submission end date.")


def clause_turnover(floor: int) -> str:
    return (f"2. The bidder shall have achieved an average annual financial "
            f"turnover of Rs. {rupees(floor)} during the last three financial "
            f"years ending 31st March 2026, duly certified by a Chartered "
            f"Accountant.")


def clause_past_work(value: int, category: str, years: int) -> str:
    return (f"3. The bidder shall have satisfactorily completed similar work of "
            f"{category} of value not less than Rs. {rupees(value)} in any one "
            f"contract during the last {years} years, supported by a completion "
            f"certificate issued by the client department.")


def clause_certification(cert: str) -> str:
    return (f"4. The bidder shall hold a valid {cert} certification as on the "
            f"date of bid submission.")


def clause_annexure() -> str:
    return ("4. Additional qualification requirements, where applicable, shall "
            "be as specified in Annexure-C to this notice.")


def clause_conflicting(a: str, b: str) -> str:
    return (f"4. The bidder shall be registered as a {a} contractor.\n"
            f"5. Notwithstanding clause 1 above, only {b} contractors shall be "
            f"eligible to participate in this tender.")


# One batch's composition, fixed. Every batch gets exactly these fifteen
# kinds of case, shuffled within itself.
#
# This matters more than it looks. With case kinds rolled independently per
# tender, later batches came out easier than earlier ones by chance, and the
# automation curve rose on its own with no rules approved at all — so the
# curve measured batch composition, not learning. Holding the composition
# identical across batches is what makes a rise attributable to the rules.
BATCH_SLOTS = [
    "clean", "clean", "clean",
    "reg_fail", "reg_fail",
    "turnover_fail",
    "cert_fail",
    "turnover_near", "turnover_near",
    "similar", "similar", "similar", "similar",
    "annexure",
    "conflict",
]


def build(i: int, kind: str, rng: random.Random, today: datetime) -> tuple[FetchResult, dict]:
    org, client_type = rng.choice(ORGS)
    work, tags = rng.choice(WORKS)
    category = rng.choice(tags)

    value = rng.choice([8_000_000, 14_500_000, 22_000_000, 31_000_000,
                        48_000_000, 62_000_000, 95_000_000])
    ref = f"2026_JHKD_{700000 + i}_{rng.randint(1, 4)}"
    published = today - timedelta(days=rng.randint(1, 21))
    closes = published + timedelta(days=rng.randint(10, 25))
    notes: list[str] = []

    # 1. Registration. Class-I disqualifies our Class-II bidder outright.
    cls = "Class-I" if kind == "reg_fail" else rng.choice(
        ["Class-II", "Class-III", "Class-IV"])
    clauses = [clause_registration(cls)]

    # 2. Turnover. The bidder's three-year average is 4.74 Cr.
    if kind == "turnover_near":
        floor = rng.choice([48_000_000, 49_000_000])      # 1-3% short
    elif kind == "turnover_fail":
        floor = rng.choice([80_000_000, 95_000_000])      # clearly short
    else:
        floor = rng.choice([20_000_000, 30_000_000, 40_000_000])
    clauses.append(clause_turnover(floor))

    # 3. Past work. The similarity judgment lives here.
    work_floor = rng.choice([9_000_000, 14_000_000, 20_000_000])
    if kind == "similar":
        category = rng.choice(["allied civil work", "urban infrastructure work",
                               "municipal services work", "earthwork and allied work"])
    clauses.append(clause_past_work(work_floor, category, rng.choice([3, 5, 7])))

    # 4. Tail clause: a certificate, a missing annexure, or a contradiction.
    if kind == "cert_fail":
        clauses.append(clause_certification("ISO 14001:2015"))
    elif kind == "annexure":
        clauses.append(clause_annexure())
    elif kind == "conflict":
        clauses.append(clause_conflicting(cls, "Class-I"))
    else:
        clauses.append(clause_certification("ISO 9001:2015"))

    expect, why = {
        "clean":         ("ELIGIBLE",     "all criteria met on the facts"),
        "reg_fail":      ("NOT_ELIGIBLE", "Class-I required, bidder holds Class-II"),
        "turnover_fail": ("NOT_ELIGIBLE", "turnover well below the floor"),
        "cert_fail":     ("NOT_ELIGIBLE", "ISO 14001 not held"),
        "turnover_near": ("NEEDS_HUMAN",  "turnover just under the floor"),
        "similar":       ("NEEDS_HUMAN",  "similarity is a judgment call"),
        "annexure":      ("NEEDS_HUMAN",  "defers to an annexure not provided"),
        "conflict":      ("NEEDS_HUMAN",  "clauses 1 and 5 contradict each other"),
    }[kind]

    notes = {
        "turnover_near": ["THRESHOLD_BOUNDARY"],
        "similar": ["AMBIGUOUS_SIMILARITY"],
        "annexure": ["UNPARSEABLE_CRITERION"],
        "conflict": ["CONFLICTING_CRITERIA"],
    }.get(kind, [])

    location = org.split(",")[-1].strip().split()[0]
    body = TEMPLATE.format(
        ref=ref,
        org=f"Government of Jharkhand || {org}",
        title=f"{work.title()} at {location}",
        description=(f"Construction and completion of {work} including all "
                     f"allied works, as per approved drawings and specifications."),
        value_str=rupees(value),
        emd_str=rupees(int(value * 0.02)),
        location=location,
        months=rng.choice([6, 9, 12, 18]),
        published=published.strftime("%d-%b-%Y %I:%M %p"),
        closes=closes.strftime("%d-%b-%Y %I:%M %p"),
        opens=(closes + timedelta(days=1)).strftime("%d-%b-%Y %I:%M %p"),
        criteria="\n\n".join(clauses),
    )

    url = f"https://eprocure.gov.in/eprocure/app?component=view&tender={ref}"
    page = FetchResult(
        url=url,
        ok=True,
        retrieved_at=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        markdown=body,
        status_code=200,
        title=f"{work.title()} — {org}",
    )
    key = {
        "url": url,
        "ref": ref,
        "kind": kind,
        "organisation": org,
        "client_type": client_type,
        "tender_value_inr": value,
        "expected": expect,
        "why": why,
        "exception_classes": notes,
    }
    return page, key


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--batches", type=int, default=4)
    ap.add_argument("--corpus", default="corpus")
    ap.add_argument("--seed", type=int, default=20261203)
    ap.add_argument("--append", action="store_true",
                    help="keep tenders from a previous generation (not advised)")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    today = datetime.now()
    store = CorpusStore(args.corpus)

    # Start from an empty manifest unless asked otherwise. Without this, a
    # second generation leaves the previous run's tenders listed alongside
    # the new ones — a corpus that no longer matches its answer key, which
    # is the worst possible state to measure from. Old page files are left
    # on disk but unreferenced, so nothing is deleted.
    if not args.append:
        store.entries = {}

    keys = []
    i = 0
    for b in range(args.batches):
        slots = list(BATCH_SLOTS)
        rng.shuffle(slots)          # same mix, different order each batch
        for kind in slots:
            page, key = build(i, kind, rng, today)
            key["batch"] = b + 1
            store.save(page)
            keys.append(key)
            i += 1

    store.write_manifest()
    Path(args.corpus, "answer_key.json").write_text(json.dumps(keys, indent=2))

    counts: dict[str, int] = {}
    for k in keys:
        counts[k["expected"]] = counts.get(k["expected"], 0) + 1

    print(f"wrote {len(keys)} tenders to {args.corpus}/ "
          f"({args.batches} batches of {len(BATCH_SLOTS)}, seed {args.seed})")
    for disposition, n in sorted(counts.items()):
        print(f"  {disposition:<13} {n:>3}  ({n / len(keys):.0%})")
    print("\nEvery batch holds the same mix of cases, so a rise in automation "
          "\nis attributable to the rules rather than to easier tenders.")
    print(f"\nanswer key: {args.corpus}/answer_key.json")
    print("rehearse with: python scripts\\dry_run.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
