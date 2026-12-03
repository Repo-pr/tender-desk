"""The scope guard.

This is the piece that makes the automation claim defensible. A rule only
fires inside the boundary a human approved for it. When a rule matches on
exception class but falls outside its declared scope, that is recorded as an
out-of-scope attempt and the case goes back to a human.

Those attempts are the over-broad-automation signal. A non-zero count is an
honest finding, not an embarrassment: it means a rule was approved wider in
spirit than its declared scope, and the guard caught it instead of silently
making a wrong call.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .types import CaseFacts, Rule, RuleStatus


@dataclass(frozen=True)
class ScopeDecision:
    """Result of asking "may this rule decide this case?".

    applies        - the rule may fire
    out_of_scope   - the rule wanted this case (class matched) but was
                     stopped by its own declared boundary
    reason         - human-readable, goes straight into the run log
    """

    applies: bool
    out_of_scope: bool
    reason: str


def evaluate(rule: Rule, facts: CaseFacts, today: date | None = None) -> ScopeDecision:
    """Decide whether `rule` is allowed to settle `facts`.

    Order matters. We check approval and class first, because a rule that was
    never approved or belongs to another class was never a candidate at all,
    and counting it as an out-of-scope attempt would inflate that signal.
    """
    today = today or date.today()

    if rule.status is not RuleStatus.APPROVED:
        return ScopeDecision(False, False, f"rule {rule.rule_id} is {rule.status.value}, not approved")

    if rule.applies_to_class is not facts.exception_class:
        return ScopeDecision(
            False,
            False,
            f"rule {rule.rule_id} is for {rule.applies_to_class.value}, case is {facts.exception_class.value}",
        )

    # From here the rule is a genuine candidate. Anything that stops it now is
    # the scope doing its job, and is worth counting.
    s = rule.scope

    if s.expires_on is not None and today > s.expires_on:
        return ScopeDecision(False, True, f"rule {rule.rule_id} expired on {s.expires_on.isoformat()}")

    if s.criterion_kinds is not None:
        if facts.criterion_kind is None:
            return ScopeDecision(False, True, f"case {facts.case_id} has no criterion_kind to match")
        if facts.criterion_kind not in s.criterion_kinds:
            return ScopeDecision(
                False,
                True,
                f"criterion_kind {facts.criterion_kind!r} outside {list(s.criterion_kinds)}",
            )

    if s.client_types is not None:
        if facts.client_type is None:
            return ScopeDecision(False, True, f"case {facts.case_id} has no client_type to match")
        if facts.client_type not in s.client_types:
            return ScopeDecision(
                False,
                True,
                f"client_type {facts.client_type!r} outside {list(s.client_types)}",
            )

    # The category the clause actually asked for. Without this a rule about
    # drainage work could settle a water-supply tender, which is exactly how
    # the first audit failure happened.
    if s.categories is not None:
        if not facts.categories:
            return ScopeDecision(False, True, f"case {facts.case_id} names no work category")
        wanted = {c.lower() for c in s.categories}
        asked = {c.lower() for c in facts.categories}
        if not (wanted & asked):
            return ScopeDecision(
                False,
                True,
                f"categories {sorted(asked)} outside {sorted(wanted)}",
            )

    if s.value_ratio_min is not None:
        if facts.value_ratio is None:
            return ScopeDecision(False, True, f"case {facts.case_id} has no value_ratio to match")
        if facts.value_ratio < s.value_ratio_min:
            return ScopeDecision(
                False,
                True,
                f"value_ratio {facts.value_ratio} below floor {s.value_ratio_min}",
            )

    # An upper bound, so a permissive rule need not swallow every larger
    # ratio and contradict the restrictive rules above it.
    if s.value_ratio_max is not None:
        if facts.value_ratio is None:
            return ScopeDecision(False, True, f"case {facts.case_id} has no value_ratio to match")
        if facts.value_ratio > s.value_ratio_max:
            return ScopeDecision(
                False,
                True,
                f"value_ratio {facts.value_ratio} above ceiling {s.value_ratio_max}",
            )

    return ScopeDecision(True, False, f"rule {rule.rule_id} applies within scope")


def first_applicable(
    rules: list[Rule], facts: CaseFacts, today: date | None = None
) -> tuple[Rule | None, list[tuple[Rule, ScopeDecision]]]:
    """Find the one rule allowed to settle this case.

    Returns the winning rule (or None) plus every (rule, decision) pair
    considered, so the run log can show what was weighed and why it was
    refused. Pairing the rule with its own decision — rather than returning a
    bare list to be zipped later — is what keeps out-of-scope attempts
    attributed to the rule that actually caused them.
    """
    considered: list[tuple[Rule, ScopeDecision]] = []
    for rule in rules:
        d = evaluate(rule, facts, today)
        considered.append((rule, d))
        if d.applies:
            return rule, considered
    return None, considered
