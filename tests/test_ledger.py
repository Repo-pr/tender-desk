import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from core import (
    CaseFacts,
    Disposition,
    ExceptionClass,
    Ledger,
    RuleStatus,
    Scope,
)


def facts(case_id="T-0200", **kw) -> CaseFacts:
    defaults = dict(
        case_id=case_id,
        exception_class=ExceptionClass.AMBIGUOUS_SIMILARITY,
        criterion_kind="past_work",
        value_ratio=0.55,
        client_type="municipal",
        as_of=date(2026, 12, 1),
    )
    defaults.update(kw)
    return CaseFacts(**defaults)


class TestRuleLifecycle(unittest.TestCase):
    def setUp(self):
        self.led = Ledger()

    def test_proposed_rule_does_not_fire(self):
        self.led.propose(
            "stormwater counts as drainage",
            ExceptionClass.AMBIGUOUS_SIMILARITY,
            Disposition.ELIGIBLE,
            Scope(),
            "T-0114",
        )
        disposition, rule, _ = self.led.settle(facts())
        self.assertIs(disposition, Disposition.NEEDS_HUMAN)
        self.assertIsNone(rule)

    def test_approved_rule_fires(self):
        r = self.led.propose(
            "stormwater counts as drainage",
            ExceptionClass.AMBIGUOUS_SIMILARITY,
            Disposition.ELIGIBLE,
            Scope(),
            "T-0114",
        )
        self.led.approve(r.rule_id, approver="priyanshu")
        disposition, rule, _ = self.led.settle(facts())
        self.assertIs(disposition, Disposition.ELIGIBLE)
        self.assertEqual(rule.rule_id, r.rule_id)
        self.assertEqual(rule.times_applied, 1)

    def test_approve_records_who_and_when(self):
        r = self.led.propose("x", ExceptionClass.THRESHOLD_BOUNDARY, Disposition.ELIGIBLE, Scope(), "T-1")
        self.led.approve(r.rule_id, approver="priyanshu")
        self.assertIs(r.status, RuleStatus.APPROVED)
        self.assertEqual(r.approved_by, "priyanshu")
        self.assertIsNotNone(r.approved_at)

    def test_rejected_rule_cannot_be_approved(self):
        r = self.led.propose("x", ExceptionClass.THRESHOLD_BOUNDARY, Disposition.ELIGIBLE, Scope(), "T-1")
        self.led.reject(r.rule_id, approver="priyanshu")
        with self.assertRaises(ValueError):
            self.led.approve(r.rule_id, approver="priyanshu")

    def test_supersede_retires_the_old_rule(self):
        old = self.led.propose("old", ExceptionClass.AMBIGUOUS_SIMILARITY, Disposition.ELIGIBLE, Scope(), "T-1")
        self.led.approve(old.rule_id, approver="p")
        new = self.led.propose("new", ExceptionClass.AMBIGUOUS_SIMILARITY, Disposition.ELIGIBLE, Scope(), "T-2")
        self.led.approve(new.rule_id, approver="p", supersedes=old.rule_id)

        self.assertIs(old.status, RuleStatus.SUPERSEDED)
        self.assertEqual(new.supersedes, old.rule_id)
        self.assertEqual([r.rule_id for r in self.led.approved], [new.rule_id])


