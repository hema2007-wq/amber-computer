"""Reports and the output envelope (FR-31, FR-65, FR-66). Built from records by code."""

from datetime import date

from core import planner, quotes, risk
from core.contracts import Strict, digest
from core.ledger import Ledger

THRESHOLD = 0.8
UNANSWERED_DAYS = 2  # assumption A1


def waiting_days(store, key: str) -> int:
    """Simulated days since the action last started waiting for a decision."""
    row = store.db.execute(
        "SELECT sim_date FROM audit WHERE json_extract(detail, '$.key') = ? AND "
        "(what = 'action_proposed' OR json_extract(detail, '$.to_status') = 'proposed') "
        "ORDER BY seq DESC LIMIT 1", (key,)).fetchone()
    if row is None:
        return 0
    return (date.fromisoformat(store.setting("sim_date"))
            - date.fromisoformat(row["sim_date"])).days


def _attention(ledger: Ledger, job_id: str, waiting: list[dict]) -> list[str]:
    """Things a person must notice beyond the pending actions themselves."""
    store, out = ledger.store, []
    for item in waiting:
        if item["note"]:
            out.append(f"{item['kind']} for {item['payload']['item']}: {item['note']}")
        if item["status"] == "proposed" and item["days_waiting"] >= UNANSWERED_DAYS:
            out.append(f"{item['kind']} for {item['payload']['item']} has been unanswered "
                       f"for {item['days_waiting']} days. Schedule risk. Silence is not "
                       "approval.")
    activities = store.records("activity")
    for missing in store.records("missing_document").values():
        if missing["job_id"] != job_id:
            continue
        affected, frontier = [], [missing["needed_by_activity"]]
        while frontier:
            current = frontier.pop(0)
            if current in activities and current not in affected:
                affected.append(current)
                frontier += [i for i, a in activities.items() if current in a.get("after", [])]
        reach = ", ".join(affected) if affected else \
            f"unknown (no activity {missing['needed_by_activity']})"
        out.append(f"Missing document '{missing['document']}' ({missing['source']}). "
                   f"Activities that could be affected: {reach}. Schedule risk; the "
                   "delay is not estimated.")
    if waiting:
        for person in store.records("leave"):
            out.append(f"{person} is on leave while action(s) wait for a decision. "
                       "Schedule risk: waiting or finding another authorised person.")
    for conflict in store.records("conflict").values():
        if conflict["job_id"] == job_id and \
                quotes.get(store, conflict["ref"])["status"] != "dismissed":
            order = ledger.get(conflict["key"])
            out.append(f"Execution conflict: quote ref {conflict['ref']} differs from the "
                       f"order for {order['payload']['item']} ({order['status']}). "
                       "Nothing is changed or resent; cancelling or changing the order "
                       "is a person's decision.")
    return out


class SourceRef(Strict):
    source_id: str
    locator: str
    source_version: str
    quote: str | None


class Claim(Strict):
    claim: str
    source: SourceRef


def record_source(store, path: str) -> SourceRef:
    """path is 'type/id'. The version is a fingerprint of the content that was read."""
    type_, _, id_ = path.partition("/")
    data = store.record(type_, id_)
    if type_ == "quote":
        data = quotes.accepted(store, id_)
    return SourceRef(source_id=type_, locator=id_,
                     source_version=digest(data)[:12] if data is not None else "missing",
                     quote=None)


def _findings(store, job_id: str) -> tuple[list[str], list[Claim], list[str]]:
    """(finding sentences, their claims, things that could not be determined)"""
    lines, claims, unclear = [], [], []

    def add(text: str, paths: list[str]):
        lines.append(text)
        claims.extend(Claim(claim=text, source=record_source(store, p)) for p in paths)

    for step_id, out in (store.record("results", job_id) or {}).items():
        if isinstance(out, dict) and "milestones" in out:
            unclear.extend(out["problems"])
            for activity in out["activities"]:
                add(f"{activity['activity']} moves to finish {activity['new_finish']} "
                    f"({activity['shift_days']} days later).", activity["sources"])
            for milestone in out["milestones"]:
                cost = out["cost"]
                money = f"{cost['amount']} {cost['currency']}" if cost else "unknown"
                add(f"{milestone['milestone']} forecast {milestone['forecast']}, required "
                    f"{milestone['required_by']}: {milestone['days_late']} days late; "
                    f"delay cost {money}.", milestone["sources"])
        elif isinstance(out, list):
            for row in out:
                if "problem" in row:
                    unclear.append(f"{step_id}: {row['problem']}")
                elif row.get("result") == "cannot_determine":
                    unclear.append(f"{step_id}: cannot determine {row['id']}")
                elif row.get("result") == "at_risk":
                    add(f"{row['id']} is at risk by {row['days_after']} days.",
                        [row["_source"], row["compared_with"]])
                elif "days_overdue" in row:
                    add(f"{row['id']} is {row['days_overdue']} days overdue.",
                        [row["_source"]])
        elif isinstance(out, dict) and "problem" in out:
            unclear.append(f"{step_id}: {out['problem']}")
    return lines, claims, unclear


