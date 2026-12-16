"""Sakana AI API backend (online): Fugu routes each request across other providers' models.

The API is OpenAI-compatible (Responses API at https://api.sakana.ai/v1), so this reuses the OpenAI
backend with another endpoint, key and price list. Needs `simkivo-llm[openai]` and SAKANA_API_KEY.

- Reasoning effort is `high` or `xhigh` (`max` is taken as xhigh); other values are refused.
- Temperature and seed are ignored by the API, and which models served a request is not disclosed,
  so repeated requests are not reproducible.
- The routing itself uses tokens (`orchestration_*` in the usage), billed at the same rates. They are
  added to the turn's usage so costs err on the high side if the API also counts them in the totals.
"""

from __future__ import annotations

import os
from typing import Any

from .base import LLMError, Pricing, Usage
from .openai import OpenAIProvider

DEFAULT_MODEL = "fugu-max-v2.0"
DEFAULT_URL = "https://api.sakana.ai/v1"
EFFORTS = ("high", "xhigh", "max")
# USD per 1M tokens (input, output, cached input), console.sakana.ai/pricing (2026-12)
PRICES: dict[str, tuple[float, float, float]] = {
    "fugu-max-v2.0": (1.00, 4.50, 0.10),
    "fugu-max-v1.0": (2.00, 6.00, 0.25),
    "fugu-ultra-v2.0": (5.00, 30.00, 0.50),
    "sakana-namazu-v1.0": (1.90, 6.00, 0.30),
}
MODELS = list(PRICES)


def pricing_for(model: str) -> Pricing:
    i, o, r = PRICES.get(model, PRICES["fugu-ultra-v2.0"])  # unknown model: the dearest price
    return Pricing(input=i, output=o, cache_read=r)


class SakanaProvider(OpenAIProvider):
    name = "sakana"
    online = True

    def __init__(self, model: str = DEFAULT_MODEL, effort: str | None = "high",
                 max_tokens: int = 16000, timeout: float = 600.0, client: Any = None,
                 base_url: str | None = None) -> None:
        if effort and effort not in EFFORTS:
            raise ValueError(f"Sakana API effort {effort!r}: use one of {', '.join(EFFORTS)}")
        if client is None:
            try:
                from openai import AsyncOpenAI
            except ImportError as e:  # pragma: no cover - depends on the install
                raise LLMError("the Sakana API needs the openai package: "
                               "pip install 'simkivo-llm[openai]'") from e
            key = os.environ.get("SAKANA_API_KEY")
            if not key:
                raise LLMError("Sakana API: set SAKANA_API_KEY on the server")
            client = AsyncOpenAI(base_url=base_url or os.environ.get("SAKANA_BASE_URL", DEFAULT_URL),
                                 api_key=key, timeout=timeout)
        super().__init__(model, effort=effort, max_tokens=max_tokens, timeout=timeout, client=client)
        self.pricing = pricing_for(model)

    def _usage(self, u: Any) -> Usage:
        usage = super()._usage(u)
        details_in = getattr(u, "input_tokens_details", None)
        details_out = getattr(u, "output_tokens_details", None)
        orch_in = getattr(details_in, "orchestration_input_tokens", 0) or 0
        orch_cached = getattr(details_in, "orchestration_input_cached_tokens", 0) or 0
        orch_out = getattr(details_out, "orchestration_output_tokens", 0) or 0
        return Usage(input_tokens=usage.input_tokens + orch_in,
                     output_tokens=usage.output_tokens + orch_out,
                     cache_read_tokens=usage.cache_read_tokens + orch_cached)

    def _explain(self, e: Exception) -> str:
        kind = type(e).__name__
        status = getattr(e, "status_code", None)
        text = str(e).lower()
        if kind == "AuthenticationError" or status == 401:
            return "Sakana API: authentication failed (set SAKANA_API_KEY on the server)"
        if kind == "PermissionDeniedError" or status == 403:
            return "Sakana API: this key may not use the model"
        if "credit balance is exhausted" in text or "insufficient" in text:
            return "Sakana API: the account has no credits left (add credits at console.sakana.ai/billing)"
        if kind == "RateLimitError" or status == 429:
            return "Sakana API: rate limited; try again in a minute"
        if kind in ("APIConnectionError", "APITimeoutError"):
            return "Sakana API: cannot reach api.sakana.ai (no internet access from the server?)"
        if kind == "BadRequestError" or status == 400:
            return f"Sakana API rejected the request: {getattr(e, 'message', e)}"
        if status and status >= 500:
            return f"Sakana API: server error {status}; try again"
        return f"Sakana API: {kind}: {e}"

    async def list_models(self) -> list[str]:
        return MODELS
