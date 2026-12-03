"""End-to-end walkthrough of the learning loop, with no model calls.

Run:  python3 demo.py

This is the skeleton of the demo video. It uses hand-written cases instead of
real tenders so it runs offline and gives the same output every time, which
makes it safe to rehearse against. Once the extractor is wired up, the only
thing that changes is where `CaseFacts` come from.

What it shows, in order:
  1. Batch 1 with an empty ledger    -> everything ambiguous needs a human
  2. A human decides, rules are drafted, conflicts shown, rules approved
  3. Batch 2 with those rules        -> automation rate climbs
  4. The scope guard refusing a case the rules were never approved for
  5. Idempotency: running batch 2 again changes nothing
  6. The audit: did the automation gain cost us accuracy?
"""

from __future__ import annotations

from datetime import date

from core import (
    AuditResult,
    BatchResult,
    CaseFacts,
    CaseOutcome,
    Disposition,
    ExceptionClass,
    Ledger,
    Scope,
    audit_sample,
    check,
    curve,
)

TODAY = date(2026, 12, 3)

SIM = ExceptionClass.AMBIGUOUS_SIMILARITY
THR = ExceptionClass.THRESHOLD_BOUNDARY


def rule(n: int) -> str:
    return "-" * n


def banner(title: str) -> None:
    print(f"\n{rule(72)}\n{title}\n{rule(72)}")


# ---------------------------------------------------------------- the cases

def batch_one() -> list[CaseFacts]:
    """Ten tenders. Six settle on hard facts, four need judgment."""
    return [
        CaseFacts("T-0101", SIM, "past_work", 0.62, "municipal", TODAY),
        CaseFacts("T-0102", SIM, "past_work", 0.48, "municipal", TODAY),
        CaseFacts("T-0103", THR, "turnover", 0.98, "state", TODAY),
        CaseFacts("T-0104", SIM, "past_work", 0.71, "municipal", TODAY),
    ]


def batch_two() -> list[CaseFacts]:
    return [
        CaseFacts("T-0201", SIM, "past_work", 0.55, "municipal", TODAY),
        CaseFacts("T-0202", SIM, "past_work", 0.83, "municipal", TODAY),
        CaseFacts("T-0203", THR, "turnover", 0.97, "state", TODAY),
        CaseFacts("T-0204", SIM, "past_work", 0.41, "municipal", TODAY),
        # Outside everything the rules were approved for:
        CaseFacts("T-0205", SIM, "past_work", 0.90, "psu", TODAY),
        CaseFacts("T-0206", SIM, "past_work", 0.30, "municipal", TODAY),
    ]


SETTLED_ON_FACTS = 6   # tenders in each batch decided without hitting an exception


def run_batch(led: Ledger, batch_id: str, cases: list[CaseFacts]) -> BatchResult:
    """Push one batch of exceptions through the approved rules."""
    outcomes = [
        CaseOutcome(f"{batch_id}-clear-{i}", Disposition.NOT_ELIGIBLE)
        for i in range(SETTLED_ON_FACTS)
    ]

    for facts in cases:
        disposition, used, considered = led.settle(facts, today=TODAY)
        oos = led.count_out_of_scope(considered)
        outcomes.append(
            CaseOutcome(
                case_id=facts.case_id,
                disposition=disposition,
                settled_by_rule=used.rule_id if used else None,
                out_of_scope_hits=oos,
            )
        )
        mark = used.rule_id if used else "queued for a human"
        print(f"  {facts.case_id}  {disposition.value:<13} {mark}")

    return BatchResult(batch_id, outcomes)


# ---------------------------------------------------------------- the script

