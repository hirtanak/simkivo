# simkivo-llm

[日本語](README.ja.md)

A small provider abstraction for chat LLMs with tool calling, used by the Simkivo chat assistant.

- `LLMProvider`: provider-neutral messages, tool calls, streaming, token usage and cost (`Pricing`, `Usage`).
- `create_provider({"type": "ollama" | "anthropic" | "openai" | "openai_compat", "model": ...})`: Ollama (local), a local server with an OpenAI-compatible Chat Completions API (`openai_compat`: mlx-lm, vLLM, llama-server; `base_url` or `SIMKIVO_OPENAI_COMPAT_URL`, one request per turn, no streaming), the Claude API (online; `pip install 'simkivo-llm[anthropic]'`, `claude-opus-5-5` by default) and the OpenAI API (online, Responses API; `pip install 'simkivo-llm[openai]'`, `gpt-6.2-sol` by default, `OPENAI_API_KEY`). The OpenAI provider keeps nothing on OpenAI's side (`store=False`) and sends the reasoning items of its earlier turns back with the conversation. Other back ends are added with `@register("name", online=...)` in `registry.py`.
- `SIMKIVO_LLM_MODE` keeps them apart: `offline` (default) allows local providers only and never imports the cloud SDKs, `online` allows only online ones, `hybrid` both. `create_provider` raises `ModeError` for a provider the mode does not allow.
- The Claude provider returns its content blocks in `Message.raw` so the next turn can send them back unchanged (thinking signatures), uses automatic prompt caching and, on Opus 5.5 / Sonnet 5.5, the server-side refusal fallback.
- `run_tools(provider, messages, tools, approve=...)`: the tool-calling loop.
  - Arguments are validated against each tool's JSON Schema; violations go back to the model as errors, because local models do not always follow schemas.
  - Tools marked as needing approval stop the loop until `approve` says yes.

```bash
source examples/llm.env                      # or set SIMKIVO_OLLAMA_URL / SIMKIVO_LLM_MODEL
simkivo-llm models                           # models available on the server
simkivo-llm chat "Slurm vs PBS in one sentence"
simkivo-llm --model qwen3-coder-next:latest tool-demo   # the model must call two fake tools
```

Defaults: `SIMKIVO_LLM_TYPE=ollama`, `SIMKIVO_OLLAMA_URL=http://localhost:11434`, `SIMKIVO_LLM_MODEL=qwen4-ja:35b-a3b-iq4xs`.

`tool-demo` timings on an Apple M5 Max: qwen3.5:35b-a3b 4.8 s, qwen3-coder-next 11.3 s, gpt-oss:120b 3.9 s. gpt-oss first broke an enum constraint and corrected itself after the schema error.
