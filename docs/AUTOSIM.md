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
  Gaussian process on the KPIs and POD (8 modes) + GP on the force history, trained on the train split
  (inputs scaled to the training ranges).
  `--groups subgroup` breaks the groups down by bead faces; `--split val|test|val+test|all`; `--json`.

## Programs

An AutoSim simulator (`fit(train)` and `rollout(initial_window, scalars, dt, n_steps)`) can be imported
into a study and used as a model. Its code runs only in separate worker processes, and only after an
administrator approved it.

1. **Import** (study editor): `POST /api/studies/{id}/programs` with `name`, `code` and the training data
   as for an export (`studies`, `history`, `dedup`, `split_labels` = `{run id: train|val|test}`, and
   `scalars` = the export's scalars in the order the program reads them). The code is stored and checked
   statically, not run: imports from `numpy`, `scipy` and `math` only (not `scipy.io` and other parts that
   read or write files); no `open`, `exec`, `eval`, dunder names, file attributes such as `np.save`;
   `getattr` only with a literal public name. A program that fails is kept as `rejected`.
2. **Approve** (administrator, after reading the code): `POST .../programs/{pid}/approve` with
   `acceptance_studies` (computed runs that are not in the training data). A worker calls `fit` once on
   the train rows and saves the module's numeric variables (numbers, numpy arrays, and dicts / lists of
   them) as the state; a program that needs other state fails. New processes restore the state (without
   calling `fit`) and roll out the val / test rows and the acceptance runs, from the solver's first frame,
   from the product's own first frame, and a second time. Scores by design group, next to the GP / POD +
   GP baseline on the same train rows, go to `validation`.
3. **Enable** (administrator): `POST .../programs/{pid}/enable` (optionally `groups`). Only groups that
   pass the gates on the acceptance runs with at least 3 designs can be enabled. Subgroups (the crash
   box's bead faces, such as `1 bead xy`) with at least 3 designs are judged too: one that fails is taken
   out of its group, the group is judged on the rest, and the subgroup stays out of scope. Smaller
   subgroups, and those the acceptance runs do not contain, follow their group. Refused when two runs
   differed or when the KPIs change by more than 0.5 % with the product's first frame (the crash box base
   force at t = 0 does not follow from the load case, so it is 0 there). The code, state, input spec,
   runtime (Python, numpy, scipy), training data version and this scope are hashed into the approval.
4. **Predict** (study reader): `POST .../programs/{pid}/predict` with `designs` (parameters). Refused
   when anything in the approval hash changed. Each design gets the program's time histories and KPIs and
   the GP / POD + GP KPIs (with their standard deviations) and force, each with its error on the design's
   group; designs in a group or subgroup that was not enabled or outside the training ranges are marked
   `out_of_scope` with the reasons. Each design also gets three warning `indicators`: `disagreement`
   (the larger relative difference between the program and the GP in peak force and max crush),
   `gp_sd` (the GP's standard deviation relative to its prediction) and `novelty` (the distance to the
   nearest training design in typical spacings between training designs).
5. **Propose** (study reader): `POST .../programs/{pid}/propose` with `n` (8), `pool` (20000), `seed`,
   `by` (`disagreement`, `gp_sd` or `novelty`) and `random_fraction` (0.2). The product draws `pool`
   random designs like the training ones (crash box: width and thickness in the trained ranges, depth
   and length at the most common training value, 0 to 2 beads); workers compute their KPIs only, and the
   answer holds the designs with the largest indicator plus a share drawn at random, of every group,
   out of scope too. Nothing is submitted. The random share shows later whether the indicator finds
   large errors more often than chance: on the crash box, `disagreement` mostly found designs where the
   GP was wrong, and `gp_sd` followed the program's own error more closely. 20,000 designs take about
   3 minutes with 4 worker processes on a Mac mini (a worker uses under 100 MB).
6. **Combine** (administrator, memo 20): several programs of one study can be enabled for different
   design groups, so that, for example, a program written for the bead groups serves those while another
   serves designs without beads. One group or subgroup is served by one program at most: enabling a
   program for a group another enabled program serves is refused (pass `groups` to enable fewer; `[]`
   for none). `subgroups` enables, on its own, a passing subgroup of a group the program is not enabled
   for (a program made for one bead face, where the program serving the group took that subgroup out).
   `POST .../programs/{pid}/disable` (optionally `groups` / `subgroups`; all by default) takes them off
   again; with nothing left the program is `evaluated` and can be enabled anew. Programs combined in a
   study must predict the same trajectories (product, fields, time step, window and frames).
   `POST /api/studies/{id}/predict` with `designs` sends each design to the program serving its group
   or subgroup (`program_id` on each design, `programs` lists who serves what); designs no program
   serves are out of scope and get the GP / POD + GP baseline only (on the training rows of the earliest
   enabled program, `gp_from`). The assignment is the administrators', fixed when enabling: models are
   never chosen from their errors at prediction time.

Workers run `python -I` in an empty directory with a minimal environment, a CPU limit and a wall-clock
timeout (`SIMKIVO_PROGRAM_FIT_TIMEOUT`, default 600 s; `SIMKIVO_PROGRAM_TIMEOUT`, 120 s). This is not
full isolation (no network or file-system sandbox on macOS): the administrator's review and the static
check are part of the protection.
