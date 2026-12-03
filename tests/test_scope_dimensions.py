"""Work category and the value-ratio ceiling.

Both dimensions exist because a blind audit caught two false approvals that
neither the proposer nor the conflict checker could have prevented:

  700035_4 — a rule whose text was about "earthwork and allied work" settled
             a water supply tender, because scope could not say what kind of
             work a rule was about.

  R-011 vs R-008 — a permissive rule with a floor of 0.33 covered every case
             a restrictive rule with a floor of 1.45 covered, and decided the
             opposite, because scope had no upper bound.

These tests are the regression guard for both.
"""

import unittest
from datetime import date

from core import (
    CaseFacts,
    Disposition,
    ExceptionClass,
    Rule,
    RuleStatus,
    Scope,
    evaluate,
    scope_covers,
)
from core.conflict import check

SIM = ExceptionClass.AMBIGUOUS_SIMILARITY


def rule(scope: Scope, decides=Disposition.ELIGIBLE, rule_id="R-001") -> Rule:
    return Rule(rule_id=rule_id, stated="a rule", applies_to_class=SIM,
                decides=decides, scope=scope, taught_by_case="T-1",
                proposed_at="2026-12-03T01:00:00+05:30",
                status=RuleStatus.APPROVED)


def facts(**kw) -> CaseFacts:
    base = dict(case_id="T-9", exception_class=SIM, criterion_kind="past_work",
                value_ratio=0.5, client_type="state", categories=("drainage",))
    base.update(kw)
    return CaseFacts(**base)


class TestCategory(unittest.TestCase):
    """The first audit failure, as a test."""

    def test_a_drainage_rule_does_not_settle_a_water_supply_tender(self):
        r = rule(Scope(categories=("drainage", "stormwater")))
        d = evaluate(r, facts(categories=("water supply",)))
        self.assertFalse(d.applies)
        self.assertTrue(d.out_of_scope)
        self.assertIn("water supply", d.reason)

    def test_it_still_fires_on_the_category_it_was_taught(self):
        r = rule(Scope(categories=("drainage", "stormwater")))
        self.assertTrue(evaluate(r, facts(categories=("drainage",))).applies)

    def test_any_overlap_is_enough(self):
        r = rule(Scope(categories=("drainage",)))
        self.assertTrue(evaluate(r, facts(categories=("earthwork", "drainage"))).applies)

    def test_matching_ignores_case(self):
        r = rule(Scope(categories=("Drainage",)))
        self.assertTrue(evaluate(r, facts(categories=("DRAINAGE",))).applies)

    def test_a_case_with_no_category_cannot_satisfy_a_category_scope(self):
        r = rule(Scope(categories=("drainage",)))
        d = evaluate(r, facts(categories=None))
        self.assertFalse(d.applies)
        self.assertTrue(d.out_of_scope)

    def test_an_unconstrained_rule_still_fires_anywhere(self):
        self.assertTrue(evaluate(rule(Scope()), facts(categories=("anything",))).applies)


class TestCeiling(unittest.TestCase):
    """The second audit failure, as a test."""

    def test_a_ratio_above_the_ceiling_is_refused(self):
        r = rule(Scope(value_ratio_min=0.3, value_ratio_max=1.0))
        d = evaluate(r, facts(value_ratio=1.5))
        self.assertFalse(d.applies)
        self.assertTrue(d.out_of_scope)
        self.assertIn("above ceiling", d.reason)

    def test_inside_the_band_fires(self):
        r = rule(Scope(value_ratio_min=0.3, value_ratio_max=1.0))
        self.assertTrue(evaluate(r, facts(value_ratio=0.5)).applies)

    def test_the_bounds_are_inclusive(self):
        r = rule(Scope(value_ratio_min=0.3, value_ratio_max=1.0))
        self.assertTrue(evaluate(r, facts(value_ratio=0.3)).applies)
        self.assertTrue(evaluate(r, facts(value_ratio=1.0)).applies)

    def test_a_permissive_band_no_longer_swallows_a_restrictive_one(self):
        """R-011 against R-008, the clash that forced three rejections."""
        permissive = Scope(value_ratio_min=0.17, value_ratio_max=0.66)
        restrictive = Scope(value_ratio_min=0.72, value_ratio_max=2.90)
        self.assertFalse(scope_covers(permissive, restrictive))
        self.assertFalse(scope_covers(restrictive, permissive))


class TestCoverageAndConflicts(unittest.TestCase):
    def test_a_wider_category_set_covers_a_narrower_one(self):
        outer = Scope(categories=("drainage", "sewerage"))
        inner = Scope(categories=("drainage",))
        self.assertTrue(scope_covers(outer, inner))
        self.assertFalse(scope_covers(inner, outer))

    def test_unconstrained_covers_a_category_scope(self):
        self.assertTrue(scope_covers(Scope(), Scope(categories=("drainage",))))
        self.assertFalse(scope_covers(Scope(categories=("drainage",)), Scope()))

    def test_a_wider_ceiling_covers_a_narrower_one(self):
        self.assertTrue(scope_covers(Scope(value_ratio_max=2.0),
                                     Scope(value_ratio_max=1.0)))
        self.assertFalse(scope_covers(Scope(value_ratio_max=1.0),
                                      Scope(value_ratio_max=2.0)))

    def test_an_unconstrained_category_is_flagged_to_the_approver(self):
        candidate = rule(Scope(criterion_kinds=("past_work",)), rule_id="R-002")
        candidate.status = RuleStatus.PROPOSED
        report = check(candidate, [], [], facts(categories=("drainage",)),
                       today=date(2026, 12, 3))
        self.assertTrue(any("work category" in n
                            for n in report.broader_than_teaching_case))

    def test_extra_categories_are_flagged(self):
        candidate = rule(Scope(categories=("drainage", "roads")), rule_id="R-002")
        candidate.status = RuleStatus.PROPOSED
        report = check(candidate, [], [], facts(categories=("drainage",)),
                       today=date(2026, 12, 3))
        self.assertTrue(any("roads" in n
                            for n in report.broader_than_teaching_case))


class TestRoundTrip(unittest.TestCase):
    def test_new_dimensions_survive_serialisation(self):
        s = Scope(categories=("drainage", "sewerage"),
                  value_ratio_min=0.25, value_ratio_max=1.5)
        back = Scope.from_dict(s.to_dict())
        self.assertEqual(back.categories, ("drainage", "sewerage"))
        self.assertEqual(back.value_ratio_min, 0.25)
        self.assertEqual(back.value_ratio_max, 1.5)

    def test_case_facts_carry_categories(self):
        f = facts(categories=("drainage",))
        self.assertEqual(CaseFacts.from_dict(f.to_dict()).categories, ("drainage",))

    def test_an_old_ledger_without_the_new_fields_still_loads(self):
        legacy = {"criterion_kinds": ["past_work"], "value_ratio_min": 0.4,
                  "client_types": ["municipal"], "expires_on": None}
        s = Scope.from_dict(legacy)
        self.assertEqual(s.criterion_kinds, ("past_work",))
        self.assertIsNone(s.categories)
        self.assertIsNone(s.value_ratio_max)


if __name__ == "__main__":
    unittest.main()
