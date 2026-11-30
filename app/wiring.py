import json
import os
from pathlib import Path
from typing import Callable

from adapters.groq_model import GroqModel
from adapters.mock_tools import MockMailbox, MockPOSystem
from adapters.project_system import MockProjectSystem
from adapters.submittal_log import MockSubmittalLog
from adapters.vendor_directory import MockVendorDirectory, VendorMasterFile
from core.auth import Authenticator, Person
from core.controller import advance, import_records
from core.decisions import Decisions
from core.ledger import Ledger
from core.policy import Policy
from core.recovery import ContactCheck
from core.setup import ProjectData, load_project
from core.store import Store

ROOT = Path(__file__).resolve().parent.parent


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _env(name: str) -> str:
    """From the environment, else the local ignored .env file."""
    if os.environ.get(name):
        return os.environ[name]
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, found, value = line.partition("=")
            if found and key.strip() == name:
                return value.strip().strip('"')
    return ""


class App:
    def __init__(
        self,
        folder: str | Path,
        checkpoint: Callable[[str], None] | None = None,
        config: str | Path = ROOT / "config",
    ):
        folder, config = Path(folder).resolve(), Path(config).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        agent_db = folder / "agent.db"
        self.store = Store(agent_db, checkpoint) if checkpoint else Store(agent_db)
        self.mail = MockMailbox(folder / "outside.db")
        self.orders = MockPOSystem(folder / "outside.db")
        self.projects = MockProjectSystem(folder / "outside.db")
        self.log_tool = MockSubmittalLog(folder / "outside.db", self.projects)

        people = [Person.model_validate_json(json.dumps(p), strict=True)
                  for p in json.loads(_read(config / "people.json"))]
        roles = json.loads(_read(config / "policy.json"))
        self.policy = Policy(self.store, people, roles)
        self.ledger = Ledger(self.store, [self.mail, self.orders, self.log_tool],
                             gate_checks=(self.policy.gate_check,))
        vendors = json.loads(_read(ROOT / "data" / "project.json"))["vendors"]
        self.directory = MockVendorDirectory(vendors)
        self.contacts = ContactCheck(
            self.store, self.directory,
            VendorMasterFile(ROOT / "data" / "vendor_master.csv"))
        self.ledger.contacts = self.contacts
        self.auth = Authenticator(people, folder / "passphrases.json")
        self.decisions = Decisions(self.ledger, self.auth, self.policy)

    def model(self) -> GroqModel:
        settings = json.loads(_read(ROOT / "config" / "model.json"))
        return GroqModel(_env("GROQ_API_KEY"), settings["model"])

    def load_project(self, path: str | Path = ROOT / "data" / "project.json") -> bool:
        data = ProjectData.model_validate_json(_read(Path(path)), strict=True)
        self.projects.seed(data.records)
        loaded = load_project(self.store, data)
        import_records(self.ledger, self.projects)
        return loaded

    def advance(self, days: int = 0, model=None) -> dict:
        return advance(self.ledger, days, model, self.projects)

    def close(self) -> None:
        self.store.close()
        self.mail.close()
        self.orders.close()
        self.projects.close()
        self.log_tool.close()
