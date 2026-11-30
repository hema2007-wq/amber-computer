"""One fixed risk level per operation (PRD section 19).

Defined in code, so neither the model nor a configuration file can lower a level.
There is no four-factor scoring. Anything not listed counts as HIGH.
"""

LOW, HIGH, CRITICAL = "LOW", "HIGH", "CRITICAL"

LEVELS = {
    # reads, calculations and drafts
    "list_records": LOW, "compare_dates": LOW, "find_overdue": LOW,
    "run_impact": LOW, "draft_email": LOW,
    # outside or official-record effects
    "send_email": HIGH, "chase_by_email": HIGH, "update_log": HIGH,
    "place_order": CRITICAL,
    # not built in Round 1; their levels are fixed in advance
    "update_po": CRITICAL, "cancel_order": CRITICAL, "delete_record": CRITICAL,
}


def level(operation: str) -> str:
    return LEVELS.get(operation, HIGH)
