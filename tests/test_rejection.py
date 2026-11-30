"""A rejected action must never look like finished work (found in Chrome, 30 Nov)."""

from core import planner, report
from core.contracts import Kind
from tests.people import ENGINEER, PASSPHRASE
from tests.scenario import EMAIL, JOB
from web import amber, chat, story, view
from web.decide import Decider

SECOND = {**EMAIL, "item": "S-11", "to": "quotes@ampere.example"}


def analysis_plan(app, monkeypatch):
    """A plan whose only completion check passes, as in the run that showed the bug."""
    monkeypatch.setattr(planner, "criteria_results", lambda ledger, job_id: [
        {"check": "analysis_complete", "item": None, "passed": True}])


def reject(app, action):
    app.decisions.reject(ENGINEER, PASSPHRASE, action["key"], action["content_hash"])


def test_a_rejected_action_means_the_job_is_not_done(app, monkeypatch):
    analysis_plan(app, monkeypatch)
    reject(app, app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL))
    assert planner.update_job_status(app.ledger, JOB) == "incomplete"
    result = report.build(app.ledger, JOB)
    assert [a["item"] for a in result["result"]["not_carried_out"]] == [EMAIL["item"]]
    assert result["needs_human"] and "rejected" in result["reason"]


def test_status_updates_as_soon_as_the_person_decides(app, monkeypatch):
    analysis_plan(app, monkeypatch)
    action = app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL)
    planner.update_job_status(app.ledger, JOB)
    assert app.store.job_status(JOB) == "needs_approval"
    reject(app, action)
    assert app.store.job_status(JOB) == "incomplete"  # with no advance in between


def test_status_updates_after_an_approval_too(app, monkeypatch):
    analysis_plan(app, monkeypatch)
    action = app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL)
    planner.update_job_status(app.ledger, JOB)
    app.decisions.approve(ENGINEER, PASSPHRASE, action["key"], action["content_hash"])
    assert app.store.job_status(JOB) == "waiting"


def test_another_waiting_request_comes_first(app, monkeypatch):
    analysis_plan(app, monkeypatch)
    reject(app, app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL))
    app.ledger.propose(JOB, Kind.SEND_EMAIL, SECOND)
    assert planner.update_job_status(app.ledger, JOB) == "needs_approval"


def test_a_job_that_is_not_fully_carried_out_can_still_run_later_actions(app, monkeypatch):
    analysis_plan(app, monkeypatch)
    reject(app, app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL))
    later = app.ledger.propose(JOB, Kind.SEND_EMAIL, SECOND)
    app.decisions.approve(ENGINEER, PASSPHRASE, later["key"], later["content_hash"])
    app.ledger.run()
    assert app.ledger.get(later["key"])["status"] == "verified"
    assert planner.update_job_status(app.ledger, JOB) == "incomplete"


# ---- what the person reads ---------------------------------------------------

REJECTED = {"key": "k", "kind": "update_log", "item": "S-12", "status": "rejected"}


def test_summary_card_lists_the_rejection():
    card = chat.summary_card({"status": "incomplete", "attention": [],
                              "actions": [REJECTED], "not_carried_out": [REJECTED]})
    assert card["rejected"] == ["Log update for S-12"]
    assert card["verified"] == [] and card["pending"] == []


def test_amber_says_the_request_was_not_fully_carried_out():
    text = " ".join(amber.explain({
        "error": None, "confidence": 1.0, "meta": {"model_calls": 0}, "result": {
            "goal_restatement": "g", "status": "incomplete", "plan": [],
            "waiting_for_person": [], "attention": [], "findings": [],
            "not_carried_out": [REJECTED]}}, new=False))
    assert "Not fully carried out" in text and "update log for S-12" in text
    assert "not fully carried out" in text and "Done." not in text


def test_progress_does_not_say_everything_was_approved_and_verified():
    actions = [{"status": "verified"}, REJECTED]
    stages = {s["id"]: s for s in view.describe(
        view.stages("incomplete", actions, [], [
            {"what": "action_approved", "sim_date": "d", "detail": {}}], [REJECTED]),
        [], None)}
    for name in ("approval", "check"):
        assert stages[name]["state"] == "attention"
        assert "Approved by a person" != stages[name]["note"]
        assert "rejected" in stages[name]["note"] or "not carried out" in stages[name]["note"]


def test_the_activity_list_shows_the_rejection():
    feed = story.feed(
        [{"what": "action_rejected", "sim_date": "d", "detail": {"key": "k", "by": "arun"}}],
        [{**REJECTED, "payload": {"item": "S-12"}}])
    assert feed[0]["title"] == "Request rejected" and feed[0]["tone"] == "bad"
    assert "not carried out" in feed[0]["detail"]


def test_rejecting_on_the_page_adds_an_updated_summary(app, tmp_path):
    from web import server

    action = app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL)
    api = server.Api(None, str(tmp_path), JOB, None, Decider(str(tmp_path)))
    shown = {"ready": True, "goal": "g", "status": "incomplete", "feed": [], "tool_log": [],
             "plan": [], "findings": [], "unclear": [], "impact": None, "sources": [],
             "attention": [], "actions": [REJECTED], "not_carried_out": [REJECTED]}
    api.view = lambda job_id: shown
    api.chats.save(JOB, {"job_id": JOB, "goal": "g", "turns": [chat.turn("you", ["g"])]})
    assert api.decide(JOB, action["key"], "reject", action["content_hash"], ENGINEER,
                      PASSPHRASE)["ok"]
    last = api.chats.load(JOB)["turns"][-1]
    assert [c["type"] for c in last["cards"]] == ["summary"]
    assert "will not be carried out" in last["lines"][0]


def test_findings_are_not_repeated_on_every_continue():
    reply = {"error": None, "confidence": 1.0, "meta": {"model_calls": 0}, "result": {
        "goal_restatement": "g", "status": "done", "plan": [], "waiting_for_person": [],
        "attention": [], "findings": ["S-12 is at risk by 8 days."]}}
    assert "S-12 is at risk by 8 days." in amber.explain(reply, new=True)
    assert "S-12 is at risk by 8 days." not in amber.explain(reply, new=False)
