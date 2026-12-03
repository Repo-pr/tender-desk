"""The corpus on disk: raw bytes plus a manifest.

Why raw bytes and not parsed text: provenance. When the system claims a
tender required a turnover of five crore, it has to be able to show the page
it read that on, exactly as it read it. A re-parse six days later against a
changed extractor is not evidence.

Why a manifest with hashes: so you can prove the measured run and the demo
used the same inputs, and so a page that changed between pulls is visible
rather than silent.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .fetch import FetchResult


def url_key(url: str) -> str:
    """Stable filename for a URL. First 16 hex of its sha256."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class ManifestEntry:
    url: str
    key: str
    retrieved_at: str
    content_sha256: str
    bytes: int
    status_code: int | None
    title: str | None

    def to_dict(self) -> dict:
        return self.__dict__.copy()

    @staticmethod
    def from_dict(d: dict) -> "ManifestEntry":
        return ManifestEntry(**d)


class CorpusStore:
    """A directory of fetched pages plus manifest.json.

    Layout:
        corpus/
          manifest.json
          pages/<key>.md
          pages/<key>.html
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.pages = self.root / "pages"
        self.manifest_path = self.root / "manifest.json"
        self.entries: dict[str, ManifestEntry] = {}
        if self.manifest_path.exists():
            raw = json.loads(self.manifest_path.read_text())
            self.entries = {
                e["url"]: ManifestEntry.from_dict(e) for e in raw.get("entries", [])
            }

    # ---------------------------------------------------------------- write

    def save(self, result: FetchResult) -> ManifestEntry:
        """Write one page and record it. Overwrites a previous pull of the
        same URL, but the manifest records the new hash and timestamp, so a
        page that changed is visible by diffing manifests between pulls."""
        if not result.ok:
            raise ValueError(f"refusing to store a failed fetch: {result.url}")

        self.pages.mkdir(parents=True, exist_ok=True)
        key = url_key(result.url)

        if result.markdown:
            (self.pages / f"{key}.md").write_text(result.markdown)
        if result.html:
            (self.pages / f"{key}.html").write_text(result.html)

        entry = ManifestEntry(
            url=result.url,
            key=key,
            retrieved_at=result.retrieved_at,
            content_sha256=content_hash(result.content),
            bytes=len(result.content.encode("utf-8")),
            status_code=result.status_code,
            title=result.title,
        )
        self.entries[result.url] = entry
        return entry

    def write_manifest(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = {
            "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "count": len(self.entries),
            "entries": [e.to_dict() for e in self.entries.values()],
        }
        self.manifest_path.write_text(json.dumps(payload, indent=2))

    # ----------------------------------------------------------------- read

    def load(self, url: str) -> FetchResult | None:
        entry = self.entries.get(url)
        if entry is None:
            return None

        md_path = self.pages / f"{entry.key}.md"
        html_path = self.pages / f"{entry.key}.html"
        markdown = md_path.read_text() if md_path.exists() else None
        html = html_path.read_text() if html_path.exists() else None
        if markdown is None and html is None:
            return None  # manifest says we have it, disk disagrees

        return FetchResult(
            url=url,
            ok=True,
            retrieved_at=entry.retrieved_at,
            markdown=markdown,
            html=html,
            status_code=entry.status_code,
            title=entry.title,
            from_cache=True,
        )

    def urls(self) -> list[str]:
        return sorted(self.entries)

    def __len__(self) -> int:
        return len(self.entries)

    # --------------------------------------------------------------- verify

    def verify(self) -> list[str]:
        """Check every manifest entry still matches the bytes on disk.

        Run this before a measured batch. If it returns anything, the corpus
        drifted and the numbers from it are not comparable to earlier ones.
        """
        problems: list[str] = []
        for url, entry in self.entries.items():
            got = self.load(url)
            if got is None:
                problems.append(f"{url}: in manifest, missing on disk")
                continue
            if content_hash(got.content) != entry.content_sha256:
                problems.append(f"{url}: content hash changed since the pull")
        return problems
