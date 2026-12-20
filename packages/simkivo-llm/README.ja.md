# simkivo-llm

[English](README.md)

ツール呼び出しに対応したチャット LLM を扱う、小さなプロバイダの抽象化です。Simkivo の Chat アシスタントが使います。

- `LLMProvider`：プロバイダに依存しない形式のメッセージ、ツール呼び出し、ストリーミング、トークン数と費用（`Pricing`、`Usage`）。
- `create_provider({"type": "ollama" | "anthropic" | "openai" | "openai_compat", "model": ...})`：Ollama（ローカル）、OpenAI 互換の Chat Completions API を持つローカルのサーバー（`openai_compat`。mlx-lm、vLLM、llama-server。URL は `base_url` か `SIMKIVO_OPENAI_COMPAT_URL`。1 ターンに 1 回の要求で、ストリーミングはしない）、Claude API（オンライン。`pip install 'simkivo-llm[anthropic]'`、既定 `claude-opus-5-5`）、OpenAI API（オンライン、Responses API。`pip install 'simkivo-llm[openai]'`、既定 `gpt-6.2-sol`、`OPENAI_API_KEY`）。OpenAI のプロバイダは OpenAI 側に会話を残さず（`store=False`）、前のターンの推論の項目を会話と一緒に送り返します。他のバックエンドは `registry.py` に `@register("名前", online=...)` で追加します。
- `SIMKIVO_LLM_MODE` で両者を分けます。`offline`（既定）はローカルのプロバイダだけを許し、クラウドの SDK を import しません。`online` はオンラインのものだけ、`hybrid` は両方です。モードが許さないプロバイダを `create_provider` で作ろうとすると `ModeError` になります。
- Claude のプロバイダは応答のブロックを `Message.raw` で返し、次のターンでそのまま送り返せるようにします（thinking の署名）。自動のプロンプトキャッシュを使い、Opus 5.5 / Sonnet 5.5 ではサーバー側の拒否時フォールバックを使います。
- `run_tools(provider, messages, tools, approve=...)`：ツール呼び出しのループです。
  - ローカルモデルはスキーマを守らないことがあるため、引数を各ツールの JSON Schema で検証し、違反があればエラーとしてモデルに返します。
  - 承認が必要なツールでは、`approve` が許可するまでループを止めます。

```bash
source examples/llm.env                      # または SIMKIVO_OLLAMA_URL / SIMKIVO_LLM_MODEL を設定
simkivo-llm models                           # サーバーにあるモデルの一覧
simkivo-llm chat "Slurm と PBS の違いを一言で"
simkivo-llm --model qwen3-coder-next:latest tool-demo   # モデルが 2 つの模擬ツールを呼べるか確認
```

既定値：`SIMKIVO_LLM_TYPE=ollama`、`SIMKIVO_OLLAMA_URL=http://localhost:11434`、`SIMKIVO_LLM_MODEL=qwen4-ja:35b-a3b-iq4xs`。

`tool-demo` の実測（Apple M5 Max）：qwen3.5:35b-a3b 4.8 秒、qwen3-coder-next 11.3 秒、gpt-oss:120b 3.9 秒。gpt-oss は最初に列挙値の制約を破ったが、スキーマのエラーを受けて自分で修正した。
