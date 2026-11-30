"""One way to call a model (AD-13, S11). Every call is logged; code validates every reply."""

from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from core.contracts import Strict
from core.store import Store

MAX_REPAIRS = 2


class ModelUnavailable(Exception):
    """Rate limit, network or provider failure. Try again later."""


class ModelInvalid(Exception):
    """The reply stayed invalid after the allowed repairs."""


class ModelReply(Strict):
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    replayed: bool = False


class ModelPort(Protocol):
    def complete(self, system: str, user: str, name: str, schema: dict) -> ModelReply: ...


def strict_schema(model: type[BaseModel]) -> dict:
    """JSON schema in the form strict structured output expects."""

    def clean(node):
        if isinstance(node, dict):
            out = {k: clean(v) for k, v in node.items() if k not in ("title", "default")}
            if out.get("type") == "object":
                out["additionalProperties"] = False
                out["required"] = list(out.get("properties", {}))
            return out
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    return clean(model.model_json_schema())


T = TypeVar("T", bound=BaseModel)


def ask(
    store: Store, model: ModelPort, job_id: str | None, purpose: str,
    system: str, user: str, reply_type: type[T], check=None,
) -> T:
    """check(parsed) returns a reason to reject an otherwise well-formed reply."""
    schema = strict_schema(reply_type)
    problem = ""
    for attempt in range(1 + MAX_REPAIRS):
        prompt = user if not problem else (
            f"{user}\n\nYour previous reply was rejected: {problem}\nReply again."
        )
        try:
            reply = model.complete(system, prompt, purpose, schema)
        except ModelUnavailable as exc:
            store.log(job_id, "model_call_failed", purpose=purpose, error=str(exc))
            raise
        store.log(job_id, "model_call", purpose=purpose, attempt=attempt + 1,
                  **reply.model_dump(exclude={"text"}))
        try:
            parsed = reply_type.model_validate_json(reply.text, strict=True)
            problem = (check(parsed) if check else None) or ""
        except ValidationError as exc:
            problem = "; ".join(
                f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5]
            )
        if not problem:
            return parsed
        store.log(job_id, "model_reply_rejected", purpose=purpose, reason=problem,
                  reply=reply.text[:2000])
    raise ModelInvalid(problem)
