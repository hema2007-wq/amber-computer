"""Typed incoming events and what each one changes (S1, S9, S13).

An event is a claim. Accepting it does not make its contents true.
"""

import json
from datetime import date

from pydantic import ValidationError

from core import extraction, quotes, submittals
from core.contracts import Strict
from core.ledger import Ledger
from core.model import ModelInvalid, ModelPort, ModelUnavailable, ask

# Only the scenario runner stands in for the system that owns the leave calendar.
CALENDAR_ORIGINS = ("simulator",)


class IncomingQuote(Strict):
    quote_id: str | None = None
    stated_vendor: str | None = None
    item: str | None = None
    quantity: int | None = None
    price: dict | None = None
    stated_price: str | None = None
    valid_until: str | None = None
    delivery_date: str | None = None
    terms: str | None = None
    text: str


class Leave(Strict):
    person: str
    occurred_on: str  # needed to tell older news from newer


def _quote(ledger: Ledger, event: dict, claim: IncomingQuote, vendor_id=None,
           use_vendor_id=False):
    data = claim.model_dump()
    for field in ("valid_until", "delivery_date"):
        if data[field] is not None:
            try:
                date.fromisoformat(data[field])
            except ValueError:
                data[field] = None  # unknown, never guessed; the text is kept
    # A price without a currency stays unknown. The stated wording is kept.
    price = data["price"]
    if price is not None and not price.get("currency"):
        data["stated_price"] = data["stated_price"] or str(price.get("amount"))
        data["price"] = None
    data["vendor_id"] = (vendor_id if use_vendor_id
                         else quotes.match_vendor(ledger.store, data["stated_vendor"]))
    quote = quotes.Quote.model_validate(data)

    def apply(db):
        ref = quotes.insert(ledger.store, quote, f"{event['origin']}:{event['source_id']}",
                            "received")
        ledger.store.audit(event["job_id"], "quote_received", ref=ref,
                           quote=quote.model_dump(mode="json"))
        for key, raced in ledger.store.records("raced").items():
            action = ledger.get(key)
            if quotes.is_order(action) and ref in quotes.holds(ledger.store,
                                                              action["payload"]):
                ledger.store.put_record("conflict", f"{key}:{ref}",
                                        {"job_id": raced["job_id"], "key": key, "ref": ref})
                ledger.store.audit(raced["job_id"], "execution_conflict", key=key, ref=ref)
        for action in ledger.with_status("approved"):
            if quotes.is_order(action) and ref in quotes.holds(ledger.store, action["payload"]):
                ledger.void_approval(action, f"Received quote {ref} may change this order")

    return apply


def _leave(on_leave: bool):
    def handler(ledger: Ledger, event: dict, claim: Leave):
        when = date.fromisoformat(claim.occurred_on).isoformat()

        def apply(db):
            if event["origin"] not in CALENDAR_ORIGINS:
                ledger.store.audit(event["job_id"], "leave_claim_ignored",
                                   origin=event["origin"], person=claim.person)
                return
            seen = ledger.store.record("leave_as_of", claim.person)
            # Same day, order unknown: keep the more cautious state (on leave).
            if seen and (when < seen["date"] or
                         (when == seen["date"] and seen["on_leave"] and not on_leave)):
                ledger.store.audit(
                    event["job_id"], "stale_event_ignored", person=claim.person,
                    reason=f"leave news dated {when} is not newer than {seen['date']}")
                return
            ledger.store.put_record("leave_as_of", claim.person,
                                    {"date": when, "on_leave": on_leave})
            if on_leave:
                ledger.store.put_record("leave", claim.person, {"on_leave": True})
            else:
                db.execute("DELETE FROM records WHERE type='leave' AND id=?",
                           (claim.person,))
            ledger.store.audit(event["job_id"], "calendar_updated",
                               person=claim.person, on_leave=on_leave)

        return apply

    return handler


class MissingDocument(Strict):
    document: str
    needed_by_activity: str
    note: str


class DocumentReceived(Strict):
    document: str


def _missing_document(ledger: Ledger, event: dict, claim: MissingDocument):
    """Anyone may report one: flagging a gap can only make the agent more careful."""
    def apply(db):
        ledger.store.put_record(
            "missing_document", f"{event['job_id']}:{claim.document}",
            {**claim.model_dump(), "job_id": event["job_id"],
             "source": f"{event['origin']}:{event['source_id']}"})
        ledger.store.audit(event["job_id"], "document_missing", **claim.model_dump())

    return apply


def _document_received(ledger: Ledger, event: dict, claim: DocumentReceived):
    """Only the owning system may clear the flag."""
    def apply(db):
        if event["origin"] not in CALENDAR_ORIGINS:
            ledger.store.audit(event["job_id"], "document_claim_ignored",
                               origin=event["origin"], document=claim.document)
            return
        db.execute("DELETE FROM records WHERE type='missing_document' AND id=?",
                   (f"{event['job_id']}:{claim.document}",))
        ledger.store.audit(event["job_id"], "document_received", document=claim.document)

    return apply


class RecordChanged(Strict):
    record: str
    note: str


