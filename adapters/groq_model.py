"""Groq with strict structured output. The API key is never logged or returned."""

import json
import time
import urllib.error
import urllib.request

from core.model import ModelReply, ModelUnavailable

URL = "https://api.groq.com/openai/v1/chat/completions"
MAX_WAIT_SECONDS = 65


class GroqModel:
    def __init__(self, api_key: str, model: str):
        self._key = api_key
        self.model = model

    def complete(self, system: str, user: str, name: str, schema: dict) -> ModelReply:
        if not self._key:
            raise ModelUnavailable("GROQ_API_KEY is not set")
        body = json.dumps({
            "model": self.model,
            "temperature": 0,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {
                "name": name, "strict": True, "schema": schema}},
        }).encode()
        for attempt in range(3):
            request = urllib.request.Request(URL, data=body, headers={
                "Authorization": f"Bearer {self._key}",
                "Content-Type": "application/json", "User-Agent": "amber-computer/0.1"})
            started = time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    data = json.load(response)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode(errors="replace")[:300].replace(self._key, "<key>")
                if exc.code == 429 or exc.code >= 500:
                    wait = _retry_after(exc.headers)
                    if attempt < 2 and wait <= MAX_WAIT_SECONDS:
                        time.sleep(wait)
                        continue
                raise ModelUnavailable(f"HTTP {exc.code}: {detail}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < 2:
                    time.sleep(1 if attempt == 0 else 4)
                    continue
                raise ModelUnavailable(type(exc).__name__) from None
            usage = data.get("usage", {})
            return ModelReply(
                text=data["choices"][0]["message"].get("content") or "",
                model=self.model,
                input_tokens=usage.get("prompt_tokens", 0),
                output_tokens=usage.get("completion_tokens", 0),
                latency_ms=int((time.monotonic() - started) * 1000),
            )
        raise ModelUnavailable("No reply")


def _retry_after(headers) -> float:
    try:
        return float(headers.get("retry-after", 4))
    except (TypeError, ValueError):
        return 4.0
