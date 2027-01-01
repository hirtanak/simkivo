"""The gate of the default mesher (scripts/qualify_meshnavo.py): incomplete or broken evidence never passes."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

SCRIPT = Path(__file__).parents[3] / "scripts/qualify_meshnavo.py"


@pytest.fixture(scope="module")
def q():
    spec = importlib.util.spec_from_file_location("qualify_meshnavo", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def report(q):
    """A complete run in which the two meshers differ by 2 %."""
    meshed, solved = q.matrix(False)
    out = {"refine_all": False, "limits": q.LIMITS, "meshes": [], "solves": []}
    for part, rows in (("meshes", meshed + solved), ("solves", solved)):
        for n, p, s in rows:
            for m in q.RUNS if n in q.DESIGNS else q.MESHERS:
                out[part].append({"name": n, "size": s, "mesher": m, "problems": []})
                if part == "meshes":
                    out[part][-1] |= {"params": p, "nodes": 500, "elements": 480, "aspect_max": 2.0, "angle_min": 80.0,
                                      "angle_max": 100.0, "area_mm2": 5e4}
                    continue
                k = (list(q.DESIGNS).index(n) + 1) * (1.02 if m == "meshnavo" else 1)
                out[part][-1] |= {
                    "exit_code": 0, "crush_complete": 1, "max_crush_mm": 20 + k, "peak_force_kN": 200 - 5 * k, "mean_force_kN": 50 + k, "late_force_ratio": 0.5,
                    "energy_balance_error_pct": 0.1, "hourglass_energy_ratio": 0.001, "contact_energy_max_ratio": 0.001,
                    "added_mass_pct": 0.0}
    return out


def _failed(q, report):
    failed = []
    curve = (np.linspace(0, 30, 50), np.linspace(1, 100, 50))
    result = q.judge(report, lambda n, s, m: curve, lambda what, bad: failed.extend(f"{what}: {b}" for b in bad))
    return "\n".join(failed), result


def _row(report, name, mesher="meshnavo", part="solves", size=5.0):
    return next(r for r in report[part] if (r["name"], r["mesher"], r["size"]) == (name, mesher, size))


def test_a_complete_run_passes(q, report):
    failed, result = _failed(q, report)
    assert failed == "" and len(result["comparison"]) == len(q.DESIGNS) + len(q.REFINED)
    assert result["rank_correlation"]["5"]["peak_force_kN"] == 1
    assert sum(c["holdout"] for c in result["comparison"]) == len(q.HOLDOUT) >= 5


@pytest.mark.parametrize("change, message", [
    (lambda r: r["solves"].remove(_row(r, "plain")), "no row for ('plain', 5.0, 'meshnavo')"),
    (lambda r: r["meshes"].remove(_row(r, "mesh-03", part="meshes", size=3.0)), "no row for ('mesh-03', 3.0, 'meshnavo')"),
    (lambda r: r.update(solves=r["solves"][:6]), "no sound pair of solves"),
    (lambda r: r["solves"].append(copy.deepcopy(_row(r, "bead-x"))), "2 rows for ('bead-x', 5.0, 'meshnavo')"),
    (lambda r: _row(r, "mesh-03", part="meshes", size=3.0).update(problems=["degenerate"]), "degenerate"),
    (lambda r: _row(r, "bead-x", part="meshes").update(params={}), "other parameters for"),
    (lambda r: _row(r, "bead-x", "gmsh").update(problems=["the solve failed"]), "the solve failed"),
    (lambda r: _row(r, "bead-x").update(peak_force_kN=float("nan")), "peak_force_kN is nan"),
    (lambda r: _row(r, "mesh-03", part="meshes", size=3.0).update(aspect_max=float("nan")), "aspect_max is nan"),
    (lambda r: _row(r, "mesh-03", part="meshes", size=3.0).pop("elements"), "elements is None"),
    (lambda r: _row(r, "mesh-03", part="meshes", size=3.0).update(area_mm2=0), "area_mm2 is 0"),
    (lambda r: _row(r, "bead-x", part="meshes").update(angle_min=12.0), "element shapes outside"),
    (lambda r: _row(r, "bead-x").update(exit_code=1), "the solve failed"),
    (lambda r: _row(r, "bead-x").pop("crush_complete"), "the solve failed"),
    (lambda r: _row(r, "bead-x").pop("late_force_ratio"), "late_force_ratio is None"),
    (lambda r: _row(r, "bead-x").update(hourglass_energy_ratio=0.2), "hourglass_energy_ratio 0.2 over"),
    (lambda r: _row(r, "bead-x").update(peak_force_kN=140.0), "peak_force_pct -2"),
    (lambda r: [_row(r, n, "gmsh").update(mean_force_kN=60.0) for n in q_designs()], "rank correlation nan"),
    (lambda r: r["solves"].remove(_row(r, "plain", "gmsh-2")), "no row for ('plain', 5.0, 'gmsh-2')"),
    # each run of Gmsh is a reference for what is decided
    (lambda r: _row(r, "bead-x", "gmsh-3").update(peak_force_kN=140.0), "decided otherwise than by Gmsh"),
])
def test_incomplete_or_broken_evidence_fails(q, report, change, message):
    change(report)
    assert message in _failed(q, report)[0]


def q_designs():
    spec = importlib.util.spec_from_file_location("q2", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.DESIGNS


def test_a_peak_the_product_warns_of_has_no_limit(q, report):
    _row(report, "bead-xy").update(peak_force_kN=100.0, late_force_ratio=0.98)
    failed, result = _failed(q, report)
    assert failed == ""
    row = next(c for c in result["comparison"] if c["name"] == "bead-xy" and c["size"] == 5)
    assert row["peak_limited"] and row["peak_force_pct"] < -40 and "peak_force_pct" in row["limits_missed"][0]
    flips = result["decisions"]["5"]["constraint_flips"]
    assert flips["n"] > 5 and flips["decided"] == []


@pytest.mark.parametrize("curve", [([], []), ([0, 10, 30], [0, float("nan"), 5]), ([0, 0, 0], [0, 1, 1]), ([0, 30], [0, 1, 2])])
def test_a_broken_force_curve_fails(q, report, curve):
    failed = []
    bad, good = tuple(map(np.array, curve)), (np.linspace(0, 30, 50), np.linspace(1, 100, 50))
    q.judge(report, lambda n, s, m: bad if (n, m) == ("plain", "meshnavo") else good,
            lambda what, p: failed.extend(p))
    assert any("force over the travel" in f for f in failed) and any("no sound pair of solves: plain" in f for f in failed)


def test_differences_are_from_the_mean_of_gmshs_runs(q, report):
    row = _row(report, "bead-x")
    for m, f in zip(q.GMSH, (0.95, 1.0, 1.05), strict=True):
        _row(report, "bead-x", m)["max_crush_mm"] = row["max_crush_mm"] * f
    failed, result = _failed(q, report)
    c = next(c for c in result["comparison"] if (c["name"], c["size"]) == ("bead-x", 5))
    assert failed == "" and c["crush_pct"] == 0 and c["gmsh_spread_pct"]["crush_pct"] == 10


def test_ties_share_their_rank(q):
    assert q.spearman([1, 2, 2, 3], [1, 2, 2, 3]) == pytest.approx(1)
    assert q.spearman([1, 2, 2, 3], [1, 3, 2, 4]) == q.spearman([1, 2, 2, 3], [1, 2, 3, 4]) < 1
    assert np.isnan(q.spearman([1, 1, 1], [1, 2, 3]))


def test_a_changed_report_is_not_judged_again(q, report, tmp_path, monkeypatch):
    text = json.dumps(report)
    (tmp_path / "report.json").write_text(text)
    (tmp_path / "report.sha256").write_text(hashlib.sha256(text.encode()).hexdigest())
    monkeypatch.setattr(q, "loading", lambda case: (np.linspace(0, 30, 50), np.linspace(1, 100, 50)))
    assert q.rejudge(tmp_path) is False  # no time histories: nothing to judge by
    for r in report["solves"]:
        case = tmp_path / f"{r['name']}-{r['size']:g}-{r['mesher']}"
        case.mkdir()
        (case / "CRASHBOXT01.csv").write_text(json.dumps(r))
    monkeypatch.setattr(q, "history_kpis", lambda f: json.loads(f.read_text()))
    assert q.rejudge(tmp_path) is True
    assert (tmp_path / "report.json").read_text() == text  # the evidence stays as it was
    _row(report, "bead-xy")["peak_force_kN"] = 163.0
    (tmp_path / "report.json").write_text(json.dumps(report))
    assert q.rejudge(tmp_path) is False
    failed = json.loads((tmp_path / "rejudged.json").read_text())["failed"]
    assert "it was changed" in failed[0] and "the report says 163.0" in failed[1]
