"""simkivo-llm: smoke-test the configured LLM backend.

Config: --base-url / --model, or env SIMKIVO_OLLAMA_URL / SIMKIVO_LLM_MODEL.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

from . import LLMError, Message, Tool, ToolSpec, create_provider, run_tools


def _provider(a: argparse.Namespace):
    return create_provider({
        "type": a.type,
        "model": a.model,
        "base_url": a.base_url,
    })


async def _chat(a) -> int:
    p = _provider(a)
    try:
        t0 = time.monotonic()
        final = None
        async for ev in p.stream([Message(role="user", content=a.prompt)]):
            if ev.type == "text":
                print(ev.text, end="", flush=True)
            else:
                final = ev.response
        dt = time.monotonic() - t0
        u = final.usage if final else None
        print(f"\n\n[{p.model}] {dt:.1f}s  in={u.input_tokens if u else '?'} "
              f"out={u.output_tokens if u else '?'}", file=sys.stderr)
    finally:
        await p.aclose()
    return 0


async def _tool_demo(a) -> int:
    """The model must call two fake tools (cluster list, job submit) to answer."""
    submitted = []

    def list_clusters() -> list[dict]:
        return [{"name": "dev-slurm", "scheduler": "slurm", "free_cores": 8},
                {"name": "dev-pbs", "scheduler": "pbs", "free_cores": 2}]

    def submit_job(cluster: str, solver: str, ntasks: int) -> dict:
        submitted.append((cluster, solver, ntasks))
        return {"job_id": "4242", "cluster": cluster, "state": "PENDING"}

    tools = [
        Tool(ToolSpec("list_clusters", "List available HPC clusters and free cores.",
                      {"type": "object", "properties": {}}), list_clusters),
        Tool(ToolSpec("submit_job", "Submit a solver job to a cluster.", {
            "type": "object",
            "properties": {
                "cluster": {"type": "string"},
                "solver": {"type": "string", "enum": ["openfoam", "openradioss"]},
                "ntasks": {"type": "integer", "minimum": 1},
            },
            "required": ["cluster", "solver", "ntasks"],
        }), submit_job, needs_approval=True),
    ]
    p = _provider(a)
    try:
        t0 = time.monotonic()
        res = await run_tools(
            p,
            [Message(role="user", content=(
                "空きコアが一番多いクラスタで OpenFOAM を、そのクラスタの空きコア数すべてを使って投入して。"
                "結果を日本語で一文で報告して。"))],
            tools,
            system="You operate HPC clusters through tools. Always check clusters before submitting.",
            approve=lambda call: (print(f"[approve] {call.name}({call.arguments})",
                                        file=sys.stderr) or True),
        )
    finally:
        await p.aclose()
    for m in res.messages[1:]:
        if m.tool_calls:
            for c in m.tool_calls:
                print(f"→ {c.name}({c.arguments})")
        elif m.role == "tool":
            print(f"← {m.content}")
    print(res.text)
    ok = submitted == [("dev-slurm", "openfoam", 8)]
    print(f"\n[{p.model}] steps={res.steps} {time.monotonic() - t0:.1f}s "
          f"in={res.usage.input_tokens} out={res.usage.output_tokens}  "
          f"{'PASS' if ok else 'FAIL: ' + repr(submitted)}", file=sys.stderr)
    return 0 if ok else 1


async def _models(a) -> int:
    p = _provider(a)
    try:
        for m in await p.list_models():
            print(m)
    finally:
        await p.aclose()
    return 0


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="simkivo-llm")
    ap.add_argument("--type", default=os.environ.get("SIMKIVO_LLM_TYPE", "ollama"))
    ap.add_argument("--model", default=os.environ.get("SIMKIVO_LLM_MODEL", "qwen3.5:35b-a3b-q4_K_M"))
    ap.add_argument("--base-url", default=None, help="default: $SIMKIVO_OLLAMA_URL")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chat")
    c.add_argument("prompt")
    sub.add_parser("tool-demo")
    sub.add_parser("models")
    a = ap.parse_args(argv)
    fn = {"chat": _chat, "tool-demo": _tool_demo, "models": _models}[a.cmd]
    try:
        sys.exit(asyncio.run(fn(a)))
    except LLMError as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
