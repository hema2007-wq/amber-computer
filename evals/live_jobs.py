"""Plan three jobs with the real model. Run: python -m evals.live_jobs

No approvals are given, so nothing is sent or ordered. Shows what the model planned.
"""
import tempfile
from collections import Counter

from app.wiring import App

JOBS = {
    "switchgear": "Get the 480 V switchgear (SWGR-480V) for Project Alpha ordered from the selected quote Q-12 and keep its delivery on track for energization.",
    "submittals": "Chase every submittal more than a week late and tell me which ones put the schedule at risk.",
    "unfamiliar": "Find all purchase orders with delivery after the install date and flag them.",
}

for name, goal in JOBS.items():
    with tempfile.TemporaryDirectory() as folder:
        app = App(folder)
        app.load_project()
        if name == "unfamiliar":
            app.projects.update("purchase_order", "PO-7", {"item": "SWGR-480V", "delivery_date": "2027-03-09"})
        app.store.create_job(name, goal)
        app.advance(model=app.model())
        log = app.store.audit_log()
        plan = app.store.record("plan", name)
        calls = [e["detail"] for e in log if e["what"] == "model_call"]
        print(f"\n=== {name}: status={app.store.job_status(name)} calls={len(calls)} tokens={sum(c['input_tokens'] + c['output_tokens'] for c in calls)}")
        for e in log:
            if e["what"] in ("model_reply_rejected", "model_call_failed", "needs_human"):
                print("  !", e["what"], str(e["detail"].get("reason") or e["detail"].get("error"))[:300])
        if plan:
            for s in plan["plan"]["steps"]:
                print("  ", s["step_id"], s["operation"], {k: v for k, v in s.items() if v is not None and k not in ("step_id", "operation", "why", "body")})
            print("  done when:", plan["plan"]["done_criteria"])
        print("  proposed actions (not run):", dict(Counter(a["kind"].value for a in app.ledger.with_status("proposed"))),
              [a["payload"]["item"] for a in app.ledger.with_status("proposed")])
        results = app.store.record("results", name) or {}
        for key, value in results.items():
            if isinstance(value, dict) and "days_late" in value:
                print("  impact:", key, "days_late", value["days_late"], "cost", value["cost"])
            elif isinstance(value, list) and value and "result" in value[0]:
                print("  compare:", key, [(r["id"], r["result"]) for r in value])
        app.close()
