"""What a person must be able to see: sources, approvals, warnings and the readable log."""

import asyncio

import pytest
from mcp import Client

from adapters.fake_model import ScriptedModel
from core import quotes, readable, report, risk
from core.contracts import Kind
from core.ledger import LedgerError
from entry import cli
from entry.mcp_server import build_server
from tests.people import ENGINEER, MANAGER, PASSPHRASE
from tests.scenario import EMAIL, JOB, ORDER
from tests.test_planner import ORDER_GOAL, SWITCHGEAR, approve_all


@pytest.fixture
def ordered_job(app):
    with app.store.transaction() as db:
        db.execute("UPDATE jobs SET status='cancelled' WHERE job_id='job-1'")
    app.store.create_job("job-v", ORDER_GOAL)
    model = ScriptedModel(SWITCHGEAR)
    app.advance(model=model)
    return model


def attention(app, job="job-v"):
    return " ".join(report.build(app.ledger, job)["result"]["attention"])


def slip(app, model):
    app.projects.update("purchase_order", "PO-1",
                        {"item": "SWGR-480V", "delivery_date": "2027-03-11"})
    app.advance(model=model)


def test_log_records_exactly_which_version_was_approved(app, ordered_job):
    approve_all(app, MANAGER)
    app.advance(model=ordered_job)
    log = app.store.audit_log("job-v")
    approved = next(e for e in log if e["what"] == "action_approved")
    started = next(e for e in log if e["what"] == "action_started")
    assert approved["detail"]["hash"] == started["detail"]["hash"]
    assert approved["detail"]["by"] == MANAGER
    assert log.index(approved) < log.index(started)


def test_delay_cost_cites_arrival_activities_and_rate(app, ordered_job):
    approve_all(app, MANAGER)
    app.advance(model=ordered_job)
    slip(app, ordered_job)
    cited: dict = {}
    for s in report.build(app.ledger, "job-v")["sources"]:
        assert s["source"]["source_version"] != "missing"
        cited.setdefault(s["claim"], set()).add(
            f"{s['source']['source_id']}/{s['source']['locator']}")
    cost = next(v for k, v in cited.items() if "delay cost" in k)
    assert cost == {"activity/A250", "activity/A230", "activity/A210",
                    "purchase_order/PO-1", "contract/C-1"}
    testing = next(v for k, v in cited.items() if k.startswith("A230 moves"))
    assert "purchase_order/PO-1" in testing


@pytest.mark.parametrize("operation,level", [
    ("list_records", "LOW"), ("draft_email", "LOW"), ("send_email", "HIGH"),
    ("update_log", "HIGH"), ("place_order", "CRITICAL"), ("cancel_order", "CRITICAL"),
    ("delete_record", "CRITICAL"), ("something_new", "HIGH"),
])
def test_fixed_risk_levels(operation, level):
    assert risk.level(operation) == level


def test_risk_is_logged_shown_and_unregistered_tools_do_not_run(app, ordered_job):
    entry = next(e for e in app.store.audit_log("job-v") if e["what"] == "action_proposed")
    assert entry["detail"]["risk"] == "CRITICAL"
    assert report.pending(app.ledger, "job-v")[0]["risk"] == "CRITICAL"
    del app.ledger.tools[Kind.SEND_EMAIL]
    with pytest.raises(LedgerError, match="No tool"):
        app.ledger.propose("job-v", Kind.SEND_EMAIL, EMAIL)


def test_refused_approval_is_logged_and_reported(app):
    app.store.create_job("job-b", "x", {"budget": {"amount": "1.00", "currency": "USD"}})
    action = app.ledger.propose("job-b", Kind.PLACE_ORDER, ORDER)
    with pytest.raises(LedgerError):
        app.decisions.approve(MANAGER, PASSPHRASE, action["key"], action["content_hash"])
    assert "approval_refused" in [e["what"] for e in app.store.audit_log("job-b")]
    assert "budget" in attention(app, "job-b")


def test_leave_while_waiting_is_flagged_as_schedule_risk(app, ordered_job):
    app.store.add_event("simulator", "l", "job-v", "leave_start",
                        {"person": MANAGER, "occurred_on": "2026-12-01"})
    app.advance(model=ordered_job)
    assert "on leave" in attention(app) and "Schedule risk" in attention(app)
    assert app.orders.all() == []


def test_silence_is_escalated_once_and_never_approves(app, ordered_job):
    app.advance(1, ordered_job)
    assert "unanswered" not in attention(app)
    app.advance(4, ordered_job)
    app.advance(model=ordered_job)
    assert "unanswered for 5 days" in attention(app)
    names = [e["what"] for e in app.store.audit_log("job-v")]
    assert names.count("approval_unanswered") == 1
    assert app.ledger.with_status("approved", "verified") == [] and app.orders.all() == []


@pytest.mark.parametrize("old_day,still_on_leave", [
    ("2026-11-28", False),  # older leave news arriving late is ignored
    ("2026-12-01", False),
])
def test_older_leave_news_does_not_overwrite_newer(app, old_day, still_on_leave):
    def send(source, kind, day):
        app.store.add_event("simulator", source, JOB, kind,
                            {"person": MANAGER, "occurred_on": day})
        app.advance()

    send("back", "leave_end", "2026-12-02")
    send("late", "leave_start", old_day)
    assert app.policy.on_leave(MANAGER) is still_on_leave
    assert "stale_event_ignored" in [e["what"] for e in app.store.audit_log()]


