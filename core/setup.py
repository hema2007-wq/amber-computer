"""Load trusted project data once. Events and MCP calls cannot change it (FR-68)."""

from core import quotes
from core.contracts import Strict
from core.store import Store


class Vendor(Strict):
    name: str
    email: str
    aliases: list[str] = []


class Spec(Strict):
    quantity: int


class ReadinessRule(Strict):
    days_field: str
    link_field: str
    target_type: str
    target_date_field: str
    done_status: str


class ProjectData(Strict):
    today: str
    vendors: dict[str, Vendor]
    specs: dict[str, Spec]
    accepted_quotes: list[quotes.Quote]
    records: dict[str, dict[str, dict]] = {}
    readiness_rules: dict[str, ReadinessRule] = {}


def load_project(store: Store, data: ProjectData) -> bool:
    """All or nothing. Returns False if the project was already loaded."""
    with store.transaction() as db:
        if store.setting("sim_date") is not None:
            return False
        db.execute("INSERT INTO settings (name, value) VALUES ('sim_date', ?)", (data.today,))
        for vendor_id, vendor in data.vendors.items():
            store.put_record("vendor", vendor_id, vendor.model_dump())
        for item, spec in data.specs.items():
            store.put_record("spec", item, spec.model_dump())
        for type_, rule in data.readiness_rules.items():
            store.put_record("readiness_rule", type_, rule.model_dump())
        for quote in data.accepted_quotes:
            quotes.insert(store, quote, "setup", "accepted")
        store.bump_version()
        store.audit(None, "project_loaded", vendors=list(data.vendors),
                    items=list(data.specs))
    return True
