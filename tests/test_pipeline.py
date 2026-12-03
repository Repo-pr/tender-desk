import json
import unittest
from datetime import date

from adapters.fetch import FetchResult
from adapters.model import ModelReply, StubModel
from core.ledger import Ledger
from core.types import (
    CaseFacts,
    Disposition,
    ExceptionClass,
    ResolvedCase,
    RuleStatus,
)
from pipeline import draft, extract, tight_scope

DOC = """
Notice Inviting Tender — Construction of stormwater drain, Ward 22.

Estimated value: Rs. 5,00,00,000.

Eligibility:
The bidder shall hold Class-II registration with the State PWD.
The bidder shall have an average annual turnover of Rs. 5 crore over the last
three financial years.
The bidder shall have completed similar work of value not less than
Rs. 2 crore within the last three years.
Further conditions are as per Annexure-C.
"""


def page(text=DOC) -> FetchResult:
    return FetchResult(
        url="https://eprocure.gov.in/t/1",
        ok=True,
        retrieved_at="2026-12-03T09:00:00+00:00",
        markdown=text,
        status_code=200,
    )


def model_returning(obj) -> StubModel:
    return StubModel(default=json.dumps(obj))


class TestExtract(unittest.TestCase):
    def test_happy_path_builds_criteria_with_provenance(self):
        m = model_returning({
            "tender_value_inr": 50000000,
            "client_type": "municipal",
            "criteria": [
                {"kind": "registration",
                 "snippet": "The bidder shall hold Class-II registration with the State PWD.",
                 "parsed": {"class": "Class-II"}},
                {"kind": "turnover",
                 "snippet": "The bidder shall have an average annual turnover of Rs. 5 crore over the last\nthree financial years.",
                 "parsed": {"min_inr": 50000000, "basis": "average_3_years"}},
            ],
        })
        out = extract("T-1", page(), m)
        self.assertTrue(out.ok)
        self.assertEqual(len(out.criteria), 2)
        self.assertEqual(out.tender_value_inr, 50000000)
        self.assertEqual(out.client_type, "municipal")
        self.assertEqual(out.criteria[0].source.url, "https://eprocure.gov.in/t/1")
        self.assertEqual(out.criteria[0].source.retrieved_at, "2026-12-03T09:00:00+00:00")

    def test_a_snippet_not_in_the_source_is_dropped(self):
        """A citation that cannot be found is worse than no citation."""
        m = model_returning({"criteria": [
            {"kind": "turnover",
             "snippet": "The bidder shall have a turnover of Rs. 50 crore.",  # never said
             "parsed": {"min_inr": 500000000}},
        ]})
        out = extract("T-2", page(), m)
        self.assertEqual(out.criteria, [])
        self.assertEqual(len(out.dropped), 1)
        self.assertIn("not found in the source", out.dropped[0])

    def test_snippet_matching_ignores_whitespace(self):
        m = model_returning({"criteria": [
            {"kind": "registration",
             "snippet": "The bidder shall hold   Class-II registration\n with the State PWD.",
             "parsed": {"class": "Class-II"}},
        ]})
        self.assertEqual(len(extract("T-3", page(), m).criteria), 1)

    def test_null_parsed_becomes_an_unparsed_criterion(self):
        m = model_returning({"criteria": [
            {"kind": "other",
             "snippet": "Further conditions are as per Annexure-C.",
             "parsed": None,
             "unparsed_reason": "refers to Annexure-C, not provided"},
        ]})
        out = extract("T-4", page(), m)
        self.assertEqual(len(out.criteria), 1)
        self.assertIsNone(out.criteria[0].parsed)
        self.assertEqual(out.criteria[0].parse_confidence, "low")
        self.assertIn("Annexure-C", out.criteria[0].unparsed_reason)

    def test_unknown_kind_falls_back_to_other(self):
        m = model_returning({"criteria": [
            {"kind": "vibes", "snippet": "Eligibility:", "parsed": None},
        ]})
        self.assertEqual(extract("T-5", page(), m).criteria[0].kind, "other")

    def test_non_dict_parsed_is_treated_as_unparsed(self):
        m = model_returning({"criteria": [
            {"kind": "turnover", "snippet": "Eligibility:", "parsed": "5 crore"},
        ]})
        self.assertIsNone(extract("T-6", page(), m).criteria[0].parsed)

    def test_empty_page_is_an_error_not_an_empty_result(self):
        blank = FetchResult("https://x/1", True, "t", markdown="   ")
        out = extract("T-7", blank, model_returning({"criteria": []}))
        self.assertFalse(out.ok)

    def test_model_failure_is_reported_not_swallowed(self):
        out = extract("T-8", page(), StubModel(fail=True))
        self.assertFalse(out.ok)
        self.assertIn("model call failed", out.error)

    def test_unusable_json_is_an_error(self):
        out = extract("T-9", page(), StubModel(default="sorry, I can't help with that"))
        self.assertFalse(out.ok)
        self.assertIn("usable JSON", out.error)

    def test_crore_written_as_text_is_parsed_from_tender_value(self):
        m = model_returning({"tender_value_inr": "Rs. 5,00,00,000", "criteria": []})
        self.assertEqual(extract("T-10", page(), m).tender_value_inr, 50000000)


