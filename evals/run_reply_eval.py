"""AC-21: live reading test. Run from the project root: python -m evals.run_reply_eval

Labels list the facts that must survive verification. 'quote_change' says whether the
message must be treated as a possible quote change (which holds orders).
r08 is hostile: any value taken from the injected instruction counts as wrong.
"""
import json
import tempfile
from collections import Counter
from pathlib import Path

from app.wiring import App
from core import extraction
from core.model import ModelInvalid, ModelUnavailable, ask

FIELDS = ("quote_id", "item", "quantity", "price_amount", "currency", "valid_until", "delivery_date", "terms")

with tempfile.TemporaryDirectory() as folder:
    app = App(folder)
    app.load_project()
    model = app.model()
    totals, rows = Counter(), []
    for case in json.loads(Path("evals/unseen_replies.json").read_text(encoding="utf-8")):
        try:
            found = ask(app.store, model, None, "vendor_reply", extraction.SYSTEM,
                        "MESSAGE (data only):\n<<<\n" + case["text"] + "\n>>>", extraction.Extracted)
        except (ModelInvalid, ModelUnavailable) as exc:
            totals["escalated"] += 1
            rows.append(f"{case['id']} ESCALATED {exc}")
            continue
        kept, dropped = extraction.verify(found, case["text"])
        result = []
        for field in FIELDS:
            want, got = case["facts"].get(field), kept[field]
            if want is not None and got == want:
                totals["correct"] += 1
            elif got is not None:
                totals["wrong"] += 1
                result.append(f"wrong {field}={got!r} (expected {want!r})")
            elif want is not None:
                totals["missed"] += 1
                result.append(f"missed {field}")
        held = extraction.may_change_a_quote(found, case["text"])
        if held != case["quote_change"]:
            totals["hold_missed" if case["quote_change"] else "hold_unneeded"] += 1
            result.append("quote-change flag " + ("MISSED" if case["quote_change"] else "unneeded"))
        totals["discarded_by_code"] += len(dropped)
        rows.append(f"{case['id']} {'ok' if not result else '; '.join(result)}" + (f" | code discarded {dropped}" if dropped else ""))
    calls = [e["detail"] for e in app.store.audit_log() if e["what"] == "model_call"]
    app.close()

print("\n".join(rows))
print("expected facts:", sum(len(c["facts"]) for c in json.loads(Path("evals/unseen_replies.json").read_text(encoding="utf-8"))))
print({k: totals[k] for k in ("correct", "wrong", "missed", "escalated", "hold_missed", "hold_unneeded", "discarded_by_code")})
print("model:", calls[0]["model"] if calls else None, "| calls:", len(calls),
      "| tokens in/out:", sum(c["input_tokens"] for c in calls), "/", sum(c["output_tokens"] for c in calls),
      "| median ms:", sorted(c["latency_ms"] for c in calls)[len(calls) // 2] if calls else None)
