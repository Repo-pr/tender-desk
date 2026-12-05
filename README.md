# Tender Desk

An automation that reads public tender notices, rules each one
**eligible / not eligible / needs-human** for one bidder, queues what it
refuses to decide, and learns an approved rule from each human decision —
with three independent defences that stop it from being wrong in the
direction that costs money.

Built for Homingo Hack Days, Automation track. Python 3.11+, zero
third-party dependencies, **174 tests**.

Demo Video Link: https://youtu.be/GgKvuyYBkB0

---

## The headline

> **40% → 100% automated across four batches of 15 tenders.**
> **Blind audit of the automated cases: 20% disagreement, both false
> eligibles. Root-caused, fixed, and the exact failure mode now refused
> at approval time.**

That last sentence is the project.

### The control

An automation curve by itself is worthless — batches can get easier by
chance. So every batch holds an identical mix of eight case types, and
the same corpus was run again with learning disabled:

| | Batch 1 | Batch 4 |
|---|---:|---:|
| Rules enabled | 33% | **87%** |
| **Control — rules disabled** | 33% | **47%** |

(`scripts/dry_run.py`, deterministic, no model, no cost.) The control is
near-flat, so the rise is attributable to the rules rather than to easier
tenders. An earlier version of the corpus did not have this property;
discovering it, fixing it, and running the control is why those numbers
are meaningful.

---

## The idea

Automation does not stall on capability. It stalls on trust: nobody hands
a function to a machine that cannot say how often it is wrong. So this is
built around three properties.

**It never guesses.** A criterion it cannot verify makes the tender
`NEEDS_HUMAN`. It does not quietly become `NOT_ELIGIBLE`, and it never
becomes `ELIGIBLE` by optimism. Absence of evidence is refusal.

**Nothing acts without a signature.** A rule drafted from a human
correction is inert until a person approves it, and the ledger records
who, when, from which case, and within what scope.

**Nothing acts outside its boundary.** Each rule carries the scope its
approver agreed to — criterion kind, client type, work category, a value-
ratio band, and an expiry. A rule that matches on exception class but
falls outside that scope does not fire; the attempt is counted.

## Three defences, each caught something the others missed

**1. Scope guard** (`core/scope.py`). The runtime boundary. In the live
run this fired 15, 9 and 6 times across batches 2–4 — rules learned from
one kind of case being refused on a different one.

**2. Regression harness** (`core/regression.py`). Every candidate rule,
before approval, is replayed against every tender the system has already
decided. If approving it would flip any case from `NOT_ELIGIBLE` to
`ELIGIBLE` — whether a human or a rule made that prior decision — the
approval is **refused outright**, with the dangerous flips listed. The
approver may still force it; the override is logged.

The first test case in `tests/test_regression.py` is literally the
failure the live audit caught: *"R-013 vs R-007, in miniature."* The
harness refuses it.

**3. Blind audit** (`core/metrics.py`). A fixed-seed sample of the
automated cases is re-decided by the reviewer with the system's verdicts
withheld, then both columns are revealed. **This is the test that found
our false approvals** before anyone else could.

## What the audit caught — and how we fixed it

Two false eligibles out of ten:

**`700035_4`** — a rule whose text was about *"earthwork and allied work"*
settled a water supply tender, because `Scope` had no work-category
dimension. **Fixed.** `Scope.categories` now lives alongside the other
dimensions, with its own 20-test regression guard.

**`700047_1`** — a rule of the form `UNPARSEABLE_CRITERION → ELIGIBLE`
settled a tender whose eligibility clause referred to a missing annexure,
because the conflict checker only compared rules of the same class *and*
same client type. **Fixed.** The regression harness replays every
already-decided case against every candidate; any dangerous flip refuses
the approval.

A 0% audit would have proven nothing — it is what you get when nobody
looks hard. Finding two bad approvals, naming the structural cause of
each, and shipping both fixes with tests is the system doing exactly the
job it exists for.

---

## Run it

Offline parts need no key, no network, nothing installed.

```bash
python -m unittest discover -s tests -t .   # 174 tests, ~600ms
python scripts/dry_run.py                   # 60 tenders, no model, no cost
python scripts/dry_run.py --approve none    # the control
```

The console needs `GEMINI_API_KEY` in `.env` (and `OLOSTEP_API_KEY` for
the live debarment lookup):

```bash
python scripts/make_corpus.py --batches 4   # seed 20261203, deterministic
python -m console                           # browser at http://127.0.0.1:8000
```

