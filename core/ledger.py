"""The rule ledger.

Append-only in spirit: rules are never edited in place, only superseded. The
file on disk is the audit trail, and it is plain JSON so it can be read on
screen during the demo without a viewer.

Two invariants this module enforces, rather than trusting callers:

  * a rule does nothing until a human approves it
  * re-running the same batch does not duplicate rules or re-queue cases
    a human already resolved
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from .scope import ScopeDecision, first_applicable
from .types import (
    CaseFacts,
    Disposition,
    ExceptionClass,
    ResolvedCase,
    Rule,
    RuleStatus,
    Scope,
)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class Ledger:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else None
        self.rules: list[Rule] = []
        self.history: list[ResolvedCase] = []
        if self.path and self.path.exists():
            self.load()

    # ---------- persistence ----------

    def load(self) -> None:
        data = json.loads(self.path.read_text())
        self.rules = [Rule.from_dict(r) for r in data.get("rules", [])]
        self.history = [ResolvedCase.from_dict(c) for c in data.get("history", [])]

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "rules": [r.to_dict() for r in self.rules],
            "history": [c.to_dict() for c in self.history],
        }
        self.path.write_text(json.dumps(payload, indent=2))

    # ---------- lookups ----------

    def get(self, rule_id: str) -> Rule | None:
        return next((r for r in self.rules if r.rule_id == rule_id), None)

    @property
    def approved(self) -> list[Rule]:
        return [r for r in self.rules if r.status is RuleStatus.APPROVED]

    def next_rule_id(self) -> str:
        return f"R-{len(self.rules) + 1:03d}"

    # ---------- rule lifecycle ----------

    def propose(
        self,
        stated: str,
        applies_to_class: ExceptionClass,
        decides: Disposition,
        scope: Scope,
        taught_by_case: str,
    ) -> Rule:
        """Record a candidate rule. It cannot fire yet.

        Idempotent on (taught_by_case, stated): proposing the same rule from
        the same case twice returns the existing one, so re-running a batch
        does not litter the ledger.
        """
        for r in self.rules:
            if r.taught_by_case == taught_by_case and r.stated == stated:
                return r

        rule = Rule(
            rule_id=self.next_rule_id(),
            stated=stated,
            applies_to_class=applies_to_class,
            decides=decides,
            scope=scope,
            taught_by_case=taught_by_case,
            proposed_at=_now(),
            status=RuleStatus.PROPOSED,
        )
        self.rules.append(rule)
        return rule

    def approve(self, rule_id: str, approver: str, supersedes: str | None = None) -> Rule:
        """A human signs a rule into effect. Only this makes it live."""
        rule = self.get(rule_id)
        if rule is None:
            raise KeyError(f"no such rule: {rule_id}")
        if rule.status is RuleStatus.APPROVED:
            return rule
        if rule.status is RuleStatus.REJECTED:
            raise ValueError(f"{rule_id} was rejected; propose a new rule instead")

        if supersedes:
            old = self.get(supersedes)
            if old is None:
                raise KeyError(f"cannot supersede unknown rule: {supersedes}")
            old.status = RuleStatus.SUPERSEDED
            rule.supersedes = supersedes

        rule.status = RuleStatus.APPROVED
        rule.approved_by = approver
        rule.approved_at = _now()
        return rule

    def reject(self, rule_id: str, approver: str) -> Rule:
        rule = self.get(rule_id)
        if rule is None:
            raise KeyError(f"no such rule: {rule_id}")
        rule.status = RuleStatus.REJECTED
        rule.approved_by = approver
        rule.approved_at = _now()
        return rule

    # ---------- running ----------

    def settle(
        self, facts: CaseFacts, today: date | None = None
    ) -> tuple[Disposition, Rule | None, list[tuple[Rule, ScopeDecision]]]:
        """Try to settle one exception with the approved rules.

        Records the outcome against each rule as it goes, keyed by case id, so
        running the same batch twice leaves every counter where it was.

        Returns the disposition, the rule that decided it (if any), and every
        (rule, decision) pair considered, for the run log.
        """
        rule, considered = first_applicable(self.approved, facts, today)

        for candidate, decision in considered:
            if decision.out_of_scope:
                candidate.mark_out_of_scope(facts.case_id)

        if rule is None:
            return Disposition.NEEDS_HUMAN, None, considered

        rule.mark_applied(facts.case_id)
        return rule.decides, rule, considered

    @staticmethod
    def count_out_of_scope(considered: list[tuple[Rule, ScopeDecision]]) -> int:
        """How many rules wanted this case but were stopped by their scope."""
        return sum(1 for _, d in considered if d.out_of_scope)

    # ---------- history ----------

    def resolve(
        self,
        facts: CaseFacts,
        proposed: Disposition,
        human: Disposition,
        note: str = "",
    ) -> ResolvedCase:
        """Record a human decision. Idempotent on case_id.

        Re-running a batch must not re-queue a case a human already settled,
        so a second resolve of the same case returns the original record
        unchanged rather than appending a duplicate.
        """
        existing = next((c for c in self.history if c.case_id == facts.case_id), None)
        if existing is not None:
            return existing

        case = ResolvedCase(
            case_id=facts.case_id,
            facts=facts,
            proposed_disposition=proposed,
            human_disposition=human,
            resolved_at=_now(),
            note=note,
        )
        self.history.append(case)
        return case

    def already_resolved(self, case_id: str) -> bool:
        return any(c.case_id == case_id for c in self.history)

    # ---------- reporting ----------

    def summary(self) -> dict[str, int]:
        return {
            "rules_total": len(self.rules),
            "rules_approved": len(self.approved),
            "rules_proposed": sum(1 for r in self.rules if r.status is RuleStatus.PROPOSED),
            "rules_rejected": sum(1 for r in self.rules if r.status is RuleStatus.REJECTED),
            "rules_superseded": sum(1 for r in self.rules if r.status is RuleStatus.SUPERSEDED),
            "cases_resolved": len(self.history),
            "out_of_scope_attempts": sum(r.out_of_scope_attempts for r in self.rules),
        }

    def render_rules(self) -> str:
        """The demo screen: the ledger in plain English."""
        if not self.approved:
            return "No approved rules yet."
        lines = []
        for r in self.approved:
            lines.append(f"[{r.rule_id}] {r.stated}")
            lines.append(
                f"    class={r.applies_to_class.value} decides={r.decides.value} "
                f"taught by {r.taught_by_case}, approved by {r.approved_by} at {r.approved_at}"
            )
            lines.append(
                f"    applied {r.times_applied}x, refused out of scope {r.out_of_scope_attempts}x"
            )
        return "\n".join(lines)
