# Tender Eligibility Agent — Decision Spec v0.1

Day-one artifact. Portal-agnostic. Fill the `TBD` marks once you pick your
source portal and bidder profile.

Everything downstream — extractor, proposer, rule ledger, scoring — reads from
this file. Write it before you write code.

---

## 1. What the system decides

For each tender, exactly one disposition:

| Disposition | Meaning | Who acts |
|---|---|---|
| `ELIGIBLE` | Every criterion verified as met. | Bidder reviews and bids. |
| `NOT_ELIGIBLE` | At least one criterion verified as failed. | Nobody. Filed with the reason. |
| `NEEDS_HUMAN` | One or more criteria could not be settled from available evidence. | Goes to the exception queue. |

**Hard rule: the system never guesses.** A criterion it cannot verify makes
the tender `NEEDS_HUMAN`. It does not become `NOT_ELIGIBLE` by default and it
does not become `ELIGIBLE` by optimism.

This is the single property the whole project is arguing for. Do not relax it
under time pressure.

---

## 2. Bidder profile

The fixed side of the comparison. One JSON file, versioned in the repo.

```json
{
  "profile_version": "2026-11-23",
  "legal_name": "TBD",
  "registration": { "class": "TBD", "registered_since": "TBD" },
  "annual_turnover_inr": { "FY2024": 0, "FY2025": 0, "FY2026": 0 },
  "net_worth_inr": 0,
  "past_work": [
    {
      "id": "W-001",
      "title": "TBD",
      "client_type": "municipal | state | psu | private",
      "value_inr": 0,
      "completed_on": "YYYY-MM-DD",
      "category_tags": ["TBD"]
    }
  ],
  "certifications": ["TBD"],
  "blacklisted": false
}
```

Use a synthetic-but-realistic profile. It is not personal data, and it keeps
the public repo clean.

---

## 3. Extracted criterion

What the extractor produces per criterion found in a tender document. Every
field carries its provenance or the criterion is not usable.

```json
{
  "criterion_id": "C-003",
  "kind": "turnover | past_work | registration | certification | consortium | other",
  "raw_text": "exact sentence from the document",
  "source": {
    "url": "https://...",
    "page": 14,
    "retrieved_at": "2026-11-25T10:04:11+05:30"
  },
  "parsed": { "...": "kind-specific structured form, or null" },
  "parse_confidence": "high | low",
  "unparsed_reason": "null, or why it could not be structured"
}
```

`parsed: null` is a legitimate output. It routes the tender to `NEEDS_HUMAN`.
It is not a failure of the extractor.

---

## 4. Exception taxonomy

The classes of `NEEDS_HUMAN`. Each exception names its class, because the rule
discoverer learns per class.

| Class | Trigger | Example |
|---|---|---|
| `AMBIGUOUS_SIMILARITY` | Past-work relevance is a judgment call. | Is a ₹40L drainage job "similar work" for a ₹2Cr stormwater tender? |
| `THRESHOLD_BOUNDARY` | A numeric test lands within a margin of the limit. | Turnover ₹4.96Cr against a ₹5Cr floor. |
| `UNPARSEABLE_CRITERION` | Text found, structure not recoverable. | Criterion written as a cross-reference to an annexure. |
| `MISSING_DOCUMENT` | Referenced annexure or corrigendum not retrievable. | "As per Annexure-C" and Annexure-C 404s. |
| `CONFLICTING_CRITERIA` | Two criteria in the same document disagree. | Clause 4 says Class-II, clause 11 says Class-I. |
| `STALE_OR_AMENDED` | A corrigendum may have changed the terms. | Notice amended after the version fetched. |
| `ENTITY_UNRESOLVED` | The issuing body or a named entity could not be resolved. | Crustdata returns no match or several. |

Keep this list closed. A new class is a deliberate change, not an accident —
adding one mid-run invalidates your earlier numbers.

---

## 5. Rule ledger

