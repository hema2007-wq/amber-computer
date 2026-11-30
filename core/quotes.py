"""Quote lifecycle (S2, FR-70 to FR-72).

received -> accepted (person) -> superseded
         -> dismissed (person)

Only quotes loaded at setup start as accepted. Holds are not stored: an order is
held while any received quote could change it, so only a person's decision on
that quote clears the hold.
"""

import json
from datetime import date

from core.contracts import Kind, Money, Strict, canonical, digest
from core.store import Store

RELEVANT = ("vendor_id", "item", "quantity", "price", "valid_until",
            "delivery_date", "terms")
REQUIRED = ("quote_id", "vendor_id", "item", "quantity", "price", "valid_until")


class QuoteError(Exception):
    pass


class Quote(Strict):
    quote_id: str | None = None
    vendor_id: str | None = None
    item: str | None = None
    quantity: int | None = None
    price: Money | None = None
    valid_until: str | None = None
    delivery_date: str | None = None
    terms: str | None = None
    stated_vendor: str | None = None
    stated_price: str | None = None
    text: str | None = None


def match_vendor(store: Store, stated: str | None) -> str | None:
    """Exact name or approved alias only. A near match is not a match."""
    if not stated:
        return None
    wanted = " ".join(stated.split()).casefold()
    found = [
        vendor_id
        for vendor_id, vendor in store.records("vendor").items()
        if wanted in {n.casefold() for n in (vendor["name"], *vendor.get("aliases", []))}
    ]
    return found[0] if len(found) == 1 else None


def rows(store: Store, status: str | None = None) -> list[dict]:
    sql = "SELECT * FROM quotes" + (" WHERE status=?" if status else "") + " ORDER BY ref"
    return [
        {**dict(r), "data": json.loads(r["data"])}
        for r in store.db.execute(sql, (status,) if status else ())
    ]


def get(store: Store, ref: int) -> dict:
    for row in rows(store):
        if row["ref"] == ref:
            return row
    raise QuoteError(f"No such quote: {ref}")


def accepted(store: Store, quote_id: str) -> dict | None:
    for row in rows(store, "accepted"):
        if row["data"]["quote_id"] == quote_id:
            return row["data"]
    return None


def insert(store: Store, quote: Quote, source: str, status: str) -> int:
    """Call inside a transaction."""
    data = quote.model_dump(mode="json")
    cur = store.db.execute(
        "INSERT INTO quotes (data, content_hash, source, status) VALUES (?,?,?,?)",
        (canonical(data), digest(data), source, status),
    )
    return cur.lastrowid


def holds(store: Store, order: dict) -> list[int]:
    """Received quotes that differ, or cannot be shown not to differ."""
    base = accepted(store, order["quote_id"])
    known_items = store.records("spec")
    held = []
    for row in rows(store, "received"):
        quote = row["data"]
        item = quote["item"] if quote["item"] in known_items else None
        if item is not None and item != order["item"]:
            continue
        if base is None or any(quote[f] != base[f] for f in RELEVANT):
            held.append(row["ref"])
    return held


def problems_accepting(store: Store, quote: dict) -> list[str]:
    found = [f"missing {f}" for f in REQUIRED if quote[f] is None]
    if found:
        return found
    if store.record("vendor", quote["vendor_id"]) is None:
        found.append("vendor is not in the vendor master")
    if store.record("spec", quote["item"]) is None:
        found.append("item is not in the project specification")
    if date.fromisoformat(quote["valid_until"]) < date.fromisoformat(store.setting("sim_date")):
        found.append("quote has expired")
    return found


def current_id(store: Store, quote_id: str) -> str:
    """If a person replaced this quote with a newer one, the newer quote's ID.

    Only an accepted quote for the same vendor and item counts, so only a person's
    acceptance can move an order to a different quote. The order still needs approval.
    """
    if accepted(store, quote_id):
        return quote_id
    old = next((r["data"] for r in rows(store, "superseded")
                if r["data"]["quote_id"] == quote_id), None)
    if old:
        for row in rows(store, "accepted"):
            if all(row["data"][f] == old[f] for f in ("vendor_id", "item")):
                return row["data"]["quote_id"]
    return quote_id


def build_order(store: Store, quote_id: str, order_revision: int = 1) -> dict:
    """The core builds orders from records. The model only names the quote."""
    quote = accepted(store, quote_id)
    if quote is None:
        raise QuoteError(f"No accepted quote {quote_id}")
    spec = store.record("spec", quote["item"])
    if spec is None or quote["quantity"] != spec["quantity"]:
        raise QuoteError("The quoted quantity does not match the project specification")
    return {
        "vendor_id": quote["vendor_id"], "item": quote["item"],
        "quantity": spec["quantity"], "price": quote["price"],
        "quote_id": quote_id, "order_revision": order_revision,
    }


def is_order(action: dict) -> bool:
    return action["kind"] == Kind.PLACE_ORDER
