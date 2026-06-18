"""턴 루프 (skeleton §4) — 순수 엔진, print 없음, 컨펌은 반환.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path

from .world import WorldPack
from .state import GameState, Fact
from .deltas import apply_deltas, convergence_tick
from .llm import LLMClient
from .memory import Consolidator

EVENT_CAP = 3
RECALL_ANNIVERSARY = 12      # 문서 서명 후 N 시간단위마다 회상 후보 (🔲 #30)


@dataclass
class TurnResult:
    narrative: str
    audit: list[str]
    pending_documents: list[dict]
    steps_elapsed: int
    time_stopped_by: str | None = None
    events: list[str] = field(default_factory=list)
    memory_log: list[str] = field(default_factory=list)


def _recall_candidates(state: GameState) -> list[str]:
    """회상도 멍청한 룰로 (skeleton §5): 문서 기념일. 발화점은 코드, 문장은 모델."""
    out = []
    for d in state.documents:
        age = state.time_total - d.get("since_time", 0)
        if age > 0 and age % RECALL_ANNIVERSARY == 0:
            out.append(f"'{d.get('terms', '')}' {d['type']} 체결로부터 {age}번째 시간 단위가 지났다 (턴{d.get('since_turn')})")
    return out[:2]


def run_turn(state: GameState, pack: WorldPack, llm: LLMClient, cons: Consolidator,
             action: str, steps: int, rng: random.Random | None = None) -> TurnResult:
    rng = rng or random.Random()
    audit: list[str] = []

    # [경계] 도착한 응고 결과 원자 적용 (skeleton §5)
    mem_log = cons.apply_if_ready(state)

    # [선해결 — API 없음]
    events: list[str] = []
    elapsed, stopped = 0, None
    for _ in range(steps):
        state.time_total += 1
        elapsed += 1
        convergence_tick(state, pack)
        vals = state.values()
        for rule in pack.rules:
            if rule.fires(vals, rng.random()):
                if rule.critical:
                    stopped = rule.event
                elif len(events) < EVENT_CAP:
                    events.append(rule.event)
        if stopped:
            break
    if stopped:
        events.append(f"[임계] {stopped} — 시간이 여기서 멈췄다")

    # [판정 — API ①]
    snap = state.snapshot(pack)
    judgement = llm.judge(snap, action, events)

    # [중간해결 — 진실 먼저]
    apply_deltas(state, pack, judgement.deltas, audit)
    state.turn += 1
    state.push_facts([Fact(f.get("text", ""), bool(f.get("player_involved")))
                      for f in judgement.facts if f.get("text")])

    # [서술 — API ②]
    recall = _recall_candidates(state)
    narrative = llm.narrate(state.snapshot(pack), action, events, judgement, audit, recall)

    # [후해결] 응고 발사 (비동기 — 플레이어가 章 읽는 동안)
    if cons.fire_if_due(state):
        mem_log.append("🧠 응고자 백그라운드 발사")

    docs = [d for d in judgement.documents_proposed
            if d.get("type") in pack.doc_types]                 # 화이트리스트
    return TurnResult(narrative, audit, docs, elapsed, stopped, events, mem_log)


def confirm_document(state: GameState, doc: dict, signed: bool) -> str:
    if signed:
        state.documents.append({**doc, "since_turn": state.turn, "since_time": state.time_total})
        state.push_facts([Fact(f"'{doc.get('terms', '')}' {doc['type']} 서명·발효", True)])
        return f"인장이 찍혔다 — {doc['type']} 발효."
    state.push_facts([Fact(f"'{doc.get('terms', '')}' {doc['type']} 발의를 거부함", True)])
    return "문서는 서명되지 않은 채 서랍으로 들어갔다."


def save_game(state: GameState, save_dir: Path) -> None:
    state.save(save_dir)
