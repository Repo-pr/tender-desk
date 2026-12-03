import tempfile
import unittest
from pathlib import Path

from adapters import CachedFetcher, CorpusStore, FetchResult, StubFetcher, url_key
from adapters.corpus import content_hash


class TestStubFetcher(unittest.TestCase):
    def test_hit(self):
        f = StubFetcher(pages={"https://x/1": "# Tender One"})
        r = f.fetch("https://x/1")
        self.assertTrue(r.ok)
        self.assertEqual(r.markdown, "# Tender One")
        self.assertEqual(r.content, "# Tender One")
        self.assertEqual(f.calls, ["https://x/1"])

    def test_miss_and_failure_are_not_ok(self):
        f = StubFetcher(pages={}, fail={"https://x/boom"})
        self.assertFalse(f.fetch("https://x/missing").ok)
        self.assertFalse(f.fetch("https://x/boom").ok)


class TestCorpusStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = CorpusStore(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _result(self, url="https://x/1", md="# Tender One") -> FetchResult:
        return FetchResult(url=url, ok=True, retrieved_at="2026-11-23T09:00:00+00:00",
                           markdown=md, html="<h1>Tender One</h1>",
                           status_code=200, title="Tender One")

    def test_save_and_load_round_trip(self):
        self.store.save(self._result())
        self.store.write_manifest()

        reopened = CorpusStore(self.tmp.name)
        got = reopened.load("https://x/1")
        self.assertIsNotNone(got)
        self.assertEqual(got.markdown, "# Tender One")
        self.assertTrue(got.from_cache)
        # The retrieval time survives, because a citation needs it.
        self.assertEqual(got.retrieved_at, "2026-11-23T09:00:00+00:00")

    def test_manifest_records_a_content_hash(self):
        entry = self.store.save(self._result())
        self.assertEqual(entry.content_sha256, content_hash("# Tender One"))
        self.assertEqual(entry.bytes, len("# Tender One".encode()))

    def test_refuses_to_store_a_failed_fetch(self):
        bad = FetchResult(url="https://x/2", ok=False, retrieved_at="t", error="404")
        with self.assertRaises(ValueError):
            self.store.save(bad)

    def test_load_miss_returns_none(self):
        self.assertIsNone(self.store.load("https://x/never"))

    def test_verify_passes_on_a_clean_corpus(self):
        self.store.save(self._result())
        self.store.write_manifest()
        self.assertEqual(CorpusStore(self.tmp.name).verify(), [])

    def test_verify_catches_content_drift(self):
        self.store.save(self._result())
        self.store.write_manifest()

        # Someone edits a stored page after the pull.
        key = url_key("https://x/1")
        (Path(self.tmp.name) / "pages" / f"{key}.md").write_text("# Tampered")

        problems = CorpusStore(self.tmp.name).verify()
        self.assertEqual(len(problems), 1)
        self.assertIn("content hash changed", problems[0])

    def test_verify_catches_a_missing_page(self):
        self.store.save(self._result())
        self.store.write_manifest()

        key = url_key("https://x/1")
        root = Path(self.tmp.name) / "pages"
        (root / f"{key}.md").unlink()
        (root / f"{key}.html").unlink()

        problems = CorpusStore(self.tmp.name).verify()
        self.assertEqual(len(problems), 1)
        self.assertIn("missing on disk", problems[0])


class TestCachedFetcher(unittest.TestCase):
    """The demo must not depend on a live government portal."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = CorpusStore(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_serves_from_corpus_without_touching_the_network(self):
        self.store.save(FetchResult("https://x/1", True, "t", markdown="# Cached"))
        live = StubFetcher(pages={"https://x/1": "# Live"})

        got = CachedFetcher(self.store, fallback=live).fetch("https://x/1")
        self.assertEqual(got.markdown, "# Cached")
        self.assertTrue(got.from_cache)
        self.assertEqual(live.calls, [])  # the network was never asked

    def test_miss_without_fallback_fails_loudly(self):
        f = CachedFetcher(self.store, fallback=None)
        got = f.fetch("https://x/absent")
        self.assertFalse(got.ok)
        self.assertIn("not in corpus", got.error)
        self.assertEqual(f.misses, ["https://x/absent"])

    def test_miss_with_fallback_fetches_and_stores(self):
        live = StubFetcher(pages={"https://x/2": "# Fresh"})
        f = CachedFetcher(self.store, fallback=live)

        first = f.fetch("https://x/2")
        self.assertTrue(first.ok)
        self.assertEqual(live.calls, ["https://x/2"])

        # Now it is in the corpus, so a second ask does not hit the network.
        second = f.fetch("https://x/2")
        self.assertTrue(second.from_cache)
        self.assertEqual(live.calls, ["https://x/2"])

    def test_failed_fallback_is_not_stored(self):
        live = StubFetcher(pages={}, fail={"https://x/3"})
        f = CachedFetcher(self.store, fallback=live)
        self.assertFalse(f.fetch("https://x/3").ok)
        self.assertEqual(len(self.store), 0)


class TestCoreStaysOffline(unittest.TestCase):
    """A guard against the easiest architectural mistake.

    If `core` ever imports a network module, the decision logic stops being
    testable without keys and the demo stops being reproducible.
    """

    def test_core_imports_nothing_that_talks_to_a_network(self):
        banned = ("urllib", "http", "socket", "requests", "adapters")
        root = Path(__file__).resolve().parent.parent / "core"
        for path in root.glob("*.py"):
            text = path.read_text()
            for name in banned:
                self.assertNotIn(
                    f"import {name}", text,
                    f"{path.name} imports {name}; core must stay offline",
                )


if __name__ == "__main__":
    unittest.main()
