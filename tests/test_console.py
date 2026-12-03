"""The console, driven end to end with a stub model.

Covers the loop the demo actually performs: run a batch, land an exception
in the queue, resolve it, approve the rule it teaches, run the next batch,
and see the rule settle a case that would otherwise have queued.

No network, no key. If this passes, the demo works.
"""

import json
import tempfile
import time
import unittest
from pathlib import Path

from adapters import CorpusStore, FetchResult
from adapters.model import StubModel
from console.app import Desk
from core.types import Disposition, RuleStatus

NOTICE = """# NOTICE INVITING TENDER

**Tender Reference Number:** {ref}
**Tender Value (Rs.):** 5,00,00,000

## Eligibility Criteria

1. The bidder shall be registered as a Class-II contractor with the State PWD.

2. The bidder shall have satisfactorily completed similar work of {category}
of value not less than Rs. 90,00,000 in any one contract during the last 5 years.
"""

EXTRACT_REPLY = json.dumps({
    "tender_value_inr": 50000000,
    "client_type": "municipal",
    "criteria": [
        {"kind": "registration",
         "snippet": "The bidder shall be registered as a Class-II contractor with the State PWD.",
         "parsed": {"class": "Class-II"}},
        {"kind": "past_work",
         "snippet": "The bidder shall have satisfactorily completed similar work of allied civil work\nof value not less than Rs. 90,00,000 in any one contract during the last 5 years.",
         "parsed": {"min_value_inr": 9000000, "categories": ["allied civil work"],
                    "within_years": 5}},
    ],
})

DRAFT_REPLY = json.dumps({
    "stated": "Allied civil work covers municipal drainage and road works.",
    "confident": True,
    "why": "the reviewer reasoned from work type, not from this tender",
})


def build_corpus(root: Path, n: int) -> None:
    store = CorpusStore(root)
    for i in range(n):
        ref = f"2026_TEST_{i:03d}"
        store.save(FetchResult(
            url=f"https://eprocure.gov.in/eprocure/app?component=view&tender={ref}",
            ok=True,
            retrieved_at="2026-12-03T09:00:00+00:00",
            markdown=NOTICE.format(ref=ref, category="allied civil work"),
            status_code=200,
        ))
    store.write_manifest()
    (root / "answer_key.json").write_text(json.dumps([
        {"url": f"https://eprocure.gov.in/eprocure/app?component=view&tender=2026_TEST_{i:03d}",
         "ref": f"2026_TEST_{i:03d}", "organisation": "Test Municipal Corporation",
         "client_type": "municipal", "tender_value_inr": 50000000,
         "expected": "NEEDS_HUMAN", "why": "similarity", "exception_classes": []}
        for i in range(n)
    ]))


