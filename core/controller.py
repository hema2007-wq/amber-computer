"""advance: the only thing that processes events and executes actions (AD-8, S10)."""

from datetime import date, timedelta

from core import events, planner, submittals
from core.ledger import Ledger
from core.report import UNANSWERED_DAYS, waiting_days
from core.model import ModelPort, ModelUnavailable

MAX_DAYS = 30
# Only these come from the owning project system. Vendors, specs and people never do.
IMPORTABLE = ("purchase_order", "activity", "submittal", "contract")


def import_records(ledger: Ledger, source) -> bool:
    """Refresh the saved copies. False means the official records could not be read."""
    store = ledger.store
    try:
        official = source.read_all()
    except Exception as exc:
        store.log(None, "record_import_failed", error=str(exc))
        return False
    with store.transaction() as db:
        changed = []
        for type_ in IMPORTABLE:
            fresh = official.get(type_, {})
            saved = store.records(type_)
            for id_, data in fresh.items():
                if saved.get(id_) != data:
                    store.put_record(type_, id_, data)
                    changed.append(f"{type_}/{id_}")
            for id_ in saved.keys() - fresh.keys():
                db.execute("DELETE FROM records WHERE type=? AND id=?", (type_, id_))
                changed.append(f"{type_}/{id_} removed")
        if changed:
            store.bump_version()
        store.audit(None, "records_imported", changed=changed)
    return True


def flag_unanswered(ledger: Ledger) -> None:
    """Logged once per wait. Silence never approves anything."""
    store = ledger.store
    for action in ledger.with_status("proposed"):
        days = waiting_days(store, action["key"])
        if days >= UNANSWERED_DAYS:
            mark = f"{action['key']}:{action['content_hash']}"
            if store.record("unanswered", mark) is None:
                with store.transaction():
                    store.put_record("unanswered", mark, {"days": days})
                    store.audit(action["job_id"], "approval_unanswered",
                                key=action["key"], days=days)


def plan_jobs(ledger: Ledger, model: ModelPort | None) -> None:
    rows = ledger.store.db.execute(
        "SELECT job_id FROM jobs WHERE status NOT IN ('needs_human','failed','cancelled')"
    ).fetchall()
    for (job_id,) in rows:
        if planner.saved_plan(ledger, job_id) is None:
            if model is None:
                continue
            try:
                planner.make_plan(ledger, model, job_id)
            except ModelUnavailable:
                continue
        if planner.saved_plan(ledger, job_id) is not None:
            planner.run_plan(ledger, job_id)
        submittals.propose_updates(ledger, job_id, planner.goal_of(ledger.store, job_id))
        planner.update_job_status(ledger, job_id)


def advance(
    ledger: Ledger, days: int = 0, model: ModelPort | None = None, source=None
) -> dict:
    if not 0 <= days <= MAX_DAYS:
        raise ValueError(f"days must be between 0 and {MAX_DAYS}")
    store = ledger.store
    with ledger.runner_lock():
        ledger.recover()  # lookups and read-backs only
        events.process_pending(ledger, model)
        for _ in range(days):
            with store.transaction() as db:
                tomorrow = date.fromisoformat(store.setting("sim_date")) + timedelta(days=1)
                db.execute("UPDATE settings SET value=? WHERE name='sim_date'",
                           (tomorrow.isoformat(),))
                store.bump_version()
                store.audit(None, "day_advanced", to=tomorrow.isoformat())
            events.process_pending(ledger, model)
        readable = source is None or import_records(ledger, source)
        if readable and not store.unsettled_events():
            # Plans see fresh records first, so outdated approvals are voided
            # before anything starts.
            plan_jobs(ledger, model)
        if readable:
            ledger.execute_approved()
        flag_unanswered(ledger)
        for (job_id,) in store.db.execute("SELECT job_id FROM jobs").fetchall():
            planner.update_job_status(ledger, job_id)
    return {
        "sim_date": store.setting("sim_date"),
        "blocked_by_events": store.unsettled_events(),
    }
