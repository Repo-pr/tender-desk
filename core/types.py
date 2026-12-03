"""Core data types for the tender eligibility agent.

Everything here is plain stdlib. No model calls, no network, no dependencies,
so all of it is unit-testable offline and fast to explain.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date
from enum import Enum
from typing import Any


class Disposition(str, Enum):
    """The only three answers the system is allowed to give."""

    ELIGIBLE = "ELIGIBLE"
    NOT_ELIGIBLE = "NOT_ELIGIBLE"
    NEEDS_HUMAN = "NEEDS_HUMAN"


class ExceptionClass(str, Enum):
    """Closed set. Adding one mid-run invalidates earlier measurements."""

    AMBIGUOUS_SIMILARITY = "AMBIGUOUS_SIMILARITY"
    THRESHOLD_BOUNDARY = "THRESHOLD_BOUNDARY"
    UNPARSEABLE_CRITERION = "UNPARSEABLE_CRITERION"
    MISSING_DOCUMENT = "MISSING_DOCUMENT"
    CONFLICTING_CRITERIA = "CONFLICTING_CRITERIA"
    STALE_OR_AMENDED = "STALE_OR_AMENDED"
    ENTITY_UNRESOLVED = "ENTITY_UNRESOLVED"


class RuleStatus(str, Enum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"


@dataclass(frozen=True)
class Scope:
    """The declared safe boundary of a rule.

    A constraint left as None means "this rule does not restrict on that
    dimension". Every non-None constraint must be satisfied for the rule to
    fire. Keeping them explicit is what makes over-broad application
    detectable instead of invisible.

    `categories` and `value_ratio_max` were added after a blind audit found
    two false approvals. Without a category dimension a rule about drainage
    work could fire on a water-supply tender; without an upper bound, every
    permissive rule swallowed the high ratios and contradicted the
    restrictive ones. Both failures were boundaries the model could not say.
    """

    criterion_kinds: tuple[str, ...] | None = None
    value_ratio_min: float | None = None
    value_ratio_max: float | None = None
    client_types: tuple[str, ...] | None = None
    categories: tuple[str, ...] | None = None
    expires_on: date | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_kinds": list(self.criterion_kinds) if self.criterion_kinds else None,
            "value_ratio_min": self.value_ratio_min,
            "value_ratio_max": self.value_ratio_max,
            "client_types": list(self.client_types) if self.client_types else None,
            "categories": list(self.categories) if self.categories else None,
            "expires_on": self.expires_on.isoformat() if self.expires_on else None,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "Scope":
        return Scope(
            criterion_kinds=tuple(d["criterion_kinds"]) if d.get("criterion_kinds") else None,
            value_ratio_min=d.get("value_ratio_min"),
            value_ratio_max=d.get("value_ratio_max"),
            client_types=tuple(d["client_types"]) if d.get("client_types") else None,
            categories=tuple(d["categories"]) if d.get("categories") else None,
            expires_on=date.fromisoformat(d["expires_on"]) if d.get("expires_on") else None,
        )

    def dimensions_used(self) -> set[str]:
        """Which dimensions this scope actually constrains."""
        used = set()
        if self.criterion_kinds is not None:
            used.add("criterion_kinds")
        if self.value_ratio_min is not None:
            used.add("value_ratio_min")
        if self.value_ratio_max is not None:
            used.add("value_ratio_max")
        if self.client_types is not None:
            used.add("client_types")
        if self.categories is not None:
            used.add("categories")
        return used


@dataclass
class Rule:
    """A rule learned from one human correction.

    It does nothing until `status` is APPROVED. That is enforced in
    scope.evaluate(), not by convention.
    """

    rule_id: str
    stated: str
    applies_to_class: ExceptionClass
    decides: Disposition
    scope: Scope
    taught_by_case: str
    proposed_at: str
    status: RuleStatus = RuleStatus.PROPOSED
    approved_by: str | None = None
    approved_at: str | None = None
    supersedes: str | None = None
    applied_to: list[str] = field(default_factory=list)
    out_of_scope_cases: list[str] = field(default_factory=list)

    @property
    def times_applied(self) -> int:
        """Distinct cases this rule has settled.

        Derived from `applied_to` rather than counted, so re-running a batch
        does not inflate it. The idempotency claim has to hold for the
        statistics too, not just the stored rules.
        """
        return len(self.applied_to)

    @property
    def out_of_scope_attempts(self) -> int:
        return len(self.out_of_scope_cases)

    def mark_applied(self, case_id: str) -> None:
        if case_id not in self.applied_to:
            self.applied_to.append(case_id)

    def mark_out_of_scope(self, case_id: str) -> None:
        if case_id not in self.out_of_scope_cases:
            self.out_of_scope_cases.append(case_id)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["applies_to_class"] = self.applies_to_class.value
        d["decides"] = self.decides.value
        d["status"] = self.status.value
        d["scope"] = self.scope.to_dict()
        return d

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "Rule":
        return Rule(
            rule_id=d["rule_id"],
            stated=d["stated"],
            applies_to_class=ExceptionClass(d["applies_to_class"]),
            decides=Disposition(d["decides"]),
            scope=Scope.from_dict(d["scope"]),
            taught_by_case=d["taught_by_case"],
            proposed_at=d["proposed_at"],
            status=RuleStatus(d["status"]),
            approved_by=d.get("approved_by"),
            approved_at=d.get("approved_at"),
            supersedes=d.get("supersedes"),
            applied_to=list(d.get("applied_to", [])),
            out_of_scope_cases=list(d.get("out_of_scope_cases", [])),
        )


@dataclass(frozen=True)
class CaseFacts:
    """What one tender case presents to the scope guard.

    Fields that a tender simply does not have stay None. A None fact can
    never satisfy a constraint — the guard refuses rather than assumes.
    """

    case_id: str
    exception_class: ExceptionClass
    criterion_kind: str | None = None
    value_ratio: float | None = None
    client_type: str | None = None
    categories: tuple[str, ...] | None = None
    as_of: date | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "exception_class": self.exception_class.value,
            "criterion_kind": self.criterion_kind,
            "value_ratio": self.value_ratio,
            "client_type": self.client_type,
            "categories": list(self.categories) if self.categories else None,
            "as_of": self.as_of.isoformat() if self.as_of else None,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "CaseFacts":
        return CaseFacts(
            case_id=d["case_id"],
            exception_class=ExceptionClass(d["exception_class"]),
            criterion_kind=d.get("criterion_kind"),
            value_ratio=d.get("value_ratio"),
            client_type=d.get("client_type"),
            categories=tuple(d["categories"]) if d.get("categories") else None,
            as_of=date.fromisoformat(d["as_of"]) if d.get("as_of") else None,
        )


@dataclass
class ResolvedCase:
    """A case a human has already decided. The ledger's history.

    `human_disposition` is the ground truth we measure against and the
    material the rule discoverer learns from.
    """

    case_id: str
    facts: CaseFacts
    proposed_disposition: Disposition
    human_disposition: Disposition
    resolved_at: str
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "facts": self.facts.to_dict(),
            "proposed_disposition": self.proposed_disposition.value,
            "human_disposition": self.human_disposition.value,
            "resolved_at": self.resolved_at,
            "note": self.note,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "ResolvedCase":
        return ResolvedCase(
            case_id=d["case_id"],
            facts=CaseFacts.from_dict(d["facts"]),
            proposed_disposition=Disposition(d["proposed_disposition"]),
            human_disposition=Disposition(d["human_disposition"]),
            resolved_at=d["resolved_at"],
            note=d.get("note", ""),
        )
