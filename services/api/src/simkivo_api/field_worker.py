"""Train a neural surface field (Transolver-lite) for field_surrogate.py.

A standalone script like surrogate_worker.py: numpy and PyTorch only, copied to the GPU host and
run there (or locally). Usage:

    python field_worker.py <data.npz> <out.npz> '<json options>'

data.npz: x (faces, features) float32, cp (faces,), area (faces,), offsets (designs + 1,),
          train (indices of designs to learn), test (designs to predict, not learned).
options:  epochs, dim, layers, heads, slices, lr, seed, device ("auto" | "cpu" | "cuda"),
          min_gpu_mb, gpu_wait_s.
Progress goes to stderr, one JSON object per line ({"epoch", "loss", "elapsed_s"}); out.npz holds
the weights (state dict names, plus x_mu, x_sd, y_mu, y_sd, heads), the predictions for the test
designs (pred_<index>) and a JSON summary (meta). The API predicts with numpy (NeuralField).
"""

from __future__ import annotations

import json
import math
import sys
import time


def _device(torch, want: str, min_mb: int, wait_s: float) -> tuple[str, str]:
    if want == "cpu":
        return "cpu", ""
    note = "PyTorch sees no usable GPU"
    if torch.cuda.is_available():
        try:
            torch.zeros(1, device="cuda").add_(1)
            deadline = time.monotonic() + wait_s
            while True:
                free = torch.cuda.mem_get_info()[0] >> 20
                if free >= min_mb:
                    return "cuda", ""
                if time.monotonic() >= deadline:
                    break
                time.sleep(5)
            note = f"the GPU had {free} MB free, {min_mb} MB needed"
        except Exception as e:  # any CUDA error means: use the CPU
            if want == "cuda":
                raise
            note = f"CUDA failed: {e}"
    if want == "cuda":
        raise RuntimeError(f"CUDA was asked for but {note}")
    return "cpu", note


def build(torch, cin: int, dim: int, layers: int, heads: int, slices: int):
    nn = torch.nn

    class PhysicsAttention(nn.Module):
        def __init__(self):
            super().__init__()
            self.h, self.dh = heads, dim // heads
            self.inp = nn.Linear(dim, dim)
            self.slice = nn.Linear(self.dh, slices)
            self.temp = nn.Parameter(torch.ones(1, heads, 1, 1) * 0.5)
            self.qkv = nn.Linear(self.dh, 3 * self.dh, bias=False)
            self.out = nn.Linear(dim, dim)

        def forward(self, x):
            b, n, _ = x.shape
            f = self.inp(x).view(b, n, self.h, self.dh).transpose(1, 2)
            w = torch.softmax(self.slice(f) / self.temp.clamp(min=0.05), dim=-1)
            tok = (w.transpose(-1, -2) @ f) / (w.sum(2, keepdim=True).transpose(-1, -2) + 1e-5)
            q, k, v = self.qkv(tok).chunk(3, dim=-1)
            tok = torch.softmax(q @ k.transpose(-1, -2) / math.sqrt(self.dh), dim=-1) @ v
            return self.out((w @ tok).transpose(1, 2).reshape(b, n, -1))

    class Block(nn.Module):
        def __init__(self):
            super().__init__()
            self.n1, self.att = nn.LayerNorm(dim), PhysicsAttention()
            self.n2 = nn.LayerNorm(dim)
            self.mlp = nn.Sequential(nn.Linear(dim, 2 * dim), nn.GELU(), nn.Linear(2 * dim, dim))

        def forward(self, x):
            x = x + self.att(self.n1(x))
            return x + self.mlp(self.n2(x))

    class TransolverLite(nn.Module):
        def __init__(self):
            super().__init__()
            self.pre = nn.Sequential(nn.Linear(cin, 2 * dim), nn.GELU(), nn.Linear(2 * dim, dim))
            self.blocks = nn.ModuleList(Block() for _ in range(layers))
            self.head = nn.Sequential(nn.LayerNorm(dim), nn.Linear(dim, 1))

        def forward(self, x):
            x = self.pre(x)
            for b in self.blocks:
                x = b(x)
            return self.head(x)

    return TransolverLite()


def run(data_path: str, out_path: str, opts: dict) -> dict:
    import numpy as np
    import torch

    t_start = time.monotonic()
    dev, note = _device(torch, opts.get("device", "auto"), int(opts.get("min_gpu_mb", 0)),
                        float(opts.get("gpu_wait_s", 0)))
    d = np.load(data_path)
    x, cp, area, off = d["x"], d["cp"], d["area"], d["offsets"]
    train, test = d["train"], d["test"]
    rows = np.concatenate([np.arange(off[i], off[i + 1]) for i in train])
    mu, sd = x[rows].mean(0), x[rows].std(0) + 1e-6
    ymu, ysd = float(cp[rows].mean()), float(cp[rows].std())

    def t(v):
        return torch.tensor(v, device=dev)
    xs = {i: t((x[off[i]:off[i + 1]] - mu) / sd)[None] for i in [*train, *test]}
    ys = {i: t((cp[off[i]:off[i + 1]] - ymu) / ysd)[None, :, None] for i in train}
    ws = {i: t(area[off[i]:off[i + 1]] / area[off[i]:off[i + 1]].mean())[None, :, None] for i in train}
    dim, heads = int(opts.get("dim", 128)), int(opts.get("heads", 8))
    epochs, lr = int(opts.get("epochs", 200)), float(opts.get("lr", 1e-3))
    torch.manual_seed(int(opts.get("seed", 0)))
    model = build(torch, x.shape[1], dim, int(opts.get("layers", 4)), heads, int(opts.get("slices", 32))).to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=epochs * len(train), pct_start=0.05)
    if dev == "cuda":
        torch.cuda.reset_peak_memory_stats()
    rng = np.random.default_rng(int(opts.get("seed", 0)))
    t_train = time.monotonic()
    for ep in range(1, epochs + 1):
        total = 0.0
        for i in rng.permutation(train):
            loss = (ws[i] * (model(xs[i]) - ys[i]) ** 2).mean()
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            total += float(loss.detach())
        print(json.dumps({"epoch": ep, "epochs": epochs, "loss": round(total / len(train), 6),
                          "elapsed_s": round(time.monotonic() - t_train, 1)}), file=sys.stderr, flush=True)
    train_s = time.monotonic() - t_train
    model.eval()
    with torch.no_grad():
        preds = {f"pred_{i}": (model(xs[i])[0, :, 0].cpu().numpy() * ysd + ymu).astype(np.float32) for i in test}
    weights = {k: v.detach().cpu().numpy() for k, v in model.state_dict().items()}
    name = torch.cuda.get_device_name(0) if dev == "cuda" else ""
    meta = {"device": f"cuda ({name})" if dev == "cuda" else (f"cpu ({note})" if note else "cpu"),
            "torch": torch.__version__, "train_s": round(train_s, 1), "total_s": round(time.monotonic() - t_start, 1),
            "params": int(sum(p.numel() for p in model.parameters())),
            "peak_mb": round(torch.cuda.max_memory_allocated() / 2**20) if dev == "cuda" else None}
    np.savez(out_path, **weights, **preds, x_mu=mu, x_sd=sd, y_mu=np.float32(ymu), y_sd=np.float32(ysd),
             heads=np.int32(heads), meta=json.dumps(meta))
    return meta


def main() -> None:
    try:
        meta = run(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {})
        print(json.dumps({"ok": True, **meta}))
    except Exception as e:  # noqa: BLE001 - the caller reads the message
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}))


if __name__ == "__main__":
    main()
