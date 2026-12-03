"""The regression harness.

Core property: a candidate rule that would flip an already-decided
NOT_ELIGIBLE case to ELIGIBLE is refused outright.

This is the first-line defence the blind audit was the last-line defence
of. R-013 on the 3 December run would have been refused at approval time
by this harness, because R-007 had already decided the same exception
class NOT_ELIGIBLE.
"""

import unittest
from datetime import date

from core import (
    CaseFacts,
    Disposition,
    ExceptionClass,
    PriorCase,
    Rule,
    RuleStatus,
    Scope,
)
from core.regression import analyse

SIM = ExceptionClass.AMBIGUOUS_SIMILARITY
UNP = ExceptionClass.UNPARSEABLE_CRITERION


def rule(rule_id, decides, cls=SIM, scope=None, status=RuleStatus.APPROVED) -> Rule:
    return Rule(
        rule_id=rule_id,
        stated=f"rule {rule_id}",
        applies_to_class=cls,
        decides=decides,
        scope=scope or Scope(),
        taught_by_case="T-teach",
        proposed_at="2026-12-03T01:00:00+05:30",
        status=status,
    )


def facts(case_id, cls=SIM, **kw) -> CaseFacts:
    base = dict(case_id=case_id, exception_class=cls,
                criterion_kind="past_work", value_ratio=0.5,
                client_type="state", categories=("drainage",))
    base.update(kw)
    return CaseFacts(**base)


def prior(case_id, disposition, source="auto", settled_by=None, **kw) -> PriorCase:
    return PriorCase(
        tender_id=case_id,
        facts=facts(case_id, **kw),
        disposition=disposition,
        source=source,
        settled_by=settled_by,
    )


class TestDangerousFlips(unittest.TestCase):
    """The failure the harness exists to prevent."""

    def test_flipping_a_human_NOT_ELIGIBLE_to_ELIGIBLE_is_refused(self):
        """R-013 vs R-007, in miniature."""
        existing = rule("R-007", Disposition.NOT_ELIGIBLE, cls=UNP)
        candidate = rule("R-013", Disposition.ELIGIBLE, cls=UNP)
        p = [prior("T-1", Disposition.NOT_ELIGIBLE, source="human",
                   cls=UNP, categories=None)]

        r = analyse(candidate, [existing], p)
        self.assertFalse(r.ok)
        self.assertEqual(len(r.dangerous), 1)
        self.assertEqual(r.dangerous[0].tender_id, "T-1")
        self.assertEqual(r.dangerous[0].source, "human")

    def test_flipping_an_auto_NOT_ELIGIBLE_to_ELIGIBLE_is_refused(self):
        existing = rule("R-A", Disposition.NOT_ELIGIBLE)
        candidate = rule("R-B", Disposition.ELIGIBLE)
        p = [prior("T-2", Disposition.NOT_ELIGIBLE, settled_by="R-A")]
        r = analyse(candidate, [existing], p)
        self.assertEqual(len(r.dangerous), 1)
        self.assertEqual(r.dangerous[0].settled_by, "R-A")


class TestSafeChanges(unittest.TestCase):
    """Benign differences the harness reports but does not block on."""

    def test_flipping_an_auto_ELIGIBLE_to_NOT_ELIGIBLE_is_safe(self):
        """Tightening is not dangerous: the tender simply returns to
        human review, which is annoying, not unsafe."""
        existing = rule("R-A", Disposition.ELIGIBLE)
        candidate = rule("R-B", Disposition.NOT_ELIGIBLE)
        p = [prior("T-3", Disposition.ELIGIBLE, settled_by="R-A")]

        r = analyse(candidate, [existing], p)
        self.assertTrue(r.ok)
        self.assertEqual(len(r.safe), 1)

    def test_flipping_NEEDS_HUMAN_to_a_decision_is_not_dangerous(self):
        """Settling a previously-open case is the whole point of a rule."""
        candidate = rule("R-B", Disposition.ELIGIBLE)
        p = [prior("T-4", Disposition.NEEDS_HUMAN)]
        r = analyse(candidate, [], p)
        self.assertTrue(r.ok)
        self.assertEqual(len(r.safe), 1)


class TestNoChange(unittest.TestCase):
    def test_a_rule_that_does_not_fire_changes_nothing(self):
        candidate = rule("R-X", Disposition.ELIGIBLE, cls=UNP)
        # The prior is a similarity case; the candidate is for another class.
        p = [prior("T-5", Disposition.NOT_ELIGIBLE, cls=SIM)]
        r = analyse(candidate, [], p)
        self.assertTrue(r.ok)
        self.assertEqual(r.hits, [])
        self.assertEqual(r.checked, 1)

    def test_a_rule_that_agrees_with_the_prior_is_not_a_change(self):
        """Same outcome by a different path is not a flip."""
        existing = rule("R-A", Disposition.ELIGIBLE)
        candidate = rule("R-B", Disposition.ELIGIBLE)
        p = [prior("T-6", Disposition.ELIGIBLE, settled_by="R-A")]
        r = analyse(candidate, [existing], p)
        self.assertTrue(r.ok)
        self.assertEqual(r.hits, [])


