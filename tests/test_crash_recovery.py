"""Kill a real process, restart, and count what actually reached the outside systems."""

import subprocess
import sys
from pathlib import Path

import pytest

from app.wiring import App
from core.contracts import Kind
from tests.scenario import CRASHED, drive, outside

ROOT = Path(__file__).resolve().parent.parent


def victim(folder, kind, point=None) -> int:
    args = [sys.executable, "-m", "tests.scenario", str(folder), kind]
    return subprocess.run(args + ([point] if point else []), cwd=ROOT, timeout=60).returncode


@pytest.mark.parametrize("kind", [Kind.SEND_EMAIL, Kind.PLACE_ORDER])
@pytest.mark.parametrize(
    "point", ["after_propose", "after_intent", "after_effect", "after_result"]
)
def test_exactly_one_effect_after_crash_and_restart(tmp_path, kind, point):
    assert victim(tmp_path, kind, point) == CRASHED
    app = App(tmp_path)
    try:
        sent_before_restart = len(outside(app, kind).all())
        approvals = drive(app, kind)
        assert len(outside(app, kind).all()) == 1
        assert len(app.ledger.with_status("verified")) == 1
        if point == "after_intent":
            # Nothing was sent, so a person is asked again. No automatic resend.
            assert sent_before_restart == 0 and approvals == 1
        if point in ("after_effect", "after_result"):
            assert sent_before_restart == 1 and approvals == 0
    finally:
        app.close()


@pytest.mark.parametrize("kind", [Kind.SEND_EMAIL, Kind.PLACE_ORDER])
def test_any_save_can_be_the_last(tmp_path, kind):
    """Fail before the Nth commit, for every N in a full run."""

    class Died(BaseException):
        pass

    for n in range(1, 40):
        folder = tmp_path / str(n)
        commits = 0

        def die_on_nth(name, n=n):
            nonlocal commits
            if name == "before_commit":
                commits += 1
                if commits == n:
                    raise Died

        crashed = False
        try:
            app = App(folder, die_on_nth)
            drive(app, kind)
        except Died:
            crashed = True
        app.close()

        restarted = App(folder)
        drive(restarted, kind)
        assert len(outside(restarted, kind).all()) == 1, f"commit {n}"
        assert len(restarted.ledger.with_status("verified")) == 1, f"commit {n}"
        restarted.close()
        if not crashed:
            assert n > 5
            return
    pytest.fail("never reached a run without a crash")