def _disagreements(store) -> list[str]:
    """Delivery dates claimed in messages that differ from the official record."""
    official = {o.get("item"): o.get("delivery_date")
                for o in store.records("purchase_order").values()}
    out = []
    for entry in store.audit_log():
        if entry["what"] == "delivery_claim":
            claim = entry["detail"]
            item, claimed = claim.get("item"), claim.get("date")
            if claimed is None or official.get(item) != claimed:
                out.append(f"Message {claim['source']} says delivery "
                           f"{claimed or claim.get('wording')}; this is not confirmed by "
                           "the official record.")
    return out


def _log_reason(action: dict) -> dict:
    """Written by code from the proposed change. The vendor's words stay a claim."""
    if action["kind"].value != "update_log":
        return {}
    payload = action["payload"]
    return {"why": f"The goal asks to keep the log updated. A vendor reply about "
                   f"{payload['item']} says: \"{payload['changes'].get('last_reply')}\" "
                   "This is the vendor's claim, not confirmed."}


def _records(store, job_id: str, actions: list) -> list[dict]:
    """The project records for the items this job touched, with each one's vendor."""
    vendors = store.records("vendor")
    ids = {a["item"]: a["payload"].get("vendor_id") for a in actions}
    for out in (store.record("results", job_id) or {}).values():
        for row in out if isinstance(out, list) else []:
            if isinstance(row, dict) and "id" in row and row["id"] not in vendors:
                ids.setdefault(row["id"], None)
    found = []
    for id_, vendor_id in ids.items():
        type_, row = "item", {}
        for candidate in ("submittal", "purchase_order", "activity", "contract"):
            if store.record(candidate, id_) is not None:
                type_, row = candidate, store.record(candidate, id_)
                break
        vendor_id = row.get("vendor_id") or vendor_id
        vendor = vendors.get(vendor_id)
        found.append({
            "id": id_, "type": type_,
            "fields": {k: v for k, v in row.items()
                       if k != "vendor_id" and isinstance(v, (str, int))},
            "vendor": None if vendor is None else
            {"id": vendor_id, "name": vendor["name"], "email": vendor["email"]}})
    return found


def pending(ledger: Ledger, job_id: str) -> list[dict]:
    plan = planner.saved_plan(ledger, job_id)
    results = ledger.store.record("results", job_id) or {}
    reasons: dict[str, dict] = {}
    if plan:
        for step in plan.steps:
            out = results.get(step.step_id)
            rows = out if isinstance(out, list) else [out]
            made = [r for r in rows if isinstance(r, dict) and "action" in r]
            for row in made:
                reasons[row["action"]] = {"why": step.why, "asked_by": step.asked_by,
                                          "batch_size": len(made)}
    return [
        {"key": a["key"], "kind": a["kind"].value, "status": a["status"],
         "risk": risk.level(a["kind"]),
         "days_waiting": waiting_days(ledger.store, a["key"]),
         "payload": a["payload"], "hash": a["content_hash"], "note": a["note"],
         **_log_reason(a), **reasons.get(a["key"], {})}
        for a in ledger.with_status("proposed", "unknown", "failed", "verification_failed")
        if a["job_id"] == job_id
    ]


def _plan_steps(store, plan, job_id: str) -> list[dict]:
    """The saved plan, with what each step produced the last time it ran."""
    if plan is None:
        return []
    results = store.record("results", job_id) or {}
    steps = []
    for step in plan.steps:
        out = results.get(step.step_id)
        rows = out if isinstance(out, list) else [out]
        problems = sum(isinstance(r, dict) and "problem" in r for r in rows)
        if isinstance(out, dict) and "days_late" in out:
            days = out["days_late"]
            outcome = "could not determine" if days is None else f"{days} days late"
        elif isinstance(out, dict) and "action" in out:
            outcome = "1 action prepared"
        elif isinstance(out, list) and any("action" in r for r in out):
            outcome = f"{sum('action' in r for r in out)} action(s) on the current list"
        elif isinstance(out, list):
            outcome = f"{len(out)} record(s)"
        else:
            outcome = "not run yet"
        if problems:
            outcome += f", {problems} problem(s)"
        steps.append({"id": step.step_id, "operation": step.operation, "why": step.why,
                      "outcome": outcome})
    return steps


