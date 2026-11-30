"""Shared strict data formats (AD-12) and the fixed description of each effect."""

import hashlib
import json
import re
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


Text = Annotated[str, Field(min_length=1)]


class Money(Strict):
    amount: str
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]

    @field_validator("amount")
    @classmethod
    def exact_two_places(cls, value: str) -> str:
        if not re.fullmatch(r"\d+(\.\d{1,2})?", value):
            raise ValueError("amount must be a plain decimal string with at most 2 places")
        # One spelling per value, so equal amounts hash the same.
        return str(Decimal(value).quantize(Decimal("0.01")))


class EmailPayload(Strict):
    to: Text
    item: Text
    purpose: Text
    round: Annotated[int, Field(ge=1)]
    subject: Text
    body: Text
    preconditions: dict[str, str]


class OrderPayload(Strict):
    vendor_id: Text
    item: Text
    quantity: Annotated[int, Field(ge=1)]
    price: Money
    quote_id: Text
    order_revision: Annotated[int, Field(ge=1)]


class LogUpdatePayload(Strict):
    item: Text  # the submittal ID
    source_event_id: Text
    changes: dict[str, str]
    preconditions: dict[str, str]


class Kind(StrEnum):
    SEND_EMAIL = "send_email"
    PLACE_ORDER = "place_order"
    UPDATE_LOG = "update_log"


class Operation(Strict):
    payload: type[BaseModel]
    key_fields: tuple[str, ...]  # one action per job
    subject_fields: tuple[str, ...]  # one live action across all jobs
    material_fields: tuple[str, ...]  # what must differ after a rejection
    verify_fields: tuple[str, ...]  # what the read-back must match


OPERATIONS: dict[Kind, Operation] = {
    Kind.SEND_EMAIL: Operation(
        payload=EmailPayload,
        key_fields=("to", "item", "purpose", "round"),
        subject_fields=("to", "item", "purpose", "round"),
        material_fields=("to", "item", "purpose", "preconditions"),
        verify_fields=("to", "subject", "body"),
    ),
    Kind.PLACE_ORDER: Operation(
        payload=OrderPayload,
        key_fields=("item", "order_revision"),
        subject_fields=("item",),
        material_fields=("vendor_id", "item", "quantity", "price", "quote_id"),
        verify_fields=("vendor_id", "item", "quantity", "price"),
    ),
    Kind.UPDATE_LOG: Operation(
        payload=LogUpdatePayload,
        key_fields=("item", "source_event_id"),
        subject_fields=("item", "source_event_id"),
        material_fields=("item", "changes", "preconditions"),
        verify_fields=("item", "changes"),
    ),
}


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _normal(value):
    return " ".join(value.split()).casefold() if isinstance(value, str) else value


def _pick(payload: dict, fields) -> dict:
    return {f: payload[f] for f in fields}


def action_key(job_id: str, kind: Kind, payload: dict) -> str:
    """Built from business facts only, never from wording or dates (AD-10)."""
    identity = {k: _normal(v) for k, v in _pick(payload, OPERATIONS[kind].key_fields).items()}
    return digest([job_id, kind, identity])[:32]


def subject_key(kind: Kind, payload: dict) -> str:
    identity = {k: _normal(v) for k, v in _pick(payload, OPERATIONS[kind].subject_fields).items()}
    return digest([kind, identity])[:32]


def material_hash(kind: Kind, payload: dict) -> str:
    return digest(_pick(payload, OPERATIONS[kind].material_fields))