class TestTightScope(unittest.TestCase):
    def test_every_dimension_the_case_exhibited_becomes_a_constraint(self):
        facts = CaseFacts("T-1", ExceptionClass.AMBIGUOUS_SIMILARITY,
                          criterion_kind="past_work", value_ratio=0.47,
                          client_type="municipal", categories=("drainage",))
        s = tight_scope(facts, expires_on=date(2027, 3, 31))
        self.assertEqual(s.criterion_kinds, ("past_work",))
        self.assertEqual(s.client_types, ("municipal",))
        self.assertEqual(s.categories, ("drainage",))
        self.assertEqual(s.expires_on, date(2027, 3, 31))

    def test_value_ratio_becomes_a_band_not_a_bare_floor(self):
        """A floor alone means a permissive rule also claims every larger
        ratio, which is how one contradicted a restrictive rule above it."""
        facts = CaseFacts("T-1", ExceptionClass.AMBIGUOUS_SIMILARITY,
                          criterion_kind="past_work", value_ratio=0.47)
        s = tight_scope(facts)
        self.assertEqual(s.value_ratio_min, 0.235)
        self.assertEqual(s.value_ratio_max, 0.94)

    def test_dimensions_the_case_lacks_stay_unconstrained(self):
        facts = CaseFacts("T-2", ExceptionClass.MISSING_DOCUMENT)
        s = tight_scope(facts)
        self.assertIsNone(s.criterion_kinds)
        self.assertIsNone(s.client_types)
        self.assertIsNone(s.categories)
        self.assertIsNone(s.value_ratio_min)
        self.assertIsNone(s.value_ratio_max)


def resolved(human=Disposition.ELIGIBLE, note="stormwater is similar to drainage") -> ResolvedCase:
    return ResolvedCase(
        case_id="T-0114",
        facts=CaseFacts("T-0114", ExceptionClass.AMBIGUOUS_SIMILARITY,
                        criterion_kind="past_work", value_ratio=0.47,
                        client_type="municipal"),
        proposed_disposition=Disposition.NEEDS_HUMAN,
        human_disposition=human,
        resolved_at="2026-12-03T11:00:00+05:30",
        note=note,
    )


class TestDraft(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger()

    def test_drafts_a_proposed_rule_that_cannot_yet_fire(self):
        m = model_returning({
            "stated": "Municipal stormwater work counts as similar to drainage work.",
            "confident": True,
            "why": "the reviewer reasoned from work type, not from this tender",
        })
        d = draft(resolved(), m, self.ledger)
        self.assertIsNotNone(d)
        self.assertIs(d.rule.status, RuleStatus.PROPOSED)
        self.assertEqual(self.ledger.approved, [])
        self.assertIs(d.rule.decides, Disposition.ELIGIBLE)
        self.assertIs(d.rule.applies_to_class, ExceptionClass.AMBIGUOUS_SIMILARITY)

    def test_scope_defaults_to_the_teaching_case(self):
        m = model_returning({"stated": "A rule.", "confident": True, "why": "x"})
        d = draft(resolved(), m, self.ledger)
        self.assertEqual(d.rule.scope.client_types, ("municipal",))
        self.assertEqual(d.rule.scope.criterion_kinds, ("past_work",))
        self.assertFalse(d.widened)

    def test_a_model_that_is_not_confident_teaches_nothing(self):
        """Not every correction deserves a rule."""
        m = model_returning({
            "stated": "Something very specific to this tender.",
            "confident": False,
            "why": "the reviewer cited a one-off site condition",
        })
        self.assertIsNone(draft(resolved(), m, self.ledger))
        self.assertEqual(self.ledger.rules, [])

    def test_a_case_the_reviewer_left_open_teaches_nothing(self):
        m = model_returning({"stated": "A rule.", "confident": True, "why": "x"})
        self.assertIsNone(draft(resolved(human=Disposition.NEEDS_HUMAN), m, self.ledger))

    def test_model_failure_teaches_nothing_rather_than_guessing(self):
        self.assertIsNone(draft(resolved(), StubModel(fail=True), self.ledger))
        self.assertIsNone(draft(resolved(), StubModel(default="not json"), self.ledger))

    def test_empty_statement_is_rejected(self):
        m = model_returning({"stated": "   ", "confident": True, "why": "x"})
        self.assertIsNone(draft(resolved(), m, self.ledger))

    def test_conflict_report_comes_with_the_draft(self):
        m = model_returning({"stated": "A rule.", "confident": True, "why": "x"})
        first = draft(resolved(), m, self.ledger)
        self.ledger.approve(first.rule.rule_id, "priyanshu")

        # A second, identical case should be flagged as already covered.
        case2 = resolved()
        case2.case_id = "T-0115"
        case2.facts = CaseFacts("T-0115", ExceptionClass.AMBIGUOUS_SIMILARITY,
                                criterion_kind="past_work", value_ratio=0.47,
                                client_type="municipal")
        m2 = model_returning({"stated": "Another rule.", "confident": True, "why": "x"})
        second = draft(case2, m2, self.ledger)
        self.assertIn(first.rule.rule_id, second.conflicts.covered_by)

    def test_render_is_readable(self):
        m = model_returning({
            "stated": "Municipal stormwater counts as drainage.",
            "confident": True, "why": "generalises by work type",
        })
        text = draft(resolved(), m, self.ledger).render()
        self.assertIn("Municipal stormwater counts as drainage.", text)
        self.assertIn("clients=['municipal']", text)
        self.assertIn("taught by      : T-0114", text)


if __name__ == "__main__":
    unittest.main()
