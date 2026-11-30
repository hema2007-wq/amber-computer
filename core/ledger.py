"""The action ledger (AD-7 to AD-10 and Amendment A).

Every ledger action needs a person's approval. An interrupted action is looked up,
and is never sent again automatically.

Decisions require a Principal (a checked passphrase). Role and limit rules live in
core.decisions, which is the only thing entry points may use to decide.
"""

import json
import sqlite3
from contextlib import contextmanager
from typing import Callable

from core import risk
from core.auth import Principal
from core.contracts import (
    OPERATIONS, Kind, action_key, canonical, digest, material_hash, subject_key,
)
from core.ports import EffectTool, Lookup, ToolRejected
from core.store import Store

# Statuses that mean "this may have happened", used for the cross-job check.
LIVE = ("executing", "unknown", "executed", "verified", "verification_failed")
CLOSED_JOBS = ("done", "failed", "cancelled", "needs_human")

# A gate check returns None, or (reason, permanent). A permanent failure voids approval.
GateCheck = Callable[[sqlite3.Connection, dict], tuple[str, bool] | None]


class LedgerError(Exception):
    pass


class KeyConflict(LedgerError):
    """Same action, different content, after it already started or finished."""


class RejectedBefore(LedgerError):
    pass


class RunnerBusy(LedgerError):
    pass


