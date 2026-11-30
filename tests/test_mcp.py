"""The MCP server, over the SDK client (in memory) and over real stdio."""

import asyncio
import inspect
import sys
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

from adapters.fake_model import ScriptedModel
from entry import cli
from entry.mcp_server import REQUESTS, build_server
from tests.people import MANAGER, PASSPHRASE
from tests.test_planner import ORDER_GOAL, SWITCHGEAR

ROOT = Path(__file__).resolve().parent.parent
TOOLS = {"create_job", "add_event", "advance_job", "get_job_status",
         "list_pending_approvals", "get_audit_log", "get_report"}
ENVELOPE = {"result", "sources", "confidence", "needs_human", "reason", "error", "meta"}


def body(reply) -> dict:
    data = reply.model_dump(by_alias=True)["structuredContent"]
    assert set(data) == ENVELOPE
    return data


def test_exactly_the_seven_tools_and_none_can_approve(tmp_path):
    async def go():
        async with Client(build_server(str(tmp_path))) as client:
            return {t.name for t in (await client.list_tools()).tools}

    assert asyncio.run(go()) == TOOLS == set(REQUESTS)


def test_request_models_match_tool_signatures(tmp_path):
    async def go():
        async with Client(build_server(str(tmp_path))) as client:
            return (await client.list_tools()).tools

    for tool in asyncio.run(go()):
        schema = tool.model_dump(by_alias=True)["inputSchema"]
        assert set(schema["properties"]) == set(REQUESTS[tool.name].model_fields), tool.name


def test_bad_input_is_refused_in_the_standard_format(app, tmp_path):
    cases = [
        ("create_job", {"goal": "Order it now", "approved": True}),
        ("advance_job", {"job_id": "job-1", "days": "3"}),
        ("advance_job", {"job_id": "job-1", "days": 3650}),
        ("create_job", {"goal": "Order it now",
                        "budget": {"amount": 1.5, "currency": "USD"}}),
        ("add_event", {"job_id": "job-1", "source_id": "x", "type": "leave_start",
                       "payload": {}}),
        ("approve_action", {"key": "x"}),
        ("get_report", {"job_id": "job-nope"}),
    ]

    async def go():
        async with Client(build_server(str(tmp_path))) as client:
            return [body(await client.call_tool(name, args)) for name, args in cases]

    errors = [b["error"] for b in asyncio.run(go())]
    assert errors == ["INVALID_REQUEST"] * 5 + ["UNKNOWN_OPERATION", "UNKNOWN_JOB"]
    assert app.store.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_whole_job_through_mcp_with_approval_in_the_terminal(app, tmp_path):
    with app.store.transaction() as db:
        db.execute("UPDATE jobs SET status='cancelled' WHERE job_id='job-1'")
    model = ScriptedModel(SWITCHGEAR)

    async def call(client, name, **args):
        data = body(await client.call_tool(name, args))
        assert data["error"] is None, data
        return data

    async def go():
        async with Client(build_server(str(tmp_path), lambda: model)) as client:
            made = await call(client, "create_job", goal=ORDER_GOAL, request_id="r-1")
            again = await call(client, "create_job", goal=ORDER_GOAL, request_id="r-1")
            job = made["result"]["job_id"]
            assert again["result"] == {"job_id": job, "created": False}
            first = await call(client, "advance_job", job_id=job)
            assert first["needs_human"] and first["result"]["status"] == "needs_approval"
            waiting = await call(client, "list_pending_approvals", job_id=job)
            pending = waiting["result"]["pending"]
            assert pending[0]["asked_by"] == "Order the switchgear"
            # The calling agent has no way to approve; a person uses the terminal.
            code = cli.main(["--data", str(tmp_path), "approve", pending[0]["key"], MANAGER],
                            ask=lambda _: PASSPHRASE)
            assert code == 0
            await call(client, "advance_job", job_id=job)
            final = await call(client, "get_report", job_id=job)
            log = await call(client, "get_audit_log", job_id=job)
            return final, log

    final, log = asyncio.run(go())
    assert final["result"]["status"] == "done" and not final["needs_human"], final["reason"]
    assert final["confidence"] == 1.0 and final["sources"]
    assert all(set(s["source"]) == {"source_id", "locator", "source_version", "quote"}
               for s in final["sources"])
    assert "action_verified" in [e["what"] for e in log["result"]["entries"]]
    assert len(app.orders.all()) == 1


def test_works_over_real_stdio(app, tmp_path):
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "entry.mcp_server", "--data", str(tmp_path)],
        cwd=str(ROOT))

    async def go():
        async with Client(stdio_client(params)) as client:
            good = body(await client.call_tool("get_job_status", {"job_id": "job-1"}))
            bad = body(await client.call_tool("get_job_status",
                                              {"job_id": "job-1", "approved": True}))
            return good, bad

    good, bad = asyncio.run(go())
    assert good["error"] is None and good["result"]["job_id"] == "job-1"
    assert bad["error"] == "INVALID_REQUEST"


def test_core_and_mcp_have_no_approval_path():
    source = (ROOT / "entry" / "mcp_server.py").read_text(encoding="utf-8")
    assert "decisions" not in source and ".approve(" not in source
