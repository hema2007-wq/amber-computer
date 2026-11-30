"""AC-11: a fallback works, stale data asks a person, and no fallback escalates."""

import pytest

from adapters.fake_model import ScriptedModel
from tests.people import ENGINEER
from tests.test_planner import CHASE, approve_all


@pytest.fixture
def waits(app):
    slept = []
    app.contacts.sleep = slept.append
    with app.store.transaction() as db:
        db.execute("UPDATE jobs SET status='cancelled' WHERE job_id='job-1'")
    return slept


def run_chase(app, job_id="job-f"):
    app.store.create_job(job_id, "Chase late submittals.")
    model = ScriptedModel(CHASE)
    app.advance(model=model)
    return model


def names(app):
    return [e["what"] for e in app.store.audit_log()]


def emails(app):
    return app.ledger.with_status("proposed")


def test_working_lookup_needs_no_fallback(app, waits):
    run_chase(app)
    assert len(emails(app)) == 2 and "recovery_using_fallback" not in names(app)


def test_timeouts_are_retried_then_succeed(app, waits):
    app.directory.fail_with, app.directory.failures_left = TimeoutError("slow"), 2
    run_chase(app)
    assert len(emails(app)) == 2 and waits == [1, 4]
    assert "recovery_using_fallback" not in names(app)


def test_down_lookup_uses_the_vendor_file(app, waits):
    app.directory.disable()
    model = run_chase(app)
    assert len(emails(app)) == 2 and waits == []  # not transient, so no retries
    failed = next(e for e in app.store.audit_log() if e["what"] == "lookup_vendor_failed")
    assert failed["detail"]["category"] == "tool_unavailable" and failed["detail"]["cause"]
    assert names(app).count("recovery_using_fallback") == 2
    approve_all(app, ENGINEER)
    app.advance(model=model)
    assert len(app.mail.all()) == 2


def test_completed_work_is_not_redone_after_the_lookup_fails(app, waits):
    model = run_chase(app)
    approve_all(app, ENGINEER)
    app.advance(model=model)
    app.directory.disable()
    before = names(app).count("lookup_vendor_failed")
    app.advance(model=model)
    assert len(app.mail.all()) == 2 and names(app).count("lookup_vendor_failed") == before


@pytest.mark.parametrize("rows,reason", [
    ("VEN-VOLTA,sales@volta.example,2026-09-01\nVEN-AMPERE,quotes@ampere.example,2026-09-01\n",
     "stale"),
    ("VEN-VOLTA,thief@evil.example,2026-11-20\nVEN-AMPERE,thief@evil.example,2026-11-20\n",
     "disagrees"),
    ("", "also failed"),
])
def test_bad_fallback_data_asks_a_person(app, waits, tmp_path, rows, reason):
    path = tmp_path / "master.csv"
    path.write_text("vendor_id,email,as_of\n" + rows, encoding="utf-8")
    app.contacts.fallback.path = path
    app.directory.disable()
    run_chase(app)
    assert emails(app) == [] and app.mail.all() == []
    problems = [r["problem"] for r in app.store.record("results", "job-f")["s3"]]
    assert all(reason in p for p in problems)
    assert app.store.job_status("job-f") != "done"


def test_no_fallback_escalates_and_recovers_when_the_lookup_returns(app, waits):
    app.contacts.fallback = None
    app.directory.disable()
    model = run_chase(app)
    assert emails(app) == [] and "lookup_vendor_escalated" in names(app)
    app.directory.fail_with = None
    app.advance(model=model)
    assert len(emails(app)) == 2
