"""A run that is safe to repeat from the top after any crash.

As a script it is the victim process in crash tests. The kill switch lives here,
in test wiring only:  python -m tests.scenario <folder> <kind> [crash_point]
"""

import os
import sys

from app.wiring import App
from core.contracts import Kind
from tests.people import MANAGER, PASSPHRASE, enrol

JOB = "job-1"
CRASHED = 137

EMAIL = {
    "to": "sales@volta.example", "item": "SWGR-480V", "purpose": "delivery_date",
    "round": 1, "subject": "Ship date for SWGR-480V",
    "body": "Please confirm the current ship date.", "preconditions": {},
}
ORDER = {
    "vendor_id": "VEN-VOLTA", "item": "SWGR-480V", "quantity": 1,
    "price": {"amount": "400000.00", "currency": "USD"}, "quote_id": "Q-12",
    "order_revision": 1,
}
PAYLOADS = {Kind.SEND_EMAIL: EMAIL, Kind.PLACE_ORDER: ORDER}


def outside(app: App, kind: Kind):
    return app.mail if kind == Kind.SEND_EMAIL else app.orders


def ensure_job(app: App, job_id: str = JOB) -> None:
    if app.store.job_status(job_id) is None:
        app.store.create_job(job_id, "Keep the switchgear on track")


def drive(app: App, kind: Kind) -> int:
    """Returns how many times a person had to approve."""
    app.load_project()
    enrol(app)
    ensure_job(app)
    approvals = 0
    for _ in range(3):
        action = app.ledger.propose(JOB, kind, PAYLOADS[kind]) if not _exists(app) \
            else app.ledger.with_status(*_ALL)[0]
        if action["status"] == "proposed":
            app.decisions.approve(MANAGER, PASSPHRASE, action["key"], action["content_hash"])
            approvals += 1
        app.ledger.run()
        if app.ledger.get(action["key"])["status"] == "verified":
            break
    return approvals


_ALL = ("proposed", "approved", "executing", "executed", "verified",
        "verification_failed", "rejected", "unknown", "failed", "superseded")


def _exists(app: App) -> bool:
    return bool(app.ledger.with_status(*_ALL))


if __name__ == "__main__":
    folder, kind = sys.argv[1], Kind(sys.argv[2])
    point = sys.argv[3] if len(sys.argv) > 3 else None

    def kill_at(name: str) -> None:
        if name == point:
            os._exit(CRASHED)

    drive(App(folder, kill_at), kind)
