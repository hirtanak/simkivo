# simkivo-llm

[日本語](README.ja.md)

A small provider abstraction for chat LLMs with tool calling, used by the Simkivo chat assistant.

- `LLMProvider`: provider-neutral messages, tool calls, streaming, token usage and cost (`Pricing`, `Usage`).
- `create_provider({"type": "ollama", "model": ..., "base_url": ...})`: Ollama is implemented. Other back ends (Claude API, vLLM and so on) are added with `@register("name")` in `registry.py`. The `anthropic` entry is a placeholder in 0.1.0.
- `run_tools(provider, messages, tools, approve=...)`: the tool-calling loop.
  - Arguments are validated against each tool's JSON Schema; violations go back to the model as errors, because local models do not always follow schemas.
  - Tools marked as needing approval stop the loop until `approve` says yes.

```bash
source examples/llm.env                      # or set SIMKIVO_OLLAMA_URL / SIMKIVO_LLM_MODEL
simkivo-llm models                           # models available on the server
simkivo-llm chat "Slurm vs PBS in one sentence"
simkivo-llm --model qwen3-coder-next:latest tool-demo   # the model must call two fake tools
```

Defaults: `SIMKIVO_LLM_TYPE=ollama`, `SIMKIVO_OLLAMA_URL=http://localhost:11434`, `SIMKIVO_LLM_MODEL=qwen3.5:35b-a3b-q4_K_M`.

`tool-demo` timings on an Apple M5 Max: qwen3.5:35b-a3b 4.8 s, qwen3-coder-next 11.3 s, gpt-oss:120b 3.9 s. gpt-oss first broke an enum constraint and corrected itself after the schema error.