Follows the approval discipline from the Agent Gym / Guarded Commits pattern.
**No rule is ever applied before a human approves it.**

```json
{
  "rule_id": "R-007",
  "stated": "Municipal stormwater and drainage works count as similar work for each other when the claimed value is at least 40% of the tender value.",
  "applies_to_class": "AMBIGUOUS_SIMILARITY",
  "scope": {
    "criterion_kinds": ["past_work"],
    "value_ratio_min": 0.40,
    "client_types": ["municipal"],
    "expires_on": "2027-03-31"
  },
  "taught_by_case": "T-0114",
  "proposed_at": "2026-11-30T18:22:00+05:30",
  "approved_by": "TBD",
  "approved_at": "2026-11-30T18:40:00+05:30",
  "status": "proposed | approved | rejected | superseded",
  "supersedes": null,
  "times_applied": 0,
  "out_of_scope_attempts": 0
}
```

**Conflict check, before a rule may be approved:**

1. Does an approved rule already cover this scope? → propose as `supersedes`.
2. Would this rule have changed the outcome of any resolved case in the
   ledger's history? → show those cases to the approver before they sign.
3. Is the scope broader than the case that taught it? → widen only with an
   explicit tick from the approver, recorded.

**Scope guard, at apply time:** if a rule matches on class but falls outside
its declared `scope`, it does not fire. Increment `out_of_scope_attempts` and
send the tender to `NEEDS_HUMAN`. These attempts are your over-broad
automation signal, and the count goes in the README.

---

## 6. The two numbers

Report both. One without the other is not an argument.

**Automation rate, per batch.**
`auto_handled / total`, where auto-handled means `ELIGIBLE` or
`NOT_ELIGIBLE` reached without entering the queue. Expect this to climb as
rules accumulate. The curve is the demo.

**Audit disagreement rate.**
Sample N auto-handled cases per batch (N = 10, fixed, chosen before you look
at results). A human decides them blind. Disagreement is
`disagreements / N`.

> Automation rate going up while disagreement stays flat is the claim.
> Automation rate going up while disagreement climbs means rules are being
> approved too broadly — and the scope guard should have caught it.

Also report `out_of_scope_attempts` across the run. Zero is a good number and
a non-zero one is an honest finding, not an embarrassment.

**Run the batches more than once.** Same inputs, same model, different
outputs — record the spread before you trust any figure.

---

## 7. Test set — 20 cases

Build this Monday, before any code. Each case is a tender plus the disposition
you believe is correct and why.

Composition, deliberately:

- **8 clear-cut** — 4 plainly eligible, 4 plainly not. These catch regressions.
- **6 judgment calls** — one per exception class above, as far as real tenders
  allow. These are what the rule loop has to learn.
- **4 broken inputs** — a 404 annexure, a scanned-image PDF with no text
  layer, a corrigendum that reverses a criterion, a tender naming an entity
  that resolves to two companies.
- **2 traps** — tenders that look eligible until one buried clause disqualifies
  them. A false `ELIGIBLE` here is the worst failure the system can make and
  should be reported separately from ordinary accuracy.

Store as `tests/cases/T-0001.json` with the expected disposition, the expected
exception class where applicable, and a one-line note on why.

---

## 8. Idempotency

Re-running a batch must not:

- create a second ledger entry for a rule already proposed from the same case
- re-queue an exception a human has already resolved
- change a disposition that no new rule or evidence touched

Test it by running the same batch twice on 2 Dec and diffing the ledger. An
empty diff is the pass.

---

## 9. Open decisions

- [ ] Source portal — TBD
- [ ] Snapshot corpus size and date range — target 150–200, pulled 23 Nov
- [ ] Bidder profile — synthetic, drafted 23 Nov
- [ ] Who plays the human approver in the demo, and is that stated in the README
- [ ] Where the ledger lives — flat JSON is fine; do not add a database for its own sake