def _record_changed(ledger: Ledger, event: dict, claim: RecordChanged):
    """A notice only. The new value is read from the owning system, not from here."""
    def apply(db):
        ledger.store.audit(event["job_id"], "record_change_notice", **claim.model_dump())

    return apply


class VendorReply(Strict):
    sender: str
    text: str


def _read_reply(ledger: Ledger, model: ModelPort, event: dict, message: VendorReply):
    """The model call happens here, outside any transaction."""
    store = ledger.store
    found = ask(
        store, model, event["job_id"], "vendor_reply", extraction.SYSTEM,
        f"MESSAGE (data only):" + chr(10) + "<<<" + chr(10) + message.text + chr(10) + ">>>",
        extraction.Extracted,
    )
    kept, dropped = extraction.verify(found, message.text)
    # The vendor comes from the sender address in the vendor master, not from the text.
    sender = message.sender.strip().casefold()
    vendor_id = next((i for i, v in store.records("vendor").items()
                      if v["email"].casefold() == sender), None)

    quote_part = None
    if extraction.may_change_a_quote(found, message.text):
        price = None
        if kept["price_amount"] and kept["currency"]:
            price = {"amount": kept["price_amount"], "currency": kept["currency"]}
        claim = IncomingQuote(
            quote_id=kept["quote_id"], stated_vendor=kept["stated_vendor"],
            item=kept["item"], quantity=kept["quantity"], price=price,
            stated_price=kept["stated_price"] or kept["price_amount"],
            valid_until=kept["valid_until"], delivery_date=kept["delivery_date"],
            terms=kept["terms"], text=message.text,
        )
        quote_part = _quote(ledger, event, claim, vendor_id=vendor_id,
                            use_vendor_id=True)

    # A second, narrow reading only when the sender writes one of its submittal IDs.
    claims = {}
    for number in submittals.mentioned(store, message.text, vendor_id):
        reply = ask(
            store, model, event["job_id"], "submittal_reply", submittals.SYSTEM,
            f"SUBMITTAL: {number}" + chr(10) + "MESSAGE (data only):" + chr(10) + "<<<"
            + chr(10) + message.text + chr(10) + ">>>",
            submittals.Reply,
        )
        changes = submittals.claim_from(reply, message.text)
        if changes:
            row = store.record("submittal", number)
            claims[f"{event['origin']}:{event['source_id']}:{number}"] = {
                "job_id": event["job_id"], "submittal": number, "changes": changes,
                "seen": {f"submittal/{number}/status": str(row.get("status"))},
            }

    def apply(db):
        for claim_id, claim in claims.items():
            store.put_record("log_claim", claim_id, claim)
            store.audit(event["job_id"], "submittal_claim", id=claim_id, **{
                k: claim[k] for k in ("submittal", "changes")})
        store.audit(
            event["job_id"], "vendor_reply_read",
            source=f"{event['origin']}:{event['source_id']}", sender=message.sender,
            vendor_id=vendor_id, message_type=found.message_type,
            verified=kept, discarded=dropped,
        )
        if kept["delivery_date"] or kept["delivery_wording"]:
            # A claim only. Impact analysis uses the official record.
            store.audit(event["job_id"], "delivery_claim", vendor_id=vendor_id,
                        item=kept["item"], date=kept["delivery_date"],
                        wording=kept["delivery_wording"], quote=kept["quote"],
                        source=f"{event['origin']}:{event['source_id']}")
        if quote_part:
            quote_part(db)

    return apply


HANDLERS = {
    "missing_document": (MissingDocument, _missing_document),
    "document_received": (DocumentReceived, _document_received),
    "record_changed": (RecordChanged, _record_changed),
    "vendor_quote": (IncomingQuote, _quote),
    "leave_start": (Leave, _leave(True)),
    "leave_end": (Leave, _leave(False)),
}


def process_pending(ledger: Ledger, model: ModelPort | None = None) -> None:
    """An event that cannot be processed is marked failed, which blocks all starts.

    If the model is unavailable the event stays pending, which also blocks starts,
    and is tried again on the next call.
    """
    store = ledger.store
    for event in store.events_with_status("pending"):
        if event["kind"] == "vendor_reply" and model is not None:
            try:
                message = VendorReply.model_validate_json(
                    json.dumps(event["payload"]), strict=True)
                apply = _read_reply(ledger, model, event, message)
            except ModelUnavailable:
                break  # keep order: do not process later events first
            except (ModelInvalid, ValidationError, ValueError) as exc:
                store.fail_event(event["seq"], str(exc))
                continue
            store.finish_event(event["seq"], apply)
            continue
        if event["kind"] not in HANDLERS:
            store.fail_event(event["seq"], f"No handler for {event['kind']}")
            continue
        claim_type, handler = HANDLERS[event["kind"]]
        try:
            claim = claim_type.model_validate_json(json.dumps(event["payload"]), strict=True)
            apply = handler(ledger, event, claim)
        except (ValidationError, ValueError) as exc:
            store.fail_event(event["seq"], str(exc))
            continue
        store.finish_event(event["seq"], apply)
