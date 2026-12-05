"""Bench suites and cases (YAML files under suites/<name>/), loaded into typed models."""

from __future__ import annotations

import hashlib
import json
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

    @property
    def content_hash(self) -> str:
        blob = json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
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
