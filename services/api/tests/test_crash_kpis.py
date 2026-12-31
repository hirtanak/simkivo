"""Crash box KPIs from a real OpenCourant result, and adding new KPIs to runs that lack them."""

import shutil
from pathlib import Path

import pytest
from conftest import USER, wait_state
from simkivo_api import cli
from simkivo_api.audit import AuditEvent
from simkivo_api.db import Database, Run
from simkivo_api.products import PRODUCTS
from simkivo_api.studies import comparable
from simkivo_model import kpi
from sqlalchemy import select

FIXTURE = Path(__file__).parent / "fixtures" / "crashbox"
CRASH = PRODUCTS["crashbox"]


def test_kpis_of_a_real_run():
    k = CRASH.kpis(FIXTURE, {}, {})
    assert k["max_crush_mm"] == 53.33 and k["crush_stroke_mm"] == pytest.approx(52.83)  # 0.5 mm gap
    assert k["contact_time_ms"] == pytest.approx(0.05) and 10.9 < k["stop_time_ms"] < 11.1
    # what the solver's energies say agrees with the momentum the KPIs come from
    assert k["energy_error_pct"] == -0.4 and abs(k["energy_balance_error_pct"]) < 0.1
    assert k["base_force_work_ratio"] == pytest.approx(1, abs=0.02)
    assert k["contact_energy_ratio"] < 0.01 and k["hourglass_energy_ratio"] < 0.001 and k["added_mass_pct"] == 0
    assert k["peak_force_raw_kN"] > k["peak_force_kN"]
    assert k["crush_complete"] == k["history_complete"] == 1 and "_warnings" not in k
    assert {c for c, _ in CRASH.checks} <= set(k)  # every check the product lists is there
    assert {c["key"] for c in CRASH.describe()["checks"]} == {c for c, _ in CRASH.checks}


def test_backfill_adds_what_is_missing_and_changes_nothing(tmp_path, monkeypatch, capsys):
    db = Database(f"sqlite:///{tmp_path / 'simkivo.db'}")
    old = {"max_crush_mm": 53.33, "final_impactor_velocity_ms": -1.136, "peak_force_kN": 90.0, "_usage": {"x": 1}}

    def add(rid, state="COMPLETED", results=True, product="crashbox"):
        with db.session() as s:
            s.add(Run(id=rid, owner_id="u", label=rid, product=product, params={}, options={}, cluster="dev",
                      ntasks=1, state=state, kpis=dict(old)))
            s.commit()
        if results:
            shutil.copytree(FIXTURE, tmp_path / "runs" / rid / "results")

    add("a")
    add("failed", state="FAILED")
    add("gone", results=False)

    def kpis(rid):
        with db.session() as s:
            return s.get(Run, rid).kpis

    monkeypatch.setenv("SIMKIVO_DATA", str(tmp_path))
    assert cli.kpis_command(["backfill", "--dry-run"]) == 0
    assert "would be added to 1 runs" in capsys.readouterr().out and kpis("a") == old
    assert cli.kpis_command(["backfill", "--product", "crashbox"]) == 0
    text = capsys.readouterr()
    assert "added to 1 runs (0 lack none, 1 without stored results, 0 cannot be judged, 0 judged differently, 0 failed)" in text.out
    assert "peak_force_kN 90.0 (now 102.85)" in text.err  # reported, not changed
    assert "velocity" not in text.err  # only stored with fewer digits
    new = kpis("a")
    assert {k: new[k] for k in old} == old
    assert new["crush_stroke_mm"] == pytest.approx(52.83) and new["energy_error_pct"] == -0.4
    assert kpis("failed") == old == kpis("gone")
    assert new["_backfill"]["version"] and "crush_stroke_mm" in new["_backfill"]["keys"]
    assert cli.kpis_command(["backfill"]) == 0
    assert "added to 0 runs (1 lack none" in capsys.readouterr().out
    with db.session() as s:
        assert [e.action for e in s.scalars(select(AuditEvent))] == ["kpis.backfill"]