class TestConsoleLoop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        build_corpus(root / "corpus", 4)

        profile = json.loads(
            (Path(__file__).resolve().parent.parent / "profiles" / "bidder.json").read_text())
        (root / "bidder.json").write_text(json.dumps(profile))

        self.desk = Desk(corpus=str(root / "corpus"),
                         profile=str(root / "bidder.json"),
                         ledger=str(root / "ledger.json"),
                         batch_size=2, debarment="skip")
        self.desk.model = StubModel(replies={
            "extract ONLY the bidder eligibility": EXTRACT_REPLY,
            "Write the general rule": DRAFT_REPLY,
        }, default=EXTRACT_REPLY)

    def tearDown(self):
        self.tmp.cleanup()

    def wait(self, timeout=10):
        start = time.time()
        while self.desk.state()["progress"]["running"]:
            if time.time() - start > timeout:
                self.fail("batch did not finish")
            time.sleep(0.02)

    def test_the_whole_loop(self):
        # --- batch one: everything ambiguous should queue -----------------
        self.desk.run_batch()
        self.wait()

        s = self.desk.state()
        self.assertEqual(len(s["curve"]), 1)
        self.assertEqual(s["curve"][0]["total"], 2)
        self.assertEqual(s["curve"][0]["automation_rate"], 0.0)
        self.assertEqual(len(s["queue"]), 2)

        # Every queued tender keeps its citations, with provenance.
        first = s["queue"][0]["tender_id"]
        detail = self.desk.tender(first)
        self.assertEqual(len(detail["criteria"]), 2)
        self.assertTrue(detail["criteria"][0]["url"].startswith("https://eprocure.gov.in"))
        self.assertEqual(detail["criteria"][0]["retrieved_at"], "2026-12-03T09:00:00+00:00")

        # --- the reviewer decides, and a rule is drafted ------------------
        out = self.desk.resolve(first, "eligible", "drainage counts as allied civil work")
        self.assertIsNotNone(out.get("rule"), out)
        rule = out["rule"]
        self.assertIn("Allied civil work", rule["stated"])
        self.assertEqual(rule["decides"], "ELIGIBLE")

        # Scope defaults to the teaching case, not to everything.
        self.assertEqual(rule["scope"]["criterion_kinds"], ["past_work"])
        self.assertEqual(rule["scope"]["client_types"], ["municipal"])

        # It is proposed, not live.
        got = self.desk.ledger.get(rule["rule_id"])
        self.assertIs(got.status, RuleStatus.PROPOSED)
        self.assertEqual(self.desk.ledger.approved, [])

        # --- approval is a separate, named act ----------------------------
        self.desk.decide_rule(rule["rule_id"], True, "priyanshu")
        got = self.desk.ledger.get(rule["rule_id"])
        self.assertIs(got.status, RuleStatus.APPROVED)
        self.assertEqual(got.approved_by, "priyanshu")

        # --- batch two: the rule now settles what would have queued -------
        self.desk.run_batch()
        self.wait()

        s = self.desk.state()
        self.assertEqual(len(s["curve"]), 2)
        self.assertEqual(s["curve"][1]["automation_rate"], 1.0,
                         "the approved rule should have settled batch two")

        settled = [t for t in s["tenders"] if t["batch"] == 2]
        self.assertTrue(all(t["settled_by_rule"] == rule["rule_id"] for t in settled))
        self.assertTrue(all(t["disposition"] == "ELIGIBLE" for t in settled))

        self.assertEqual(self.desk.ledger.get(rule["rule_id"]).times_applied, 2)

    def test_rejecting_a_rule_leaves_nothing_in_force(self):
        self.desk.run_batch()
        self.wait()
        first = self.desk.state()["queue"][0]["tender_id"]
        out = self.desk.resolve(first, "not_eligible", "not similar enough")
        self.desk.decide_rule(out["rule"]["rule_id"], False, "priyanshu")

        self.assertEqual(self.desk.ledger.approved, [])
        self.desk.run_batch()
        self.wait()
        self.assertEqual(self.desk.state()["curve"][1]["automation_rate"], 0.0)

    def test_resolving_an_unknown_tender_is_refused(self):
        self.assertIn("error", self.desk.resolve("nope", "eligible", "x"))

    def test_a_model_that_teaches_nothing_still_resolves_the_case(self):
        self.desk.model = StubModel(replies={
            "extract ONLY": EXTRACT_REPLY,
            "Write the general rule": json.dumps(
                {"stated": "one-off", "confident": False, "why": "site specific"}),
        }, default=EXTRACT_REPLY)

        self.desk.run_batch()
        self.wait()
        first = self.desk.state()["queue"][0]["tender_id"]
        out = self.desk.resolve(first, "eligible", "specific to this site")

        self.assertIsNone(out["rule"])
        self.assertEqual(self.desk.ledger.rules, [])
        # The human's decision still stands on the tender itself.
        self.assertEqual(self.desk.tender(first)["disposition"], Disposition.ELIGIBLE.value)
        self.assertTrue(self.desk.ledger.already_resolved(first))

    def test_state_is_json_serialisable(self):
        """The UI reads this over HTTP; a stray enum breaks the page."""
        self.desk.run_batch()
        self.wait()
        json.dumps(self.desk.state())


if __name__ == "__main__":
    unittest.main()
