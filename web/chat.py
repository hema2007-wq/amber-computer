"""The conversation. Every sentence and card is built from what the agent returned
through MCP. There is no second agent and no model call here.

Follow-up questions are matched by keywords to a topic, then answered from the
job's records. Anything else gets an honest "I can answer these".
"""

import json
import re
import time
from pathlib import Path

JOB_ID = re.compile(r"[A-Za-z0-9._:-]{1,80}")
TYPES = {"send_email": "Email", "place_order": "Order", "update_log": "Log update"}
BAD = ("verification_failed", "failed", "unknown")


class Chats:
    """Message history per job. It stores what was said; job facts stay in the agent."""

    def __init__(self, data_dir: str):
        self.folder = Path(data_dir) / "chats"

    def _path(self, job_id: str) -> Path:
        if not JOB_ID.fullmatch(job_id) or job_id.startswith("."):
            raise ValueError("Bad job ID")
        return self.folder / f"{job_id.replace(':', '_')}.json"

    def load(self, job_id: str) -> dict | None:
        path = self._path(job_id)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def save(self, job_id: str, chat: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        chat["updated"] = time.time()
        self._path(job_id).write_text(json.dumps(chat), encoding="utf-8")

    def listing(self) -> list[dict]:
        if not self.folder.exists():
            return []
        chats = [json.loads(p.read_text(encoding="utf-8")) for p in self.folder.glob("*.json")]
        return [{"job_id": c["job_id"], "goal": c["goal"]}
                for c in sorted(chats, key=lambda c: c.get("updated", 0), reverse=True)]


def turn(role: str, lines: list[str], cards: list | None = None) -> dict:
    return {"role": role, "lines": lines, "cards": cards or []}


# ---- cards, each made from one view of the job -------------------------------

def summary_card(view: dict) -> dict:
    def line(a):
        receipt = f" (record {a['receipt']})" if a.get("receipt") else ""
        return f"{TYPES.get(a['kind'], a['kind'])} for {a['item']}{receipt}"

    actions = [a for a in view["actions"] if a["status"] != "superseded"]
    return {
        "type": "summary", "status": view["status"],
        "verified": [line(a) for a in actions if a["status"] == "verified"],
        "pending": [line(a) for a in actions
                    if a["status"] in ("proposed", "approved", "executing", "executed")],
        "rejected": [line(a) for a in view.get("not_carried_out", [])],
        "problems": [line(a) + f": {a['status'].replace('_', ' ')}"
                     for a in actions if a["status"] in BAD] + view["attention"],
    }


def plan_card(view: dict) -> dict:
    return {"type": "plan", "steps": [
        {"name": s["operation"].replace("_", " "), "outcome": s["outcome"]}
        for s in view["plan"]]}


def risk_card(view: dict) -> dict:
    return {"type": "risk", "impact": view["impact"], "findings": view["findings"],
            "unclear": view["unclear"]}


def evidence_card(view: dict) -> dict:
    return {"type": "evidence", "items": view["sources"][:12],
            "confidence": view["confidence"]}


def activity_card(items: list) -> dict:
    return {"type": "activity", "items": [
        {k: i[k] for k in ("title", "detail", "tone", "day")} for i in items]}


def tools_card(tools: list) -> dict:
    counts: dict = {}
    for tool in tools:
        counts[tool["name"]] = counts.get(tool["name"], 0) + 1
    return {"type": "tools", "items": [{"name": n, "count": c} for n, c in counts.items()]}


def progress(chat: dict, view: dict) -> list[dict]:
    """Cards for what is new since the previous reply. Nothing new, no card."""
    mark = chat.get("mark", {})
    cards = []
    new_feed = view["feed"][mark.get("feed", 0):]
    new_calls = view["tool_log"][mark.get("tools", 0):]
    if view["plan"] and mark.get("plan") != json.dumps(view["plan"]):
        cards.append(plan_card(view))
    if new_calls:
        cards.append(tools_card(new_calls))
    if new_feed:
        cards.append(activity_card(new_feed))
    if (view["findings"] or view["impact"]) and mark.get("risk") != json.dumps(
            [view["findings"], view["impact"]]):
        cards.append(risk_card(view))
    if view["sources"] and mark.get("sources") != json.dumps(view["sources"]):
        cards.append(evidence_card(view))
    if view["actions"] or view["attention"]:
        cards.append(summary_card(view))
    chat["mark"] = {
        "feed": len(view["feed"]), "tools": len(view["tool_log"]),
        "plan": json.dumps(view["plan"]),
        "risk": json.dumps([view["findings"], view["impact"]]),
        "sources": json.dumps(view["sources"]),
    }
    return cards


def history_from_log(view: dict) -> list[dict]:
    """A conversation for a job that was not run from this chat, rebuilt from its log."""
    chat: dict = {}
    turns = [turn("you", [view["goal"]])]
    days: dict = {}
    for item in view["feed"]:
        days.setdefault(item["day"], []).append(item)
    for day, items in days.items():
        turns.append(turn("amber", [f"What happened on {day}:"], [activity_card(items)]))
    cards = progress(chat, view)
    turns.append(turn("amber", ["Where the job stands now:"],
                      [c for c in cards if c["type"] != "activity"]))
    return turns


# ---- follow-up questions -----------------------------------------------------

TOPICS = (
    ("approval_words", r"^\s*(yes|ok|okay|approve|approved|go ahead|reject)\b"),
    ("next_day", r"\bnext day\b|\badvance (a|one) day\b|\bwait a day\b"),
    ("continue", r"^\s*(continue|proceed|resume|carry on|run it|go on)\b"),
    ("approver", r"\bwho (has )?(approved|rejected|signed)|\bapproved by\b"),
    ("usage", r"\b(model|tokens?|ai calls?|how long did)\b"),
    ("risk", r"\b(risk|delay|late|impact|cost|schedule|energi[sz]ation)"),
    ("pending", r"\b(pending|waiting|approval|need(s)? (me|a person)|blocked|stuck)"),
    ("messages", r"\b(e-?mails?|sent|send|wrote|messages?|recipients?)\b"),
    ("sources", r"\b(source|evidence|proof|how do you know|where .* from|confidence)"),
    ("plan", r"\b(plan|steps?|why)\b"),
    ("tools", r"\b(tool|activity|happened|log|history)"),
    ("summary", r"\b(summary|summari[sz]e|status|progress|done|result|sent|complete|outcome)"),
)


def topic_of(message: str) -> str | None:
    text = message.casefold()
    return next((name for name, pattern in TOPICS if re.search(pattern, text)), None)


ITEM_ID = re.compile(r"(?<![\w-])[A-Za-z]{1,6}-\d[\w-]*")
STATUS_WORDS = {
    "proposed": "waiting for your approval", "approved": "approved, not run yet",
    "executed": "done, not yet checked", "verified": "done and checked",
    "verification_failed": "failed the check", "unknown": "outcome unknown",
    "superseded": "no longer needed",
}


def asked_about(message: str, view: dict) -> tuple[list[str], list[str]]:
    """(items of this job that the message names, IDs it names that the job lacks)"""
    records, actions = view.get("records", []), view.get("actions", [])
    known = {r["id"].casefold(): r["id"] for r in records}
    for a in actions:
        known[a["item"].casefold()] = a["item"]
    for a in actions:  # a receipt or quote ID leads to its item
        for other in (a.get("receipt"), a.get("payload", {}).get("quote_id")):
            if other:
                known.setdefault(other.casefold(), a["item"])
    found, missing = [], []
    for word in ITEM_ID.findall(message):
        item = known.get(word.casefold())
        if item:
            found.append(item)
        else:
            missing.append(word.upper())
    text = message.casefold()
    for record in records:  # a vendor's first name or email leads to its items
        vendor = record.get("vendor")
        if vendor and (vendor["email"].casefold() in text or re.search(
                rf"\b{re.escape(vendor['name'].split()[0].casefold())}\b", text)):
            found.append(record["id"])
    return list(dict.fromkeys(found)), list(dict.fromkeys(missing))


def action_line(a: dict) -> str:
    to = a.get("payload", {}).get("to")
    parts = [f"{TYPES.get(a['kind'], a['kind'])} for {a['item']}"
             + (f" to {to}" if to else "") + ": "
             + STATUS_WORDS.get(a["status"], a["status"].replace("_", " "))]
    if a.get("approved_by"):
        parts.append(f"approved by {a['approved_by']}")
    if a.get("receipt"):
        parts.append(f"record {a['receipt']}")
    return ", ".join(parts) + "."


def about(item: str, view: dict) -> list[str]:
    lines = []
    record = next((r for r in view.get("records", []) if r["id"] == item), None)
    if record and record["fields"]:
        facts = "; ".join(f"{k.replace('_', ' ')}: {v}" for k, v in record["fields"].items())
        lines.append(f"{item} ({record['type'].replace('_', ' ')}). {facts}. "
                     f"Source: {record['type']}/{item}.")
    if record and record["vendor"]:
        vendor = record["vendor"]
        lines.append(f"Vendor for {item}: {vendor['name']} ({vendor['id']}), "
                     f"{vendor['email']}.")
    lines += [action_line(a) for a in view.get("actions", []) if a["item"] == item]
    named = re.compile(rf"(?<![\w-]){re.escape(item)}(?![\w-])")
    lines += [f for f in view.get("findings", []) if named.search(f)]
    lines += [f"Not confirmed: {u}" for u in view.get("unclear", []) if named.search(u)]
    return lines or [f"This job names {item}, but I have no further record of it."]


def answer(topic: str | None, view: dict, message: str = "") -> dict:
    """The reply to a question, from the job's current records only."""
    if topic == "approval_words":
        return turn("amber", [
            "I do not take approval from a chat message. Use the Approve or Reject button "
            "on the request and enter your passphrase."])
    items, missing = asked_about(message, view)
    if items or missing:
        lines = [line for item in items[:3] for line in about(item, view)]
        lines += [f"I have no record of {word} in this job." for word in missing]
        return turn("amber", lines)
    if topic == "approver":
        done = [action_line(a) for a in view["actions"] if a.get("approved_by")]
        return turn("amber", done or ["No action has been approved yet."])
    if topic == "usage":
        u = view["usage"]
        return turn("amber", [
            f"Model: {', '.join(u['models']) or 'no model call yet'}. {u['calls']} call(s), "
            f"{u['tokens']} tokens, {u['seconds']} s waiting for the AI."])
    if topic == "messages":
        lines = []
        for a in view["actions"]:
            if a["kind"] == "send_email":
                lines.append(action_line(a))
                lines.append(f"Subject: {a['payload']['subject']}. "
                             f"Message: {a['payload']['body']}")
        return turn("amber", lines or ["This job has no emails."])
    if topic == "risk":
        if not view["findings"] and not view["impact"]:
            return turn("amber", ["I have no risk findings for this job."])
        return turn("amber", ["This is what the records show about risk:"], [risk_card(view)])
    if topic == "pending":
        waiting = [p for p in view["pending"] if p["status"] == "proposed"]
        lines = [f"{len(waiting)} action(s) await your decision. The request(s) are below."
                 if waiting else "No action is waiting for approval."]
        return turn("amber", lines + view["attention"])
    if topic == "sources":
        if not view["sources"]:
            return turn("amber", ["I have no sourced findings for this job yet."])
        return turn("amber", ["These records are behind my findings:"], [evidence_card(view)])
    if topic == "plan":
        if not view["plan"]:
            return turn("amber", ["There is no saved plan for this job yet."])
        return turn("amber", ["This is the saved plan. Reasons as the planner gave them:"]
                    + [f"{s['operation'].replace('_', ' ')}: {s['why']}" for s in view["plan"]],
                    [plan_card(view)])
    if topic == "tools":
        cards = [tools_card(view["tool_log"])] if view["tool_log"] else []
        if view["feed"]:
            cards.append(activity_card(view["feed"][-10:]))
        return turn("amber", ["From the saved log:"], cards)
    if topic == "summary":
        status = {"incomplete": "not fully carried out"}.get(
            view["status"], view["status"].replace("_", " "))
        return turn("amber", [f"Job status: {status}."],
                    [summary_card(view)])
    return turn("amber", [
        "I answer from this job's records, so I cannot take open questions. Ask about an "
        "item or vendor by name (for example S-11), status, the plan, risks, approvals "
        "and who gave them, emails, sources, activity or AI usage. You can also say "
        "'continue' or 'next day'. For a different job, start a new chat."])
