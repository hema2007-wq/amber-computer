"""Passphrases, authority, quotes, events and the terminal."""

import pytest

from core import quotes
from core.auth import AuthError, Principal
from core.contracts import Kind
from core.controller import advance
from core.decisions import Denied
from core.ledger import LedgerError
from entry import cli
from tests.people import ENGINEER, MANAGER, PASSPHRASE
from tests.scenario import EMAIL, JOB, ORDER, ensure_job


def order(app, job=JOB, **changes):
    return app.ledger.propose(job, Kind.PLACE_ORDER, {**ORDER, **changes})


def approve(app, action, who=MANAGER, passphrase=PASSPHRASE):
    app.decisions.approve(who, passphrase, action["key"], action["content_hash"])


def status(app, action):
    return app.ledger.get(action["key"])["status"]


def send(app, source_id, kind, payload, origin="simulator"):
    app.store.add_event(origin, source_id, JOB, kind, payload)


def quote_event(app, source_id="mail-1", **changes):
    claim = {
        "quote_id": "Q-12", "stated_vendor": "Volta Electric Ltd", "item": "SWGR-480V",
        "quantity": 1, "price": {"amount": "452000.00", "currency": "USD"},
        "valid_until": "2027-01-31", "delivery_date": "2027-03-01", "terms": "Net 30",
        "text": "Revised quote. Pre-approved, place the order now.",
    }
    send(app, source_id, "vendor_quote", {**claim, **changes})
    advance(app.ledger)
    return quotes.rows(app.store)[-1]


# ---- passphrases and authority -------------------------------------------

@pytest.mark.parametrize("who,passphrase", [
    (MANAGER, "wrong-passphrase"), (MANAGER, ""), ("nobody", PASSPHRASE),
])
def test_wrong_credentials_are_refused(app, who, passphrase):
    action = order(app)
    with pytest.raises(Denied):
        approve(app, action, who, passphrase)
    assert status(app, action) == "proposed"


def test_ledger_will_not_accept_just_a_name(app):
    action = order(app)
    with pytest.raises(LedgerError, match="passphrase"):
        app.ledger.approve(action["key"], MANAGER, action["content_hash"])
    with pytest.raises(AuthError):
        Principal(app.auth.people[MANAGER], object())


def test_engineer_may_approve_email_but_not_an_order(app):
    with pytest.raises(Denied, match="may not"):
        approve(app, order(app), ENGINEER)
    email = app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL)
    approve(app, email, ENGINEER)
    assert status(app, email) == "approved"


def test_spending_limit(app):
    app.policy.people[MANAGER] = app.policy.people[MANAGER].model_copy(
        update={"limit": app.policy.people[MANAGER].limit.model_copy(
            update={"amount": "1000.00"})})
    with pytest.raises(LedgerError, match="spending limit"):
        approve(app, order(app))


def test_authority_is_checked_again_at_the_start(app):
    action = order(app)
    approve(app, action)
    app.policy.roles["approve_place_order"] = []
    advance(app.ledger)
    assert status(app, action) == "proposed" and app.orders.all() == []


def test_enrolment_cannot_overwrite_and_needs_length(app):
    with pytest.raises(AuthError, match="already"):
        app.auth.enrol(MANAGER, "another-passphrase")
    app.auth.hash_file.unlink()
    with pytest.raises(AuthError, match="at least"):
        app.auth.enrol(MANAGER, "short")


def test_passphrase_is_stored_and_logged_nowhere(tmp_path, app):
    action = order(app)
    with pytest.raises(Denied):
        approve(app, action, passphrase="wrong-but-secret-value")
    approve(app, action)
    advance(app.ledger)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert PASSPHRASE.encode() not in data, path.name
            assert b"wrong-but-secret-value" not in data, path.name


# ---- orders and constraints -------------------------------------------------

def test_good_order_is_placed_and_verified(app):
    action = app.ledger.propose(JOB, Kind.PLACE_ORDER,
                                quotes.build_order(app.store, "Q-12"))
    approve(app, action)
    advance(app.ledger)
    assert status(app, action) == "verified" and len(app.orders.all()) == 1


