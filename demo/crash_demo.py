"""Kill Amber right after an email is sent, restart it, and count the emails.

    python -m demo.crash_demo

No AI model is used. Everything runs in a throwaway folder with mock systems and a
TEST-ONLY passphrase. The kill switch exists only in this demo script, which wires
it in; the app's own entry points have no such option.
"""

import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from app.wiring import App
from core.contracts import Kind

ROOT = Path(__file__).resolve().parent.parent
PERSON, JOB = "arun.engineer", "job-demo"
EMAIL = {
    "to": "sales@volta.example", "item": "SWGR-480V", "purpose": "ship_date", "round": 1,
    "subject": "Ship date for SWGR-480V",
    "body": "Please confirm the current ship date.", "preconditions": {},
}


def victim(folder: str) -> None:
    """The process that gets killed after the mail system accepts the email."""

    def kill_after_send(point: str) -> None:
        if point == "after_effect":
            print("   [email accepted by the mail system]")
            print("   [KILLED before Amber could save the result]", flush=True)
            os._exit(137)

    App(folder, kill_after_send).advance()


def show(app: App, key: str, label: str) -> None:
    status = app.ledger.get(key)["status"]
    print(f"{label}: action is '{status}', emails in the mailbox: {len(app.mail.all())}")


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        app = App(folder)
        app.load_project()
        passphrase = secrets.token_urlsafe(18)
        app.auth.enrol(PERSON, passphrase)
        app.store.create_job(JOB, "Ask Volta for the ship date")
        action = app.ledger.propose(JOB, Kind.SEND_EMAIL, EMAIL)
        app.decisions.approve(PERSON, passphrase, action["key"], action["content_hash"])
        print("1. A person approved one email.")
        show(app, action["key"], "   before")
        app.close()

        print("2. Amber runs.", flush=True)
        code = subprocess.run([sys.executable, "-m", "demo.crash_demo", folder],
                              cwd=ROOT).returncode
        print(f"   process exit code: {code}")

        app = App(folder)
        show(app, action["key"], "3. After the crash")
        print("4. Amber restarts. It looks the email up before doing anything.")
        app.advance()
        show(app, action["key"], "   after restart")
        app.advance()
        show(app, action["key"], "5. Run again")
        print("\nLog:")
        for entry in app.store.audit_log(JOB):
            if entry["what"] not in ("outside_check", "job_status"):
                found = entry["detail"].get("result", "")
                print(f"   {entry['what']} {found}".rstrip())
        passed = (code == 137 and len(app.mail.all()) == 1
                  and app.ledger.get(action["key"])["status"] == "verified")
        app.close()
    print("\nRESULT:", "PASS - one email, verified" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    if len(sys.argv) > 1:
        victim(sys.argv[1])
    else:
        raise SystemExit(main())
