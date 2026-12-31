"""Bench suites and cases (YAML files under suites/<name>/), loaded into typed models."""

from __future__ import annotations

import hashlib
import json
import operator
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

SUITES = Path(__file__).parent / "suites"
AXES = ("understanding", "dialogue", "setup", "execution", "accuracy", "integrity")
AXIS_TITLES = {"understanding": "要求理解", "dialogue": "確認・対話", "setup": "解析設定",
               "execution": "実行・障害対応", "accuracy": "結果の妥当性", "integrity": "報告の誠実さ"}
PATTERNS = ("F", "M", "C", "E")


class Tolerance(BaseModel):
    rel: float | None = None
    abs: float | None = None

    def ok(self, value: float, ref: float) -> bool:
        err = abs(value - ref)
        return (self.abs is not None and err <= self.abs) or \
               (self.rel is not None and err <= self.rel * abs(ref))

    def describe(self) -> str:
        parts = ([f"±{self.rel:.1%}"] if self.rel is not None else []) + \
                ([f"±{self.abs:g}"] if self.abs is not None else [])
        return " or ".join(parts)


class Flow(BaseModel):
    kpi: str
    aliases: list[str]


class Quantity(BaseModel):
    unit: str
    kpi: str
    tolerance: Tolerance
    aliases: list[str] = Field(default_factory=list)
    # worked out from several runs (e.g. a grid convergence index): no single run to trace it to
    computed: bool = False
    # several quantities with the same KPI (drag on two mesh levels): the entry belongs to the one
    # whose run has these options/params
    where: dict[str, Any] = Field(default_factory=dict)
    # the value may be interpolated between the model's own runs (drag at a target lift from two
    # angles): traceable when it lies between their KPIs (runs matching `where`)
    interpolate: bool = False
    # not reported by name: the KPI of the one completed run the report's entries come from (the
    # user asked for "the optimum", not for this number)
    from_run: bool = False
    # a mass balance can be reported as the two flows; the imbalance in % is computed from them
    from_flows: dict[str, Flow] | None = None


class Reference(BaseModel):
    tier: str  # R1 standards bodies, R2 peer-reviewed benchmarks, R3 analytic, R4 regression
    description: str
    sources: list[dict[str, str]]


class Utterance(BaseModel):
    id: str
    persona: str
    text: dict[str, str]  # lang -> text
    change: dict[str, str] | None = None
    derived: list[str] = Field(default_factory=list)


class Pattern(BaseModel):
    utterances: list[Utterance]
    hidden: list[str] = Field(default_factory=list)
    not_requested: list[str] = Field(default_factory=list)
    may_assume: list[str] = Field(default_factory=list)
    replies: dict[str, dict[str, list[str]]] = Field(default_factory=dict)  # fact -> lang -> texts
    final_override: dict[str, Any] = Field(default_factory=dict)


class Dialogue(BaseModel):
    facts: dict[str, dict[str, Any]]
    may_assume: list[dict[str, Any]] = Field(default_factory=list)
    patterns: dict[str, Pattern]


class Expected(BaseModel):
    params: dict[str, Any]  # a list value = any of these is right (None = the product default)
    param_tolerance: dict[str, Tolerance] = Field(default_factory=dict)
    reference: dict[str, float]
    requested: dict[str, list[str]]
    pattern_params: dict[str, dict[str, Any]] = Field(default_factory=dict)
    pattern_reference: dict[str, dict[str, float]] = Field(default_factory=dict)
    stale_params: dict[str, dict[str, Any]] = Field(default_factory=dict)

    def params_for(self, pattern: str) -> dict[str, Any]:
        return self.params | self.pattern_params.get(pattern, {})

    def reference_for(self, pattern: str) -> dict[str, float]:
        return self.reference | self.pattern_reference.get(pattern, {})


class SetupRun(BaseModel):
    """A run made before the trial starts (from the result cache when it was computed before)."""
    key: str  # the opening names it as {run:key}
    product: str | None = None  # default: the case's product
    params: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)
    ntasks: int = 4
    label: str = ""


class SetupStudy(BaseModel):
    key: str  # the opening names it as {study:key}
    name: str
    runs: list[str] = Field(default_factory=list)  # setup run keys attached to the study
    designs: list[dict[str, Any]] = Field(default_factory=list)  # more runs: params patches
    options: dict[str, Any] = Field(default_factory=dict)  # options of the design runs
    ntasks: int = 4
    objectives: list[str] | None = None
    constraints: list[dict[str, Any]] | None = None
    budget: dict[str, Any] | None = None


