"""Every decision only a person may make (FR-56, FR-74). Not exposed through MCP.

Each one checks the passphrase, then the role, then commits only if the content
is still what the person was shown. The passphrase is never logged.
"""

from core import planner, quotes
from core.auth import AuthError, Authenticator, Principal
from core.ledger import Ledger, LedgerError
from core.policy import Policy


class Denied(Exception):
    pass


class Decisions:
    def __init__(self, ledger: Ledger, auth: Authenticator, policy: Policy):
        self.ledger, self.auth, self.policy = ledger, auth, policy
        self.store = ledger.store

    def _who(self, name: str, passphrase: str, decision: str) -> Principal:
        try:
            who = self.auth.verify(name, passphrase)
        except AuthError as exc:
            self.store.log(None, "decision_denied", decision=decision, by=name,
                           reason="authentication failed")
            raise Denied(str(exc)) from None
        if not self.policy.may(who.name, decision):
            self._deny(decision, who.name, f"Role '{who.role}' may not {decision}")
        return who

    def _deny(self, decision: str, name: str, reason: str):
        self.store.log(None, "decision_denied", decision=decision, by=name, reason=reason)
        raise Denied(reason)

    # ---- actions ---------------------------------------------------------

    def approve(self, name: str, passphrase: str, key: str, shown_hash: str) -> None:
        action = self.ledger.get(key)
        who = self._who(name, passphrase, f"approve_{action['kind']}")
        if self.policy.on_leave(who.name):
            self._deny("approve", who.name, f"{who.name} is on leave in the calendar")

        def check(db, current):
            problem = self.policy.authority_problem(who.name, current)
            if problem:
                return problem
            found = self.policy.content_check(db, current)
            return found[0] if found else None

        try:
            self.ledger.approve(key, who, shown_hash, check)
        except LedgerError as exc:
            current = self.ledger.get(key)
            with self.store.transaction() as db:
                if current["status"] == "proposed":
                    db.execute("UPDATE actions SET note=? WHERE key=?",
                               (f"Approval refused: {exc}", key))
                self.store.audit(current["job_id"], "approval_refused", key=key,
                                 by=who.name, reason=str(exc))
            raise
        planner.update_job_status(self.ledger, action["job_id"])

    def reject(self, name: str, passphrase: str, key: str, shown_hash: str) -> None:
        action = self.ledger.get(key)
        who = self._who(name, passphrase, f"approve_{action['kind']}")
        self.ledger.reject(key, who, shown_hash)
        planner.update_job_status(self.ledger, action["job_id"])

    def resolve_unknown(self, name, passphrase, key, happened, evidence, receipt=None):
        who = self._who(name, passphrase, "resolve")
        self.ledger.resolve_unknown(key, who, happened, evidence, receipt)

    def reopen_failed(self, name: str, passphrase: str, key: str) -> None:
        self.ledger.reopen_failed(key, self._who(name, passphrase, "resolve"))

    # ---- quotes ------------------------------------------------------------

    def _open_quote(self, ref: int, shown_hash: str) -> dict:
        row = quotes.get(self.store, ref)
        if row["status"] != "received":
            raise LedgerError(f"Quote {ref} is already {row['status']}")
        if row["content_hash"] != shown_hash:
            raise LedgerError("The quote changed after it was shown. Review it again.")
        return row

    def _quote_job(self, ref: int) -> str | None:
        row = self.store.db.execute(
            "SELECT job_id FROM audit WHERE what='quote_received' AND "
            "json_extract(detail, '$.ref') = ?", (ref,)).fetchone()
        return row[0] if row else None

    def accept_quote(self, name: str, passphrase: str, ref: int, shown_hash: str) -> None:
        """Accepting a quote does not approve any order."""
        who = self._who(name, passphrase, "accept_quote")
        with self.store.transaction() as db:
            new = self._open_quote(ref, shown_hash)["data"]
            problems = quotes.problems_accepting(self.store, new)
            if problems:
                raise LedgerError("Cannot accept this quote: " + "; ".join(problems))
            # One current accepted quote per vendor and item.
            for old in quotes.rows(self.store, "accepted"):
                if (old["data"]["vendor_id"], old["data"]["item"]) == (
                    new["vendor_id"], new["item"]
                ) or old["data"]["quote_id"] == new["quote_id"]:
                    db.execute("UPDATE quotes SET status='superseded' WHERE ref=?",
                               (old["ref"],))
            db.execute("UPDATE quotes SET status='accepted' WHERE ref=?", (ref,))
            for action in self.ledger.with_status("approved"):
                if quotes.is_order(action) and action["payload"]["item"] == new["item"]:
                    self.ledger.void_approval(action, "The accepted quote changed")
            self.store.bump_version()
            self.store.audit(self._quote_job(ref), "quote_accepted", ref=ref, by=who.name)

    def dismiss_quote(self, name, passphrase, ref: int, shown_hash: str, reason: str):
        who = self._who(name, passphrase, "accept_quote")
        if not reason.strip():
            raise LedgerError("A reason is required")
        with self.store.transaction() as db:
            self._open_quote(ref, shown_hash)
            db.execute("UPDATE quotes SET status='dismissed' WHERE ref=?", (ref,))
            self.store.bump_version()
            self.store.audit(self._quote_job(ref), "quote_dismissed", ref=ref, by=who.name,
                             reason=reason)

    # ---- jobs --------------------------------------------------------------

    def retry_job(self, name: str, passphrase: str, job_id: str) -> None:
        """Discard the plan so the next advance makes a new one."""
        who = self._who(name, passphrase, "resolve")
        with self.store.transaction() as db:
            if self.store.job_status(job_id) != "needs_human":
                raise LedgerError("Only a job that needs a person can be retried")
            db.execute("UPDATE jobs SET status='running' WHERE job_id=?", (job_id,))
            db.execute("DELETE FROM records WHERE type IN ('plan','results') AND id=?",
                       (job_id,))
            self.store.bump_version()
            self.store.audit(job_id, "job_retry", by=who.name)

    # ---- events ------------------------------------------------------------

    def dismiss_event(self, name: str, passphrase: str, seq: int, reason: str) -> None:
        """The only way past an event that failed to process."""
        who = self._who(name, passphrase, "resolve")
        if not reason.strip():
            raise LedgerError("A reason is required")
        event = self.store.event(seq)
        if event is None or event["status"] != "failed":
            raise LedgerError("Only a failed event can be dismissed")
        self.store.finish_event(
            seq, lambda db: self.store.audit(event["job_id"], "event_dismissed",
                                             seq=seq, by=who.name, reason=reason)
        )
