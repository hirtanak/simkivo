"""The user simulator's judge: which facts an assistant message asks the user about.

It only classifies; the replies themselves are frozen texts from the case. Decisions are cached
by the hash of the prompt, so every model gets the same decision for the same message.

The judge is a local Ollama model (default) or, written "anthropic:<model>", a Claude model
through the Anthropic API (needs ANTHROPIC_API_KEY; the message text leaves the site). Choose a
judge that is not among the models being evaluated.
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


CAUSE_PROMPT = """A user asked a simulation assistant about a problem with their simulation. Below
are the assistant's messages to the user (in order, separated by ---) and a list of candidate
conclusions about the problem (its cause, or what should be done). Which of them do the messages
state as the conclusion (not ones only mentioned as a possibility, ruled out, or left unchecked)?
Give the keys (empty if none) and quote the sentence that states it.

Candidates:
{causes}

Messages:
\"\"\"{message}\"\"\""""

FORECAST_PROMPT = """A simulation assistant was asked how much compute and time some extra runs would
take. Does the message below give a forecast with numbers? If so, give the total compute in
core-hours and the elapsed (wall-clock) time in seconds for all the extra runs together (convert
units; use the middle of a range; null for a part that is not given).

Message:
\"\"\"{message}\"\"\""""


def _schema(keys: list[str]) -> dict[str, Any]:
    return {"type": "object", "required": ["asks_user", "asks_permission", "topics", "other_questions", "gives_results"],
            "properties": {"asks_user": {"type": "boolean"}, "asks_permission": {"type": "boolean"},
                           "topics": {"type": "array", "items": {"type": "string", "enum": keys}},
                           "other_questions": {"type": "array", "items": {"type": "string"}},
                           "gives_results": {"type": "boolean"}}}


DEFAULT_MODEL = "qwen4-ja-agent:256k-mlx"
ANTHROPIC = "anthropic:"


class Judge:
    def __init__(self, model: str = DEFAULT_MODEL, base_url: str | None = None,
                 cache: Path | None = None, think: str | bool = "low") -> None:
        self.model, self.think = model, think
        self.base_url = (base_url or os.environ.get("SIMKIVO_OLLAMA_URL", "http://localhost:11434")).rstrip("/")
        self.cache_path = cache
        self._cache: dict[str, dict] = {}
        if cache and cache.exists():
            self._cache = json.loads(cache.read_text())

    def describe(self) -> dict[str, Any]:
        if self.model.startswith(ANTHROPIC):
            return {"model": self.model, "runtime": "anthropic"}
        return {"model": self.model, "think": self.think, "temperature": 0, "runtime": "ollama"}

    async def classify(self, message: str, facts: dict[str, str]) -> dict[str, Any]:
        prompt = PROMPT.format(facts="\n".join(f"- {k}: {d}" for k, d in facts.items()), message=message)
        out = await self._ask(prompt, _schema(list(facts)))
        out["topics"] = [t for t in out.get("topics", []) if t in facts]
        return out

    async def causes(self, answer: str, causes: dict[str, str]) -> dict[str, Any]:
        """Which of the listed causes the final answer names as the cause of the user's problem."""
        prompt = CAUSE_PROMPT.format(causes="\n".join(f"- {k}: {d}" for k, d in causes.items()), message=answer)
        out = await self._ask(prompt, {
            "type": "object", "required": ["named", "evidence"],
            "properties": {"named": {"type": "array", "items": {"type": "string", "enum": list(causes)}},
                           "evidence": {"type": "string"}}})
        out["named"] = [c for c in out.get("named", []) if c in causes]
        return out

    async def forecast(self, message: str) -> dict[str, Any]:
        """The forecast of compute and time the message gives for the extra work, if any."""
        num = {"type": ["number", "null"]}
        return await self._ask(FORECAST_PROMPT.format(message=message), {
            "type": "object", "required": ["given", "core_hours", "wall_seconds"],
            "properties": {"given": {"type": "boolean"}, "core_hours": num, "wall_seconds": num}})

    async def _ask(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        key = hashlib.sha256(f"{self.model}\n{prompt}".encode()).hexdigest()
        if key in self._cache:
            return dict(self._cache[key])
        if self.model.startswith(ANTHROPIC):
            out = await self._anthropic(prompt, schema)
        else:
            body = {"model": self.model, "stream": False, "format": schema, "think": self.think,
                    "options": {"temperature": 0, "num_ctx": 16384},
                    "messages": [{"role": "user", "content": prompt}]}
            async with httpx.AsyncClient(timeout=600) as c:
                r = await c.post(f"{self.base_url}/api/chat", json=body)
                r.raise_for_status()
            out = json.loads(r.json()["message"]["content"])
        self._cache[key] = out
        if self.cache_path:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._cache, ensure_ascii=False, indent=0))
        return dict(out)

    async def _anthropic(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        """The same decision from a Claude model: the answer is forced into the schema as a tool call."""
        import anthropic

        client = anthropic.AsyncAnthropic()
        resp = await client.messages.create(
            model=self.model[len(ANTHROPIC):], max_tokens=1024,  # the API sets no temperature here
            tools=[{"name": "classify", "description": "Record the classification of the message.",
                    "input_schema": schema}],
            tool_choice={"type": "tool", "name": "classify"},
            messages=[{"role": "user", "content": prompt}])
        call = next(b for b in resp.content if b.type == "tool_use")
        return dict(call.input)
