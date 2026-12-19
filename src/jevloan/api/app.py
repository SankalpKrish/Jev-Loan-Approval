"""Advisory HTTP API and human review pages (PLAN section 3.13)."""

from __future__ import annotations

import json
from uuid import UUID, uuid4
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from jevloan.config import RuntimeConfig, resolve_path
from jevloan.data.schema import LoanFile, load_book
from jevloan.pipeline.runner import build_pipeline
from jevloan.policy.config import load_policy
from jevloan.pii.gate import PIIGate, PIIBlocked
from jevloan.queue.store import ItemAlreadyDecided, ItemNotFound, InvalidDecision
from jevloan.api.application_input import ApplicationInput, build_application
from jevloan.api.application_store import ApplicationConflict, ApplicationStore
from jevloan.canonical import canonical_json, sha256_hex
from jevloan.state.base import foir_pct, dscr_ratio

DISCLAIMER = "Advisory only. A named human reviewer makes every decision; model output never approves or sanctions a loan."
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Literal["accept", "modify", "reject"]
    reason_code: str = Field(min_length=1, max_length=100)
    reviewer_id: str = Field(min_length=1, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)


def _safe_item(item) -> dict:
    return item.to_dict()


def _check_review_notes(notes: str | None, gate: PIIGate) -> None:
    """Reviewer notes are free text that will enter the audit log, so reject PII before storing them."""
    if not notes:
        return
    try:
        gate.check({"reviewer_notes": notes})
    except PIIBlocked as exc:
        raise HTTPException(status_code=422, detail="review notes cannot contain personal or account identifiers") from exc


def _decision_json(decision) -> dict:
    """A deliberately narrow, JSON-safe advisory representation."""
    modules = {}
    for name, result in decision.modules.items():
        modules[name] = {
            "outcome": result.outcome,
            "score": result.score,
            "band": result.band,
            "low_confidence": result.low_confidence,
            "reasons": [r.__dict__ for r in result.reasons],
        }
    return {
        "file_id": decision.file_id,
        "segment": decision.segment,
        "stage": decision.stage,
        "outcome": str(decision.outcome),
        "queue": decision.queue,
        "closeness": decision.closeness,
        "top_reason": None if decision.top_reason is None else decision.top_reason.__dict__,
        "modules": modules,
        "reason_codes": list(decision.reason_codes),
        "reasons": [r.__dict__ for r in decision.reasons],
        "deficiency_items": list(decision.deficiency_items),
        "composite": decision.composite,
        "band": decision.band,
        "answers": decision.derived,
        "advisory_only": True,
        "disclaimer": DISCLAIMER,
    }


