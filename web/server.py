"""Read-only job page.

    python -m web.server --job job-switchgear --data demo/output/live-data

It starts the MCP server and reads through two of its read tools: get_report and
get_audit_log. It never calls create_job, add_event or
advance_job, and it has no way to approve anything. Listens on this computer only.
"""

import argparse
import asyncio
import json
import os
import queue
import re
import subprocess
import sys
import threading
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

from web import chat, view
from web.decide import Decider
from web.amber import AmberCaller

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
FILES = {"/": ("index.html", "text/html"), "/styles.css": ("styles.css", "text/css"),
         "/app.js": ("app.js", "text/javascript"),
         }
READ_TOOLS = ("get_report", "get_audit_log")
JOB_ID = re.compile(r"[A-Za-z0-9._:-]{1,80}")


class McpReader:
    """Keeps one MCP connection open in its own thread."""

    def __init__(self, data_dir: str):
        self.requests: queue.Queue = queue.Queue()
        self.parameters = StdioServerParameters(
            command=sys.executable, cwd=str(ROOT),
            args=["-m", "entry.mcp_server", "--data", data_dir])
        self.thread = threading.Thread(target=lambda: asyncio.run(self._serve()), daemon=True)
        self.thread.start()

    async def _serve(self):
        async with Client(stdio_client(self.parameters), read_timeout_seconds=30) as client:
            while True:
                job_id, future = await asyncio.to_thread(self.requests.get)
                if job_id is None:
                    return
                try:
                    replies = {}
                    for name in READ_TOOLS:
                        reply = await client.call_tool(name, {"job_id": job_id})
                        replies[name] = reply.model_dump(by_alias=True)["structuredContent"]
                    future.set_result(replies)
                except Exception as exc:
                    future.set_exception(exc)

    def read(self, job_id: str) -> dict:
        future: Future = Future()
        self.requests.put((job_id, future))
        return future.result(timeout=40)

    def close(self) -> None:
        self.requests.put((None, None))
        self.thread.join(timeout=10)


def state(reader: McpReader, job_id: str, data_dir: str) -> dict:
    # Reading must never create a project: ask MCP only once the data exists.
    if not (Path(data_dir) / "agent.db").exists():
        return {"ready": False, "job_id": job_id,
                "message": "No job data yet. Start the demo to see the job here."}
    replies = reader.read(job_id)
    for reply in replies.values():
        if reply["error"]:
            return {"ready": False, "job_id": job_id, "message": reply["reason"]}
    return view.build(job_id, *(replies[n] for n in READ_TOOLS), data_dir)


class OneServerPerPort(ThreadingHTTPServer):
    # On Windows the usual reuse option lets a second server share a busy port, so
    # an old server can keep answering unnoticed. Turn it off there.
    allow_reuse_address = os.name != "nt"


