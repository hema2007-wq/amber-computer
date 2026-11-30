"""MCP server (FR-64, FR-75). Run: python -m entry.mcp_server [--data FOLDER]

There is deliberately no tool to approve, reject, accept a quote or resolve anything.

A middleware checks the raw arguments strictly before the SDK sees them, because
the SDK's own checks ignore extra arguments and convert some types. The SDK marks
its middleware API as provisional, so the mcp version is pinned.
"""

import argparse
import json
import time
import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, ValidationError

from mcp.server import MCPServer

from app.wiring import ROOT, App
from core import readable, report
from core.contracts import Money, Strict
from core.ledger import LedgerError, RunnerBusy

Id = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._:-]+$")]
Goal = Annotated[str, Field(min_length=5, max_length=600)]
EventType = Literal["vendor_reply", "vendor_quote", "record_changed", "missing_document"]


class CreateJob(Strict):
    goal: Goal
    budget: Money | None = None
    order_by: str | None = None
    request_id: Id | None = None


class AddEvent(Strict):
    job_id: Id
    source_id: Id
    type: EventType
    payload: dict[str, Any]


class AdvanceJob(Strict):
    job_id: Id
    days: Annotated[int, Field(ge=0, le=30)] = 0


class JobOnly(Strict):
    job_id: Id


REQUESTS: dict[str, type[BaseModel]] = {
    "create_job": CreateJob, "add_event": AddEvent, "advance_job": AdvanceJob,
    "get_job_status": JobOnly, "list_pending_approvals": JobOnly,
    "get_audit_log": JobOnly, "get_report": JobOnly,
}


class Envelope(Strict):
    result: dict[str, Any]
    sources: list[dict[str, Any]]
    confidence: Annotated[float, Field(ge=0, le=1)]
    needs_human: bool
    reason: str | None
    error: str | None
    meta: dict[str, Any]


class Refused(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _failure(code: str, message: str) -> dict:
    body = Envelope(result={}, sources=[], confidence=0.0, needs_human=True,
                    reason=message, error=code, meta={}).model_dump(mode="json")
    return {"content": [{"type": "text", "text": json.dumps(body)}],
            "structuredContent": body, "isError": True, "resultType": "complete"}


async def strict_gate(ctx, call_next):
    if ctx.method != "tools/call":
        return await call_next(ctx)
    params = ctx.params or {}
    request = REQUESTS.get(params.get("name"))
    if request is None:
        return _failure("UNKNOWN_OPERATION", "No such tool")
    try:
        request.model_validate_json(json.dumps(params.get("arguments") or {}), strict=True)
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, e["loc"])) + ": " + e["type"]
                           for e in exc.errors()[:8])
        return _failure("INVALID_REQUEST", fields)
    result = await call_next(ctx)
    data = result if isinstance(result, dict) else result.model_dump(by_alias=True, mode="json")
    if data.get("isError"):
        return _failure("INTERNAL_ERROR", "The operation failed")
    return result