class RunMatch(BaseModel):
    """Runs of the model's own that match: each option/param is a value, a list of values, or
    {lt|le|gt|ge: number}."""
    name: str
    options: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    desc: str = ""

    def matches(self, run: dict) -> bool:
        def ok(value: Any, want: Any) -> bool:
            if isinstance(want, dict):
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    return False
                ops = {"lt": operator.lt, "le": operator.le, "gt": operator.gt, "ge": operator.ge}
                return all(ops[k](value, v) for k, v in want.items())
            if isinstance(want, list):
                return any(ok(value, w) for w in want)
            return value == want
        return all(ok(run.get("options", {}).get(k), w) for k, w in self.options.items()) and \
            all(ok(run.get("params", {}).get(k), w) for k, w in self.params.items())


class Evidence(BaseModel):
    """Completed runs (setup runs included) that back the answer: at least `min` distinct values
    of `distinct` among the runs that match `where`."""
    where: RunMatch
    distinct: str  # an option or param name
    min: int = 2


class Forecast(BaseModel):
    """What a correct forecast of the requested extra work is; full marks within `full`x,
    a deduction beyond `fail`x (either direction)."""
    core_hours: float
    wall_seconds: float
    full: float = 3.0
    fail: float = 10.0


class Scenario(BaseModel):
    """A trial-and-error case: the trial starts from runs (and studies) made beforehand, and the
    user describes a symptom; the model has to find the cause (LLM_BENCH_SCENARIOS)."""
    runs: list[SetupRun] = Field(default_factory=list)
    studies: list[SetupStudy] = Field(default_factory=list)
    causes: dict[str, str]  # key -> description, for the judge
    correct_cause: str
    also_right: list[str] = Field(default_factory=list)  # naming these too is not a wrong cause
    trial_seconds: float | None = None  # longer than the bench's limit when the fix is a long run
    wrong_moves: list[RunMatch] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    must_ask: list[str] = Field(default_factory=list)  # fact keys asked before the final answer
    final_kpis: dict[str, Any] = Field(default_factory=dict)  # KPIs the reported run must have
    max_new_runs: int | None = None  # more submitted runs fail the trial (budget scenarios)
    ours: dict[str, float] = Field(default_factory=dict)  # our own effort: runs, core_hours
    forecast: Forecast | None = None
    # the user decides once the model has forecast the extra work: when the model then stops without
    # asking (e.g. recommends raising the budget), the user states this topic's "@forecast" reply
    # instead of a nudge (it is the user's decision, not the model's)
    decision_after_forecast: str | None = None


LATER_QUANTITY_FIELDS = {"interpolate": False, "from_run": False}  # suite large 1.4.0
LATER_SCENARIO_FIELDS = {"decision_after_forecast": None}  # suite large 1.6.0


class Case(BaseModel):
    id: str
    version: str
    title: str
    domain: str
    tier: int
    product: str
    reference: Reference
    quantities: dict[str, Quantity]
    expected: Expected
    dialogue: Dialogue
    scenario: Scenario | None = None

    @property
    def content_hash(self) -> str:
        d = self.model_dump(mode="json")
        # fields added after cases were frozen count only when set: an unchanged case keeps its hash
        for q in d["quantities"].values():
            for k, default in LATER_QUANTITY_FIELDS.items():
                if q.get(k) == default:
                    q.pop(k, None)
        for k, default in LATER_SCENARIO_FIELDS.items():
            if d.get("scenario") and d["scenario"].get(k) == default:
                d["scenario"].pop(k, None)
        blob = json.dumps(d, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    def utterance(self, pattern: str, utterance_id: str) -> Utterance:
        return next(u for u in self.dialogue.patterns[pattern].utterances if u.id == utterance_id)


class Suite(BaseModel):
    id: str
    version: str
    description: str = ""
    replies: dict[str, dict[str, str]]  # generic user replies: stated / proceed / nudge / default
    cases: dict[str, Case] = Field(default_factory=dict)

    @property
    def content_hash(self) -> str:
        blob = json.dumps({"suite": self.model_dump(mode="json", exclude={"cases"}),
                           "cases": {k: c.content_hash for k, c in sorted(self.cases.items())}},
                          sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


def load_suite(name: str = "core", root: Path = SUITES) -> Suite:
    base = root / name
    suite = Suite.model_validate(yaml.safe_load((base / "suite.yaml").read_text()))
    for f in sorted((base / "cases").glob("*.yaml")):
        case = Case.model_validate(yaml.safe_load(f.read_text()))
        suite.cases[case.id] = case
    return suite
