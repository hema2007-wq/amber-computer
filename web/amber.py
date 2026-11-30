"""A stand-in for Amber: it calls the agent through MCP, as Amber would.

This is NOT Kaya's Amber, which this prototype has no access to. It uses only
create_job, advance_job and add_event. MCP has no approval tool, so it cannot approve.
"""

import asyncio
import queue
import sys
import threading
import uuid
from concurrent.futures import Future
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent
CALLER_TOOLS = ("create_job", "advance_job", "add_event")


class AmberCaller:
    """Its own MCP connection, so a slow AI call never stalls the page's reads."""

    def __init__(self, data_dir: str, env: dict | None = None):
        """env adds variables for the server process. MCP passes on only a few by
        default, so setting one in this process does not reach it."""
        self.requests: queue.Queue = queue.Queue()
        self.parameters = StdioServerParameters(
            command=sys.executable, cwd=str(ROOT), env=env,
            args=["-m", "entry.mcp_server", "--data", data_dir])
        self.thread = threading.Thread(target=lambda: asyncio.run(self._serve()), daemon=True)
        self.thread.start()

    async def _serve(self):
        async with Client(stdio_client(self.parameters), read_timeout_seconds=240) as client:
            while True:
                name, arguments, future = await asyncio.to_thread(self.requests.get)
                if name is None:
                    return
                try:
                    reply = await client.call_tool(name, arguments)
                    future.set_result(reply.model_dump(by_alias=True)["structuredContent"])
                except Exception as exc:
                    future.set_exception(exc)

    def call(self, name: str, arguments: dict) -> dict:
        if name not in CALLER_TOOLS:
            raise ValueError(f"Amber may not call {name}")
        future: Future = Future()
        self.requests.put((name, arguments, future))
        return future.result(timeout=300)

    def close(self) -> None:
        self.requests.put((None, None, None))
        self.thread.join(timeout=10)

    # ---- what the prompt bar does ----------------------------------------

    def ask(self, goal: str) -> dict:
        created = self.call("create_job", {"goal": goal})
        if created["error"]:
            return {"job_id": None, "lines": [created["reason"] or created["error"]]}
        return self.proceed(created["result"]["job_id"], 0, new=True)

    def vendor_reply(self, job_id: str, sender: str, text: str) -> dict:
        """The message is added as a claim, then the agent reads it."""
        added = self.call("add_event", {
            "job_id": job_id, "source_id": f"chat-{uuid.uuid4().hex[:12]}",
            "type": "vendor_reply", "payload": {"sender": sender, "text": text}})
        if added["error"]:
            return {"job_id": job_id, "lines": [added["reason"] or added["error"]]}
        reply = self.proceed(job_id, 0)
        reply["lines"].insert(0, "I stored the vendor's message as a claim and processed it.")
        return reply

    def proceed(self, job_id: str, days: int, new: bool = False) -> dict:
        reply = self.call("advance_job", {"job_id": job_id, "days": days})
        return {"job_id": job_id, "lines": explain(reply, new)}


def explain(reply: dict, new: bool = True) -> list[str]:
    """Amber's answer, taken only from the agent's structured reply. The page shows
    every line, so each one must be worth showing. new is False for later turns."""
    if reply["error"]:
        return [f"The agent refused: {reply['reason'] or reply['error']}"]
    result, meta = reply["result"], reply["meta"]
    lines = []
    if result["goal_restatement"] is None:
        if result["status"] == "needs_human":
            lines.append("I could not make a valid plan, so a person needs to look. "
                         "I have not done anything.")
        else:
            lines.append("I have no plan yet. The AI model may be unavailable. "
                         "Nothing was done. Press Continue to try again.")
    elif new:
        lines.append(f"Plan saved with {len(result['plan'])} step(s).")
    waiting = [w for w in result["waiting_for_person"] if w["status"] == "proposed"]
    if waiting:
        named = "; ".join(f"{w['kind'].replace('_', ' ')} for {w['payload']['item']} "
                          f"({w['risk']})" for w in waiting)
        count = "1 action needs" if len(waiting) == 1 else f"{len(waiting)} actions need"
        lines.append(f"{count} your approval: {named}.")
        lines.append("Use Approve or Reject on each request. I cannot approve.")
    refused = result.get("not_carried_out") or []
    if refused:
        named = "; ".join(f"the {r['kind'].replace('_', ' ')} for {r['item']}"
                          for r in refused)
        lines.append(f"Not fully carried out: a person rejected {named}, so it was not made.")
    topics = [("attention", "item(s) needing a person, in the summary")]
    if new:  # later turns do not repeat them; the page points out changes
        topics.append(("findings", "finding(s), in the risk card"))
    for key, label in topics:
        lines += result[key][:3]
        if len(result[key]) > 3:
            lines.append(f"Plus {len(result[key]) - 3} more {label}.")
    if result["status"] == "done":
        lines.append("Done. Each completion criterion passed its check.")
    status = {"incomplete": "not fully carried out"}.get(
        result["status"], result["status"].replace("_", " "))
    lines.append(f"Status: {status}. Confidence checks passed: "
                 f"{round(reply['confidence'] * 100)}%. AI calls this turn: "
                 f"{meta.get('model_calls', 0)}.")
    return lines
