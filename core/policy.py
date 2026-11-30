"""Start checks and authority rules (AD-7, S4, S5). Plain code only."""

from datetime import date
from decimal import Decimal

from core import quotes
from core.auth import Person
from core.contracts import Kind
from core.ledger import LIVE
from core.store import Store


class Policy:
    def __init__(self, store: Store, people: list[Person], roles: dict[str, list[str]]):
        """roles maps a decision name to the roles allowed to make it. Unlisted: nobody."""
        self.store = store
        self.people = {p.name: p for p in people}
        self.roles = roles

    def may(self, name: str, decision: str) -> bool:
        person = self.people.get(name)
        return bool(person) and person.role in self.roles.get(decision, [])

    def authority_problem(self, name: str, action: dict) -> str | None:
        if not self.may(name, f"approve_{action['kind']}"):
            return f"{name} may not decide this kind of action"
        if quotes.is_order(action):
            price = action["payload"]["price"]
            limit = self.people[name].limit
            if limit is None or limit.currency != price["currency"]:
                return f"{name} has no spending limit in {price['currency']}"
            if Decimal(price["amount"]) > Decimal(limit.amount):
                return f"The amount is above {name}'s spending limit"
        return None

    def on_leave(self, name: str) -> bool:
        return self.store.record("leave", name) is not None

    def gate_check(self, db, action: dict) -> tuple[str, bool] | None:
        """Runs in the transaction that starts the action. (reason, voids_approval)."""
        problem = self.authority_problem(action["approved_by"], action)
        if problem:
            return (problem, True)
        return self.content_check(db, action)

    def content_check(self, db, action: dict) -> tuple[str, bool] | None:
        if quotes.is_order(action):
            return self._order(db, action)
        if action["kind"] == Kind.SEND_EMAIL:
            return self._email(action)
        if action["kind"] == Kind.UPDATE_LOG:
            return self._log_update(action)
        return ("No checks exist for this kind of action", False)

    def _email(self, action: dict) -> tuple[str, bool] | None:
        payload = action["payload"]
        emails = {v["email"] for v in self.store.records("vendor").values()}
        if payload["to"] not in emails:
            return ("The recipient is not in the vendor master", True)
        return self._unchanged(payload["preconditions"])

    def _log_update(self, action: dict) -> tuple[str, bool] | None:
        payload = action["payload"]
        if set(payload["changes"]) - {"status", "promised_date", "last_reply"}:
            return ("A reply may not change those fields", True)
        if payload["changes"].get("status") not in (None, "vendor_says_sent"):
            return ("A reply cannot set that status", True)
        return self._unchanged(payload["preconditions"])

    def _unchanged(self, preconditions: dict) -> tuple[str, bool] | None:
        for path, expected in preconditions.items():
            type_, id_, field = path.split("/")
            record = self.store.record(type_, id_)
            if record is None or str(record.get(field)) != expected:
                return (f"The record this relies on changed: {path}", True)
        return None

    def _order(self, db, action: dict) -> tuple[str, bool] | None:
        order = action["payload"]
        today = date.fromisoformat(self.store.setting("sim_date"))
        quote = quotes.accepted(self.store, order["quote_id"])
        if quote is None:
            return ("There is no accepted quote for this order", True)
        if date.fromisoformat(quote["valid_until"]) < today:
            return ("The quote has expired", True)
        if self.store.record("vendor", order["vendor_id"]) is None:
            return ("The vendor is not in the vendor master", True)
        if any(order[f] != quote[f] for f in ("vendor_id", "item", "price")):
            return ("The order does not match the accepted quote", True)
        spec = self.store.record("spec", order["item"])
        if spec is None or order["quantity"] != spec["quantity"]:
            return ("The quantity does not match the project specification", True)

        limits = self.store.constraints(action["job_id"])
        if "order_by" in limits and date.fromisoformat(limits["order_by"]) < today:
            return ("The order-by date has passed", True)
        if "budget" in limits:
            budget = limits["budget"]
            if budget["currency"] != order["price"]["currency"]:
                return ("The budget and the order use different currencies", True)
            marks = ",".join("?" * len(LIVE))
            committed = sum(
                (Decimal(r[0]) for r in db.execute(
                    "SELECT json_extract(payload, '$.price.amount') FROM actions "
                    f"WHERE job_id=? AND kind=? AND key!=? AND status IN ({marks})",
                    (action["job_id"], Kind.PLACE_ORDER, action["key"], *LIVE),
                )),
                Decimal(0),
            )
            if committed + Decimal(order["price"]["amount"]) > Decimal(budget["amount"]):
                return ("The order would exceed the job budget", True)

        held = quotes.holds(self.store, order)
        if held:
            refs = ", ".join(map(str, held))
            return (f"On hold until a person decides on received quote(s) {refs}", False)
        return None
