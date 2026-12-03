#!/usr/bin/env python3
"""Ask the Gemini API which models this key can actually use.

    python scripts\\list_models.py

Model names change, and a wrong one returns 404 with no hint. This lists
what the key really has, and suggests the line to put in .env.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import os  # noqa: E402

from scripts.pull_corpus import load_dotenv  # noqa: E402

# Preference order for this project: fast, cheap, generous free tier, and
# able to return JSON. The `-latest` aliases come first because Google keeps
# them pointed at a current model, so a retirement does not break the build.
PREFERRED = ("gemini-flash-latest", "gemini-flash-lite-latest", "flash", "pro")


def main() -> int:
    load_dotenv()
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key or key.startswith("paste_"):
        print("No GEMINI_API_KEY in .env")
        return 1

    for version in ("v1beta", "v1"):
        url = f"https://generativelanguage.googleapis.com/{version}/models"
        req = urllib.request.Request(url, headers={"x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            print(f"{version}: HTTP {e.code} — {body}")
            continue
        except Exception as e:
            print(f"{version}: {e}")
            continue

        models = data.get("models", [])
        usable = [
            m for m in models
            if "generateContent" in (m.get("supportedGenerationMethods") or [])
        ]
        print(f"\n{version}: {len(models)} models, {len(usable)} support generateContent\n")

        names = []
        for m in usable:
            name = m.get("name", "").replace("models/", "")
            names.append(name)
            print(f"  {name:<44} {m.get('displayName', '')}")

        if not names:
            continue

        pick = None
        for want in PREFERRED:
            hits = sorted(n for n in names if want in n and "vision" not in n)
            if hits:
                pick = hits[0]
                break
        pick = pick or names[0]

        print(f"\nPut this line in .env:\n\n    GEMINI_MODEL={pick}\n")
        print(f"and if {version} is not v1beta, tell me — the endpoint needs changing.")
        return 0

    print("\nNeither API version answered. Paste this whole output.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