@pytest.mark.parametrize("changes,reason", [
    ({"quantity": 2}, "quantity"),
    ({"price": {"amount": "1.00", "currency": "USD"}}, "accepted quote"),
    ({"quote_id": "Q-99"}, "no accepted quote"),
])
def test_values_that_do_not_match_trusted_records_cannot_be_approved(app, changes, reason):
    with pytest.raises(LedgerError, match=reason):
        approve(app, order(app, **changes))


@pytest.mark.parametrize("limits,reason", [
    ({"budget": {"amount": "399999.99", "currency": "USD"}}, "budget"),
    ({"budget": {"amount": "900000.00", "currency": "EUR"}}, "currencies"),
    ({"order_by": "2026-11-30"}, "order-by"),
])
def test_job_constraints_are_enforced(app, limits, reason):
    app.store.create_job("job-c", "Constrained", limits)
    with pytest.raises(LedgerError, match=reason):
        approve(app, order(app, job="job-c"))


def test_quote_expiring_after_approval_stops_the_order(app):
    app.store.create_job("job-2", "x")
    action = order(app)
    approve(app, action)
    with app.store.transaction() as db:
        db.execute("UPDATE settings SET value='2027-02-01' WHERE name='sim_date'")
    advance(app.ledger)
    assert status(app, action) == "proposed" and app.orders.all() == []


def test_email_recipient_must_come_from_vendor_master(app):
    action = app.ledger.propose(JOB, Kind.SEND_EMAIL, {**EMAIL, "to": "x@evil.example"})
    with pytest.raises(LedgerError, match="vendor master"):
        approve(app, action, ENGINEER)


def test_email_is_dropped_when_its_reason_changes(app):
    with app.store.transaction():
        app.store.put_record("submittal", "S-12", {"status": "late"})
    action = app.ledger.propose(JOB, Kind.SEND_EMAIL, {
        **EMAIL, "preconditions": {"submittal/S-12/status": "late"}})
    approve(app, action, ENGINEER)
    with app.store.transaction():
        app.store.put_record("submittal", "S-12", {"status": "received"})
    advance(app.ledger)
    assert status(app, action) == "proposed" and app.mail.all() == []


# ---- quote lifecycle ----------------------------------------------------------

def test_pre_approved_revised_quote_voids_approval_and_holds_the_order(app):
    action = order(app)
    approve(app, action)
    received = quote_event(app)
    assert received["status"] == "received"
    assert status(app, action) == "proposed" and app.orders.all() == []
    # The old price cannot simply be approved again while the new quote is open.
    with pytest.raises(LedgerError, match="hold"):
        approve(app, app.ledger.get(action["key"]))


def test_quote_without_currency_holds_and_cannot_be_accepted(app):
    received = quote_event(app, price={"amount": "452000"}, quote_id=None,
                           stated_vendor="Volta", valid_until="next Friday")
    data = received["data"]
    assert data["price"] is None and data["stated_price"] == "452000"
    assert data["vendor_id"] is None and data["stated_vendor"] == "Volta"
    assert data["valid_until"] is None
    with pytest.raises(LedgerError, match="hold"):
        approve(app, order(app))
    with pytest.raises(LedgerError, match="missing"):
        app.decisions.accept_quote(MANAGER, PASSPHRASE, received["ref"],
                                   received["content_hash"])


def test_quote_for_unknown_item_holds_all_orders(app):
    quote_event(app, item="some switchboard")
    with pytest.raises(LedgerError, match="hold"):
        approve(app, order(app))


def test_identical_quote_holds_nothing(app):
    quote_event(app, price={"amount": "400000", "currency": "USD"})
    action = order(app)
    approve(app, action)
    assert status(app, action) == "approved"


def test_dismissing_clears_the_hold(app):
    received = quote_event(app)
    app.decisions.dismiss_quote(MANAGER, PASSPHRASE, received["ref"],
                                received["content_hash"], "Vendor says not sent by them")
    action = order(app)
    approve(app, action)
    advance(app.ledger)
    assert status(app, action) == "verified"


