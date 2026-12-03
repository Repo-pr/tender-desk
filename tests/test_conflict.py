import unittest
from datetime import date

from core import (
    CaseFacts,
    Disposition,
    ExceptionClass,
    ResolvedCase,
    Rule,
    RuleStatus,
    Scope,
    check,
    scope_covers,
)

CLASS = ExceptionClass.AMBIGUOUS_SIMILARITY


def rule(rule_id="R-002", scope=None, decides=Disposition.ELIGIBLE,
         status=RuleStatus.PROPOSED, taught="T-0114") -> Rule:
    return Rule(
        rule_id=rule_id,
        stated="stormwater counts as drainage",
        applies_to_class=CLASS,
        decides=decides,
        scope=scope or Scope(),
        taught_by_case=taught,
        proposed_at="2026-11-30T18:22:00+05:30",
        status=status,
    )


def facts(case_id="T-0114", **kw) -> CaseFacts:
    defaults = dict(
        case_id=case_id,
        exception_class=CLASS,
        criterion_kind="past_work",
        value_ratio=0.55,
        client_type="municipal",
        as_of=date(2026, 12, 1),
    )
    defaults.update(kw)
    return CaseFacts(**defaults)


class TestScopeCovers(unittest.TestCase):
    def test_unconstrained_covers_everything(self):
        self.assertTrue(scope_covers(Scope(), Scope(client_types=("municipal",), value_ratio_min=0.9)))

    def test_constrained_does_not_cover_unconstrained(self):
        self.assertFalse(scope_covers(Scope(client_types=("municipal",)), Scope()))

    def test_superset_covers_subset(self):
        outer = Scope(client_types=("municipal", "state"))
        inner = Scope(client_types=("municipal",))
        self.assertTrue(scope_covers(outer, inner))
        self.assertFalse(scope_covers(inner, outer))

    def test_lower_floor_covers_higher_floor(self):
        # A rule that fires from 0.3 upward admits everything a 0.6 rule does.
        self.assertTrue(scope_covers(Scope(value_ratio_min=0.3), Scope(value_ratio_min=0.6)))
        self.assertFalse(scope_covers(Scope(value_ratio_min=0.6), Scope(value_ratio_min=0.3)))

    def test_later_expiry_covers_earlier(self):
        self.assertTrue(scope_covers(Scope(expires_on=date(2027, 12, 31)),
                                     Scope(expires_on=date(2027, 1, 1))))
        self.assertFalse(scope_covers(Scope(expires_on=date(2027, 1, 1)),
                                      Scope(expires_on=date(2027, 12, 31))))


class TestCoveredBy(unittest.TestCase):
    def test_flags_existing_approved_rule(self):
        existing = rule("R-001", Scope(), status=RuleStatus.APPROVED)
        candidate = rule("R-002", Scope(client_types=("municipal",)))
        report = check(candidate, [existing], [], facts())
        self.assertEqual(report.covered_by, ["R-001"])
        self.assertFalse(report.clean)

    def test_ignores_unapproved_rules(self):
        existing = rule("R-001", Scope(), status=RuleStatus.PROPOSED)
        candidate = rule("R-002", Scope(client_types=("municipal",)))
        self.assertEqual(check(candidate, [existing], [], facts()).covered_by, [])

    def test_ignores_other_classes(self):
        existing = rule("R-001", Scope(), status=RuleStatus.APPROVED)
        existing.applies_to_class = ExceptionClass.MISSING_DOCUMENT
        candidate = rule("R-002", Scope(client_types=("municipal",)))
        self.assertEqual(check(candidate, [existing], [], facts()).covered_by, [])


class TestWouldChangeHistory(unittest.TestCase):
    def test_flags_retroactive_disagreement(self):
        history = [
            ResolvedCase(
                case_id="T-0100",
                facts=facts("T-0100"),
                proposed_disposition=Disposition.NEEDS_HUMAN,
                human_disposition=Disposition.NOT_ELIGIBLE,
                resolved_at="2026-11-29T10:00:00+05:30",
            )
        ]
        candidate = rule(decides=Disposition.ELIGIBLE)
        report = check(candidate, [], history, facts())
        self.assertEqual(len(report.would_change), 1)
        case_id, human, says = report.would_change[0]
        self.assertEqual(case_id, "T-0100")
        self.assertEqual(human, "NOT_ELIGIBLE")
        self.assertEqual(says, "ELIGIBLE")

    def test_agreement_is_not_flagged(self):
        history = [
            ResolvedCase(
                case_id="T-0100",
                facts=facts("T-0100"),
                proposed_disposition=Disposition.NEEDS_HUMAN,
                human_disposition=Disposition.ELIGIBLE,
                resolved_at="2026-11-29T10:00:00+05:30",
            )
        ]
        report = check(rule(decides=Disposition.ELIGIBLE), [], history, facts())
        self.assertEqual(report.would_change, [])

    def test_cases_outside_scope_are_not_flagged(self):
        history = [
            ResolvedCase(
                case_id="T-0100",
                facts=facts("T-0100", client_type="psu"),
                proposed_disposition=Disposition.NEEDS_HUMAN,
                human_disposition=Disposition.NOT_ELIGIBLE,
                resolved_at="2026-11-29T10:00:00+05:30",
            )
        ]
        candidate = rule(scope=Scope(client_types=("municipal",)), decides=Disposition.ELIGIBLE)
        self.assertEqual(check(candidate, [], history, facts()).would_change, [])


class TestBroaderThanTeachingCase(unittest.TestCase):
    def test_unconstrained_scope_is_flagged(self):
        report = check(rule(scope=Scope()), [], [], facts())
        joined = " ".join(report.broader_than_teaching_case)
        self.assertIn("criterion_kind", joined)
        self.assertIn("client_type", joined)
        self.assertIn("value_ratio", joined)

    def test_extra_client_type_is_flagged(self):
        candidate = rule(scope=Scope(
            criterion_kinds=("past_work",),
            client_types=("municipal", "state"),
            value_ratio_min=0.4,
        ))
        report = check(candidate, [], [], facts(client_type="municipal"))
        self.assertEqual(len(report.broader_than_teaching_case), 1)
        self.assertIn("state", report.broader_than_teaching_case[0])

    def test_tight_scope_is_clean(self):
        candidate = rule(scope=Scope(
            criterion_kinds=("past_work",),
            client_types=("municipal",),
            value_ratio_min=0.4,
        ))
        report = check(candidate, [], [], facts())
        self.assertTrue(report.clean)
        self.assertEqual(report.render(), "No conflicts found.")

    def test_render_mentions_every_finding(self):
        existing = rule("R-001", Scope(), status=RuleStatus.APPROVED)
        history = [
            ResolvedCase(
                case_id="T-0100",
                facts=facts("T-0100"),
                proposed_disposition=Disposition.NEEDS_HUMAN,
                human_disposition=Disposition.NOT_ELIGIBLE,
                resolved_at="2026-11-29T10:00:00+05:30",
            )
        ]
        text = check(rule("R-002", Scope()), [existing], history, facts()).render()
        self.assertIn("Already covered by", text)
        self.assertIn("would have changed", text.lower())
        self.assertIn("wider than", text)


if __name__ == "__main__":
    unittest.main()
