"""Cross-validate the POD + GP field surrogate on a study's runs (their results/field.npz).

    uv run python scripts/dev/field_pod_cv.py <data dir> <study id> <out dir> [max modes] [w|plain]
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
from simkivo_api import field_surrogate as fs
from simkivo_api.suggest import GP

V = Path(sys.argv[1])
STUDY = sys.argv[2]
# the motorbike_screen DOE ranges
KEYS = ["length", "rake_deg", "width", "top_ratio", "thickness"]
RANGES = {"length": [0.08, 0.40], "rake_deg": [15, 65], "width": [0.20, 0.50], "top_ratio": [0.4, 1.0],
          "thickness": [0.008, 0.03]}

con = sqlite3.connect(V / "simkivo.db")
rows = con.execute("select id, params, kpis from runs where study_id=? and state='COMPLETED' order by id",
                   (STUDY,)).fetchall()
t0 = time.monotonic()
fields = [fs.load(V / "runs" / r / "results" / "field.npz") for r, _, _ in rows]
params = [json.loads(p) for _, p, _ in rows]
x = np.array([[(p[k] - RANGES[k][0]) / (RANGES[k][1] - RANGES[k][0]) for k in KEYS] for p in params])
names = [str(n) for n in fields[0]["groups"]]
n = len(fields)
print(f"{n} designs loaded in {time.monotonic() - t0:.1f} s")

ref = int(np.argsort([len(f["cp"]) for f in fields])[n // 2])
layout = fs.Layout.from_field(fields[ref])
t0 = time.monotonic()
y = np.stack([layout.encode(f) for f in fields])
print(f"layout: {len(layout.body_center)} body faces + {len(layout.grid)} screen points; encoded in "
      f"{time.monotonic() - t0:.1f} s")


def summarize(label, results):
    keys = ["all", "screen", "helmet", "rider", "bike"]
    med = {k: np.median([r[k] for r in results]) * 100 for k in keys}
    cd = np.array([(r["cd_pred"] - r["cd_true"]) / r["cd_true"] * 100 for r in results])
    print(f"{label:28s} rel L2 % (median): " + ", ".join(f"{k} {med[k]:.1f}" for k in keys)
          + f" | pressure Cd error: mean |e| {np.abs(cd).mean():.2f} %, max {np.abs(cd).max():.2f} %")
    return med, cd


# what the layout itself loses (a perfect prediction on the layout, mapped back)
floor = [fs.field_errors(layout.decode(y[i], f), f, names) for i, f in enumerate(fields)]
summarize("layout floor (no model)", floor)

folds = np.array_split(np.random.default_rng(1).permutation(n), 5)
mean_res, pod_res, ks, caps, cd_gp = [], [], [], [], []
t0 = time.monotonic()
MODES = int(sys.argv[4]) if len(sys.argv) > 4 else 30
WEIGHTED = (sys.argv[5] != "plain") if len(sys.argv) > 5 else True
print(f"POD: max {MODES} modes, {'area-weighted' if WEIGHTED else 'plain'}")
for test in folds:
    train = np.setdiff1d(np.arange(n), test)
    m = fs.PodGp(energy=0.9999, max_modes=MODES).fit(x[train], y[train], layout.weight if WEIGHTED else None)
    ks.append(m.k)
    caps.append(m.captured)
    pred = m.predict(x[test])
    cd_train = np.array([fs.field_errors(layout.decode(y[i], fields[i]), fields[i], names)["cd_true"] for i in train])
    g = GP.fit(x[train], cd_train, np.random.default_rng(1))
    for j, i in enumerate(test):
        pod_res.append(fs.field_errors(layout.decode(pred[j], fields[i]), fields[i], names))
        mean_res.append(fs.field_errors(layout.decode(y[train].mean(0), fields[i]), fields[i], names))
        cd_gp.append((float(g.predict(x[i:i + 1])[0][0]), pod_res[-1]["cd_true"]))
fit_s = time.monotonic() - t0
summarize("mean field of the training", mean_res)
_, cd = summarize("POD + GP", pod_res)
e = np.array([(p - t) / t * 100 for p, t in cd_gp])
print(f"{'scalar GP on the Cd only':28s} pressure Cd error: mean |e| {np.abs(e).mean():.2f} %, max {np.abs(e).max():.2f} %")
print(f"modes per fold {ks}, energy captured {np.round(caps, 4).tolist()}, 5 folds in {fit_s:.1f} s (CPU)")
(Path(sys.argv[3]) / "s3_results.json").write_text(
    json.dumps({"floor": floor, "pod": pod_res, "mean": mean_res, "cd_gp": cd_gp, "modes": ks}))
