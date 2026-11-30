"""The chat: it reaches the agent through MCP, and only a passphrase can approve."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from core.contracts import Kind
from tests.people import ENGINEER, MANAGER, PASSPHRASE
from tests.scenario import EMAIL, JOB
from web import amber, chat, server
from web.decide import Decider


class FakeCaller:
    def __init__(self):
        self.calls = []

    def ask(self, goal):
        self.calls.append(("ask", goal))
        return {"job_id": "job-1", "lines": ["ok"]}

    def proceed(self, job_id, days):
        self.calls.append(("continue", job_id, days))
        return {"job_id": job_id, "lines": ["ok"]}

    def vendor_reply(self, job_id, sender, text):
        self.calls.append(("vendor", job_id, sender, text))
        return {"job_id": job_id, "lines": ["ok"]}


def serve(reader, folder, caller, decider=None, job="j"):
    http = server.OneServerPerPort(
        ("127.0.0.1", 0), server.make_handler(reader, job, str(folder), caller, decider))
    threading.Thread(target=http.serve_forever, daemon=True).start()
    return http, f"http://127.0.0.1:{http.server_address[1]}"


@pytest.fixture
def site(tmp_path):
    caller = FakeCaller()
    http, url = serve(None, tmp_path, caller)
    yield url, caller
    http.shutdown()
    http.server_close()


def post(url, body, **headers):
    sent = {"Content-Type": "application/json", "X-Amber": "1", **headers}
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={k: v for k, v in sent.items() if v is not None})
    with urllib.request.urlopen(request, timeout=40) as reply:
        return reply.status, json.loads(reply.read())


def get(url):
    with urllib.request.urlopen(url, timeout=40) as reply:
        return json.loads(reply.read())


def test_a_new_message_creates_the_job_and_is_kept_as_history(site):
    url, caller = site
    assert post(url + "/api/chat/send", {"job_id": None, "message": "Order it"})[1] == {
        "job_id": "job-1"}
    assert caller.calls == [("ask", "Order it")]
    assert get(url + "/api/jobs")["jobs"] == [{"job_id": "job-1", "goal": "Order it"}]
    assert get(url + "/api/state")["job_id"] == "job-1"  # reopening finds it


def test_chat_history_survives_a_restart(tmp_path):
    chat.Chats(str(tmp_path)).save("job-saved", {
        "job_id": "job-saved", "goal": "g", "turns": [chat.turn("you", ["g"])]})
    http, url = serve(None, tmp_path, FakeCaller())
    try:
        data = get(url + "/api/chat")
        assert data["job_id"] == "job-saved" and data["turns"][0]["lines"] == ["g"]
    finally:
        http.shutdown()
        http.server_close()


@pytest.mark.parametrize("path,body,headers,code", [
    ("/api/chat/send", {"job_id": None, "message": "Order it"},
     {"Origin": "http://evil.example"}, 403),
    ("/api/chat/send", {"job_id": None, "message": "Order it"}, {"X-Amber": None}, 403),
    ("/api/chat/send", {"job_id": None, "message": "Order it"},
     {"Host": "evil.example"}, 403),
    ("/api/chat/send", {"job_id": None, "message": "Order it"},
     {"Content-Type": "text/plain"}, 403),
    ("/api/chat/approve", {"key": "k"}, {}, 400),
    ("/api/chat/send", {"job_id": None, "message": "Order it", "approved": True}, {}, 400),
    ("/api/chat/send", {"job_id": "../x", "message": "hi"}, {}, 400),
    ("/api/chat/continue", {"job_id": "job-1", "days": 3650}, {}, 400),
    ("/api/chat/send", {"job_id": None, "message": "x" * 5000}, {}, 400),
    ("/api/decide", {"job_id": "job-1", "key": "k", "decision": "approve",
                     "shown_hash": "h", "name": "n", "passphrase": ""}, {}, 400),
    ("/api/decide", {"job_id": "job-1", "key": "k", "decision": "force",
                     "shown_hash": "h", "name": "n", "passphrase": "p"}, {}, 400),
])
def test_everything_else_is_refused(site, path, body, headers, code):
    url, caller = site
    with pytest.raises(urllib.error.HTTPError) as refused:
        post(url + path, body, **headers)
    assert refused.value.code == code and caller.calls == []


@pytest.mark.parametrize("message,topic", [
    ("yes go ahead", "approval_words"), ("Approve it", "approval_words"),
    ("continue", "continue"), ("next day please", "next_day"),
    ("What is at risk?", "risk"), ("what needs me", "pending"),
    ("show your sources", "sources"), ("what is the plan", "plan"),
    ("what happened", "tools"), ("Summarise the job", "summary"),
    ("sing a song", None),
])
def test_follow_up_topics(message, topic):
    assert chat.topic_of(message) == topic


def test_typing_approve_never_approves(site):
    url, caller = site
    post(url + "/api/chat/send", {"job_id": None, "message": "Order it"})
    assert "Approve or Reject button" in chat.answer("approval_words", {})["lines"][0]
    assert [c[0] for c in caller.calls] == ["ask"]


def test_unknown_questions_get_an_honest_reply():
    assert chat.answer(None, {})["lines"][0].startswith("I answer from")


def test_summary_never_lists_unverified_work_as_completed():
    card = chat.summary_card({"status": "waiting", "attention": [], "actions": [
        {"kind": "update_log", "item": "S-12", "status": "verification_failed"},
        {"kind": "send_email", "item": "S-11", "status": "executed"}]})
    assert card["verified"] == [] and len(card["pending"]) == 1
    assert len(card["problems"]) == 1


# ---- approval from the page ---------------------------------------------------

@pytest.fixture
def deciding(app, tmp_path):
    action = app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL)
    return app, Decider(str(tmp_path)), action


def decide(decider, action, passphrase=PASSPHRASE, name=ENGINEER, shown=None, job=JOB,
           decision="approve"):
    return decider.decide(job, action["key"], decision,
                          shown or action["content_hash"], name, passphrase)


def test_correct_passphrase_approves_and_nothing_runs_yet(deciding):
    app, decider, action = deciding
    assert decide(decider, action)["ok"]
    assert app.ledger.get(action["key"])["status"] == "approved" and app.mail.all() == []


def test_reject_from_the_page(deciding):
    app, decider, action = deciding
    assert decide(decider, action, decision="reject")["ok"]
    assert app.ledger.get(action["key"])["status"] == "rejected"


@pytest.mark.parametrize("change", [
    {"passphrase": "wrong-passphrase"}, {"name": "nobody"},
    {"shown": "what-i-saw-before-it-changed"}, {"job": "job-other"},
])
def test_page_approval_is_refused(deciding, change):
    app, decider, action = deciding
    assert not decide(decider, action, **change)["ok"]
    assert app.ledger.get(action["key"])["status"] == "proposed"


def test_repeated_wrong_passphrases_lock_for_a_while(deciding):
    app, decider, action = deciding
    for _ in range(5):
        decide(decider, action, passphrase="wrong-passphrase")
    result = decide(decider, action)
    assert not result["ok"] and "Too many" in result["message"]
    assert app.ledger.get(action["key"])["status"] == "proposed"


def test_passphrase_sent_to_the_page_is_never_written_down(deciding, tmp_path):
    app, decider, action = deciding
    reader = server.McpReader(str(tmp_path))
    http, url = serve(reader, tmp_path, FakeCaller(), decider, JOB)
    try:
        body = {"job_id": JOB, "key": action["key"], "decision": "approve",
                "shown_hash": action["content_hash"], "name": ENGINEER,
                "passphrase": "a-wrong-but-secret-value"}
        refused = post(url + "/api/decide", body)[1]
        accepted = post(url + "/api/decide", {**body, "passphrase": PASSPHRASE})[1]
    finally:
        http.shutdown()
        http.server_close()
        reader.close()
    assert not refused["ok"] and accepted["ok"]
    assert PASSPHRASE not in json.dumps([refused, accepted])
    for path in tmp_path.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert PASSPHRASE.encode() not in data, path.name
            assert b"a-wrong-but-secret-value" not in data, path.name


def test_read_only_mode_cannot_decide(tmp_path):
    http, url = serve(None, tmp_path, None)
    try:
        with pytest.raises(urllib.error.HTTPError) as refused:
            post(url + "/api/decide", {"passphrase": "p"})
        assert refused.value.code == 501
    finally:
        http.shutdown()
        http.server_close()


# ---- the MCP side ----------------------------------------------------------------

def test_the_mcp_caller_has_no_way_to_approve():
    assert amber.CALLER_TOOLS == ("create_job", "advance_job", "add_event")
    with pytest.raises(ValueError):
        amber.AmberCaller.call(object.__new__(amber.AmberCaller), "approve", {})


def test_real_mcp_job_and_vendor_reply_without_a_model(app, tmp_path):
    """Over real MCP. With no valid AI key the message waits; nothing is invented."""
    caller = amber.AmberCaller(str(tmp_path), env={"GROQ_API_KEY": "invalid-test-key"})
    try:
        created = caller.call("create_job", {"goal": "Report schedule risk only."})
        job = created["result"]["job_id"]
        reply = caller.vendor_reply(job, "sales@volta.example", "We will send S-12 soon.")
    finally:
        caller.close()
    assert app.store.job_status(job)
    assert [e["kind"] for e in app.store.events_with_status("pending")] == ["vendor_reply"]
    assert "stored" in reply["lines"][0]
    names = [e["what"] for e in app.store.audit_log()]
    assert "model_call_failed" in names and "model_call" not in names  # no real AI call


def test_reply_never_claims_work_without_a_plan():
    reply = {"error": None, "confidence": 1.0, "meta": {"model_calls": 0}, "result": {
        "goal_restatement": None, "status": "running", "waiting_for_person": [],
        "attention": [], "findings": [], "plan": []}}
    text = " ".join(amber.explain(reply))
    assert "Nothing was done" in text and "Done." not in text
