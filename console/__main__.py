"""python -m console

Locally this binds to 127.0.0.1:8000. On a host like Render, PORT and HOST
come from the environment, so no flags are needed there.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.pull_corpus import load_dotenv  # noqa: E402

load_dotenv()

from console.app import serve  # noqa: E402

ap = argparse.ArgumentParser(description="Tender Desk — the reviewer console")
ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
ap.add_argument("--corpus", default="corpus")
ap.add_argument("--profile", default="profiles/bidder.json")
ap.add_argument("--ledger", default="ledger.json")
ap.add_argument("--batch-size", type=int, default=15)
args = ap.parse_args()

serve(port=args.port, host=args.host, corpus=args.corpus, profile=args.profile,
      ledger=args.ledger, batch_size=args.batch_size)
