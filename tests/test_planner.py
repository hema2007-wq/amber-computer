"""Delay calculation, planning and whole jobs, using scripted model replies."""

import pytest

from adapters.fake_model import ScriptedModel
from core import impact, planner
from tests.people import ENGINEER, MANAGER, PASSPHRASE

BLANK = dict.fromkeys(planner.Step.model_fields)


def step(step_id, operation, **values):
    return {**BLANK, "step_id": step_id, "operation": operation, "why": "test", **values}


def plan(steps, *criteria):
    return {"goal_restatement": "g", "steps": steps,
            "done_criteria": [{"check": c, "item": i} for c, i in criteria]}


ORDER_GOAL = "Order the switchgear and keep it on track"
SWITCHGEAR = plan(
    [step("s1", "place_order", quote_id="Q-12", asked_by="Order the switchgear"),
     step("s2", "run_impact")],
    ("order_verified", "SWGR-480V"))

CHASE = plan(
    [step("s1", "list_records", record_type="submittal"),
     step("s2", "find_overdue", from_step="s1", date_field="due_date", more_than_days=7),
     step("s3", "chase_by_email", from_step="s2", purpose="chase",
          subject="Overdue submittal {id}", body="Please send {id}.",
          asked_by="Chase late submittals")],
    ("all_emails_verified", None))


@pytest.fixture(autouse=True)
def only_the_job_under_test(app):
    """The shared fixture creates job-1; cancel it so it is not planned too."""
    with app.store.transaction() as db:
        db.execute("UPDATE jobs SET status='cancelled' WHERE job_id='job-1'")


def approve_all(app, who):
    for action in app.ledger.with_status("proposed"):
        app.decisions.approve(who, PASSPHRASE, action["key"], action["content_hash"])


def job(app, job_id, goal=ORDER_GOAL + ". Chase late submittals."):
    app.store.create_job(job_id, goal)


def test_worked_example_from_the_requirements():
    activities = {
        "A210": {"planned_start": "2027-04-10", "duration_days": 5, "requires": ["X"]},
        "A230": {"planned_start": "2027-04-18", "duration_days": 4, "after": ["A210"]},
        "A250": {"planned_start": "2027-04-22", "duration_days": 0, "after": ["A230"],
                 "required_by": "2027-04-25"},
    }
    result = impact.compute(activities, {"X": {"date": "2027-04-18", "source": "po/1"}},
                            {"amount": "5000.00", "currency": "USD"})
    assert [a["shift_days"] for a in result["activities"]] == [8, 5, 5]
    assert result["days_late"] == 2 and result["cost"]["amount"] == "10000.00"


def test_missing_cost_is_unknown_and_cycles_are_flagged():
    one = {"A": {"planned_start": "2027-01-01", "duration_days": 1, "required_by": "2027-01-01"}}
    assert impact.compute(one, {})["cost"] is None
    loop = {"A": {"after": ["B"]}, "B": {"after": ["A"]}}
    assert impact.compute(loop, {})["status"] == "cannot_determine"


def test_switchgear_job_from_goal_to_delay(app):
    model = ScriptedModel(SWITCHGEAR)
    app.store.create_job("job-sw", ORDER_GOAL)
    app.advance(model=model)
    assert app.store.job_status("job-sw") == "needs_approval" and app.orders.all() == []
    approve_all(app, MANAGER)
    app.advance(model=model)
    assert len(app.orders.all()) == 1 and app.store.job_status("job-sw") == "done"
    assert app.store.record("results", "job-sw")["s2"]["days_late"] == 0

    app.projects.update("purchase_order", "PO-1",
                        {"item": "SWGR-480V", "delivery_date": "2027-03-11"})
    app.advance(5, model)
    result = app.store.record("results", "job-sw")["s2"]
    # By hand: install 03-11..03-16, testing 03-16..03-20, energization due 03-18.
    assert [a["new_finish"] for a in result["activities"]] == [
        "2027-03-16", "2027-03-20", "2027-03-20"]
    assert result["days_late"] == 2 and result["cost"]["amount"] == "10000.00"
    assert len(model.prompts) == 1  # the saved plan was reused


def test_price_change_flows_into_a_fresh_approval(app):
    model = ScriptedModel(SWITCHGEAR)
    job(app, "job-sw")
    app.advance(model=model)
    approve_all(app, MANAGER)
    app.store.add_event("simulator", "q2", "job-sw", "vendor_quote", {
        "quote_id": "Q-12", "stated_vendor": "Volta Electric Ltd", "item": "SWGR-480V",
        "quantity": 1, "price": {"amount": "452000", "currency": "USD"},
        "valid_until": "2027-01-31", "delivery_date": "2027-03-01", "terms": "Net 30",
        "text": "new price"})
    app.advance(model=model)
    assert app.orders.all() == []
    from core import quotes
    received = quotes.rows(app.store, "received")[0]
    app.decisions.accept_quote(MANAGER, PASSPHRASE, received["ref"], received["content_hash"])
    app.advance(model=model)
    action = app.ledger.with_status("proposed")[0]
    assert action["payload"]["price"]["amount"] == "452000.00"
    approve_all(app, MANAGER)
    app.advance(model=model)
    assert app.orders.all()[0]["price"]["amount"] == "452000.00"


