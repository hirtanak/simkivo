"""Build a provider from config. New backends register here; callers never import them directly."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from .base import LLMProvider

Factory = Callable[[dict[str, Any]], LLMProvider]
_FACTORIES: dict[str, Factory] = {}


def register(kind: str) -> Callable[[Factory], Factory]:
    def deco(f: Factory) -> Factory:
        _FACTORIES[kind] = f
        return f
    return deco


@register("ollama")
def _ollama(cfg: dict[str, Any]) -> LLMProvider:
    from .ollama import OllamaProvider

    return OllamaProvider(
        model=cfg["model"],
        base_url=cfg.get("base_url") or os.environ.get("SIMKIVO_OLLAMA_URL", "http://localhost:11434"),
        num_ctx=cfg.get("num_ctx", 16384),
        keep_alive=cfg.get("keep_alive", "10m"),
        timeout=cfg.get("timeout", 600.0),
    )


@register("anthropic")
def _anthropic(cfg: dict[str, Any]) -> LLMProvider:
    raise NotImplementedError("anthropic provider: planned (pip install simkivo-llm[anthropic])")


@register("openai_compat")
def _openai_compat(cfg: dict[str, Any]) -> LLMProvider:
    raise NotImplementedError("openai_compat provider (vLLM etc.): planned")


def create_provider(cfg: dict[str, Any]) -> LLMProvider:
    kind = cfg.get("type", "ollama")
    if kind not in _FACTORIES:
        raise ValueError(f"unknown LLM provider type '{kind}' (known: {', '.join(_FACTORIES)})")
    return _FACTORIES[kind](cfg)


def available() -> list[str]:
    return list(_FACTORIES)
