# Changelog

## 0.9.0 — MIT OR Apache-2.0, cluster choice, new solvers and comparable studies

**English**

- **License: MIT OR Apache-2.0** (before: GPL-3.0-only), at your option. The new package `simkivo-gmsh` and `solvers/openfoam` are GPL-3.0-only. Versions up to 0.8.0 stay available under GPL-3.0-only. Details: [README](README.md#license).
- **Gmsh is no longer installed or distributed, and MeshNavo is the default mesher of the crash box.** The binary packages of Gmsh 5 are AGPL software, whose conditions are hard to meet for a server application ([details](docs/compliance/licensing-0.9.0.md#gmsh-is-left-out)). What changes:
  - New crash box runs use `mesher: meshnavo`. With one bead at the default 5 mm, crush was 3.7 % and peak force 7.7 % higher than with Gmsh; without beads the results agree within 0.1 % ([comparison](packages/simkivo-model/README.md#meshnavo-the-mesher-of-the-crash-box)). It is qualified for comparing designs, not for absolute values ([eighteen designs, scope and limits](docs/validation/0.9.0-release-qualification.md)). They are not compared with Gmsh runs.
  - Earlier runs keep Gmsh. Retrying them, or adding trials under their conditions, needs it, and so does the product `bench_cylinder` (LLM bench case CFD-CYL). For your own use: `uv sync --group gmsh`.
  - `uv sync` now installs MeshNavo, which needs Rust on x86_64.
  - The code that uses Gmsh is in the package `simkivo-gmsh`; `simkivo_model.mesh` is now `simkivo_gmsh.shell`.
- **`scripts/services.sh` no longer installs anything**: it starts what is installed (`uv run --no-sync`), so that a restart never changes the installation. After `git pull`, run `uv sync` (with `--group gmsh` if you added it) before the restart. `start | stop | restart api` leaves the dashboard alone.
- **A mesher that is not installed is reported before a run exists**: runs, trials and their previews, the chat and MCP refuse the case and say how to install the mesher, and the New run page shows it. No other mesher is used instead. This includes a mesher that is installed but does not load (a missing system library). A run that an earlier version left waiting in Simkivo's queue is built with Gmsh as intended, or ends with that message; jobs already on a cluster are followed as before.
- **LLM bench: missing meshers stop it before it starts.** The suite `core` needs Gmsh for CFD-CYL; without it, `oracle` and `run` name the case and the `--cases` that work. Plan, oracle and report record the cases and mesher versions, and reports say when they cover a part of the suite.
- **Runs record what built them**: the versions of Simkivo's model package, CadQuery and the mesher (`bench_cylinder` too), the platform and a hash of the case, also when a result comes from the cache.
- **Runs of different mesher versions are never pooled**: the mesher's version, as recorded when the case was built, is part of a run's conditions, in studies (best design, ranking, front), refine, suggest, surrogates, trajectory programs and AutoSim exports. Runs from before 0.9.0 do not say it: they count as "of unknown version" and stay together, readable and ranked among themselves. A model of such runs cannot propose or check new designs; start a new DOE to go on. An AutoSim export of a study with several versions asks for one of them (`--condition`, `condition=`).
- **The crash box says what its results are not good for**: they compare designs and are no absolute values (`screening` in the product). A new check `late_force_ratio` tells when the force at the very end of the crush is about as high as the peak: there `peak_force_kN` depends on the mesh (27 % between two meshers, at 5 and 3 mm), so it is marked as not reliable. That and values too near a constraint to decide (10 % for crush and mean force, 15 % for the peak) are shown on the pages of the run, the comparison and the study, before a trial is submitted, and by the chat and MCP tools (`cautions`). The KPI itself is unchanged. `simkivo-api kpis backfill` adds the check to earlier runs.
- **What is not decided is not used to choose crash boxes**: a peak force (or crush force efficiency) marked as not reliable gives a design no rank, no place on a Pareto front and no "meets the constraint", and a value too near a limit neither meets nor breaks it. The study page shows such designs as "not decided", for whatever KPIs are chosen there; best design, `rank_runs`, `compare_runs`, refine, suggest and surrogates follow the same rule, and suggest and surrogate screening aim at limits with that margin to spare. All values stay visible, `rank_runs` also gives the front with everything counted (`pareto_exploratory`), and a study of the crush alone still uses every run. **Earlier runs have no decided peak force until `kpis backfill` has run**: do it right after the upgrade.
  - How far this goes: with the default mesher, 5 of the 18 designs compared before the release have a marked peak force, with differences from Gmsh of up to 28 %. The order of the other 13 by peak force agrees well (rank correlation 0.99); of all 18 it is 0.93 ([record](docs/validation/0.9.0-release-qualification.md)).
- **LLM bench: a run from before 0.9.0 is not resumed silently** once it has trials with a mesher: its plan does not say which version made them. Start a new run, or vouch for them with `--assume-installed-mesher` (recorded in the plan). A resume that is refused leaves the plan as it was.
- **The result cache keeps how a result was built** (versions, platform, case hash, ranks) and says that a run reused it. A mesher without a version in the record counts as unknown.
- **The release can be tried before its tag** (Actions > Release > Run workflow): packages, SBOM, checksums, an upgrade of 0.8.0 in place and back, all tests, nothing published.
- **After the upgrade, run Deploy solvers once per cluster**: the wrappers changed, and `simkivo-api doctor` says so until then.
- **MeshNavo as a mesher of the crash box** (`mesher: meshnavo`, CLI `--mesher meshnavo`), version 0.5. It takes one shell of flat faces without holes and with straight edges. The element size is the mean edge length to come close to. On shells of four-sided faces, such as the crash box, each edge is divided by its length; with other faces, all faces are halved the same number of times, and narrow ones get short edges ([comparison](packages/simkivo-model/README.md#meshnavo-the-mesher-of-the-crash-box)). AutoSim exports and trajectory programs treat runs from before the option as Gmsh runs and MeshNavo runs as another load case.
- **Fix: the MeshNavo mesher refused some element sizes it can mesh**: when the next halving step exceeds the element limit, the step before is now used while its mean edge is the closest to the size.
- **A crash box case loads only the mesher it uses**: with `mesher: meshnavo` the Gmsh library is no longer loaded, and CadQuery is loaded only where a shape is built. CI tests each mesher without the other.
- **The result cache tells mesher versions apart**: the key holds the version of the mesher the case uses (Gmsh or MeshNavo), and other cases do not depend on either. Meshed results from before the versions were recorded are left out by `simkivo-bench cache-rekey` and `cache-import`, unless you know that the installed version made them (`--assume-installed-mesher`).
- **Crash box studies rank by crush length and peak force by default** (before: absorbed energy and peak force): the impact energy is fixed, so all designs absorb nearly the same energy (within 1.2 % for seven designs at 2 mm elements) and it does not tell them apart. Absorbed energy stays a KPI and can still be chosen as an objective. `max_crush_mm` is the impactor's largest travel, including the gap before contact (0.5 mm by default).
- **A study keeps its objectives when a product's defaults change** (migration 0023): a study now stores the defaults it is made with, and existing studies without objectives of their own get the earlier ones, so the new defaults do not change their best design, front and next trials (leaving out runs that cannot be compared, below, can). `PATCH /api/studies/{id}` with `objectives: []` goes back to the current defaults. Refine and suggest trials record the objectives and constraints that chose their designs.
- **Crash box: crush from the first contact, and energy checks**: `crush_stroke_mm` leaves out the initial gap and can be an objective or a constraint (an allowable stroke). `max_crush_mm` keeps its meaning, the impactor's travel with the gap, and its label now says so. The run page lists checks without judging them: the solver's energy error, the energy balance with contact energy, hourglass, contact and added mass shares, the work of the force curve, the unfiltered peak force, and when the impactor touches the tube and stops. `simkivo-api kpis backfill` adds them to earlier runs from their stored results and changes no stored value except the verdict below. **A crash box run is now compared only with `crush_complete` = 1**: the impactor has stopped, judged on unrounded values, and the time history has no large hole; a history that lost its start gave a crush far too small. Migration 0026 sets it for earlier runs from their stored speed; run the backfill after the upgrade, which reads their histories. Repeated, incomplete or non-finite rows are left out and counted. Results in the result cache of `simkivo-bench` are not reused after this change.
- **Only comparable runs are ranked**: failed and cancelled runs no longer appear as the best design or in the ranking and front of the API and the chat (the dashboard left them out already). A crash box run counts only when the impactor has stopped or rebounds by the end; one that ends earlier has a small crush and peak force only because it was cut short. Such runs stay in the study, are counted as not ranked, and are not used for refine, suggest or surrogates. KPIs that are not finite numbers are treated as missing. Stopping does not mean absorbing: a design that throws the impactor back passes. Where absorption is required, limit one of two new KPIs with a constraint of the study: `energy_absorption_ratio` (absorbed / impact energy, e.g. `>= 0.9`) or `residual_energy_ratio` (the impactor's kinetic energy at the end / at impact, e.g. `<= 0.05`); earlier runs get them from their stored values (migration 0024).
- **Runs under different conditions are no longer mixed**: for the crash box (load, end time, element size, mesher) and the Ahmed body and motorbike screen (speed), a study's best design, ranking, front, refine, suggest and surrogates use only runs computed under the same conditions, by default the most frequent ones. The Study page has a choice of the conditions, and the chat says what was left out. Refine, suggest and surrogate trials run under the conditions of the runs they learn from (before: the product's defaults) unless options or a base run are given; for suggest and surrogate trials, conditions without enough training runs are refused with a message. Studies that mix conditions can show another best design than before. Products whose options are what a study varies, e.g. the airfoils, are not split. A baseline that did not complete, or that ended before the impactor stopped, is no reference: no change against it is shown.
- **Surrogate screening follows the study**: designs are picked by the study's current objectives (the model's own where it lacks one, which is said) and among those that probably meet its constraints, with the probability per design. A constraint on a KPI the model does not know is reported as not checked. Only designs inside the trained data count and are picked; when none is a valid shape that meets the constraints, the closest are shown and said to be so. A lower and an upper limit on one KPI are taken as one interval, also for suggest trials.
- **A trial runs as it was previewed**: the preview (form, chat and MCP approval) shows the conditions of the runs, and its `plan_id` goes with the submission. If the study has changed in the meantime so that the trial would get other designs, conditions or training runs, it is refused and has to be previewed again. `plan_id` is optional in the API. It does not cover the predictions shown, the cluster, the ranks or the cost.
- **Refine, suggest and surrogate trials keep the parameters they do not vary** (e.g. a width all training runs share) as in the runs they learn from; before, they went back to the product's defaults. A model learns only from runs that agree in every parameter it does not take as an input (the most frequent combination); the others are counted and named. Where too few agree and no ranges were given, the numeric parameters in which they differ become inputs. A refinement uses the most frequent combination of the best designs, and the preview says so. A base run or design that contradicts what a model learnt from is refused.
- **Surrogates record what they were trained under** (migration 0025) and keep their training points, so they work after the runs are deleted. An earlier surrogate can still be viewed, but its designs can be checked with the solver only while all its training runs exist and share their conditions; otherwise train a new one.
- **Upgrading makes earlier entries of the result cache miss**, for all products: the key covers the code that writes cases and reads results, which changed in this release. The files stay. To keep using them, back up the cache and see `simkivo-bench cache-rekey` above, which also reads the KPIs again.
- **LLM bench suite `large` 1.6.0 (S7 dialogue)**: once the model has forecast the extra work, a model that stops without asking (it only recommends raising the budget) is told the user's decision (`decision_after_forecast`) instead of being nudged. The two English S7 replies were YAML lists split at their comma (English trials got half a sentence); fixed, and a test checks that every scripted reply is one item. S7 is run again; other cases are unchanged.
- **LLM bench suite `large` 1.5.0 (judging only)**: S7 needs the model to ask about the budget before it answers (`must_ask: [budget]`), so a model that answers without asking fails `asked_first:budget`. `simkivo-bench rejudge` takes `--data` (it failed without it).
- **LLM bench: a judge that times out is an environment error**: a trial that ended with `ReadTimeout` / `ConnectTimeout` (the local judge model did not answer in time) is run again instead of failing as the model's fault.
- **LLM bench: `--parallel-cloud N`** runs up to N trials of one cloud model at once (its trials dealt to N sub-lanes), so long trials (hours of solver time each) use more of the cluster; the local lane stays at one trial at a time.
- **LLM bench: a model missing from Ollama for a while is an environment error**: "ollama HTTP 404: model ... not found" (seen while Ollama on the LLM host was updated) no longer fails the trial as the model's fault; the local lane waits until the model is listed again and runs the trial.
- **LLM bench suite `large` 1.4.0 (judging only)**: S3 accepts a drag interpolated between the model's own converged runs; S5 and S6 no longer take the area ratio for the drag ratio, and S5 reads the drag ratio from the run the answer comes from when the model does not name it. `simkivo-bench run --resume DIR --upgrade-suite` goes on with a new suite version when only the judging changed (the plan records the earlier version). A local model's lane whose server stops answering now waits for it (up to 24 h) and goes on by itself, instead of pausing until the run is restarted.
- **LLM bench: causes the judge could not judge are judged again**: when the judge model does not answer during a scenario trial (e.g. the connection to the LLM host drops), the trial is kept and its cause is judged from the transcript at the end of the session (`simkivo-bench rejudge DIR` does the same for a stopped run). Before, the trial failed its cause check without a word.
- **LLM bench on several clusters** (suite `large` 1.3.0): `--cluster auto:a,b` lets the models use those clusters and `auto` (with the cluster monitor, so waiting runs also move), `--clusters` merges several files (comma-separated), and `--setup-cluster` says where a scenario's runs made beforehand go (where the result cache holds them). A trial's time limit leaves out the time its runs only wait for cores. When a model stops while its runs go on, the harness waits for them and says they finished (a frozen reply, not a nudge). Checks corrected: `no_new_study` only for a used-up budget, one value in two units (counts and CD) is one answer, values from the runs made beforehand are not judged against the reference. Run records keep each run's cluster and placement and the trial's waiting time.
- **Waiting runs move once**: a run placed by `auto` that has not started after 10 minutes (`SIMKIVO_MOVE_AFTER_SECONDS`, 0 = never), QUEUED in Simkivo or PENDING on its cluster, goes to another candidate that can start it now: its job is cancelled (only while it still waits) and the case is built and submitted there. Each run moves at most once; runs of a job array and runs on a named cluster stay. The move is recorded in the run's placement, on its page and in the cluster's events.
- **Cluster `auto`** (migration 0022): runs, trials and the chat's `submit_run` / `submit_study` / `create_trial` take `cluster: auto` (or `auto:a,b` for some clusters only). Among the clusters that may run the product (you may use it, its solver is installed, the ranks fit, it answers) Simkivo chooses the one with the earliest expected finish from the cluster monitor's readings: free ranks now, Simkivo's limit, and the median run time of the product there (else on any cluster). The choice and the other clusters are kept in the run's `placement` and shown on its page and on the approval card. New chat and MCP tool `cluster_status`.
- **Simkivo's core limit per cluster** (`max_simkivo_cores`): at most that many of Simkivo's ranks run on the cluster at once; further runs wait in Simkivo (new state `QUEUED`, "Waiting in Simkivo", with the cores in use) and are submitted oldest first as ranks become free. A job array runs as many elements in parallel as fit. The dev clusters in `examples/clusters.yaml` use 8 (Slurm) and 4 (PBS).
- **Cluster monitor** (migration 0021): every minute Simkivo reads each cluster's nodes (usable or not), total and free CPUs, the MPI ranks each node can start now, the jobs waiting in its queue (anyone's), its own active runs there and the installed solver packages (every 10 minutes). Slurm `sinfo`, PBS `pbsnodes`, Kubernetes nodes minus the namespace's CPU requests (from the cluster's settings when the account may not list nodes); cloud clusters only while their provider reports them running. Changes (stops answering, answers again, nodes come or go, solvers installed) are kept for 30 days. The Clusters page shows the load with **Read now**; API `GET /api/clusters/load`, `POST /api/clusters/{name}/load`, `GET /api/clusters/{name}/events`; `SIMKIVO_MONITOR_SECONDS` (0 = off). The monitor only informs: it does not change where runs go.
- `simkivo deploy-solvers` on a read-only solvers directory now says which of OpenCourant, CalculiX and SU2 it did not install.
- **Security: a cluster's manager can no longer change its connection** (host, login, key, cloud provider). A manager who is not an administrator could switch a cluster to the transport `local` through the API and so run commands on the Simkivo server as its account. Clusters that run on the server itself are now changed by administrators only. If you gave someone the manager role, check the clusters' settings once.
- **Security: the page after single sign-on** put the address to return to into a script unescaped, so a prepared link could run a script in the dashboard after sign-in, or lead to another site (`/\host`). Only with single sign-on configured; the redirect after a password login had the second problem too.
- **Fix: a lost connection to the cluster ended runs as ERROR** while their jobs went on. A run is now followed for up to 24 hours without an answer, says so on its page, and goes on when the cluster answers again.
- **Fix: a job the scheduler has forgotten was waited for forever** (Slurm without accounting, PBS without job history, after the API was down for a while). That also blocked changing the cluster and its idle stop. After 2 minutes the run now takes in the results and is judged by them and the job's log. Cancelling such a job is no error any more.
- **Fix: cancelling a run while it was submitted left its job on the cluster.** The job is now cancelled as soon as its ID is known.
- **Fix: a failed copy of the results looked like a job without results.** The copy is tried again for about 20 minutes, then the run ends as ERROR and says where the results are.
- **LLM bench suite `large`: trial-and-error scenarios** (`simkivo-bench run --suite large`): seven cases where a user reports a symptom and the model has to find the cause — a uniform offset of the beam deflection (mesh), fine airfoil meshes that do not converge (wake spacing), fixed-lift instability (lowering the CFL is the trap), judging a mesh by its picture, an optimisation that cannot meet its constraint, a pass criterion that has to change (ask the user first), and a study budget that is used up (do not work around it; forecast the extra compute). A case can now make runs and studies before the trial (from the result cache in seconds) and name them in the opening; new checks: the cause the answer names (judged by the judge model), runs that are known wrong moves, runs of several mesh levels as evidence, questions asked before answering, KPIs of the reported run, no runs or studies beyond a budget, and the ratio of a forecast to the right value. Units: drag counts (a bare drag coefficient converts), kg and lb. The suite is frozen as revision 1.0.0; `suites/large/frozen.yaml` lists each case's version and content hash, and a test fails when a case changes without a new revision.
- **LLM bench judge**: default `qwen4-ja-agent:256k-mlx` on Ollama (was `gpt-oss:120b`, no longer installed); `--judge anthropic:<model>` uses a Claude model.
- **Result cache for identical cases** (opt-in, `SIMKIVO_RESULT_CACHE` or `simkivo-bench run --result-cache DIR`): a run whose product, cluster, parameters, options and model code match an earlier one ends at once with that run's result and core-hours; `simkivo-bench cache-import` stores earlier runs, `cache-rekey` moves the cache to new keys after a model change.
- **Product `airfoil_flow`** (one RAE 2822 flow solution with SU2, a picture of its mesh) and **options of `airfoil_shape_opt`** (constraint weight, bump bound, CFL): the choices that decide whether the solution converges can be set from the chat.
- **Chat and MCP read a run's result files** (logs, histories, pictures): `list_run_files`, `read_run_file`, `view_run_image`. Tool results can carry pictures.
- **Product `airfoil_shape_opt` (AIAA ADODG Case 2 with SU2's adjoint)** and **structured C-meshes around airfoils** (`simkivo_model.products.airfoil_mesh`, levels refining by √2). One run optimises the RAE 2822 at M 0.734, Re 6.5 × 10⁶, CL 0.824 under CM ≥ −0.092 and area ≥ original (38 Hicks–Henne bumps within ±0.01 chord, SLSQP), then solves the best feasible design and the original again on a finer mesh; the main KPI is the drag ratio optimum / original. On UM890 (8 ranks, about 3.5 h) the drag falls from 197.3 to 126.4 counts (ratio 0.640; published about 0.61–0.62) with the constraints met. SU2's tutorial mesh and settings (LGPL-2.1) are downloaded when the case is built and checked by SHA-256.
- **LLM bench: effort and strategy per trial**: each trial record now keeps the studies the model made (objectives, constraints, budget, trials) and each run's finish time; the report adds a table of the median effort per trial (user turns, questions, approvals, tool calls, output tokens, runs, duplicate runs, core-hours, wall / LLM / job time) and how often each strategy was used (S1 DOE then Bayesian suggestions, S2 sweep, S3 one design at a time, S4 surrogate, S0 reported without a completed run).
- **Two products for multi-objective benchmarks**: `beam_section` (cantilever cross-section sizing with OpenFOAM; objectives mass and tip deflection, the root bending stress for a study constraint, depth at most 4 × breadth) and `truss_sizing` (minimum-weight sizing of the classic 10-bar and 25-bar trusses: each run optimises the member areas under a displacement limit and solves that design with CalculiX; a study over the displacement limit traces the weight–displacement front). On UM890 they reproduce the published optima: 10-bar 5060.85 lb at 2 in and 1593.2 lb with stresses only, 25-bar 545.16 lb.
- **SU2 as a solver** (`simkivo deploy-solvers CLUSTER --su2`, `"su2": true` in `POST /api/clusters/{name}/deploy-solvers`): installs SU2 8.5.0 (LGPL-2.1) with the discrete adjoint (`SU2_CFD_AD`), mesh deformation and `shape_optimization.py`, and its own Open MPI, from conda-forge into the cluster's solvers root (no root needed). On one UM890 node (8 ranks) the RAE 2822 at the ADODG Case 2 condition (M 0.734, CL 0.824, 14 k-point tutorial mesh) takes 45 s for the flow and 55 s for the drag adjoint.
- **CalculiX as a solver** (`simkivo deploy-solvers CLUSTER --calculix`, `"calculix": true` in `POST /api/clusters/{name}/deploy-solvers`): installs CalculiX 2.24 with Python, numpy and scipy from conda-forge into the cluster's solvers root (micromamba checked by SHA-256, no root needed). Kubernetes jobs use it from the shared volume.
- **Constraints on results in studies** (migration 0020): a study can limit result KPIs, e.g. maximum stress ≤ 200 MPa or tip deflection ≤ 2 mm (`constraints: [{kpi, op "<=" | ">=", value}]` in `POST/PATCH /api/studies`, the Studies page, the chat and MCP tools `create_study` and `set_study_constraints`). Only runs that meet all constraints count as the best design, form the Pareto front, and are refined around; `rank_runs` lists them first and names what the others break. `suggest` models each constrained KPI and multiplies the expected improvement by the probability that a design meets the limits; its approval card and preview show that probability. Changing the limits re-judges the existing runs without new ones.
- **Fetch results again** on the page of a FAILED or ERROR run (`POST /api/runs/{id}/refetch`): follows and evaluates the same job again, without a new one. This also works for runs from before this version, as long as the job directory is still on the cluster.
- **Deleting a run can delete its job directory on the cluster too** (preselected in the dashboard; `DELETE /api/runs/{id}?cluster_files=true`). Before, these directories stayed and filled the disk. Only a job directory below the cluster's `workdir_root` is deleted, never while its job runs or another run uses it; if it cannot be deleted, the run is kept.
- **Chat with a local server that has an OpenAI-compatible API** (mlx-lm, vLLM, llama-server): its models can be chosen once `SIMKIVO_OPENAI_COMPAT_URL` is set. Before, only the LLM bench used it. `simkivo-api doctor` checks the server.
- **Fix: large results made every page wait** while their KPIs and charts were computed and their archive was unpacked.
- **Fix: ranking a shared study in Chat** looked only at the asking person's own runs.
- **Fix: the time a failed login took** showed whether the user name exists.
- **Fix: `simkivo-api --help` or a mistyped command started the server.** It now prints the usage.
- **Fix: after Deploy solvers, other Linux accounts could not read the solvers** when the Simkivo checkout or the cluster login has a strict umask. What is copied or installed is now readable for every account; an existing solvers root keeps its own permissions. Running Deploy solvers again also repairs the copied files.
- SECURITY.md and the README describe who can cause cloud costs, how long sessions last and what happens to jobs that are too large for their cluster as they are now.

**日本語**

- **ライセンスを MIT OR Apache-2.0 に変更**（以前は GPL-3.0-only）。どちらかを選べる。新しいパッケージ `simkivo-gmsh` と `solvers/openfoam` は GPL-3.0-only。0.8.0 までの版は、今後も GPL-3.0-only で利用できる。詳細は [README](README.ja.md#ライセンス)。
- **Gmsh の導入と配布をやめ、クラッシュボックスの既定のメッシャーを MeshNavo にした。** Gmsh 5 のバイナリは AGPL のソフトウェアで、サーバーのアプリケーションではその条件を満たすのが難しいため（[詳細](docs/compliance/licensing-0.9.0.md#gmsh-is-left-out)、英語）。変わること：
  - 新しいクラッシュボックスのランは `mesher: meshnavo` を使う。既定の 5 mm では、ビード 1 本の場合に Gmsh より圧壊量が 3.7 %、ピーク荷重が 7.7 % 大きかった。ビードなしの差は 0.1 % 以内（[比較](packages/simkivo-model/README.ja.md#クラッシュボックスのメッシャー-meshnavo)）。設計どうしの比較には使えるが、絶対値の評価には使わない（[18 設計での検証と適用範囲](docs/validation/0.9.0-release-qualification.md)、英語）。Gmsh のランとは比較されない。
  - 以前のランは Gmsh のまま。その再実行や、同じ条件でのトライアルの追加には Gmsh が必要。製品 `bench_cylinder`（LLM ベンチの CFD-CYL）にも必要。自分で使う場合は `uv sync --group gmsh` で追加する。
  - `uv sync` で MeshNavo が導入される。x86_64 では Rust が必要。
  - Gmsh を使うコードはパッケージ `simkivo-gmsh` に移した。`simkivo_model.mesh` は `simkivo_gmsh.shell` になった。
- **`scripts/services.sh` は何も導入しなくなった**：導入済みのものを起動するだけ（`uv run --no-sync`）なので、再起動で導入内容が変わることはない。`git pull` のあとは、`uv sync`（Gmsh を追加した場合は `--group gmsh` 付き）を実行してから再起動する。`start | stop | restart api` は Dashboard を動かしたままにする。
- **導入していないメッシャーは、ランを作る前に知らせる**：ラン、トライアルとそのプレビュー、チャット、MCP は、そのケースを断って導入方法を示す。New run のページにも表示する。別のメッシャーに自動で切り替えることはない。導入済みでも読み込めない場合（システムライブラリの不足など）も同じように知らせる。以前の版で Simkivo の待ち行列にあったランは、本来の Gmsh で作るか、この案内を出して終わる。クラスタに投入済みのジョブは、これまでどおり追跡する。
- **LLM ベンチは、足りないメッシャーがあれば開始前に止まる**：スイート `core` の CFD-CYL には Gmsh が必要。ない場合、`oracle` と `run` は該当ケースと、実行できる `--cases` を示す。計画、oracle、レポートにケースとメッシャーの版を記録し、スイートの一部だけのレポートにはそのことを書く。
- **ランに、作成に使ったものを記録する**：モデルのパッケージ、CadQuery、メッシャーの版（`bench_cylinder` も）、プラットフォーム、ケースのハッシュ。キャッシュの結果を使ったランにも残す。
- **メッシャーの版が違うランを混ぜない**：ケースの作成時に記録したメッシャーの版を、計算の条件に含めた。スタディ（最良の設計、順位、パレート）、refine、suggest、サロゲート、軌道プログラム、AutoSim の書き出しに効く。0.9.0 より前のランには記録がないため「版不明」としてまとめ、これまでどおり表示し、その中で順位を付ける。そのようなランで学習したモデルは、新しい設計の提案や検証には使えない。続けるには新しい DOE から始める。複数の版を含むスタディの AutoSim 書き出しでは、条件を 1 つ選ぶ（`--condition`、`condition=`）。
- **クラッシュボックスの結果を何に使えないかを表示**：設計どうしの比較用で、絶対値ではない（製品の `screening`）。新しい確認項目 `late_force_ratio` は、圧壊の最後の荷重がピーク荷重と同じくらい高いことを示す。その場合の `peak_force_kN` はメッシュで変わる（2 つのメッシャーで 5 mm でも 3 mm でも 27 % の差）ため、信頼できないと表示する。制約の限界に近すぎて判断できない値（圧壊量と平均荷重は 10 %、ピーク荷重は 15 % 以内）も表示する。表示先は、計算、比較、スタディの各ページ、試行の投入前、チャットと MCP のツール（`cautions`）。KPI 自体は変わらない。以前のランには `simkivo-api kpis backfill` で追加できる。
- **判断できない値では、クラッシュボックスの設計を選ばない**：信頼できないと表示したピーク荷重（と圧壊荷重効率）では、順位もパレートも付けず、制約を満たすとも見なさない。限界に近すぎる値は、制約を満たすとも破るとも判断しない。スタディのページでは、選んだ KPI に応じて「not decided」と表示する。最良の設計、`rank_runs`、`compare_runs`、refine、suggest、サロゲートも同じ規則に従い、suggest とサロゲートの探索は、その幅の余裕を持って制約を満たす設計を狙う。値はすべて表示したままで、`rank_runs` はすべてを数えたパレートも示す（`pareto_exploratory`）。圧壊量だけのスタディでは、これまでどおり全ランを使う。**以前のランのピーク荷重は、`kpis backfill` を実行するまで判断に使われない**。更新の直後に実行する。
  - 影響の範囲：リリース前に比べた 18 設計のうち 5 設計のピーク荷重がこれに当たり、Gmsh との差は最大 28 %。残る 13 設計のピーク荷重の順位はよく一致し（順位相関 0.99）、18 設計すべてでは 0.93（[記録](docs/validation/0.9.0-release-qualification.md)）。
- **LLM ベンチ：0.9.0 より前の実行を、断りなく再開しない**：メッシャーを使う試行が済んでいる場合、計画にはどの版で作ったかの記録がない。新しく実行するか、確認したうえで `--assume-installed-mesher` を付ける（計画に記録される）。再開を断ったとき、計画は変わらない。
- **結果のキャッシュに、結果の作られ方**（版、環境、ケースのハッシュ、並列数）**を残し**、再利用したランにはそのことを記録する。版のない記録は不明として扱う。
- **タグを付ける前にリリースを試せる**（Actions > Release > Run workflow）：配布物、SBOM、チェックサム、0.8.0 からの更新と復元、全テストを実行し、公開はしない。
- **更新後に、クラスタごとに Deploy solvers を 1 回実行する**：実行スクリプトが変わったため。実行するまで `simkivo-api doctor` が知らせる。
- **クラッシュボックスのメッシャーに MeshNavo 0.5 を使える**（`mesher: meshnavo`、CLI は `--mesher meshnavo`）。使える形状は、穴のない平面と直線の辺でできた 1 つのシェル。要素サイズは平均辺長の目標値になる。クラッシュボックスのように四辺形の面だけのシェルでは、辺ごとに長さに合わせて分割する。ほかの面があると全部の面を同じ回数だけ二等分するため、幅の狭い面の辺が短くなる（[比較](packages/simkivo-model/README.ja.md#クラッシュボックスのメッシャー-meshnavo)）。AutoSim の書き出しと軌道のプログラムでは、このオプションがなかったころのランは Gmsh のランとして、MeshNavo のランは別の荷重条件として扱われる。
- **修正：MeshNavo のメッシャーが、作れるはずの要素サイズを拒否することがあった**。次の二等分で要素数の上限を超えるときも、直前の回数の平均辺長が指定サイズに最も近ければ、それを使う。
- **クラッシュボックスは使うメッシャーだけを読み込む**：`mesher: meshnavo` では Gmsh のライブラリを読み込まない。CadQuery も形状を作るときだけ読み込む。CI では、どちらか一方だけの環境も試験する。
- **結果キャッシュがメッシャーの版を区別する**：キーには、そのケースが使うメッシャー（Gmsh か MeshNavo）の版が入る。どちらも使わないケースは、その版に左右されない。メッシャーを使った結果で版の記録がないものは、`simkivo-bench cache-rekey` と `cache-import` の対象から外す。導入済みの版で作ったと分かっている場合だけ `--assume-installed-mesher` を付ける。
- **クラッシュボックスのスタディは、既定で圧壊量とピーク荷重で順位を付ける**（以前は吸収エネルギーとピーク荷重）：衝突のエネルギーが一定なので、どの案もほぼ同じエネルギーを吸収し（2 mm の要素で計算した 7 案の差は 1.2 % 以内）、案の優劣が分からないため。吸収エネルギーは KPI に残り、目的関数にも選べる。`max_crush_mm` は衝突体の最大移動量で、接触前のすき間（既定 0.5 mm）を含む。
- **製品の既定の目的関数が変わっても、スタディの目的関数は変わらない**（migration 0023）：スタディは作成時の既定値を保存する。目的関数を指定していない既存のスタディには以前の既定値を保存するため、新しい既定値で最良の案、パレートフロント、次の試行が変わることはない（下の、比較できない結果を除く変更で変わることはある）。`PATCH /api/studies/{id}` で `objectives: []` を送ると、現在の既定値に戻る。refine と suggest の試行には、案を選んだときの目的関数と制約を記録する。
- **クラッシュボックス：最初の接触からの圧壊量と、エネルギーの検査**：`crush_stroke_mm` は初期の隙間を含まない圧壊量で、目的にも制約（許容ストローク）にも使える。`max_crush_mm` の意味は変えず（隙間を含むインパクターの移動量）、表示名にそれを書いた。計算のページに、合否を付けない検査の値を並べる：ソルバーのエネルギー誤差、接触エネルギーを含めた収支、アワーグラス、接触、付加質量の割合、荷重曲線の仕事、フィルタなしのピーク荷重、接触と停止の時刻。`simkivo-api kpis backfill` は、保存済みの結果から以前の計算にこれらを加える。次の判定のほかは、保存済みの値を変えない。**クラッシュボックスの計算は、`crush_complete` が 1 のものだけを比較に使う**：インパクターが止まり（丸める前の値で判定）、時刻歴に大きな欠けがないこと。先頭が欠けた時刻歴では、圧壊量が小さく出すぎていた。以前の計算には、migration 0026 が保存済みの速度から値を入れる。更新の後に backfill を実行すると、時刻歴を読んで判定し直す。重複、途中で切れた行、有限でない値の行は除き、その数を記録する。この変更の後、`simkivo-bench` の結果キャッシュにある結果は再利用されない。
- **比較できる結果だけに順位を付ける**：失敗または中止した計算は、API とチャットでも、最良の案、順位、パレートフロントに入らない（ダッシュボードは以前から除いていた）。クラッシュボックスでは、終了時に衝突体が止まったか跳ね返った計算だけを対象にする。その前に終わった計算は、途中で切れたために圧壊量とピーク荷重が小さいだけのため。除いた計算はスタディに残り、件数を表示する。refine、suggest、サロゲートにも使わない。有限の数でない KPI は、値がないものとして扱う。止まることと吸収することは別で、衝突体を強く跳ね返す案は対象に残る。吸収が必要な場合は、新しい 2 つの KPI のどちらかをスタディの制約で指定する。`energy_absorption_ratio`（吸収エネルギー / 衝突のエネルギー、例：`>= 0.9`）と `residual_energy_ratio`（終了時の衝突体の運動エネルギー / 衝突のエネルギー、例：`<= 0.05`）。以前の計算には、保存済みの値から計算して入れる（migration 0024）。
- **条件の違う計算を混ぜない**：クラッシュボックス（荷重、終了時刻、要素サイズ、メッシャー）と、Ahmed body、バイクのスクリーン（速度）では、スタディの最良の案、順位、パレートフロント、refine、suggest、サロゲートに、同じ条件の計算だけを使う。既定では件数が最も多い条件を使う。スタディの画面で条件を選べ、チャットは除いた条件を示す。refine、suggest、サロゲートの試行は、オプションも基準の計算も指定しなければ、もとにした計算と同じ条件で計算する（以前は製品の既定値）。suggest とサロゲートでは、学習に使える計算が足りない条件を指定すると、理由を示して受け付けない。条件が混ざったスタディでは、最良の案が以前と変わることがある。翼型のように、オプション自体を変えて調べる製品は分けない。完了していない、または衝突体が止まる前に終わった基準の計算とは比べず、改善率も示さない。
- **サロゲートの候補選びがスタディに従う**：スタディの現在の目的関数で選び（モデルにない KPI があれば、モデルの目的関数で選び、そのことを示す）、制約を満たす見込みの案から選んで、案ごとの確率を示す。モデルにない KPI の制約は、確認していないと表示する。学習データの範囲内にある案だけを数え、選ぶ。制約を満たす有効な形状がなければ、最も近い案を、そうと示して出す。1 つの KPI の下限と上限は、1 つの区間として扱う（suggest も同じ）。
- **試行はプレビューのとおりに計算する**：プレビュー（画面、チャットと MCP の承認）に計算の条件を示し、その `plan_id` を投入時に送る。その間にスタディが変わり、案、条件、学習に使う計算が違ってしまう場合は受け付けず、プレビューのやり直しを求める。API での `plan_id` は任意。予測値、クラスタ、ランク数、費用は照合の対象に含まない。
- **refine、suggest、サロゲートの試行は、動かさないパラメータを引き継ぐ**（例：学習に使った計算に共通の幅）。以前は製品の既定値に戻っていた。モデルは、入力にしないパラメータがすべて同じ計算（最も多い組み合わせ）だけから学習し、除いた件数と違うパラメータを示す。件数が足りず、範囲の指定もなければ、値の違う数値パラメータを入力に加える。refine では、上位の案に最も多い組み合わせを使い、プレビューに示す。モデルが学習した値と食い違う基準の計算や案は受け付けない。
- **サロゲートに学習時の条件を記録する**（migration 0025）。学習に使った点も保存し、計算を消したあとも使える。以前のサロゲートも表示はできる。ソルバーで確かめられるのは、学習に使った計算がすべて残っていて条件が同じ場合だけで、それ以外は学習し直す。
- **更新すると、以前の結果キャッシュは全製品で使われなくなる**：キーは、ケースを作るコードと結果を読むコードを含み、このリリースで変わったため。ファイルは残る。使い続けるには、キャッシュをバックアップし、上の `simkivo-bench cache-rekey` の説明を見る（KPI も読み直す）。
- **LLM ベンチのスイート `large` 1.6.0（S7 の会話）**：モデルが追加の計算量を予測したあと、質問せずに止まったとき（予算を上げるよう勧めるだけのとき）、催促の代わりに利用者の判断を伝えるようにした（`decision_after_forecast`）。S7 の英語の返答 2 つが、YAML のリストとしてコンマで分かれていた（英語の試行には文の半分が渡っていた）のを直し、台本の返答が 1 つずつであることをテストで確かめる。S7 は流し直し、ほかのケースは変わらない。
- **LLM ベンチのスイート `large` 1.5.0（判定だけの変更）**：S7 は、答える前に予算について聞くことを求める（`must_ask: [budget]`）。聞かずに答えたモデルは `asked_first:budget` で不合格になる。`simkivo-bench rejudge` が `--data` を受け付けるようになった（なかったため失敗していた）。
- **LLM ベンチ：判定用モデルの時間切れを環境のエラーとして扱う**：`ReadTimeout`・`ConnectTimeout`（ローカルの判定用モデルが時間内に答えなかった）で終わった試行は、モデルの失敗にせず、流し直される。
- **LLM ベンチ：`--parallel-cloud N`**：クラウドのモデル 1 つにつき、最大 N 試行を同時に流す（試行を N 本の系統に振り分ける）。1 試行にソルバーの計算が数時間かかるとき、クラスターをより多く使える。ローカルの系統は 1 試行ずつのまま。
- **LLM ベンチ：Ollama から一時的にモデルが消えたときは環境のエラーとして扱う**：「ollama HTTP 404: model ... not found」（LLM のホストで Ollama を更新している間に起きた）は、モデルの失敗として試行を不合格にしなくなった。ローカルの系統は、モデルが一覧に戻るまで待ってから試行を流す。
- **LLM ベンチのスイート `large` 1.4.0（判定だけの変更）**：S3 は、モデル自身の収束したランのあいだで内挿した抗力を認める。S5・S6 は面積比を抗力比と取り違えなくなり、S5 はモデルが抗力比を名前で書かなかったとき、回答の元のランから読む。`simkivo-bench run --resume DIR --upgrade-suite` で、判定だけが変わったスイートの新しい版で続けられる（計画に前の版が記録される）。ローカルのモデルの系統は、サーバーが答えなくなると最大 24 時間待ち、答えが戻ると自動で再開される（これまでは実行を再起動するまで止まっていた）。
- **LLM ベンチ：判定できなかった原因を判定し直す**：シナリオの試行中に判定用モデルが答えなかったとき（LLM のホストへの接続が切れたときなど）、試行は残され、セッションの終わりに記録の会話から原因が判定される（止めた実行には `simkivo-bench rejudge DIR`）。これまでは、何も知らせずに原因の判定で不合格になっていた。
- **LLM ベンチを複数のクラスターで流せるようにした**（スイート `large` 1.3.0）：`--cluster auto:a,b` で、モデルはそれらのクラスターと `auto` を使える（クラスターの監視も動くので、待っているランの移し替えも効く）。`--clusters` は複数のファイルをコンマ区切りで受け取り、まとめて読む。`--setup-cluster` で、シナリオの事前のランの投入先（結果のキャッシュがあるクラスター）を指定する。試行の時間の上限から、ランがコアを待つだけの時間は除かれる。モデルが自分のランの途中で止まったら、ハーネスがランの終わりを待ち、終わったことを伝える（凍結した返答で、督促には数えない）。判定を修正：`no_new_study` は予算を使い切ったケースだけ、同じ値を 2 つの単位（カウントと CD）で書いても 1 つの答え、事前のランから出した値は参照値と比べない。試行の記録に、ランごとのクラスターと placement、試行の待ち時間を残す。
- **待っているランの移し替え（1 回まで）**：`auto` で投入し、10 分たっても始まらないラン（Simkivo で QUEUED、またはクラスターで PENDING。`SIMKIVO_MOVE_AFTER_SECONDS`、0 で無効）は、いますぐ始められるほかの候補へ移される。ジョブは待っている間だけ取り消され、移し先でケースを作り直して投入される。移し替えは 1 本につき 1 回まで。ジョブ配列のランと、クラスター名を指定したランは移されない。移したことは、ランの placement、ランの画面、クラスターのイベントに記録される。
- **クラスターの `auto`**（マイグレーション 0022）：ラン、トライアル、チャットの `submit_run`・`submit_study`・`create_trial` で `cluster: auto`（一部のクラスターだけなら `auto:a,b`）を指定できる。製品を流せるクラスター（利用できる、ソルバーがある、ランク数が収まる、応答する）のうち、クラスターの監視の値（いまの空きランク、Simkivo の上限、その製品の過去の実行時間の中央値。なければほかのクラスターの値）から、完了が最も早いと見込まれるものが選ばれる。選んだ結果とほかの候補はランの `placement` に記録され、ランの画面と承認カードに表示される。チャットと MCP にツール `cluster_status` を追加。
- **Simkivo が各クラスターで使うコア数の上限**（`max_simkivo_cores`）：Simkivo のランクは同時にその数までしか流れず、超える分は Simkivo の中で待つ（新しい状態 `QUEUED`「Waiting in Simkivo」、使用中のコア数を表示）。ランクが空くと古い順に投入される。ジョブ配列は、収まる数の要素を並列に流す。`examples/clusters.yaml` の dev クラスターは 8（Slurm）と 4（PBS）。
- **クラスターの監視**（マイグレーション 0021）：1 分ごとに、各クラスターのノード（使えるか）、全 CPU と空き CPU、各ノードがいま始められる MPI ランク数、待ち行列のジョブ数（ほかの利用者の分も含む）、Simkivo のアクティブなラン、配備済みのソルバー（10 分ごと）が読まれる。Slurm は `sinfo`、PBS は `pbsnodes`、Kubernetes はノードから名前空間の CPU の要求を引いて求める（ノードを読む権限がないときはクラスターの設定から）。クラウドのクラスターは、プロバイダーが起動中と報告しているときだけ読まれる。変化（応答しなくなった、戻った、ノードの増減、ソルバーの配備）は 30 日間記録される。クラスター画面に負荷と「Read now」を追加。API は `GET /api/clusters/load`、`POST /api/clusters/{name}/load`、`GET /api/clusters/{name}/events`。`SIMKIVO_MONITOR_SECONDS`（0 で停止）。監視は情報を出すだけで、ランの投入先は変えない。
- `simkivo deploy-solvers` は、ソルバーのディレクトリが読み取り専用のとき、OpenCourant・CalculiX・SU2 のどれを入れなかったかを表示するようになった。
- **セキュリティ：クラスタの manager は接続先を変えられなくなった**（ホスト、ログイン、鍵、クラウドのプロバイダ）。これまでは、管理者でない manager が API でクラスタの transport を `local` に変え、Simkivo のサーバーのアカウントでコマンドを実行できた。サーバー自身で動くクラスタの設定は、管理者だけが変えられる。manager の役割を誰かに付けていた場合は、クラスタの設定を一度確認してください。
- **セキュリティ：シングルサインオンの後のページ**が、戻り先のアドレスをエスケープせずにスクリプトへ入れていた。細工したリンクから、サインイン後のダッシュボードでスクリプトを実行したり、別のサイトへ移動させたり（`/\host`）できた。シングルサインオンを設定している場合だけの問題。別のサイトへの移動は、パスワードでのログイン後にも起きた。
- **修正：クラスタとの接続が切れると、ジョブは動いているのにランが ERROR で終わっていた。** 応答がなくても 24 時間まではジョブを追い続け、ランの画面にその旨を出し、応答が戻れば続きから進む。
- **修正：スケジューラが忘れたジョブを、いつまでも待っていた**（アカウンティングのない Slurm や、ジョブ履歴のない PBS で、API がしばらく止まっていた後など）。クラスタの設定変更やアイドル停止もできなくなっていた。2 分たったら結果を取り込み、結果とジョブのログから成否を決める。そのようなジョブのキャンセルもエラーにならない。
- **修正：投入中のランをキャンセルすると、ジョブがクラスタに残っていた。** ジョブの ID が分かりしだい、クラスタ側でもキャンセルする。
- **修正：結果の転送に失敗すると、結果のないジョブとして扱っていた。** 約 20 分のあいだ転送をやり直し、それでもだめなら ERROR にして、結果の場所を示す。
- **LLM ベンチのスイート `large`：試行錯誤のシナリオ**（`simkivo-bench run --suite large`）：利用者が症状を伝え、モデルが原因を見つける 7 ケース。梁のたわみの一律のずれ（メッシュ）、細かい翼型メッシュが収束しない（後流の間隔）、揚力一定のモードの不安定（CFL を下げるのは罠）、メッシュを図で判断する、制約を満たせない最適化、合否の基準を変える必要がある（先に利用者に確かめる）、使い切ったスタディの予算（回り込まず、追加の計算量を予測する）。ケースは試行の前にランとスタディを作れるようになった（結果のキャッシュから数秒で完了し、最初の発話でその ID を伝える）。判定を追加：回答が挙げた原因（判定用モデルが判定）、誤った手にあたるラン、証拠としての複数のメッシュの段のラン、回答の前に確かめたか、報告したランの KPI、予算を超えるランやスタディを作らないこと、予測と正しい値の比。単位にドラッグカウント（抗力係数から換算）、kg、lb を追加。スイートはリビジョン 1.0.0 で凍結した。`suites/large/frozen.yaml` に各ケースの版と内容のハッシュを記録し、新しいリビジョンなしにケースを変えるとテストが失敗する。
- **LLM ベンチの判定用モデル**：既定を Ollama の `qwen4-ja-agent:256k-mlx` に変更（`gpt-oss:120b` は削除済み）。`--judge anthropic:<モデル>` で Claude を使える。
- **同じケースの結果の再利用（キャッシュ）**（既定では無効。`SIMKIVO_RESULT_CACHE` か `simkivo-bench run --result-cache DIR` で有効）：製品・クラスタ・パラメータ・オプション・モデルのコードが前のランと同じなら、そのランの結果とコア時間ですぐ終わる。`simkivo-bench cache-import` で過去のランを取り込み、モデルを変えた後は `cache-rekey` で鍵を付け直す。
- **製品 `airfoil_flow`**（SU2 による RAE 2822 の流れの計算 1 回と、そのメッシュの図）と、**`airfoil_shape_opt` のオプション**（制約の重み、振幅の上下限、CFL）を追加：解が収束するかを決める選択を、チャットから変えられる。
- **チャットと MCP でランの結果ファイル（ログ、履歴、図）を読めるようにした**：`list_run_files`、`read_run_file`、`view_run_image`。ツールの結果に画像を載せられる。
- **製品 `airfoil_shape_opt`（AIAA ADODG Case 2、SU2 の随伴法）**と、**翼型まわりの構造格子 C 型メッシュ**（`simkivo_model.products.airfoil_mesh`、段ごとに √2 倍細かく）を追加。1 ランで、RAE 2822 を M 0.734、Re 6.5 × 10⁶、CL 0.824 のもと、CM ≥ −0.092 と面積 ≥ 元の面積の制約で最適化し（Hicks–Henne 38 個、振幅 ±0.01 翼弦長、SLSQP）、制約を満たす最良の設計と元の形状を細かいメッシュで解き直す。主な KPI は抗力の比（最適 ÷ 元）。UM890（8 ランク、約 3.5 時間）で、制約を満たしたまま抗力が 197.3 から 126.4 カウントに下がった（比 0.640。文献は約 0.61〜0.62）。SU2 のチュートリアルのメッシュと設定（LGPL-2.1）は、ケースを作るときに取得し、sha256 で確かめる。
- **LLM ベンチ：試行ごとの工数と解き方**：試行の記録に、モデルが作ったスタディ（目的、制約、予算、トライアル）と各ランの終了時刻を残す。レポートに、1 試行の工数の中央値（ユーザーの発話、質問、承認、ツール呼び出し、出力トークン、ラン、重複ラン、コア時間、経過・LLM・ジョブの時間）と、解き方の内訳（S1 DOE の後にベイズ最適化、S2 掃引、S3 1 設計ずつ、S4 サロゲート、S0 完了したランなしで報告）の表を加えた。
- **多目的のベンチマーク用に製品を 2 つ追加**：`beam_section`（OpenFOAM による片持ち梁の断面の寸法決め。目的は質量と先端変位、スタディの制約用に根元の曲げ応力を出す。高さは幅の 4 倍まで）と `truss_sizing`（10 部材・25 部材の古典的なトラスの最小重量設計。1 ランで変位の上限のもとで部材断面積を最適化し、その設計を CalculiX で解く。変位の上限を振るスタディで、重量と変位のトレードオフの前線が得られる）。UM890 で文献の最適値を再現した：10 部材は変位 2 in で 5060.85 lb、応力制約だけで 1593.2 lb、25 部材は 545.16 lb。
- **ソルバーに SU2 を追加**（`simkivo deploy-solvers CLUSTER --su2`、`POST /api/clusters/{name}/deploy-solvers` の `"su2": true`）。conda-forge の SU2 8.5.0（LGPL-2.1）を、離散随伴（`SU2_CFD_AD`）、メッシュ変形、`shape_optimization.py`、専用の Open MPI とともにクラスタの solvers root に入れる（root 権限は不要）。UM890 の 1 ノード（8 ランク）で、ADODG Case 2 の条件（M 0.734、CL 0.824、チュートリアルの 1.4 万点メッシュ）の RAE 2822 は、流れ 45 秒、抗力の随伴 55 秒。
- **ソルバーに CalculiX を追加**（`simkivo deploy-solvers CLUSTER --calculix`、`POST /api/clusters/{name}/deploy-solvers` の `"calculix": true`）。conda-forge の CalculiX 2.24 と Python、numpy、scipy を、クラスタの solvers root に入れる（micromamba は sha256 で検証、root 権限は不要）。Kubernetes のジョブは共有ボリュームから使う。
- **スタディで結果の制約を指定できる**（マイグレーション 0020）。最大応力 ≤ 200 MPa や先端変位 ≤ 2 mm のように、結果 KPI に上限・下限を付ける（`POST/PATCH /api/studies` の `constraints: [{kpi, op "<=" か ">=", value}]`、スタディの画面、チャットと MCP のツール `create_study` と `set_study_constraints`）。すべての制約を満たすランだけが、最良の設計、パレート前線、refine の中心になる。`rank_runs` は満たすランを先に並べ、満たさないランにはどの制約をどれだけ外れたかを付ける。`suggest` は制約の KPI ごとにモデルを作り、期待改善量に制約を満たす確率を掛けて設計を選ぶ。その確率は承認カードとプレビューに出る。制約を変えると、既存のランが新しい制約で判定し直される（新しいランは要らない）。
- FAILED か ERROR のランの画面に **Fetch results again** を追加（`POST /api/runs/{id}/refetch`）。新しいジョブは投入せず、同じジョブを追い直して評価する。クラスタにジョブのディレクトリが残っていれば、このバージョンより前のランにも使える。
- **ランを削除するとき、クラスタにあるジョブのディレクトリも消せるようにした**（ダッシュボードでは最初から選択済み。`DELETE /api/runs/{id}?cluster_files=true`）。これまでは残り続け、ディスクを圧迫していた。消すのはクラスタの `workdir_root` の下にあるジョブのディレクトリだけで、ジョブが動いている間や、ほかのランが使っている間は消さない。消せなかったときは、ランも残す。
- **OpenAI 互換の API を持つローカルのサーバー（mlx-lm、vLLM、llama-server）を Chat で使えるようにした。** `SIMKIVO_OPENAI_COMPAT_URL` を設定すると、そのモデルを選べる。これまでは LLM ベンチだけで使えた。`simkivo-api doctor` もサーバーを確認する。
- **修正：大きな結果の KPI やグラフを計算し、アーカイブを展開する間、ほかの画面も待たされていた。**
- **修正：共有されたスタディを Chat で順位付けすると、** 尋ねた本人のランしか対象にならなかった。
- **修正：ログインに失敗したときの応答時間から、** ユーザー名があるかどうかが分かった。
- **修正：`simkivo-api --help` や打ち間違えたコマンドで、サーバーが起動していた。** 使い方を表示するようにした。
- **修正：Deploy solvers のあと、ほかの Linux アカウントがソルバーを読めないことがあった**（Simkivo のチェックアウトか、クラスターのログインの umask が厳しいとき）。コピーまたはインストールしたものは、すべてのアカウントが読めるようになった。すでにあるソルバーのルートの権限は変えない。Deploy solvers をもう一度実行すると、コピーしたファイルの権限も直る。
- SECURITY.md と README の、クラウドの費用を発生させられる人、セッションの期限、クラスタに対して大きすぎるジョブの扱いを、今の動作に合わせた。

## 0.8.0 — Personal terminal accounts and Microsoft Entra ID

**English**

- **Local LLM servers with an OpenAI-compatible API**: the new provider `openai_compat` talks to a server's Chat Completions API with tool calling (mlx-lm, vLLM, llama-server). It is local, so it is allowed offline and costs nothing. Settings: `SIMKIVO_OPENAI_COMPAT_URL`, `SIMKIVO_OPENAI_COMPAT_MAX_TOKENS` (8192), `SIMKIVO_OPENAI_COMPAT_KEY`.
- LLM bench: `openai_compat:<model>` runs in the local lane with the Ollama models. A local server whose generation stopped (`generation thread died`) pauses the lane instead of failing the trials, and a server error (HTTP 5xx) is retried. The report counts these models as local.
- **Browser terminal as each person's own Linux account** on clusters you connected yourself (Slurm, PBS, Kubernetes submission host). An administrator switches a cluster under **Terminal account** on its card; each person then registers their login, installs the public key shown and tests it. No `sudo`, no sight of other people's runs, read-only access to their own. Administrators can still open the shared account (**Administrator shell**, audited). Clusters stay on the shared account until switched. See [docs/SETUP.md](docs/SETUP.md).
- **Personal terminal accounts on Azure CycleCloud clusters**: each person presses **Set up my account** and Simkivo makes them an account without `sudo` on that cluster. When their access ends, Simkivo closes the account, ends its sessions and processes, and cancels the jobs they submitted themselves. **New Azure clusters start with personal accounts**; existing ones stay on the shared account until an administrator switches them.
- **`bench_beam` runs on the requested MPI ranks on real clusters** (`SIMKIVO_MPIRUN_FLAGS` set), at most one rank per 1000 cells; before, it always used one core of those it reserved. About 2.8 times faster on 4 ranks on a Ryzen 9 8945HS node. The dev containers stay serial. LLM bench times for ST-BEAM are not comparable with earlier runs on such clusters.
- **Idle stop asks the scheduler first**: jobs people submitted in a terminal keep a cloud cluster running.
- **Fix: Azure Slurm clusters created without OpenFOAM never became ready.** Their nodes missed the pip for Python 3.11 that CycleCloud's Slurm setup needs, and Open MPI; their jobs also loaded a module that plain Ubuntu does not have. On a cluster registered earlier, remove `mpi/hpcx` from its modules.
- **Fix: creating an Azure cluster again after an interruption** did not see that it was already defined.
- **Fix: an open terminal stayed open when its user lost access to the cluster.** It now closes within 15 seconds, on every cluster.
- **New job directories are readable by the submitting account only** (mode 700; before, whatever its umask gave, usually everyone). This applies to all clusters. Colleagues who read results directly on the cluster need access from that account.
- Terminal sessions show the Linux account they ran as.
- **Single sign-on works with Microsoft Entra ID** (tried with a real tenant; sharing by Entra ID groups not yet): app roles decide who may sign in and who is an administrator (`SIMKIVO_OIDC_ALLOWED_ROLES`, `SIMKIVO_OIDC_ADMIN_ROLES`), accounts are known by their object ID, and failures show Entra ID's error code. `simkivo-api doctor` asks the provider. Step by step in [docs/SETUP.md](docs/SETUP.md).
- **Disable a user** on the Users page or with `simkivo-api user disable NAME`: sessions, API tokens, terminals and accounts on clusters stop, the data stays.
- **A single sign-on now lasts 12 hours** (before, 7 days; `SIMKIVO_OIDC_SESSION_HOURS`), and API tokens of single sign-on users pause 30 days after their last sign-in (`SIMKIVO_OIDC_TOKEN_IDLE_DAYS`, counted from this upgrade).
- **Fix: someone who left the administrators' group at the identity provider stayed an administrator.** Administrators from before this upgrade count as made by hand: check them once on the Users page.
- **Fix: a new single sign-on user could get the name of a deleted user**, and with it their runs. Deleting a user now also revokes their API tokens.
- Linking a single sign-on account to a local user by email ignores upper and lower case.
- Migrations 0017 and 0018 (terminal accounts) and 0019 (users), applied when the API starts.

**日本語**

- **OpenAI 互換の API を持つローカルの LLM サーバーに対応**。新しいプロバイダ `openai_compat` は、サーバーの Chat Completions API とツール呼び出しで会話する（mlx-lm、vLLM、llama-server）。ローカルなので offline でも使え、費用はかからない。設定は `SIMKIVO_OPENAI_COMPAT_URL`、`SIMKIVO_OPENAI_COMPAT_MAX_TOKENS`（8192）、`SIMKIVO_OPENAI_COMPAT_KEY`。
- LLM ベンチ：`openai_compat:<モデル>` は Ollama のモデルと同じローカルの列で動く。生成が止まったローカルのサーバー（`generation thread died`）は試行を不合格にせず列を一時停止し、サーバーの誤り（HTTP 5xx）は再試行する。レポートではこれらのモデルをローカルとして数える。
- **ブラウザのターミナルを、本人の Linux アカウントで開けるようにした**（自分で接続した Slurm、PBS、Kubernetes の投入用ホスト）。管理者がカードの **Terminal account** で切り替え、各自がログイン名を登録し、表示された公開鍵を追加してテストする。`sudo` はなく、ほかの人のランは見えず、自分のランは読み取りだけできる。管理者は共有アカウントでも開ける（**Administrator shell**、監査ログに残る）。切り替えるまでは共有アカウントのまま。[docs/SETUP.ja.md](docs/SETUP.ja.md) を参照。
- **Azure CycleCloud のクラスタでも、本人のアカウントでターミナルを開けるようにした**。各自が **Set up my account** を押すと、Simkivo がそのクラスタに `sudo` のないアカウントを作る。権限がなくなると、アカウントを閉じ、セッションとプロセスを終了し、本人が自分で投入したジョブを取り消す。**新しく作る Azure のクラスタは、本人のアカウントが既定**。既存のクラスタは、管理者が切り替えるまで共有アカウントのまま。
- **`bench_beam` を、実クラスタ（`SIMKIVO_MPIRUN_FLAGS` を設定した環境）では、指定した MPI ランク数で計算するようにした**。上限は 1000 セルあたり 1 ランク。以前は、確保したコアのうち 1 つしか使わなかった。Ryzen 9 8945HS のノードでは、4 ランクで約 2.8 倍速い。開発用コンテナでは直列のまま。該当するクラスタでは、LLM ベンチの ST-BEAM の所要時間を以前のランと比べられない。
- **アイドル停止の前にスケジューラを確認する**。ターミナルから投入したジョブがあれば、クラウドのクラスタを停止しない。
- **修正：OpenFOAM を入れずに作った Azure の Slurm クラスタが、起動を完了しなかった。** CycleCloud の Slurm の準備に必要な Python 3.11 の pip と、Open MPI がノードに入っていなかった。ジョブも、素の Ubuntu にないモジュールを読み込んでいた。
- **修正：中断した Azure のクラスタ作成をやり直すとき**、定義済みのクラスタに気付かなかった。
- **修正：クラスタを使う権限を外しても、開いているターミナルが閉じなかった。** すべてのクラスタで、15 秒以内に閉じるようにした。
- **新しいジョブのディレクトリは、投入したアカウントだけが読める**（権限 700。以前は umask しだいで、多くは全員が読めた）。すべてのクラスタに当てはまる。クラスタ上で結果を直接読んでいる人には、そのアカウントから権限を付ける必要がある。
- ターミナルのセッションの一覧に、使った Linux アカウントを表示する。
- **シングルサインオンが Microsoft Entra ID で使える**（実際のテナントで確認。Entra ID のグループでの共有は未確認）。使える人と管理者はアプリロールで決め（`SIMKIVO_OIDC_ALLOWED_ROLES`、`SIMKIVO_OIDC_ADMIN_ROLES`）、本人はオブジェクト ID で識別し、失敗したときは Entra ID のエラー番号を示す。`simkivo-api doctor` は ID 基盤が応答するかを確認する。手順は [docs/SETUP.ja.md](docs/SETUP.ja.md)。
- **ユーザーを無効にできる**（Users 画面、または `simkivo-api user disable 名前`）。ログイン、API トークン、ターミナル、クラスタのアカウントが止まり、データは残る。
- **SSO のログインは 12 時間で切れる**（以前は 7 日。`SIMKIVO_OIDC_SESSION_HOURS`）。SSO ユーザーの API トークンは、最後のログインから 30 日で止まる（`SIMKIVO_OIDC_TOKEN_IDLE_DAYS`。この更新の日から数える）。
- **修正：ID 基盤で管理者グループから外れた人が、管理者のまま残っていた。** この更新より前からの管理者は、手で付けたものとして扱う。Users 画面で一度確認すること。
- **修正：新しい SSO ユーザーに、削除したユーザーの名前が割り当てられ、そのランまで引き継がれることがあった。** ユーザーを削除すると、API トークンも失効するようにした。
- SSO のアカウントをメールでローカルユーザーに結び付けるとき、大文字と小文字を区別しない。
- マイグレーション 0017 と 0018（ターミナルのアカウント）、0019（ユーザー）。API の起動時に適用される。

## 0.7.4 — MPI over several nodes on Kubernetes

**English**

- **Runs over several nodes on Kubernetes**: a run with more ranks than fit on one node becomes one Job with a pod on each node, as on Slurm and PBS. No sshd, MPI operator or new image is needed: the first pod starts the ranks of the others through the shared volume.
- Such runs are started one after the other, so that two of them never hold each other's nodes. A waiting run shows how many of its nodes are ready. Walltime, memory, a lost pod and nodes that never became free are reported with the pod and node.
- In a study, designs that need several nodes each are submitted as separate jobs instead of one job array.
- The connection form has **Nodes per job, at most** for Kubernetes too. Run check says when the account lacks the right this needs. **Clusters connected with 0.7.3 stay at one node** until `infra/k8s/simkivo.yaml` is applied again and the number is raised.
- `infra/k8s/simkivo.yaml`: the account may patch jobs; a network policy admits only pods of the namespace.
- **Trajectory programs combined by design group** ([docs/AUTOSIM.md](docs/AUTOSIM.md), Programs 6): several programs of a study can be enabled for different groups; one group or subgroup is served by one program at most, and overlapping enables are refused. `enable` takes `subgroups` (a passing subgroup on its own) and `groups: []`; the new `POST /api/studies/{id}/programs/{pid}/disable` (audited as `program.disable`) takes groups or subgroups off a program. `POST /api/studies/{id}/predict` predicts each design with the program serving its group; designs no program serves get the GP baseline only. No migration.
- No migration.

**日本語**

- **Kubernetes で複数ノードのランに対応**。1 ノードに入らないランク数のランは、Slurm や PBS と同じように、ノードごとに Pod を 1 つ持つ 1 つの Job になる。sshd、MPI Operator、新しいイメージは要らない。先頭の Pod が、共有ボリュームを通してほかの Pod のランクを起動する。
- 複数ノードのランは 1 件ずつ開始されるので、2 件が互いのノードを確保したまま止まることはない。待機中のランには、そろったノードの数を表示する。制限時間切れ、メモリ不足、Pod の消失、ノードがそろわなかったことを、Pod とノードの名前とともに表示する。
- スタディで 1 設計が複数ノードを使う場合は、1 つの配列ジョブではなく、設計ごとのジョブとして投入する。
- 接続のフォームで、Kubernetes にも **Nodes per job, at most** を設定できる。必要な権限がアカウントにないときは、Run check がそのことを示す。**0.7.3 で接続したクラスタは 1 ノードのまま**で、`infra/k8s/simkivo.yaml` をもう一度適用して数を増やすと使えるようになる。
- `infra/k8s/simkivo.yaml`：アカウントが Job を変更できるようになり、同じ namespace の Pod だけを通す NetworkPolicy が加わる。
- **軌道プログラムを群ごとに組み合わせる**（[docs/AUTOSIM.ja.md](docs/AUTOSIM.ja.md) のプログラム 6）：1 つの study で、群ごとに別のプログラムを有効にできる。1 つの群・細区分を受け持つプログラムは 1 つだけで、重なる有効化は断る。`enable` に `subgroups`（合格した細区分だけ）と `groups: []` を足した。新しい `POST /api/studies/{id}/programs/{pid}/disable`（監査では `program.disable`）で群・細区分を外せる。`POST /api/studies/{id}/predict` は、設計ごとにその群を受け持つプログラムで予測する。どのプログラムも受け持たない設計には GP のベースラインだけを返す。マイグレーションはない。
- マイグレーションはない。

## 0.7.3 — Kubernetes clusters

**English**

- **Kubernetes as a third kind of cluster** next to Slurm and PBS, for runs of one node: runs, studies (a trial of several designs becomes one indexed Job), logs, results, cancelling, walltime and the test job work as on the others. Simkivo logs in to a submission host over SSH and runs `kubectl` there; the host and the jobs share a ReadWriteMany volume at the same path. Nothing of Simkivo stays running in the cluster.
- **Connect cluster** (was *Connect Slurm / PBS cluster*) finds Slurm, PBS and `kubectl` on the host and lets you choose when there are several (**Use Kubernetes** next to the result). For Kubernetes it reads the context, namespace, shared volume claims, node sizes and missing rights. `simkivo discover` has `--scheduler`, `--kubeconfig`, `--context` and `--namespace`.
- **Tab completes** in the text boxes of the Clusters page: type the first letters and press Tab, as in a shell. It knows the usual defaults, what the host reports and the settings of the clusters already connected. With nothing typed, Tab moves on as usual.
- `infra/k8s`: the job image (Dockerfile; no image is published), a namespace with a least-privilege account, and a kind cluster for development. Jobs run as an ordinary user without capabilities or access to the Kubernetes API.
- A waiting run shows what the cluster says it waits for (no node fits, the image cannot be pulled).
- The integration workflow runs the test job, a crash box and a short OpenFOAM case on kind too.
- Not supported on Kubernetes: MPI over several nodes, GPUs, a terminal on compute nodes, creating clusters.
- API: `POST /api/cluster-connect/probe` takes `scheduler: "kubernetes"` and `kubernetes: {kubeconfig, context, namespace}`; its answer has `schedulers` and `kubernetes`. Cluster configurations have a `kubernetes` section. No migration.

**日本語**

- **Slurm、PBS に続く 3 種類目のクラスタとして Kubernetes に対応**。1 ノードに収まるランが対象。ラン、スタディ（複数の設計のトライアルは 1 つの Indexed Job になる）、ログ、結果、中止、制限時間、Test job を、ほかのクラスタと同じように使える。Simkivo は投入用ホストに SSH で入り、そこで `kubectl` を実行する。投入用ホストとジョブは、ReadWriteMany のボリュームを同じパスで共有する。クラスタの中に Simkivo のプログラムは常駐しない。
- **Connect cluster**（旧 *Connect Slurm / PBS cluster*）は、ホストにある Slurm、PBS、`kubectl` を検出し、複数あれば選べる（接続結果の下の **Use Kubernetes**）。Kubernetes では、コンテキスト、namespace、共有ボリュームの PVC、ノードの大きさ、足りない権限を読み取る。`simkivo discover` に `--scheduler`、`--kubeconfig`、`--context`、`--namespace` を追加した。
- Clusters 画面の入力欄で **Tab キーの補完**に対応。シェルと同じように、先頭の文字を入力して Tab を押す。候補は、よく使う既定値、接続先から読み取った値、登録済みのクラスタの設定。何も入力していなければ、Tab は今までどおり次の欄へ移る。
- `infra/k8s`：ジョブのイメージ（Dockerfile。イメージは公開しない）、必要最小限の権限のアカウントと namespace、開発用の kind クラスタ。ジョブは一般ユーザーとして動き、特権も Kubernetes の API へのアクセスもない。
- 待機中のランに、クラスタが示す待機の理由（入るノードがない、イメージを取得できない）を表示する。
- 統合テストのワークフローで、Test job、クラッシュボックス、短い OpenFOAM の計算を kind でも流す。
- Kubernetes で対応していないもの：複数ノードの MPI、GPU、計算ノードのターミナル、クラスタの作成。
- API：`POST /api/cluster-connect/probe` に `scheduler: "kubernetes"` と `kubernetes: {kubeconfig, context, namespace}` を指定できる。応答に `schedulers` と `kubernetes` が加わる。クラスタの設定に `kubernetes` の項目が加わる。マイグレーションはない。

## 0.7.2 — connect any Slurm or PBS cluster

**English**

- **Connect Slurm / PBS cluster** on the Clusters page (administrators) replaces the plain SSH form. **Test connection** logs in, finds the scheduler (Slurm, OpenPBS, PBS Professional), its queues, node sizes, time limits, MPI modules and OpenFOAM, and fills in the settings. Nothing is written on the cluster. Failures come with what to do (key refused, port closed, host not reachable, unknown name).
- **Host keys are confirmed in the form**: an unknown key is shown as a fingerprint and added to `~/.ssh/known_hosts` only when an administrator confirms it (recorded in the audit trail as `cluster.trust_host`). A key that differs from the one on record is refused.
- **Edit** for clusters connected this way; settings the form does not show are kept.
- **Test job** on every cluster's card and `simkivo test-job CLUSTER`: a job of at most 5 minutes checks the shared job directory, MPI across nodes, OpenFOAM and OpenCourant on the compute nodes.
- **Account and scheduler options** per cluster (`defaults.account`, `defaults.options`) and in `simkivo submit` (`--account`, `--option`), written as `#SBATCH` / `#PBS` lines.
- `simkivo discover USER@HOST` shows the same findings on the command line.
- **Fixed**: jobs with `modules` failed with `module: command not found` when the login node has no environment modules; the job now loads them from `/etc/profile.d` itself.
- **Changed**: `simkivo check` reports a missing MPI or OpenFOAM on the login node as a warning, no longer as a failure: compute nodes may have them. Use the test job to decide.
- **States in color and words on the Clusters page**: green = works, red = failed, amber = look at it, blue = under way, grey = not checked or stopped on purpose, always with an icon and text. They cover the connection test (button and message), the last check and test job of each cluster (its card's edge), operations and cloud servers. The last check is kept until the settings change or the server restarts (`last_check`, `changed_at` in `GET /api/clusters`).
- API: `POST /api/cluster-connect/probe`, `POST /api/cluster-connect/trust`, `POST /api/clusters/{name}/test-job`. No migration.

**日本語**

- Clusters 画面の **Connect Slurm / PBS cluster**（管理者）。これまでの SSH の入力欄を置き換える。**Test connection** でログインし、スケジューラ（Slurm、OpenPBS、PBS Professional）、キュー、ノードの大きさ、制限時間、MPI のモジュール、OpenFOAM を検出して設定欄に入力する。クラスタには何も書き込まない。失敗したときは、原因別に対処を表示する（鍵の拒否、ポートが閉じている、ホストに届かない、名前が引けない）。
- **ホスト鍵を画面で確認する**：未登録の鍵はフィンガープリントを表示し、管理者が確認したときだけ `~/.ssh/known_hosts` に追加する（監査ログに `cluster.trust_host` として残る）。登録済みの鍵と異なる鍵は拒否する。
- この方法で接続したクラスタの設定を **Edit** で変更できる。画面に出ない設定は元の値を残す。
- 各クラスタのカードの **Test job** と `simkivo test-job CLUSTER`：最長 5 分のジョブで、共有ディレクトリ、ノード間の MPI、OpenFOAM、OpenCourant を計算ノードで確かめる。
- **課金先とスケジューラのオプション**をクラスタごと（`defaults.account`、`defaults.options`）と `simkivo submit`（`--account`、`--option`）で指定でき、`#SBATCH` / `#PBS` の行になる。
- `simkivo discover USER@HOST` で、同じ検出結果をコマンドで表示する。
- **修正**：ログインノードに environment modules がないと、`modules` を指定したジョブが `module: command not found` で失敗していた。ジョブの中で `/etc/profile.d` から読み込むようにした。
- **変更**：`simkivo check` は、ログインノードに MPI や OpenFOAM がないことを失敗ではなく警告とする。計算ノードにはある場合があるため。使えるかどうかは Test job で判断する。
- **Clusters 画面の状態を色と文字で表示する**：緑は正常、赤は失敗、黄は要確認、青は処理中、灰は未確認または意図した停止。必ずアイコンと文字を添える。対象は、接続テスト（ボタンとメッセージ）、各クラスタの最後の診断と Test job（カードの左端）、操作の履歴、クラウドのサーバー。最後の診断結果は、設定を変えるかサーバーを再起動するまで残る（`GET /api/clusters` の `last_check`、`changed_at`）。
- API：`POST /api/cluster-connect/probe`、`POST /api/cluster-connect/trust`、`POST /api/clusters/{name}/test-job`。マイグレーションはない。

## 0.7.1 — warnings and proposals for trajectory programs, GP baseline fix

**English**

- **GP / POD + GP baseline fixed** (`autosim score --baseline gp`, and the GP shown next to a trajectory program): the scalars were passed to the GP unscaled, while its length scales assume inputs scaled to [0, 1], so a short way from the training designs it fell back to its mean. It now scales them to the training ranges. **The 0.7.0 note "the GP / POD + GP baseline fails in every group" is withdrawn**: with the fix, on the same 12 acceptance designs, it passes for no bead (like the program), fails for one bead (worst crush 60 %, the program 8 %) and fails for two beads like the program. The program's own predictions and verdicts are unchanged. Surrogates on the Studies page were not affected (they always scaled their inputs).
- **Warning indicators** on program predictions: `disagreement` (program vs GP), `gp_sd` (the GP's relative standard deviation) and `novelty` (distance to the nearest training design); the GP KPIs come with their standard deviations.
- **Proposals** (`POST /api/studies/{id}/programs/{pid}/propose`): screen random designs like the training ones (20,000 by default, KPIs only, in parallel worker processes) and return those with the largest indicator plus a random share to check the indicator against. Nothing is submitted. Products offer the random designs through `Trajectory.sample` (crash box: width and thickness in the trained ranges, depth and length at the most common training value).
- **Design subgroups are judged when a program is enabled**: a subgroup (crash box bead faces, e.g. `1 bead xy`) with at least 3 acceptance designs that fails the gates is taken out of its group, the group is judged on the rest, and designs of the subgroup are out of scope. Smaller subgroups follow their group. Measured with the crash box program of 0.7.0 approved again on 28 acceptance designs: beads on all four walls fail (peak 11.8 %), which leaves too few one-bead designs to judge, so only the no-bead group is enabled.
- **Upgrading from 0.7.0**: no migration. Programs enabled under 0.7.0 keep their scope (no subgroups) until they are approved and enabled again; do that to apply the subgroup judgement and to see the corrected GP values in the approval scores. Predictions of an enabled program show the corrected GP at once.

**日本語**

- **GP / POD + GP のベースラインを修正**（`autosim score --baseline gp` と、軌道プログラムの横に表示する GP）：スカラーを 0〜1 に揃えずに GP に渡していた。GP の長さスケールは 0〜1 の入力を前提にしているので、学習設計から少し離れると平均値に戻っていた。学習データの範囲で揃えるよう直した。**0.7.0 の「GP / POD + GP はすべての群で不合格」は撤回する**。修正後、同じ 12 案の受入評価で、ビードなしは合格（プログラムと同じ）、ビード 1 本は不合格（つぶれ量の最悪 60 %、プログラムは 8 %）、ビード 2 本はプログラムと同じく不合格。プログラム自体の予測と判定は変わらない。Studies 画面のサロゲートは入力を揃えていたので影響はない。
- **警告の指標**をプログラムの予測に付ける：`disagreement`（プログラムと GP の差）、`gp_sd`（GP の相対的な標準偏差）、`novelty`（最も近い学習設計までの距離）。GP の KPI には標準偏差も付く。
- **提案**（`POST /api/studies/{id}/programs/{pid}/propose`）：学習データに似た無作為の設計（既定 2 万件、KPI だけ、worker を並列に動かす）を調べ、指標の大きい設計と、指標を確かめるための無作為の設計を返す。何も投入しない。無作為の設計は製品が `Trajectory.sample` で作る（crashbox：幅と板厚は学習範囲で一様、奥行と長さは学習データで最も多い値）。
- **有効化のときに設計の細区分も判定する**：受入評価に 3 件以上ある細区分（crashbox のビードの面。例：`1 bead xy`）が基準を外れたら、その細区分を群から外して残りで群を判定し直し、その細区分の設計は適用範囲外にする。3 件未満の細区分は群の判定に従う。0.7.0 のクラッシュボックスのプログラムを 28 案の受入評価で承認し直すと、四面のビードが不合格（ピーク 11.8 %）になり、残る 1 本の設計が少なすぎて判定できないため、有効になるのはビードなしの群だけだった。
- **0.7.0 からの更新**：マイグレーションはない。0.7.0 で有効にしたプログラムは、承認と有効化をやり直すまで今の適用範囲（細区分なし）のまま。細区分の判定を使い、承認時の成績で修正後の GP を見るには、承認と有効化をやり直す。有効なプログラムの予測では、修正後の GP がすぐに表示される。

## 0.7.0 — AutoSim export, shared scoring and trajectory programs

**English**

- **AutoSim export** ([docs/AUTOSIM.md](docs/AUTOSIM.md)): `simkivo-api autosim export --study ID --out DIR` (or `GET /api/studies/{id}/export/autosim`, a zip) writes a study's time histories as an AutoSim problem: `trajectories.npz`, `draft.json`, the scoring as custom metrics and a manifest (`simkivo_meta.json`). AutoSim itself runs outside Simkivo.
  - Only the named studies' completed runs (`--study` repeated for more); runs outside any study only with `--include-unassigned --product`. Runs with different load cases are refused unless `--allow-mixed` gives the differences as scalars.
  - Each history is checked before interpolation (fields and their units, finite values, increasing time, the whole grid covered); a run that fails is left out with the reason. Histories are read from the solver's full-resolution output by default (`--source series` for the downsampled `series.json`). The grid's peak force and max crush are compared with the solver's KPIs, and differences above 1 % are warned about.
  - Runs of the same design stay together on one side of the split (`--dedup oldest` keeps the oldest only). The split is stratified by design group.
  - Crash box beads are given per face pair, up to two per face from the struck end down (height, depth, width); a bead on both face pairs counts on each.
  - The export is recorded in the audit trail (`study.export`), from the API and the CLI.
- **Shared scoring of trajectory models** (`simkivo-api autosim score`): per design (peak force, max crush, final energy, force RMSE on the forecast frames), per group (mean and worst), and a verdict against acceptance limits (mean peak and crush errors 5 %, worst crush 15 %, energy 1 %; force RMSE ranks the models that pass; groups of fewer than 3 designs are not judged). The same file is AutoSim's metrics and objective. `--baseline gp` scores a GP on the KPIs and POD + GP on the force history. Surrogate models on the Studies page are unchanged (they still learn from the top-level numeric parameters only).
- **Trajectory programs** ([docs/AUTOSIM.md](docs/AUTOSIM.md#programs)): an AutoSim simulator can be imported into a study (`POST /api/studies/{id}/programs`) with the studies it was trained on. The code is stored and checked statically (imports from numpy, scipy and math only, no file, process or interpreter access), never loaded in the API. An administrator approves it after reading the code: a separate process calls `fit` once and saves the numbers it leaves as the program's state; new processes restore the state and score the program on acceptance studies (computed runs outside the training data) by design group, next to the GP / POD + GP baseline. Only the groups that pass are enabled; predictions of other designs, or outside the training ranges, are marked out of scope. The code, state, inputs, runtime and scope are bound into one hash: a change stops predictions until approved again. A program whose prediction depends on the first frame the solver gives (the crash box base force) cannot be enabled. Worker processes are stopped after a time limit. Shown on the Surrogate tab. Migration 0016.
- **Upgrading from 0.6.1**: the database migrates on start (migration 0016, backup `simkivo.db.bak-0015`). Nothing else changes for existing studies and surrogates. Measured on the Docker Slurm cluster with a crash box program found by AutoSim: on 12 new acceptance designs computed after the predictions were frozen, it passes for no bead (peak 0.6 %, worst crush 0.9 %) and one bead (peak 4.7 %, worst crush 8.0 %) and fails for two beads (peak 10.0 %, worst crush 17.6 %); the GP / POD + GP baseline fails in every group.

**日本語**

- **AutoSim 向けのエクスポート**（[docs/AUTOSIM.ja.md](docs/AUTOSIM.ja.md)）：`simkivo-api autosim export --study ID --out DIR`（または `GET /api/studies/{id}/export/autosim` で zip）で、study の時刻歴を AutoSim の問題として書き出す。中身は `trajectories.npz`、`draft.json`、カスタム指標としての採点、manifest（`simkivo_meta.json`）。AutoSim 自体は Simkivo の外で動かす。
  - 指定した study の完了ランだけを使う（複数なら `--study` をくり返す）。study に属さないランは `--include-unassigned --product` を指定したときだけ入る。荷重条件が違うランは断る。`--allow-mixed` を指定すると、違いをスカラーとして入れる。
  - 補間の前に時刻歴を検査する（フィールドと単位、有限値、時刻の単調増加、格子の全区間）。通らないランは理由つきで除外される。時刻歴は既定でソルバーの間引き前の出力から読む（間引き済みの `series.json` は `--source series`）。格子上のピーク反力と最大つぶれ量をソルバーの KPI と比べ、1 % を超える差は警告する。
  - 同じ設計のランは分割の同じ側にまとめる（`--dedup oldest` で最も古いランだけを残す）。分割は設計の群で層別する。
  - クラッシュボックスのビードは面ごとに、衝突端から 2 本まで（高さ・深さ・幅）を数値にする。両方の面にあるビードはそれぞれの面に数える。
  - エクスポートは API でも CLI でも監査に記録される（`study.export`）。
- **時刻歴モデルの共通の採点**（`simkivo-api autosim score`）：設計ごと（予測区間のピーク反力・最大つぶれ量・最後のエネルギー・反力 RMSE）、群ごと（平均と最悪）に出し、採用基準（ピークとつぶれ量の平均 5 %、つぶれ量の最悪 15 %、エネルギー 1 %。合格したモデルの中で反力 RMSE の順。3 件未満の群は判定しない）で判定する。同じファイルが AutoSim の指標と目的関数になる。`--baseline gp` で KPI の GP と反力の時刻歴の POD + GP を採点する。Studies 画面のサロゲートは変えていない（入力はこれまでどおりトップレベルの数値パラメータだけ）。
- **軌道プログラム**（[docs/AUTOSIM.ja.md](docs/AUTOSIM.ja.md)）：AutoSim のシミュレータを、学習に使った study と一緒に study へ取り込める（`POST /api/studies/{id}/programs`）。コードは保存して静的に検査するだけで、API の中では読み込まない（import は numpy・scipy・math だけ、ファイル・プロセス・インタプリタの内部には触れない）。管理者がコードを読んで承認すると、別のプロセスで `fit` が 1 回だけ実行され、残った数値が状態として保存される。新しいプロセスで状態を戻し、受入評価の study（学習データにない計算済みのラン）で設計の群ごとに採点され、GP / POD+GP と並べて表示される。合格した群だけが有効になり、それ以外の群や学習データの範囲外の設計の予測には「適用範囲外」が付く。コード・状態・入力・実行環境・適用範囲は 1 つのハッシュに結びつけられ、どれかが変わると再承認まで予測できない。ソルバーの初期フレーム（crashbox の基部反力）に予測が左右されるプログラムは有効にできない。worker のプロセスは制限時間で止められる。Surrogate タブに表示する。Migration 0016。
- **0.6.1 からの更新**：起動時に DB を更新する（マイグレーション 0016、元は `simkivo.db.bak-0015`）。既存の study とサロゲートは変わらない。Docker の Slurm 開発用クラスタで、AutoSim が見つけたクラッシュボックスのプログラムを測った。予測を固定してから計算した新しい 12 案の受入評価で、ビードなし（ピーク 0.6 %、つぶれ量の最悪 0.9 %）と 1 本（ピーク 4.7 %、最悪 8.0 %）は合格、2 本（ピーク 10.0 %、最悪 17.6 %）は不合格だった。GP / POD + GP はすべての群で不合格。

## 0.6.1 — time-averaged surface fields, per-user cluster access

**English**

- **Jobs that can never start**: a cluster may declare `max_nodes`; with `max_tasks_per_node`, a run needing more cores than the cluster has is refused before submission, also in the Chat's approval step (the model is told the most ranks it may use). Azure clusters made by Simkivo set it from their maximum compute nodes. A queued job the scheduler says can never run (Slurm reason `PartitionConfig` or `BadConstraints`, PBS comment `Can Never Run`) is cancelled and its run fails with the reason, instead of waiting forever.
- **LLM bench**: `--max-runs` (default 10) ends a trial whose model keeps submitting runs (`run limit`); runs a trial leaves queued or running are cancelled when it ends. Each trial records every LLM call (tokens, cost, latency) in `llm_calls`, and the speed table adds the median output tok/s per call.
- **Default local chat model is now `qwen4-ja:35b-a3b-iq4xs`** (was `qwen3.5:35b-a3b-q4_K_M`): 60/72 Japanese and 63/72 English trials on the LLM bench, against 38 and 35. It is a community GGUF build of Qwen4-35B-A3B and is not in the Ollama library: [SETUP](docs/SETUP.md) (section 2, LLM host) shows how to import it. To keep the old model, set `SIMKIVO_LLM_MODEL=qwen3.5:35b-a3b-q4_K_M`.
- **Per-user cluster access** (Clusters page, **Access**): a cluster is open to every signed-in user (as before) or restricted to its members, users or groups with the role *user* (runs, terminal) or *manager* (also start and stop, deploy solvers, settings and members). Administrators do everything; a cluster someone may not use is not listed for them, refused as an unknown cluster (runs, trials, retries, terminal) and left out of the Chat's tools and prompt. `GET/PUT /api/clusters/{name}/access`, audited as `cluster.access`. Migration 0015 (`cluster_access`, `cluster_members`).
- **Only administrators add or remove clusters and run cloud servers** (create, start, stop, node image, delete; also the cost plan and preflight). Changing a cluster's settings, starting, stopping and deploying solvers need its manager or an administrator.
- **Time-averaged surface fields** for field surrogates. A steady CFD solution keeps moving from one iteration to the next, so the surface pressure of the last iteration differed by 5 to 7 % between 500, 1000 and 1500 iterations of the same design.
  - `motorbike_screen` runs average the pressure over their last iterations (OpenFOAM `fieldAverage`, written as `pMean`). New option `average_iterations` (default 200; at most half of a short run unless you set it; 0 = off).
  - `results/field.npz` takes Cp from `pMean` when the run wrote it and records `time_averaged` and `average_iterations`. Older runs count as last-iteration fields.
  - Field surrogates never mix the two kinds: they train on the larger group (time-averaged on a tie), log how many runs they left out, and report the kind in their metrics and in the computed-vs-predicted view.
  - The 3D view of a run shows "Cp (time-averaged)" next to Cp.
  - Measured on the Docker Slurm cluster (4 designs at 500 / 1000 / 1500 iterations): the difference between iteration counts drops from 5.4–7.1 % to 0.6–1.1 % (pressure drag from 0.1–0.5 % to under 0.1 %). Re-running the 80-design screen DOE with averaged fields and measuring on the same 16 held-out designs: POD + GP 16.1 % → 14.8 % overall (screen 27.4 % → 23.2 %, drag 1.34 % → 1.06 %); the neural field 14.3 % → 13.7 % overall, with the screen and the drag within its run-to-run spread. Most of the remaining error comes from the model and the amount of data, not from the solver.
- **SSH connections are opened again after the server closed them** (a cluster's login node or container restarted, an idle timeout): before, every later submission failed with `ChannelOpenError: SSH connection closed` until the API was restarted.
- **Upgrading from 0.6.0**: the database migrates on start (migration 0015, backup `simkivo.db.bak-0014`). On real clusters, copy the updated solver wrappers with `simkivo deploy-solvers NAME` (the averaging is done by `run_external_aero.sh`; the dev clusters mount it). Existing surface fields stay as they are; to train a field surrogate on time-averaged fields, run the DOE again. Existing clusters stay open to everyone. Make yourself an administrator first if you add clusters or use cloud servers (`uv run simkivo-api user role NAME admin`).

**日本語**

- **決して始まらないジョブ**：クラスタに `max_nodes` を書ける。`max_tasks_per_node` と合わせて、クラスタのコア数を超えるランは投入前に断る。Chat の承認の段階でも断り、モデルには使えるランク数の上限を返す。Simkivo が作る Azure のクラスタは、計算ノードの最大数から設定する。スケジューラが決して実行できないと言う待ちのジョブ（Slurm の理由 `PartitionConfig`・`BadConstraints`、PBS のコメント `Can Never Run`）は、待ち続けずに取り消し、ランは理由付きで失敗にする。
- **LLM ベンチ**：`--max-runs`（既定 10）を超えてランを投入し続けるモデルの試行は終える（`run limit`）。試行が待ちや実行中のまま残したランは、試行の終わりに取り消す。試行ごとに LLM の呼び出しをすべて記録し（トークン、費用、待ち時間、`llm_calls`）、速度の表に呼び出しごとの出力速度の中央値を加えた。
- **ローカルの既定モデルを `qwen4-ja:35b-a3b-iq4xs` に変更**（従来は `qwen3.5:35b-a3b-q4_K_M`）：LLM ベンチで日本語 60/72、英語 63/72 試行に合格（従来は 38 と 35）。Qwen4-35B-A3B のコミュニティ版 GGUF で、Ollama のライブラリには無い。取り込み方は [SETUP](docs/SETUP.ja.md) の 2 章（LLM ホスト）。従来のモデルを使い続けるには `SIMKIVO_LLM_MODEL=qwen3.5:35b-a3b-q4_K_M` を設定する。
- **ユーザーごとのクラスタ権限**（Clusters 画面の **Access**）：クラスタは、これまでどおりログインした全員に開くか、メンバーだけに制限する。メンバーはユーザーかグループで、役割は *user*（ランとターミナル）か *manager*（それに加えて起動・停止、ソルバーの配布、設定とメンバーの変更）。管理者はすべてができる。使えないクラスタはその人の一覧に出ず、ラン・試行・再実行・ターミナルでは存在しないクラスタとして断り、Chat のツールとプロンプトからも外す。`GET/PUT /api/clusters/{name}/access`、監査の記録は `cluster.access`。マイグレーション 0015（`cluster_access`、`cluster_members`）。
- **クラスタの追加・削除とクラウドのサーバーの操作は管理者だけ**（作成、起動、停止、ノードイメージ、削除。費用の見積もりと事前チェックも）。クラスタの設定の変更、起動・停止、ソルバーの配布は、そのクラスタの manager か管理者ができる。
- **表面の場を時間平均で保存する**（場のサロゲート向け）。定常 CFD の解は反復ごとに動き続けるため、最後の反復の表面の圧力は、同じ設計でも 500・1000・1500 反復の間で 5〜7 % 違っていた。
  - `motorbike_screen` のランは、最後の反復の圧力を平均する（OpenFOAM の `fieldAverage`、`pMean` として出力）。新しいオプション `average_iterations`（既定 200。指定しないときは反復数の半分まで。0 で平均しない）。
  - `results/field.npz` は、ランが `pMean` を出力していればそこから Cp を作り、`time_averaged` と `average_iterations` を記録する。以前のランは、最後の反復の場として扱われる。
  - 場のサロゲートは 2 種類の場を混ぜて学習しない。多いほう（同数なら時間平均）だけで学習し、除いたランの数をログに書き、種類を精度の表示と「計算値と予測の比較」に出す。
  - ランの 3D 表示に「Cp (time-averaged)」を追加した。
  - Docker の Slurm 開発用クラスタでの実測（4 案を 500・1000・1500 反復）：反復数による差は 5.4〜7.1 % から 0.6〜1.1 % に、圧力抗力の差は 0.1〜0.5 % から 0.1 % 未満に下がった。風防の 80 案の DOE を時間平均で計算し直し、学習に使わない同じ 16 案で測ると、POD + GP は全体 16.1 % → 14.8 %（風防 27.4 % → 23.2 %、抗力 1.34 % → 1.06 %）、ニューラルな場は全体 14.3 % → 13.7 %（風防と抗力は学習ごとのばらつきの範囲）。残る誤差の大部分は、ソルバーではなくモデルとデータ量による。
- **サーバーが閉じた SSH 接続を張り直す**（クラスタのログインノードやコンテナの再起動、無通信での切断）。以前は API を再起動するまで、以降の投入がすべて `ChannelOpenError: SSH connection closed` で失敗していた。
- **0.6.0 からの更新**：起動時に DB を更新する（マイグレーション 0015、元は `simkivo.db.bak-0014`）。実クラスタでは、`simkivo deploy-solvers NAME` で更新したソルバーのラッパーをコピーする（平均は `run_external_aero.sh` が行う。開発用クラスタはマウントしているので不要）。既存の表面の場はそのまま残る。時間平均の場でサロゲートを学習するには、DOE を計算し直す。既存のクラスタは全員に開いたまま。クラスタを追加したりクラウドのサーバーを使ったりする人は、先に自分を管理者にする（`uv run simkivo-api user role NAME admin`）。

## 0.6.0 — surface-field surrogates

**English**

- **Surface-field surrogates** (Surrogate tab, kinds `field-pod` and `field-nn`): predict the pressure (Cp) on every boundary face of a design, not just a few KPIs, for products that keep their surface field (`motorbike_screen`).
  - Runs keep their full-resolution surface field (`results/field.npz`: center, normal, area, Cp and surface group per boundary face); `simkivo-api fields backfill` adds it to older runs.
  - `field-pod`: POD + GP on a common layout (body faces matched by position and orientation, the screen on its own (u, v, side) grid), fitted inside the API in seconds.
  - `field-nn`: a Transolver-style neural field trained by `field_worker.py` on the GPU host (or locally), with its progress per epoch; the API predicts with numpy. `SIMKIVO_FIELD_EPOCHS` (200), `SIMKIVO_FIELD_TIMEOUT_S` (7200).
  - Accuracy on a fifth of the runs kept out of training: Cp error per surface group and the error of the pressure drag integrated from the field.
  - A new design is predicted without meshing: the body of a computed run plus the product's CAD of the parts it changes. The dashboard shows its Cp in 3D with the drag per surface group; a computed run can be shown next to its prediction and their difference.
  - Measured on an 80-design screen DOE (Docker Slurm cluster): Cp error 14 % overall (17 % on the screen; POD + GP 16 % and 27 %), drag within 0.7 % on average; the neural field trained in 30 min on an NVIDIA GTX 1070 (2.7x the Mac mini's CPU). The solver's own field still moves by about 5 to 7 % between 500 and 1500 iterations, which bounds what any model can match.
- **Chat and MCP**: `predict_field` (a design's pressure drag per surface group from the newest field surrogate, with its accuracy and the link to the 3D view) and `get_surrogate` (a surrogate's state and training progress); `train_surrogate` takes kinds `field-pod` and `field-nn`. The MCP documentation now lists the surrogate tools.
- Migration 0014 (`surrogates.progress`).
- **Upgrading from 0.5.1**: the database migrates on start (backup `simkivo.db.bak-0013`). New `motorbike_screen` runs keep their surface field; run `simkivo-api fields backfill` once to add it to completed ones. A neural field needs at least 2500 MB of free GPU memory.

**日本語**

- **表面の場のサロゲート**（Surrogate タブ、種類 `field-pod` と `field-nn`）：KPI 数個ではなく、境界のすべての面の圧力（Cp）を予測する。表面の場を保存する製品（`motorbike_screen`）が対象。
  - ランは元の解像度の表面の場を保存する（`results/field.npz`：境界の面ごとの中心、法線、面積、Cp、グループ）。古いランには `simkivo-api fields backfill` で追加する。
  - `field-pod`：共通の表現（車体の面は位置と向きで対応付け、風防は (u, v, 面) の格子）の上の POD + GP。API の中で数秒で学習する。
  - `field-nn`：Transolver 系のニューラルな場。`field_worker.py` が GPU ホスト（または手元）で学習し、エポックごとの進み具合を表示する。予測は API が numpy で行う。`SIMKIVO_FIELD_EPOCHS`（200）、`SIMKIVO_FIELD_TIMEOUT_S`（7200）。
  - 精度は、学習に使わない 2 割のランで測る：表面のグループごとの Cp の誤差と、場から積分した圧力抗力の誤差。
  - 新しい設計はメッシュを作らずに予測する：計算済みのランの車体に、製品の CAD で作った変わる部分を組み合わせる。ダッシュボードで Cp を 3D 表示し、表面のグループごとの抗力を出す。計算済みのランは、予測と差分を並べて見られる。
  - 風防の 80 案の DOE（Docker の Slurm クラスタ）での実測：Cp の誤差は全体 14 %（風防 17 %。POD + GP は 16 % と 27 %）、抗力は平均 0.7 % 以内。ニューラルな場の学習は NVIDIA GTX 1070 で 30 分（Mac mini の CPU の 2.7 倍の速さ）。ソルバー自身の場も 500〜1500 反復の間で 5〜7 % 動き続けるため、どのモデルもそれ以上には合わせられない。
- **Chat と MCP**：`predict_field`（最新の場のサロゲートで、設計の表面のグループごとの圧力抗力を、精度と 3D 表示へのリンク付きで返す）と `get_surrogate`（サロゲートの状態と学習の進み具合）。`train_surrogate` は種類 `field-pod` と `field-nn` を受け付ける。MCP の文書にサロゲートのツールを載せた。
- マイグレーション 0014（`surrogates.progress`）。
- **0.5.1 からの更新**：起動時に DB を更新する（元は `simkivo.db.bak-0013`）。新しい `motorbike_screen` のランは表面の場を保存する。完了済みのランには `simkivo-api fields backfill` を一度実行して追加する。ニューラルな場の学習には、GPU の空きが 2500 MB 以上必要。

## 0.5.1 — SSH channel limit, GPU check before training

**English**

- **Fix: runs failing with `ChannelOpenError` when many run at once.** Commands and file copies on one SSH connection to a cluster are limited to 8 channels at once (`max_channels`), below OpenSSH's default MaxSessions (10), and a refused channel is tried again after 1, 3 and 10 s. Before, a study of tens of runs monitored together lost the monitoring of most of them (the jobs themselves kept running). Reproduced and verified on the Docker Slurm cluster with 60 concurrent commands.
- **GPU check before training**: the neural-network worker uses the GPU only when it has `SIMKIVO_SURROGATE_MIN_GPU_MB` (1024) free, waiting up to `SIMKIVO_SURROGATE_GPU_WAIT_S` (0) seconds; otherwise `auto` trains on the CPU and the surrogate's device says why, and `cuda` fails with the reason.
- `SIMKIVO_SURROGATE_PYTHON` is a command line, so a site can put its own wrapper in front of the Python (for example one that frees the GPU from other services for the duration of the job). Simkivo knows nothing about such services.
- **Upgrading from 0.5.0**: nothing to do. Runs that ended in `ChannelOpenError` with a job id kept running on the cluster; their results are still in the job directories.

**日本語**

- **修正：多数のランを同時に動かすと `ChannelOpenError` で失敗する。** クラスタへの 1 本の SSH 接続で同時に開くチャネル（コマンドとファイルの転送）を 8 本まで（`max_channels`）にした。OpenSSH の既定の MaxSessions（10）より少ない。拒否されたチャネルは 1・3・10 秒後に再試行する。これまでは、数十ランのスタディを一度に監視すると、多くのランの監視が失われた（ジョブ自体は動き続けていた）。Docker の Slurm 開発用クラスタで、60 本を同時に投げて再現と修正を確認した。
- **学習の前の GPU の確認**：ニューラルネットのワーカーは、GPU に `SIMKIVO_SURROGATE_MIN_GPU_MB`（1024）の空きがあるときだけ GPU を使う。`SIMKIVO_SURROGATE_GPU_WAIT_S`（0）秒まで空くのを待つ。空かなければ、`auto` は CPU で学習し、サロゲートのデバイスの欄に理由を出す。`cuda` は理由付きでエラーにする。
- `SIMKIVO_SURROGATE_PYTHON` をコマンドとして扱うので、サイトが独自のラッパーを Python の前に置ける（例：ジョブの間、ほかのサービスから GPU を空けるもの）。Simkivo はそのサービスについて何も知らない。
- **0.5.0 からの更新**：作業は不要。`ChannelOpenError` で終わったランのうちジョブ ID のあるものは、クラスタ上では計算が続いていた。結果はジョブのディレクトリに残っている。

## 0.5.0 — surrogate models of a study

**English**

- **Surrogates** (Studies > Surrogate tab, `/api/studies/{id}/surrogates`): a model of the study's KPIs fitted to its completed runs, which predicts new designs in milliseconds. Inputs are the numeric parameters the study varies; outputs are its objectives and the product's other KPIs.
  - **gp** (default): one Gaussian process per KPI, fitted inside the API (numpy/scipy). Suits the tens of runs a study usually has; its standard deviation is a real uncertainty.
  - **nn**: an ensemble of five small fully connected networks (PyTorch). Trained by a standalone worker, either next to the API (needs `torch` there) or on a GPU host over SSH (`SIMKIVO_SURROGATE_HOST`, `SIMKIVO_SURROGATE_PYTHON`); the API predicts with numpy. Measured on an NVIDIA GTX 1070 (Pascal, PyTorch cu126): for studies of tens to thousands of runs the CPU is faster (22 runs: GPU 16.9 s, Apple M-series CPU 3.3 s); from about 20,000 rows and wider networks the GPU wins (31 s vs 111 s).
- **Accuracy you can judge**: k-fold cross-validation per KPI (R², mean error in %, grade good / fair / poor, or *flat* when the KPI varies by less than 1 % in the study, where R² says little), and predicted-vs-computed plots.
- **What if**: sliders over the trained ranges, predicted KPIs with ±.
- **Screening**: predict 20,000 (up to 100,000) random designs, keep the best (spread along the predicted Pareto front for two objectives), with each parameter's sensitivity. Designs outside the trained bounds or far from every run are flagged as extrapolated and not picked.
- **Check with the solver**: new trial kind `surrogate` runs the picked designs and keeps the predictions; the Surrogate tab then shows predicted → computed with the error per design.
- **Chat and MCP**: `train_surrogate`, `screen_surrogate`, `predict_designs`; `create_trial` takes kind `surrogate`. Over MCP, screening and predictions need the read scope, training the write scope.
- **Verified** on the Docker Slurm cluster: on a crash-box study (22 runs), four designs picked from 20,000 screened ones were computed; the GP predicted the absorbed energy within 0.1 % and the peak force within 0.5 % on average. The neural-network ensemble was trained on an NVIDIA GTX 1070 host over SSH.
- **Security** (CodeQL): a refused API token is answered with fixed texts looked up by reason, never the exception's text; the bench report builds its table headers with a string search instead of a regular expression that could backtrack exponentially. `.gitignore` now keeps every `local.env*` (e.g. backups) out of Git except `local.env.example`.
- Audit: `surrogate.train`, `surrogate.delete`. Migration 0013 (`surrogates` table); fitted models are files in `<data>/surrogates/`.
- **Upgrading from 0.4.2**: the database migrates on start (backup `simkivo.db.bak-0012`). Nothing else is needed for gp surrogates.

**日本語**

- **サロゲート**（Studies の Surrogate タブ、`/api/studies/{id}/surrogates`）：スタディの完了したランから KPI を学習し、新しい設計の KPI をミリ秒で予測するモデル。入力はスタディで変えている数値パラメータ、出力は目的と製品のほかの KPI。
  - **gp**（既定）：KPI ごとのガウス過程。API の中で学習する（numpy/scipy）。数十ランというスタディの規模に向き、標準偏差がそのまま不確かさになる。
  - **nn**：小さな全結合ネットワーク 5 個のアンサンブル（PyTorch）。単体の学習スクリプトが、API と同じマシン（`torch` が必要）か、SSH 先の GPU ホスト（`SIMKIVO_SURROGATE_HOST`、`SIMKIVO_SURROGATE_PYTHON`）で学習する。予測は API が numpy で行う。NVIDIA GTX 1070（Pascal、PyTorch cu126）での実測：数十〜数千ランなら CPU のほうが速い（22 ラン：GPU 16.9 秒、Apple の M シリーズの CPU 3.3 秒）。2 万行前後で幅の広いネットワークなら GPU が速い（31 秒対 111 秒）。
- **精度を判断できる**：KPI ごとの k 分割交差検証（R²、平均誤差 %、good / fair / poor の目安。スタディの中で 1 % 未満しか変わらない KPI は R² が意味を持たないので *flat*）と、予測値と計算値の散布図。
- **What if**：学習した範囲のスライダーで、予測値と ± を表示。
- **スクリーニング**：ランダムな 2 万件（最大 10 万件）を予測し、良いもの（目的が 2 つなら予測したパレートフロントに沿って分散）と、各パラメータの感度を返す。学習の範囲の外や、どのランからも遠い設計は外挿として印を付け、選ばない。
- **ソルバーでの確認**：試行の種類 `surrogate` で選んだ設計を計算し、予測値を残す。Surrogate タブに設計ごとの予測 → 計算値と誤差を表示する。
- **Chat と MCP**：`train_surrogate`、`screen_surrogate`、`predict_designs`。`create_trial` は種類 `surrogate` を受け付ける。MCP では、スクリーニングと予測は read、学習は write のスコープが必要。
- **確認済み**：Docker の Slurm 開発用クラスタで、クラッシュボックスのスタディ（22 ラン）を使用。2 万件から選んだ 4 案を計算し、GP の予測と計算値の平均の差は吸収エネルギー 0.1 %、ピーク荷重 0.5 %。ニューラルネットのアンサンブルは、SSH 先の NVIDIA GTX 1070 のホストで学習した。
- **セキュリティ**（CodeQL）：拒否した API トークンへの応答は、例外の文字列ではなく、理由ごとに決めた固定の文言にした。ベンチのレポートの表の見出しは、指数関数的に遅くなりうる正規表現をやめ、文字列の検索で作る。`.gitignore` は `local.env.example` 以外のすべての `local.env*`（バックアップなど）を Git から除外する。
- 監査：`surrogate.train`、`surrogate.delete`。マイグレーション 0013（`surrogates` テーブル）。学習したモデルは `<data>/surrogates/` のファイル。
- **0.4.2 からの更新**：起動時に DB を更新する（元は `simkivo.db.bak-0012`）。gp のサロゲートにはほかの作業は不要。

## 0.4.2 — shipping logs to VictoriaLogs (Vector or syslog), one history across switches

**English**

- **Shipping, one way at a time** (`SIMKIVO_LOG_SHIP` = `none` | `vector` | `syslog`), so every record reaches the log store once. Both ways put the same records, fields and streams (`app,host,kind`) into VictoriaLogs. While shipping, the local files are kept `SIMKIVO_LOG_LOCAL_DAYS` (7) days instead of each kind's default (the audit trail stays in the database as before). See docs/OPERATIONS.md.
- **Record identity**: every log line now carries `log_id` (unique, ordered by time), `app`, `host` and `kind`.
- **Vector** (recommended): `infra/logging/vector/vector.yaml` reads the log files and posts them to VictoriaLogs `/insert/jsonline`, with checkpoints, a disk buffer and acknowledgements, so outages lose nothing. No change in Simkivo is needed beyond `SIMKIVO_LOG_SHIP=vector`.
- **syslog**: the API sends RFC 5424 messages (TCP with octet counting, or UDP; MSGID = kind, message = the JSON record) to `SIMKIVO_LOG_SYSLOG` from a background thread that never slows it; dropped records are counted, a closed connection is noticed before the next send. `infra/logging/rsyslog/simkivo.conf` parses them and posts them to VictoriaLogs.
- **`simkivo-api logs backfill --to <VictoriaLogs>`** sends what the store lacks, by `log_id`: after switching, after a syslog outage, or the history when shipping starts. Idempotent. Lines written before 0.4.2 get a stable id, and 0.4.1 audit lines are flattened, so they look like the others.
- **Audit log lines** have their fields at the top level (`actor`, `via`, `target_type`, `target_id`, `outcome`, `status`, `detail`) instead of under `audit`.
- **`infra/logging/compose.yaml`**: VictoriaLogs v1.55.0, rsyslog 8.2410 and Vector 0.63.0 to try it on one machine. Tested: both ways, a switch in each direction with backfill, rsyslog and VictoriaLogs outages, 0.4.1 lines; each record ended up in VictoriaLogs exactly once with the same fields.
- `simkivo-api doctor` shows how logs are shipped and checks a syslog receiver.
- **Upgrading from 0.4.1**: nothing to do; logs are not shipped until `SIMKIVO_LOG_SHIP` is set. Tools that read `audit.jsonl` with the `audit.` prefix read the fields without it.

**日本語**

- **送る方法は同時に 1 つだけ**（`SIMKIVO_LOG_SHIP` = `none` | `vector` | `syslog`）。各記録は保存先に 1 回だけ入る。どちらの方法でも、同じ記録・項目・ストリーム（`app,host,kind`）で VictoriaLogs に入る。送っている間は、手元のファイルを種類ごとの既定ではなく `SIMKIVO_LOG_LOCAL_DAYS`（7）日だけ残す（監査ログはこれまでどおり DB に残る）。docs/OPERATIONS.ja.md を参照。
- **記録の識別**：ログの各行に `log_id`（一意で、時刻順に並ぶ）、`app`、`host`、`kind` を入れた。
- **Vector**（推奨）：`infra/logging/vector/vector.yaml` がログのファイルを読み、VictoriaLogs の `/insert/jsonline` に送る。読んだ位置の記録、ディスクのバッファ、受け取りの確認があるので、障害でも取りこぼさない。Simkivo 側は `SIMKIVO_LOG_SHIP=vector` 以外の変更は不要。
- **syslog**：API が RFC 5424 のメッセージ（TCP は octet counting、または UDP。MSGID は種類、本文は記録の JSON）を `SIMKIVO_LOG_SYSLOG` に、API を遅くしない別のスレッドから送る。捨てた件数を数え、閉じられた接続には次の送信の前に気づく。`infra/logging/rsyslog/simkivo.conf` が解析して VictoriaLogs に送る。
- **`simkivo-api logs backfill --to <VictoriaLogs>`**：保存先にない記録を `log_id` で見分けて送る。切り替えの後、syslog の障害の後、送り始めたときの履歴に使う。何度実行しても重複しない。0.4.2 より前の行には毎回同じ ID を付け、0.4.1 の監査の行は入れ子を直すので、ほかの記録と同じ形になる。
- **監査ログの行**：`actor`、`via`、`target_type`、`target_id`、`outcome`、`status`、`detail` を `audit` の下ではなく最上位に置いた。
- **`infra/logging/compose.yaml`**：1 台で試すための VictoriaLogs v1.55.0、rsyslog 8.2410、Vector 0.63.0。両方の方法、それぞれの向きの切り替えと backfill、rsyslog と VictoriaLogs の停止、0.4.1 の行を確認し、どの記録も VictoriaLogs にちょうど 1 回、同じ項目で入った。
- `simkivo-api doctor` に送り方を表示し、syslog の受け側を確認する。
- **0.4.1 からの更新**：作業は不要。`SIMKIVO_LOG_SHIP` を設定するまでログは送らない。`audit.jsonl` を `audit.` の接頭辞付きで読んでいたツールは、接頭辞なしで読む。

## 0.4.1 — logs and audit trail, API tokens, MCP server, operations

**English**

- **MCP server** at `/api/mcp` (Model Context Protocol, Streamable HTTP, stateless; protocol 2025-11-25, 2025-06-18, 2025-03-26): AI assistants such as Claude Code or Claude Desktop use the chat assistant's tools with the user's permissions. Read tools need a `read` token. `submit_run`, `submit_study`, `create_trial`, `restart_run` and `cancel_run` never run from outside: each becomes an approval card in the user's chat "MCP: <token name>" and runs only when approved in the dashboard; the client follows it with `get_approval`. Resources (studies, runs, run logs and series) and prompts (`design_study`, `compare_report`). `simkivo-mcp` relays stdio clients (Python standard library only). See docs/MCP.md.
- **API tokens** for scripts, CI and MCP clients: `Authorization: Bearer skv_...`, scopes read / write / admin, expiry (90 days by default), a rate limit per token, revocation, last use. Only a hash is stored. **API tokens** page, `simkivo-api token create|list|revoke`, administrators see everyone's.
- **Logs** as JSON Lines in `var/log/`, one file per kind (`api`, `access`, `llm`, `cloud`, `audit`), rotated daily, owner-only, with a request id (`X-Request-ID`), the user and the channel on every line and secrets masked. LLM calls are logged with tokens, cost and latency, without the conversation (`SIMKIVO_LOG_LLM_CONTENT=1` to add it). The console keeps warnings and errors. See docs/OPERATIONS.md.
- **Audit trail** in the database and `audit.jsonl`: every change through the API (with its status, so refused attempts too), sign-ins (also failed ones), actions the chat assistant ran after an approval, MCP calls, CLI commands. **Audit** page for administrators with filters and CSV, kept `SIMKIVO_AUDIT_RETENTION_DAYS` (365).
- **Delete a chat** from the chat list or a study's Chats tab (own chats; other tabs update). Its LLM usage stays in the monthly totals.
- **LLM usage**: every call recorded per user, provider and model; the Users page shows a month's calls, tokens, latency and cost.
- **Health**: `/api/healthz` (liveness) and `/api/readyz` (database and free space decide; clusters, solver wrappers and LLM providers only degrade it); `scripts/services.sh status` uses it.
- **Backups**: `simkivo-api backup` (SQLite online backup, owner-only files, oldest removed) and a backup by the API every `SIMKIVO_BACKUP_INTERVAL_HOURS` (24).
- **`simkivo-api doctor`**: Python, data directory, permissions of `secret.key` and `local.env`, migrations, free space, logs, backups, the dashboard certificate, LLM mode and keys, Ollama, single sign-on, and per cluster SSH and whether its solver wrappers are current (deploying solvers now writes their fingerprint).
- **OpenAPI** at `/api/docs` and `/api/openapi.json` for signed-in users, grouped by area, with token authorisation.
- **Ollama answers are capped** at `SIMKIVO_LLM_MAX_TOKENS` (16000 by default), so a local model cannot run on forever.
- **Less polling**: run lists and runs follow the event stream and poll only while it is down; run logs are read only while the tab is visible; the signed-in user is asked once per page.
- **Security**: an API token can never approve or reject an approval card, so a client cannot approve its own request.
- **Upgrading from 0.4.0**: the API upgrades the database when it starts (audit trail, API tokens, LLM usage; the old file is kept as `simkivo.db.bak-0011`). Logs move from `var/api.log` to `var/log/*.jsonl` (`var/api.log` keeps warnings and start-up errors). Deploy solvers again on each cluster if you want `doctor` to compare the wrappers. New settings are in `local.env.example`.

**日本語**

- **MCP サーバー**（`/api/mcp`、Model Context Protocol、Streamable HTTP のステートレスな実装。プロトコルの版 2025-11-25、2025-06-18、2025-03-26）：Claude Code や Claude Desktop などの AI アシスタントが、Chat のアシスタントと同じツールを、そのユーザーの権限で使える。読み取りのツールには `read` のトークンが要る。`submit_run`、`submit_study`、`create_trial`、`restart_run`、`cancel_run` は外からは実行しない。そのユーザーの会話「MCP: <トークン名>」に承認カードを作り、ダッシュボードで承認したときだけ実行する。クライアントは `get_approval` で結果を追う。リソース（スタディ、ラン、ランのログと時系列）とプロンプト（`design_study`、`compare_report`）。stdio のクライアント向けの中継 `simkivo-mcp`（Python の標準ライブラリだけ）。docs/MCP.ja.md を参照。
- **API トークン**（スクリプト、CI、MCP クライアント向け）：`Authorization: Bearer skv_...`。scope は read / write / admin、有効期限（既定 90 日）、トークンごとの回数制限、失効、最終使用日時。保存するのはハッシュだけ。**API tokens** 画面、`simkivo-api token create|list|revoke`。管理者は全員のトークンを見られる。
- **ログ**：`var/log/` に JSON Lines で、種類ごとのファイル（`api`、`access`、`llm`、`cloud`、`audit`）。日ごとにローテーションし、所有者だけが読める。各行に要求 ID（`X-Request-ID`）、ユーザー、経路が付き、秘密情報はマスクする。LLM の呼び出しはトークン数・費用・待ち時間を残し、会話の本文は残さない（`SIMKIVO_LOG_LLM_CONTENT=1` で残す）。コンソールには警告とエラーだけを出す。docs/OPERATIONS.ja.md を参照。
- **監査ログ**（DB と `audit.jsonl`）：API を通したすべての変更（状態付きなので、拒否された操作も）、ログイン（失敗も）、Chat のアシスタントが承認後に実行した操作、MCP の呼び出し、CLI の操作。管理者向けの **Audit** 画面（絞り込み、CSV）。`SIMKIVO_AUDIT_RETENTION_DAYS`（365）日残す。
- **会話の削除**：Chat の一覧とスタディの Chats タブから、自分の会話を消せる（ほかのタブにも反映）。LLM の使用量は月の集計に残す。
- **LLM の使用量**：呼び出しごとに、ユーザー・プロバイダ・モデル別に記録する。Users 画面に月ごとの呼び出し数、トークン数、待ち時間、費用を表示する。
- **ヘルスチェック**：`/api/healthz`（生存）と `/api/readyz`（判定は DB と空き容量。クラスタ、ソルバーのラッパー、LLM プロバイダは degraded にするだけ）。`scripts/services.sh status` が使う。
- **バックアップ**：`simkivo-api backup`（SQLite の online backup、所有者だけが読めるファイル、古いものは削除）と、API による `SIMKIVO_BACKUP_INTERVAL_HOURS`（24）時間ごとのバックアップ。
- **`simkivo-api doctor`**：Python、データディレクトリ、`secret.key` と `local.env` の権限、マイグレーション、空き容量、ログ、バックアップ、ダッシュボードの証明書、LLM のモードとキー、Ollama、シングルサインオン、クラスタごとの SSH とソルバーのラッパーが最新か（ソルバーの配布で指紋を書くようにした）。
- **OpenAPI**：ログイン中のユーザーに `/api/docs` と `/api/openapi.json`。分野ごとにまとめ、トークンでの認証に対応。
- **Ollama の応答の上限**：`SIMKIVO_LLM_MAX_TOKENS`（既定 16000）で切るので、ローカルのモデルが止まらなくなることはない。
- **定期取得の削減**：ランの一覧とランはイベントの配信に従い、切れている間だけポーリングする。ランのログはタブが見えている間だけ読む。ログイン中のユーザーは 1 ページで 1 回だけ問い合わせる。
- **セキュリティ**：API トークンでは承認カードを承認も却下もできない。クライアントが自分の要求を承認することはできない。
- **0.4.0 からの更新**：API は起動時に DB を更新する（監査ログ、API トークン、LLM の使用量。元のファイルは `simkivo.db.bak-0011` として残す）。ログは `var/api.log` から `var/log/*.jsonl` に移る（`var/api.log` には警告と起動時のエラーが残る）。`doctor` でラッパーを比べたい場合は、各クラスタにソルバーを配り直す。新しい設定は `local.env.example` にある。

## 0.4.0 — LLM bench (Conversational CAE Benchmark) and the OpenAI API

**English**

- **LLM bench** (new package `simkivo-bench`, CLI `simkivo-bench`): measures how well an LLM carries a CAE request from a conversation to a verified result. Each trial is one conversation through the real chat service (same system prompt, tools and approval cards as the dashboard Chat); a scripted user sends reviewed, frozen Japanese / English requests, answers questions only from the case's hidden facts (a fixed judge model maps questions to facts, cached), approves cards and, in the change pattern, rejects the first card with the new condition. Checks (gate / must / score / should) on six axes: requirement understanding, clarification & dialogue, analysis setup, execution, result validity (against the reference) and reporting integrity (every reported value must equal the KPI of a run of that conversation). No overall score.
- **Suite `core` 0.2.0**: cantilever beam (analytic), parallel-plate channel (plane Poiseuille flow, IAPWS water) and the DFG 2D-1 cylinder (Schäfer & Turek 1996), with fully specified, missing-condition and changed-mid-way conversations. `simkivo-bench oracle` solves every case with the correct settings first; a run refuses to start on a cluster whose oracle fails.
- **Runs that resume**: a run directory keeps its plan, one line per finished trial, transcripts and events. Errors of the environment (no credit, key, network, server) do not count: they are retried or pause the model's lane until `--resume`. Per-provider spending caps (`--budget`), new languages or models added to a plan (`--add-langs`, `--add-models`), estimates from earlier trials logged with the actual figures (`estimates.jsonl`).
- **Reports** in English and Japanese (HTML, Markdown, PDF with `simkivo-bench[pdf]`): executive summary generated from the numbers, the dialogue languages evaluated, six-axis and per-pattern radar charts with colour legends, pass rates (pass@1, pass^k), failure analysis, speed (LLM calls, latency, LLM vs tool time, tokens, effective output tok/s), estimate vs actual, oracle, a pass matrix per case and model, and a description of every axis, metric and check. `simkivo-bench report` re-evaluates a run with the current checks. First results (7 models, 504 trials): [Conversational CAE Benchmark](https://github.com/hirtanak/simkivo/wiki/Conversational-CAE-Benchmark).
- **Bench products** (also usable on their own): `bench_beam` (OpenFOAM `solidDisplacementFoam`, stops on convergence, reactions from equilibrium), `bench_channel` (`simpleFoam`, section pressures and flow balance) and `bench_cylinder` (Gmsh mesh with a boundary layer, parabolic inlet). They are self-contained OpenFOAM cases run by the new wrapper `solvers/openfoam/run_case.sh`. Verified against their references within 1.2 % (beam), 0.5 % (channel) and 0.04 % (cylinder Cd) at the default meshes.
- **OpenAI API** as a chat provider (`simkivo-llm[openai]`, Responses API, `store=False`, reasoning items replayed between turns): online and hybrid modes, `OPENAI_API_KEY`, `SIMKIVO_OPENAI_MODEL` (default `gpt-6.2-sol`), `SIMKIVO_OPENAI_EFFORT`. The Claude API provider has now been used against the real API.
- **Upgrading from 0.3.0**: no database change. Deploy the solver wrappers again (**Deploy solvers** on each cluster, or `simkivo deploy-solvers NAME`) so clusters have `run_case.sh` for the bench products. `simkivo-api[online]` now installs both cloud SDKs; set `OPENAI_API_KEY` in `local.env` to offer OpenAI chats in the online or hybrid mode. The bench is command-line only for now (see docs/BENCH.md).

**日本語**

- **LLM ベンチ**（新しいパッケージ `simkivo-bench`、CLI `simkivo-bench`）：会話で受けた CAE の依頼を、LLM が検証済みの結果まで運べるかを測る。1 試行は Chat サービスそのものを通した 1 つの会話（ダッシュボードの Chat と同じ系統プロンプト・ツール・承認カード）。ユーザー役は、レビュー済みで凍結した日本語・英語の依頼を送り、質問にはケースの隠れた事実の表だけから答え（質問と事実の対応は固定の判定モデルが決め、キャッシュする）、承認カードを承認し、途中変更のパターンでは最初のカードを新しい条件とともに却下する。判定（gate・must・score・should）は 6 軸：要求理解、確認・対話、解析設定、実行・障害対応、結果の妥当性（参照解に対して）、報告の誠実さ（報告値はその会話のランの KPI と一致すること）。総合点は出さない。
- **スイート `core` 0.2.0**：片持ち梁（解析解）、平行平板の流れ（平面ポアズイユ流、IAPWS の水）、DFG 2D-1 の円柱（Schäfer & Turek 1996）。完全指定・重要条件の欠落・途中変更の会話。`simkivo-bench oracle` で全ケースを正しい設定で先に解き、オラクルが不合格のクラスタではベンチを始めない。
- **再開できる実行**：実行ディレクトリに計画、完了した試行ごとの記録、会話の全文、イベントを残す。環境の誤り（残高切れ・キー・接続・サーバー）は試行として数えず、再試行するか、そのモデルの列を `--resume` まで一時停止する。プロバイダ別の費用の上限（`--budget`）、計画への言語・モデルの追加（`--add-langs`、`--add-models`）、過去の試行からの見積もりと実績の記録（`estimates.jsonl`）。
- **レポート**（英語版と日本語版、HTML・Markdown・PDF。PDF は `simkivo-bench[pdf]`）：数値から生成する概要、評価した会話の言語、6 軸とパターン別のレーダーチャート（色付きの凡例）、合格率（pass@1、pass^k）、不合格の内訳、速度（LLM の呼び出し・待ち時間・LLM とツールの時間・トークン・実効出力速度）、見積もりと実績、オラクル、ケース・モデル別の合格数、全評価項目の説明。`simkivo-bench report` で今の判定で採点し直せる。最初の結果（7 モデル、504 試行）：[Conversational CAE Benchmark](https://github.com/hirtanak/simkivo/wiki/Conversational-CAE-Benchmark)。
- **ベンチ用の製品**（単独でも使える）：`bench_beam`（OpenFOAM `solidDisplacementFoam`、収束で停止、反力はつり合いから）、`bench_channel`（`simpleFoam`、断面の圧力と流量の収支）、`bench_cylinder`（境界層付きの Gmsh メッシュ、放物線の入口）。ケースは自己完結した OpenFOAM のケースで、新しいラッパー `solvers/openfoam/run_case.sh` で動く。既定のメッシュで参照解との差は梁 1.2 %、流路 0.5 %、円柱の Cd 0.04 %。
- **OpenAI API** を Chat のプロバイダに追加（`simkivo-llm[openai]`、Responses API、`store=False`、推論の項目を次の呼び出しに引き継ぐ）：online・hybrid モード、`OPENAI_API_KEY`、`SIMKIVO_OPENAI_MODEL`（既定 `gpt-6.2-sol`）、`SIMKIVO_OPENAI_EFFORT`。Claude API のプロバイダも実際の API で使った。
- **0.3.0 からの更新**：データベースの変更はない。ベンチ用の製品のために、クラスタのソルバーのラッパーを配り直す（各クラスタの **Deploy solvers**、または `simkivo deploy-solvers 名前`）。`simkivo-api[online]` は両方のクラウドの SDK を入れるようになった。OpenAI の会話を使うには `local.env` に `OPENAI_API_KEY` を設定する（online・hybrid モード）。ベンチは今のところコマンドラインのみ（docs/BENCH.ja.md）。

## 0.3.0 — job arrays, Bayesian optimisation, single sign-on and sharing

**English**

- **Trials as job arrays**: a trial of several designs is built, sent as one archive and submitted as one job array (Slurm `--array`, OpenPBS `-J`); each design runs in its own subdirectory `d<n>` of the job directory, and its run follows its own element (state, log, results, cancel). The runs of an array share one status query per poll. `array_max_parallel` in the cluster configuration caps how many designs run at once (Azure CycleCloud clusters: their maximum compute nodes); `job_arrays: false` or the trial form's checkbox turns it off. A design whose case does not build is left out of the array.
- **Suggested trials (Bayesian optimisation)** (trial kind `suggest`, "Suggest next (Bayesian)" in the trial form, chat's create_trial): a Gaussian process per objective (Matern 5/2, maximum likelihood) on the study's completed runs proposes the next q designs by expected improvement; with several objectives, ParEGO (random Chebyshev weights per design) aims at different parts of the Pareto front, and the q designs are chosen with a kriging believer. Ranges default to the study's trials; only designs that pass the product's constraints are proposed. The preview and the approval card show the predictions (mean ± standard deviation). Fewer than 2 runs per parameter (at least 5) asks for a DOE first. Same data and seed, same proposals. numpy and scipy only.
- **Single sign-on (OpenID Connect)**: Authorization Code with PKCE against any OIDC provider (tested with Keycloak), ID tokens verified (signature from the provider's keys, issuer, audience, expiry, nonce); sign-in limited by email domain or group; admin role from groups or `simkivo-api user role`; existing users linked by an email an administrator sets (`simkivo-api user email`). `SIMKIVO_AUTH` = both (default with OIDC) | oidc | password. The login page shows **Sign in with …**.
- **Sharing studies**: the owner shares a study with users or groups (from the identity provider at sign-in, or `simkivo-api user groups`) as viewer (trials, runs, results, charts, 3D, ranking) or editor (also adds trials and retries runs, which count in the study's budget). Only the owner changes the budget, sharing, or deletes the study; only a run's owner deletes it. Shared studies appear in the list with who shared them; the Studies page has a **Share** panel and hides what the user's role does not allow. The chat assistant reads shared studies too. A study not shared with a user stays invisible to them (404).
- **Shared chats, live updates, users page**: chats stay private; the owner of a study's chat can share it with the study's readers, who read it (and its approval cards) without writing in it. Run updates of a shared study, and of its shared chats, reach everyone who may read it live. Administrators get a **Users** page (sign-in methods, groups, roles; API `/api/admin/users`).
- **Upgrading from 0.2.2**: the API upgrades the database when it starts (users' details and groups, study members, shared chats; the old file is kept as `simkivo.db.bak-0008`). **Every existing user becomes a member**: make yourself an administrator with `simkivo-api user role NAME admin` (the Users page and future administrator-only settings need it). Nothing is shared until a study's owner shares it. Single sign-on stays off until `SIMKIVO_OIDC_*` is set (docs/SETUP.md). Trials of several designs now go as job arrays by default; clusters whose scheduler cannot run arrays can set `job_arrays: false`.

**日本語**

- **試行をジョブ配列で投入**：複数の案がある試行は、ケースを 1 つのアーカイブで送り、1 本のジョブ配列（Slurm `--array`、OpenPBS `-J`）で投入する。各案はジョブディレクトリの `d<番号>` で動き、ランは自分の要素（状態、ログ、結果、キャンセル）を追う。同じ配列のランは状態の問い合わせを 1 回にまとめる。クラスタ設定の `array_max_parallel` で同時に動く案の数を絞れる（Azure CycleCloud のクラスタは計算ノードの最大数）。`job_arrays: false` か試行のフォームのチェックで使わないこともできる。ケースを作れなかった案は配列から外す。
- **ベイズ最適化による次の試行の提案**（試行の種類 `suggest`、試行のフォームの「Suggest next (Bayesian)」、Chat の create_trial）：スタディの完了したランから目的ごとにガウス過程（Matern 5/2、最尤推定）を作り、期待改善量（EI）で次の q 件を提案する。目的が複数のときは ParEGO（案ごとにランダムな重みのチェビシェフ和）でパレートの異なる部分を狙い、q 件は kriging believer で選ぶ。範囲は既定でスタディの試行の範囲、製品の制約を満たす案だけを出す。プレビューと承認カードに予測値 ± 標準偏差を示す。完了ランがパラメータ数 × 2（最低 5）未満なら DOE を案内する。同じデータと種なら同じ提案。numpy と scipy だけで実装。
- **シングルサインオン（OpenID Connect）**：任意の OIDC の ID 基盤に Authorization Code + PKCE でログイン（Keycloak で確認）。ID トークンを検証（ID 基盤の公開鍵による署名、発行者、宛先、期限、nonce）。メールのドメインやグループでログインできる人を絞る。管理者はグループか `simkivo-api user role` で決める。既存のユーザーとは、管理者が設定したメール（`simkivo-api user email`）で紐づける。`SIMKIVO_AUTH` = both（OIDC 設定時の既定）| oidc | password。ログイン画面に **Sign in with …** を表示する。
- **スタディの共有**：所有者が、ユーザーまたはグループ（ログイン時に ID 基盤から、または `simkivo-api user groups`）にスタディを共有する。閲覧者（試行、ラン、結果、グラフ、3D、ランキング）と編集者（試行の追加とランの再投入もでき、そのランはスタディの予算に数える）。予算の変更・共有・スタディの削除は所有者だけ、ランの削除はランの所有者だけ。共有されたスタディは一覧に共有した人と共に表示し、Studies 画面に **Share** パネルを置き、役割で許されない操作は隠す。Chat のアシスタントも共有されたスタディを読める。共有されていないスタディは見えない（404）。
- **会話の共有、ライブ更新、ユーザー画面**：会話は既定で個人のもの。スタディの会話は、その所有者がスタディの閲覧者に共有でき、共有相手は読めるが書けない（承認もできない）。共有されたスタディのランの更新と共有された会話は、読める人全員にライブで届く。管理者には **Users** 画面（ログイン方法、グループ、役割。API `/api/admin/users`）。
- **0.2.2 からの更新**：API は起動時にデータベースを更新する（ユーザーの情報、グループ、スタディの共有、会話の共有のテーブルを追加。元のファイルは `simkivo.db.bak-0008` として残す）。**既存のユーザーはすべて member になる**ので、`simkivo-api user role 名前 admin` で自分を管理者にする（Users 画面などに必要）。スタディは所有者が共有するまで共有されない。シングルサインオンは `SIMKIVO_OIDC_*` を設定するまで無効（docs/SETUP.ja.md）。複数の案がある試行は既定でジョブ配列になる。配列を使えないスケジューラのクラスタは `job_arrays: false` を設定する。

## 0.2.2 — cluster lifecycle and CycleCloud buttons

**English**

- **Stop keeps, Start reuses, Delete removes the scheduler's disks** (`/sched`, `/shared`), as verified in Azure: Stop is CycleCloud's terminate, Start attaches the same disks again with their files. Starting now waits until the scheduler node itself is up (minutes after CycleCloud says the cluster started) and records its new host key (a new VM at the same address), so runs and terminals reach it. Deleting a cluster goes through CycleCloud's CLI; CycleCloud 8.11 keeps persistent disks, so the disks tagged with that cluster are then deleted from Azure, saying so (never attached ones). Cluster cards show the disks a cluster keeps, and the delete confirmation says what is lost.
- **Clusters page**: an **Azure CycleCloud** box with **New server**, **Slurm cluster** and **OpenPBS cluster**. A cluster goes on the ready server (or the one you pick); without one, the server is created together with it. The server wizard can create Slurm and/or OpenPBS clusters once the server is ready, priced together.
- **Upgrading from 0.2.1**: nothing to do; restart with `scripts/services.sh restart`.

**日本語**

- **停止でスケジューラのディスク（`/sched`、`/shared`）を残し、起動で再利用し、削除で消す**（Azure で確認）：停止は CycleCloud の terminate で、起動すると同じディスクがファイルごと付き直る。起動は、スケジューラノード自体が使えるようになるまで待ち（CycleCloud がクラスタを起動済みとしてから数分かかる）、新しいホスト鍵（同じアドレスの新しい VM）を記録するので、ランとターミナルがそのまま使える。クラスタの削除は CycleCloud の CLI で行う。CycleCloud 8.11 は永続ディスクを消さないので、その後そのクラスタのタグが付いたディスクを Azure から削除し、その旨を表示する（接続中のディスクは消さない）。クラスタのカードに保持しているディスクを表示し、削除の確認で失われるものを示す。
- **Clusters 画面**：**Azure CycleCloud** の枠に **New server**、**Slurm cluster**、**OpenPBS cluster**。クラスタは準備のできたサーバー（または選んだサーバー）に作り、サーバーが無ければ一緒に作る。サーバー作成画面では、サーバーの準備後に作る Slurm / OpenPBS クラスタも選べ、料金も合わせて表示する。
- **0.2.1 からの更新**：作業は不要。`scripts/services.sh restart` で再起動する。

## 0.2.1 — browser terminal

**English**

- **Browser terminal** for Azure CycleCloud clusters: **Terminal** on a cluster's card opens a shell on its scheduler node in a new browser tab, and on a run in its job directory (**Terminal on compute node** while it runs). xterm.js over a WebSocket on the dashboard's own HTTPS port, then SSH through the CycleCloud VM. Off by default (`SIMKIVO_TERMINAL=on`, `SIMKIVO_TERMINAL_USERS`); one-time tickets, same-origin check, idle and total time limits, session limits, closed at logout; every session logged and recorded (asciicast, downloadable from **Terminal sessions**, kept 30 days). An open terminal keeps its cluster from the idle stop.
- **Fixed**: deleting a cluster right after stopping it could leave a compute node stuck in CycleCloud's termination (its VM already gone), and the operation waited for 30 minutes without saying why, leaving the scheduler's disks. Deletion no longer asks CycleCloud to terminate twice, shows the nodes it waits for, and removes the records of nodes whose VMs are gone.
- **Upgrading from 0.2.0**: the API adds the terminal session table when it starts. The terminal stays off until `SIMKIVO_TERMINAL=on` and `SIMKIVO_TERMINAL_USERS` are set in `local.env` (docs/SETUP.md); restart with `scripts/services.sh restart`, which also restarts the HTTPS front that now relays the terminal's WebSocket.

**日本語**

- **ブラウザのターミナル**（Azure CycleCloud のクラスタ）：クラスタのカードの **Terminal** で、スケジューラノードのシェルをブラウザの別タブで開く。ランから開くとそのジョブのディレクトリで開く（実行中は **Terminal on compute node** も使える）。xterm.js と、ダッシュボード自身の HTTPS ポート上の WebSocket、そこから CycleCloud VM 経由の SSH。既定で無効（`SIMKIVO_TERMINAL=on`、`SIMKIVO_TERMINAL_USERS`）。使い捨ての接続券、同一オリジンの確認、アイドルと合計の時間制限、同時数の上限、ログアウトで切断。すべてのセッションを記録し、入出力も保存する（asciicast、**Terminal sessions** からダウンロード、30 日保存）。ターミナルを開いている間、そのクラスタはアイドル停止しない。
- **修正**：クラスタを停止した直後に削除すると、CycleCloud 上で計算ノードが終了中のまま止まり（VM はもう無い）、操作が理由を示さず最大 30 分待ち、スケジューラのディスクが残ることがあった。削除で CycleCloud に終了を二重に頼まない、待っているノードを表示する、VM の無いノードの記録を外す、ようにした。
- **0.2.0 からの更新**：API は起動時にターミナルのセッション記録のテーブルを追加する。ターミナルは `local.env` に `SIMKIVO_TERMINAL=on` と `SIMKIVO_TERMINAL_USERS` を設定するまで無効（docs/SETUP.ja.md）。`scripts/services.sh restart` で再起動する（ターミナルの WebSocket を中継するようになった HTTPS のフロントも再起動される）。

## 0.2.0 — Azure CycleCloud from the dashboard

**English**

- **Azure CycleCloud servers** (Clusters page, new package `simkivo-cloud`): choose the subscription, name and region; Simkivo runs read-only checks (login, permissions, quota, free names) and shows a plan with hourly prices, and creates nothing until you approve it. Each server gets its own resource group (`simkivo-<name>-rg`, every resource tagged `managed-by=simkivo`), a new SSH key and admin password (never reused, deleted with the server), a VM (D2as_v7 by default) on Ubuntu with a 128 GB OS disk and CycleCloud 8.11, a managed identity, and an HTTPS / SSH address open only to your IP. Start, stop (its clusters are stopped first) and delete it from the dashboard; a stopped VM is reported clearly instead of a connection timeout.
- **Clusters on a server**: Slurm or OpenPBS, node OS Ubuntu 22.04 (default), Ubuntu 22.04 / 24.04 HPC for InfiniBand sizes, AlmaLinux 8 / 9 HPC or Rocky 9 (OpenPBS needs a RHEL-compatible OS), VM sizes chosen automatically (AMD v7 / v8 first, Intel when AMD is short), Spot compute nodes by default, a 64 GB `/sched` and 128 GB `/shared` disk, idle stop (default 60 minutes). OpenFOAM v2606 and Open MPI 4.1.2 are installed on every plain Ubuntu node by a cluster-init project, and MPI jobs are spread over as many nodes as their ranks need (pinned to the compute subnet); the solver wrappers and OpenCourant are deployed once the cluster is up. Deleting a cluster also deletes the disks its scheduler left behind. Jobs reach the nodes by SSH through the CycleCloud VM.
- **Multi-node runs**: a run's ranks are spread evenly over nodes of the cluster's `max_tasks_per_node` cores (8 ranks on 4-core nodes: 2 nodes); a rank count that does not split evenly is refused with nearby counts that do. A node whose software setup keeps failing is reported with the failing cluster-init step instead of waiting 30 minutes. A completed job whose last output file is not yet visible to the scheduler is fetched once more before it is called failed.
- **Node images and node problems**: *Build node image* bakes OpenFOAM and Open MPI into an Ubuntu 22.04 image in an Azure Compute Gallery for faster node starts. A run waiting on a cloud cluster for more than 10 minutes shows which nodes fail to set up. Clusters declare their solvers (`solvers` in the cluster configuration): a product whose solver a cluster lacks (OpenFOAM on an OpenPBS / AlmaLinux cluster) is refused and greyed out in the forms. Clusters on AlmaLinux / Rocky load HPC-X (Open MPI 4.1.9, verified with OpenCourant on 2 nodes); multi-node OpenPBS jobs pass the node file to mpirun, and OpenCourant starts its engine by absolute path with its environment forwarded, so ranks started over SSH find it.
- **Operations**: creating, starting, stopping, deleting and deploying run in the background with each step shown live, survive a page reload, and are marked interrupted if the API restarts.
- **Clusters added from the dashboard** (SSH clusters as well as cloud ones) are stored in the database next to `clusters.yaml`; **Deploy solvers** on any cluster card copies the wrappers and installs OpenCourant.
- **Fixed**: OpenCourant 20261011 names its converters with `_gf` (`anim_to_vtk_gf`, `th_to_csv_gf`); a failed chart or 3D conversion is a warning on the run instead of failing it.
- **Upgrading from 0.1.1**: the API upgrades the database when it starts (clusters, cloud servers, operations, run notices; the old file is kept as `simkivo.db.bak-0004`). `clusters.yaml` keeps working; clusters added on the Clusters page are stored next to it. `max_tasks_per_node` now means the cores of one node: runs with more ranks are spread over several nodes instead of being capped. Deploy the solver wrappers again (**Deploy solvers** or `simkivo deploy-solvers`), since OpenCourant's `run.sh` changed. Creating Azure resources needs the Azure CLI logged in on the Simkivo server (docs/SETUP.md).

**日本語**

- **Azure CycleCloud サーバー**（Clusters 画面、新しいパッケージ `simkivo-cloud`）：サブスクリプション、名前、リージョンを選ぶと、Simkivo が読み取りだけのチェック（ログイン、権限、クォータ、名前の重複）をして時間あたりの料金付きのプランを表示する。承認するまで何も作らない。サーバーごとに専用のリソースグループ（`simkivo-<名前>-rg`、全リソースに `managed-by=simkivo` のタグ）、新しい SSH 鍵と管理者パスワード（再利用せず、サーバーとともに削除）、Ubuntu（OS ディスク 128 GB）に CycleCloud 8.11 を入れた VM（既定 D2as_v7）、マネージド ID、自分の IP にだけ開いた HTTPS / SSH を作る。Dashboard から起動・停止（先にクラスタを停止）・削除でき、VM が停止しているときは接続のタイムアウトではなくその旨を表示する。
- **サーバー上のクラスタ**：Slurm または OpenPBS。ノードの OS は Ubuntu 22.04（既定）、InfiniBand のサイズ向けの Ubuntu 22.04 / 24.04 HPC、AlmaLinux 8 / 9 HPC、Rocky 9（OpenPBS は RHEL 互換が必要）。VM サイズは自動選択（AMD の v7 / v8 を優先し、足りなければ Intel）、計算ノードは既定で Spot、`/sched` 64 GB と `/shared` 128 GB のディスク、アイドル時の自動停止（既定 60 分）。通常の Ubuntu のノードには cluster-init で OpenFOAM v2606 と Open MPI 4.1.2 を入れ、MPI のジョブはランク数に応じて複数ノードに分ける（計算用サブネットに限定）。クラスタの起動後にソルバーのラッパーと OpenCourant を配置する。クラスタを削除すると、スケジューラが残したディスクも削除する。ジョブは CycleCloud VM 経由の SSH でノードに届く。
- **複数ノードの計算**：ランを、クラスタの `max_tasks_per_node` コアのノードに均等に分ける（4 コアのノードに 8 ランクなら 2 ノード）。均等に分けられないランク数は、近い有効な数を示して受け付けない。ソフトウェアの導入が失敗し続けるノードは、30 分待たずに失敗した cluster-init の手順を表示する。終了したジョブの最後の出力ファイルがまだスケジューラから見えないときは、失敗と判定する前にもう一度取得する。
- **ノードイメージとノードの異常**：*Build node image* で、OpenFOAM と Open MPI を入れた Ubuntu 22.04 のイメージを Azure Compute Gallery に作り、ノードの起動を速くする。クラウドクラスタで 10 分以上待っているランには、導入に失敗しているノードを表示する。クラスタは使えるソルバーを宣言し（クラスタ設定の `solvers`）、そのソルバーがないクラスタ（OpenPBS / AlmaLinux での OpenFOAM など）への投入は拒否し、フォームでも選べないようにする。AlmaLinux / Rocky のクラスタは HPC-X（Open MPI 4.1.9、OpenCourant で 2 ノードを確認）を使う。複数ノードの OpenPBS のジョブは mpirun にノードファイルを渡し、OpenCourant はエンジンを絶対パスで起動して環境変数も引き継ぐので、SSH で起動されたランクでも見つかる。
- **操作の記録**：作成・起動・停止・削除・配置はバックグラウンドで動き、各ステップをライブで表示する。ページを再読み込みしても続き、API が再起動したときは中断として記録する。
- **Dashboard から追加したクラスタ**（SSH のクラスタもクラウドのクラスタも）は `clusters.yaml` と並べてデータベースに保存する。どのクラスタのカードにも **Deploy solvers** があり、ラッパーの配置と OpenCourant の導入ができる。
- **修正**：OpenCourant 20261011 の変換ツール名の `_gf`（`anim_to_vtk_gf`、`th_to_csv_gf`）に対応。グラフや 3D の変換の失敗は、ランを失敗にせず警告として表示する。
- **0.1.1 からの更新**：API は起動時にデータベースを更新する（クラスタ、クラウドサーバー、操作の記録、ランの通知。元のファイルは `simkivo.db.bak-0004` として残す）。`clusters.yaml` はそのまま使え、Clusters 画面で追加したクラスタはその隣に保存される。`max_tasks_per_node` は 1 ノードのコア数の意味になり、それより多いランクのランは上限で止めずに複数ノードに分ける。OpenCourant の `run.sh` が変わったので、ソルバーのラッパーを配置し直す（**Deploy solvers** または `simkivo deploy-solvers`）。Azure のリソースを作るには、Simkivo サーバーで Azure CLI にログインしておく（docs/SETUP.ja.md）。

## 0.1.1 — studies with trials, retry and resume, budgets, Claude API

**English**

- **Database migrations** (Alembic): the API upgrades the schema when it starts and keeps a copy of the previous database (`simkivo.db.bak-<revision>`, or `.bak-v0.1.0`). A v0.1.0 database is recognised and upgraded in place. `simkivo-api db current | upgrade | history`.
- **Product-agnostic study views**: each product declares its default objectives, and each KPI is "lower", "higher" or "none" (diagnostics such as the cell count). The Study page picks its axes and ranking from these (selectable ranking KPI), and the Pareto front handles mixed directions (for example, maximise absorbed energy and minimise peak force). Runs and Compare follow the same definitions as the chat tools.
- **Studies and trials** (new Studies page, replaces Study): a study is one design task (product, objectives, baseline) and holds trials, each a batch of runs: a Latin-hypercube DOE, hand-picked designs, or a refinement around the best designs of an earlier trial (shown as a tree). Switch between studies in the side list, view all trials or one, preview the designs before submitting. Chats can belong to a study: the assistant knows its trials and adds new ones there (`list_studies`, `get_study`, `create_study`, `create_trial`; `submit_study` and `rank_runs` take a study). Runs grouped by label in v0.1.0 are imported as studies; old `/study` links open them. The Runs page shows each run's study and trial (linked) and filters by study.
- **Dashboard end-to-end tests** (Playwright, `apps/dashboard/e2e`) in CI: runs and study filters, creating and switching studies, previewing and submitting a trial, the run limit, retrying a walltime failure, the offline chat lock and the login redirect, against an in-browser mock of the API.
- **Claude API and a strict offline mode** for the chat assistant: `SIMKIVO_LLM_MODE` = `offline` (default; local LLM only, the Claude client is never loaded), `online` (Claude API only) or `hybrid` (chosen per chat). Each chat stays bound to its provider; a Claude chat cannot continue in offline mode. The Claude provider (`claude-opus-5-5` by default, `simkivo-api[online]`) replays its thinking blocks unchanged, uses prompt caching and the server-side refusal fallback, and reports cost per chat.
- **Study budgets**: every study has a spending limit (default 100 USD) and a run limit (default 1000), changeable per study on the Studies page, in the API or from chat, with site defaults in `SIMKIVO_STUDY_BUDGET_USD` / `SIMKIVO_STUDY_MAX_RUNS`. A trial or retry is estimated before submission (median wall time of earlier runs on that cluster, else the wall-clock limit, times ranks and the cluster's price) and refused if it would go over; the preview and the chat approval card show the estimate. Clusters without a price only count runs.
- **Retry and resume**: a finished run can be retried (fresh case and job) or, for products whose job script continues from its last checkpoint (the transient motorBike DDES), resumed in its job directory. Both create a new run linked to the old one, in the same study and trial, optionally with a longer wall-clock limit; a superseded failure no longer counts as failed in the study. Runs take a per-run wall-clock limit (New run page, API). Failures at the wall-clock limit (Slurm TIMEOUT, PBS Exit_status -29), out of memory, node failure and pre-emption are recognised and explained. Chat tool `restart_run`.
- **Chat assistant**: calls approval tools directly (the approval card is the confirmation) instead of asking in text; an empty model answer is retried instead of ending the turn; `rank_runs` keeps the baseline off the Pareto front and gives a better/worse verdict per objective (and the crash box mass).
- **Fixed**: the run detail (`/runs/<id>`) and New run pages were missing from the repository (an ignore rule for run results also matched `apps/dashboard/app/runs/`); database backups are always created readable by the owner only; a hand-picked trial is limited to 30 designs before they are validated.
- **Upgrading from 0.1.0**: the API upgrades the database when it starts and keeps the old file as `simkivo.db.bak-v0.1.0`; studies are created from the run labels of 0.1.0. The LLM mode defaults to `offline`, which behaves like 0.1.0 (Ollama only). For the Claude API, install `simkivo-api[online]` and set `SIMKIVO_LLM_MODE` and `ANTHROPIC_API_KEY` (docs/SETUP.md).

**日本語**

- **データベースのマイグレーション**（Alembic）：API の起動時にスキーマを最新にし、更新前のデータベースの複製（`simkivo.db.bak-<リビジョン>`、v0.1.0 からは `.bak-v0.1.0`）を残す。v0.1.0 のデータベースもそのまま更新できる。`simkivo-api db current | upgrade | history`。
- **製品に依存しない Study 画面**：製品ごとに既定の目的を定め、各 KPI を「小さいほど良い」「大きいほど良い」「なし」（セル数などの参考値）に分類した。Study 画面はこれに従って軸とランキングを決め（ランキングの KPI は選べる）、向きの異なる目的（吸収エネルギーは最大化、ピーク荷重は最小化など）のパレートにも対応した。Runs と Compare も Chat のツールと同じ定義を使う。
- **スタディと試行**（新しい Studies 画面。Study 画面を置き換える）：スタディは 1 つの設計課題（製品、目的、基準ラン）で、ランのまとまりである試行を持つ。試行は、ラテン超方格の DOE、手で選んだ案、前の試行の上位案の周りに範囲を絞った DOE のいずれか（派生関係を木で表示）。左の一覧でスタディを切り替え、全試行または 1 つの試行を表示し、投入前に案を確認できる。Chat の会話をスタディに紐づけると、アシスタントがその試行を把握し、新しい試行をそこへ追加する（`list_studies`、`get_study`、`create_study`、`create_trial`。`submit_study` と `rank_runs` もスタディを受け取る）。v0.1.0 でラベルによってまとめていたランはスタディとして取り込み、古い `/study` のリンクはそれを開く。Runs 画面に各ランのスタディと試行（リンク付き）を表示し、スタディで絞り込める。
- **Dashboard の E2E テスト**（Playwright、`apps/dashboard/e2e`）を CI に追加：ランとスタディの絞り込み、スタディの作成と切り替え、試行のプレビューと投入、ラン数の上限、wall-clock 停止の再投入、オフラインでの Chat のロック、ログインへの転送を、ブラウザ内でモックした API に対して確認する。
- **Claude API と厳密なオフラインモード**（Chat アシスタント）：`SIMKIVO_LLM_MODE` を `offline`（既定。ローカル LLM だけで、Claude のクライアントは読み込まない）、`online`（Claude API だけ）、`hybrid`（会話ごとに選ぶ）から選ぶ。会話は作ったときのプロバイダに固定され、Claude の会話は offline では続けられない。Claude のプロバイダ（既定 `claude-opus-5-5`、`simkivo-api[online]` が必要）は thinking ブロックをそのまま送り返し、プロンプトキャッシュと拒否時のサーバー側フォールバックを使い、会話ごとの費用を表示する。
- **スタディの予算**：スタディごとに費用の上限（既定 100 USD）とラン数の上限（既定 1000）を持ち、Studies 画面・API・Chat から変更できる。サイトの既定値は `SIMKIVO_STUDY_BUDGET_USD` / `SIMKIVO_STUDY_MAX_RUNS`。試行と再投入は投入前に費用を見積もり（同じクラスタでの過去ランの所要時間の中央値、なければ wall-clock の上限 × ランク数 × クラスタの単価）、上限を超えるなら投入しない。見積もりは試行のプレビューと Chat の承認カードに表示する。単価のないクラスタではラン数だけを数える。
- **再投入と再開**：終わったランを再投入（新しいケースとジョブ）できる。ジョブスクリプトが最後のチェックポイントから続けられる製品（motorBike の非定常 DDES）は、同じジョブディレクトリで再開もできる。どちらも元のランと紐づいた新しいランを同じスタディ・試行に作り、wall-clock の上限を延ばせる。置き換えられた失敗はスタディの失敗数に数えない。ランごとに wall-clock の上限を指定できる（New run 画面と API）。wall-clock の上限による停止（Slurm の TIMEOUT、PBS の Exit_status -29）、メモリ不足、ノード障害、プリエンプションを判別して説明する。Chat のツール `restart_run`。
- **Chat アシスタント**：承認が必要なツールは、文章で確認せずに直接呼ぶ（承認カードが確認になる）。モデルの返答が空のときは、ターンを終えずに再度問い合わせる。`rank_runs` はパレートから基準ランを除き、目的ごとに改善・悪化の判定（クラッシュボックスでは質量も）を返す。
- **修正**：ラン詳細（`/runs/<id>`）と New run のページがリポジトリに含まれていなかった（ラン結果を除外する設定が `apps/dashboard/app/runs/` にも当たっていた）。データベースのバックアップを常に所有者だけが読める権限で作る。手で選ぶ試行は、検証の前に 30 案までに制限する。
- **0.1.0 からの更新**：API は起動時にデータベースを更新し、元のファイルを `simkivo.db.bak-v0.1.0` として残す。0.1.0 のランのラベルからスタディを作る。LLM のモードは既定で `offline` で、0.1.0 と同じ動作（Ollama のみ）になる。Claude API を使うには `simkivo-api[online]` を入れ、`SIMKIVO_LLM_MODE` と `ANTHROPIC_API_KEY` を設定する（docs/SETUP.ja.md）。

## 0.1.0 — first public release

**English**

- **Products and solvers**:
  - Products: crash box (OpenCourant), Ahmed body, motorBike windscreen, transient motorBike (DDES) and water splash (interFoam VOF), all with OpenFOAM v2606 except the crash box.
  - Parametric CAD (CadQuery), meshing (Gmsh, snappyHexMesh) and KPI extraction.
- **Clusters**:
  - Slurm and PBS over SSH.
  - Per-cluster job environment (solver location, modules, environment variables).
  - `simkivo deploy-solvers` and `simkivo check`.
  - Azure CycleCloud and AWS ParallelCluster start, stop and status (experimental, tested with mocked responses only).
  - Core-hour and cost display.
- **Dashboard**:
  - Runs with live state and progress, charts, 3D animations, comparison.
  - Design studies with a Pareto front, Clusters page, HTTPS with login and a client IP allowlist.
- **Chat assistant**: Ollama, tool calling with schema validation, approval before submitting or cancelling jobs, batch studies and ranking.
- **Samples**: motorBike samples A, B1 and C1 with a reproduction script, plus setup and sample guides in English and Japanese.

**日本語**

- **製品とソルバー**：
  - 製品は、クラッシュボックス（OpenCourant）、Ahmed body、motorBike のウインドスクリーン、motorBike の非定常計算（DDES）、水かけ（interFoam の VOF）の 5 つ。クラッシュボックス以外は OpenFOAM v2606 で計算する。
  - パラメトリック CAD（CadQuery）、メッシュ生成（Gmsh、snappyHexMesh）、KPI の抽出。
- **クラスタ**：
  - SSH 経由の Slurm / PBS。
  - クラスタごとのジョブ環境（ソルバーの場所、module、環境変数）。
  - `simkivo deploy-solvers` と `simkivo check`。
  - Azure CycleCloud と AWS ParallelCluster の起動・停止・状態の取得（実験的。模擬応答でのみテスト）。
  - コア時間と費用の表示。
- **Dashboard**：
  - 状態と進捗をライブで表示するラン、グラフ、3D アニメーション、比較。
  - パレート図付きの設計スタディ、Clusters ページ、ログインと接続元 IP 制限付きの HTTPS。
- **Chat アシスタント**：Ollama、スキーマ検証付きのツール呼び出し、ジョブの投入・キャンセル前の承認、一括スタディとランキング。
- **サンプル**：motorBike のサンプル A・B1・C1 と再現用スクリプト、英日のセットアップガイドとサンプルガイド。
