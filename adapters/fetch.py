"""Fetching, behind one interface.

The core package imports nothing that talks to a network. Everything that
does lives here, behind `Fetcher`, so the decision logic stays testable
offline and the demo can run from a local corpus instead of a live
government portal that may be down on the day.

Three implementations:

  OlostepFetcher  - the real thing, needs OLOSTEP_API_KEY
  CachedFetcher   - serves from the corpus on disk; what the demo uses
  StubFetcher     - canned answers for tests

Standard library only. `urllib` rather than `requests`, so there is nothing
to install and nothing to explain.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

API_SCRAPE = "https://api.olostep.com/v1/scrapes"
API_BATCH = "https://api.olostep.com/v1/batches"
API_RETRIEVE = "https://api.olostep.com/v1/retrieve"

# Olostep returns 504 / scrape_poll_timeout when a scrape passes roughly 55
# seconds, and their docs say that is safe to retry.
#
# 0 is our own marker for "no HTTP response at all" — a socket timeout or a
# dropped connection. Those are the most retryable failures there are, and
# leaving them out meant a slow target gave up after a single attempt.
RETRYABLE_STATUS = {0, 429, 502, 503, 504}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class FetchResult:
    """One page, plus everything needed to cite it later.

    `retrieved_at` is not decoration. A tender decision has to say when the
    evidence behind it was read, because the page can change underneath you.
    """

    url: str
    ok: bool
    retrieved_at: str
    markdown: str | None = None
    html: str | None = None
    status_code: int | None = None
    title: str | None = None
    error: str | None = None
    from_cache: bool = False

    @property
    def content(self) -> str:
        return self.markdown or self.html or ""

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "ok": self.ok,
            "retrieved_at": self.retrieved_at,
            "status_code": self.status_code,
            "title": self.title,
            "error": self.error,
            "from_cache": self.from_cache,
            "bytes": len(self.content.encode("utf-8")),
        }


class Fetcher(Protocol):
    def fetch(self, url: str) -> FetchResult: ...


# --------------------------------------------------------------- the real one

class OlostepFetcher:
    """Olostep's scrape API.

    Args:
        api_key:   defaults to the OLOSTEP_API_KEY environment variable
        formats:   which representations to ask for; markdown is what the
                   extractor reads, html is kept as the provenance original
        max_age:   seconds of cache Olostep may serve from, up to 7 days.
                   Non-zero here costs no credits on a repeat and makes
                   re-running a pull cheap.
        retries:   attempts on a retryable status, with linear backoff
    """

    def __init__(
        self,
        api_key: str | None = None,
        formats: tuple[str, ...] = ("markdown", "html"),
        max_age: int = 0,
        retries: int = 3,
        timeout: int = 150,
    ) -> None:
        self.api_key = api_key or os.environ.get("OLOSTEP_API_KEY", "")
        if not self.api_key:
            raise RuntimeError(
                "No Olostep API key. Put OLOSTEP_API_KEY in .env, or pass api_key="
            )
        self.formats = list(formats)
        self.max_age = max_age
        self.retries = retries
        self.timeout = timeout
        # Milliseconds to let a page's JavaScript run before reading it.
        # Government portals render their listings client-side, so a plain
        # scrape returns an empty shell.
        self.wait_ms = 0

    def _post(self, url: str, payload: dict) -> tuple[int, dict]:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read().decode("utf-8"))
            except Exception:
                return e.code, {"error": {"message": str(e)}}
        except Exception as e:  # network-level, not an HTTP response
            return 0, {"error": {"message": str(e)}}

    def fetch(self, url: str) -> FetchResult:
        payload = {
            "url_to_scrape": url,
            "formats": self.formats,
        }
        if self.max_age:
            payload["max_age"] = self.max_age
        if self.wait_ms:
            payload["wait_before_scraping"] = self.wait_ms

        last_error = "no attempt made"
        for attempt in range(1, self.retries + 1):
            status, data = self._post(API_SCRAPE, payload)

            if status == 200:
                result = data.get("result", {}) or {}
                meta = result.get("page_metadata", {}) or {}
                return FetchResult(
                    url=url,
                    ok=True,
                    retrieved_at=_now(),
                    markdown=result.get("markdown_content"),
                    html=result.get("html_content"),
                    status_code=meta.get("status_code"),
                    title=meta.get("title") or None,
                )

            err = (data.get("error") or {})
            last_error = f"{status} {err.get('code', '')} {err.get('message', '')}".strip()

            if status not in RETRYABLE_STATUS:
                break
            if attempt < self.retries:
                time.sleep(attempt * 2)  # 2s, 4s

        return FetchResult(url=url, ok=False, retrieved_at=_now(), error=last_error)

    # -- batch ------------------------------------------------------------

    def start_batch(self, urls: list[str], prefix: str = "t") -> str:
        """Submit up to 100 URLs (new-account cap) and return the batch id."""
        items = [{"custom_id": f"{prefix}-{i:04d}", "url": u} for i, u in enumerate(urls)]
        status, data = self._post(API_BATCH, {"items": items})
        if status != 200:
            raise RuntimeError(f"batch create failed: {status} {data}")
        return data["id"]

    def batch_status(self, batch_id: str) -> dict:
        req = urllib.request.Request(
            f"{API_BATCH}/{batch_id}",
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))


# ------------------------------------------------------------ the demo's one

class CachedFetcher:
    """Serves pages from the corpus on disk. Never touches the network.

    This is what the demo and the measured runs use. A hosted government
    portal being slow, blocked or down on 19 December must not be able to
    break the demo, and a measured result has to be reproducible from the
    same bytes.

    If `fallback` is given, a miss is fetched live and written into the
    corpus — useful while building, switched off when measuring.
    """

    def __init__(self, store, fallback: Fetcher | None = None) -> None:
        self.store = store
        self.fallback = fallback
        self.misses: list[str] = []

    def fetch(self, url: str) -> FetchResult:
        hit = self.store.load(url)
        if hit is not None:
            hit.from_cache = True
            return hit

        self.misses.append(url)
        if self.fallback is None:
            return FetchResult(
                url=url,
                ok=False,
                retrieved_at=_now(),
                error="not in corpus, and no live fallback configured",
            )

        fresh = self.fallback.fetch(url)
        if fresh.ok:
            self.store.save(fresh)
        return fresh


# ------------------------------------------------------------------- testing

@dataclass
class StubFetcher:
    """Canned answers, for tests. Records what was asked for."""

    pages: dict[str, str] = field(default_factory=dict)
    fail: set[str] = field(default_factory=set)
    calls: list[str] = field(default_factory=list)

    def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        if url in self.fail:
            return FetchResult(url=url, ok=False, retrieved_at=_now(), error="stub failure")
        if url not in self.pages:
            return FetchResult(url=url, ok=False, retrieved_at=_now(), error="404 stub")
        return FetchResult(
            url=url,
            ok=True,
            retrieved_at=_now(),
            markdown=self.pages[url],
            status_code=200,
            title="stub page",
        )
