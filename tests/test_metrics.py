import unittest

from core import (
    AuditResult,
    BatchResult,
    CaseOutcome,
    Disposition,
    audit_sample,
    curve,
    spread,
)


def batch(batch_id="B1", eligible=0, not_eligible=0, queued=0, oos=0) -> BatchResult:
    outcomes = []
    n = 0
    for _ in range(eligible):
        n += 1
        outcomes.append(CaseOutcome(f"T-{n:04d}", Disposition.ELIGIBLE, settled_by_rule="R-001"))
    for _ in range(not_eligible):
        n += 1
        outcomes.append(CaseOutcome(f"T-{n:04d}", Disposition.NOT_ELIGIBLE))
    for _ in range(queued):
        n += 1
        outcomes.append(CaseOutcome(f"T-{n:04d}", Disposition.NEEDS_HUMAN, out_of_scope_hits=oos))
    return BatchResult(batch_id, outcomes)


class TestAutomationRate(unittest.TestCase):
    def test_counts(self):
        b = batch(eligible=3, not_eligible=5, queued=2)
        self.assertEqual(b.total, 10)
        self.assertEqual(b.auto_handled, 8)
        self.assertEqual(b.queued, 2)
        self.assertEqual(b.automation_rate, 0.8)

    def test_empty_batch_is_zero_not_a_crash(self):
        self.assertEqual(BatchResult("B0").automation_rate, 0.0)

    def test_needs_human_is_never_auto_handled(self):
        o = CaseOutcome("T-1", Disposition.NEEDS_HUMAN)
        self.assertFalse(o.auto_handled)

    def test_out_of_scope_attempts_are_summed(self):
        b = batch(eligible=1, queued=3, oos=2)
        self.assertEqual(b.out_of_scope_attempts, 6)


class TestAuditSample(unittest.TestCase):
    def test_sample_is_deterministic_for_a_fixed_seed(self):
        b = batch(eligible=20, not_eligible=20, queued=5)
        self.assertEqual(audit_sample(b, n=10, seed=42), audit_sample(b, n=10, seed=42))

    def test_sample_only_draws_from_auto_handled(self):
        b = batch(eligible=5, queued=20)
        picked = audit_sample(b, n=10, seed=1)
        self.assertEqual(len(picked), 5)
        self.assertTrue(set(picked).issubset(set(b.auto_handled_ids())))

    def test_small_batch_audits_everything(self):
        b = batch(eligible=3, queued=1)
        self.assertEqual(len(audit_sample(b, n=10)), 3)


class TestAuditResult(unittest.TestCase):
    def test_disagreement_rate(self):
        result = AuditResult(
            sampled={
                "T-1": Disposition.ELIGIBLE,
                "T-2": Disposition.NOT_ELIGIBLE,
                "T-3": Disposition.ELIGIBLE,
                "T-4": Disposition.NOT_ELIGIBLE,
            },
            human={
                "T-1": Disposition.ELIGIBLE,
                "T-2": Disposition.NOT_ELIGIBLE,
                "T-3": Disposition.NOT_ELIGIBLE,   # disagreement
                "T-4": Disposition.NOT_ELIGIBLE,
            },
        )
        self.assertEqual(result.n, 4)
        self.assertEqual(result.disagreements, ["T-3"])
        self.assertEqual(result.disagreement_rate, 0.25)

    def test_false_eligible_is_reported_separately(self):
        result = AuditResult(
            sampled={
                "T-1": Disposition.ELIGIBLE,      # human disagrees -> dangerous
                "T-2": Disposition.NOT_ELIGIBLE,  # human disagrees -> merely costly
            },
            human={
                "T-1": Disposition.NOT_ELIGIBLE,
                "T-2": Disposition.ELIGIBLE,
            },
        )
        self.assertEqual(result.disagreements, ["T-1", "T-2"])
        self.assertEqual(result.false_eligible, ["T-1"])

    def test_empty_audit_is_zero_not_a_crash(self):
        self.assertEqual(AuditResult({}, {}).disagreement_rate, 0.0)


class TestSpread(unittest.TestCase):
    def test_reports_variation_across_runs(self):
        s = spread([0.80, 0.84, 0.82])
        self.assertEqual(s["runs"], 3)
        self.assertEqual(s["min"], 0.80)
        self.assertEqual(s["max"], 0.84)
        self.assertGreater(s["stdev"], 0)

    def test_single_run_has_no_spread(self):
        self.assertEqual(spread([0.8])["stdev"], 0.0)

    def test_no_runs(self):
        self.assertEqual(spread([])["runs"], 0)


class TestCurve(unittest.TestCase):
    def test_rows_climb_over_batches(self):
        rows = curve([
            batch("B1", eligible=2, not_eligible=2, queued=6),
            batch("B2", eligible=4, not_eligible=3, queued=3),
            batch("B3", eligible=5, not_eligible=4, queued=1),
        ])
        rates = [r["automation_rate"] for r in rows]
        self.assertEqual(rates, [0.4, 0.7, 0.9])
        self.assertEqual(rows[0]["batch"], "B1")
        self.assertEqual(rows[2]["queued"], 1)


if __name__ == "__main__":
    unittest.main()