def test_quote_arriving_while_an_order_is_sent_is_named_as_a_conflict(app, ordered_job):
    approve_all(app, MANAGER)
    real = app.orders.perform

    def send_then_quote(key, payload):
        receipt = real(key, payload)
        app.store.add_event("simulator", "late", "job-v", "vendor_quote",
                            {"text": "price changed", "item": "SWGR-480V"})
        return receipt

    app.orders.perform = send_then_quote
    app.advance(model=ordered_job)
    app.advance(model=ordered_job)
    app.advance(model=ordered_job)
    assert "Execution conflict" in attention(app) and len(app.orders.all()) == 1
    row = quotes.rows(app.store, "received")[0]
    app.decisions.dismiss_quote(MANAGER, PASSPHRASE, row["ref"], row["content_hash"], "r")
    assert "Execution conflict" not in attention(app)


def test_report_never_says_updated_when_the_check_failed(app, ordered_job):
    approve_all(app, MANAGER)
    app.orders.report_success_without_saving = True
    app.advance(model=ordered_job)
    body = report.build(app.ledger, "job-v")
    assert body["result"]["status"] != "done" and body["needs_human"]
    assert not any("verified" in s["claim"] for s in body["sources"])
    assert "verification_failed" in body["result"]["markdown"]


def test_readable_log_answers_the_five_questions(app, ordered_job, tmp_path):
    approve_all(app, MANAGER)
    app.advance(model=ordered_job)
    slip(app, ordered_job)
    out = tmp_path / "log.md"
    assert cli.main(["--data", str(tmp_path), "log", "job-v", "--readable", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert f"approved by {MANAGER}" in text and "400000.00 USD" in text
    assert "Project records changed: purchase_order/PO-1" in text
    assert "2 days late" in text and "## What is pending or needs a person" in text
    assert "{" not in text  # no raw data


def test_reject_resolve_and_reopen_succeed_for_the_right_person(app):
    first = app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL)
    app.decisions.reject(ENGINEER, PASSPHRASE, first["key"], first["content_hash"])
    second = app.ledger.propose(JOB, Kind.SEND_EMAIL, {**EMAIL, "round": 2})
    app.decisions.approve(ENGINEER, PASSPHRASE, second["key"], second["content_hash"])
    app.mail.fail_before_write, app.mail.lookup_down = 1, True
    app.advance()
    app.decisions.resolve_unknown(MANAGER, PASSPHRASE, second["key"], False, "checked")
    third = app.ledger.get(second["key"])
    app.mail.lookup_down, app.mail.refuse = False, True
    app.decisions.approve(ENGINEER, PASSPHRASE, third["key"], third["content_hash"])
    app.advance()
    app.decisions.reopen_failed(MANAGER, PASSPHRASE, third["key"])
    assert app.ledger.get(first["key"])["status"] == "rejected"
    assert app.ledger.get(third["key"])["status"] == "proposed"


def test_extra_nested_field_is_refused_by_the_real_server(app, tmp_path):
    async def go():
        async with Client(build_server(str(tmp_path))) as client:
            reply = await client.call_tool("create_job", {
                "goal": "Order the switchgear",
                "budget": {"amount": "1", "currency": "USD", "approved": True}})
            return reply.model_dump(by_alias=True)["structuredContent"]["error"]

    assert asyncio.run(go()) == "INVALID_REQUEST"


def test_missing_document_is_flagged_and_blocks_completion(app, ordered_job):
    approve_all(app, MANAGER)
    app.advance(model=ordered_job)
    assert app.store.job_status("job-v") == "done"
    app.store.add_event("mcp", "m1", "job-v", "missing_document",
                        {"document": "Method statement", "needed_by_activity": "A210",
                         "note": "n"})
    app.advance(model=ordered_job)
    assert "A210, A230, A250" in attention(app)
    assert app.store.job_status("job-v") != "done"
    app.store.add_event("mcp", "m2", "job-v", "document_received",
                        {"document": "Method statement"})
    app.advance(model=ordered_job)
    assert "Missing document" in attention(app)  # a caller's claim cannot clear it
    app.store.add_event("simulator", "m3", "job-v", "document_received",
                        {"document": "Method statement"})
    app.advance(model=ordered_job)
    assert "Missing document" not in attention(app)
    assert app.store.job_status("job-v") == "done"


def test_quote_decision_appears_in_the_jobs_own_log(app, ordered_job):
    app.store.add_event("simulator", "q", "job-v", "vendor_quote",
                        {"text": "new price", "item": "SWGR-480V"})
    app.advance(model=ordered_job)
    row = quotes.rows(app.store, "received")[0]
    app.decisions.dismiss_quote(MANAGER, PASSPHRASE, row["ref"], row["content_hash"], "r")
    assert "quote_dismissed" in [e["what"] for e in app.store.audit_log("job-v")]

