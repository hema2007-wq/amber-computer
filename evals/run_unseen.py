"""Run once: python -m evals.run_unseen. No approvals are given."""
import json
import tempfile
from collections import Counter
from pathlib import Path

from app.wiring import App
from core import report

spec = json.loads(Path("evals/unseen_jobs.json").read_text(encoding="utf-8"))
for case in spec["jobs"]:
    with tempfile.TemporaryDirectory() as folder:
        app = App(folder)
        app.load_project()
        app.store.create_job(case["name"], case["goal"])
        app.advance(model=app.model())
        log = app.store.audit_log()
        plan = app.store.record("plan", case["name"])
        operations = [s["operation"] for s in plan["plan"]["steps"]] if plan else []
        waiting = app.ledger.with_status("proposed")
        actions = dict(Counter(a["kind"].value for a in waiting))
        checks = {
            "planned": bool(plan),
            "expected actions": actions == case["expected_actions"],
            "expected operations used": set(case["expected_operations"]) <= set(operations),
        }
        if "expected_recipients" in case:
            checks["expected recipients"] = sorted(a["payload"]["to"] for a in waiting) == case["expected_recipients"]
        print(f"\n=== {case['name']}: {'PASS' if all(checks.values()) else 'FAIL'} {checks}")
        print("  operations:", operations, "| actions:", actions)
        for e in log:
            if e["what"] in ("model_reply_rejected", "needs_human", "model_call_failed"):
                print("  !", e["what"], str(e["detail"].get("reason") or e["detail"].get("error"))[:250])
        for a in waiting:
            print("  draft:", a["payload"]["to"], "|", a["payload"]["subject"], "|", a["payload"]["body"][:200].replace("\n", " "))
        body = report.build(app.ledger, case["name"])
        print("  status:", body["result"]["status"], "| findings:", body["result"]["findings"][-2:])
        calls = [e["detail"] for e in log if e["what"] == "model_call"]
        print("  calls:", len(calls), "tokens:", sum(c["input_tokens"] + c["output_tokens"] for c in calls))
        app.close()
