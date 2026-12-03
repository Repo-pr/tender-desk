import unittest
from datetime import date

from core import CaseFacts, Disposition, ExceptionClass, Rule, RuleStatus, Scope, evaluate
from core.scope import first_applicable


def make_rule(**kw) -> Rule:
    defaults = dict(
        rule_id="R-001",
        stated="municipal stormwater counts as similar work",
        applies_to_class=ExceptionClass.AMBIGUOUS_SIMILARITY,
        decides=Disposition.ELIGIBLE,
        scope=Scope(),
        taught_by_case="T-0114",
        proposed_at="2026-11-30T18:22:00+05:30",
        status=RuleStatus.APPROVED,
    )
    defaults.update(kw)
    return Rule(**defaults)


def facts(**kw) -> CaseFacts:
    defaults = dict(
        case_id="T-0200",
        exception_class=ExceptionClass.AMBIGUOUS_SIMILARITY,
        criterion_kind="past_work",
        value_ratio=0.55,
        client_type="municipal",
        as_of=date(2026, 12, 1),
    )
    defaults.update(kw)
    return CaseFacts(**defaults)


class TestApprovalGate(unittest.TestCase):
    def test_unapproved_rule_never_fires(self):
        for status in (RuleStatus.PROPOSED, RuleStatus.REJECTED, RuleStatus.SUPERSEDED):
            d = evaluate(make_rule(status=status), facts())
            self.assertFalse(d.applies)
            # Not an out-of-scope attempt: it was never a candidate.
            self.assertFalse(d.out_of_scope)

    def test_approved_rule_with_empty_scope_fires(self):
        d = evaluate(make_rule(), facts())
        self.assertTrue(d.applies)
        self.assertFalse(d.out_of_scope)


class TestClassMatching(unittest.TestCase):
    def test_wrong_class_is_not_an_out_of_scope_attempt(self):
        d = evaluate(make_rule(), facts(exception_class=ExceptionClass.MISSING_DOCUMENT))
        self.assertFalse(d.applies)
        self.assertFalse(d.out_of_scope)


class TestScopeConstraints(unittest.TestCase):
    def test_expired_rule_is_refused_and_counted(self):
        rule = make_rule(scope=Scope(expires_on=date(2026, 11, 30)))
        d = evaluate(rule, facts(), today=date(2026, 12, 1))
        self.assertFalse(d.applies)
        self.assertTrue(d.out_of_scope)

    def test_rule_valid_on_its_expiry_day(self):
        rule = make_rule(scope=Scope(expires_on=date(2026, 12, 1)))
        d = evaluate(rule, facts(), today=date(2026, 12, 1))
        self.assertTrue(d.applies)

    def test_criterion_kind_outside_scope(self):
        rule = make_rule(scope=Scope(criterion_kinds=("past_work",)))
        d = evaluate(rule, facts(criterion_kind="turnover"))
        self.assertFalse(d.applies)
        self.assertTrue(d.out_of_scope)

    def test_client_type_outside_scope(self):
        rule = make_rule(scope=Scope(client_types=("municipal",)))
        d = evaluate(rule, facts(client_type="psu"))
        self.assertFalse(d.applies)
        self.assertTrue(d.out_of_scope)

    def test_value_ratio_below_floor(self):
        rule = make_rule(scope=Scope(value_ratio_min=0.40))
        d = evaluate(rule, facts(value_ratio=0.39))
        self.assertFalse(d.applies)
        self.assertTrue(d.out_of_scope)

    def test_value_ratio_exactly_at_floor_passes(self):
        rule = make_rule(scope=Scope(value_ratio_min=0.40))
        self.assertTrue(evaluate(rule, facts(value_ratio=0.40)).applies)


class TestMissingFactsAreRefused(unittest.TestCase):
    """A fact the tender does not carry can never satisfy a constraint.

    This is the never-guess rule at the lowest level: absence is refusal,
    not a free pass.
    """

    def test_missing_criterion_kind(self):
        rule = make_rule(scope=Scope(criterion_kinds=("past_work",)))
        d = evaluate(rule, facts(criterion_kind=None))
        self.assertFalse(d.applies)
        self.assertTrue(d.out_of_scope)

    def test_missing_client_type(self):
        rule = make_rule(scope=Scope(client_types=("municipal",)))
        d = evaluate(rule, facts(client_type=None))
        self.assertFalse(d.applies)

    def test_missing_value_ratio(self):
        rule = make_rule(scope=Scope(value_ratio_min=0.40))
        d = evaluate(rule, facts(value_ratio=None))
        self.assertFalse(d.applies)


class TestFirstApplicable(unittest.TestCase):
    def test_returns_first_match_and_every_rule_considered(self):
        narrow = make_rule(rule_id="R-001", scope=Scope(client_types=("psu",)))
        wide = make_rule(rule_id="R-002", scope=Scope(client_types=("municipal",)))
        rule, considered = first_applicable([narrow, wide], facts())
        self.assertIsNotNone(rule)
        self.assertEqual(rule.rule_id, "R-002")
        self.assertEqual(len(considered), 2)
        # Each decision travels with the rule that produced it.
        self.assertEqual(considered[0][0].rule_id, "R-001")
        self.assertTrue(considered[0][1].out_of_scope)
        self.assertEqual(considered[1][0].rule_id, "R-002")
        self.assertTrue(considered[1][1].applies)

    def test_stops_at_the_first_match(self):
        first = make_rule(rule_id="R-001")
        second = make_rule(rule_id="R-002")
        rule, considered = first_applicable([first, second], facts())
        self.assertEqual(rule.rule_id, "R-001")
        self.assertEqual(len(considered), 1)

    def test_no_match_returns_none(self):
        narrow = make_rule(scope=Scope(client_types=("psu",)))
        rule, considered = first_applicable([narrow], facts())
        self.assertIsNone(rule)
        self.assertEqual(len(considered), 1)


if __name__ == "__main__":
    unittest.main()