class Api:
    """What the chat page can do. Reads and job work go through MCP."""

    def __init__(self, reader, data_dir: str, job_id: str, caller, decider):
        self.reader, self.data_dir, self.job_id = reader, data_dir, job_id
        self.caller, self.decider = caller, decider
        self.chats = chat.Chats(data_dir)
        self.lock = threading.Lock()

    def view(self, job_id: str) -> dict:
        body = state(self.reader, job_id, self.data_dir)
        body["project_dir"] = str(ROOT)
        return body

    def current_job(self) -> str:
        listed = self.chats.listing() if self.caller is not None else []
        return listed[0]["job_id"] if listed else self.job_id

    def jobs(self) -> list:
        if self.caller is not None:
            return self.chats.listing()
        body = self.view(self.job_id)
        return [{"job_id": self.job_id, "goal": body["goal"]}] if body["ready"] else []

    def conversation(self, job_id: str) -> dict:
        view_now = self.view(job_id)
        saved = self.chats.load(job_id) if self.caller is not None else None
        turns = saved["turns"] if saved else []
        if not turns and view_now["ready"]:
            turns = chat.history_from_log(view_now)
        return {"job_id": job_id, "turns": turns, "view": view_now}

    # ---- messages -------------------------------------------------------

    def _chat_for(self, job_id: str) -> dict:
        saved = self.chats.load(job_id)
        view_now = self.view(job_id)
        if saved is None or not saved["turns"]:
            if not view_now["ready"]:
                raise ValueError("No such job")
            saved = {"job_id": job_id, "goal": view_now["goal"],
                     "turns": chat.history_from_log(view_now)}
            chat.progress(saved, view_now)  # mark all of it as already told
        return saved

    def _agent_turn(self, job_id: str, saved: dict, lines: list) -> None:
        view_now = self.view(job_id)
        told = saved.get("mark", {}).get("risk")
        cards = chat.progress(saved, view_now) if view_now["ready"] else []
        if told not in (None, "[[], null]") and any(c["type"] == "risk" for c in cards):
            lines = lines + ["The risk findings changed. See the risk card."]
        saved["turns"].append(chat.turn("amber", lines, cards))
        self.chats.save(job_id, saved)

    def send(self, job_id: str | None, message: str) -> dict:
        message = message.strip()
        if not 2 <= len(message) <= 600:
            raise ValueError("Message length")
        if job_id is None:  # the first message of a new chat is the job
            if len(message) < 5:
                raise ValueError("Describe the job")
            reply = self.caller.ask(message)
            if not reply["job_id"]:
                return {"job_id": None, "error": " ".join(reply["lines"])}
            saved = {"job_id": reply["job_id"], "goal": message,
                     "turns": [chat.turn("you", [message])]}
            self._agent_turn(reply["job_id"], saved, reply["lines"])
            return {"job_id": reply["job_id"]}
        saved = self._chat_for(job_id)
        saved["turns"].append(chat.turn("you", [message]))
        topic = chat.topic_of(message)
        if topic in ("continue", "next_day"):
            reply = self.caller.proceed(job_id, 1 if topic == "next_day" else 0)
            self._agent_turn(job_id, saved, reply["lines"])
        else:
            saved["turns"].append(chat.answer(topic, self.view(job_id), message))
            self.chats.save(job_id, saved)
        return {"job_id": job_id}

    def vendor_reply(self, job_id: str, sender: str, text: str) -> dict:
        saved = self._chat_for(job_id)
        saved["turns"].append(chat.turn("you", [f"Vendor reply from {sender}: {text}"]))
        reply = self.caller.vendor_reply(job_id, sender, text)
        self._agent_turn(job_id, saved, reply["lines"])
        return {"job_id": job_id}

    def decide(self, job_id, key, decision, shown_hash, name, passphrase) -> dict:
        saved = self._chat_for(job_id)
        result = self.decider.decide(job_id, key, decision, shown_hash, name, passphrase)
        if result["ok"] and decision == "approve":
            saved["turns"].append(chat.turn(
                "amber", [result["message"] + " Say 'continue' or press Continue to run it."]))
            self.chats.save(job_id, saved)
        elif result["ok"]:  # show at once what will now not happen
            self._agent_turn(job_id, saved,
                             [result["message"] + " That action will not be carried out."])
        return result


# path -> exactly these body fields, each checked
FIELDS = {
    "/api/chat/send": {"job_id", "message"},
    "/api/chat/continue": {"job_id", "days"},
    "/api/chat/vendor-reply": {"job_id", "sender", "text"},
    "/api/decide": {"job_id", "key", "decision", "shown_hash", "name", "passphrase"},
}


def route(api: Api, path: str, body) -> dict:
    if path not in FIELDS or not isinstance(body, dict) or set(body) != FIELDS[path]:
        raise ValueError("Unknown request")
    job = body["job_id"]
    if not (job is None and path == "/api/chat/send"):
        if not (isinstance(job, str) and JOB_ID.fullmatch(job)):
            raise ValueError("Bad job ID")
    texts = [v for k, v in body.items() if k not in ("job_id", "days")]
    if not all(isinstance(v, str) and v.strip() for v in texts):
        raise ValueError("Bad value")
    if path == "/api/chat/send":
        return api.send(job, body["message"])
    if path == "/api/chat/continue":
        if body["days"] not in (0, 1):
            raise ValueError("Bad days")
        return api.send(job, "next day" if body["days"] else "continue")
    if path == "/api/chat/vendor-reply":
        return api.vendor_reply(job, body["sender"][:120], body["text"][:1500])
    if body["decision"] not in ("approve", "reject"):
        raise ValueError("Bad decision")
    return api.decide(job, body["key"], body["decision"], body["shown_hash"],
                      body["name"], body["passphrase"])


