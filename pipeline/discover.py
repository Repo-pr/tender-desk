"""Human correction -> a candidate rule.

The learning loop. A human has just decided an exception the system could
not. This turns that one decision into a reusable rule — stated in English,
bounded by a scope, and inert until a person approves it.

Two safeguards, because this is where a system like this goes wrong:

  The conservative scope is computed deterministically from the facts of
  the case that taught it, and it is always offered to the approver
  alongside whatever the model proposed. Widening is a decision a human
  makes on purpose, never a side effect of a model feeling generous.

  Nothing here approves anything. `draft` returns a PROPOSED rule and the
  conflict report that goes with it. Approval is a separate act with a name
  attached to it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from adapters.model import Model
from core.conflict import ConflictReport, check as check_conflicts
from core.ledger import Ledger
from core.types import CaseFacts, Disposition, ExceptionClass, ResolvedCase, Rule, Scope

PROMPT = """A reviewer has just decided a tender eligibility question that an \
automated system could not. Write the general rule their decision implies, so \
the system can handle the same situation next time.

THE CASE
  exception type : {exception_class}
  criterion kind : {criterion_kind}
  work value as a share of tender value : {value_ratio}
  client type    : {client_type}
  system proposed: {proposed}
  reviewer decided: {human}
  reviewer's note: {note}

Return JSON:
{{
  "stated": one sentence, plain English, stating the general rule. Written so
            a procurement officer would recognise it as policy, not as a
            description of this one tender.
  "confident": true only if this decision really does generalise. false if the
               reviewer looks to have decided on something specific to this
               tender.
  "why": one short sentence on what makes it generalise, or what makes it
         specific.
}}

Do not restate the tender. Do not invent conditions the reviewer did not
apply. If you are unsure whether it generalises, say false."""


@dataclass
class Draft:
    """What the approver is shown."""

    rule: Rule
    conflicts: ConflictReport
    model_confident: bool
    rationale: str
    tight_scope: Scope

    @property
    def widened(self) -> bool:
        """True if the proposed scope is wider than the case that taught it."""
        return bool(self.conflicts.broader_than_teaching_case)

    def render(self) -> str:
        lines = [
            f"candidate {self.rule.rule_id}",
            f"  {self.rule.stated}",
            f"  decides        : {self.rule.decides.value}",
            f"  applies to     : {self.rule.applies_to_class.value}",
            f"  scope          : {_describe(self.rule.scope)}",
            f"  taught by      : {self.rule.taught_by_case}",
            f"  model confident: {self.model_confident} — {self.rationale}",
        ]
        for line in self.conflicts.render().splitlines():
            lines.append(f"  {line}")
        return "\n".join(lines)


def tight_scope(facts: CaseFacts, expires_on: date | None = None) -> Scope:
    """The narrowest scope the teaching case justifies.

    Every dimension the case actually exhibited becomes a constraint. This
    is the safe default and the thing offered against any wider proposal.

    The value-ratio band is centred on the teaching case rather than being a
    bare floor. A floor alone means every permissive rule also claims the
    larger ratios above it, which is how a rule learned on a modest claim
    ended up contradicting a restrictive rule learned on a large one.
    """
    ratio = facts.value_ratio
    lo = hi = None
    if ratio is not None:
        lo = round(max(0.0, ratio * 0.5), 3)
        hi = round(ratio * 2.0, 3)

    return Scope(
        criterion_kinds=(facts.criterion_kind,) if facts.criterion_kind else None,
        client_types=(facts.client_type,) if facts.client_type else None,
        categories=tuple(facts.categories) if facts.categories else None,
        value_ratio_min=lo,
        value_ratio_max=hi,
        expires_on=expires_on,
    )


def draft(
    case: ResolvedCase,
    model: Model,
    ledger: Ledger,
    *,
    expires_on: date | None = None,
    today: date | None = None,
) -> Draft | None:
    """Draft a candidate rule from one resolved case.

    Returns None when the case teaches nothing reusable — the reviewer
    agreed with the system, or the model says the decision does not
    generalise. Not every correction deserves a rule, and a ledger full of
    one-off rules is worse than a short one.
    """
    if case.human_disposition is Disposition.NEEDS_HUMAN:
        return None  # the reviewer kept it open; nothing was decided

    scope = tight_scope(case.facts, expires_on)

    reply = model.complete(
        PROMPT.format(
            exception_class=case.facts.exception_class.value,
            criterion_kind=case.facts.criterion_kind or "unknown",
            value_ratio=(
                f"{case.facts.value_ratio:.2f}" if case.facts.value_ratio is not None
                else "unknown"
            ),
            client_type=case.facts.client_type or "unknown",
            proposed=case.proposed_disposition.value,
            human=case.human_disposition.value,
            note=case.note or "(none given)",
        ),
        json_out=True,
    )

    data = reply.as_json() if reply.ok else None
    if not isinstance(data, dict):
        return None

    stated = str(data.get("stated") or "").strip()
    if not stated:
        return None

    confident = bool(data.get("confident"))
    rationale = str(data.get("why") or "").strip()

    if not confident:
        # The model thinks this was specific to one tender. Record nothing;
        # the exception stays resolved, and the next similar case comes
        # back to a human. That is the correct outcome, not a failure.
        return None

    rule = ledger.propose(
        stated=stated,
        applies_to_class=case.facts.exception_class,
        decides=case.human_disposition,
        scope=scope,
        taught_by_case=case.case_id,
    )

    conflicts = check_conflicts(
        rule, ledger.rules, ledger.history, case.facts, today=today
    )

    return Draft(
        rule=rule,
        conflicts=conflicts,
        model_confident=confident,
        rationale=rationale,
        tight_scope=scope,
    )


def _describe(scope: Scope) -> str:
    bits = []
    if scope.criterion_kinds:
        bits.append(f"kinds={list(scope.criterion_kinds)}")
    if scope.client_types:
        bits.append(f"clients={list(scope.client_types)}")
    if scope.categories:
        bits.append(f"categories={list(scope.categories)}")
    if scope.value_ratio_min is not None and scope.value_ratio_max is not None:
        bits.append(f"value_ratio {scope.value_ratio_min:.2f}–{scope.value_ratio_max:.2f}")
    elif scope.value_ratio_min is not None:
        bits.append(f"value_ratio>={scope.value_ratio_min:.2f}")
    elif scope.value_ratio_max is not None:
        bits.append(f"value_ratio<={scope.value_ratio_max:.2f}")
    if scope.expires_on:
        bits.append(f"expires={scope.expires_on.isoformat()}")
    return ", ".join(bits) if bits else "unconstrained"
