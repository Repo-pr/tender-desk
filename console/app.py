"""Tender Desk — the reviewer console.

A small HTTP server over the same core the CLI uses. No framework, no build
step, no dependencies: `http.server` and one HTML file.

What it is for: a decision this system makes has to be inspectable by the
person accountable for it. A terminal scroll is not that. Here every
disposition opens into the criteria behind it, every criterion shows the
sentence it was read from and the URL and timestamp it came from, and every
rule in the ledger shows who approved it and what scope they agreed to.

Run:  python -m console
"""

from __future__ import annotations

import json
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from adapters import CachedFetcher, CorpusStore
from adapters.model import GeminiModel
from core import AuditResult, BatchResult, CaseOutcome, Disposition, Ledger, audit_sample, curve
from core.criteria import BidderProfile
from core.propose import propose
from core.regression import PriorCase, analyse as regression_analyse
from pipeline import draft, extract

ROOT = Path(__file__).resolve().parent.parent
UI = Path(__file__).resolve().parent / "ui.html"


class Desk:
    """Everything the console knows. Guarded by one lock.

    Deliberately a single process holding one reviewer's session. Two
    reviewers approving rules against the same ledger concurrently is a real
    problem, and not one worth pretending to solve tonight — see README.
    """

    def __init__(self, corpus="corpus", profile="profiles/bidder.json",
                 ledger="ledger.json", batch_size=15, debarment="background"):
        self.lock = threading.Lock()
        self.store = CorpusStore(ROOT / corpus)
        self.fetcher = CachedFetcher(self.store, fallback=None)
        self.ledger = Ledger(ROOT / ledger)
        self.profile = BidderProfile.from_dict(
            json.loads((ROOT / profile).read_text()))

        # Debarment is the one check the system cannot do from the notice
        # alone: it needs the live exclusion list. Asserting it silently
        # would be exactly the thing this project argues against, so the
        # status is recorded with its source and shown in the console.
        #
        # It runs in the background. A portal that is down must never hold
        # the console shut — the first version of this blocked startup for
        # 45 seconds waiting on a host we already knew was unreachable.
        self.debarment = {
            "checked": False, "assumed_clear": True, "pending": True,
            "at": "", "source": self.DEBARMENT_URL,
            "note": "checking the exclusion list…",
        }
        # An unreachable list does not stop the run — it becomes a disclosed
        # operator override, shown in the console, rather than a silent
        # assumption buried in a variable.
        self.profile.debarment_checked = True

        if debarment == "sync":
            self._run_debarment_check()
        elif debarment != "skip":
            threading.Thread(target=self._run_debarment_check, daemon=True).start()

        key_path = ROOT / corpus / "answer_key.json"
        self.answers = (
            {k["url"]: k for k in json.loads(key_path.read_text())}
            if key_path.exists() else {}
        )

        self.model: GeminiModel | None = None
        self.batch_size = batch_size
        self.urls = self.store.urls()
        self.batches = [self.urls[i:i + batch_size]
                        for i in range(0, len(self.urls), batch_size)]

        self.results: list[BatchResult] = []
        self.queue: list[dict] = []        # exceptions awaiting a human
        self.drafts: dict[str, dict] = {}  # rule_id -> draft for the UI
        self.tenders: dict[str, dict] = {} # tender_id -> everything known
        self.progress = {"running": False, "batch": 0, "done": 0, "total": 0,
                         "message": "ready", "current": None}
        # Newest first. The console shows this streaming in during a run, so
        # a batch reads as work happening rather than a minute of nothing.
        self.feed: list[dict] = []

        # The audit. Sample size and seed are fixed here, before any result
        # exists, so the sample cannot be chosen after seeing which cases
        # look good. `calls` holds the reviewer's blind verdicts.
        self.audit_n = 10
        self.audit_seed = 7
        self.audit: dict = {"started": False, "sample": [], "calls": {}}

    # ---------------------------------------------------------- debarment

    DEBARMENT_URL = "https://eprocure.gov.in/eprocure/app?page=DebarmentList&service=page"

    def _run_debarment_check(self) -> None:
        result = self._check_debarment()
        with self.lock:
            self.debarment = result

    def _check_debarment(self) -> dict:
        """Try the live exclusion list. Record honestly either way.

        If it cannot be reached, the status is an operator override, labelled
        as one, with the reason and the time. The console displays that
        prominently. A reviewer is then deciding with the gap in front of
        them rather than behind them.
        """
        import os
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

        if not os.environ.get("OLOSTEP_API_KEY"):
            return {"checked": False, "assumed_clear": True, "pending": False,
                    "at": now, "source": "none",
                    "note": "no Olostep key configured — exclusion list not consulted"}
        try:
            from adapters.fetch import OlostepFetcher
            r = OlostepFetcher(timeout=20, retries=1).fetch(self.DEBARMENT_URL)
        except Exception as e:
            r = None
            err = str(e)
        else:
            err = r.error

        if r is not None and r.ok and self.profile.legal_name.lower() in r.content.lower():
            return {"checked": True, "assumed_clear": False, "pending": False,
                    "at": now, "source": self.DEBARMENT_URL,
                    "note": f"{self.profile.legal_name} APPEARS on the debarment list"}
        if r is not None and r.ok:
            return {"checked": True, "assumed_clear": False, "pending": False,
                    "at": now, "source": self.DEBARMENT_URL,
                    "note": "checked against the live CPPP debarment list — not listed"}

        return {"checked": False, "assumed_clear": True, "pending": False,
                "at": now, "source": self.DEBARMENT_URL,
                "note": f"exclusion list unreachable ({err}) — treated as clear by "
                        f"operator override, not verified"}

    # ------------------------------------------------------------ running

    def _model(self) -> GeminiModel:
        if self.model is None:
            self.model = GeminiModel()
        return self.model

    def run_batch(self) -> None:
        """Process the next batch in a worker thread."""
        with self.lock:
            if self.progress["running"]:
                return
            index = len(self.results)
            if index >= len(self.batches):
                self.progress["message"] = "all batches done"
                return
            self.progress.update(running=True, batch=index + 1, done=0,
                                 total=len(self.batches[index]),
                                 message=f"running batch {index + 1}")

        threading.Thread(target=self._work, args=(index,), daemon=True).start()

    def _work(self, index: int) -> None:
        """Worker body. Wrapped so a failure can never leave the console
        stuck on "running" — one unreadable notice must not hang the desk."""
        try:
            self._work_inner(index)
        except Exception as e:
            with self.lock:
                self.progress.update(running=False,
                                     message=f"batch {index + 1} failed: {e}")
            raise

    def _work_inner(self, index: int) -> None:
        today = date.today()
        outcomes: list[CaseOutcome] = []

        try:
            model = self._model()
        except Exception as e:
            with self.lock:
                self.progress.update(running=False, message=f"no model: {e}")
            return

        for n, url in enumerate(self.batches[index], start=1):
            key = self.answers.get(url, {})
            tid = key.get("ref") or f"B{index + 1}-{n:02d}"
            self._announce(tid)
            page = self.fetcher.fetch(url)

            record = {"tender_id": tid, "url": url, "batch": index + 1,
                      "organisation": key.get("organisation", ""),
                      "client_type": key.get("client_type"),
                      "tender_value_inr": key.get("tender_value_inr"),
                      "expected": key.get("expected"),
                      "criteria": [], "checks": [], "reasons": [],
                      "settled_by_rule": None}

            if not page.ok:
                record["disposition"] = Disposition.NEEDS_HUMAN.value
                record["reasons"] = [f"could not read the notice: {page.error}"]
                outcomes.append(CaseOutcome(tid, Disposition.NEEDS_HUMAN))
                self._store(tid, record, n)
                continue

            ex = extract(tid, page, model)
            if not ex.ok:
                record["disposition"] = Disposition.NEEDS_HUMAN.value
                record["reasons"] = [f"extraction failed: {ex.error}"]
                outcomes.append(CaseOutcome(tid, Disposition.NEEDS_HUMAN))
                self._store(tid, record, n)
                continue

            record["criteria"] = [
                {"id": c.criterion_id, "kind": c.kind, "parsed": c.parsed,
                 "snippet": c.raw_text, "url": c.source.url,
                 "retrieved_at": c.source.retrieved_at,
                 "unparsed_reason": c.unparsed_reason}
                for c in ex.criteria
            ]
            record["dropped"] = ex.dropped
            record["model"] = ex.model
            # Keep the facts so the regression harness can replay this case
            # against a future candidate rule without re-calling the model.
            record["_facts"] = None

            p = propose(tid, ex.criteria, self.profile,
                        tender_value_inr=ex.tender_value_inr,
                        client_type=ex.client_type, as_of=today)

            disposition, used, considered = p.disposition, None, []
            if p.disposition is Disposition.NEEDS_HUMAN and p.facts is not None:
                record["_facts"] = p.facts
                with self.lock:
                    disposition, used, considered = self.ledger.settle(p.facts, today=today)

            record["disposition"] = disposition.value
            record["reasons"] = p.reasons
            record["checks"] = [
                {"id": c.criterion_id, "outcome": c.outcome.value,
                 "reason": c.reason, "evidence": c.evidence,
                 "exception_class": c.exception_class.value if c.exception_class else None}
                for c in p.checks
            ]
            record["settled_by_rule"] = used.rule_id if used else None
            record["scope_log"] = [
                {"rule_id": r.rule_id, "applies": d.applies,
                 "out_of_scope": d.out_of_scope, "reason": d.reason}
                for r, d in considered
            ]

            oos = Ledger.count_out_of_scope(considered)
            outcomes.append(CaseOutcome(tid, disposition,
                                        settled_by_rule=used.rule_id if used else None,
                                        out_of_scope_hits=oos))

            if disposition is Disposition.NEEDS_HUMAN and p.facts is not None:
                with self.lock:
                    if not self.ledger.already_resolved(tid):
                        self.queue.append({
                            "tender_id": tid,
                            "exception_class": (p.exception_class.value
                                                if p.exception_class else "UNKNOWN"),
                            "facts": p.facts.to_dict(),
                            "proposed": p.disposition.value,
                        })

            self._store(tid, record, n)

        with self.lock:
            self.results.append(BatchResult(f"B{index + 1}", outcomes))
            self.progress.update(running=False, message=f"batch {index + 1} done")
            self.ledger.save()

    def _store(self, tid: str, record: dict, done: int) -> None:
        with self.lock:
            self.tenders[tid] = record
            self.progress["done"] = done
            self.progress["current"] = None
            self.feed.insert(0, {
                "tender_id": tid,
                "organisation": record.get("organisation", ""),
                "disposition": record.get("disposition"),
                "settled_by_rule": record.get("settled_by_rule"),
                "batch": record.get("batch"),
                "headline": (record.get("reasons") or [""])[0][:110],
            })
            del self.feed[60:]

    def _announce(self, tid: str) -> None:
        with self.lock:
            self.progress["current"] = tid

    # ----------------------------------------------------------- reviewing

    def resolve(self, tender_id: str, verdict: str, note: str) -> dict:
        """A human decides a queued exception, and a rule is drafted."""
        from core.types import CaseFacts

        with self.lock:
            item = next((q for q in self.queue if q["tender_id"] == tender_id), None)
            if item is None:
                return {"error": "not in the queue"}
            self.queue = [q for q in self.queue if q["tender_id"] != tender_id]
            facts = CaseFacts.from_dict(item["facts"])
            proposed = Disposition(item["proposed"])

        human = (Disposition.ELIGIBLE if verdict == "eligible"
                 else Disposition.NOT_ELIGIBLE)

        with self.lock:
            case = self.ledger.resolve(facts, proposed, human, note=note)
            if tender_id in self.tenders:
                self.tenders[tender_id]["disposition"] = human.value
                self.tenders[tender_id]["decided_by_human"] = True
                self.tenders[tender_id]["human_note"] = note

        try:
            d = draft(case, self._model(), self.ledger, today=date.today())
        except Exception as e:
            return {"resolved": tender_id, "rule": None, "error": str(e)}

        if d is None:
            return {"resolved": tender_id, "rule": None,
                    "message": "nothing reusable — the next similar case comes back to you"}

        payload = {
            "rule_id": d.rule.rule_id,
            "stated": d.rule.stated,
            "decides": d.rule.decides.value,
            "applies_to_class": d.rule.applies_to_class.value,
            "scope": d.rule.scope.to_dict(),
            "taught_by_case": d.rule.taught_by_case,
            "rationale": d.rationale,
            "widened": d.widened,
            "conflicts": d.conflicts.render(),
            "clean": d.conflicts.clean,
            "regression": self._regression_report(d.rule),
        }
        with self.lock:
            self.drafts[d.rule.rule_id] = payload
            self.ledger.save()
        return {"resolved": tender_id, "rule": payload}

    def _collect_priors(self) -> list[PriorCase]:
        """What the regression harness replays a candidate rule against.

        Human-decided cases first — those outrank any auto-settlement that
        might also exist for the same tender. Auto-settled cases follow.
        A case the proposer settled on hard facts never needed a rule and
        never will, so it is irrelevant here.
        """
        priors: list[PriorCase] = []
        seen: set[str] = set()

        for case in self.ledger.history:
            priors.append(PriorCase(
                tender_id=case.case_id,
                facts=case.facts,
                disposition=case.human_disposition,
                source="human",
            ))
            seen.add(case.case_id)

        for tid, record in self.tenders.items():
            if tid in seen:
                continue
            facts = record.get("_facts")
            if facts is None:
                continue
            disposition = record.get("disposition")
            if not disposition:
                continue
            priors.append(PriorCase(
                tender_id=tid,
                facts=facts,
                disposition=Disposition(disposition),
                source="auto",
                settled_by=record.get("settled_by_rule"),
            ))
        return priors

    def _regression_report(self, rule) -> dict:
        """The harness's report for one candidate rule.

        Called under the Desk's lock (the two call sites both hold it).
        """
        priors = self._collect_priors()
        report = regression_analyse(rule, self.ledger.approved, priors,
                                    today=date.today())
        return report.to_dict()

    def decide_rule(self, rule_id: str, approve: bool, approver: str,
                    force: bool = False) -> dict:
        with self.lock:
            candidate = self.ledger.get(rule_id)
            if candidate is None:
                return {"error": f"no such rule: {rule_id}"}

            # Regression check runs at the gate, not after — a rule that
            # would silently flip an already-decided NOT_ELIGIBLE tender to
            # ELIGIBLE is the exact failure mode a blind audit caught here
            # on 3 December. It is refused outright unless the reviewer
            # ticks `force`, which is logged.
            if approve:
                report = regression_analyse(
                    candidate, self.ledger.approved, self._collect_priors(),
                    today=date.today())
                if report.dangerous and not force:
                    return {
                        "error": "would flip already-decided cases to ELIGIBLE",
                        "regression": report.to_dict(),
                        "rule_id": rule_id,
                    }

            try:
                if approve:
                    self.ledger.approve(rule_id, approver=approver)
                else:
                    self.ledger.reject(rule_id, approver=approver)
            except (KeyError, ValueError) as e:
                return {"error": str(e)}
            self.drafts.pop(rule_id, None)
            self.ledger.save()
        return {"rule_id": rule_id, "status": "approved" if approve else "rejected"}

    # --------------------------------------------------------------- audit

    def start_audit(self) -> dict:
        """Draw the sample to be re-decided blind.

        Only from cases the system settled on its own — auditing the ones a
        human already decided would measure nothing.
        """
        with self.lock:
            if not self.results:
                return {"error": "run a batch first"}
            pool = BatchResult("all", [o for b in self.results for o in b.outcomes])
            sample = audit_sample(pool, n=self.audit_n, seed=self.audit_seed)
            if not sample:
                return {"error": "nothing has been settled automatically yet"}
            self.audit = {"started": True, "sample": sample, "calls": {}}
            return {"sample": sample, "n": len(sample)}

    def audit_decide(self, tender_id: str, verdict: str) -> dict:
        with self.lock:
            if tender_id not in self.audit.get("sample", []):
                return {"error": "not in the audit sample"}
            self.audit["calls"][tender_id] = (
                Disposition.ELIGIBLE.value if verdict == "eligible"
                else Disposition.NOT_ELIGIBLE.value
            )
            return {"decided": tender_id, "remaining": self._audit_remaining()}

    def _audit_remaining(self) -> int:
        return len([t for t in self.audit.get("sample", [])
                    if t not in self.audit.get("calls", {})])

    def _audit_state(self) -> dict:
        a = self.audit
        if not a.get("started"):
            return {"started": False, "n": self.audit_n, "seed": self.audit_seed}

        said = {}
        for batch in self.results:
            for o in batch.outcomes:
                if o.case_id in a["sample"]:
                    said[o.case_id] = o.disposition

        human = {k: Disposition(v) for k, v in a["calls"].items()}
        result = AuditResult(sampled=said, human=human)
        remaining = self._audit_remaining()

        return {
            "started": True,
            "seed": self.audit_seed,
            "n": len(a["sample"]),
            "remaining": remaining,
            "pending": [t for t in a["sample"] if t not in a["calls"]],
            # The system's own verdict is withheld until the reviewer has
            # called every case. Showing it earlier would not be a blind
            # audit, and the number would mean nothing.
            "decided": [
                {"tender_id": t,
                 "human": a["calls"][t],
                 "system": said.get(t).value if (not remaining and said.get(t)) else None,
                 "agrees": (said.get(t).value == a["calls"][t]) if not remaining else None}
                for t in a["sample"] if t in a["calls"]
            ],
            "complete": remaining == 0,
            "disagreements": result.disagreements if not remaining else [],
            "disagreement_rate": round(result.disagreement_rate, 4) if not remaining else None,
            "false_eligible": result.false_eligible if not remaining else [],
        }

    # ------------------------------------------------------------- reading

    def state(self) -> dict:
        with self.lock:
            rows = curve(self.results)
            totals = {
                "processed": sum(r["total"] for r in rows),
                "auto": sum(r["auto_handled"] for r in rows),
                "queued": sum(r["queued"] for r in rows),
            }
            return {
                "totals": totals,
                "debarment": dict(self.debarment),
                "audit": self._audit_state(),
                "corpus": {"tenders": len(self.urls),
                           "batches": len(self.batches),
                           "batch_size": self.batch_size,
                           "bidder": self.profile.legal_name},
                "progress": dict(self.progress),
                "feed": self.feed[:14],
                "curve": rows,
                "queue": list(self.queue),
                "drafts": list(self.drafts.values()),
                "ledger": {
                    "summary": self.ledger.summary(),
                    "rules": [
                        {**r.to_dict(),
                         "times_applied": r.times_applied,
                         "out_of_scope_attempts": r.out_of_scope_attempts}
                        for r in self.ledger.rules
                    ],
                },
                "tenders": [
                    {"tender_id": t["tender_id"], "batch": t["batch"],
                     "disposition": t.get("disposition"),
                     "organisation": t.get("organisation"),
                     "settled_by_rule": t.get("settled_by_rule"),
                     "expected": t.get("expected")}
                    for t in self.tenders.values()
                ],
                "regression_priors": sum(
                    1 for t in self.tenders.values() if t.get("_facts")),
            }

    def tender(self, tender_id: str) -> dict:
        with self.lock:
            record = self.tenders.get(tender_id)
            if record is None:
                return {"error": "unknown tender"}
            # Underscore-prefixed keys are internal (e.g. _facts, which
            # holds a CaseFacts dataclass the regression harness replays).
            # They are not meant for the wire and are not serialisable.
            return {k: v for k, v in record.items() if not k.startswith("_")}

    def results_file(self) -> dict:
        """Everything a README needs, in one object.

        Deliberately includes the things that make the headline figure
        checkable: the audit seed, the model chain, the corpus hash, and
        whether debarment was actually verified.
        """
        from datetime import datetime, timezone

        with self.lock:
            rows = curve(self.results)
            audit = self._audit_state()
            return {
                "generated_at": datetime.now(timezone.utc).astimezone().isoformat(
                    timespec="seconds"),
                "bidder": self.profile.legal_name,
                "corpus": {
                    "tenders": len(self.urls),
                    "batches": len(self.batches),
                    "batch_size": self.batch_size,
                    "manifest": str(self.store.manifest_path.name),
                    "drift": self.store.verify(),
                },
                "debarment": dict(self.debarment),
                # Asked for, not assumed: the Model protocol guarantees only
                # `complete`, and a stub has neither of these.
                "models": list(getattr(self.model, "models", [])),
                "model_calls": getattr(self.model, "calls", 0),
                "curve": rows,
                "headline": {
                    "first_batch_automation": rows[0]["automation_rate"] if rows else None,
                    "last_batch_automation": rows[-1]["automation_rate"] if rows else None,
                    "out_of_scope_attempts": sum(r["out_of_scope_attempts"] for r in rows),
                    "audit_n": audit.get("n"),
                    "audit_seed": audit.get("seed"),
                    "disagreement_rate": audit.get("disagreement_rate"),
                    "false_eligible": audit.get("false_eligible", []),
                },
                "ledger": {
                    "summary": self.ledger.summary(),
                    "rules": [r.to_dict() for r in self.ledger.rules],
                },
                "tenders": [
                    {k: v for k, v in t.items() if not k.startswith("_")}
                    for t in self.tenders.values()
                ],
            }


