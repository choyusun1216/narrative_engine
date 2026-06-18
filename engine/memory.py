"""응고화 (skeleton §5) — 비동기 발사, 다음 턴 경계 원자 적용, 헌법은 코드 거부권.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

from .state import GameState, TurnMemory, archive_append
from .llm import LLMClient, Consolidation

CONSOLIDATE_EVERY = 5      # 🔲 #25
PROTECT_RECENT = 2
PERSISTENT_CAP = 25        # 🔲 #29 — 2차 응고는 TODO(만석 시 경고만)


@dataclass
class PendingConsolidation:
    turns: list[int]
    result: Consolidation
    facts_by_id: dict[str, tuple[str, bool]]            # id -> (text, player_involved)
    notes: list[str] = field(default_factory=list)


class Consolidator:
    """발사는 비동기(플레이어가 章 읽는 동안), 적용은 다음 턴 경계에서 원자적으로."""

    def __init__(self, llm: LLMClient, save_dir: Path):
        self.llm, self.save_dir = llm, save_dir
        self._thread: threading.Thread | None = None
        self._pending: PendingConsolidation | None = None
        self._lock = threading.Lock()

    # ── 턴 경계 ①: 도착한 결과를 먼저 원자 적용 ──
    def apply_if_ready(self, state: GameState) -> list[str]:
        self.join()
        with self._lock:
            p, self._pending = self._pending, None
        if not p:
            return []
        log = list(p.notes)

        promoted, archived = [], []
        for fid, (text, pi) in p.facts_by_id.items():
            verdict = p.result.verdicts.get(fid, "compress")
            if verdict == "drop" and pi:                 # 헌법 ① — 코드 거부권
                verdict = "compress"
                log.append(f"⚖ 거부권: player_involved 사실 drop→compress ({text[:18]}…)")
            if verdict == "promote":
                promoted.append(text)
            elif verdict == "drop":
                archived.append({"turns": p.turns, "text": text})  # 탈락 ≠ 삭제

        span = f"턴{p.turns[0]}~{p.turns[-1]}"
        line = p.result.chronicle_line.strip()
        if line.startswith(span):                        # 모델이 기간을 중복 표기한 경우
            line = line[len(span):].lstrip(" :—-")
        if p.result.anchor:
            line += f" — {p.result.anchor}"              # 정서적 닻 (면허 1개)
        state.chronicle.append(f"{span}: {line}")        # append-only

        for t in promoted:
            if len(state.persistent_facts) < PERSISTENT_CAP:
                state.persistent_facts.append(t)
            else:
                log.append("⚠ 영구 슬롯 만석 — 2차 응고 필요 (🔲 #29)")

        if archived:
            archive_append(self.save_dir, archived)
        for tm in state.working_memory:                  # 응고분 작업 기억에서 제거
            if tm.turn in p.turns:
                tm.consolidated = True
        state.working_memory = [tm for tm in state.working_memory if not tm.consolidated]

        log.append(f"🧠 응고 적용: 턴{p.turns[0]}~{p.turns[-1]} → 승격 {len(promoted)} · "
                   f"연대기 1줄 · 아카이브 {len(archived)}")
        return log

    # ── 턴 경계 ②: 조건 맞으면 백그라운드 발사 ──
    def fire_if_due(self, state: GameState) -> bool:
        batch = state.unconsolidated(PROTECT_RECENT)
        if len(batch) < CONSOLIDATE_EVERY or self._thread is not None:
            return False
        batch = batch[:CONSOLIDATE_EVERY]
        facts_by_id: dict[str, tuple[str, bool]] = {}
        triples = []
        for tm in batch:
            for i, f in enumerate(tm.facts):
                fid = f"t{tm.turn}f{i}"
                facts_by_id[fid] = (f.text, f.player_involved)
                triples.append((fid, f.text, f.player_involved))
        turns = [tm.turn for tm in batch]
        span = f"턴{turns[0]}~{turns[-1]}"

        def work():
            res = self.llm.consolidate(triples, span)
            with self._lock:
                self._pending = PendingConsolidation(turns, res, facts_by_id)
            # 강제 종료 대비 디스크 선기록
            archive_append(self.save_dir, [{"_pending_chronicle": span,
                                            "line": res.chronicle_line}])

        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()
        return True

    def join(self) -> None:
        if self._thread is not None:
            self._thread.join()
            self._thread = None
