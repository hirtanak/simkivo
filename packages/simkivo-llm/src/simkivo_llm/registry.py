"""Build a provider from config. New backends register here; callers never import them directly.

Online and offline providers are kept apart by `SIMKIVO_LLM_MODE`:

- `offline` (default): local providers only (Ollama). An online provider (the Claude or OpenAI API) is
  never constructed, and its SDK is never imported, so no conversation leaves the site.
- `online`: online providers only (Claude, OpenAI, Sakana).
- `hybrid`: both; each chat chooses one when it is created.

The check happens in `create_provider`, the only way to get a provider, so a stored chat that
names an online provider cannot run while the server is offline.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from .base import LLMError, LLMProvider

Factory = Callable[[dict[str, Any]], LLMProvider]
Mode = Literal["offline", "online", "hybrid"]
MODES: tuple[Mode, ...] = ("offline", "online", "hybrid")


@dataclass(frozen=True)
class Kind:
    factory: Factory
    online: bool


_KINDS: dict[str, Kind] = {}


class ModeError(LLMError):
    """The provider is not allowed in the current LLM mode."""


def register(kind: str, online: bool = False) -> Callable[[Factory], Factory]:
    def deco(f: Factory) -> Factory:
        _KINDS[kind] = Kind(f, online)
        return f
    return deco


def current_mode() -> Mode:
    mode = os.environ.get("SIMKIVO_LLM_MODE", "offline").strip().lower()
    if mode not in MODES:
        raise ValueError(f"SIMKIVO_LLM_MODE={mode!r}: use one of {', '.join(MODES)}")
    return mode  # type: ignore[return-value]


def is_online(kind: str) -> bool:
    if kind not in _KINDS:
        raise ValueError(f"unknown LLM provider type '{kind}' (known: {', '.join(_KINDS)})")
    return _KINDS[kind].online


def allowed(kind: str, mode: Mode | None = None) -> bool:
    mode = mode or current_mode()
    return mode == "hybrid" or is_online(kind) == (mode == "online")


def allowed_kinds(mode: Mode | None = None) -> list[str]:
    return [k for k in _KINDS if allowed(k, mode)]


@register("ollama")
def _ollama(cfg: dict[str, Any]) -> LLMProvider:
    from .ollama import OllamaProvider

    return OllamaProvider(
        model=cfg["model"],
        base_url=cfg.get("base_url") or os.environ.get("SIMKIVO_OLLAMA_URL", "http://localhost:11434"),
        num_ctx=cfg.get("num_ctx", 16384),
        max_tokens=cfg.get("max_tokens", 16000),
        keep_alive=cfg.get("keep_alive", "10m"),
        timeout=cfg.get("timeout", 600.0),
    )


@register("anthropic", online=True)
def _anthropic(cfg: dict[str, Any]) -> LLMProvider:
    from .claude import DEFAULT_MODEL, AnthropicProvider

    return AnthropicProvider(model=cfg.get("model") or DEFAULT_MODEL,
                             effort=cfg.get("effort", "medium"),
                             max_tokens=cfg.get("max_tokens", 16000),
                             timeout=cfg.get("timeout", 600.0), client=cfg.get("client"))


@register("openai", online=True)
def _openai(cfg: dict[str, Any]) -> LLMProvider:
    from .openai import DEFAULT_MODEL, OpenAIProvider

    return OpenAIProvider(model=cfg.get("model") or DEFAULT_MODEL, effort=cfg.get("effort", "medium"),
                          max_tokens=cfg.get("max_tokens", 16000),
                          timeout=cfg.get("timeout", 600.0), client=cfg.get("client"))


@register("sakana", online=True)
def _sakana(cfg: dict[str, Any]) -> LLMProvider:
    from .sakana import DEFAULT_MODEL, SakanaProvider

    return SakanaProvider(model=cfg.get("model") or DEFAULT_MODEL, effort=cfg.get("effort", "high"),
                          max_tokens=cfg.get("max_tokens", 16000), timeout=cfg.get("timeout", 600.0),
                          client=cfg.get("client"), base_url=cfg.get("base_url"))


@register("openai_compat")
def _openai_compat(cfg: dict[str, Any]) -> LLMProvider:
    raise NotImplementedError("openai_compat provider (vLLM etc.): planned")


def create_provider(cfg: dict[str, Any], mode: Mode | None = None) -> LLMProvider:
    kind = cfg.get("type", "ollama")
    mode = mode or current_mode()
    if not allowed(kind, mode):
        where = "online (sends data outside the site)" if is_online(kind) else "local"
        raise ModeError(f"LLM provider '{kind}' is {where} and not allowed in "
                        f"SIMKIVO_LLM_MODE={mode}")
    return _KINDS[kind].factory(cfg)


def available() -> list[str]:
    return list(_KINDS)
