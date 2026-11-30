"""Mock vendor directory service, and the approved fallback file."""

import csv
from pathlib import Path


class MockVendorDirectory:
    """Stands in for a vendor lookup service. Built from the project file."""

    name = "vendor_lookup"

    def __init__(self, project_file: dict):
        self.entries = {k: {"email": v["email"]} for k, v in project_file.items()}
        self.fail_with: Exception | None = None
        self.failures_left = 0

    def find(self, vendor_id: str) -> dict | None:
        if self.fail_with and self.failures_left:
            self.failures_left -= 1
            raise self.fail_with
        return self.entries.get(vendor_id)

    def disable(self) -> None:
        self.fail_with, self.failures_left = ConnectionError("Service is down"), 10**9


class VendorMasterFile:
    """vendor_master.csv: vendor_id, email, as_of."""

    name = "vendor_master.csv"

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def find(self, vendor_id: str) -> dict | None:
        with self.path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                if row["vendor_id"] == vendor_id:
                    return {"email": row["email"], "as_of": row["as_of"]}
        return None
