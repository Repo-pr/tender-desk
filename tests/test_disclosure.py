"""Debarment disclosure, and the results export.

Debarment is the one check that cannot be made from the notice alone — it
needs the live exclusion list. The project's whole argument is that the
system never asserts what it has not verified, so a hardcoded "checked"
would be the worst bug in the codebase. These tests hold that line.
"""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from adapters.fetch import FetchResult
from adapters.model import StubModel
from console.app import Desk
from tests.test_console import EXTRACT_REPLY, DRAFT_REPLY, build_corpus


def make_desk(root: Path, **kw) -> Desk:
    profile = json.loads(
        (Path(__file__).resolve().parent.parent / "profiles" / "bidder.json").read_text())
    (root / "bidder.json").write_text(json.dumps(profile))
    desk = Desk(corpus=str(root / "corpus"), profile=str(root / "bidder.json"),
                ledger=str(root / "ledger.json"), batch_size=3, debarment="sync", **kw)
    desk.model = StubModel(replies={
        "extract ONLY the bidder eligibility": EXTRACT_REPLY,
        "Write the general rule": DRAFT_REPLY,
    }, default=EXTRACT_REPLY)
    return desk


class TestDebarmentDisclosure(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        build_corpus(self.root / "corpus", 3)

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_key_is_disclosed_not_assumed_silently(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            desk = make_desk(self.root)
        d = desk.debarment
        self.assertFalse(d["checked"])
        self.assertTrue(d["assumed_clear"])
        self.assertIn("not consulted", d["note"])
        # It is surfaced to the UI, not buried.
        self.assertEqual(desk.state()["debarment"]["checked"], False)

    def test_an_unverified_status_still_lets_the_run_proceed(self):
        """A disclosed override, not a dead end. Blocking every tender on an
        unreachable portal would be useless; hiding it would be dishonest."""
        with mock.patch.dict(os.environ, {}, clear=True):
            desk = make_desk(self.root)
        self.assertTrue(desk.profile.debarment_checked)

        desk.run_batch()
        start = time.time()
        while desk.state()["progress"]["running"]:
            if time.time() - start > 10:
                self.fail("batch did not finish")
            time.sleep(0.02)
        self.assertEqual(desk.state()["curve"][0]["total"], 3)

    def test_an_unreachable_list_records_the_error(self):
        fail = FetchResult("u", ok=False, retrieved_at="t", error="504 timeout")
        with mock.patch.dict(os.environ, {"OLOSTEP_API_KEY": "x"}, clear=True), \
             mock.patch("adapters.fetch.OlostepFetcher.fetch", return_value=fail):
            desk = make_desk(self.root)
        d = desk.debarment
        self.assertFalse(d["checked"])
        self.assertIn("504 timeout", d["note"])
        self.assertIn("not verified", d["note"])

    def test_a_reachable_list_is_recorded_as_verified(self):
        ok = FetchResult("u", ok=True, retrieved_at="t",
                         markdown="Debarment List\n\nSome Other Firm Pvt Ltd")
        with mock.patch.dict(os.environ, {"OLOSTEP_API_KEY": "x"}, clear=True), \
             mock.patch("adapters.fetch.OlostepFetcher.fetch", return_value=ok):
            desk = make_desk(self.root)
        d = desk.debarment
        self.assertTrue(d["checked"])
        self.assertFalse(d["assumed_clear"])
        self.assertIn("not listed", d["note"])

    def test_a_listed_bidder_is_caught(self):
        listed = FetchResult("u", ok=True, retrieved_at="t",
                             markdown="Debarment List\n\nSaptak Infra Works Pvt Ltd")
        with mock.patch.dict(os.environ, {"OLOSTEP_API_KEY": "x"}, clear=True), \
             mock.patch("adapters.fetch.OlostepFetcher.fetch", return_value=listed):
            desk = make_desk(self.root)
        self.assertIn("APPEARS", desk.debarment["note"])


class TestResultsExport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        build_corpus(self.root / "corpus", 6)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.desk = make_desk(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def wait(self):
        start = time.time()
        while self.desk.state()["progress"]["running"]:
            if time.time() - start > 10:
                self.fail("batch did not finish")
            time.sleep(0.02)

    def test_export_is_serialisable_and_carries_the_headline(self):
        self.desk.run_batch(); self.wait()
        out = self.desk.results_file()
        json.dumps(out)

        h = out["headline"]
        for field in ("first_batch_automation", "last_batch_automation",
                      "out_of_scope_attempts", "audit_seed", "disagreement_rate"):
            self.assertIn(field, h)

    def test_export_says_whether_debarment_was_verified(self):
        """A figure that depends on an unverified assumption has to carry it."""
        out = self.desk.results_file()
        self.assertIn("debarment", out)
        self.assertFalse(out["debarment"]["checked"])

    def test_export_reports_corpus_drift(self):
        out = self.desk.results_file()
        self.assertEqual(out["corpus"]["drift"], [])

        key = self.desk.store.entries[self.desk.urls[0]].key
        (self.root / "corpus" / "pages" / f"{key}.md").write_text("tampered")
        self.assertTrue(self.desk.results_file()["corpus"]["drift"])

    def test_export_names_the_models(self):
        out = self.desk.results_file()
        self.assertIn("models", out)


if __name__ == "__main__":
    unittest.main()
