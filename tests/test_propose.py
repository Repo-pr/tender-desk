import json
import unittest
from datetime import date
from pathlib import Path

from core.criteria import (
    BidderProfile,
    CheckOutcome,
    Provenance,
    TenderCriterion,
    check,
)
from core.propose import propose
from core.types import Disposition, ExceptionClass

PROFILE_PATH = Path(__file__).resolve().parent.parent / "profiles" / "bidder.json"
AS_OF = date(2026, 12, 3)

SRC = Provenance(url="https://eprocure.gov.in/t/1", retrieved_at="2026-12-03T09:00:00+00:00")


def load_profile(**overrides) -> BidderProfile:
    p = BidderProfile.from_dict(json.loads(PROFILE_PATH.read_text()))
    p.debarment_checked = True
    for k, v in overrides.items():
        setattr(p, k, v)
    return p


def crit(cid, kind, parsed, raw="clause") -> TenderCriterion:
    return TenderCriterion(cid, kind, raw, SRC, parsed=parsed, parse_confidence="high")


class TestProfileLoading(unittest.TestCase):
    def test_loads_the_real_fixture_and_drops_annotations(self):
        p = load_profile()
        self.assertEqual(p.legal_name, "Saptak Infra Works Pvt Ltd")
        self.assertEqual(p.registration_class, "Class-II")
        self.assertEqual(len(p.past_work), 5)
        # The _edge_case keys inside annual_turnover_inr must not be read
        # as years.
        self.assertEqual(sorted(p.turnover_by_year), ["FY2024", "FY2025", "FY2026"])

    def test_average_turnover_is_the_near_miss_the_fixture_promises(self):
        avg = load_profile().average_turnover(3)
        self.assertAlmostEqual(avg, 47400000.0, places=0)
        self.assertLess(avg, 50000000)  # just under a 5 Cr floor