def _history(change=lambda rows: rows) -> str:
    head, *rows = (FIXTURE / "CRASHBOXT01.csv").read_text().splitlines()
    return "\n".join([head, *change(rows)]) + "\n"


def test_backfill_judges_earlier_runs_again(tmp_path, monkeypatch, capsys):
    """The stored speed (three digits) and the stored verdict do not decide: the history does."""
    db = Database(f"sqlite:///{tmp_path / 'simkivo.db'}")
    late = _history(lambda rows: [r for r in rows if float(r.split(",")[0]) >= 4])

    def add(rid, th, **kpis):
        res = tmp_path / "runs" / rid / "results"
        res.mkdir(parents=True)
        if th:
            (res / "CRASHBOXT01.csv").write_text(th)
        with db.session() as s:
            s.add(Run(id=rid, owner_id="u", label=rid, product="crashbox", params={}, options={}, cluster="dev",
                      ntasks=1, state="COMPLETED", kpis={"max_crush_mm": 53.33, **kpis}))
            s.commit()

    add("lost_start", late, final_impactor_velocity_ms=-1.136, crush_complete=1)
    add("rounded", _history(), final_impactor_velocity_ms=0.0)
    add("no_csv", None, final_impactor_velocity_ms=0.0)
    add("short", _history(lambda rows: rows[:1]), crush_complete=1)

    def run(rid):
        with db.session() as s:
            return s.get(Run, rid)

    assert comparable(run("lost_start")) and not comparable(run("rounded")) and not comparable(run("no_csv"))
    monkeypatch.setenv("SIMKIVO_DATA", str(tmp_path))
    assert cli.kpis_command(["backfill", "--dry-run"]) == 0
    text = capsys.readouterr()
    assert "2 cannot be judged, 1 judged differently" in text.out
    assert "lost_start: judged again: crush_complete 1 -> 0" in text.err
    assert "rounded: stored values kept, though they differ: final_impactor_velocity_ms 0.0" in text.err
    assert cli.kpis_command(["backfill"]) == 0
    assert not comparable(run("lost_start")) and run("lost_start").kpis["history_complete"] == 0
    assert "crush_stroke_mm" not in run("lost_start").kpis
    assert comparable(run("rounded")) and not comparable(run("no_csv"))
    assert run("short").kpis["crush_complete"] == 1  # nothing to judge it by: as it was, and reported


def test_a_speed_that_changes_sign_is_a_difference():
    assert not cli._same_kpi(0.0, 0.0004) and not cli._same_kpi(-0.0001, 0.0001)
    assert cli._same_kpi(-1.136, -1.136364) and cli._same_kpi(0.0, 0.0)


def test_a_lost_start_does_not_win_a_study(make_client):
    """The review's case: the first 4 ms of the history lost make a crush of 22.5 instead of 53.3 mm."""
    client, _ = make_client(None)
    res = {"good": _history(), "lost": _history(lambda rows: [r for r in rows if float(r.split(",")[0]) >= 4])}
    with client:
        sid = client.post("/api/studies", json={"name": "S", "product": "crashbox"}).json()["id"]
        out = client.post(f"/api/studies/{sid}/trials", json={
            "kind": "manual", "cluster": "dev", "spec": {"designs": [{"thickness": 1.6}, {"thickness": 1.8}]}}).json()
        db = client.app.state.db
        for run, th in zip(out["runs"], res.values(), strict=True):
            wait_state(client, run["id"], {"COMPLETED", "FAILED", "ERROR"})
            db.update(run["id"], state="COMPLETED", kpis=kpi.crash_kpis(th, 50, 10, gap_mm=0.5, th_dt_ms=0.01, end_time_ms=20))
        d = client.get(f"/api/studies/{sid}").json()
        assert d["best"]["run_id"] == out["runs"][0]["id"] and d["not_comparable"] == 1
        # nor does a model learn from it: one run is too few
        with pytest.raises(ValueError, match="1 "):
            studies = client.app.state.studies
            studies.dataset(studies.get(USER, sid), ranges={"thickness": [1.4, 2.0]})
