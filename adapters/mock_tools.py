"""Mock outside systems, stored in outside.db, separate from the agent's state.

They deliberately do NOT remove duplicates, so any repeat by the agent is visible.
Writes are synchronous: once a lookup finds nothing, nothing can arrive later.
"""

import json
import sqlite3
from pathlib import Path

from core.contracts import Kind
from core.ports import Lookup, ToolRejected


class _MockSystem:
    kind: Kind
    table: str
    prefix: str
    supports_lookup = True
    prevents_duplicates = False
    absence_is_final = True

    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            f"CREATE TABLE IF NOT EXISTS {self.table} "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, body TEXT NOT NULL)"
        )
        # Fault switches used by tests and scenarios.
        self.fail_before_write = 0
        self.refuse = False
        self.lose_response = 0
        self.lookup_down = False
        self.read_down = False
        self.report_success_without_saving = False

    def close(self) -> None:
        self.db.close()

    def perform(self, key: str, payload: dict) -> str:
        if self.refuse:
            raise ToolRejected("Permission denied")
        if self.fail_before_write:
            self.fail_before_write -= 1
            raise TimeoutError("Timed out before the request was accepted")
        if self.report_success_without_saving:
            return f"{self.prefix}-0"
        cur = self.db.execute(
            f"INSERT INTO {self.table} (key, body) VALUES (?,?)", (key, json.dumps(payload))
        )
        if self.lose_response:
            self.lose_response -= 1
            raise TimeoutError("Accepted, but the response was lost")
        return f"{self.prefix}-{cur.lastrowid}"

    def lookup(self, key: str) -> Lookup:
        if self.lookup_down:
            raise ConnectionError("Search is unavailable")
        row = self.db.execute(
            f"SELECT id FROM {self.table} WHERE key=? ORDER BY id LIMIT 1", (key,)
        ).fetchone()
        if row:
            return Lookup(status="found", receipt=f"{self.prefix}-{row[0]}")
        return Lookup(status="absent")

    def read_back(self, receipt: str) -> dict | None:
        if self.read_down:
            raise ConnectionError("Reading is unavailable")
        row = self.db.execute(
            f"SELECT body FROM {self.table} WHERE id=?", (int(receipt.split("-")[1]),)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def live_conflict(self, payload: dict) -> str | None:
        return None

    def all(self) -> list[dict]:
        rows = self.db.execute(f"SELECT key, body FROM {self.table} ORDER BY id")
        return [{"key": key, **json.loads(body)} for key, body in rows]


class MockMailbox(_MockSystem):
    kind = Kind.SEND_EMAIL
    table = "sent_mail"
    prefix = "MSG"


class MockPOSystem(_MockSystem):
    kind = Kind.PLACE_ORDER
    table = "purchase_orders"
    prefix = "PO"

    def live_conflict(self, payload: dict) -> str | None:
        if self.read_down:
            raise ConnectionError("Reading is unavailable")
        if any(order["item"] == payload["item"] for order in self.all()):
            return "The order system already has an order for this item"
        return None
