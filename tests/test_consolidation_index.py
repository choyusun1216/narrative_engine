"""응고 인덱스 정합성 + GC + 크래시 안전 — 장기 사실 조작이 엉뚱한 곳에 가지 않도록.

핵심 회귀: 응고자에게 보이는 인덱스는 **활성 사실**(은퇴 제외) 기준인데, 적용은 persistent_facts
(은퇴 포함 전체)에 했다 → 첫 은퇴 이후 모든 응고가 엉뚱한 사실을 은퇴/플래그/병합. 참조 동일성으로 번역해 고친다.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.state import GameState, Fact
from engine.llm import Consolidation, MockRouted
from engine.memory import (Consolidator, PendingConsolidation, CHRONICLE_CAP, RETIRED_CAP)


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="ne_cons_"))


def _scenario_state() -> GameState:
    """은퇴 1건이 활성 사실 사이에 낀 persistent_facts — 인덱스 어긋남이 드러나는 배치."""
    st = GameState()
    st.persistent_facts = [
        {"text": "A는 동맹이다", "type": "fact", "retired": False},          # 활성 idx 0
        {"text": "X는 죽었다", "type": "fact", "retired": True, "reason": "이전 응고"},  # 은퇴(전체 idx 1)
        {"text": "B는 배신했다", "type": "relationship", "retired": False},   # 활성 idx 1 (전체 idx 2)
        {"text": "C와 친구", "type": "fact", "retired": False},               # 활성 idx 2 (전체 idx 3)
    ]
    return st


def _apply(st: GameState, result: Consolidation) -> list[str]:
    """활성 참조를 fire처럼 캡처해 PendingConsolidation을 직접 주입하고 적용."""
    cons = Consolidator(None, _tmp())
    cons._pending = PendingConsolidation(
        turns=[1, 2], result=result, facts_by_id={},
        active_refs=st.long_term(), fired_day=0)            # 활성 사실 참조(순서 동일)
    return cons.apply_if_ready(st)


# ── ① 은퇴 인덱스 — 활성 idx 1은 'B는 배신했다'여야 한다 (전체 idx 1 'X는 죽었다' 아님) ──
def _retire_index():
    st = _scenario_state()
    _apply(st, Consolidation(verdicts={}, chronicle_line="t1~t2: 한 시기",
                             retirements=[{"index": 1, "reason": "배신 확인"}]))
    pf = {m["text"]: m for m in st.persistent_facts}
    assert pf["B는 배신했다"]["retired"] is True, "활성 idx1(B)이 은퇴되지 않음 — 버그 재현"
    assert pf["B는 배신했다"].get("reason") == "배신 확인", "엉뚱한 사실에 reason이 붙음"
    assert pf["A는 동맹이다"]["retired"] is False, "활성 idx0(A)이 잘못 건드려짐"
    assert pf["X는 죽었다"].get("reason") == "이전 응고", "이미 은퇴된 사실이 덮어쓰여짐(중복 적용)"


# ── ② 플래그 인덱스 — 활성 idx 2는 'C와 친구' ──
def _flag_index():
    st = _scenario_state()
    _apply(st, Consolidation(verdicts={}, chronicle_line="x",
                             flags=[{"index": 2, "note": "재판단 필요"}]))
    pf = {m["text"]: m for m in st.persistent_facts}
    assert pf["C와 친구"].get("flagged") == "재판단 필요", "활성 idx2(C)에 플래그가 안 붙음"
    assert not pf["X는 죽었다"].get("flagged"), "은퇴 사실에 엉뚱한 플래그"


# ── ③ 병합 인덱스 — 활성 idx [0,1] = A, B ──
def _merge_index():
    st = _scenario_state()
    _apply(st, Consolidation(verdicts={}, chronicle_line="x",
                             merges=[{"indices": [0, 1], "text": "A와 B의 관계가 끝났다", "type": "relationship"}]))
    pf = {m["text"]: m for m in st.persistent_facts}
    assert pf["A는 동맹이다"]["retired"] and pf["A는 동맹이다"]["reason"] == "병합됨", "A 병합 누락"
    assert pf["B는 배신했다"]["retired"] and pf["B는 배신했다"]["reason"] == "병합됨", "B 병합 누락"
    assert pf["C와 친구"]["retired"] is False, "병합이 엉뚱한 사실(C)을 건드림"
    assert any(m["text"] == "A와 B의 관계가 끝났다" and not m["retired"] for m in st.persistent_facts), "병합 결과 추가 누락"


# ── ④ 범위 밖 인덱스는 무해 (no-op) ──
def _out_of_range():
    st = _scenario_state()
    before = [dict(m) for m in st.persistent_facts]
    _apply(st, Consolidation(verdicts={}, chronicle_line="x",
                             retirements=[{"index": 99, "reason": "없는 인덱스"}]))
    assert [{k: m[k] for k in ("text", "retired")} for m in st.persistent_facts] == \
           [{k: m[k] for k in ("text", "retired")} for m in before], "범위 밖 인덱스가 무언가를 건드림"


# ── ⑤ GC — 연대기·은퇴 사실 상한 ──
def _gc():
    cons = Consolidator(None, _tmp())
    st = GameState()
    st.chronicle = [f"줄{i}" for i in range(CHRONICLE_CAP + 30)]
    st.persistent_facts = ([{"text": f"R{i}", "type": "fact", "retired": True, "reason": "오래됨"}
                            for i in range(RETIRED_CAP + 15)]
                           + [{"text": "활성", "type": "fact", "retired": False}])
    cons._gc(st, [])
    assert len(st.chronicle) == CHRONICLE_CAP, f"연대기 상한 미적용: {len(st.chronicle)}"
    assert st.chronicle[-1] == f"줄{CHRONICLE_CAP + 29}", "최신 연대기가 잘림(오래된 것부터 버려야)"
    retired = [m for m in st.persistent_facts if m.get("retired")]
    assert len(retired) == RETIRED_CAP, f"은퇴 상한 미적용: {len(retired)}"
    assert any(m["text"] == "활성" for m in st.persistent_facts), "GC가 활성 사실을 지움"
    arch = (cons.save_dir / "archive.jsonl")
    assert arch.exists() and arch.read_text(encoding="utf-8").count("_chronicle") >= 30, "연대기 아카이브 이관 누락"


# ── ⑥ 크래시 안전 — 주기 리셋은 발사가 아니라 적용 시점 ──
def _crash_safe_flag():
    cons = Consolidator(MockRouted(), _tmp())
    st = GameState()
    st.start_date = {"year": 1, "month": 1, "day": 1}
    st.clock = {"year": 1, "month": 1, "day": 6, "hour": 9, "minute": 0}   # days_elapsed=5
    for t in range(1, 9):                                  # 미응고 8턴 → 압력 발사 조건
        st.turn = t
        st.push_facts([Fact(f"사실{t}", True)])
    st.turn = 9
    assert cons.fire_if_due(st), "압력 조건인데 발사 안 됨"
    assert st.flags.get("last_consolidated_day", 0) == 0, "발사 시점에 주기가 리셋됨 — 크래시 시 영구 유실 위험"
    cons.join()
    cons.apply_if_ready(st)
    assert st.flags.get("last_consolidated_day") == 5, "적용 시점에 주기가 리셋되지 않음"


CASES = [("① 은퇴 인덱스 번역", _retire_index),
         ("② 플래그 인덱스 번역", _flag_index),
         ("③ 병합 인덱스 번역", _merge_index),
         ("④ 범위 밖 무해", _out_of_range),
         ("⑤ GC — 연대기·은퇴 상한", _gc),
         ("⑥ 크래시 안전 — 주기 리셋 시점", _crash_safe_flag)]


def test_retire_index(): _retire_index()
def test_flag_index(): _flag_index()
def test_merge_index(): _merge_index()
def test_out_of_range(): _out_of_range()
def test_gc(): _gc()
def test_crash_safe_flag(): _crash_safe_flag()


if __name__ == "__main__":
    failed = 0
    for name, fn in CASES:
        try:
            fn(); print(f"  ✅ {name}")
        except AssertionError as e:
            failed += 1; print(f"  ❌ {name}: {e}")
    print(f"\n{'전부 통과' if not failed else f'{failed}건 실패'} — 응고 정합성 {len(CASES)}각본")
    sys.exit(1 if failed else 0)