class TestOk(unittest.TestCase):
    def test_empty_priors_is_trivially_ok(self):
        r = analyse(rule("R", Disposition.ELIGIBLE), [], [])
        self.assertTrue(r.ok)
        self.assertEqual(r.checked, 0)

    def test_render_names_each_dangerous_case(self):
        existing = rule("R-A", Disposition.NOT_ELIGIBLE)
        candidate = rule("R-B", Disposition.ELIGIBLE)
        p = [prior("T-7", Disposition.NOT_ELIGIBLE, source="human"),
             prior("T-8", Disposition.NOT_ELIGIBLE, settled_by="R-A")]
        text = analyse(candidate, [existing], p).render()
        self.assertIn("REFUSED", text)
        self.assertIn("T-7", text)
        self.assertIn("T-8", text)
        self.assertIn("flip", text.lower())

    def test_report_is_json_serialisable(self):
        import json
        existing = rule("R-A", Disposition.NOT_ELIGIBLE)
        candidate = rule("R-B", Disposition.ELIGIBLE)
        p = [prior("T-9", Disposition.NOT_ELIGIBLE, source="human")]
        json.dumps(analyse(candidate, [existing], p).to_dict())


class TestCandidateIsTriedFirst(unittest.TestCase):
    """Worst-case placement: if it does no harm as the first rule, it does
    no harm wherever it ends up in the chain."""

    def test_candidate_fires_even_when_an_existing_rule_also_matches(self):
        existing = rule("R-A", Disposition.NOT_ELIGIBLE)
        candidate = rule("R-B", Disposition.ELIGIBLE)
        p = [prior("T-10", Disposition.NOT_ELIGIBLE, settled_by="R-A")]
        r = analyse(candidate, [existing], p)
        self.assertEqual(len(r.dangerous), 1)
        self.assertEqual(r.dangerous[0].after, Disposition.ELIGIBLE)


class TestInTheConsoleLoop(unittest.TestCase):
    """The harness through the Desk, not directly."""

    def _desk(self):
        import json
        import tempfile
        from pathlib import Path

        from adapters.model import StubModel
        from console.app import Desk
        from tests.test_console import EXTRACT_REPLY, DRAFT_REPLY, build_corpus

        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        build_corpus(root / "corpus", 3)
        profile = json.loads(
            (Path(__file__).resolve().parent.parent / "profiles" / "bidder.json").read_text())
        (root / "bidder.json").write_text(json.dumps(profile))
        desk = Desk(corpus=str(root / "corpus"),
                    profile=str(root / "bidder.json"),
                    ledger=str(root / "ledger.json"),
                    batch_size=3, debarment="skip")
        desk.model = StubModel(replies={
            "extract ONLY the bidder eligibility": EXTRACT_REPLY,
            "Write the general rule": DRAFT_REPLY,
        }, default=EXTRACT_REPLY)
        return desk

    def _wait(self, desk, timeout=10):
        import time
        start = time.time()
        while desk.state()["progress"]["running"]:
            if time.time() - start > timeout:
                self.fail("batch did not finish")
            time.sleep(0.02)

    def tearDown(self):
        if hasattr(self, "_tmp"):
            self._tmp.cleanup()

    def test_approval_is_refused_when_a_dangerous_flip_is_found(self):
        """End to end: run a batch, resolve two conflicting cases, approve
        the first, propose the second — approval must be refused."""
        desk = self._desk()
        desk.run_batch(); self._wait(desk)

        first, second, _ = [q["tender_id"] for q in desk.state()["queue"]]
        out1 = desk.resolve(first, "not_eligible", "clear reject")
        self.assertIsNotNone(out1.get("rule"))
        desk.decide_rule(out1["rule"]["rule_id"], True, "p")

        out2 = desk.resolve(second, "eligible", "clear accept")
        self.assertIsNotNone(out2.get("rule"))

        # The second rule would flip the first (NOT_ELIGIBLE) to ELIGIBLE.
        result = desk.decide_rule(out2["rule"]["rule_id"], True, "p")
        self.assertIn("error", result)
        self.assertIn("regression", result)
        self.assertTrue(result["regression"]["dangerous"])

        # And the rule is NOT in force.
        self.assertEqual(len(desk.ledger.approved), 1)

    def test_force_overrides_the_refusal_and_is_logged(self):
        desk = self._desk()
        desk.run_batch(); self._wait(desk)
        first, second, _ = [q["tender_id"] for q in desk.state()["queue"]]
        out1 = desk.resolve(first, "not_eligible", "clear reject")
        desk.decide_rule(out1["rule"]["rule_id"], True, "p")
        out2 = desk.resolve(second, "eligible", "clear accept")

        result = desk.decide_rule(out2["rule"]["rule_id"], True, "p", force=True)
        self.assertNotIn("error", result)
        self.assertEqual(result["status"], "approved")
        self.assertEqual(len(desk.ledger.approved), 2)

    def test_draft_payload_carries_the_regression_report(self):
        desk = self._desk()
        desk.run_batch(); self._wait(desk)
        first = desk.state()["queue"][0]["tender_id"]
        out = desk.resolve(first, "eligible", "ok")
        self.assertIn("regression", out["rule"])
        self.assertIn("ok", out["rule"]["regression"])


if __name__ == "__main__":
    unittest.main()
