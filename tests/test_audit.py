"""The blind audit.

The point of the audit is that the sample is fixed before results exist and
the system's own verdict is withheld until the reviewer has called every
case. If either of those leaks, the number it produces is worthless.
"""

import json
import tempfile
import time
import unittest
from pathlib import Path

from adapters.model import StubModel
from console.app import Desk
from tests.test_console import EXTRACT_REPLY, DRAFT_REPLY, build_corpus


class TestAudit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        build_corpus(root / "corpus", 6)
        profile = json.loads(
            (Path(__file__).resolve().parent.parent / "profiles" / "bidder.json").read_text())
        (root / "bidder.json").write_text(json.dumps(profile))

        self.desk = Desk(corpus=str(root / "corpus"),
                         profile=str(root / "bidder.json"),
                         ledger=str(root / "ledger.json"),
                         batch_size=3, debarment="skip")
        self.desk.model = StubModel(replies={
            "extract ONLY the bidder eligibility": EXTRACT_REPLY,
            "Write the general rule": DRAFT_REPLY,
        }, default=EXTRACT_REPLY)
        self.desk.audit_n = 2

    def tearDown(self):
        self.tmp.cleanup()

    def wait(self, timeout=10):
        start = time.time()
        while self.desk.state()["progress"]["running"]:
            if time.time() - start > timeout:
                self.fail("batch did not finish")
            time.sleep(0.02)

    def automate(self):
        """Run a batch, approve the rule it teaches, run another — so there
        are automatically-settled cases to audit."""
        self.desk.run_batch(); self.wait()
        first = self.desk.state()["queue"][0]["tender_id"]
        out = self.desk.resolve(first, "eligible", "drainage counts")
        self.desk.decide_rule(out["rule"]["rule_id"], True, "priyanshu")
        self.desk.run_batch(); self.wait()

    def test_cannot_audit_before_anything_is_automated(self):
        self.assertIn("error", self.desk.start_audit())
        self.desk.run_batch(); self.wait()
        # Batch one queues everything, so still nothing settled on its own.
        self.assertIn("error", self.desk.start_audit())

    def test_sample_is_fixed_and_repeatable(self):
        self.automate()
        a = self.desk.start_audit()
        first = a["sample"]
        self.desk.audit = {"started": False, "sample": [], "calls": {}}
        self.assertEqual(self.desk.start_audit()["sample"], first)

    def test_sample_only_contains_automatically_settled_cases(self):
        self.automate()
        sample = self.desk.start_audit()["sample"]
        queued = {q["tender_id"] for q in self.desk.state()["queue"]}
        self.assertTrue(sample)
        self.assertFalse(set(sample) & queued)

    def test_system_verdict_is_withheld_until_every_case_is_called(self):
        self.automate()
        sample = self.desk.start_audit()["sample"]

        self.desk.audit_decide(sample[0], "eligible")
        mid = self.desk.state()["audit"]
        self.assertFalse(mid["complete"])
        self.assertIsNone(mid["disagreement_rate"])
        for row in mid["decided"]:
            self.assertIsNone(row["system"], "the system's verdict leaked mid-audit")

        for t in sample[1:]:
            self.desk.audit_decide(t, "eligible")

        done = self.desk.state()["audit"]
        self.assertTrue(done["complete"])
        self.assertIsNotNone(done["disagreement_rate"])
        for row in done["decided"]:
            self.assertIsNotNone(row["system"])

    def test_agreement_gives_a_zero_rate(self):
        self.automate()
        for t in self.desk.start_audit()["sample"]:
            self.desk.audit_decide(t, "eligible")   # the rule decided ELIGIBLE
        a = self.desk.state()["audit"]
        self.assertEqual(a["disagreement_rate"], 0.0)
        self.assertEqual(a["false_eligible"], [])

    def test_disagreement_is_counted_and_false_eligible_called_out(self):
        self.automate()
        for t in self.desk.start_audit()["sample"]:
            self.desk.audit_decide(t, "not_eligible")   # disagree with every one
        a = self.desk.state()["audit"]
        self.assertEqual(a["disagreement_rate"], 1.0)
        # The system said ELIGIBLE and the human did not: the costly direction.
        self.assertEqual(sorted(a["false_eligible"]), sorted(a["disagreements"]))

    def test_a_case_outside_the_sample_is_refused(self):
        self.automate()
        self.desk.start_audit()
        self.assertIn("error", self.desk.audit_decide("not-in-sample", "eligible"))

    def test_audit_state_is_serialisable(self):
        self.automate()
        self.desk.start_audit()
        json.dumps(self.desk.state())


if __name__ == "__main__":
    unittest.main()
