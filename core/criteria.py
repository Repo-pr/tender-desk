"""Criteria, and the checks that need no model.

Most eligibility tests are arithmetic: is the turnover above the floor, is
the registration class high enough, was the work completed inside the
window, is the certificate held. None of that needs a language model, and
putting it here means it can be tested exactly and run for free.

The model is only needed for two things, and both live elsewhere: turning
tender prose into the structures below, and judging whether one past work
is "similar" to another. That second one is the judgment call this whole
project exists to route to a human.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Any

from .types import ExceptionClass

# Class-I is the highest. A Class-II contractor meets a Class-II, -III, -IV
# or -V requirement and fails a Class-I one.
CLASS_RANK = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5}

# How close to a threshold counts as a judgment call rather than a clean
# miss. 5% of a 5 crore floor is 25 lakh — close enough that a human may
# accept it with a bank guarantee, which is exactly the kind of rule the
# ledger learns.
THRESHOLD_MARGIN = 0.05


class CheckOutcome(str, Enum):
    MET = "MET"
    FAILED = "FAILED"
    UNDECIDED = "UNDECIDED"


@dataclass(frozen=True)
class Provenance:
    """Where a criterion was read, and when. Required, not optional."""

    url: str
    retrieved_at: str
    page: int | None = None
    snippet: str = ""


@dataclass
class TenderCriterion:
    criterion_id: str
    kind: str
    raw_text: str
    source: Provenance
    parsed: dict[str, Any] | None = None
    parse_confidence: str = "low"
    unparsed_reason: str | None = None


@dataclass
class CheckResult:
    criterion_id: str
    outcome: CheckOutcome
    reason: str
    exception_class: ExceptionClass | None = None
    evidence: list[str] = field(default_factory=list)

    @property
    def undecided(self) -> bool:
        return self.outcome is CheckOutcome.UNDECIDED


# ------------------------------------------------------------------ profile

@dataclass
class BidderProfile:
    legal_name: str
    registration_class: str
    turnover_by_year: dict[str, int]
    past_work: list[dict[str, Any]]
    certifications: list[str]
    blacklisted: bool = False
    debarment_checked: bool = False

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "BidderProfile":
        """Load from profiles/bidder.json, ignoring the _note / _edge_case
        annotation keys that exist to explain the fixture."""
        turnover = {
            k: v for k, v in (d.get("annual_turnover_inr") or {}).items()
            if not k.startswith("_") and isinstance(v, int)
        }
        return BidderProfile(
            legal_name=d["legal_name"],
            registration_class=(d.get("registration") or {}).get("class", ""),
            turnover_by_year=turnover,
            past_work=[w for w in d.get("past_work", []) if not str(w.get("id", "")).startswith("_")],
            certifications=list(d.get("certifications", [])),
            blacklisted=bool(d.get("blacklisted", False)),
            debarment_checked=False,
        )

    def average_turnover(self, years: int = 3) -> float:
        if not self.turnover_by_year:
            return 0.0
        recent = [self.turnover_by_year[k] for k in sorted(self.turnover_by_year)[-years:]]
        return sum(recent) / len(recent)

    def best_turnover(self) -> int:
        return max(self.turnover_by_year.values()) if self.turnover_by_year else 0


def _class_rank(value: str) -> int | None:
    """'Class-II' -> 2. Returns None on anything it does not recognise."""
    if not value:
        return None
    token = value.upper().replace("CLASS", "").strip(" -_:")
    return CLASS_RANK.get(token)


# ------------------------------------------------------------------- checks

def check_registration(c: TenderCriterion, p: BidderProfile) -> CheckResult:
    required = (c.parsed or {}).get("class", "")
    need = _class_rank(required)
    have = _class_rank(p.registration_class)

    if need is None or have is None:
        return CheckResult(c.criterion_id, CheckOutcome.UNDECIDED,
                           f"could not read a registration class from {required!r}",
                           ExceptionClass.UNPARSEABLE_CRITERION)

    if have <= need:
        return CheckResult(c.criterion_id, CheckOutcome.MET,
                           f"holds {p.registration_class}, tender needs {required}")
    return CheckResult(c.criterion_id, CheckOutcome.FAILED,
                       f"holds {p.registration_class}, tender needs {required}")


def check_turnover(c: TenderCriterion, p: BidderProfile) -> CheckResult:
    parsed = c.parsed or {}
    floor = parsed.get("min_inr")
    if not isinstance(floor, (int, float)) or floor <= 0:
        return CheckResult(c.criterion_id, CheckOutcome.UNDECIDED,
                           "no turnover floor could be read from the clause",
                           ExceptionClass.UNPARSEABLE_CRITERION)

    basis = parsed.get("basis", "average_3_years")
    figure = p.best_turnover() if basis == "any_year" else p.average_turnover(3)

    if figure >= floor:
        return CheckResult(c.criterion_id, CheckOutcome.MET,
                           f"{basis} turnover {figure:,.0f} meets floor {floor:,.0f}")

    shortfall = (floor - figure) / floor
    if shortfall <= THRESHOLD_MARGIN:
        return CheckResult(
            c.criterion_id, CheckOutcome.UNDECIDED,
            f"{basis} turnover {figure:,.0f} is {shortfall:.1%} below floor "
            f"{floor:,.0f} — inside the {THRESHOLD_MARGIN:.0%} margin",
            ExceptionClass.THRESHOLD_BOUNDARY,
        )
    return CheckResult(c.criterion_id, CheckOutcome.FAILED,
                       f"{basis} turnover {figure:,.0f} is {shortfall:.1%} below "
                       f"floor {floor:,.0f}")


def check_certification(c: TenderCriterion, p: BidderProfile) -> CheckResult:
    required = (c.parsed or {}).get("required") or []
    if not required:
        return CheckResult(c.criterion_id, CheckOutcome.UNDECIDED,
                           "no certification named in the clause",
                           ExceptionClass.UNPARSEABLE_CRITERION)

    held = {x.upper() for x in p.certifications}
    missing = [r for r in required if not any(r.upper() in h for h in held)]
    if missing:
        return CheckResult(c.criterion_id, CheckOutcome.FAILED,
                           f"does not hold {', '.join(missing)}")
    return CheckResult(c.criterion_id, CheckOutcome.MET,
                       f"holds {', '.join(required)}", evidence=list(required))


def check_past_work(c: TenderCriterion, p: BidderProfile,
                    as_of: date | None = None) -> CheckResult:
    """Value and recency are arithmetic. Similarity is not.

    This check will say MET when a past work matches on category outright,
    and FAILED when no work clears the value or recency bar at all. What it
    will never do is decide that two differently-named works are or are not
    "similar" — that is the judgment call, and it goes to a human.
    """
    parsed = c.parsed or {}
    min_value = parsed.get("min_value_inr")
    categories = [x.lower() for x in (parsed.get("categories") or [])]
    within_years = parsed.get("within_years")

    if not isinstance(min_value, (int, float)) or min_value <= 0:
        return CheckResult(c.criterion_id, CheckOutcome.UNDECIDED,
                           "no work value could be read from the clause",
                           ExceptionClass.UNPARSEABLE_CRITERION)

    by_value = [w for w in p.past_work if w.get("value_inr", 0) >= min_value]
    if not by_value:
        largest = max((w.get("value_inr", 0) for w in p.past_work), default=0)
        return CheckResult(c.criterion_id, CheckOutcome.FAILED,
                           f"largest past work {largest:,.0f} is below the "
                           f"required {min_value:,.0f}")

    eligible = by_value
    if isinstance(within_years, int) and within_years > 0:
        ref = as_of or date.today()
        cutoff = date(ref.year - within_years, ref.month, ref.day)
        eligible = [
            w for w in by_value
            if _completed(w) is not None and _completed(w) >= cutoff
        ]
        if not eligible:
            return CheckResult(
                c.criterion_id, CheckOutcome.FAILED,
                f"no qualifying work completed since {cutoff.isoformat()}",
            )

    if not categories:
        return CheckResult(
            c.criterion_id, CheckOutcome.UNDECIDED,
            "clause names no work category, so similarity cannot be judged here",
            ExceptionClass.AMBIGUOUS_SIMILARITY,
            evidence=[w["id"] for w in eligible],
        )

    exact = [
        w for w in eligible
        if set(categories) & {t.lower() for t in w.get("category_tags", [])}
    ]
    if exact:
        return CheckResult(
            c.criterion_id, CheckOutcome.MET,
            f"{exact[0]['title']} matches on {', '.join(categories)}",
            evidence=[w["id"] for w in exact],
        )

    return CheckResult(
        c.criterion_id, CheckOutcome.UNDECIDED,
        f"no past work tagged {', '.join(categories)}; closest candidates "
        f"clear the value and recency bars but similarity is a judgment call",
        ExceptionClass.AMBIGUOUS_SIMILARITY,
        evidence=[w["id"] for w in eligible],
    )


def _completed(work: dict) -> date | None:
    try:
        return date.fromisoformat(work["completed_on"])
    except (KeyError, ValueError, TypeError):
        return None


CHECKERS = {
    "registration": check_registration,
    "turnover": check_turnover,
    "certification": check_certification,
    "past_work": check_past_work,
}


def check(c: TenderCriterion, p: BidderProfile,
          as_of: date | None = None) -> CheckResult:
    """Run the right checker, or refuse.

    An unparsed criterion and an unknown kind both go to a human. Neither
    is allowed to be quietly dropped, because a criterion the system cannot
    read is exactly the kind it must not decide.
    """
    if c.parsed is None:
        return CheckResult(c.criterion_id, CheckOutcome.UNDECIDED,
                           c.unparsed_reason or "clause could not be structured",
                           ExceptionClass.UNPARSEABLE_CRITERION)

    fn = CHECKERS.get(c.kind)
    if fn is None:
        return CheckResult(c.criterion_id, CheckOutcome.UNDECIDED,
                           f"no checker for criterion kind {c.kind!r}",
                           ExceptionClass.UNPARSEABLE_CRITERION)

    if fn is check_past_work:
        return fn(c, p, as_of)
    return fn(c, p)
