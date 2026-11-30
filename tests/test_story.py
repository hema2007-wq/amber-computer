"""The dashboard wording must follow the saved records, for the whole workflow."""
import re
from pathlib import Path

from web import story, view

STATIC = Path(view.__file__).parent / "static"


def test_the_output_the_challenge_asks_for_stays_on_the_page():
    """1.3: the updated plan, the actions at each point, and the saved state."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    order = [html.index(h) for h in ("Output 01", "Output 02", "Output 03")]
    assert order == sorted(order)
    for heading in ("Updated plan", "Actions taken at each point", "Saved state"):
        assert heading in html


def test_every_element_the_script_needs_is_on_the_page():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    needed = set(re.findall(r'\$\("([\w-]+)"\)', script))
    assert needed and not {n for n in needed if f'id="{n}"' not in html}


def test_usage_adds_up_the_logged_model_calls():
    call = {"what": "model_call", "detail": {"model": "m", "input_tokens": 10,
            "output_tokens": 5, "latency_ms": 1500}}
    assert view.usage([call, call]) == {"calls": 2, "tokens": 30, "seconds": 3.0,
                                        "models": ["m"]}


def test_journey_lights_only_what_happened():
    steps = story.journey([{"what": "job_created", "detail": {}, "sim_date": "2026-12-01"}], [], None)
    assert [s["id"] for s in steps if s["reached"]] == ["job"]


def test_price_change_is_calculated_from_the_log():
    entries = [{"what": "action_proposed", "detail": {"key": "k", "payload": {
        "price": {"amount": "400000.00", "currency": "USD"}}}}]
    pending = [{"key": "k", "kind": "place_order", "status": "proposed", "payload": {
        "price": {"amount": "452000.00", "currency": "USD"}}}]
    assert story.price_change(entries, pending) == "Vendor quote increased by 13%."
    assert story.price_change(entries, []) is None


def test_while_approval_waits_later_stages_are_not_shown_as_complete():
    found = {s["id"]: s for s in view.stages(
        "needs_approval", [{"status": "verified"}], [{"status": "proposed"}],
        [{"what": "action_approved"}])}
    assert found["action"]["state"] == found["check"]["state"] == "idle"
    assert "done earlier" in found["action"]["note"]


def test_a_failed_check_stays_visible_while_something_else_waits():
    found = {s["id"]: s for s in view.stages(
        "needs_approval", [{"status": "verification_failed"}], [{"status": "proposed"}], [])}
    assert found["check"]["state"] == "failed"


def test_history_puts_problems_first_and_never_calls_them_success():
    lines = story.history([{"kind": "send_email", "status": "verified"},
                           {"kind": "update_log", "status": "verification_failed"}])
    assert [line["tag"] for line in lines] == ["Failed", "Success"]
