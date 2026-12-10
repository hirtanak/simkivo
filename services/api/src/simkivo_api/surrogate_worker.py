"""Train a small neural-network ensemble for surrogate.py: one JSON request on stdin, one JSON answer
on stdout.

A standalone script: it imports nothing from Simkivo and needs only numpy and PyTorch, so the API can
run it locally or copy it to a GPU host and run it there over SSH (SIMKIVO_SURROGATE_HOST). It uses
CUDA when PyTorch sees a GPU it was built for and the GPU has `min_gpu_mb` free (waiting up to
`gpu_wait_s` for that); otherwise "auto" falls back to the CPU and "cuda" fails, saying why.

Request: {"x": [[...]] (n, d) scaled to [0, 1], "y": [[...]] (n, m), "folds": [[test indices], ...],
          "members": 5, "hidden": [64, 64], "epochs": 1500, "lr": 0.01, "weight_decay": 1e-4,
          "seed": 1, "device": "auto" | "cpu" | "cuda", "min_gpu_mb": 1024, "gpu_wait_s": 0}
Answer:  {"device": "...", "torch": "...", "seconds": ..., "cv": [[...]] (n, m) out-of-fold mean,
          "model": {"y_mu": [...], "y_sd": [...], "members": [{"W0": ..., "b0": ..., ...}, ...]}}
The model is plain lists: the API predicts with numpy (SiLU between the layers, linear output).
"""

from __future__ import annotations

import json
import sys
import time


def _device(torch, want: str, min_mb: int = 0, wait_s: float = 0,
            sleep=time.sleep) -> tuple[str, str]:
    """(device, note): the GPU when it works and has min_mb free (checked every 5 s for up to
    wait_s), else the CPU for "auto"; the note says why the GPU was not used."""
    if want == "cpu":
        return "cpu", ""
    note = "PyTorch sees no usable GPU"
    if torch.cuda.is_available():
        # a wheel without kernels for this GPU (e.g. Pascal sm_61 with a CUDA 12.8+ build) fails at
        # the first kernel, not at is_available()
        try:
            torch.zeros(1, device="cuda").add_(1)
            deadline = time.monotonic() + wait_s
            while True:
                free = torch.cuda.mem_get_info()[0] >> 20
                if free >= min_mb:
                    return "cuda", ""
                if time.monotonic() >= deadline:
                    break
                sleep(5)
            note = f"the GPU had {free} MB free, {min_mb} MB needed"
        except Exception as e:  # any CUDA error means: use the CPU
            if want == "cuda":
                raise
            note = f"CUDA failed: {e}"
    if want == "cuda":
        raise RuntimeError(f"CUDA was asked for but {note}")
    return "cpu", note


def _net(torch, d: int, m: int, hidden: list[int]):
    layers, width = [], d
    for h in hidden:
        layers += [torch.nn.Linear(width, h), torch.nn.SiLU()]
        width = h
    layers.append(torch.nn.Linear(width, m))
    return torch.nn.Sequential(*layers)


def _train(torch, x, y, req: dict, seed: int, device: str):
    torch.manual_seed(seed)
    net = _net(torch, x.shape[1], y.shape[1], req.get("hidden", [64, 64])).to(device)
    opt = torch.optim.Adam(net.parameters(), lr=req.get("lr", 0.01),
                           weight_decay=req.get("weight_decay", 1e-4))
    epochs = int(req.get("epochs", 1500))
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, epochs)
    for _ in range(epochs):  # full batch: studies have tens to hundreds of runs
        opt.zero_grad()
        loss = torch.nn.functional.mse_loss(net(x), y)
        loss.backward()
        opt.step()
        sched.step()
    return net


def _export(net) -> dict:
    out, i = {}, 0
    for layer in net:
        if hasattr(layer, "weight"):
            out[f"W{i}"] = layer.weight.detach().cpu().T.tolist()  # (in, out)
            out[f"b{i}"] = layer.bias.detach().cpu().tolist()
            i += 1
    return out


def run(req: dict) -> dict:
    import numpy as np
    import torch

    t0 = time.monotonic()
    device, note = _device(torch, req.get("device", "auto"), int(req.get("min_gpu_mb", 0)),
                           float(req.get("gpu_wait_s", 0)))
    x_all = np.asarray(req["x"], dtype=np.float32)
    y_all = np.asarray(req["y"], dtype=np.float32)
    n, m = y_all.shape
    members, seed = int(req.get("members", 5)), int(req.get("seed", 1))

    def ensemble(idx, k: int, base: int) -> tuple[list, np.ndarray, np.ndarray]:
        mu, sd = y_all[idx].mean(0), y_all[idx].std(0)
        sd = np.where(sd > 0, sd, 1.0)
        x = torch.tensor(x_all[idx], device=device)
        y = torch.tensor((y_all[idx] - mu) / sd, device=device)
        return [_train(torch, x, y, req, base + j, device) for j in range(k)], mu, sd

    cv = np.full((n, m), np.nan)
    for f, test in enumerate(req.get("folds") or []):
        train = np.setdiff1d(np.arange(n), test)
        nets, mu, sd = ensemble(train, max(1, members // 2), seed + 1000 * (f + 1))
        xt = torch.tensor(x_all[test], device=device)
        with torch.no_grad():
            pred = np.mean([net(xt).cpu().numpy() for net in nets], axis=0)
        cv[test] = pred * sd + mu
    nets, mu, sd = ensemble(np.arange(n), members, seed)
    name = torch.cuda.get_device_name(0) if device == "cuda" else "cpu"
    return {"device": f"cuda ({name})" if device == "cuda" else f"cpu ({note})" if note else "cpu", "torch": torch.__version__,
            "seconds": round(time.monotonic() - t0, 2),
            "cv": [[None if np.isnan(v) else float(v) for v in row] for row in cv],
            "model": {"y_mu": mu.tolist(), "y_sd": sd.tolist(),
                      "members": [_export(net) for net in nets]}}


def main() -> None:
    try:
        out = run(json.load(sys.stdin))
    except Exception as e:  # noqa: BLE001 - the caller reads the message
        out = {"error": f"{type(e).__name__}: {e}"}
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
