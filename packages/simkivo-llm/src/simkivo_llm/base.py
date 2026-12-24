"""Provider-neutral chat types. Every backend converts to/from these."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal

Role = Literal["system", "user", "assistant", "tool"]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class Image:
    """A picture a tool returned (e.g. a mesh plot), sent to models that read images."""
    media_type: str  # image/png, image/jpeg
    data: bytes


@dataclass
class Message:
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    # for role == "tool"
    tool_call_id: str | None = None
    name: str | None = None
    # provider-native content of an assistant turn (e.g. Claude's blocks with thinking
    # signatures), replayed unchanged when the same provider continues the conversation
    raw: Any = None
    raw_provider: str | None = None
    # for role == "tool": pictures that belong to the result
    images: list[Image] = field(default_factory=list)


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema (type: object)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0  # included in input_tokens, like cache reads

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )


@dataclass
class ChatResponse:
    message: Message
    model: str
    usage: Usage = field(default_factory=Usage)
    stop_reason: str | None = None


@dataclass
class StreamEvent:
    """`text` deltas while generating, then one `done` event carrying the full response."""

    type: Literal["text", "done"]
    text: str = ""
    response: ChatResponse | None = None


@dataclass
class Pricing:
    """USD per 1M tokens. Local models are 0."""

    input: float = 0.0
    output: float = 0.0
    cache_read: float = 0.0
    cache_write: float | None = None  # None = same as input

    def cost(self, u: Usage) -> float:
        uncached = max(u.input_tokens - u.cache_read_tokens - u.cache_write_tokens, 0)
        write = self.input if self.cache_write is None else self.cache_write
        return (uncached * self.input + u.cache_read_tokens * self.cache_read
                + u.cache_write_tokens * write + u.output_tokens * self.output) / 1_000_000


class LLMError(RuntimeError):
    pass


class LLMProvider(ABC):
    name: str
    # True = sends conversations to a service outside the site (never allowed in offline mode)
    online: bool = False
    pricing: Pricing = Pricing()

    def __init__(self, model: str) -> None:
        self.model = model

    @abstractmethod
    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        system: str | None = None,
        **options: Any,
    ) -> ChatResponse: ...

    @abstractmethod
    def stream(
        self,
        messages: list[Message],
        tools: list[ToolSpec] | None = None,
        system: str | None = None,
        **options: Any,
    ) -> AsyncIterator[StreamEvent]: ...

    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None