def test_late_submittals_job_uses_the_same_engine(app):
    model = ScriptedModel(CHASE)
    job(app, "job-sub")
    app.advance(model=model)
    emails = app.ledger.with_status("proposed")
    assert sorted(a["payload"]["item"] for a in emails) == ["S-11", "S-12"]
    approve_all(app, ENGINEER)
    app.advance(model=model)
    app.advance(model=model)
    assert len(app.mail.all()) == 2 and app.store.job_status("job-sub") == "done"


def test_submittal_arriving_after_approval_stops_that_chase(app):
    model = ScriptedModel(CHASE)
    job(app, "job-sub")
    app.advance(model=model)
    approve_all(app, ENGINEER)
    app.projects.update("submittal", "S-12", {"status": "received"})
    app.advance(model=model)
    assert [m["subject"] for m in app.mail.all()] == ["Overdue submittal S-11"]


def test_unfamiliar_job_pos_after_install(app):
    app.projects.update("purchase_order", "PO-7",
                        {"item": "SWGR-480V", "delivery_date": "2027-03-09"})
    app.projects.update("purchase_order", "PO-8",
                        {"item": "UNKNOWN-ITEM", "delivery_date": "2027-03-09"})
    model = ScriptedModel(plan(
        [step("s1", "list_records", record_type="purchase_order"),
         step("s2", "list_records", record_type="activity"),
         step("s3", "compare_dates", from_step="s1", with_step="s2",
              date_field="delivery_date", with_date_field="planned_start",
              match_field="item", with_match_field="requires")],
        ("analysis_complete", None)))
    job(app, "job-new")
    app.advance(model=model)
    found = {r["id"]: r["result"] for r in app.store.record("results", "job-new")["s3"]}
    assert found == {"PO-7": "at_risk", "PO-8": "cannot_determine"}
    assert app.store.job_status("job-new") != "done"  # something could not be determined


@pytest.mark.parametrize("bad", [
    plan([step("s1", "place_order", quote_id="Q-999", asked_by="Order the switchgear")],
         ("analysis_complete", None)),
    plan([step("s1", "find_overdue", from_step="s9", date_field="x", more_than_days=1)],
         ("analysis_complete", None)),
    {**SWITCHGEAR, "approved": True},
])
def test_invalid_plans_are_refused_and_go_to_a_person(app, bad):
    job(app, "job-bad")
    app.advance(model=ScriptedModel(bad, bad, bad))
    assert app.store.job_status("job-bad") == "needs_human"
    assert app.ledger.with_status("proposed", "approved") == []


def test_outdated_plan_is_discarded(app):
    model = ScriptedModel(SWITCHGEAR, SWITCHGEAR)
    job(app, "job-sw")
    changes = iter([True])

    def while_thinking():
        if next(changes, False):
            app.store.add_event("simulator", "n1", "job-sw", "record_changed",
                                {"record": "activity/A210", "note": "moved"})

    model.on_call = while_thinking
    app.advance(model=model)
    names = [e["what"] for e in app.store.audit_log("job-sw")]
    assert "stale_plan_discarded" in names and "plan_saved" in names


def test_unreadable_project_records_stop_execution(app):
    model = ScriptedModel(SWITCHGEAR)
    job(app, "job-sw")
    app.advance(model=model)
    approve_all(app, MANAGER)
    app.projects.read_down = True
    app.advance(model=model)
    assert app.orders.all() == []


@pytest.mark.parametrize("operation,quoted,goal,allowed", [
    ("place_order", "ordered", "Get the switchgear ordered from Q-12", True),
    ("send_email", "keep its delivery on track", "Order it and keep its delivery on track", False),
    ("send_email", "Chase every submittal", "Chase every submittal more than a week late", True),
    ("send_email", "send or order anything", "Report it. Do not send or order anything.", False),
    ("place_order", "order anything", "Don't order anything.", False),
    ("send_email", "email the vendor", "Check the dates.", False),
    ("send_email", "Ask Ampere", "Do not guess. Ask Ampere to confirm.", True),
])
def test_effects_need_words_in_the_goal_that_ask_for_them(operation, quoted, goal, allowed):
    assert (planner.asks_for(operation, quoted, goal) is None) == allowed