class TestRegistration(unittest.TestCase):
    def test_class_two_meets_class_two(self):
        r = check(crit("C1", "registration", {"class": "Class-II"}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.MET)

    def test_class_two_meets_a_lower_requirement(self):
        r = check(crit("C1", "registration", {"class": "Class-IV"}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.MET)

    def test_class_two_fails_class_one(self):
        r = check(crit("C1", "registration", {"class": "Class-I"}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.FAILED)

    def test_unreadable_class_goes_to_a_human(self):
        r = check(crit("C1", "registration", {"class": "Grade A+"}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.UNDECIDED)
        self.assertIs(r.exception_class, ExceptionClass.UNPARSEABLE_CRITERION)


class TestTurnover(unittest.TestCase):
    def test_comfortably_above_the_floor(self):
        r = check(crit("C2", "turnover", {"min_inr": 30000000}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.MET)

    def test_near_miss_is_a_judgment_call_not_a_rejection(self):
        # 4.74 Cr against a 5 Cr floor is 5.2% short... just outside.
        # Against 4.9 Cr it is 3.3% short, inside the margin.
        r = check(crit("C2", "turnover", {"min_inr": 49000000}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.UNDECIDED)
        self.assertIs(r.exception_class, ExceptionClass.THRESHOLD_BOUNDARY)

    def test_clear_miss_is_a_rejection(self):
        r = check(crit("C2", "turnover", {"min_inr": 90000000}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.FAILED)

    def test_any_year_basis_uses_the_best_year(self):
        r = check(crit("C2", "turnover",
                       {"min_inr": 52000000, "basis": "any_year"}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.MET)

    def test_missing_floor_goes_to_a_human(self):
        r = check(crit("C2", "turnover", {}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.UNDECIDED)


class TestCertification(unittest.TestCase):
    def test_held(self):
        r = check(crit("C3", "certification", {"required": ["ISO 9001"]}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.MET)

    def test_not_held_is_a_clean_reject(self):
        r = check(crit("C3", "certification", {"required": ["ISO 14001"]}), load_profile())
        self.assertIs(r.outcome, CheckOutcome.FAILED)
        self.assertIn("ISO 14001", r.reason)


class TestPastWork(unittest.TestCase):
    def test_exact_category_match_is_met(self):
        r = check(crit("C4", "past_work",
                       {"min_value_inr": 20000000, "categories": ["drainage"]}),
                  load_profile(), AS_OF)
        self.assertIs(r.outcome, CheckOutcome.MET)
        self.assertIn("W-001", r.evidence)

    def test_value_bar_nobody_clears_is_a_rejection(self):
        r = check(crit("C4", "past_work",
                       {"min_value_inr": 500000000, "categories": ["roads"]}),
                  load_profile(), AS_OF)
        self.assertIs(r.outcome, CheckOutcome.FAILED)
        self.assertIn("below the required", r.reason)

    def test_no_category_match_is_a_judgment_call_not_a_rejection(self):
        """The system must never decide on its own that two differently
        named works are not similar. That is the human's call."""
        r = check(crit("C4", "past_work",
                       {"min_value_inr": 20000000, "categories": ["sewerage"]}),
                  load_profile(), AS_OF)
        self.assertIs(r.outcome, CheckOutcome.UNDECIDED)
        self.assertIs(r.exception_class, ExceptionClass.AMBIGUOUS_SIMILARITY)
        # It still names the candidates it found, so the human has material.
        self.assertTrue(r.evidence)

    def test_recency_window_excludes_old_work(self):
        r = check(crit("C4", "past_work",
                       {"min_value_inr": 18000000, "categories": ["water supply"],
                        "within_years": 1}),
                  load_profile(), AS_OF)
        self.assertIs(r.outcome, CheckOutcome.FAILED)
        self.assertIn("completed since", r.reason)

    def test_clause_with_no_category_asks_a_human(self):
        r = check(crit("C4", "past_work", {"min_value_inr": 20000000}),
                  load_profile(), AS_OF)
        self.assertIs(r.outcome, CheckOutcome.UNDECIDED)
        self.assertIs(r.exception_class, ExceptionClass.AMBIGUOUS_SIMILARITY)


class TestDispositionOrdering(unittest.TestCase):
    def test_all_met_is_eligible(self):
        p = propose("T-1", [
            crit("C1", "registration", {"class": "Class-II"}),
            crit("C2", "turnover", {"min_inr": 30000000}),
        ], load_profile(), as_of=AS_OF)
        self.assertIs(p.disposition, Disposition.ELIGIBLE)

    def test_a_clean_failure_outranks_an_open_question(self):
        """No point spending a human's attention on similarity when the
        registration class already disqualifies the bidder."""
        p = propose("T-2", [
            crit("C1", "registration", {"class": "Class-I"}),        # fails
            crit("C4", "past_work", {"min_value_inr": 20000000,
                                     "categories": ["sewerage"]}),   # ambiguous
        ], load_profile(), as_of=AS_OF)
        self.assertIs(p.disposition, Disposition.NOT_ELIGIBLE)
        self.assertEqual(len(p.failures), 1)
        self.assertIsNone(p.facts)  # nothing queued for a human

    def test_an_open_question_with_no_failure_goes_to_a_human(self):
        p = propose("T-3", [
            crit("C1", "registration", {"class": "Class-II"}),
            crit("C4", "past_work", {"min_value_inr": 20000000,
                                     "categories": ["sewerage"]}),
        ], load_profile(), tender_value_inr=50000000, client_type="municipal", as_of=AS_OF)
        self.assertIs(p.disposition, Disposition.NEEDS_HUMAN)
        self.assertIs(p.exception_class, ExceptionClass.AMBIGUOUS_SIMILARITY)
        self.assertIsNotNone(p.facts)
        self.assertEqual(p.facts.criterion_kind, "past_work")
        self.assertEqual(p.facts.client_type, "municipal")


class TestAbsenceIsNeverEligibility(unittest.TestCase):
    """The never-guess rule, at the tender level."""

    def test_no_criteria_is_not_eligible_by_default(self):
        p = propose("T-4", [], load_profile(), as_of=AS_OF)
        self.assertIs(p.disposition, Disposition.NEEDS_HUMAN)
        self.assertIs(p.exception_class, ExceptionClass.UNPARSEABLE_CRITERION)

    def test_unchecked_debarment_blocks_a_decision(self):
        profile = load_profile()
        profile.debarment_checked = False
        p = propose("T-5", [crit("C1", "registration", {"class": "Class-II"})],
                    profile, as_of=AS_OF)
        self.assertIs(p.disposition, Disposition.NEEDS_HUMAN)
        self.assertIs(p.exception_class, ExceptionClass.ENTITY_UNRESOLVED)

    def test_a_debarred_bidder_is_out_regardless_of_criteria(self):
        p = propose("T-6", [crit("C1", "registration", {"class": "Class-II"})],
                    load_profile(blacklisted=True), as_of=AS_OF)
        self.assertIs(p.disposition, Disposition.NOT_ELIGIBLE)
        self.assertIn("debarment", p.reasons[0])

    def test_an_unparsed_clause_goes_to_a_human(self):
        c = TenderCriterion("C9", "past_work", "as per Annexure-C", SRC,
                            parsed=None,
                            unparsed_reason="clause defers to Annexure-C, which was not retrievable")
        p = propose("T-7", [c], load_profile(), as_of=AS_OF)
        self.assertIs(p.disposition, Disposition.NEEDS_HUMAN)
        self.assertIn("Annexure-C", p.reasons[0])

    def test_an_unknown_criterion_kind_is_not_silently_dropped(self):
        c = crit("C10", "consortium", {"max_partners": 3})
        p = propose("T-8", [c], load_profile(), as_of=AS_OF)
        self.assertIs(p.disposition, Disposition.NEEDS_HUMAN)


class TestValueRatioForTheScopeGuard(unittest.TestCase):
    def test_computed_from_the_cited_work(self):
        p = propose("T-9", [
            crit("C4", "past_work", {"min_value_inr": 20000000,
                                     "categories": ["sewerage"]}),
        ], load_profile(), tender_value_inr=50000000, as_of=AS_OF)
        # W-002 at 3.18 Cr is the largest clearing 2 Cr -> 0.636 of 5 Cr
        self.assertAlmostEqual(p.facts.value_ratio, 0.636, places=2)

    def test_none_when_the_tender_value_is_unknown(self):
        p = propose("T-10", [
            crit("C4", "past_work", {"min_value_inr": 20000000,
                                     "categories": ["sewerage"]}),
        ], load_profile(), tender_value_inr=None, as_of=AS_OF)
        self.assertIsNone(p.facts.value_ratio)


if __name__ == "__main__":
    unittest.main()