class TestIdempotency(unittest.TestCase):
    """Re-running a batch must change nothing it has already done."""

    def setUp(self):
        self.led = Ledger()

    def test_proposing_the_same_rule_twice_is_one_rule(self):
        a = self.led.propose("same text", ExceptionClass.MISSING_DOCUMENT, Disposition.NEEDS_HUMAN, Scope(), "T-7")
        b = self.led.propose("same text", ExceptionClass.MISSING_DOCUMENT, Disposition.NEEDS_HUMAN, Scope(), "T-7")
        self.assertEqual(a.rule_id, b.rule_id)
        self.assertEqual(len(self.led.rules), 1)

    def test_resolving_the_same_case_twice_is_one_record(self):
        f = facts("T-0300")
        self.led.resolve(f, Disposition.NEEDS_HUMAN, Disposition.ELIGIBLE, note="first")
        self.led.resolve(f, Disposition.NEEDS_HUMAN, Disposition.NOT_ELIGIBLE, note="second")
        self.assertEqual(len(self.led.history), 1)
        # The original human decision stands; a rerun cannot overwrite it.
        self.assertIs(self.led.history[0].human_disposition, Disposition.ELIGIBLE)
        self.assertEqual(self.led.history[0].note, "first")

    def test_already_resolved(self):
        self.assertFalse(self.led.already_resolved("T-9"))
        self.led.resolve(facts("T-9"), Disposition.NEEDS_HUMAN, Disposition.ELIGIBLE)
        self.assertTrue(self.led.already_resolved("T-9"))

    def test_settling_the_same_case_twice_does_not_inflate_the_counter(self):
        r = self.led.propose("x", ExceptionClass.AMBIGUOUS_SIMILARITY,
                             Disposition.ELIGIBLE, Scope(), "T-1")
        self.led.approve(r.rule_id, "p")

        self.led.settle(facts("T-0400"))
        self.led.settle(facts("T-0400"))
        self.assertEqual(r.times_applied, 1)

        self.led.settle(facts("T-0401"))
        self.assertEqual(r.times_applied, 2)

    def test_out_of_scope_attempts_are_counted_per_case(self):
        r = self.led.propose("x", ExceptionClass.AMBIGUOUS_SIMILARITY,
                             Disposition.ELIGIBLE, Scope(client_types=("municipal",)), "T-1")
        self.led.approve(r.rule_id, "p")

        self.led.settle(facts("T-0500", client_type="psu"))
        self.led.settle(facts("T-0500", client_type="psu"))
        self.assertEqual(r.out_of_scope_attempts, 1)
        self.assertEqual(r.out_of_scope_cases, ["T-0500"])

    def test_out_of_scope_is_attributed_to_the_right_rule(self):
        blocked = self.led.propose("blocked", ExceptionClass.AMBIGUOUS_SIMILARITY,
                                   Disposition.ELIGIBLE, Scope(client_types=("psu",)), "T-1")
        winner = self.led.propose("winner", ExceptionClass.AMBIGUOUS_SIMILARITY,
                                  Disposition.ELIGIBLE, Scope(client_types=("municipal",)), "T-2")
        self.led.approve(blocked.rule_id, "p")
        self.led.approve(winner.rule_id, "p")

        disposition, used, _ = self.led.settle(facts("T-0600", client_type="municipal"))
        self.assertIs(disposition, Disposition.ELIGIBLE)
        self.assertEqual(used.rule_id, winner.rule_id)
        self.assertEqual(blocked.out_of_scope_attempts, 1)
        self.assertEqual(winner.out_of_scope_attempts, 0)
        self.assertEqual(winner.times_applied, 1)
        self.assertEqual(blocked.times_applied, 0)

    def test_counters_survive_a_save_load_cycle(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "l.json"
            led = Ledger(path)
            r = led.propose("x", ExceptionClass.AMBIGUOUS_SIMILARITY,
                            Disposition.ELIGIBLE, Scope(), "T-1")
            led.approve(r.rule_id, "p")
            led.settle(facts("T-0700"))
            led.save()

            back = Ledger(path).approved[0]
            self.assertEqual(back.times_applied, 1)
            self.assertEqual(back.applied_to, ["T-0700"])


class TestPersistence(unittest.TestCase):
    def test_round_trip_through_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.json"

            led = Ledger(path)
            r = led.propose(
                "municipal stormwater counts as drainage at >=40% of value",
                ExceptionClass.AMBIGUOUS_SIMILARITY,
                Disposition.ELIGIBLE,
                Scope(criterion_kinds=("past_work",), value_ratio_min=0.4,
                      client_types=("municipal",), expires_on=date(2027, 3, 31)),
                "T-0114",
            )
            led.approve(r.rule_id, approver="priyanshu")
            led.resolve(facts("T-0115"), Disposition.NEEDS_HUMAN, Disposition.ELIGIBLE, note="judged similar")
            led.save()

            # Readable by a human during the demo, not just by the program.
            raw = json.loads(path.read_text())
            self.assertIn("rules", raw)
            self.assertIn("history", raw)

            reloaded = Ledger(path)
            self.assertEqual(len(reloaded.approved), 1)
            back = reloaded.approved[0]
            self.assertEqual(back.scope.value_ratio_min, 0.4)
            self.assertEqual(back.scope.expires_on, date(2027, 3, 31))
            self.assertIs(back.decides, Disposition.ELIGIBLE)
            self.assertEqual(len(reloaded.history), 1)


class TestSummary(unittest.TestCase):
    def test_counts(self):
        led = Ledger()
        a = led.propose("a", ExceptionClass.THRESHOLD_BOUNDARY, Disposition.ELIGIBLE, Scope(), "T-1")
        b = led.propose("b", ExceptionClass.THRESHOLD_BOUNDARY, Disposition.ELIGIBLE, Scope(), "T-2")
        led.propose("c", ExceptionClass.THRESHOLD_BOUNDARY, Disposition.ELIGIBLE, Scope(), "T-3")
        led.approve(a.rule_id, "p")
        led.reject(b.rule_id, "p")

        s = led.summary()
        self.assertEqual(s["rules_total"], 3)
        self.assertEqual(s["rules_approved"], 1)
        self.assertEqual(s["rules_rejected"], 1)
        self.assertEqual(s["rules_proposed"], 1)


if __name__ == "__main__":
    unittest.main()
