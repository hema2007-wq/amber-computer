"""The read-only page: honest stages, local-only access and no way to change a job."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.scenario import EMAIL, JOB
from core.contracts import Kind
from web import server, view

STATIC = Path(server.STATIC)


def states(**kwargs):
    base = {"status": "running", "actions": [], "pending": [], "entries": []}
    return {s["id"]: s["state"] for s in view.stages(**{**base, **kwargs})}


def log(*names):
    return [{"what": n} for n in names]


def test_nothing_is_shown_as_done_without_a_record():
    assert set(states().values()) == {"idle"}


def test_failed_check_is_never_shown_as_success():
    found = states(actions=[{"status": "verified"}, {"status": "verification_failed"}],
                   entries=log("plan_saved", "action_approved"))
    assert found["check"] == "failed"


def test_waiting_and_unknown_are_visible():
    assert states(pending=[{"status": "proposed"}],
                  entries=log("action_approved"))["approval"] == "waiting"
    assert states(actions=[{"status": "unknown"}])["action"] == "attention"


@pytest.fixture
def page(app, tmp_path):
    app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL)
    reader = server.McpReader(str(tmp_path))
    http = ThreadingHTTPServer(("127.0.0.1", 0),
                               server.make_handler(reader, JOB, str(tmp_path)))
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{http.server_address[1]}"
    http.shutdown()
    http.server_close()
    reader.close()


def fetch(url, **kwargs):
    with urllib.request.urlopen(urllib.request.Request(url, **kwargs), timeout=40) as reply:
        return reply.status, reply.headers, reply.read()


def test_page_reads_a_real_job_through_mcp_without_changing_it(app, page):
    version, entries = app.store.version(), len(app.store.audit_log())
    code, headers, body = fetch(page + "/api/state")
    data = json.loads(body)
    assert code == 200 and data["ready"] and data["pending"][0]["risk"] == "HIGH"
    assert any(a["text"].startswith("Proposed [HIGH]") for a in data["activity"])
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert (app.store.version(), len(app.store.audit_log())) == (version, entries)


@pytest.mark.parametrize("kwargs,path,expected", [
    ({"headers": {"Host": "evil.example"}}, "/api/state", 403),
    ({"method": "POST", "data": b"{}"}, "/api/state", 501),
    ({}, "/../.env", 404),
    ({}, "/app.py", 404),
])
def test_only_local_reads_of_known_files(page, kwargs, path, expected):
    with pytest.raises(urllib.error.HTTPError) as refused:
        fetch(page + path, **kwargs)
    assert refused.value.code == expected


def test_page_uses_only_read_tools_and_never_builds_html_from_job_text():
    assert set(server.READ_TOOLS) == {"get_report", "get_audit_log"}
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert risky not in script


def test_page_says_what_it_is():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "Not an official Kaya product" in html
    assert "Specialist agents are not used" in html and "<img" not in html


def test_viewing_before_the_job_exists_creates_nothing(tmp_path):
    folder = tmp_path / "not-yet"
    reader = server.McpReader(str(folder))
    try:
        body = server.state(reader, "job-x", str(folder))
    finally:
        reader.close()
    assert body["ready"] is False and not (folder / "agent.db").exists()


def test_the_output_is_shown_and_can_be_downloaded(app, page):
    data = json.loads(fetch(page + "/api/state")[2])
    action = data["actions"][0]
    assert action["payload"]["to"] == EMAIL["to"] and action["approved_by"] is None
    assert data["log_entries"] > 0 and data["recovered"] == 0

    code, headers, body = fetch(page + "/output/report.json")
    report = json.loads(body)
    assert code == 200 and {"result", "sources", "confidence", "needs_human"} <= set(report)

    code, headers, text = fetch(page + "/output/report.md")
    assert headers["Content-Type"].startswith("text/plain")
    assert text.decode().startswith(f"# Job {JOB}")


def test_a_second_server_cannot_share_a_busy_port(tmp_path):
    handler = server.make_handler(None, "j", str(tmp_path))
    first = server.OneServerPerPort(("127.0.0.1", 0), handler)
    try:
        with pytest.raises(OSError):
            server.OneServerPerPort(("127.0.0.1", first.server_address[1]), handler)
    finally:
        first.server_close()


def test_waiting_items_come_from_the_same_report_as_the_actions():
    report = {"result": {"goal": "g", "status": "needs_approval", "impact": None,
                         "plan": [], "attention": [], "findings": [], "job_number": 1, "records": [],
                         "could_not_determine": [], "disagreements": [],
                         "actions": [{"key": "k", "status": "proposed", "kind": "send_email"}],
                         "waiting_for_person": [{"key": "k", "status": "proposed", "kind": "send_email"}],
                         "done_criteria": [], "markdown": ""},
              "sources": [], "confidence": 1.0, "needs_human": True,
              "meta": {"sim_date": "2026-12-01"}}
    data = view.build("j", report, {"result": {"entries": []}}, "d")
    assert len(data["pending"]) == 1
    assert {s["id"]: s["state"] for s in data["stages"]}["approval"] == "waiting"

