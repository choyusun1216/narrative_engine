"""인양자 파이프라인(P2-4) + compress/demote 원문 아카이브(P2-2) — MockLLM 각본, API 0원.

검증: ① 히트 시 인양자 호출 + 서술자 입력 주입 / ② 무관(이름 없음·아카이브 빈) 시 호출 0 /
③ 연출자와 **병렬** 실행(배리어 증명) 후 서술자 시작 / ④ compress·demote 원문이 아카이브에 보존돼 인양 검색됨.
"""
from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.state import GameState, archive_search, archive_append
from engine.llm import MockRouted, Narration, Consolidation
from engine.memory import Consolidator, PendingConsolidation, PERSISTENT_CAP
from engine.turn import run_turn


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="ne_salv_"))


def _state_with_reina() -> GameState:
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
         "characters": [{"name": "레이나", "role": "동료", "desire": "진실"}],
         "events": [], "persona": {}, "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    return GameState.from_genesis(g)


class _SpyLLM(MockRouted):
    """narrate가 받은 salvaged를 기록하고, salvage_query 호출 횟수를 센다."""
    def __init__(self):
        super().__init__()
        self.captured = {}
        self.sal_calls = 0

    def direct(self, s, a, candidates=None, world_ref="", pressure_history=None):
        return {"pressure": [], "arc_note": ""}

    def salvage_query(self, hits, action, scene=None):
        self.sal_calls += 1
        return super().salvage_query(hits, action, scene)

    def narrate(self, snapshot, action, events, npc_actions=None, world_ref="", on_text=None, salvaged=""):
        self.captured["salvaged"] = salvaged
        return Narration(narrative="응답", minutes=3, scene={})


# ── ① 히트 — 아카이브에 과거가 있고 행동이 이름을 부르면 인양 + 주입 ──
def _hit_injects():
    tmp = _tmp()
    archive_append(tmp, [{"text": "레이나가 옛 비밀을 숨겼다", "origin": "compress"}])
    st = _state_with_reina()
    llm = _SpyLLM()
    run_turn(st, llm, Consolidator(MockRouted(), tmp), "레이나에게 묻는다", 3)
    assert llm.sal_calls == 1, f"① 히트인데 인양자 미호출: {llm.sal_calls}"
    assert "레이나가 옛 비밀을 숨겼다" in llm.captured.get("salvaged", ""), \
        f"② 인양 결과가 서술자 입력에 주입 안 됨: {llm.captured}"


# ── ② 무관 — 이름 없는 행동 / 빈 아카이브면 인양자 호출 0 ──
def _no_hit_no_call():
    tmp = _tmp()
    archive_append(tmp, [{"text": "레이나가 옛 비밀을 숨겼다", "origin": "compress"}])
    st = _state_with_reina()
    # (a) 이름 없는 행동 → names_in 빈 → 호출 0
    a = _SpyLLM()
    run_turn(st, a, Consolidator(MockRouted(), tmp), "혼자 조용히 걷는다", 3)
    assert a.sal_calls == 0 and a.captured.get("salvaged", "") == "", "이름 없는 행동에 인양 호출됨"
    # (b) 이름 있으나 아카이브 빈 → 히트 0 → 호출 0
    empty = _tmp()
    b = _SpyLLM()
    run_turn(st, b, Consolidator(MockRouted(), empty), "레이나에게 묻는다", 3)
    assert b.sal_calls == 0 and b.captured.get("salvaged", "") == "", "빈 아카이브인데 인양 호출됨(비용 누수)"


# ── ③ 병렬 — 연출자와 인양자가 동시에 도는지 배리어로 증명, 둘 다 끝난 뒤 서술자 ──
def _parallel_with_director():
    tmp = _tmp()
    archive_append(tmp, [{"text": "레이나의 과거", "origin": "drop"}])
    st = _state_with_reina()
    barrier = threading.Barrier(2, timeout=3)               # 둘이 모두 도착해야 통과(순차면 타임아웃→BrokenBarrier)

    class _ParaLLM(MockRouted):
        def __init__(self): super().__init__(); self.ok = {}
        def direct(self, s, a, candidates=None, world_ref="", pressure_history=None):
            barrier.wait(); self.ok["direct"] = True
            return {"pressure": [], "arc_note": ""}
        def salvage_query(self, hits, action, scene=None):
            barrier.wait(); self.ok["salvage"] = True
            return "인양된 과거 요약"
        def narrate(self, snapshot, action, events, npc_actions=None, world_ref="", on_text=None, salvaged=""):
            self.ok["narrate_salvaged"] = salvaged          # 서술자는 둘 다 끝난 뒤 시작
            return Narration(narrative="x", minutes=3, scene={})

    llm = _ParaLLM()
    run_turn(st, llm, Consolidator(MockRouted(), tmp), "레이나에게 묻는다", 3)
    assert llm.ok.get("direct") and llm.ok.get("salvage"), "연출자·인양자가 병렬로 안 돎(배리어 미통과)"
    assert llm.ok.get("narrate_salvaged") == "인양된 과거 요약", "서술자가 인양 결과를 못 받음(순서 어긋남)"


# ── ④ compress·demote 원문이 아카이브에 보존되어 인양 검색됨 (P2-2) ──
def _compress_demote_archived():
    # compress
    tmp = _tmp()
    cons = Consolidator(None, tmp)
    st = GameState()
    cons._pending = PendingConsolidation(
        turns=[1], result=Consolidation(verdicts={"a": "compress", "b": "drop"}, chronicle_line="x"),
        facts_by_id={"a": ("압축될 사실 하나", True), "b": ("버려질 디테일", False)},
        active_refs=[], fired_day=0)
    cons.apply_if_ready(st)
    cf = archive_search(tmp, "압축될 사실")
    assert cf and cf[0].get("origin") == "compress", f"compress 원문 아카이브 누락: {cf}"
    assert archive_search(tmp, "버려질 디테일"), "drop 원문 아카이브 누락"
    # demote — 만석에서 _promote 시 가장 빛바랜 줄이 강등되며 원문 보존
    tmp2 = _tmp()
    cons2 = Consolidator(MockRouted(), tmp2)               # MockRouted.demote → 0 (활성[0] 강등)
    st2 = GameState()
    st2.persistent_facts = [{"text": f"활성사실{i}", "type": "fact", "retired": False}
                            for i in range(PERSISTENT_CAP)]
    cons2._promote(st2, {"text": "새 영구 사실", "type": "fact"}, [])
    df = archive_search(tmp2, "활성사실0")
    assert df and df[0].get("origin") == "demote", f"demote 원문 아카이브 누락: {df}"


CASES = [("① 히트 — 인양 + 주입", _hit_injects),
         ("② 무관 — 호출 0(비용 누수 없음)", _no_hit_no_call),
         ("③ 연출과 병렬 실행 후 서술", _parallel_with_director),
         ("④ compress·demote 원문 아카이브", _compress_demote_archived)]


def test_hit_injects(): _hit_injects()
def test_no_hit_no_call(): _no_hit_no_call()
def test_parallel_with_director(): _parallel_with_director()
def test_compress_demote_archived(): _compress_demote_archived()


if __name__ == "__main__":
    failed = 0
    for name, fn in CASES:
        try:
            fn(); print(f"  ✅ {name}")
        except AssertionError as e:
            failed += 1; print(f"  ❌ {name}: {e}")
    print(f"\n{'전부 통과' if not failed else f'{failed}건 실패'} — 인양 파이프라인 {len(CASES)}각본")
    sys.exit(1 if failed else 0)
