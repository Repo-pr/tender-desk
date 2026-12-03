"""Tender eligibility agent — offline core.

No network, no model calls, no third-party packages. Everything in this
package can be unit-tested on a laptop with no API keys, which is why it is
the part that was built first.
"""

from .types import (
    CaseFacts,
    Disposition,
    ExceptionClass,
    ResolvedCase,
    Rule,
    RuleStatus,
    Scope,
)
from .scope import ScopeDecision, evaluate, first_applicable
from .conflict import ConflictReport, check, scope_covers
from .ledger import Ledger
from .regression import Hit as RegressionHit
from .regression import PriorCase, Report as RegressionReport
from .regression import analyse as regression_analyse
from .regression import priors_from_history
from .metrics import (
    AuditResult,
    BatchResult,
    CaseOutcome,
    audit_sample,
    curve,
    spread,
)

__all__ = [
    "CaseFacts",
    "Disposition",
    "ExceptionClass",
    "ResolvedCase",
    "Rule",
    "RuleStatus",
    "Scope",
    "ScopeDecision",
    "evaluate",
    "first_applicable",
    "ConflictReport",
    "check",
    "scope_covers",
    "Ledger",
    "PriorCase",
    "RegressionHit",
    "RegressionReport",
    "regression_analyse",
    "priors_from_history",
    "AuditResult",
    "BatchResult",
    "CaseOutcome",
    "audit_sample",
    "curve",
    "spread",
]
