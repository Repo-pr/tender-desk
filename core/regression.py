"""The regression harness — catching bad rules at approval time.

A blind audit (`core/metrics.py`) tells you what a rule got wrong *after*
you ran it. That is the last line of defence, not the first. This module
is the first: given a candidate rule, replay every case the system has
already seen against the ledger with that rule added, and surface what
would change.

The dangerous class is small and specific: a case that was `NOT_ELIGIBLE`
(whether by proposer, by an existing rule, or by a human) becoming
`ELIGIBLE` because of the new rule. In a compliance setting that is the
only kind of flip that costs money and trust.

A clean report is not a guarantee the rule is correct — only that it does
not contradict the cases it has been shown. That is still enough to block
the exact failure mode a blind audit caught here on 3 December 2026:
R-013 approved ELIGIBLE on a class R-007 already decided NOT_ELIGIBLE.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .scope import first_applicable
from .types import CaseFacts, Disposition, ResolvedCase, Rule, RuleStatus


@dataclass(frozen=True)
class Hit:
    """One case the candidate rule would change."""

    tender_id: str
    prior: Disposition
    after: Disposition
    settled_by: str | None            # which rule currently settles it
    source: str                       # "auto", "human", or "proposer"

    @property
    def dangerous(self) -> bool:
        """The compliance-sensitive direction only.

        A flip from NOT_ELIGIBLE to ELIGIBLE wrongly clears a bidder. The
        other direction merely re-queues a case for human review, which is
        annoying, not unsafe.
        """
        return (self.prior is Disposition.NOT_ELIGIBLE
                and self.after is Disposition.ELIGIBLE)

    def to_dict(self) -> dict:
        return {
            "tender_id": self.tender_id,
            "prior": self.prior.value,
            "after": self.after.value,
            "settled_by": self.settled_by,
            "source": self.source,
            "dangerous": self.dangerous,
        }


@dataclass
class Report:
    hits: list[Hit] = field(default_factory=list)
    checked: int = 0

    @property
    def dangerous(self) -> list[Hit]:
        return [h for h in self.hits if h.dangerous]

    @property
    def safe(self) -> list[Hit]:
        return [h for h in self.hits if not h.dangerous]

    @property
    def ok(self) -> bool:
        """True iff approving the candidate causes no dangerous flips.

        A rule that would silently flip even one already-decided tender
        from NOT_ELIGIBLE to ELIGIBLE is refused outright. That is the
        single invariant this harness exists to enforce.
        """
        return not self.dangerous

    def to_dict(self) -> dict:
        return {
            "checked": self.checked,
            "dangerous": [h.to_dict() for h in self.dangerous],
            "safe": [h.to_dict() for h in self.safe],
            "ok": self.ok,
        }

    def render(self) -> str:
        if not self.hits:
            return f"Checked {self.checked} prior case(s). Nothing would change."

        lines = [f"Checked {self.checked} prior case(s)."]
        if self.dangerous:
            lines.append(
                f"REFUSED — {len(self.dangerous)} case(s) would flip from "
                f"NOT_ELIGIBLE to ELIGIBLE:")
            for h in self.dangerous:
                lines.append(f"  - {h.tender_id} (source: {h.source}"
                             + (f", was settled by {h.settled_by}" if h.settled_by else "")
                             + ")")
        if self.safe:
            lines.append(f"{len(self.safe)} benign change(s) — "
                         f"cases returning to the queue:")
            for h in self.safe[:5]:
                lines.append(f"  - {h.tender_id}: {h.prior.value} -> {h.after.value}")
            if len(self.safe) > 5:
                lines.append(f"  ... and {len(self.safe) - 5} more")
        return "\n".join(lines)


@dataclass
class PriorCase:
    """One already-decided case, as seen by the regression harness."""

    tender_id: str
    facts: CaseFacts
    disposition: Disposition        # what the system actually did
    source: str                     # "auto" | "human" | "proposer"
    settled_by: str | None = None   # rule id, if a rule decided it


def analyse(
    candidate: Rule,
    approved: list[Rule],
    priors: list[PriorCase],
    today: date | None = None,
) -> Report:
    """Would `candidate` change how `priors` came out, given `approved`?

    The candidate is treated as if newly approved and *first* in the list.
    That is the worst case — if it does no harm even when it is the first
    rule the guard considers, it does no harm wherever it ends up.
    """
    report = Report(checked=len(priors))

    candidate_now = Rule(
        rule_id=candidate.rule_id,
        stated=candidate.stated,
        applies_to_class=candidate.applies_to_class,
        decides=candidate.decides,
        scope=candidate.scope,
        taught_by_case=candidate.taught_by_case,
        proposed_at=candidate.proposed_at,
        status=RuleStatus.APPROVED,          # pretend it is live, for the probe
    )
    new_order = [candidate_now, *approved]

    for prior in priors:
        rule, _ = first_applicable(new_order, prior.facts, today=today)
        if rule is None or rule.rule_id != candidate.rule_id:
            continue   # the candidate would not fire here, so nothing changes

        new_disposition = rule.decides
        if new_disposition is prior.disposition:
            continue   # same answer, different path — not a flip

        report.hits.append(Hit(
            tender_id=prior.tender_id,
            prior=prior.disposition,
            after=new_disposition,
            settled_by=prior.settled_by,
            source=prior.source,
        ))

    return report


def priors_from_history(
    history: list[ResolvedCase],
    auto_settled: dict[str, tuple[CaseFacts, Disposition, str | None]] | None = None,
) -> list[PriorCase]:
    """Build the input for `analyse` from what the ledger and desk hold.

    Human-resolved cases come from the ledger's history. Auto-settled
    cases — tenders a rule decided without a human — must be supplied by
    whatever stores the run (the console's `tenders` dict, typically).
    """
    out: list[PriorCase] = []
    for case in history:
        out.append(PriorCase(
            tender_id=case.case_id,
            facts=case.facts,
            disposition=case.human_disposition,
            source="human",
        ))
    if auto_settled:
        in_history = {c.case_id for c in history}
        for tender_id, (facts, disposition, rule_id) in auto_settled.items():
            if tender_id in in_history:
                continue   # the human's call outranks the auto one
            out.append(PriorCase(
                tender_id=tender_id,
                facts=facts,
                disposition=disposition,
                source="auto",
                settled_by=rule_id,
            ))
    return out