class Ledger:
    def __init__(
        self,
        store: Store,
        tools: list[EffectTool],
        gate_checks: tuple[GateCheck, ...] = (),
    ):
        self.store = store
        self.gate_checks = gate_checks
        self.contacts = None  # confirms a vendor contact before a new email
        self.tools: dict[Kind, EffectTool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: EffectTool) -> None:
        if not (tool.supports_lookup or tool.prevents_duplicates):
            raise LedgerError(
                f"{tool.kind}: a tool that can neither detect nor prevent duplicates "
                "is not allowed"
            )
        self.tools[tool.kind] = tool

    # ---- reading -------------------------------------------------------

    def get(self, key: str) -> dict:
        row = self.store.db.execute("SELECT * FROM actions WHERE key=?", (key,)).fetchone()
        if row is None:
            raise LedgerError(f"No such action: {key}")
        action = dict(row)
        action["payload"] = json.loads(action["payload"])
        action["kind"] = Kind(action["kind"])
        return action

    def with_status(self, *statuses: str) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        rows = self.store.db.execute(
            f"SELECT key FROM actions WHERE status IN ({marks}) ORDER BY rowid", statuses
        ).fetchall()
        return [self.get(r["key"]) for r in rows]

    # ---- state changes ---------------------------------------------------

    def _move(self, action: dict, to: str, what: str, detail=None, **columns) -> None:
        """Change state only if nobody else has. Call inside a transaction."""
        columns["status"] = to
        sets = ", ".join(f"{name}=?" for name in columns)
        cur = self.store.db.execute(
            f"UPDATE actions SET {sets} WHERE key=? AND status=? AND attempts=? "
            "AND content_hash=?",
            (*columns.values(), action["key"], action["status"], action["attempts"],
             action["content_hash"]),
        )
        if cur.rowcount != 1:
            raise LedgerError("The action changed in the meantime")
        self.store.bump_version()
        self.store.audit(
            action["job_id"], what, key=action["key"], kind=action["kind"],
            from_status=action["status"], to_status=to, **(detail or {}),
        )

    def propose(self, job_id: str, kind: Kind, payload: dict) -> dict:
        """Proposing the same business action again never creates a second one."""
        if kind not in self.tools:
            raise LedgerError(f"No tool for {kind}")
        operation = OPERATIONS[kind]
        body = operation.payload.model_validate(payload, strict=True).model_dump(mode="json")
        key = action_key(job_id, kind, body)
        body_hash = digest(body)
        refusal: LedgerError | None = None

        with self.store.transaction() as db:
            if not db.execute("SELECT 1 FROM actions WHERE key=?", (key,)).fetchone():
                db.execute(
                    "INSERT INTO actions (key, job_id, kind, subject, payload, "
                    "content_hash, status) VALUES (?,?,?,?,?,?,'proposed')",
                    (key, job_id, kind, subject_key(kind, body), canonical(body), body_hash),
                )
                self.store.bump_version()
                self.store.audit(job_id, "action_proposed", key=key, kind=kind,
                                 risk=risk.level(kind), hash=body_hash, payload=body)
            else:
                action = self.get(key)
                status = action["status"]
                changed = action["content_hash"] != body_hash
                rejected = json.loads(action["rejected_materials"])
                content = {"payload": canonical(body), "content_hash": body_hash,
                           "approved_by": None, "approved_hash": None}
                if material_hash(kind, body) in rejected or action["rejections"] >= 2:
                    if status != "rejected" or changed:
                        refusal = RejectedBefore("A person already rejected this")
                elif status in ("rejected", "superseded"):
                    self._move(action, "proposed", "action_proposed_again",
                               {"payload": body, "earlier_rejections": action["rejections"]},
                               **content)
                elif changed and status in ("proposed", "approved"):
                    self._move(action, "proposed", "action_changed",
                               {"payload": body,
                                "approval_voided": action["approved_by"] is not None},
                               **content)
                elif changed:
                    refusal = KeyConflict(
                        f"This action is already {status} with different content"
                    )
                if refusal:
                    self.store.audit(job_id, "proposal_refused", key=key,
                                     reason=str(refusal), payload=body)
        if refusal:
            raise refusal
        self.store.checkpoint("after_propose")
        return self.get(key)

    def approve(self, key: str, who: Principal, shown_hash: str, check=None) -> None:
        """check(db, action) returns a reason to refuse, inside the same transaction."""
        with self.store.transaction() as db:
            action = self._decidable(key, who, shown_hash, ("proposed",))
            reason = check(db, action) if check else None
            if reason:
                raise LedgerError(reason)
            self._move(action, "approved", "action_approved",
                       {"by": who.name, "hash": shown_hash,
                        "risk": risk.level(action["kind"])},
                       approved_by=who.name, approved_hash=shown_hash, note=None)

    def reject(self, key: str, who: Principal, shown_hash: str) -> None:
        with self.store.transaction():
            action = self._decidable(key, who, shown_hash, ("proposed", "approved"))
            rejected = json.loads(action["rejected_materials"])
            rejected.append(material_hash(action["kind"], action["payload"]))
            self._move(action, "rejected", "action_rejected", {"by": who.name},
                       rejections=action["rejections"] + 1,
                       rejected_materials=canonical(rejected),
                       approved_by=None, approved_hash=None)

    @staticmethod
    def _require(who) -> None:
        if not isinstance(who, Principal):
            raise LedgerError("A person with a checked passphrase must decide")

    def _decidable(self, key, who, shown_hash, allowed) -> dict:
        self._require(who)
        action = self.get(key)
        if action["status"] not in allowed:
            raise LedgerError(f"Action is {action['status']}, not awaiting this decision")
        if action["content_hash"] != shown_hash:
            raise LedgerError("The action changed after it was shown. Review it again.")
        return action

    def void_approval(self, action: dict, reason: str) -> None:
        """Call inside a transaction."""
        self._move(action, "proposed", "approval_voided", {"reason": reason},
                   approved_by=None, approved_hash=None, note=reason)

    def supersede(self, key: str, reason: str) -> None:
        with self.store.transaction():
            action = self.get(key)
            if action["status"] not in ("proposed", "approved"):
                raise LedgerError(f"Cannot retire an action that is {action['status']}")
            self._move(action, "superseded", "action_superseded", {"reason": reason},
                       approved_by=None, approved_hash=None)

    def resolve_unknown(
        self, key: str, who: Principal, happened: bool, evidence: str,
        receipt: str | None = None,
    ) -> None:
        self._require(who)
        if not evidence.strip():
            raise LedgerError("Evidence is required")
        if happened and not receipt:
            raise LedgerError("Give the record's receipt ID so it can be verified")
        with self.store.transaction():
            action = self.get(key)
            if action["status"] != "unknown":
                raise LedgerError(f"Action is {action['status']}, not unknown")
            detail = {"by": who.name, "happened": happened, "evidence": evidence}
            if happened:
                self._move(action, "executed", "resolved_by_person", detail,
                           receipt=receipt)
            else:
                self._move(action, "proposed", "resolved_by_person", detail,
                           approved_by=None, approved_hash=None)

    def reopen_failed(self, key: str, who: Principal) -> None:
        self._require(who)
        action = self.get(key)
        if action["status"] != "failed":
            raise LedgerError(f"Action is {action['status']}, not failed")
        seen = self._lookup(action)
        tool = self.tools[action["kind"]]
        if seen.status != "absent" or not tool.absence_is_final:
            raise LedgerError("It cannot be shown that this did not happen")
        with self.store.transaction():
            self._move(action, "proposed", "failed_action_reopened", {"by": who.name},
                       approved_by=None, approved_hash=None, attempts=0)

    # ---- running ---------------------------------------------------------

    @contextmanager
    def runner_lock(self):
        """Taken for each call, not re-entrant, released if the process dies."""
        lock = sqlite3.connect(f"{self.store.path}.lock", timeout=0, isolation_level=None)
        try:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as exc:
                raise RunnerBusy("Another run is in progress") from exc
            yield
        finally:
            lock.close()

    def run(self) -> None:
        """Settle earlier actions first, then start approved ones."""
        with self.runner_lock():
            self.recover()
            self.execute_approved()

    def recover(self) -> None:
        """Lookups and read-backs only. Nothing here sends. Caller holds the lock."""
        for action in self.with_status("executing", "unknown"):
            self._settle(action, permanent_error=False)
        for action in self.with_status("executed"):
            self._verify(action)

    def execute_approved(self) -> None:
        """Caller holds the lock."""
        for action in self.with_status("approved"):
            self._execute(action["key"])

    def _block(self, action: dict, reason: str, permanent: bool) -> None:
        with self.store.transaction():
            if permanent:
                self._move(action, "proposed", "start_refused", {"reason": reason},
                           approved_by=None, approved_hash=None, note=reason)
            else:
                self.store.db.execute(
                    "UPDATE actions SET note=? WHERE key=?", (reason, action["key"])
                )
                self.store.audit(action["job_id"], "start_blocked",
                                 key=action["key"], reason=reason)

    def _execute(self, key: str) -> None:
        action = self.get(key)
        if action["status"] != "approved":
            return
        tool = self.tools[action["kind"]]
        # Outside reads happen before the transaction; no lock is held during them.
        try:
            outside = tool.live_conflict(action["payload"])
        except Exception as exc:
            self._block(action, f"Could not read the outside system: {exc}", False)
            return
        self.store.log(action["job_id"], "outside_check", key=key, result=outside)
        if outside:
            self._block(action, outside, False)
            return

        refusal: tuple[str, bool] | None = None
        with self.store.transaction() as db:
            action = self.get(key)
            if action["status"] != "approved":
                return
            refusal = self._gate(db, action)
            if refusal is None:
                self._move(action, "executing", "action_started",
                           {"hash": action["content_hash"]},
                           attempts=action["attempts"] + 1, note=None)
        if refusal:
            self._block(action, *refusal)
            return

        self.store.checkpoint("after_intent")
        action = self.get(key)
        try:
            receipt = tool.perform(key, action["payload"])
        except ToolRejected as exc:
            self.store.log(action["job_id"], "tool_call_failed", key=key, error=str(exc))
            self._settle(action, permanent_error=True)
            return
        except Exception as exc:
            self.store.log(action["job_id"], "tool_call_failed", key=key, error=str(exc))
            self._settle(action, permanent_error=False)
            return
        self.store.checkpoint("after_effect")
        with self.store.transaction():
            self._move(action, "executed", "action_executed", {"receipt": receipt},
                       receipt=receipt)
            self._note_queued_events(action)
        self.store.checkpoint("after_result")
        self._verify(self.get(key))

    def _gate(self, db, action: dict) -> tuple[str, bool] | None:
        """Checks made in the same transaction that marks the action executing."""
        if action["content_hash"] != action["approved_hash"] or not action["approved_by"]:
            return ("The approval does not match this content", True)
        if self.store.job_status(action["job_id"]) in CLOSED_JOBS:
            return ("The job is not open", False)
        if self.store.unsettled_events():
            return ("Events are waiting to be processed or have failed", False)
        marks = ",".join("?" * len(LIVE))
        if db.execute(
            f"SELECT 1 FROM actions WHERE subject=? AND key!=? AND status IN ({marks})",
            (action["subject"], action["key"], *LIVE),
        ).fetchone():
            return ("Another action for the same thing may already have happened", False)
        for check in self.gate_checks:
            result = check(db, action)
            if result:
                return result
        return None

    def _note_queued_events(self, action: dict) -> None:
        """Something arrived that may clash with an effect in progress. Inside a txn."""
        if self.store.unsettled_events():
            self.store.put_record("raced", action["key"], {"job_id": action["job_id"]})
            self.store.audit(action["job_id"], "events_arrived_during_execution",
                             key=action["key"])

    def _lookup(self, action: dict) -> Lookup:
        try:
            seen = self.tools[action["kind"]].lookup(action["key"])
        except Exception as exc:
            self.store.log(action["job_id"], "lookup_failed",
                           key=action["key"], error=str(exc))
            return Lookup(status="unknown")
        self.store.log(action["job_id"], "lookup", key=action["key"], result=seen.status)
        return seen

    def _settle(self, action: dict, permanent_error: bool) -> None:
        """Decide what happened to an action whose result was not saved."""
        seen = self._lookup(action)
        tool = self.tools[action["kind"]]
        if seen.status == "found" and seen.receipt:
            with self.store.transaction():
                self._move(action, "executed", "found_already_done",
                           {"receipt": seen.receipt}, receipt=seen.receipt)
                self._note_queued_events(action)
            self._verify(self.get(action["key"]))
        elif seen.status == "absent" and tool.absence_is_final:
            to = "failed" if permanent_error else "proposed"
            with self.store.transaction():
                self._move(action, to, "confirmed_not_done", approved_by=None,
                           approved_hash=None)
        elif action["status"] != "unknown":
            with self.store.transaction():
                self._move(action, "unknown", "outcome_unknown")

    def _verify(self, action: dict) -> None:
        if not action["receipt"]:
            return
        try:
            record = self.tools[action["kind"]].read_back(action["receipt"])
        except Exception as exc:
            self.store.log(action["job_id"], "read_back_unavailable",
                           key=action["key"], error=str(exc))
            return  # stays 'executed' and is checked again
        self.store.log(action["job_id"], "read_back", key=action["key"], record=record)
        fields = OPERATIONS[action["kind"]].verify_fields
        expected = {f: action["payload"][f] for f in fields}
        actual = None if record is None else {f: record.get(f) for f in fields}
        to = "verified" if actual == expected else "verification_failed"
        with self.store.transaction():
            self._move(action, to, f"action_{to}", {"expected": expected, "actual": actual})
