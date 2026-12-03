"""Everything that talks to the outside world.

The `core` package must never import from here. That separation is what
keeps the decision logic testable with no keys and no network, and it is
worth defending when something seems easier to wire directly.
"""

from .fetch import (
    CachedFetcher,
    FetchResult,
    Fetcher,
    OlostepFetcher,
    StubFetcher,
)
from .corpus import CorpusStore, ManifestEntry, content_hash, url_key

__all__ = [
    "CachedFetcher",
    "FetchResult",
    "Fetcher",
    "OlostepFetcher",
    "StubFetcher",
    "CorpusStore",
    "ManifestEntry",
    "content_hash",
    "url_key",
]