def _probabilities(audit, file_id: str, stage: str, queue_item_id: int | None = None) -> list[dict]:
    """Read the model result that produced this queue item, including an empty failed result."""
    trail = audit.trail(file_id)
    cutoff = float("inf")
    if queue_item_id is not None:
        cutoff = None
        for row in trail:
            if row.get("event_type") != "QUEUED":
                continue
            detail = json.loads(row.get("detail_json") or "{}")
            if detail.get("queue_item_id") == queue_item_id:
                cutoff = row["seq"]
                break
        if cutoff is None:
            return []
    for row in reversed(trail):
        if row["seq"] >= cutoff or row.get("stage") != stage:
            continue
        if row.get("event_type") in {"MODEL_FAILURE", "PII_BLOCK"}:
            return []
        if row.get("event_type") != "MODEL_CALL":
            continue
        try:
            answers = json.loads(row.get("answers_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            return []
        rows = []
        for qid, answer in answers.items():
            if not isinstance(answer, dict):
                continue
            kind = answer.get("type")
            if kind == "noul":
                probability = answer.get("noul")
                confidence = answer.get("derived_confidence")
            elif kind == "choice":
                probability = answer.get("probabilities")
                confidence = answer.get("confidence")
            elif kind == "score":
                probability = answer.get("probabilities")
                confidence = answer.get("confidence")
            else:
                continue
            rows.append({"qid": qid, "type": kind, "probability": probability, "confidence": confidence})
        return rows
    return []


def create_app(runtime: RuntimeConfig, *, transport=None) -> FastAPI:
    """Create the API around the normal guarded pipeline. The gateway closes with the app lifespan."""
    pipeline = build_pipeline(runtime, transport=transport)
    submissions = ApplicationStore(resolve_path(runtime.db_path))
    policy = pipeline.policy or load_policy()
    human_note_gate = PIIGate()
    files: dict[str, LoanFile] | None = None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal files
        try:
            files = {item.file_id: item for item in load_book(runtime.book_path)}
        except FileNotFoundError:
            # Health and queue inspection remain useful before the book is provisioned.
            files = {}
        files.update({file.file_id: file for file in submissions.files()})
        try:
            yield
        finally:
            await pipeline.gateway.aclose()

    app = FastAPI(title="Auditr Loan Advisory API", version="1", lifespan=lifespan)
    app.state.runtime = runtime
    app.state.pipeline = pipeline
    app.mount("/static", StaticFiles(directory=str(Path(__file__).with_name("static"))), name="static")

    def view_context():
        all_items = pipeline.queue.list(status=None)
        return {
            "open_count": sum(item.status == "open" for item in all_items),
            "decided_count": sum(item.status == "decided" for item in all_items),
            "policy_version": pipeline.policy_engine.policy_version,
            "backend": runtime.backend,
            "disclaimer": DISCLAIMER,
        }

    @app.get("/", include_in_schema=False)
    async def home():
        return RedirectResponse("/review", status_code=307)

    @app.get("/applications", response_class=HTMLResponse)
    async def applications(request: Request, q: str = "", page: int = Query(1, ge=1)):
        nonlocal files
        if files is None:
            try:
                files = {item.file_id: item for item in load_book(runtime.book_path)}
            except FileNotFoundError:
                files = {}
        submitted = {file.file_id: file for file in submissions.files()}
        files.update(submitted)
        ordered = [*submitted.values(), *(file for file_id, file in files.items() if file_id not in submitted)]
        matches = [file for file in ordered if q.lower() in file.file_id.lower()]
        queue_items = pipeline.queue.list(status=None)
        latest = {}
        for item in sorted(queue_items, key=lambda item: item.id):
            latest[item.file_id] = item
        return TEMPLATES.TemplateResponse(request, "applications.html", {
            **view_context(), "active_page": "applications", "files": matches[(page-1)*24:page*24],
            "latest": latest, "q": q, "page": page, "total": len(matches),
            "submitted": submitted,
        })

    @app.get("/applications/new", response_class=HTMLResponse)
    async def new_application(request: Request):
        return TEMPLATES.TemplateResponse(request, "application_new.html", {
            **view_context(), "active_page": "applications",
        })

    @app.post("/api/v1/applications", status_code=201)
    async def create_application(body: ApplicationInput, response: Response,
                                 idempotency_key: UUID = Header(alias="Idempotency-Key")):
        inputs = canonical_json(body.model_dump())
        file = build_application(body, f"APP-{uuid4().hex[:12].upper()}")
        try:
            file, created = submissions.create(file, str(idempotency_key), sha256_hex(inputs), inputs)
        except ApplicationConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        nonlocal files
        if files is not None:
            files[file.file_id] = file
        if created:
            pipeline.audit.append(event_type="SYSTEM", file_id=file.file_id, segment=file.segment,
                                  detail_json={"action": "application_created", "input_hash": sha256_hex(inputs), "synthetic": True})
        else:
            response.status_code = 200
        response.headers["Location"] = f"/applications/{file.file_id}"
        return {"file_id": file.file_id, "url": f"/applications/{file.file_id}",
                "created": created, "advisory_only": True}

    @app.get("/applications/{file_id}", response_class=HTMLResponse)
    async def application_detail(request: Request, file_id: str):
        record = submissions.get(file_id)
        if record is None:
            raise HTTPException(status_code=404, detail="application not found")
        file = book_file(file_id)
        return TEMPLATES.TemplateResponse(request, "application_detail.html", {
            **view_context(), "active_page": "applications", "file": file, "record": record,
            "result": record["result"], "foir": foir_pct(file), "dscr": dscr_ratio(file),
        })

    def book_file(file_id: str) -> LoanFile:
        nonlocal files
        if files is None:
            try:
                files = {item.file_id: item for item in load_book(runtime.book_path)}
            except FileNotFoundError:
                files = {}
        if file_id not in files:
            files.update({file.file_id: file for file in submissions.files()})
        try:
            return files[file_id]
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="file not found") from exc

    @app.get("/api/v1/health")
    async def health():
        try:
            audit = pipeline.audit.verify()
            audit_ok = audit.ok
        except Exception:
            audit_ok = False
        return {
            "backend": runtime.backend,
            "model": runtime.model,
            "breaker_state": pipeline.gateway.breaker.state,
            "human_only": pipeline.gateway.human_only,
            "policy_version": pipeline.policy_engine.policy_version,
            "audit_ok": audit_ok,
        }

    @app.get("/api/v1/metrics")
    async def metrics():
        """What this workspace has actually processed: queue counts, decisions, and audit volume."""
        return {"queue": pipeline.queue.stats(), "audit": pipeline.audit.stats(), "files": len(files or {})}

    @app.post("/api/v1/files/{file_id}/score")
    async def score(file_id: str, stage: Literal["appraisal", "sanction_docs", "monitoring"] = Query("appraisal"),
                    retry: bool = Query(False)):
        file = book_file(file_id)
        record = submissions.get(file_id)
        if record is not None:
            if stage != "appraisal":
                raise HTTPException(status_code=409, detail="new applications have appraisal evidence only; sanction documents and repayment history are not available")
            saved = record["result"]
            if saved and (not retry or not saved["model"]["failure"]):
                return {**saved, "cached": True}
            if not submissions.claim(file_id, retry=retry):
                record = submissions.get(file_id)
                if record["result"] and record["status"] != "scoring":
                    return {**record["result"], "cached": True}
                raise HTTPException(status_code=409, detail="appraisal is in progress or requires an explicit retry; another model call was not started")
        if stage == "sanction_docs" and not pipeline.has_sanction_authorization(file_id):
            raise HTTPException(status_code=409, detail="named human sanction authorization is required before sanction document review")
        try:
            result = await pipeline.run_stage(file, stage)
        except PermissionError as exc:
            if record is not None:
                submissions.failed(file_id)
            raise HTTPException(status_code=409, detail="named human sanction authorization is required before sanction document review") from exc
        except (FileNotFoundError, ValueError) as exc:
            if record is not None:
                submissions.failed(file_id)
            raise HTTPException(status_code=422, detail="file could not be processed") from exc
        except Exception as exc:
            if record is not None:
                submissions.failed(file_id)
            # Internal errors are logged by the underlying layers; no exception details escape the API.
            raise HTTPException(status_code=503, detail="advisory processing is temporarily unavailable") from exc
        payload = _decision_json(result)
        if record is not None:
            trail = pipeline.audit.trail(file_id)
            call = next(row for row in reversed(trail) if row["event_type"] in {"MODEL_CALL", "MODEL_FAILURE", "PII_BLOCK"})
            failure = json.loads(call["detail_json"] or "{}").get("failure")
            if call["event_type"] == "PII_BLOCK":
                failure = "pii_blocked"
            review = next((item for item in reversed(sorted(pipeline.queue.list(status=None), key=lambda item: item.id))
                           if item.file_id == file_id and item.stage == stage), None)
            payload.update(model={"backend": runtime.backend, "version": call["model_version"],
                                  "input_tokens": call["input_tokens"], "latency_ms": call["latency_ms"], "failure": failure},
                           probabilities=_probabilities(pipeline.audit, file_id, stage),
                           review_url=f"/review/{review.id}" if review else None, cached=False)
            submissions.finish(file_id, payload)
        return payload

    @app.get("/api/v1/queue")
    async def queue_list(queue: str | None = None, status: Literal["open", "decided"] | None = "open"):
        try:
            items = pipeline.queue.list(queue=queue, status=status)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="invalid queue filter") from exc
        return {"items": [_safe_item(item) for item in items]}

    @app.get("/api/v1/queue/{item_id}")
    async def queue_item(item_id: int):
        try:
            return _safe_item(pipeline.queue.get(item_id))
        except ItemNotFound as exc:
            raise HTTPException(status_code=404, detail="queue item not found") from exc

    @app.post("/api/v1/queue/{item_id}/decision")
    async def queue_decision(item_id: int, body: DecisionBody):
        _check_review_notes(body.notes, human_note_gate)
        try:
            entry = pipeline.queue.decide(
                item_id,
                decision=body.decision,
                reason_code=body.reason_code,
                reviewer_id=body.reviewer_id,
                notes=body.notes,
            )
        except ItemNotFound as exc:
            raise HTTPException(status_code=404, detail="queue item not found") from exc
        except ItemAlreadyDecided as exc:
            raise HTTPException(status_code=409, detail="queue item already has a human decision") from exc
        except InvalidDecision as exc:
            raise HTTPException(status_code=422, detail="decision, reason code, and named reviewer are invalid") from exc
        return {"decision_recorded": True, "audit_seq": entry["seq"], "advisory_only": True, "disclaimer": DISCLAIMER}

    @app.get("/api/v1/files/{file_id}/trail")
    async def trail(file_id: str):
        rows = pipeline.audit.trail(file_id)
        if not rows:
            # Distinguish an unknown synthetic file from a known file with no calls yet.
            book_file(file_id)
        return {"file_id": file_id, "entries": rows}

    @app.get("/review", response_class=HTMLResponse)
    async def review_list(request: Request):
        items = pipeline.queue.list(status="open")
        return TEMPLATES.TemplateResponse(request, "review_list.html", {
            **view_context(), "items": items, "active_page": "queue", "history": False,
        })

    @app.get("/history", response_class=HTMLResponse)
    async def review_history(request: Request):
        return TEMPLATES.TemplateResponse(request, "review_list.html", {
            **view_context(), "items": pipeline.queue.list(status="decided"),
            "active_page": "history", "history": True,
        })

    @app.get("/system", response_class=HTMLResponse)
    async def system_status(request: Request):
        health_payload = await health()
        return TEMPLATES.TemplateResponse(request, "system.html", {
            **view_context(),
            "active_page": "system",
            "health": health_payload,
            "metrics": await metrics(),
        })

    @app.get("/review/{item_id}", response_class=HTMLResponse)
    async def review_detail(request: Request, item_id: int):
        try:
            item = pipeline.queue.get(item_id)
        except ItemNotFound as exc:
            raise HTTPException(status_code=404, detail="queue item not found") from exc
        probability_rows = _probabilities(pipeline.audit, item.file_id, item.stage, item.id)
        return TEMPLATES.TemplateResponse(request, "review_detail.html", {
            **view_context(),
            "active_page": "queue" if item.status == "open" else "history",
            "item": item,
            "trail": pipeline.audit.trail(item.file_id),
            "probabilities": probability_rows,
            "disclaimer": DISCLAIMER,
            "reason_codes": policy.reason_codes_for(item.queue),
            "top_doubt": item.top_reason,
            "reasons": item.reasons,
            "score_qids": {row["qid"] for row in probability_rows if row["type"] == "score"},
        })

    @app.post("/review/{item_id}/decision")
    async def review_post(item_id: int, request: Request):
        # Parse URL-encoded forms with the standard library; python-multipart is intentionally unnecessary.
        raw = (await request.body()).decode("utf-8", errors="replace")
        form = {key: values[-1] for key, values in parse_qs(raw, keep_blank_values=True).items()}
        try:
            body = DecisionBody.model_validate(form)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="decision form is incomplete or invalid") from exc
        _check_review_notes(body.notes, human_note_gate)
        try:
            pipeline.queue.decide(
                item_id, decision=body.decision, reason_code=body.reason_code,
                reviewer_id=body.reviewer_id, notes=body.notes,
            )
        except ItemNotFound as exc:
            raise HTTPException(status_code=404, detail="queue item not found") from exc
        except ItemAlreadyDecided as exc:
            raise HTTPException(status_code=409, detail="queue item already has a human decision") from exc
        except InvalidDecision as exc:
            raise HTTPException(status_code=422, detail="decision, reason code, and named reviewer are invalid") from exc
        return RedirectResponse("/review", status_code=303)

    return app
