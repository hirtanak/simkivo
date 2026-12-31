"""Crash box KPIs from a real OpenCourant result, and adding new KPIs to runs that lack them."""

import shutil
from pathlib import Path

import pytest
from simkivo_api import cli
from simkivo_api.audit import AuditEvent
from simkivo_api.db import Database, Run
from simkivo_api.products import PRODUCTS
from sqlalchemy import select

FIXTURE = Path(__file__).parent / "fixtures" / "crashbox"
CRASH = PRODUCTS["crashbox"]


def test_kpis_of_a_real_run():
    k = CRASH.kpis(FIXTURE, {}, {})
    assert k["max_crush_mm"] == 53.33 and k["crush_stroke_mm"] == pytest.approx(52.83)  # 0.5 mm gap
    assert k["contact_time_ms"] == pytest.approx(0.05) and 10.9 < k["stop_time_ms"] < 11.1
    # what the solver's energies say agrees with the momentum the KPIs come from
    assert k["energy_error_pct"] == -0.4 and abs(k["energy_balance_error_pct"]) < 0.1
    assert k["force_work_ratio"] == pytest.approx(1, abs=0.02)
    assert k["contact_energy_ratio"] < 0.01 and k["hourglass_energy_ratio"] < 0.001 and k["added_mass_pct"] == 0
    assert k["peak_force_raw_kN"] > k["peak_force_kN"]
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
    assert "added to 1 runs (0 lack none, 1 without stored results, 0 failed)" in text.out
    assert "peak_force_kN 90.0 (now 102.85)" in text.err  # reported, not changed
    assert "velocity" not in text.err  # only stored with fewer digits
    new = kpis("a")
    assert {k: new[k] for k in old} == old
    assert new["crush_stroke_mm"] == pytest.approx(52.83) and new["energy_error_pct"] == -0.4
    assert kpis("failed") == old == kpis("gone")
    assert cli.kpis_command(["backfill"]) == 0
    assert "added to 0 runs (1 lack none" in capsys.readouterr().out
    with db.session() as s:
        assert [e.action for e in s.scalars(select(AuditEvent))] == ["kpis.backfill"]
