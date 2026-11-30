"""AC-22: measured calls, tokens and time per job: python -m evals.job_timings
Late submittals runs to completion (test-only passphrase, mocks). The unfamiliar job needs no approval."""
import secrets
import tempfile
import time

from app.wiring import App

JOBS = {
    "late_submittals": "Chase every submittal more than a week late, update the log as vendors reply, and tell me which ones put the schedule at risk.",
    "unfamiliar_po_check": "Find all purchase orders with delivery after the install date and flag them.",
}
for name, goal in JOBS.items():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        app = App(folder); app.load_project(); model = app.model()
        secret = secrets.token_urlsafe(18); app.auth.enrol("arun.engineer", secret)
        if name == "unfamiliar_po_check":
            app.projects.update("purchase_order", "PO-7", {"item": "SWGR-480V", "delivery_date": "2027-03-09"})
        app.store.create_job(name, goal)
        started = time.monotonic()

        def approve():
            for a in app.ledger.with_status("proposed"):
                app.decisions.approve("arun.engineer", secret, a["key"], a["content_hash"])

        app.advance(model=model); approve(); app.advance(model=model)
        if name == "late_submittals":
            for n, (sender, text) in enumerate([("sales@volta.example", "We have attached submittal S-12 today."),
                    ("quotes@ampere.example", "Sorry for the delay. We will send S-11 on 2026-12-09.")]):
                app.store.add_event("simulator", f"r{n}", name, "vendor_reply", {"sender": sender, "text": text})
            app.advance(model=model); approve(); app.advance(model=model)
        seconds = time.monotonic() - started
        log = app.store.audit_log()
        calls = [e["detail"] for e in log if e["what"] == "model_call"]
        flagged = [(r["id"], r["result"]) for v in (app.store.record("results", name) or {}).values()
                   if isinstance(v, list) for r in v if r.get("result") in ("at_risk", "cannot_determine")]
        print(f"{name}: status={app.store.job_status(name)} seconds={seconds:.1f} calls={len(calls)} "
              f"in={sum(c['input_tokens'] for c in calls)} out={sum(c['output_tokens'] for c in calls)} "
              f"model={sorted({c['model'] for c in calls})} emails={len(app.mail.all())} verified={len(app.ledger.with_status('verified'))} flagged={flagged}")
        app.close()
