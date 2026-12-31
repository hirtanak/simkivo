"""The steps of scripts/check_upgrade.sh inside the installation: old (make the data with the old release),
new (what the new release makes of them), back (the old release on the backup). The cluster in the
configuration does not answer, so nothing is computed."""

import asyncio
import os
import sys
from pathlib import Path

CONFIG = """clusters:
  gone:
    scheduler: slurm
    transport: {type: ssh, host: 127.0.0.1, port: 9, user: nobody}
    workdir_root: /nowhere
"""
KPIS = {"max_crush_mm": 30.0, "peak_force_kN": 120.0, "absorbed_energy_J": 2400.0, "mean_force_kN": 60.0,
        "crush_complete": 1, "history_complete": 1}


def ok(cond: object, what: str) -> None:
    print(("ok    " if cond else "FAIL  ") + what, flush=True)
    if not cond:
        sys.exit(1)


async def main() -> None:
    step, data = sys.argv[1], Path(sys.argv[2])
    from simkivo_api.db import Database, Run, Study, Trial
    from simkivo_api.main import create_app
    from simkivo_api.products import PRODUCTS

    data.mkdir(exist_ok=True)
    config = data / "clusters.yaml"
    config.write_text(CONFIG)
    crash = PRODUCTS["crashbox"]

    def run(rid: str, state: str) -> Run:
        return Run(id=rid, label=rid, owner_id="local", product="crashbox", cluster="gone", state=state,
                   params=crash.params().model_dump(), options=crash.options().model_dump())

    if step == "old":
        db = Database(f"sqlite:///{data / 'simkivo.db'}")
        with db.session() as s:
            s.add(Study(id="s1", owner_id="local", name="Old", product="crashbox", objectives=["max_crush_mm", "peak_force_kN"]))
            s.add(Trial(id="t1", study_id="s1", seq=1, kind="doe", label="T1",
                        spec={"n": 6, "ranges": {"thickness": [1.4, 2.4]}}))
            s.commit()
            for i in range(6):
                t = 1.4 + 0.2 * i
                s.add(Run(id=f"done{i}", label=f"T1 D{i:02d}", owner_id="local", product="crashbox", cluster="gone", study_id="s1",
                          trial_id="t1", state="COMPLETED", params=crash.params(thickness=t).model_dump(), options=crash.options().model_dump(),
                          kpis=KPIS | {"max_crush_mm": 60 - 15 * t, "peak_force_kN": 70 * t}, build_info={"solver": "opencourant"}))
            s.add(run("failed", "FAILED"))
            s.commit()
        with db.session() as s:
            ok("mesher" not in s.get(Run, "done0").options, "the old release stores no mesher")

    os.environ["SIMKIVO_AUTH"] = "off"
    app = create_app(data, config)
    async with app.router.lifespan_context(app):  # the API starts, as under uvicorn
        ok(True, f"the {step} release starts on the database")
        await check(step, app)
    if step == "old":  # as builds of main between 0.8.0 and 0.9.0 queue a run; waiting when the old release stops
        with db.session() as s:
            s.add(run("queued", "QUEUED"))
            s.commit()


async def check(step: str, app) -> None:
    from simkivo_api.products import PRODUCTS

    crash, db = PRODUCTS["crashbox"], app.state.db
    ok(db.get("done5").kpis["max_crush_mm"] == 60 - 15 * 2.4, "results are there")
    if step != "new":
        return
    from simkivo_api import conditions
    from simkivo_api.db import Run
    from simkivo_api.studies import Studies
    from simkivo_model import meshers

    runner = app.state.runner
    st = Studies(db, runner)
    study = st.get("local", "s1")
    d = st.summary("local", study, detail=True)
    ok(d["best"]["run_id"] == "done5" and d["best"]["cautions"], "the study is ranked, with a caution on the old peak forces")
    ok([c["mesher_version"] for c in d["conditions"]] == ["unknown"], "its runs count as meshed by an unknown version")

    def refused(what: str, call, why: str = "") -> None:
        try:
            call()
        except ValueError as e:
            text = str(e)
            ok(why in text if why else "gmsh" in text.lower() or "version" in text, f"{what}: refused ({text[:90]}...)")
        else:
            ok(False, f"{what}: not refused")

    refused("retry of an old run", lambda: runner.restart("failed", "retry"))
    suggest = lambda: st.plan("local", "s1", "suggest", {"q": 1})
    refused("a further trial from peak forces that nothing judges yet", suggest, "kpis backfill")
    for r in db.list(None, study_id="s1", limit=100):  # as the backfill does where the results are kept
        if r.state == "COMPLETED":
            db.update(r.id, kpis={**r.kpis, "late_force_ratio": 0.5})
    refused("a further trial from the old runs", suggest)
    for _ in range(600):  # taken up when the API started
        if (q := db.get("queued")).state in ("ERROR", "FAILED", "COMPLETED"):
            break
        await asyncio.sleep(0.1)
    ok(q.state == "ERROR" and "--group gmsh" in (q.error or ""), f"the queued run is not built with another mesher ({q.state}: {(q.error or '')[-250:]})")
    ok(db.get("queued").options["mesher"] == "gmsh", "and says now what it meant")
    p = st.plan("local", "s1", "manual", {"designs": [{"thickness": 1.7}]})
    ok(p["options"]["mesher"] == "meshnavo" and p["conditions"]["mesher_version"] == meshers.installed("meshnavo"), "new designs use MeshNavo")
    with db.session() as s:
        for i in range(2):
            s.add(Run(id=f"new{i}", label=f"N{i}", owner_id="local", product="crashbox", cluster="gone", study_id="s1", state="COMPLETED",
                      params=crash.params(thickness=1.7 + i / 10).model_dump(), options=p["options"], kpis=KPIS | {"max_crush_mm": 5.0},
                      build_info={"mesher_versions": meshers.mesher_versions()}))
        s.commit()
    d = st.summary("local", study, detail=True)
    ok(len(d["conditions"]) == 2 and d["best"]["run_id"] == "done5", "old and new runs are not ranked together")
    ok(conditions.mesher_version(db.get("new0")) == meshers.installed("meshnavo"), "new runs know their mesher")


if __name__ == "__main__":
    asyncio.run(main())
