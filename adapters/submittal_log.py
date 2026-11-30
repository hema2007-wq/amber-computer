"""Writes to the mock official submittal log, and reads the real row back."""

import json

from adapters.mock_tools import _MockSystem
from core.contracts import Kind
from core.ports import ToolRejected


class MockSubmittalLog(_MockSystem):
    kind = Kind.UPDATE_LOG
    table = "log_writes"
    prefix = "LOG"

    def __init__(self, path, projects):
        super().__init__(path)
        self.projects = projects
        # Fault: the write is accepted but the official row is not changed.
        self.drop_update = False

    def perform(self, key: str, payload: dict) -> str:
        if self.projects.read_all().get("submittal", {}).get(payload["item"]) is None:
            raise ToolRejected("No such submittal")
        # One database, one transaction: the write note and the row change together.
        lost, self.lose_response = self.lose_response, 0
        self.db.execute("BEGIN IMMEDIATE")
        try:
            receipt = super().perform(key, payload)
            if not self.drop_update and not self.report_success_without_saving:
                self._change_row(payload)
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            self.lose_response = lost
            raise
        if lost:
            self.lose_response = lost - 1
            raise TimeoutError("Accepted, but the response was lost")
        return receipt

    def _change_row(self, payload: dict) -> None:
        """Same connection as the write note, so both are saved or neither is."""
        row = self.db.execute("SELECT data FROM official WHERE type='submittal' AND id=?",
                              (payload["item"],)).fetchone()
        data = {**json.loads(row[0]), **payload["changes"]}
        self.db.execute("UPDATE official SET data=? WHERE type='submittal' AND id=?",
                        (json.dumps(data), payload["item"]))

    def read_back(self, receipt: str) -> dict | None:
        written = super().read_back(receipt)
        if written is None:
            return None
        row = self.projects.read_all().get("submittal", {}).get(written["item"], {})
        # What the official row says now, not what we asked for.
        return {"item": written["item"],
                "changes": {k: row.get(k) for k in written["changes"]}}

    def live_conflict(self, payload: dict) -> str | None:
        row = self.projects.read_all().get("submittal", {}).get(payload["item"])
        if row is None:
            return "The submittal is no longer in the official log"
        for path, expected in payload["preconditions"].items():
            if str(row.get(path.split("/")[2])) != expected:
                return "The official log row changed since this update was prepared"
        return None