def test_unrequested_email_is_refused(app):
    noisy = plan(SWITCHGEAR["steps"] + [step(
        "s3", "send_email", vendor_id="VEN-VOLTA", item="SWGR-480V", purpose="follow",
        subject="s", body="b", asked_by="keep it on track")], ("analysis_complete", None))
    app.store.create_job("job-sw", ORDER_GOAL)
    app.advance(model=ScriptedModel(noisy, SWITCHGEAR))
    assert [a["kind"] for a in app.ledger.with_status("proposed")] == ["place_order"]

def test_code_calculates_submittal_risk_without_the_model_choosing_how(app):
    model = ScriptedModel(plan([step("s1", "list_records", record_type="submittal")],
                               ("analysis_complete", None)))
    job(app, "job-risk")
    app.advance(model=model)
    rows = app.store.record("results", "job-risk")["readiness:submittal"]
    # 100 days from 2026-12-01 is 2027-03-11, after installation starts on 03-03.
    assert {r["id"]: r["result"] for r in rows} == {
        "S-11": "ok", "S-12": "at_risk", "S-13": "ok"}


def test_model_cannot_substitute_its_own_submittal_risk_calculation(app):
    wrong = plan(
        [step("s1", "list_records", record_type="submittal"),
         step("s2", "list_records", record_type="activity"),
         step("s3", "compare_dates", from_step="s1", with_step="s2", date_field="due_date",
              with_date_field="planned_start", match_field="gates_activity",
              with_match_field="id")],
        ("analysis_complete", None))
    job(app, "job-wrong")
    app.advance(model=ScriptedModel(wrong, wrong, wrong))
    assert app.store.job_status("job-wrong") == "needs_human"


def one(vendor="VEN-AMPERE", item="S-11", step_id="s1", asked="Ask Ampere Works"):
    return step(step_id, "send_email", vendor_id=vendor, item=item, purpose="ask",
                subject="s", body="b", asked_by=asked)


def chase(source, asked):
    return step("s3", "chase_by_email", from_step=source, purpose="chase",
                subject="{id}", body="{id}", asked_by=asked)


LIST = step("s1", "list_records", record_type="submittal")
LATE = step("s2", "find_overdue", from_step="s1", date_field="due_date", more_than_days=7)


@pytest.mark.parametrize("goal,steps,reason", [
    ("Ask Ampere Works to confirm S-11.", [one()], None),
    ("Ask Ampere Works to confirm S-11.", [one("VEN-VOLTA")], "send only to them"),
    ("Ask Ampere Works to confirm S-11.",
     [one(), one(item="S-14", step_id="s2")], "asks for one email"),
    ("Ask Ampere Works to confirm S-11.",
     [LIST, LATE, chase("s2", "Ask Ampere Works")], "does not ask for several"),
    ("Chase every late submittal.", [LIST, chase("s1", "Chase every late submittal")],
     "never a whole list"),
    ("Chase every late submittal.", [LIST, LATE, chase("s2", "Chase every late submittal")],
     None),
])
def test_email_scope_is_limited_by_code(app, goal, steps, reason):
    candidate = planner.Plan.model_validate(plan(steps, ("analysis_complete", None)))
    found = planner.validate(app.ledger, candidate, goal)
    assert found is None if reason is None else reason in found


def test_chase_for_a_named_vendor_skips_the_others(app):
    goal = "Chase every Ampere Works submittal more than a week late."
    model = ScriptedModel(plan(
        [LIST, LATE, chase("s2", "Chase every Ampere Works submittal")],
        ("all_emails_verified", None)))
    job(app, "job-amp", goal)
    app.advance(model=model)
    assert [a["payload"]["to"] for a in app.ledger.with_status("proposed")] == [
        "quotes@ampere.example"]


def test_revised_quote_with_a_new_id_moves_the_order_only_after_acceptance(app):
    from core import quotes
    model = ScriptedModel(SWITCHGEAR)
    job(app, "job-sw", ORDER_GOAL)
    app.advance(model=model)
    approve_all(app, MANAGER)
    app.store.add_event("simulator", "q31", "job-sw", "vendor_quote", {
        "quote_id": "Q-31", "stated_vendor": "Volta Electric Ltd", "item": "SWGR-480V",
        "quantity": 1, "price": {"amount": "452000", "currency": "USD"},
        "valid_until": "2027-02-15", "delivery_date": "2027-03-01", "terms": "Net 30",
        "text": "revised"})
    app.advance(model=model)
    assert app.ledger.with_status("proposed")[0]["payload"]["quote_id"] == "Q-12"
    received = quotes.rows(app.store, "received")[0]
    app.decisions.accept_quote(MANAGER, PASSPHRASE, received["ref"], received["content_hash"])
    app.advance(model=model)
    action = app.ledger.with_status("proposed")[0]
    assert action["payload"]["quote_id"] == "Q-31" and app.orders.all() == []
    approve_all(app, MANAGER)
    app.advance(model=model)
    assert [o["price"]["amount"] for o in app.orders.all()] == ["452000.00"]
    assert app.store.job_status("job-sw") == "done"