def main() -> None:
    led = Ledger()

    banner("1. BATCH ONE — empty ledger, nothing has been learned yet")
    b1 = run_batch(led, "B1", batch_one())
    print(f"\n  automation rate: {b1.automation_rate:.0%}  ({b1.auto_handled}/{b1.total})")

    banner("2. A HUMAN DECIDES THE QUEUE, AND RULES ARE DRAFTED")

    # The expert resolves two of the four exceptions.
    led.resolve(batch_one()[0], Disposition.NEEDS_HUMAN, Disposition.ELIGIBLE,
                note="municipal stormwater is similar work to drainage")
    led.resolve(batch_one()[2], Disposition.NEEDS_HUMAN, Disposition.ELIGIBLE,
                note="turnover shortfall under 5% is accepted with a bank guarantee")
    print("  resolved T-0101 -> ELIGIBLE")
    print("  resolved T-0103 -> ELIGIBLE")

    r1 = led.propose(
        "Municipal stormwater and drainage works count as similar work for each "
        "other when the claimed value is at least 40% of the tender value.",
        SIM, Disposition.ELIGIBLE,
        Scope(criterion_kinds=("past_work",), client_types=("municipal",),
              value_ratio_min=0.40, expires_on=date(2027, 3, 31)),
        taught_by_case="T-0101",
    )
    r2 = led.propose(
        "A turnover shortfall of less than 5% against the stated floor is "
        "acceptable where a bank guarantee is offered.",
        THR, Disposition.ELIGIBLE,
        Scope(criterion_kinds=("turnover",), client_types=("state",),
              value_ratio_min=0.95, expires_on=date(2027, 3, 31)),
        taught_by_case="T-0103",
    )

    for candidate, taught in ((r1, batch_one()[0]), (r2, batch_one()[2])):
        print(f"\n  drafted {candidate.rule_id}: {candidate.stated}")
        report = check(candidate, led.rules, led.history, taught, today=TODAY)
        for line in report.render().splitlines():
            print(f"    {line}")
        led.approve(candidate.rule_id, approver="priyanshu")
        print(f"    -> approved by priyanshu")

    banner("3. BATCH TWO — the same loop, now with two approved rules")
    b2 = run_batch(led, "B2", batch_two())
    print(f"\n  automation rate: {b2.automation_rate:.0%}  ({b2.auto_handled}/{b2.total})")

    banner("4. THE SCOPE GUARD")
    print("  T-0205 is a PSU tender at 90% of value — the rule would have said")
    print("  ELIGIBLE, but it was only ever approved for municipal work, so it")
    print("  did not fire. T-0206 sits below the 40% floor, same story.")
    print(f"\n  out-of-scope attempts this batch: {b2.out_of_scope_attempts}")
    print("  (a non-zero count is the over-broad-automation signal working)")

    banner("5. IDEMPOTENCY — run batch two again, nothing should move")
    before = led.summary()
    for facts in batch_two():
        led.settle(facts, today=TODAY)
    led.propose(r1.stated, SIM, Disposition.ELIGIBLE, r1.scope, taught_by_case="T-0101")
    after = led.summary()
    moved = {k: (before[k], after[k]) for k in before if before[k] != after[k]}
    print(f"  rules before: {before['rules_total']}   rules after: {after['rules_total']}")
    print(f"  cases resolved before: {before['cases_resolved']}   after: {after['cases_resolved']}")
    print(f"  ledger entries that changed: {moved or 'none'}")

    banner("6. THE AUDIT — did the automation gain cost accuracy?")
    sample = audit_sample(b2, n=4, seed=7)
    said = {o.case_id: o.disposition for o in b2.outcomes if o.case_id in sample}
    # In the real run a human decides these blind. Here they agree, except one.
    human = dict(said)
    if sample:
        human[sample[0]] = (
            Disposition.NOT_ELIGIBLE
            if said[sample[0]] is Disposition.ELIGIBLE
            else Disposition.ELIGIBLE
        )
    audit = AuditResult(sampled=said, human=human)
    print(f"  sampled {audit.n} auto-handled cases (seed fixed before the run)")
    print(f"  disagreements: {audit.disagreements or 'none'}")
    print(f"  disagreement rate: {audit.disagreement_rate:.0%}")
    print(f"  false ELIGIBLE: {audit.false_eligible or 'none'}")

    banner("THE TWO NUMBERS")
    for row in curve([b1, b2]):
        print(f"  {row['batch']}: {row['automation_rate']:.0%} automated "
              f"({row['auto_handled']}/{row['total']}), "
              f"{row['queued']} queued, "
              f"{row['out_of_scope_attempts']} out-of-scope refusals")
    print(f"\n  audit disagreement on auto-handled cases: {audit.disagreement_rate:.0%}")
    print("\n  Automation up, disagreement flat, is the claim.")
    print("  Automation up with disagreement climbing means rules were approved too wide.")

    banner("THE RULE LEDGER")
    print(led.render_rules())


if __name__ == "__main__":
    main()