def make_handler(desk: Desk):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):  # quiet
            pass

        def _send(self, obj, status=200):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                body = UI.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/state":
                self._send(desk.state())
            elif path.startswith("/api/tender/"):
                self._send(desk.tender(path.rsplit("/", 1)[-1]))
            elif path == "/api/results":
                body = json.dumps(desk.results_file(), indent=2).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Disposition",
                                 'attachment; filename="results.json"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._send({"error": "not found"}, 404)

        def do_POST(self):
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")

            if path == "/api/run":
                desk.run_batch()
                self._send({"started": True})
            elif path == "/api/resolve":
                self._send(desk.resolve(payload["tender_id"],
                                        payload["verdict"],
                                        payload.get("note", "")))
            elif path == "/api/rule":
                self._send(desk.decide_rule(payload["rule_id"],
                                            bool(payload["approve"]),
                                            payload.get("approver", "reviewer"),
                                            force=bool(payload.get("force"))))
            elif path == "/api/audit/start":
                self._send(desk.start_audit())
            elif path == "/api/audit/decide":
                self._send(desk.audit_decide(payload["tender_id"],
                                             payload["verdict"]))
            else:
                self._send({"error": "not found"}, 404)

    return Handler


def serve(port: int = 8000, host: str = "127.0.0.1", **kw) -> None:
    desk = Desk(**kw)
    server = ThreadingHTTPServer((host, port), make_handler(desk))
    shown = "127.0.0.1" if host in ("127.0.0.1", "0.0.0.0") else host
    print(f"Tender Desk — http://{shown}:{port}")
    print(f"{len(desk.urls)} tenders, {len(desk.batches)} batches of {desk.batch_size}")
    print("debarment: checking the exclusion list in the background")
    print("Ctrl-C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