def build(ledger: Ledger, job_id: str) -> dict:
    """Returns the FR-65 body: result, sources, confidence, needs_human, reason."""
    store = ledger.store
    status = store.job_status(job_id)
    findings, claims, unclear = _findings(store, job_id)
    disagreements = _disagreements(store)
    actions = []
    for row in store.db.execute(
        "SELECT key FROM actions WHERE job_id=? ORDER BY rowid", (job_id,)
    ).fetchall():
        a = ledger.get(row["key"])
        actions.append({"key": a["key"], "kind": a["kind"].value, "status": a["status"],
                        "item": a["payload"]["item"], "receipt": a["receipt"],
                        "note": a["note"], "payload": a["payload"],
                        "approved_by": a["approved_by"]})
        if a["status"] == "verified":
            text = f"{a['kind'].value} for {a['payload']['item']} was verified."
            claims.append(Claim(claim=text, source=SourceRef(
                source_id="outside_system", locator=a["receipt"],
                source_version=a["content_hash"][:12], quote=None)))
    waiting = pending(ledger, job_id)
    attention = _attention(ledger, job_id, waiting)
    received = [{"ref": q["ref"], **{k: q["data"][k] for k in ("quote_id", "item", "price",
                "stated_price")}} for q in quotes.rows(store, "received")]
    failed_events = [{"seq": e["seq"], "kind": e["kind"]}
                     for e in store.events_with_status("failed")]

    # Confidence is the share of checks that passed. It is not a probability.
    checks = {
        "every_claim_has_an_existing_source": all(
            c.source.source_version != "missing" for c in claims),
        "all_records_matched": not unclear,
        "sources_agree": not disagreements and not received,
        "data_is_current": store.unsettled_events() == 0,
    }
    confidence = round(sum(checks.values()) / len(checks), 2)
    reasons = []
    if waiting:
        reasons.append(f"{len(waiting)} action(s) need a person")
    if status == "needs_human":
        reasons.append("the job could not be planned")
    if received:
        reasons.append("received quote(s) await a decision")
    if failed_events:
        reasons.append("an event could not be processed")
    reasons += attention
    reasons += [name.replace("_", " ") + " check failed"
                for name, passed in checks.items() if not passed]

    refused = [{"key": a["key"], "kind": a["kind"].value, "item": a["payload"]["item"],
                "status": a["status"]} for a in planner.not_carried_out(ledger, job_id)]
    if refused:
        reasons.append(f"{len(refused)} requested action(s) rejected by a person and not "
                       "carried out")
    criteria = planner.criteria_results(ledger, job_id)
    plan = planner.saved_plan(ledger, job_id)
    markdown = "\n".join(
        [f"# Job {job_id}", f"Goal: {planner.goal_of(store, job_id)}",
         f"Status: {status} (simulated date {store.setting('sim_date')})", "", "## Actions"]
        + [f"- {a['kind']} {a['item']}: {a['status']}" for a in actions]
        + ["", "## Findings"] + [f"- {line}" for line in findings]
        + ["", "## Could not determine"] + [f"- {line}" for line in unclear + disagreements]
        + ["", "## Needs a person"] + [f"- {r}" for r in reasons])
    return {
        "result": {
            "job_id": job_id, "status": status,
            "job_number": store.db.execute(
                "SELECT rowid FROM jobs WHERE job_id=?", (job_id,)).fetchone()[0],
            "goal": planner.goal_of(store, job_id),
            "impact": next(
                ({"days_late": out["days_late"], "cost": out["cost"],
                  "activities": [{"activity": a["activity"], "shift_days": a["shift_days"]}
                                 for a in out["activities"]]}
                 for out in (store.record("results", job_id) or {}).values()
                 if isinstance(out, dict) and "days_late" in out), None),
            "goal_restatement": plan.goal_restatement if plan else None,
            "done_criteria": criteria, "actions": actions, "findings": findings,
            "not_carried_out": refused,
            "plan": _plan_steps(store, plan, job_id),
            "records": _records(store, job_id, actions),
            "could_not_determine": unclear, "disagreements": disagreements,
            "attention": attention,
            "waiting_for_person": waiting, "received_quotes": received,
            "failed_events": failed_events, "confidence_checks": checks,
            "markdown": markdown,
        },
        "sources": [c.model_dump() for c in claims],
        "confidence": confidence,
        "needs_human": bool(reasons) or confidence < THRESHOLD,
        "reason": "; ".join(reasons) or None,
    }