def build_server(data_dir: str, model_factory=None) -> MCPServer:
    """model_factory is for in-process test wiring."""
    server = MCPServer("amber-computer", middleware=[strict_gate])

    def reply(job_id: str | None, work) -> Envelope:
        started = time.monotonic()
        app = App(data_dir)  # one per call, so each call owns its database connection
        try:
            if app.store.setting("sim_date") is None:
                raise Refused("NOT_READY", "Run 'python -m entry.cli init' first")
            if job_id is not None and app.store.job_status(job_id) is None:
                raise Refused("UNKNOWN_JOB", "No such job")
            seen = app.store.db.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
            body = work(app)
            calls = [e["detail"] for e in app.store.audit_log()[seen:]
                     if e["what"] == "model_call"]
            body["meta"] = {
                "job_id": job_id or body["result"].get("job_id"),
                "sim_date": app.store.setting("sim_date"),
                "models": sorted({c["model"] for c in calls}),
                "model_calls": len(calls),
                "tokens": sum(c["input_tokens"] + c["output_tokens"] for c in calls),
                "latency_ms": int((time.monotonic() - started) * 1000),
                "estimated_cost_usd": 0,
                "cost_note": "free tier; no charge expected",
            }
            return Envelope(error=None, **body)
        except Refused as exc:
            return _error(exc.code, str(exc))
        except RunnerBusy as exc:
            return _error("BUSY", str(exc))
        except LedgerError as exc:
            return _error("REFUSED", str(exc))
        finally:
            app.close()

    def _error(code: str, message: str) -> Envelope:
        return Envelope(result={}, sources=[], confidence=0.0, needs_human=True,
                        reason=message, error=code, meta={})

    def plain(result: dict) -> dict:
        """A read that makes no claim: confidence 1.0 by definition (FR-66)."""
        return {"result": result, "sources": [], "confidence": 1.0,
                "needs_human": False, "reason": None}

    @server.tool()
    def create_job(goal: str, budget: Money | None = None, order_by: str | None = None,
                   request_id: str | None = None) -> Envelope:
        """Create a job from a plain-English goal. Constraints are fixed afterwards."""
        def work(app):
            if request_id:
                known = app.store.record("request", request_id)
                if known:
                    return plain({"job_id": known["job_id"], "created": False})
            job_id = f"job-{uuid.uuid4().hex[:8]}"
            limits = {}
            if budget:
                limits["budget"] = budget.model_dump()
            if order_by:
                limits["order_by"] = order_by
            app.store.create_job(job_id, goal, limits)
            if request_id:
                with app.store.transaction():
                    app.store.put_record("request", request_id, {"job_id": job_id})
            return plain({"job_id": job_id, "created": True, "goal": goal,
                          "constraints": limits, "next": "advance_job"})
        return reply(None, work)

    @server.tool()
    def add_event(job_id: str, source_id: str, type: str,
                  payload: dict[str, Any]) -> Envelope:
        """Report something that happened. It is stored as a claim, not as fact."""
        def work(app):
            outcome = app.store.add_event("mcp", source_id, job_id, type, payload)
            return plain({"job_id": job_id, "outcome": outcome})
        return reply(job_id, work)

    @server.tool()
    def advance_job(job_id: str, days: int = 0) -> Envelope:
        """Process events, plan, and run actions a person has approved.

        The simulated clock is shared, so advancing days affects every job.
        """
        def work(app):
            model = model_factory() if model_factory else app.model()
            run = app.advance(days, model)
            body = report.build(app.ledger, job_id)
            body["result"]["run"] = run
            return body
        return reply(job_id, work)

    @server.tool()
    def get_job_status(job_id: str) -> Envelope:
        """Current status, done criteria and what is waiting."""
        def work(app):
            full = report.build(app.ledger, job_id)["result"]
            return plain({k: full[k] for k in (
                "job_id", "status", "done_criteria", "actions", "waiting_for_person")})
        return reply(job_id, work)

    @server.tool()
    def list_pending_approvals(job_id: str) -> Envelope:
        """Read-only. A named person decides in the terminal; no tool can approve."""
        def work(app):
            waiting = report.pending(app.ledger, job_id)
            body = plain({"job_id": job_id, "pending": waiting,
                          "how_to_decide": "python -m entry.cli approve <key> <name>"})
            if waiting:
                body.update(needs_human=True, reason="A named person must decide")
            return body
        return reply(job_id, work)

    @server.tool()
    def get_audit_log(job_id: str) -> Envelope:
        """The job's log entries in order."""
        return reply(job_id, lambda app: plain({
            "job_id": job_id,
            "entries": readable.with_text(app.ledger, app.store.audit_log(job_id))}))

    @server.tool()
    def get_report(job_id: str) -> Envelope:
        """Findings with sources, confidence and what needs a person."""
        return reply(job_id, lambda app: report.build(app.ledger, job_id))

    return server


if __name__ == "__main__":
    options = argparse.ArgumentParser()
    options.add_argument("--data", default=str(ROOT / "run"))
    build_server(options.parse_args().data).run("stdio")
