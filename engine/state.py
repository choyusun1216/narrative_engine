"""상태 + 기억 계층 (skeleton §2) — 진실은 여기, 기억은 디스크에.

의미 기억(documents·persistent_facts — 응고자 불가침)과
일화 기억(working_memory → chronicle → 콜드 아카이브)의 분리가 이 파일의 전부다.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .world import WorldPack


@dataclass
class Fact:
    text: str
    player_involved: bool = False


@dataclass
class TurnMemory:
    turn: int
    facts: list[Fact]
    consolidated: bool = False


@dataclass
class GameState:
    pack_path: str
    turn: int = 0
    time_total: int = 0                                   # 누적 시간 단위 (회상 트리거용)
    gauges: dict[str, float] = field(default_factory=dict)
    resources: dict[str, float] = field(default_factory=dict)

    # ── 의미 기억 (국가의 문서고 — 응고자 권한 밖, 영구·무손실) ──
    documents: list[dict] = field(default_factory=list)   # 서명된 문서: type/with/terms/since_turn/since_time
    persistent_facts: list[str] = field(default_factory=list)

    # ── 일화 기억 (주인공의 경험 — 응고되고 바램) ──
    working_memory: list[TurnMemory] = field(default_factory=list)
    chronicle: list[str] = field(default_factory=list)    # append-only, 재압축 금지

    flags: dict = field(default_factory=dict)

    # ─────────────────────────────────────────────
    @classmethod
    def new(cls, pack: WorldPack, pack_path: str) -> "GameState":
        return cls(pack_path=pack_path,
                   gauges={n: float(g["initial"]) for n, g in pack.gauges.items()},
                   resources={n: float(r["initial"]) for n, r in pack.resources.items()})

    def values(self) -> dict[str, float]:
        return {**self.gauges, **self.resources}

    def push_facts(self, facts: list[Fact]) -> None:
        """같은 턴의 facts는 병합 — 서명 등 후속 사실이 별도 엔트리를 만들면 응고 배치가 어긋난다."""
        if self.working_memory and self.working_memory[-1].turn == self.turn \
                and not self.working_memory[-1].consolidated:
            self.working_memory[-1].facts.extend(facts)
        else:
            self.working_memory.append(TurnMemory(self.turn, facts))

    def unconsolidated(self, protect_recent: int = 2) -> list[TurnMemory]:
        """응고 대상 = 미응고분 중 최근 N턴 제외 (밀어내기 — 절벽 방지, skeleton §5)."""
        pool = [tm for tm in self.working_memory if not tm.consolidated]
        return pool[:-protect_recent] if len(pool) > protect_recent else []

    def snapshot(self, pack: WorldPack) -> str:
        wm = [{"턴": tm.turn, "사실": [f.text for f in tm.facts]}
              for tm in self.working_memory if not tm.consolidated]
        d = {
            "세계": pack.title,
            "시점": f"{self.time_total}{pack.time_unit}째 (턴 {self.turn})",
            "게이지": {k: round(v) for k, v in self.gauges.items()},
            "자원": {k: round(v) for k, v in self.resources.items()},
            "발효 중 문서": self.documents or "없음",
            "영구 사실": self.persistent_facts or "없음",
            "연대기(과거 아크)": self.chronicle[-8:] or "없음",
            "최근 기억(상세)": wm or "없음",
        }
        return json.dumps(d, ensure_ascii=False, indent=1)

    # ── 영속화: 기억은 디스크에 산다 (skeleton §2) ──
    def save(self, save_dir: Path) -> None:
        save_dir.mkdir(parents=True, exist_ok=True)
        d = asdict(self)
        (save_dir / "state.json").write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, save_dir: Path) -> "GameState":
        d = json.loads((save_dir / "state.json").read_text(encoding="utf-8"))
        d["working_memory"] = [
            TurnMemory(tm["turn"], [Fact(**f) for f in tm["facts"]], tm["consolidated"])
            for tm in d["working_memory"]]
        return cls(**d)


def archive_append(save_dir: Path, entries: list[dict]) -> None:
    """콜드 아카이브 — 탈락 ≠ 삭제. 컨텍스트 밖, 토큰 0, 디스크는 공짜 (v2.8)."""
    save_dir.mkdir(parents=True, exist_ok=True)
    with open(save_dir / "archive.jsonl", "a", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")


def archive_search(save_dir: Path, keyword: str) -> list[dict]:
    """인양용 검색 — 인물 승격 등 코드 트리거가 호출 (v2.8 §7.1)."""
    p = save_dir / "archive.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if keyword in line:
            out.append(json.loads(line))
    return out
