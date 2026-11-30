"""UC-1: update the log as vendors reply."""

import pytest

from adapters.fake_model import ScriptedModel
from core.contracts import Kind
from core.decisions import Denied
from tests.people import ENGINEER, MANAGER, PASSPHRASE
from tests.test_extraction import reading
from tests.test_planner import CHASE, approve_all, plan, step

GOAL = "Chase late submittals and update the log as vendors reply."
SENT = "We have attached submittal S-12 today."


def said(reply_type="sent_now", quote=SENT, promised=None):
    return {"reply_type": reply_type, "quote": quote, "promised_date": promised}


def official(app, number="S-12"):
    return app.projects.read_all()["submittal"][number]


@pytest.fixture(autouse=True)
def chased(app):
    with app.store.transaction() as db:
        db.execute("UPDATE jobs SET status='cancelled' WHERE job_id='job-1'")


def start(app, goal=GOAL):
    app.store.create_job("job-sub", goal)
    model = ScriptedModel(CHASE)
    app.advance(model=model)
    return model


def reply(app, model, text=SENT, answer=None, sender="sales@volta.example", source="m1"):
    app.store.add_event("simulator", source, "job-sub", "vendor_reply",
                        {"sender": sender, "text": text})
    model.replies += [reading(), answer or said()]
    app.advance(model=model)


def updates(app, *statuses):
    return [a for a in app.ledger.with_status(*(statuses or ("proposed",)))
            if a["kind"] == Kind.UPDATE_LOG]


def test_reply_updates_the_official_log_only_after_approval(app):
    model = start(app)
    approve_all(app, ENGINEER)
    app.advance(model=model)
    reply(app, model)
    assert official(app)["status"] == "open" and len(updates(app)) == 1
    approve_all(app, ENGINEER)
    app.advance(model=model)
    assert official(app)["status"] == "vendor_says_sent"
    assert official(app)["last_reply"] == SENT
    assert len(updates(app, "verified")) == 1
    app.advance(model=model)
    assert len(app.mail.all()) == 2  # the earlier chases are not sent again
    assert app.store.job_status("job-sub") == "done"


def test_a_reply_can_never_mark_a_submittal_received(app):
    app.store.create_job("job-x", GOAL)
    action = app.ledger.propose("job-x", Kind.UPDATE_LOG, {
        "item": "S-12", "source_event_id": "e", "changes": {"status": "received"},
        "preconditions": {}})
    with pytest.raises(Exception, match="cannot set that status"):
        app.decisions.approve(MANAGER, PASSPHRASE, action["key"], action["content_hash"])


def test_unsent_chase_is_retired_once_the_log_says_sent(app):
    model = start(app)
    reply(app, model)
    update = updates(app)[0]
    app.decisions.approve(ENGINEER, PASSPHRASE, update["key"], update["content_hash"])
    app.advance(model=model)
    app.advance(model=model)
    retired = [a["payload"]["item"] for a in app.ledger.with_status("superseded")]
    assert retired == ["S-12"]
    approve_all(app, ENGINEER)
    app.advance(model=model)
    app.advance(model=model)
    assert [m["subject"] for m in app.mail.all()] == ["Overdue submittal S-11"]
    assert app.store.job_status("job-sub") == "done"


def test_promise_without_a_date_records_only_the_words(app):
    text = "We will send S-12 next week."
    model = start(app)
    reply(app, model, text, said("will_send", text, "2026-12-08"))
    assert updates(app)[0]["payload"]["changes"] == {"last_reply": text}


@pytest.mark.parametrize("sender", ["quotes@ampere.example", "someone@evil.example"])
def test_only_the_submittals_own_vendor_can_cause_an_update(app, sender):
    model = start(app)
    reply(app, model, sender=sender)
    assert updates(app) == []


def test_unsupported_quote_proposes_nothing(app):
    model = start(app)
    reply(app, model, answer=said(quote="S-12 was delivered and approved."))
    assert updates(app) == []


def test_no_update_unless_the_goal_asks_for_it(app):
    model = start(app, "Chase late submittals.")
    reply(app, model)
    assert updates(app) == []


def test_write_that_does_not_change_the_row_is_caught(app):
    model = start(app)
    reply(app, model)
    approve_all(app, ENGINEER)
    app.log_tool.drop_update = True
    app.advance(model=model)
    assert len(updates(app, "verification_failed")) == 1
    assert official(app)["status"] == "open"


def test_lost_response_does_not_write_twice(app):
    model = start(app)
    reply(app, model)
    update = updates(app)[0]
    app.decisions.approve(ENGINEER, PASSPHRASE, update["key"], update["content_hash"])
    app.log_tool.lose_response = 1
    app.advance(model=model)
    app.advance(model=model)
    assert len(app.log_tool.all()) == 1 and len(updates(app, "verified")) == 1


def test_row_changed_by_someone_else_is_not_overwritten(app):
    model = start(app)
    reply(app, model)
    update = updates(app)[0]
    app.decisions.approve(ENGINEER, PASSPHRASE, update["key"], update["content_hash"])
    app.projects.update("submittal", "S-12", {"status": "received"})
    app.advance(model=model)
    assert official(app)["status"] == "received" and app.log_tool.all() == []


def test_only_a_manager_can_retry_a_stuck_job(app):
    bad = plan([step("s1", "place_order", quote_id="Q-999", asked_by="x")],
               ("analysis_complete", None))
    app.store.create_job("job-stuck", GOAL)
    app.advance(model=ScriptedModel(bad, bad, bad))
    assert app.store.job_status("job-stuck") == "needs_human"
    with pytest.raises(Denied):
        app.decisions.retry_job(ENGINEER, PASSPHRASE, "job-stuck")
    app.decisions.retry_job(MANAGER, PASSPHRASE, "job-stuck")
    app.advance(model=ScriptedModel(CHASE))
    assert app.store.job_status("job-stuck") == "needs_approval"