In the console: **Run next batch** streams decisions live. Case the system
refuses go to the **Queue**. You decide, a rule is drafted, the regression
harness reports whether approval would flip anything already decided, and
you approve or reject. After the run, **Audit** draws a fixed-seed sample
and reveals the answers only after you have called every one.

Diagnostics, each of which found a real bug during the build:
`smoke_test.py`, `list_models.py`, `try_one.py`, `probe.py`.

---

## The data, honestly

The corpus is **synthetic**, in CPPP's exact format — reference numbers,
organisation chains, numbered eligibility clauses, rupees in Indian digit
grouping. `adapters/fetch.py` holds a working Olostep client, verified
against eprocure.gov.in. **During the build window the portal went into
emergency maintenance.** That maintenance page is committed at
`probe/by-organisation-wait0.md` as evidence:

> *"Due to some emergency situation the portal is under maintenance."*

The hackathon rules require data to be open or synthetic. Synthetic also
bought a **controlled distribution**, which is what makes the control arm
above meaningful: real tenders cluster on easy cases, while a synthetic
mix can be stratified identically across batches. No real person's data
appears anywhere; the bidder profile is invented.

**Debarment is not verified.** It needs the live CPPP exclusion list,
which is down. The console displays this prominently with the URL,
timestamp and failure reason rather than assuming the bidder is clear.

---

## How it is built

No third-party dependencies anywhere. `urllib`, not `requests`;
`http.server`, not a framework; inline SVG, not a chart library.

```
core/        decision logic — no network, no model, no dependencies
  types       dispositions, exception classes, Rule, Scope, CaseFacts
  criteria    checks needing no model: class, turnover, recency, certs
  propose     criteria + bidder -> a disposition
  scope       the scope guard
  conflict    what a reviewer sees before signing a rule
  ledger      rule lifecycle, approval gate, history, idempotency
  regression  the prior-case replay refusing dangerous approvals
  metrics     automation rate, blind audit sampling, disagreement

adapters/    everything touching the outside
  fetch       Olostep, a cached fetcher, a stub
  corpus      pages on disk with a SHA-256 manifest and drift detection
  model       Gemini, with a four-model fallback chain

pipeline/    the two jobs that genuinely need a model
  extract     tender prose -> structured criteria, with provenance
  discover    a human correction -> a drafted rule

console/     Tender Desk — the reviewer console
scripts/     corpus, measured run, simulation, diagnostics
tests/       174 tests, no network, ~600ms
```

A test fails if anything in `core/` imports `urllib`, `socket`, `requests`
or `adapters`. That boundary is what keeps the decision logic testable
without keys and the measured runs reproducible.

**Only two things in this system need a language model**: turning tender
prose into structured criteria, and judging whether one past work is
*similar* to another. Registration classes, turnover floors, recency
windows and certificates are arithmetic, and arithmetic lives in `core/`
where it is exact and free. So most eligibility decisions never touch an
LLM at all, and the one that does is the one a human signs off.

**Citations are verified, not trusted.** Every criterion carries the
sentence it was read from, the source URL, and the retrieval time. A
quoted snippet not found in the source document is discarded. The tender
then has one fewer criterion, which pushes it toward a human rather than
toward a confident answer built on a sentence nobody wrote.

---

## Open source, APIs and models used

- **Standard library only.** No pip install, no `requirements.txt`.
- **Google Gemini** via the Generative Language API, as a fallback chain:
  `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemini-3.5-flash` →
  `gemini-flash-latest`. Lite tiers first for free-quota headroom. Each
  reply records which model answered.
- **Olostep** web scraping API — the live CPPP client and the debarment
  lookup.
- **Crustdata** credits were granted by the hackathon but are not used;
  with a synthetic corpus there is no real entity to resolve, and
  claiming otherwise would be dishonest.
- No pre-trained models beyond the hosted Gemini endpoints.

## Known limitations

1. **One reviewer.** Two people approving rules against the same ledger
   concurrently is not handled.
2. **Scope is not editable at approval time.** The reviewer can approve
   or reject a drafted scope, not adjust it.
3. **Force-approvals** of a regression-refused rule are logged but not
   quarantined — they take effect immediately.

The two limitations from the earlier audit — missing category dimension
and missing ceiling on the value-ratio band — were the cause of the
false approvals, and are now **fixed** rather than listed.

## Reproducing the numbers

```bash
python scripts/make_corpus.py --batches 4   # seed 20261203
python scripts/dry_run.py                   # with rules
python scripts/dry_run.py --approve none    # control
```

`results.json` from a console run carries the curve, the audit with its
seed, the full ledger, the model chain, whether debarment was verified,
and whether the corpus drifted from its manifest. A figure that rests on
an unverified assumption travels with that assumption attached.
