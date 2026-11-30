"""The dashboard's wording, built only from saved records (audit log and report)."""

from decimal import Decimal

NAMES = {"plan": "Planning", "tools": "Tools", "risk": "Risk Analysis",
         "approval": "Approval", "action": "Action", "check": "Verification"}

# Which log events belong to each workflow stage (shown when a stage is clicked).
STAGE_EVENTS = {
    "plan": ("job_created", "plan_saved", "stale_plan_discarded", "needs_human", "job_retry"),
    "tools": ("model_call", "lookup_vendor", "lookup_vendor_failed", "recovery_using_fallback",
              "vendor_reply_read", "records_imported", "outside_check", "lookup"),
    "risk": ("action_proposed", "plan_results_changed", "document_missing",
             "execution_conflict", "quote_received"),
    "approval": ("action_approved", "action_rejected", "approval_refused", "approval_voided",
                 "approval_unanswered", "quote_accepted", "quote_dismissed", "calendar_updated"),
    "action": ("action_started", "action_executed", "tool_call_failed", "outcome_unknown",
               "found_already_done", "confirmed_not_done", "start_blocked", "start_refused"),
    "check": ("read_back", "action_verified", "action_verification_failed",
              "read_back_unavailable"),
}


def _impact_of(results: dict):
    return next((v for v in results.values()
                 if isinstance(v, dict) and "days_late" in v), None)


def delay_history(entries: list) -> list[dict]:
    """The forecast delay each time code recalculated it."""
    points = []
    for e in entries:
        if e["what"] == "plan_results_changed":
            impact = _impact_of(e["detail"]["results"])
            if impact and impact["days_late"] is not None:
                if not points or points[-1]["days"] != impact["days_late"]:
                    points.append({"day": e["sim_date"], "days": impact["days_late"]})
    return points


def price_change(entries: list, pending: list) -> str | None:
    """How the waiting order's price differs from the first price proposed for it."""
    order = next((p for p in pending
                  if p["kind"] == "place_order" and p["status"] == "proposed"), None)
    if order is None:
        return None
    first = next((e["detail"]["payload"]["price"] for e in entries
                  if e["what"] == "action_proposed" and e["detail"]["key"] == order["key"]), None)
    now = order["payload"]["price"]
    if not first or first["currency"] != now["currency"] or first["amount"] == now["amount"]:
        return None
    change = (Decimal(now["amount"]) - Decimal(first["amount"])) / Decimal(first["amount"]) * 100
    return f"Vendor quote {'increased' if change > 0 else 'decreased'} by {abs(change):.0f}%."


def feed(entries: list, actions: list) -> list[dict]:
    """Short, readable activity lines in the mockup's style."""
    by_key = {a["key"]: a for a in actions}
    out, seen_risks, last_delay, verified_seen = [], set(), 0, False

    def add(e, title, detail, tone="good"):
        item = {"at": e.get("at_utc"), "day": e["sim_date"], "title": title,
                "detail": detail, "tone": tone}
        if not out or (out[-1]["title"], out[-1]["detail"]) != (title, detail):
            out.append(item)

    for e in entries:
        what, d = e["what"], e["detail"]
        action = by_key.get(d.get("key"))
        item = action["payload"]["item"] if action else ""
        if what == "job_created":
            add(e, "Job received", "Plain-English instruction saved")
        elif what == "plan_saved":
            add(e, "Job plan created", f"{len(d['plan']['steps'])} steps identified")
        elif what == "recovery_using_fallback":
            add(e, "Backup lookup performed", f"Checked {d['to_tool']} for {d['vendor_id']}")
        elif what == "quote_received":
            quote = d["quote"]
            add(e, f"Vendor quote updated for {quote.get('item') or 'an order'}",
                f"Quote {quote.get('quote_id') or '(no ID)'} received; not yet accepted", "warn")
        elif what == "quote_accepted":
            add(e, "New quote accepted", f"By {d['by']}. The order still needs approval")
        elif what == "plan_results_changed":
            for rows in d["results"].values():
                for row in rows if isinstance(rows, list) else []:
                    if row.get("result") == "at_risk" and row["id"] not in seen_risks:
                        seen_risks.add(row["id"])
                        add(e, "Schedule risk detected",
                            f"{row['id']} is at risk by {row['days_after']} days", "warn")
            impact = _impact_of(d["results"])
            if impact and impact["days_late"] and impact["days_late"] != last_delay:
                last_delay = impact["days_late"]
                add(e, "Delivery delay detected",
                    f"Energization forecast {last_delay} days late", "warn")
        elif what == "action_approved" and action:
            add(e, "Approval given", f"{d['by']} approved the action for {item}")
        elif what == "action_rejected" and action:
            add(e, "Request rejected",
                f"{d['by']} rejected the action for {item}; it was not carried out", "bad")
        elif what == "approval_unanswered":
            add(e, "Approval still waiting", f"Unanswered for {d['days']} days", "warn")
        elif what == "calendar_updated":
            add(e, "Approver on leave" if d["on_leave"] else "Approver back",
                d["person"], "warn" if d["on_leave"] else "good")
        elif what == "approval_voided":
            add(e, "Old approval cancelled", d["reason"], "warn")
        elif what == "found_already_done":
            add(e, "Recovered after restart", f"Found {item} already done; not sent again")
        elif what == "action_verified" and action:
            title = {"send_email": "Follow-up email sent", "place_order": "Order placed",
                     "update_log": "Submittal log updated"}[action["kind"]]
            add(e, title, f"{item}: checked against the system record")
        elif what == "action_verification_failed":
            add(e, "Verification failed", f"{item}: the record did not change", "bad")
        elif what == "document_missing":
            add(e, "Required document missing", d["document"], "warn")
    return out


