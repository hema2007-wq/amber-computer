import ast
import sqlite3
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.wiring import App
from core.contracts import Kind, Money
from core.ledger import KeyConflict, LedgerError, RejectedBefore, RunnerBusy
from tests.people import principal
from tests.scenario import EMAIL, JOB, ORDER, ensure_job

ROOT = Path(__file__).resolve().parent.parent


def email(app, job=JOB, **changes):
    return app.ledger.propose(job, Kind.SEND_EMAIL, {**EMAIL, **changes})


def order(app, job=JOB, **changes):
    return app.ledger.propose(job, Kind.PLACE_ORDER, {**ORDER, **changes})


def approve(app, action):
    app.ledger.approve(action["key"], principal(app), action["content_hash"])


def status(app, action):
    return app.ledger.get(action["key"])["status"]


def approved_email(app, **changes):
    action = email(app, **changes)
    approve(app, action)
    return action


# ---- approval ------------------------------------------------------------

def test_nothing_is_sent_without_approval(app):
    action = email(app)
    app.ledger.run()
    assert status(app, action) == "proposed" and app.mail.all() == []


def test_cannot_approve_content_that_changed_after_it_was_shown(app):
    shown = email(app)
    email(app, body="Different wording")
    with pytest.raises(LedgerError, match="changed"):
        approve(app, shown)


def test_changed_price_voids_approval(app):
    action = order(app)
    approve(app, action)
    changed = order(app, price={"amount": "452000", "currency": "USD"})
    app.ledger.run()
    assert changed["status"] == "proposed" and changed["approved_by"] is None
    assert app.orders.all() == []


def test_equal_amounts_are_the_same_content(app):
    first = order(app, price={"amount": "400000", "currency": "USD"})
    assert order(app)["content_hash"] == first["content_hash"]


@pytest.mark.parametrize("bad", [400000.0, "400,000", "-1", "1.005"])
def test_money_rejects_inexact_or_malformed_amounts(bad):
    with pytest.raises(ValidationError):
        Money(amount=bad, currency="USD")


def test_extra_fields_such_as_approved_are_refused(app):
    with pytest.raises(ValidationError):
        order(app, approved=True)


def test_rewording_does_not_get_past_a_rejection(app):
    action = email(app)
    app.ledger.reject(action["key"], principal(app), action["content_hash"])
    with pytest.raises(RejectedBefore):
        email(app, body="Same request, new words")
    assert status(app, action) == "rejected"


def test_material_change_allows_one_new_proposal_then_locks(app):
    first = order(app)
    app.ledger.reject(first["key"], principal(app), first["content_hash"])
    second = order(app, price={"amount": "390000", "currency": "USD"})
    assert second["status"] == "proposed"
    app.ledger.reject(second["key"], principal(app), second["content_hash"])
    with pytest.raises(RejectedBefore):
        order(app, price={"amount": "380000", "currency": "USD"})


# ---- duplicates ------------------------------------------------------------

def test_reworded_message_after_sending_is_refused_not_resent(app):
    action = approved_email(app)
    app.ledger.run()
    with pytest.raises(KeyConflict):
        email(app, body="Could you tell us when it ships?")
    app.ledger.run()
    assert status(app, action) == "verified" and len(app.mail.all()) == 1


def test_next_round_is_a_new_action(app):
    assert email(app)["key"] != email(app, round=2)["key"]


def test_two_jobs_cannot_both_order_the_item(app):
    ensure_job(app, "job-2")
    first, second = order(app), order(app, job="job-2")
    approve(app, first)
    approve(app, second)
    app.ledger.run()
    app.ledger.run()
    assert len(app.orders.all()) == 1
    assert status(app, second) == "approved"


def test_order_already_in_the_order_system_blocks(app):
    app.orders.perform("typed-in-by-a-person", ORDER)
    action = order(app)
    approve(app, action)
    app.ledger.run()
    assert len(app.orders.all()) == 1 and status(app, action) == "approved"


def test_unreadable_order_system_blocks(app):
    action = order(app)
    approve(app, action)
    app.orders.read_down = True
    app.ledger.run()
    assert app.orders.all() == [] and status(app, action) == "approved"


# ---- events -----------------------------------------------------------

def test_nothing_starts_while_any_event_is_waiting_or_failed(app):
    action = approved_email(app)
    ensure_job(app, "job-2")
    app.store.add_event("simulator", "e1", "job-2", "price_change", {"item": "x"})
    app.ledger.run()
    assert app.mail.all() == []
    app.store.fail_event(1, "could not read it")
    app.ledger.run()
    assert app.mail.all() == []
    app.store.finish_event(1)
    app.ledger.run()
    assert status(app, action) == "verified" and len(app.mail.all()) == 1


def test_repeated_and_conflicting_events(app):
    args = ("mcp", "mail-7", JOB, "vendor_reply")
    assert app.store.add_event(*args, {"text": "late"}) == "accepted"
    assert app.store.add_event(*args, {"text": "late"}) == "duplicate"
    assert app.store.add_event(*args, {"text": "on time"}) == "conflicting_duplicate"
    # Another origin cannot occupy the same ID.
    assert app.store.add_event("simulator", "mail-7", JOB, "vendor_reply", {}) == "accepted"


