"""Conflict detection, run before a human is asked to approve a rule.

Three questions from the spec, in the order a reviewer should see them:

  1. Is this already covered by an approved rule?
  2. Would this rule have changed any case a human already decided?
  3. Is the scope wider than the single case that taught it?

None of these block approval. They are shown to the approver so the tick is
informed. An approver who widens a scope knowingly is fine; one who does it
without being told is how over-broad automation happens.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .scope import evaluate
from .types import CaseFacts, ResolvedCase, Rule, RuleStatus, Scope


def scope_covers(outer: Scope, inner: Scope) -> bool:
    """True if every case `inner` admits is also admitted by `outer`.

    Unconstrained (None) is the widest possible value on a dimension, so an
    outer None covers anything, and an inner None can only be covered by an
    outer None.
    """
    if outer.criterion_kinds is not None:
        if inner.criterion_kinds is None:
            return False
        if not set(inner.criterion_kinds).issubset(set(outer.criterion_kinds)):
            return False

    if outer.client_types is not None:
        if inner.client_types is None:
            return False
        if not set(inner.client_types).issubset(set(outer.client_types)):
            return False

    if outer.categories is not None:
        if inner.categories is None:
            return False
        if not {c.lower() for c in inner.categories}.issubset(
                {c.lower() for c in outer.categories}):
            return False

    if outer.value_ratio_min is not None:
        # A lower floor admits more cases.
        if inner.value_ratio_min is None or inner.value_ratio_min < outer.value_ratio_min:
            return False

    if outer.value_ratio_max is not None:
        # A higher ceiling admits more cases.
        if inner.value_ratio_max is None or inner.value_ratio_max > outer.value_ratio_max:
            return False

    if outer.expires_on is not None:
        if inner.expires_on is None or inner.expires_on > outer.expires_on:
            return False

    return True


@dataclass
class ConflictReport:
    """What the approver is shown before they decide."""

    covered_by: list[str] = field(default_factory=list)
    would_change: list[tuple[str, str, str]] = field(default_factory=list)
    broader_than_teaching_case: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not (self.covered_by or self.would_change or self.broader_than_teaching_case)

    def render(self) -> str:
        """Plain text for the approval screen and the run log."""
        if self.clean:
            return "No conflicts found."
        lines: list[str] = []
        if self.covered_by:
            lines.append("Already covered by: " + ", ".join(self.covered_by))
            lines.append("  -> consider approving this as a replacement (supersedes).")
        if self.would_change:
            lines.append(f"Would have changed {len(self.would_change)} already-decided case(s):")
            for case_id, human, rule_says in self.would_change:
                lines.append(f"  - {case_id}: human said {human}, this rule says {rule_says}")
        if self.broader_than_teaching_case:
            lines.append("Scope is wider than the case that taught it:")
            for note in self.broader_than_teaching_case:
                lines.append(f"  - {note}")
        return "\n".join(lines)


def check(
    candidate: Rule,
    existing: list[Rule],
    history: list[ResolvedCase],
    teaching_facts: CaseFacts | None = None,
    today: date | None = None,
) -> ConflictReport:
    """Build the report shown to the approver."""
    report = ConflictReport()

    # 1. Coverage by an existing approved rule for the same class.
    for rule in existing:
        if rule.status is not RuleStatus.APPROVED:
            continue
        if rule.applies_to_class is not candidate.applies_to_class:
            continue
        if rule.rule_id == candidate.rule_id:
            continue
        if scope_covers(rule.scope, candidate.scope):
            report.covered_by.append(rule.rule_id)

    # 2. Retroactive disagreement with decisions a human already made.
    # We ask the scope guard the same question it will be asked at run time,
    # with the candidate treated as approved so the scope is what is tested.
    probe = Rule(
        rule_id=candidate.rule_id,
        stated=candidate.stated,
        applies_to_class=candidate.applies_to_class,
        decides=candidate.decides,
        scope=candidate.scope,
        taught_by_case=candidate.taught_by_case,
        proposed_at=candidate.proposed_at,
        status=RuleStatus.APPROVED,
    )
    for case in history:
        if not evaluate(probe, case.facts, today).applies:
            continue
        if candidate.decides is not case.human_disposition:
            report.would_change.append(
                (case.case_id, case.human_disposition.value, candidate.decides.value)
            )

    # 3. Scope wider than the evidence behind it.
    if teaching_facts is not None:
        s = candidate.scope
        if s.criterion_kinds is None and teaching_facts.criterion_kind is not None:
            report.broader_than_teaching_case.append(
                f"unconstrained on criterion_kind; taught by a {teaching_facts.criterion_kind!r} case"
            )
        elif s.criterion_kinds is not None and teaching_facts.criterion_kind is not None:
            extra = set(s.criterion_kinds) - {teaching_facts.criterion_kind}
            if extra:
                report.broader_than_teaching_case.append(
                    f"criterion_kinds adds {sorted(extra)} beyond the taught {teaching_facts.criterion_kind!r}"
                )

        if s.client_types is None and teaching_facts.client_type is not None:
            report.broader_than_teaching_case.append(
                f"unconstrained on client_type; taught by a {teaching_facts.client_type!r} case"
            )
        elif s.client_types is not None and teaching_facts.client_type is not None:
            extra = set(s.client_types) - {teaching_facts.client_type}
            if extra:
                report.broader_than_teaching_case.append(
                    f"client_types adds {sorted(extra)} beyond the taught {teaching_facts.client_type!r}"
                )

        if s.categories is None and teaching_facts.categories:
            report.broader_than_teaching_case.append(
                f"unconstrained on work category; taught by a "
                f"{list(teaching_facts.categories)} case"
            )
        elif s.categories is not None and teaching_facts.categories:
            extra = {c.lower() for c in s.categories} - {
                c.lower() for c in teaching_facts.categories}
            if extra:
                report.broader_than_teaching_case.append(
                    f"categories adds {sorted(extra)} beyond the taught "
                    f"{list(teaching_facts.categories)}"
                )

        if s.value_ratio_min is None and teaching_facts.value_ratio is not None:
            report.broader_than_teaching_case.append(
                f"no value_ratio floor; taught by a case at {teaching_facts.value_ratio}"
            )

    return report
