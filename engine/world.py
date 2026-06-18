"""월드팩 (skeleton §7) — 엔진은 장르를 모른다. 게이지·자원·문서·룰·프롬프트 전부 TOML.

새 장르 = 새 .toml 하나. 엔진 코드는 한 글자도 안 바뀐다.
"""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

_COND = re.compile(r"^\s*(\S+)\s*(<=|>=|<|>|==)\s*(-?\d+\.?\d*)\s*$")


@dataclass
class Rule:
    when: str
    chance: float
    event: str
    critical: bool = False

    def fires(self, values: dict[str, float], roll: float) -> bool:
        m = _COND.match(self.when)
        if not m:
            return False
        name, op, num = m.group(1), m.group(2), float(m.group(3))
        v = values.get(name)
        if v is None:
            return False
        ok = {"<": v < num, ">": v > num, "<=": v <= num,
              ">=": v >= num, "==": v == num}[op]
        return ok and roll < self.chance


@dataclass
class WorldPack:
    title: str
    tagline: str
    time_unit: str
    default_step: int
    world_brief: str
    style_card: str
    judge_extra: str
    gauges: dict[str, dict]                 # name -> {desc, initial}
    resources: dict[str, dict]              # name -> {initial, severity_map}
    severity: dict[str, float]              # minor/moderate/major
    turn_cap: float
    doc_types: list[str]
    rules: list[Rule]
    convergence: list[dict] = field(default_factory=list)
    narrator_extra: str = ""

    @classmethod
    def load(cls, path: str | Path) -> "WorldPack":
        d = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        meta, prompts = d["meta"], d["prompts"]
        sev = dict(d["severity"])
        return cls(
            title=meta["title"], tagline=meta.get("tagline", ""),
            time_unit=meta.get("time_unit", "턴"), default_step=meta.get("default_step", 1),
            world_brief=prompts["world_brief"], style_card=prompts["style_card"],
            judge_extra=prompts.get("judge_extra", ""), narrator_extra=prompts.get("narrator_extra", ""),
            gauges={g["name"]: g for g in d.get("gauges", [])},
            resources={r["name"]: r for r in d.get("resources", [])},
            severity={k: float(sev[k]) for k in ("minor", "moderate", "major")},
            turn_cap=float(sev.get("turn_cap", 12)),
            doc_types=list(d.get("documents", {}).get("types", [])),
            rules=[Rule(**r) for r in d.get("rules", [])],
            convergence=list(d.get("convergence", [])),
        )