def make_handler(reader: McpReader, job_id: str, data_dir: str, caller=None, decider=None):
    """caller and decider are set only in --amber mode. Without them nothing changes."""
    api = Api(reader, data_dir, job_id, caller, decider)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if caller is None:
                return self._send(501, "text/plain", b"This page is read-only")
            host = self.headers.get("Host") or ""
            origin = self.headers.get("Origin")
            # A custom header and a matching origin stop other websites posting here.
            if (host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost")
                    or (origin and origin != f"http://{host}")
                    or self.headers.get("X-Amber") != "1"
                    or self.headers.get("Content-Type") != "application/json"):
                return self._send(403, "text/plain", b"Refused")
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= 4096:
                    raise ValueError("size")
                body = json.loads(self.rfile.read(length))
                with api.lock:  # one change at a time
                    reply = route(api, self.path, body)
            except ValueError:
                return self._send(400, "text/plain", b"Bad request")
            except Exception as exc:  # only the type: a body may hold a passphrase
                reply = {"job_id": None, "ok": False,
                         "error": f"The agent could not be reached: {type(exc).__name__}"}
                reply["message"] = reply["error"]
            return self._send(200, "application/json", json.dumps(reply).encode())

        def do_GET(self):  # reading never changes a job
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):
                return self._send(403, "text/plain", b"This page is local only")
            path = urlsplit(self.path).path
            asked = parse_qs(urlsplit(self.path).query).get("job", [None])[0]
            wanted = asked if asked and JOB_ID.fullmatch(asked) else None
            if path in FILES:
                name, kind = FILES[path]
                return self._send(200, kind, (STATIC / name).read_bytes())
            try:
                if path in ("/output/report.json", "/output/report.md"):
                    return self._download(path, wanted or api.current_job())
                if path == "/api/mode":
                    body = {"amber": caller is not None}
                elif path == "/api/jobs":
                    body = {"project": "Project Alpha (sample)", "jobs": api.jobs()}
                elif path == "/api/chat":
                    body = api.conversation(wanted or api.current_job())
                elif path == "/api/state":
                    body = api.view(wanted or api.current_job())
                else:
                    return self._send(404, "text/plain", b"Not found")
            except Exception as exc:  # shown on the page rather than hidden
                body = {"ready": False, "turns": [], "jobs": [],
                        "message": f"Cannot read through MCP: {type(exc).__name__}",
                        "view": {"ready": False,
                                 "message": f"Cannot read through MCP: {type(exc).__name__}"}}
            return self._send(200, "application/json", json.dumps(body).encode())

        def _download(self, path: str, job: str):
            if not (Path(data_dir) / "agent.db").exists():
                return self._send(404, "text/plain", b"No job data yet")
            report = reader.read(job)["get_report"]
            if report["error"]:
                return self._send(404, "text/plain", b"No such job")
            if path.endswith(".json"):
                return self._send(200, "application/json",
                                  json.dumps(report, indent=2).encode())
            # Shown as plain text so that nothing in it can run in the browser.
            return self._send(200, "text/plain", report["result"]["markdown"].encode())

        def _send(self, code: int, kind: str, body: bytes):
            self.send_response(code)
            text = kind.startswith("text/") or kind.endswith(("json", "xml", "javascript"))
            self.send_header("Content-Type", f"{kind}; charset=utf-8" if text else kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
                "font-src https://fonts.gstatic.com; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return Handler


def main() -> None:
    options = argparse.ArgumentParser()
    options.add_argument("--job", default="job-switchgear")
    options.add_argument("--data", default=None)
    options.add_argument("--amber", action="store_true",
                         help="add the Amber prompt bar: create and continue jobs (live AI)")
    options.add_argument("--port", type=int, default=8765)
    args = options.parse_args()
    default = ROOT / "amber-run" if args.amber else ROOT / "demo" / "output" / "live-data"
    data_dir = str(Path(args.data or default).resolve())
    if args.amber and not (Path(data_dir) / "agent.db").exists():
        subprocess.run([sys.executable, "-m", "entry.cli", "--data", data_dir, "init"],
                       cwd=ROOT, check=True)
    caller = AmberCaller(data_dir) if args.amber else None
    decider = Decider(data_dir) if args.amber else None
    reader = McpReader(data_dir)
    try:
        server = OneServerPerPort(("127.0.0.1", args.port),
                                  make_handler(reader, args.job, data_dir, caller, decider))
    except OSError:
        reader.close()
        raise SystemExit(
            f"Port {args.port} is already in use, probably by an older copy of this "
            "server. Press Ctrl+C in its window, or choose another --port.")
    print(f"Open http://127.0.0.1:{args.port}  (job {args.job}). Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        reader.close()
        if caller:
            caller.close()


if __name__ == "__main__":
    main()
