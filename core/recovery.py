"""Vendor contact lookup with one approved fallback (FR-44, FR-45, FR-63).

The lookup only CONFIRMS a contact. The recipient always comes from the trusted
vendor master loaded at setup; no lookup result can change it.
"""

import time
from datetime import date
from typing import Callable, Protocol

from core.store import Store

MAX_AGE_DAYS = 30  # assumption A3
RETRY_WAITS = (1, 4)  # assumption A2; only this read is retried


class VendorDirectory(Protocol):
    name: str

    def find(self, vendor_id: str) -> dict | None:
        """{'email': ..., 'as_of': ... optional} or None if it has no entry."""


class ContactUnconfirmed(Exception):
    """A person has to sort this out; the email is not prepared."""


def _category(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "transient"
    if isinstance(exc, PermissionError):
        return "permission_denied"
    if isinstance(exc, ValueError):
        return "wrong_result"
    return "tool_unavailable"


class ContactCheck:
    def __init__(
        self, store: Store, primary: VendorDirectory,
        fallback: VendorDirectory | None, sleep: Callable[[float], None] = time.sleep,
    ):
        self.store, self.primary, self.fallback, self.sleep = store, primary, fallback, sleep

    def _read(self, job_id, source: VendorDirectory, vendor_id: str):
        """(entry, failure category). Only transient failures are retried."""
        for attempt in range(1 + len(RETRY_WAITS)):
            try:
                entry = source.find(vendor_id)
            except Exception as exc:
                category = _category(exc)
                self.store.log(job_id, "lookup_vendor_failed", tool=source.name,
                               vendor_id=vendor_id, category=category,
                               cause=str(exc), attempt=attempt + 1)
                if category == "transient" and attempt < len(RETRY_WAITS):
                    self.sleep(RETRY_WAITS[attempt])
                    continue
                return None, category
            self.store.log(job_id, "lookup_vendor", tool=source.name,
                           vendor_id=vendor_id, found=entry is not None)
            return entry, None if entry else "data_missing"
        return None, "transient"

    def confirm(self, job_id: str, vendor_id: str) -> str:
        """Returns the trusted email address, or raises ContactUnconfirmed."""
        trusted = self.store.record("vendor", vendor_id)["email"]
        entry, failure = self._read(job_id, self.primary, vendor_id)
        used = self.primary
        if failure:
            if self.fallback is None:
                self._escalate(job_id, vendor_id, f"{failure}; no approved fallback")
            self.store.log(job_id, "recovery_using_fallback", vendor_id=vendor_id,
                           from_tool=self.primary.name, to_tool=self.fallback.name,
                           category=failure)
            used = self.fallback
            entry, failure = self._read(job_id, used, vendor_id)
            if failure:
                self._escalate(job_id, vendor_id, f"the fallback also failed: {failure}")
            as_of = entry.get("as_of")
            today = date.fromisoformat(self.store.setting("sim_date"))
            if not as_of or (today - date.fromisoformat(as_of)).days > MAX_AGE_DAYS:
                self._escalate(job_id, vendor_id,
                               f"fallback data is stale or undated (as of {as_of})")
        if entry["email"].casefold() != trusted.casefold():
            self._escalate(job_id, vendor_id,
                           f"{used.name} disagrees with the trusted vendor master")
        return trusted

    def _escalate(self, job_id: str, vendor_id: str, reason: str):
        self.store.log(job_id, "lookup_vendor_escalated", vendor_id=vendor_id,
                       reason=reason)
        raise ContactUnconfirmed(f"Contact for {vendor_id} not confirmed: {reason}")
