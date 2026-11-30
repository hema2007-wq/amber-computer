"""Problems found by clicking through the chat in Chrome on 30 Nov."""

from core import report, submittals
from tests.scenario import JOB
from web import amber, chat, server


def waiting(item):
    return {"status": "proposed", "risk": "HIGH", "kind": "send_email",
            "payload": {"item": item}}


def agent_reply(**result):
    base = {"goal_restatement": "g", "status": "needs_approval", "plan": [{}] * 4,
            "waiting_for_person": [waiting("S-11"), waiting("S-12")],
            "attention": [], "findings": []}
    return {"error": None, "confidence": 1.0, "meta": {"model_calls": 1},
            "job_id": "job-1", "result": {**base, **result}}


class Caller:
    """Returns what the real explain() says, so the server's handling is tested."""

    def ask(self, goal):
        return {"job_id": "job-1", "lines": amber.explain(agent_reply())}


def test_first_reply_names_every_waiting_action(tmp_path):
    api = server.Api(None, str(tmp_path), "j", Caller(), None)
    api.view = lambda job_id: {"ready": False}
    api.send(None, "Chase the late submittals")
    said = " ".join(api.chats.load("job-1")["turns"][-1]["lines"])
    assert "S-11" in said and "S-12" in said and "2 actions" in said
    assert "Status: needs approval" in said


def test_a_later_reply_does_not_announce_the_plan_again():
    assert not any(line.startswith("Plan saved")
                   for line in amber.explain(agent_reply(), new=False))


# ---- follow-ups about a named item or vendor --------------------------------

VIEW = {
    "records": [{
        "id": "S-11", "type": "submittal",
        "fields": {"title": "Cable tray shop drawings", "due_date": "2026-11-10",
                   "status": "open"},
        "vendor": {"id": "VEN-AMPERE", "name": "Ampere Switchgear Works",
                   "email": "quotes@ampere.example"},
    }],
    "actions": [{"item": "S-11", "kind": "send_email", "status": "verified",
                 "receipt": "MSG-1", "approved_by": "arun.engineer",
                 "payload": {"to": "quotes@ampere.example", "subject": "Overdue S-11",
                             "body": "Please send it.", "item": "S-11"}}],
    "findings": ["S-11 is 21 days overdue."], "unclear": [], "pending": [],
}


def said(message):
    return " ".join(chat.answer(chat.topic_of(message), VIEW, message)["lines"])


def test_vendor_question_is_answered_from_the_records():
    text = said("Who is the vendor for S-11?")
    assert "Ampere Switchgear Works" in text and "quotes@ampere.example" in text
    assert "submittal/S-11" in text


def test_vendor_name_finds_its_items():
    assert "S-11 is 21 days overdue." in said("what is happening with ampere")


def test_an_item_that_is_not_in_the_job_is_not_guessed():
    text = said("Who is the vendor for S-99?")
    assert "no record of S-99" in text and "Ampere" not in text


def test_who_approved_and_what_was_sent():
    assert "arun.engineer" in said("who approved this?")
    text = said("what did you send?")
    assert "quotes@ampere.example" in text and "Please send it." in text


def test_typed_approval_naming_an_item_still_approves_nothing():
    assert "do not take approval" in said("approve S-11")


def test_report_lists_the_records_the_job_used(app):
    with app.store.transaction():
        app.store.put_record("results", JOB, {"s1": [{"id": "S-11"}]})
    records = {r["id"]: r for r in report.build(app.ledger, JOB)["result"]["records"]}
    assert records["S-11"]["vendor"]["email"] == "quotes@ampere.example"
    assert "S-12" not in records  # only what this job touched


def test_log_update_request_says_why(app):
    with app.store.transaction():
        app.store.put_record("log_claim", "mcp:r1:S-12", {
            "job_id": JOB, "submittal": "S-12", "seen": {},
            "changes": {"last_reply": "We have attached S-12 today.",
                        "status": "vendor_says_sent"}})
    submittals.propose_updates(app.ledger, JOB, "Please update the log")
    item = next(p for p in report.pending(app.ledger, JOB) if p["kind"] == "update_log")
    assert "We have attached S-12 today." in item["why"]
    assert "not confirmed" in item["why"]
