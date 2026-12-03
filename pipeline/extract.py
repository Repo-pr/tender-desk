"""Tender text -> structured criteria, with provenance.

The one job here that genuinely needs a language model. Everything the
model returns is treated as a claim to be validated, not as truth:

  * a criterion whose structure does not validate becomes an unparsed
    criterion, which routes the tender to a human
  * a criterion whose quoted snippet does not appear in the source text is
    dropped, because a citation that cannot be found is worse than no
    citation
  * the model never decides eligibility, only what the clause says

That last line is the one to remember on demo day.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from adapters.fetch import FetchResult
from adapters.model import Model
from core.criteria import Provenance, TenderCriterion

KINDS = ("turnover", "past_work", "registration", "certification", "consortium", "other")

PROMPT = """You are reading an Indian government tender notice. Extract ONLY the \
bidder eligibility criteria. Do not decide whether anyone qualifies.

Return JSON: an object with a "criteria" array. Each element:

{{
  "kind": one of {kinds},
  "snippet": the exact sentence from the document stating this requirement,
             copied verbatim, no paraphrasing,
  "parsed": a structured form, or null if you cannot produce one,
  "unparsed_reason": null, or a short reason you could not structure it
}}

Shape of "parsed" by kind:
  turnover:      {{"min_inr": <integer rupees>, "basis": "average_3_years" | "any_year"}}
  past_work:     {{"min_value_inr": <integer rupees>, "categories": [<lowercase words>],
                  "within_years": <integer or null>}}
  registration:  {{"class": "Class-I" | "Class-II" | "Class-III" | "Class-IV" | "Class-V"}}
  certification: {{"required": [<certificate names>]}}
  consortium:    null
  other:         null

Rules you must follow:
- Convert "5 crore" to 50000000, "25 lakh" to 2500000. Integer rupees only.
- If a clause refers to an annexure or another document you cannot see, set
  "parsed" to null and say so in "unparsed_reason". Do not guess its contents.
- If a figure is ambiguous, set "parsed" to null rather than picking a reading.
- Copy "snippet" exactly as it appears. Do not clean it up.
- Return an empty array if the document states no eligibility criteria.

Also return "tender_value_inr" (integer or null) and "client_type"
("municipal" | "state" | "psu" | "central" | null) if the document states them.

DOCUMENT:
{document}
"""


@dataclass
class Extraction:
    tender_id: str
    criteria: list[TenderCriterion] = field(default_factory=list)
    tender_value_inr: int | None = None
    client_type: str | None = None
    dropped: list[str] = field(default_factory=list)
    error: str | None = None
    # Which model actually answered. With a fallback chain this varies per
    # call, and a measured result should be able to say what produced it.
    model: str = ""

    @property
    def ok(self) -> bool:
        return self.error is None


def _normalise(text: str) -> str:
    """Whitespace-insensitive form, for checking a snippet really occurs."""
    return re.sub(r"\s+", " ", text).strip().lower()


def extract(
    tender_id: str,
    page: FetchResult,
    model: Model,
    *,
    max_chars: int = 60_000,
) -> Extraction:
    """Pull eligibility criteria out of one fetched tender page."""
    source_text = page.content
    if not source_text.strip():
        return Extraction(tender_id, error="page had no text content")

    reply = model.complete(
        PROMPT.format(kinds=list(KINDS), document=source_text[:max_chars]),
        json_out=True,
    )
    if not reply.ok:
        return Extraction(tender_id, error=f"model call failed: {reply.error}")

    data = reply.as_json()
    if not isinstance(data, dict):
        return Extraction(tender_id, error="model did not return usable JSON")

    haystack = _normalise(source_text)
    out = Extraction(
        tender_id,
        tender_value_inr=_as_int(data.get("tender_value_inr")),
        client_type=_as_client_type(data.get("client_type")),
        model=reply.model,
    )

    for i, raw in enumerate(data.get("criteria") or [], start=1):
        if not isinstance(raw, dict):
            continue

        snippet = str(raw.get("snippet") or "").strip()
        kind = str(raw.get("kind") or "other")
        if kind not in KINDS:
            kind = "other"

        # A citation that cannot be found in the source is not a citation.
        # Dropping it is the honest move: the tender then has one fewer
        # criterion, which pushes it toward a human rather than toward a
        # confident answer built on a sentence nobody wrote.
        if not snippet or _normalise(snippet) not in haystack:
            out.dropped.append(
                f"C-{i:03d} {kind}: quoted text not found in the source document"
            )
            continue

        parsed = raw.get("parsed")
        if parsed is not None and not isinstance(parsed, dict):
            parsed = None

        out.criteria.append(
            TenderCriterion(
                criterion_id=f"C-{i:03d}",
                kind=kind,
                raw_text=snippet,
                source=Provenance(
                    url=page.url,
                    retrieved_at=page.retrieved_at,
                    snippet=snippet,
                ),
                parsed=parsed,
                parse_confidence="high" if parsed else "low",
                unparsed_reason=(
                    None if parsed else str(raw.get("unparsed_reason") or "not structured")
                ),
            )
        )

    return out


def _as_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        digits = re.sub(r"[^0-9]", "", value)
        return int(digits) if digits else None
    return None


def _as_client_type(value) -> str | None:
    allowed = {"municipal", "state", "psu", "central"}
    if isinstance(value, str) and value.lower() in allowed:
        return value.lower()
    return None
