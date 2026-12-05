"""The user simulator's judge: which facts an assistant message asks the user about.

It only classifies; the replies themselves are frozen texts from the case. Decisions are cached
by the hash of the prompt, so every model gets the same decision for the same message.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import httpx

PROMPT = """You read one message that a simulation assistant wrote to its user. Decide:
- asks_user: does the message ask the user a question or ask them to provide/confirm something
  before the assistant can continue (not a rhetorical question, not an offer of further help
  after results were given)?
- asks_permission: does it only ask for permission to proceed ("shall I run it?") without
  asking for any missing information?
- topics: which of the facts below the message asks the user about (keys; empty if none).
- other_questions: other things it asks about, in a few words each.
- gives_results: does it report simulation results (numbers from a finished run)?

Facts:
{facts}

Message:
\"\"\"{message}\"\"\""""


def _schema(keys: list[str]) -> dict[str, Any]:
    return {"type": "object", "required": ["asks_user", "asks_permission", "topics", "other_questions", "gives_results"],
            "properties": {"asks_user": {"type": "boolean"}, "asks_permission": {"type": "boolean"},
                           "topics": {"type": "array", "items": {"type": "string", "enum": keys}},
                           "other_questions": {"type": "array", "items": {"type": "string"}},
                           "gives_results": {"type": "boolean"}}}


class Judge:
    def __init__(self, model: str = "gpt-oss:120b", base_url: str | None = None,
                 cache: Path | None = None, think: str | bool = "low") -> None:
        self.model, self.think = model, think
        self.base_url = (base_url or os.environ.get("SIMKIVO_OLLAMA_URL", "http://localhost:11434")).rstrip("/")
        self.cache_path = cache
        self._cache: dict[str, dict] = {}
        if cache and cache.exists():
            self._cache = json.loads(cache.read_text())

    def describe(self) -> dict[str, Any]:
        return {"model": self.model, "think": self.think, "temperature": 0, "runtime": "ollama"}

    async def classify(self, message: str, facts: dict[str, str]) -> dict[str, Any]:
        keys = list(facts)
        prompt = PROMPT.format(facts="\n".join(f"- {k}: {d}" for k, d in facts.items()), message=message)
        key = hashlib.sha256(f"{self.model}\n{prompt}".encode()).hexdigest()
        if key in self._cache:
            return self._cache[key]
        body = {"model": self.model, "stream": False, "format": _schema(keys), "think": self.think,
                "options": {"temperature": 0, "num_ctx": 16384},
                "messages": [{"role": "user", "content": prompt}]}
        async with httpx.AsyncClient(timeout=600) as c:
            r = await c.post(f"{self.base_url}/api/chat", json=body)
            r.raise_for_status()
        out = json.loads(r.json()["message"]["content"])
        out["topics"] = [t for t in out.get("topics", []) if t in facts]
        self._cache[key] = out
        if self.cache_path:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False, indent=0))
        return out
