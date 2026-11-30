"""Late submittals with the real model: python -m evals.live_submittal_job
Mocks in a throwaway folder; a TEST-ONLY passphrase."""
import secrets
import tempfile

from app.wiring import App

GOAL = ("Chase every submittal more than a week late, update the log as vendors reply, "
        "and tell me which ones put the schedule at risk.")
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    app = App(folder); app.load_project(); model = app.model()
    secret = secrets.token_urlsafe(18); app.auth.enrol("arun.engineer", secret)
    app.store.create_job("job-uc1", GOAL)

    def approve():
        done = []
        for a in app.ledger.with_status("proposed"):
            app.decisions.approve("arun.engineer", secret, a["key"], a["content_hash"])
            done.append((a["kind"].value, a["payload"]["item"]))
        return done

    app.advance(model=model)
    print("1 planned:", app.store.job_status("job-uc1"))
    print("2 approve:", approve())
    app.advance(model=model)
    print("3 sent:", [m["subject"] for m in app.mail.all()])
    replies = [("sales@volta.example", "We have attached submittal S-12 today."),
               ("quotes@ampere.example", "Sorry for the delay. We will send S-11 on 2026-12-09.")]
    for n, (sender, text) in enumerate(replies):
        app.store.add_event("simulator", f"reply-{n}", "job-uc1", "vendor_reply", {"sender": sender, "text": text})
    print("4 replies processed:", app.advance(model=model))
    for a in app.ledger.with_status("proposed"):
        print("   proposed", a["kind"].value, a["payload"]["item"], a["payload"].get("changes"))
    print("5 approve:", approve())
    app.advance(model=model); app.advance(model=model)
    log = app.projects.read_all()["submittal"]
    print("6 official log:", {k: {f: v[f] for f in ("status", "promised_date") if f in v} for k, v in sorted(log.items())})
    print("   statuses:", sorted((a["kind"].value, a["payload"]["item"], a["status"]) for a in app.ledger.with_status("verified", "verification_failed", "proposed", "approved", "unknown")))
    print("   risk:", [(r["id"], r["result"]) for r in app.store.record("results", "job-uc1").get("readiness:submittal", [])])
    print("   emails:", len(app.mail.all()), "| job:", app.store.job_status("job-uc1"))
    calls = [e["detail"] for e in app.store.audit_log() if e["what"] == "model_call"]
    print("model calls:", len(calls), "| tokens:", sum(c["input_tokens"] + c["output_tokens"] for c in calls))
    for e in app.store.audit_log():
        if e["what"] in ("model_reply_rejected", "needs_human", "event_failed", "model_call_failed"):
            print("  !", e["what"], str(e["detail"])[:200])
    app.close()
