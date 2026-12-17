# Exporting time histories for AutoSim

[AutoSim](https://github.com/SakanaAI/AutoSim) (Sakana AI, Apache-2.0) has a coding agent write a
simulator as a short Python program from time histories. Simkivo does not run AutoSim or its agent:
it exports a study's histories as an AutoSim problem, and scores predictions with the same function
the export hands to AutoSim. Products: `crashbox` so far (deterministic transients that depend on
the design numbers).

## Export

```bash
uv run simkivo-api autosim export --study STUDY_ID --out bundle/        # or --out bundle.zip
```

or, signed in, `GET /api/studies/{id}/export/autosim` (a zip; read access to the study; recorded in
the audit trail as `study.export`, like the CLI).

The bundle holds:

| File | Content |
|---|---|
| `trajectories.npz` | the fields on a common grid (`crashbox`: 400 frames of 0.05 ms: displacement, velocity, force, internal energy), the design numbers, `split_label`, `design_group`, `design_subgroup`, `design_id`, `run_id` |
| `draft.json` | the AutoSim problem: fields and units, scalars, dt, window (first frame in, the rest predicted), split by `split_label`, the metrics and a goal with the acceptance limits |
| `simkivo_metrics.py` | Simkivo's scoring (`scoring.py`, unchanged) as AutoSim's custom metrics and objective |
| `simkivo_meta.json` | the manifest: runs used and left out (with the reason), duplicates, split, grid, condition, interpolation check, hashes of the data and the scoring |

What goes in:

- **Only the named studies' completed runs** (`--study` again for more studies). Runs outside any
  study need `--include-unassigned --product crashbox`.
- **One load case.** Runs whose options differ (impactor mass, speed, mesh size, ...) are refused;
  `--allow-mixed` gives the differing numbers as scalars instead.
- **Checks before interpolation**: every field present under its name (the name carries the unit,
  e.g. `force_kN`), finite values, increasing time, a history that covers the whole grid. A run that
  fails is left out and the manifest says why; a history is never padded with its end value.
- **Source**: by default the solver's full-resolution output (`CRASHBOXT01.csv`); `--source series`
  reads the downsampled `series.json` the dashboard plots.
- **Interpolation check**: the grid's peak force and max crush against the solver's KPIs; a
  difference above 1 % is warned about (a short peak lost between grid points shifts every model's
  error).
- **Runs of the same design** stay together, on the same side of the split, and the manifest records
  how far their KPIs differ. `--dedup oldest` keeps only the oldest.
- **Design numbers**: `crashbox` gives the section and, per face pair (x, y), the bead count and up to
  two beads from the struck end down (height, depth, width; 0 = none). A bead on both face pairs
  (`xy`) counts on each. Designs with more beads per face are left out.
- **Split**: stratified by design group (`crashbox`: plain, 1 bead, 2 beads), 60 / 20 / 20 by design,
  `--seed`; or `--split file:split.json` with `{run_id: "train" | "val" | "test"}`.

## Scoring

```bash
uv run simkivo-api autosim score --bundle bundle/ --pred mymodel=pred.npy --baseline gp
```

- Scored frames: the forecast only (the input frame is left out).
- Per design: peak force, max crush and final energy as relative errors, and the force RMSE.
- Per set of designs (all, and each group): the mean of each, and the worst crush error. A set passes
  when the mean peak and crush errors are at most 5 %, the worst crush error at most 15 % and the
  mean energy error at most 1 % (a consistency check). Among models that pass, the lower force RMSE
  wins. AutoSim's objective in `simkivo_metrics.py` encodes the same rule.
- Groups with fewer than 3 designs are reported as `insufficient`, not judged.
- `--pred NAME=PATH`: predictions `[designs, frames, fields]` in bundle order. `--baseline gp`: a
  Gaussian process on the KPIs and POD (8 modes) + GP on the force history, trained on the train split.
  `--groups subgroup` breaks the groups down by bead faces; `--split val|test|val+test|all`; `--json`.

AutoSim programs are not run by Simkivo yet; score their saved predictions.
