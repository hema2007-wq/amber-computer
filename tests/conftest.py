import pytest

from app.wiring import App
from tests.people import enrol
from tests.scenario import ensure_job


@pytest.fixture
def app(tmp_path):
    instance = App(tmp_path)
    instance.load_project()
    enrol(instance)
    ensure_job(instance)
    yield instance
    instance.close()
