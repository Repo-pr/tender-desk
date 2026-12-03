"""The two numbers, and the honesty checks around them.

Automation rate on its own is not a result: it can be driven to 100% by
approving reckless rules. It is only meaningful next to the rate at which the
auto-handled cases disagree with a human.

Everything here is pure arithmetic over run records, so it can be tested
without any model calls.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from statistics import mean, pstdev

from .types import Disposition


@dataclass
class CaseOutcome:
    """One tender's journey through one batch."""

    case_id: str
    disposition: Disposition
    settled_by_rule: str | None = None   # rule_id, if a learned rule decided it
    out_of_scope_hits: int = 0           # rules that wanted it but were refused

    @property
    def auto_handled(self) -> bool:
        """Reached a final answer without a human."""
        return self.disposition is not Disposition.NEEDS_HUMAN


@dataclass
class BatchResult:
    batch_id: str
    outcomes: list[CaseOutcome] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.outcomes)

    @property
    def auto_handled(self) -> int:
        return sum(1 for o in self.outcomes if o.auto_handled)

    @property
    def queued(self) -> int:
        return self.total - self.auto_handled

    @property
    def automation_rate(self) -> float:
        """Share of the batch settled without a human. 0.0 on an empty batch."""
        return self.auto_handled / self.total if self.total else 0.0

    @property
    def out_of_scope_attempts(self) -> int:
        """Times a rule matched on class but was stopped by its own scope."""
        return sum(o.out_of_scope_hits for o in self.outcomes)

    def auto_handled_ids(self) -> list[str]:
        return [o.case_id for o in self.outcomes if o.auto_handled]


def audit_sample(batch: BatchResult, n: int = 10, seed: int = 0) -> list[str]:
    """Pick the cases a human will re-decide blind.

    n and seed are fixed before the run so the sample cannot be chosen after
    seeing which cases look good. If the batch auto-handled fewer than n, the
    whole set is audited.
    """
    ids = batch.auto_handled_ids()
    if len(ids) <= n:
        return sorted(ids)
    rng = random.Random(seed)
    return sorted(rng.sample(ids, n))


@dataclass
class AuditResult:
    """Blind human re-decisions of the sampled auto-handled cases."""

    sampled: dict[str, Disposition]          # case_id -> what the system said
    human: dict[str, Disposition]            # case_id -> what the human said

    @property
    def n(self) -> int:
        return len(self.sampled)

    @property
    def disagreements(self) -> list[str]:
        return sorted(
            cid for cid, said in self.sampled.items()
            if cid in self.human and self.human[cid] is not said
        )

    @property
    def disagreement_rate(self) -> float:
        return len(self.disagreements) / self.n if self.n else 0.0

    @property
    def false_eligible(self) -> list[str]:
        """The dangerous failure: called ELIGIBLE when a human would not.

        Report this separately. A disagreement that wrongly rules a tender out
        costs a missed bid; one that wrongly rules it in costs a wasted
        submission and the trust of whoever signed off.
        """
        return sorted(
            cid for cid, said in self.sampled.items()
            if said is Disposition.ELIGIBLE
            and cid in self.human
            and self.human[cid] is not Disposition.ELIGIBLE
        )


def spread(rates: list[float]) -> dict[str, float]:
    """Variation across repeated runs of the same batch.

    The same inputs through the same model do not give the same outputs. Quote
    a single automation rate without this and the number is not trustworthy.
    """
    if not rates:
        return {"runs": 0, "mean": 0.0, "min": 0.0, "max": 0.0, "stdev": 0.0}
    return {
        "runs": len(rates),
        "mean": round(mean(rates), 4),
        "min": round(min(rates), 4),
        "max": round(max(rates), 4),
        "stdev": round(pstdev(rates), 4) if len(rates) > 1 else 0.0,
    }


def curve(batches: list[BatchResult]) -> list[dict[str, float | str | int]]:
    """The demo: automation rate climbing batch over batch."""
    return [
        {
            "batch": b.batch_id,
            "total": b.total,
            "auto_handled": b.auto_handled,
            "queued": b.queued,
            "automation_rate": round(b.automation_rate, 4),
            "out_of_scope_attempts": b.out_of_scope_attempts,
        }
        for b in batches
    ]
