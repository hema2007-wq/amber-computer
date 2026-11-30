"""A scripted model for tests: returns prepared replies in order."""

import json

from core.model import ModelReply, ModelUnavailable


class ScriptedModel:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.on_call = None  # lets a test change the world while the model "thinks"

    def complete(self, system: str, user: str, name: str, schema: dict) -> ModelReply:
        self.prompts.append(user)
        if self.on_call:
            self.on_call()
        if not self.replies:
            raise ModelUnavailable("No scripted reply left")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return ModelReply(
            text=reply if isinstance(reply, str) else json.dumps(reply),
            model="scripted", input_tokens=0, output_tokens=0, latency_ms=0, replayed=True,
        )
