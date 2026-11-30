"""Turns MCP replies into what the page shows. Every stage comes from saved records."""

from web import story

STAGES = ("plan", "tools", "risk", "approval", "action", "check")

TOOL_EVENTS = {
    "model_call": "AI model", "lookup_vendor": "Vendor lookup",
    "lookup_vendor_failed": "Vendor lookup failed",
    "recovery_using_fallback": "Backup vendor file", "outside_check": "Pre-action check",
    "lookup": "Did it happen? lookup", "read_back": "Read-back check",
    "tool_call_failed": "Tool call failed", "records_imported": "Project records",
}


def _count(actions, *statuses) -> int:
    return sum(a["status"] in statuses for a in actions)


def stages(status: str, actions: list, pending: list, entries: list,
           refused: list | None = None) -> list[dict]:
    """state is one of: idle, done, active, waiting, attention, failed.

    Stages are independent counts, not a promise that work moves left to right.
    """
    seen = [e["what"] for e in entries]
    out = {name: {"id": name, "state": "idle", "note": "Not started"} for name in STAGES}

    def put(name, state, note):
        out[name].update(state=state, note=note)

    if status == "needs_human" and "plan_saved" not in seen:
        put("plan", "attention", "Could not plan")
    elif "plan_saved" in seen:
        put("plan", "done", "Plan saved")

    tool_calls = sum(w in TOOL_EVENTS and w != "records_imported" for w in seen)
    if tool_calls:
        backup = seen.count("recovery_using_fallback")
        put("tools", "done", f"{tool_calls} logged calls" +
            (f", backup used {backup}x" if backup else ""))

    if "action_proposed" in seen:
        high = len(actions)
        put("risk", "done", f"{high} action(s) rated HIGH or CRITICAL")

    waiting = sum(p["status"] == "proposed" for p in pending)
    if waiting:
        put("approval", "waiting", f"{waiting} waiting for a person")
    elif "action_approved" in seen:
        put("approval", "done", f"{seen.count('action_approved')} approval(s) given")

    ran = _count(actions, "executed", "verified", "verification_failed")
    if _count(actions, "unknown"):
        put("action", "attention", "Outcome unknown")
    elif _count(actions, "failed"):
        put("action", "failed", "An action failed")
    elif _count(actions, "executing"):
        put("action", "active", "In progress")
    elif ran:
        put("action", "done", f"{ran} carried out")

    bad, good = _count(actions, "verification_failed"), _count(actions, "verified")
    if bad:
        put("check", "failed", f"{bad} failed, {good} verified")
    elif _count(actions, "executed"):
        put("check", "active", "Waiting to be checked")
    elif good:
        put("check", "done", f"{good} verified")
    if waiting:
        if out["action"]["state"] == "done":
            put("action", "idle", f"Pending approval · {ran} done earlier")
        elif out["action"]["state"] == "idle":
            put("action", "idle", "Pending approval")
        if out["check"]["state"] == "done":
            put("check", "idle", f"Waiting for action · {good} checked")
    if refused and not waiting:  # never show a refusal as approved and checked
        count = len(refused)
        given = seen.count("action_approved")
        put("approval", "attention", f"{count} rejected by a person · {given} approved")
        if out["action"]["state"] in ("done", "idle"):
            put("action", "attention", f"{ran} carried out · {count} not carried out")
        if out["check"]["state"] in ("done", "idle"):
            put("check", "attention", f"{good} verified · {count} not carried out")
    return [out[name] for name in STAGES]


def usage(entries: list) -> dict:
    """Model calls for this job, as logged: names, count, tokens and waiting time."""
    calls = [e["detail"] for e in entries if e["what"] == "model_call"]
    return {
        "calls": len(calls),
        "tokens": sum(c["input_tokens"] + c["output_tokens"] for c in calls),
        "seconds": round(sum(c["latency_ms"] for c in calls) / 1000, 1),
        "models": sorted({c["model"] for c in calls}),
    }


def describe(stage_list: list, entries: list, impact: dict | None) -> list:
    """Adds the dashboard's names, wording and the log lines behind each stage."""
    seen = {e["what"] for e in entries}
    late = bool(impact and impact.get("days_late"))
    wording = {
        ("plan", "done"): "Job requirements understood",
        ("tools", "done"): "Checked emails & quotes" if "vendor_reply_read" in seen
                           or "quote_received" in seen else "Checked vendors & records",
        ("risk", "done"): "Delivery delay detected" if late else "Risks rated",
        ("approval", "waiting"): "Requires human approval",
        ("approval", "done"): "Approved by a person",
        ("check", "done"): "Results verified",
    }
    for stage in stage_list:
        stage["name"] = story.NAMES[stage["id"]]
        stage["detail"] = stage["note"]
        stage["note"] = wording.get((stage["id"], stage["state"]), stage["note"])
        stage["log"] = [
            {"day": e["sim_date"], "at": e.get("at_utc"),
             "text": e.get("text") or e["what"].replace("_", " ")}
            for e in entries if e["what"] in story.STAGE_EVENTS[stage["id"]]][-25:]
    return stage_list


def build(job_id: str, report: dict, log: dict, data_dir: str) -> dict:
    result, entries = report["result"], log["result"]["entries"]
    # From the same report as the actions: separate reads could disagree mid-run.
    pending = result["waiting_for_person"]
    activity = [
        {"day": e["sim_date"], "what": e["what"], "text": e["text"]}
        for e in entries if e.get("text")
    ]
    tools = [
        {"day": e["sim_date"], "name": TOOL_EVENTS[e["what"]]}
        for e in entries if e["what"] in TOOL_EVENTS and e["what"] != "records_imported"
    ]
    sources: dict[str, list] = {}
    for item in report["sources"]:
        ref = item["source"]
        sources.setdefault(item["claim"], []).append(f"{ref['source_id']}/{ref['locator']}")
    return {
        "ready": True,
        "job_id": job_id,
        "goal": result["goal"],
        "status": result["status"],
        "sim_date": report["meta"]["sim_date"],
        "confidence": report["confidence"],
        "needs_human": report["needs_human"],
        "stages": describe(stages(result["status"], result["actions"], pending, entries,
                                  result.get("not_carried_out", [])),
                           entries, result["impact"]),
        "not_carried_out": result.get("not_carried_out", []),
        "job_number": result["job_number"],
        "done_criteria": result["done_criteria"],
        "report_text": result["markdown"],
        "usage": usage(entries),
        "price_change": story.price_change(entries, pending),
        "feed": story.feed(entries, result["actions"]),
        "journey": story.journey(entries, result["actions"], result["impact"]),
        "evidence": story.evidence(entries, [
            {"from": [f"{s['source']['source_id']}/{s['source']['locator']}"]}
            for s in report["sources"]]),
        "history": story.history(result["actions"]),
        "delay_history": story.delay_history(entries),
        "models": sorted({e["detail"]["model"] for e in entries if e["what"] == "model_call"}),
        "pending": pending,
        "attention": result["attention"],
        "findings": result["findings"],
        "unclear": result["could_not_determine"] + result["disagreements"],
        "impact": result["impact"],
        "actions": result["actions"],
        "plan": result["plan"],
        "records": result["records"],
        "recovered": sum(e["what"] == "found_already_done" for e in entries),
        "log_entries": len(entries),
        "activity": activity[-60:],
        "tools": tools[-12:],
        "tool_log": tools,
        "sources": [{"claim": c, "from": f} for c, f in sources.items()],
        "data_dir": data_dir,
    }
