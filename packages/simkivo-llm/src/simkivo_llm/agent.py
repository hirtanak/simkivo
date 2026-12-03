"""Provider-agnostic tool-calling loop with an approval hook."""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import cache
from typing import Any

import jsonschema

from .base import LLMProvider, Message, ToolCall, ToolSpec, Usage


@cache
def _validator_for(schema_json: str) -> jsonschema.protocols.Validator:
    schema = json.loads(schema_json)
    return jsonschema.validators.validator_for(schema)(schema)


def _validator(schema: dict[str, Any]) -> jsonschema.protocols.Validator:
    return _validator_for(json.dumps(schema, sort_keys=True))


def argument_errors(spec: ToolSpec, arguments: dict[str, Any]) -> list[str]:
    """Schema violations of a tool call (local models do not enforce the schema themselves)."""
    errors = sorted(_validator(spec.parameters).iter_errors(arguments), key=str)
    return [f"{'/'.join(map(str, e.path)) or '(root)'}: {e.message}" for e in errors]

Handler = Callable[..., Any | Awaitable[Any]]
# Return False to reject a call (e.g. job submission needing user approval).
Approver = Callable[[ToolCall], bool | Awaitable[bool]]


@dataclass
class Tool:
    spec: ToolSpec
    handler: Handler
    needs_approval: bool = False


@dataclass
class AgentResult:
    messages: list[Message]
    usage: Usage = field(default_factory=Usage)
    steps: int = 0

    @property
    def text(self) -> str:
        return self.messages[-1].content if self.messages else ""


async def _maybe_await(v):
    return await v if inspect.isawaitable(v) else v


async def run_tools(
    provider: LLMProvider,
    messages: list[Message],
    tools: list[Tool],
    system: str | None = None,
    approve: Approver | None = None,
    max_steps: int = 10,
    **options: Any,
) -> AgentResult:
    by_name = {t.spec.name: t for t in tools}
    history = list(messages)
    usage = Usage()
    for step in range(1, max_steps + 1):
        resp = await provider.chat(history, tools=[t.spec for t in tools], system=system, **options)
        usage = usage + resp.usage
        history.append(resp.message)
        if not resp.message.tool_calls:
            return AgentResult(history, usage, step)
        for call in resp.message.tool_calls:
            history.append(await _execute(call, by_name, approve))
    history.append(Message(role="assistant", content=f"[stopped after {max_steps} steps]"))
    return AgentResult(history, usage, max_steps)


async def _execute(call: ToolCall, by_name: dict[str, Tool], approve: Approver | None) -> Message:
    def result(content: str) -> Message:
        return Message(role="tool", content=content, tool_call_id=call.id, name=call.name)

    tool = by_name.get(call.name)
    if tool is None:
        return result(f"error: unknown tool '{call.name}'")
    # Local models do not enforce the schema (e.g. ignore enums); reject and let the model retry.
    errors = argument_errors(tool.spec, call.arguments)
    if errors:
        return result(f"error: invalid arguments for {call.name}: {'; '.join(errors)}. Fix and call again.")
    if tool.needs_approval and approve is not None and not await _maybe_await(approve(call)):
        return result("error: the user rejected this action")
    try:
        out = await _maybe_await(tool.handler(**call.arguments))
    except Exception as e:  # noqa: BLE001 - report to the model so it can correct itself
        return result(f"error: {type(e).__name__}: {e}")
    return result(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str))
