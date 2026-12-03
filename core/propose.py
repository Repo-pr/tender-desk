"""From criteria to a disposition.

The ordering rules here are the heart of the thing, and both are deliberate:

  A clean failure outranks an open question. If the bidder holds Class-II
  and the tender demands Class-I, there is no point asking a human whether
  a drainage job counts as similar work. The tender is out on arithmetic,
  and a human's attention is the scarcest thing in the system.

  Absence is never eligibility. No criteria found, a debarment status not
  checked, a clause that would not parse — each of those sends the tender
  to a human. ELIGIBLE is only ever reached by positively meeting every
  criterion that was read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .criteria import BidderProfile, CheckOutcome, CheckResult, TenderCriterion, check
from .types import CaseFacts, Disposition, ExceptionClass


@dataclass
class Proposal:
    tender_id: str
    disposition: Disposition
    checks: list[CheckResult] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    exception_class: ExceptionClass | None = None
    facts: CaseFacts | None = None

    @property
    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if c.outcome is CheckOutcome.FAILED]

    @property
    def open_questions(self) -> list[CheckResult]:
        return [c for c in self.checks if c.undecided]

    def render(self) -> str:
        lines = [f"{self.tender_id}: {self.disposition.value}"]
        for reason in self.reasons:
            lines.append(f"  - {reason}")
        return "\n".join(lines)


def propose(
    tender_id: str,
    criteria: list[TenderCriterion],
    profile: BidderProfile,
    *,
    tender_value_inr: int | None = None,
    client_type: str | None = None,
    as_of: date | None = None,
) -> Proposal:
    """Decide a tender, or refuse to."""

    # Debarment comes first: a debarred bidder is out whatever the criteria
    # say, and an unchecked status is not something to decide around.
    if profile.blacklisted:
        return Proposal(
            tender_id,
            Disposition.NOT_ELIGIBLE,
            reasons=[f"{profile.legal_name} appears on the debarment list"],
        )

    if not profile.debarment_checked:
        return Proposal(
            tender_id,
            Disposition.NEEDS_HUMAN,
            reasons=["debarment status was not checked for this run"],
            exception_class=ExceptionClass.ENTITY_UNRESOLVED,
            facts=CaseFacts(tender_id, ExceptionClass.ENTITY_UNRESOLVED,
                            client_type=client_type, as_of=as_of),
        )

    if not criteria:
        return Proposal(
            tender_id,
            Disposition.NEEDS_HUMAN,
            reasons=["no eligibility criteria could be read from this tender"],
            exception_class=ExceptionClass.UNPARSEABLE_CRITERION,
            facts=CaseFacts(tender_id, ExceptionClass.UNPARSEABLE_CRITERION,
                            client_type=client_type, as_of=as_of),
        )

    checks = [check(c, profile, as_of) for c in criteria]

    failed = [c for c in checks if c.outcome is CheckOutcome.FAILED]
    if failed:
        return Proposal(
            tender_id,
            Disposition.NOT_ELIGIBLE,
            checks=checks,
            reasons=[c.reason for c in failed],
        )

    undecided = [c for c in checks if c.undecided]
    if undecided:
        first = undecided[0]
        criterion = _criterion_of(criteria, first.criterion_id)
        return Proposal(
            tender_id,
            Disposition.NEEDS_HUMAN,
            checks=checks,
            reasons=[c.reason for c in undecided],
            exception_class=first.exception_class,
            facts=CaseFacts(
                case_id=tender_id,
                exception_class=first.exception_class or ExceptionClass.UNPARSEABLE_CRITERION,
                criterion_kind=criterion.kind if criterion else None,
                value_ratio=_value_ratio(first, profile, tender_value_inr),
                client_type=client_type,
                categories=_categories_of(criterion),
                as_of=as_of,
            ),
        )

    return Proposal(
        tender_id,
        Disposition.ELIGIBLE,
        checks=checks,
        reasons=[c.reason for c in checks],
    )


def _criterion_of(criteria: list[TenderCriterion],
                  criterion_id: str) -> TenderCriterion | None:
    return next((c for c in criteria if c.criterion_id == criterion_id), None)


def _categories_of(criterion: TenderCriterion | None) -> tuple[str, ...] | None:
    """The work categories the clause asked for.

    This travels with the case so a learned rule can be bounded to the kind
    of work it was actually taught about. A rule about drainage settling a
    water-supply tender was a real audit failure, and this is what the scope
    guard needs to prevent it.
    """
    if criterion is None or not criterion.parsed:
        return None
    raw = criterion.parsed.get("categories")
    if not isinstance(raw, list):
        return None
    cats = tuple(str(c).strip().lower() for c in raw if str(c).strip())
    return cats or None


def _value_ratio(
    result: CheckResult, profile: BidderProfile, tender_value_inr: int | None
) -> float | None:
    """Largest cited past work as a share of the tender's value.

    This is the number the scope guard tests when a learned similarity rule
    says something like "counts when the claimed value is at least 40% of
    the tender value". Returns None when it cannot be computed, and a None
    can never satisfy a scope constraint — absence is refusal.
    """
    if not tender_value_inr or tender_value_inr <= 0 or not result.evidence:
        return None
    cited = [w for w in profile.past_work if w.get("id") in result.evidence]
    if not cited:
        return None
    return max(w.get("value_inr", 0) for w in cited) / tender_value_inr