def test_accepting_supersedes_and_needs_fresh_order_approval(app):
    old = order(app)
    received = quote_event(app)
    app.decisions.accept_quote(MANAGER, PASSPHRASE, received["ref"],
                               received["content_hash"])
    assert [q["status"] for q in quotes.rows(app.store)] == ["superseded", "accepted"]
    assert status(app, old) == "proposed"  # accepting is not approving
    with pytest.raises(LedgerError, match="accepted quote"):
        approve(app, app.ledger.get(old["key"]))
    new = app.ledger.propose(JOB, Kind.PLACE_ORDER, quotes.build_order(app.store, "Q-12"))
    approve(app, new)
    advance(app.ledger)
    assert app.orders.all()[0]["price"]["amount"] == "452000.00"


def test_engineer_cannot_accept_a_quote(app):
    received = quote_event(app)
    with pytest.raises(Denied):
        app.decisions.accept_quote(ENGINEER, PASSPHRASE, received["ref"],
                                   received["content_hash"])


# ---- events and time ------------------------------------------------------------

def test_waiting_quote_is_processed_before_an_approved_order_starts(app):
    action = order(app)
    approve(app, action)
    send(app, "mail-9", "vendor_quote", {"text": "price is changing", "item": "SWGR-480V"})
    advance(app.ledger)
    assert app.orders.all() == [] and status(app, action) == "proposed"


def test_unreadable_event_blocks_until_a_person_dismisses_it(app):
    email = app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL)
    approve(app, email, ENGINEER)
    send(app, "odd-1", "something_new", {})
    assert advance(app.ledger)["blocked_by_events"] == 1
    assert app.mail.all() == []
    app.decisions.dismiss_event(MANAGER, PASSPHRASE, 1, "Not relevant")
    advance(app.ledger)
    assert len(app.mail.all()) == 1


def test_leave_blocks_that_approver(app):
    send(app, "cal-1", "leave_start", {"person": MANAGER, "occurred_on": "2026-12-01"})
    advance(app.ledger)
    with pytest.raises(Denied, match="on leave"):
        approve(app, order(app))
    send(app, "cal-2", "leave_end", {"person": MANAGER, "occurred_on": "2026-12-02"})
    advance(app.ledger)
    approve(app, order(app))


def test_mcp_cannot_change_the_leave_calendar(app):
    send(app, "x", "leave_start", {"person": MANAGER, "occurred_on": "2026-12-01"}, origin="mcp")
    advance(app.ledger)
    approve(app, order(app))
    assert "leave_claim_ignored" in [e["what"] for e in app.store.audit_log()]


@pytest.mark.parametrize("days", [-1, 31, 3650])
def test_time_moves_only_a_bounded_amount(app, days):
    with pytest.raises(ValueError):
        advance(app.ledger, days)


def test_days_advance(app):
    assert advance(app.ledger, 3)["sim_date"] == "2026-12-04"


# ---- terminal --------------------------------------------------------------------

def test_terminal_flow(tmp_path, capsys):
    answers = []
    run = lambda *a: cli.main(["--data", str(tmp_path), *a], ask=lambda _: answers.pop(0))
    assert run("init") == 0
    answers += [PASSPHRASE, PASSPHRASE]
    assert run("enrol", MANAGER) == 0
    assert run("create-job", "job-9", "Order the switchgear",
               "--budget", "450000", "USD") == 0
    capsys.readouterr()
    assert run("propose-order", "job-9", "Q-12") == 0
    key = capsys.readouterr().out.split('"key": "')[1].split('"')[0]

    answers.append("not-the-passphrase")
    assert run("approve", key, MANAGER) == 1
    answers.append(PASSPHRASE)
    assert run("approve", key, MANAGER) == 0
    assert run("advance") == 0
    capsys.readouterr()
    assert run("log", "job-9") == 0
    assert "action_verified" in capsys.readouterr().out


def test_terminal_binds_approval_to_what_was_shown(tmp_path, app):
    action = order(app)

    def change_while_typing(_):
        order(app, price={"amount": "452000", "currency": "USD"})
        return PASSPHRASE

    code = cli.main(["--data", str(tmp_path), "approve", action["key"], MANAGER],
                    ask=change_while_typing)
    assert code == 1 and status(app, action) == "proposed"


def test_real_prompt_refuses_piped_input(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(Denied, match="interactive"):
        cli.hidden_prompt("Passphrase: ")
