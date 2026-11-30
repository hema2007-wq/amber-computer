"""Mock project system: owns the official schedule, purchase orders, submittals and
contract (AD-14). Kept in outside.db."""

import json
import sqlite3
from pathlib import Path


class MockProjectSystem:
    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS official (type TEXT, id TEXT, data TEXT, "
            "PRIMARY KEY (type, id))"
        )
        self.read_down = False

    def close(self) -> None:
        self.db.close()

    def seed(self, records: dict) -> None:
        for type_, items in records.items():
            for id_, data in items.items():
                self.db.execute("INSERT OR IGNORE INTO official VALUES (?,?,?)",
                                (type_, id_, json.dumps(data)))

    def update(self, type_: str, id_: str, changes: dict) -> None:
        """Only the scenario runner uses this: it plays the people who edit records."""
        row = self.db.execute("SELECT data FROM official WHERE type=? AND id=?",
                              (type_, id_)).fetchone()
        data = {**(json.loads(row[0]) if row else {}), **changes}
        self.db.execute("INSERT OR REPLACE INTO official VALUES (?,?,?)",
                        (type_, id_, json.dumps(data)))

    def read_all(self) -> dict:
        if self.read_down:
            raise ConnectionError("The project system cannot be read")
        out: dict = {}
        for type_, id_, data in self.db.execute("SELECT type, id, data FROM official"):
            out.setdefault(type_, {})[id_] = json.loads(data)
        return out
