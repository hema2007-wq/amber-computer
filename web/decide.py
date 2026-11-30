"""Approve or reject from the chat page (amends AD-7: the terminal is no longer the
only place). It calls the protected core directly, never through MCP, so the MCP
caller still cannot approve.

The passphrase travels from the browser to this server on this computer only. It is
not stored, logged or returned. This is basic local authentication.
"""

import threading
import time

from app.wiring import App
from core.auth import AuthError
from core.decisions import Denied
from core.ledger import LedgerError

MAX_FAILURES = 5
LOCK_SECONDS = 60


class Decider:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.failures = 0
        self.locked_until = 0.0
        self.lock = threading.Lock()

    def decide(self, job_id, key, decision, shown_hash, name, passphrase) -> dict:
        """Returns {'ok': bool, 'message': str}."""
        with self.lock:
            if time.monotonic() < self.locked_until:
                return {"ok": False, "message": "Too many failed attempts. Wait a minute."}
            app = App(self.data_dir)
            try:
                action = app.ledger.get(key)
                if action["job_id"] != job_id:
                    return {"ok": False, "message": "That action belongs to another job."}
                method = app.decisions.approve if decision == "approve" else app.decisions.reject
                # shown_hash is what the person saw; a changed action is refused.
                method(name, passphrase, key, shown_hash)
            except (Denied, AuthError) as exc:
                self.failures += 1
                if self.failures >= MAX_FAILURES:
                    self.failures, self.locked_until = 0, time.monotonic() + LOCK_SECONDS
                return {"ok": False, "message": str(exc)}
            except LedgerError as exc:
                return {"ok": False, "message": str(exc)}
            finally:
                app.close()
            self.failures = 0
            done = "Approved" if decision == "approve" else "Rejected"
            return {"ok": True, "message": f"{done} by {name}."}
