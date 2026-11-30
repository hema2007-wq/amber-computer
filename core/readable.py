"""The log as a project manager would read it (FR-32). Built from records by code."""

from core import planner, report
from core.ledger import Ledger

NAMES = {"send_email": "email", "place_order": "purchase order",
         "update_log": "submittal-log update"}


def _what(ledger: Ledger, key: str) -> str:
    action = ledger.get(key)
    payload, kind = action["payload"], action["kind"].value
    if kind == "send_email":
        return f"email to {payload['to']} about {payload['item']}"
    if kind == "place_order":
        price = payload["price"]
        return (f"purchase order for {payload['item']} from {payload['vendor_id']}, "
                f"{price['amount']} {price['currency']}, quote {payload['quote_id']}")
    return f"submittal-log update for {payload['item']}"


def _sentence(ledger: Ledger, what: str, d: dict) -> str | None:
    about = _what(ledger, d["key"]) if "key" in d and what.startswith(
        ("action_", "start_", "approval_", "found_", "recovered", "confirmed", "outcome",
         "resolved", "failed_")) else ""
    version = f" (version {d['hash'][:8]})" if d.get("hash") else ""
    table = {
        "job_created": lambda: f"Job created: {d['goal']}",
        "plan_saved": lambda: "Plan saved: " + "; ".join(
            f"{s['operation']} ({s['why']})" for s in d["plan"]["steps"]),
        "stale_plan_discarded": lambda: "A plan was discarded because the project changed "
                                        "while it was being made.",
        "event_accepted": lambda: f"Received {d['kind']} from {d['origin']} "
                                  f"({d['source_id']}).",
        "event_failed": lambda: f"A message could not be processed: {d['reason'][:150]}",
        "stale_event_ignored": lambda: f"Ignored out-of-date information: {d['reason']}",
        "calendar_updated": lambda: f"{d['person']} is "
                                    f"{'now on leave' if d['on_leave'] else 'back from leave'}.",
        "quote_received": lambda: f"Received a quote (ref {d['ref']}). It cannot be used "
                                  "until a person accepts it.",
        "quote_accepted": lambda: f"{d['by']} accepted quote ref {d['ref']}.",
        "quote_dismissed": lambda: f"{d['by']} dismissed quote ref {d['ref']}: {d['reason']}",
        "document_missing": lambda: f"Missing document: {d['document']} (needed by "
                                    f"{d['needed_by_activity']}).",
        "document_received": lambda: f"Document received: {d['document']}.",
        "records_imported": lambda: ("Project records changed: " + ", ".join(d["changed"]))
        if d["changed"] else None,
        "action_proposed": lambda: f"Proposed [{d.get('risk', '?')}]: {about}.",
        "action_changed": lambda: f"Changed before running, needs approval again: {about}.",
        "action_proposed_again": lambda: f"Proposed again: {about}.",
        "action_approved": lambda: f"APPROVED by {d['by']}: {about}{version}.",
        "action_rejected": lambda: f"REJECTED by {d['by']}: {about}.",
        "approval_refused": lambda: f"Approval refused for {about}: {d['reason']}",
        "approval_voided": lambda: f"Approval cancelled for {about}: {d['reason']}",
        "start_refused": lambda: f"Not run, approval cancelled, {about}: {d['reason']}",
        "start_blocked": lambda: f"Not run yet, {about}: {d['reason']}",
        "action_superseded": lambda: f"No longer needed: {about}. {d['reason']}",
        "action_started": lambda: f"Started: {about}{version}.",
        "action_executed": lambda: f"DONE (not yet checked): {about}.",
        "found_already_done": lambda: f"After an interruption, found it had already "
                                      f"happened: {about}.",
        "confirmed_not_done": lambda: f"Confirmed it did not happen: {about}.",
        "outcome_unknown": lambda: f"Cannot tell whether this happened: {about}.",
        "action_verified": lambda: f"CHECKED against the system's own record: {about}.",
        "action_verification_failed": lambda: f"CHECK FAILED, the record does not match: "
                                              f"{about}.",
        "execution_conflict": lambda: f"CONFLICT: quote ref {d['ref']} arrived around the "
                                      "time an order was being placed and differs from it.",
        "lookup_vendor_failed": lambda: f"Vendor lookup failed ({d['category']}).",
        "recovery_using_fallback": lambda: f"Used the backup {d['to_tool']} for "
                                           f"{d['vendor_id']}.",
        "lookup_vendor_escalated": lambda: f"NEEDS A PERSON: {d['reason']}",
        "approval_unanswered": lambda: f"NEEDS A PERSON: unanswered for {d['days']} days.",
        "needs_human": lambda: f"NEEDS A PERSON: {d['reason']}",
        "day_advanced": lambda: None,
    }
    make = table.get(what)
    return make() if make else None


def with_text(ledger: Ledger, entries: list[dict]) -> list[dict]:
    """The same entries, each with a plain sentence (None if not worth showing)."""
    return [{**e, "text": _sentence(ledger, e["what"], e["detail"])} for e in entries]


def render(ledger: Ledger, job_id: str) -> str:
    store = ledger.store
    body = report.build(ledger, job_id)
    result = body["result"]
    done = [a for a in result["actions"] if a["receipt"]]
    approvals = {}
    history = []
    for entry in store.audit_log():
        if entry["job_id"] not in (job_id, None):
            continue
        if entry["what"] == "action_approved":
            approvals[entry["detail"]["key"]] = entry["detail"]["by"]
        text = _sentence(ledger, entry["what"], entry["detail"])
        if text and (not history or history[-1][1] != text):
            history.append((entry["sim_date"], text))

    def bullets(lines):
        return [f"- {line}" for line in lines] or ["- None"]

    return "\n".join(
        [f"# What happened on {job_id}", f"**Goal:** {planner.goal_of(store, job_id)}",
         f"**Status:** {result['status']} on {store.setting('sim_date')}", "",
         "## What was sent or changed, and who approved it"]
        + bullets(f"{_what(ledger, a['key'])}: {a['status']}, approved by "
                  f"{approvals.get(a['key'], 'nobody')}" for a in done)
        + ["", "## What is pending or needs a person"]
        + bullets([f"{_what(ledger, w['key'])}: {w['status']}"
                   for w in result["waiting_for_person"]] + result["attention"])
        + ["", "## What is at risk"] + bullets(result["findings"])
        + ["", "## Could not be determined"]
        + bullets(result["could_not_determine"] + result["disagreements"])
        + ["", "## History, including why things changed"]
        + [f"- {day}: {text}" for day, text in history]
    ) + "\n"
