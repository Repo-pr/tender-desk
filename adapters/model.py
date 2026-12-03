"""The language model, behind one interface.

Only two jobs in this whole system actually need a model: turning tender
prose into structured criteria, and judging whether one past work is
"similar" to another. Everything else — thresholds, registration classes,
recency windows — is arithmetic, and arithmetic belongs in `core` where it
can be tested without a key.

Keeping the model behind `Model` is what lets the decision logic be tested
offline and the measured runs be reproducible.

Standard library only; `urllib`, not `requests`.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:generateContent"
)
# Worth retrying on the same model: capacity and transport problems that
# clear on their own within seconds.
RETRYABLE = {0, 500, 502, 503, 504}

# Not worth retrying here, but worth trying a different model: a quota is
# exhausted for a window, and a retired model will not come back. With a
# chain available, moving on beats waiting.
NEXT_MODEL = {400, 403, 404, 429}

# Tried in order. Flash-Lite first: the lite tiers carry far higher free
# quotas and are much less contended than the headline models, which is
# what actually matters on a free key running sixty tenders.
#
# The 2.5 family is deliberately absent — Google returns 404 for it on new
# accounts, pointing at 3.5-flash-lite instead.
DEFAULT_CHAIN = ("gemini-3.5-flash-lite,gemini-3.1-flash-lite,"
                 "gemini-3.5-flash,gemini-flash-latest")


@dataclass
class ModelReply:
    ok: bool
    text: str = ""
    error: str | None = None
    model: str = ""

    def as_json(self) -> Any | None:
        """Parse the reply as JSON, tolerating a ```json fence.

        Returns None rather than raising. A model that returns something
        unparseable is a normal event, and the caller turns it into an
        UNPARSEABLE_CRITERION exception instead of a crash.
        """
        if not self.ok or not self.text.strip():
            return None
        text = self.text.strip()
        fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
        if fence:
            text = fence.group(1)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None


class Model(Protocol):
    def complete(self, prompt: str, *, json_out: bool = False) -> ModelReply: ...


class GeminiModel:
    """Google AI Studio. No card needed, key from GEMINI_API_KEY."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        temperature: float = 0.0,
        retries: int = 3,
        timeout: int = 60,
    ) -> None:
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        if not self.api_key:
            raise RuntimeError(
                "No Gemini key. Put GEMINI_API_KEY in .env, or pass api_key="
            )
        # Model names change and a wrong one returns a bare 404, so this is
        # configurable from .env rather than pinned in code.
        # `scripts/list_models.py` prints what a given key can actually use.
        #
        # GEMINI_MODEL may be a comma-separated chain. A free tier returns
        # 503 "high demand" on popular aliases at busy times, so rather than
        # failing the run we move down the chain. The model that answered is
        # recorded on the reply, because a measured result should say which
        # model produced it.
        raw = model or os.environ.get("GEMINI_MODEL", "") or DEFAULT_CHAIN
        self.models = [m.strip() for m in raw.split(",") if m.strip()]
        self.model = self.models[0]
        # Temperature 0 by default: the same tender should give the same
        # reading twice. It will not always, which is why run spread gets
        # reported, but there is no reason to add variance on purpose.
        self.temperature = temperature
        self.retries = retries
        self.timeout = timeout
        self.backoff = (3, 8, 15)   # seconds; capacity does not clear in two
        self.calls = 0

    def complete(self, prompt: str, *, json_out: bool = False) -> ModelReply:
        body: dict[str, Any] = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": self.temperature},
        }
        if json_out:
            body["generationConfig"]["responseMimeType"] = "application/json"

        data = json.dumps(body).encode("utf-8")
        failures: list[str] = []

        for model in self.models:
            url = GEMINI_URL.format(model=model)
            last = "no attempt made"
            fatal = False

            for attempt in range(1, self.retries + 1):
                req = urllib.request.Request(
                    url,
                    data=data,
                    headers={
                        "Content-Type": "application/json",
                        "x-goog-api-key": self.api_key,
                    },
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                        payload = json.loads(resp.read().decode("utf-8"))
                    self.calls += 1
                    self.model = model          # whichever one actually answered
                    return ModelReply(ok=True, text=_first_text(payload), model=model)
                except urllib.error.HTTPError as e:
                    # Google explains its 4xx responses in the body. Dropping
                    # it turns a fixable error into a mystery, so it is kept.
                    try:
                        raw = e.read().decode("utf-8", "replace")
                        detail = json.loads(raw).get("error", {}).get("message", raw)
                    except Exception:
                        detail = ""
                    last = f"{e.code} {e.reason}: {detail[:300]}".strip()
                    if e.code not in RETRYABLE:
                        # Quota exhausted or model retired: three retries
                        # here would only waste a minute before failing the
                        # same way. Go to the next model at once.
                        fatal = True
                        break
                except Exception as e:
                    last = str(e)

                if attempt < self.retries:
                    # Capacity problems do not clear in two seconds.
                    time.sleep(self.backoff[min(attempt - 1, len(self.backoff) - 1)])

            failures.append(f"{model}: {last}")
            if fatal and len(self.models) == 1:
                break

        return ModelReply(ok=False, error=" | ".join(failures), model=self.models[0])


def _first_text(payload: dict) -> str:
    """Pull the text out of a Gemini response, defensively.

    A blocked or empty candidate is a normal outcome, not an exception.
    """
    for cand in payload.get("candidates", []) or []:
        for part in (cand.get("content", {}) or {}).get("parts", []) or []:
            if "text" in part:
                return part["text"]
    return ""


@dataclass
class StubModel:
    """Scripted replies, for tests and for the offline demo.

    `replies` is matched by substring against the prompt, so a test can say
    "when the prompt mentions stormwater, answer this". Unmatched prompts
    return `default`, which is an empty reply by design: the system should
    behave sensibly when the model gives it nothing.
    """

    replies: dict[str, str] = field(default_factory=dict)
    default: str = ""
    fail: bool = False
    prompts: list[str] = field(default_factory=list)

    def complete(self, prompt: str, *, json_out: bool = False) -> ModelReply:
        self.prompts.append(prompt)
        if self.fail:
            return ModelReply(ok=False, error="stub failure", model="stub")
        for needle, reply in self.replies.items():
            if needle.lower() in prompt.lower():
                return ModelReply(ok=True, text=reply, model="stub")
        return ModelReply(ok=True, text=self.default, model="stub")