def journey(entries: list, actions: list, impact: dict | None) -> list[dict]:
    """The whole process from the instruction to the outcome, in order."""
    by_key = {a["key"]: a for a in actions}

    def first(what, test=lambda d: True):
        return next((e for e in entries if e["what"] == what and test(e["detail"])), None)

    def kind_is(kind):
        return lambda d: by_key.get(d.get("key"), {}).get("kind") == kind

    steps = [
        ("job", "Job received", first("job_created"), "good"),
        ("plan", "Plan created", first("plan_saved"), "good"),
        ("backup", "Backup lookup", first("recovery_using_fallback"), "warn"),
        ("emails", "Follow-ups sent", first("action_verified", kind_is("send_email")), "good"),
        ("leave", "Approver away",
         first("calendar_updated", lambda d: d["on_leave"]), "warn"),
        ("price", "Price changed", first("quote_received"), "warn"),
        ("accept", "Quote accepted", first("quote_accepted"), "good"),
        ("restart", "Crash recovered", first("found_already_done"), "good"),
        ("order", "Order verified", first("action_verified", kind_is("place_order")), "good"),
        ("document", "Document missing", first("document_missing"), "warn"),
        ("log", "Log updated", first("action_verified", kind_is("update_log")), "good"),
        ("failed", "False success caught", first("action_verification_failed"), "bad"),
    ]
    out = [{"id": i, "title": t, "reached": e is not None, "tone": tone if e else "idle",
            "at": e.get("at_utc") if e else None, "day": e["sim_date"] if e else None}
           for i, t, e, tone in steps]
    late = bool(impact and impact.get("days_late"))
    out.append({"id": "delay", "title": "Delay forecast", "reached": late,
                "tone": "warn" if late else "idle", "at": None, "day": None})
    return out


def evidence(entries: list, sources: list) -> list[dict]:
    """The records behind the findings, as short document rows."""
    out = []
    quote = next((e for e in reversed(entries) if e["what"] == "quote_received"), None)
    if quote:
        out.append({"name": f"Vendor Quote – {quote['detail']['quote'].get('quote_id') or 'no ID'}",
                    "kind": "Email", "at": quote.get("at_utc")})
    used = {ref.split("/")[0] for s in sources for ref in s["from"]}
    labels = {"activity": ("Project Schedule", "Record"),
              "contract": ("Delay Cost Contract", "Record"),
              "submittal": ("Submittal Log", "Record"),
              "purchase_order": ("Purchase Order Record", "Record"),
              "outside_system": ("System Read-back", "Record")}
    out += [{"name": n, "kind": k, "at": None} for t, (n, k) in labels.items() if t in used]
    return out


def history(actions: list) -> list[dict]:
    """One line per kind of action and outcome."""
    words = {"send_email": "Follow-ups", "place_order": "Order", "update_log": "Log update"}
    phrases = {"verified": ("sent and verified", "Success", "good"),
               "proposed": ("requires approval", "Pending", "warn"),
               "approved": ("approved, not yet run", "Approved", "warn"),
               "executing": ("in progress", "Running", "warn"),
               "executed": ("done, not yet checked", "Unchecked", "warn"),
               "verification_failed": ("failed verification", "Failed", "bad"),
               "failed": ("failed", "Failed", "bad"),
               "unknown": ("outcome unknown", "Unknown", "bad"),
               "rejected": ("rejected", "Rejected", "bad")}
    groups: dict = {}
    for a in actions:
        if a["status"] in phrases:
            groups[(a["kind"], a["status"])] = groups.get((a["kind"], a["status"]), 0) + 1
    out = []
    for (kind, status), count in groups.items():
        phrase, tag, tone = phrases[status]
        if status == "verified" and kind == "place_order":
            phrase = "placed and verified"
        if status == "verified" and kind == "update_log":
            phrase = "saved and verified"
        label = words[kind] if count == 1 or kind == "send_email" else words[kind] + "s"
        if label == "Follow-ups" and phrase == "requires approval":
            phrase = "require approval"
        out.append({"text": f"{label} {phrase}", "tag": tag, "tone": tone, "count": count})
    order = {"bad": 0, "warn": 1, "good": 2}
    return sorted(out, key=lambda h: order[h["tone"]])