def test_job_that_is_not_open_cannot_act(app):
    approved_email(app)
    with app.store.transaction() as db:
        db.execute("UPDATE jobs SET status='cancelled' WHERE job_id=?", (JOB,))
    app.ledger.run()
    assert app.mail.all() == []


def test_retired_action_never_runs(app):
    action = approved_email(app)
    app.ledger.supersede(action["key"], "replanned")
    app.ledger.run()
    assert app.mail.all() == []


def test_later_gate_checks_can_void_approval(app):
    action = approved_email(app)
    app.ledger.gate_checks = (lambda db, a: ("The quote expired", True),)
    app.ledger.run()
    assert status(app, action) == "proposed" and app.mail.all() == []


# ---- failures -----------------------------------------------------------

def test_timeout_before_write_asks_again_and_does_not_resend(app):
    action = approved_email(app)
    app.mail.fail_before_write = 1
    app.ledger.run()
    app.ledger.run()
    assert status(app, action) == "proposed" and app.mail.all() == []


def test_lost_response_is_found_not_resent(app):
    action = approved_email(app)
    app.mail.lose_response = 1
    app.ledger.run()
    app.ledger.run()
    assert status(app, action) == "verified" and len(app.mail.all()) == 1


def test_unknown_outcome_waits_then_resolves_by_lookup(app):
    action = approved_email(app)
    app.mail.lose_response = 1
    app.mail.lookup_down = True
    app.ledger.run()
    app.ledger.run()
    assert status(app, action) == "unknown" and len(app.mail.all()) == 1
    app.mail.lookup_down = False
    app.ledger.run()
    assert status(app, action) == "verified" and len(app.mail.all()) == 1


def test_weak_absence_is_unknown(app):
    action = approved_email(app)
    app.mail.absence_is_final = False
    app.mail.fail_before_write = 1
    app.ledger.run()
    assert status(app, action) == "unknown"


def test_person_can_resolve_unknown(app):
    action = approved_email(app)
    app.mail.fail_before_write = 1
    app.mail.lookup_down = True
    app.ledger.run()
    app.ledger.resolve_unknown(action["key"], principal(app), False, "Checked the sent folder")
    assert status(app, action) == "proposed"


def test_refused_call_fails_and_only_a_person_reopens_it(app):
    action = approved_email(app)
    app.mail.refuse = True
    app.ledger.run()
    app.ledger.run()
    assert status(app, action) == "failed"
    app.mail.refuse = False
    app.ledger.reopen_failed(action["key"], principal(app))
    assert status(app, action) == "proposed" and app.mail.all() == []


def test_success_that_saved_nothing_is_caught(app):
    action = order(app)
    approve(app, action)
    app.orders.report_success_without_saving = True
    app.ledger.run()
    assert status(app, action) == "verification_failed"


def test_unavailable_read_back_is_checked_again(app):
    action = approved_email(app)
    app.mail.read_down = True
    app.ledger.run()
    assert status(app, action) == "executed"
    app.mail.read_down = False
    app.ledger.run()
    assert status(app, action) == "verified" and len(app.mail.all()) == 1


# ---- structure and safety nets ------------------------------------------------

def test_second_runner_is_refused_even_in_the_same_process(tmp_path, app):
    approved_email(app)
    other = App(tmp_path)
    try:
        with app.ledger.runner_lock():
            for ledger in (app.ledger, other.ledger):
                with pytest.raises(RunnerBusy):
                    ledger.run()
        assert app.mail.all() == []
    finally:
        other.close()


def test_tool_without_duplicate_protection_is_not_registered(app):
    app.mail.supports_lookup = False
    with pytest.raises(LedgerError, match="duplicates"):
        app.ledger.register(app.mail)


@pytest.mark.parametrize("sql", [
    "UPDATE audit SET what='x' WHERE seq=1",
    "DELETE FROM audit WHERE seq=1",
    "INSERT OR REPLACE INTO audit (seq, at_utc, what, detail) VALUES (1,'t','x','{}')",
])
def test_audit_cannot_be_rewritten(app, sql):
    before = app.store.audit_log()
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        app.store.db.execute(sql)
    assert app.store.audit_log() == before


def test_wal_is_not_used(app):
    assert app.store.db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_audit_follows_an_action_from_start_to_finish(app):
    approved_email(app)
    app.ledger.run()
    names = [e["what"] for e in app.store.audit_log(JOB)]
    assert names == ["job_created", "action_proposed", "action_approved",
                     "outside_check", "action_started", "action_executed",
                     "read_back", "action_verified"]


def _imports(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"relative import in {path.name}"
            yield node.module.split(".")[0]


def test_core_depends_on_nothing_outside_itself():
    allowed = set(sys.stdlib_module_names) | {"core", "pydantic"}
    for path in (ROOT / "core").glob("*.py"):
        assert set(_imports(path)) <= allowed, path.name


def test_only_the_store_and_runner_lock_open_sqlite_in_core():
    users = {p.name for p in (ROOT / "core").glob("*.py") if "sqlite3.connect" in p.read_text(encoding="utf-8")}
    assert users == {"store.py", "ledger.py"}
