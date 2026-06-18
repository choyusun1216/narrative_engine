"""응고자 다층 기억 (MEMORY.md §3·§4·§5) — MockLLM 각본. API 0원, 결정론.

§7 완료 기준 6종: ① 승격(작업→장기) ② 명확모순→보관식은퇴 ③ 애매모순→플래그유지
④ 중복→병합 ⑤ 은퇴 복구 ⑥ 상태값이 기억 맥락에 읽히는지.

실행: py tests/test_memory.py   (pytest로도 수집 가능)
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.state import GameState, Fact
from engine.memory import (Consolidator, CONSOLIDATE_EVERY, CONSOLIDATE_EVERY_DAYS,
                           PROTECT_RECENT)
from engine.llm import MockRouted, Consolidation


def _fire_and_apply(state: GameState, cons: Consolidator) -> list[str]:
    """응고 발사 → 스레드 합류 → 원자 적용. 반환: 적용 로그."""
    assert cons.fire_if_due(state), "응고 발사 조건 미충족"
    cons.join()
    return cons.apply_if_ready(state)


def _seed_working(state: GameState, texts: list[tuple[str, bool]]) -> None:
    """작업 기억에 facts 채우기 (응고 배치 형성). protect_recent 고려해 여유분 추가."""
    t = 0
    for text, pi in texts:
        t += 1
        state.turn = t
        state.push_facts([Fact(text, pi)])
    state.turn = t + PROTECT_RECENT + 1                    # 최근 보호분 너머로 배치 확보


def fresh(tmp: Path):
    state = GameState.from_genesis(MockRouted().genesis("왕국"))
    return state, Consolidator(MockRouted(), tmp)


# ──────────────────────────── ① 승격 — 작업 사실이 type 태그로 장기에
def _promote(tmp: Path):
    state, cons = fresh(tmp)
    _seed_working(state, [("강무혁 승격할 결정적 사건", True), ("스쳐간 잡담", False),
                          ("일회성 디테일", False), ("배경 소문", False), ("또 잡담", False),
                          ("최근1", True), ("최근2", True)])
    _fire_and_apply(state, cons)
    lt = state.long_term()
    assert any("승격" in m["text"] for m in lt), f"승격 실패: {[m['text'] for m in lt]}"
    assert all("type" in m for m in lt), "장기 사실에 type 태그 없음"


# ──────────────────────────── ② 명확 모순 → 보관식 은퇴 (삭제 아님)
def _clear_contradiction_retires(tmp: Path):
    state, cons = fresh(tmp)
    state.persistent_facts.append({"text": "강무혁은 충신이다", "type": "relationship", "retired": False})
    _seed_working(state, [("강무혁이 배신했다", True), ("잡담1", False), ("잡담2", False),
                          ("잡담3", False), ("잡담4", False), ("최근1", True), ("최근2", True)])
    _fire_and_apply(state, cons)
    old = next(m for m in state.persistent_facts if "충신" in m["text"])
    assert old["retired"] is True, "명확 모순인데 옛 기억이 은퇴 안 됨"
    assert old.get("reason"), "은퇴 사유 미기록"
    assert old not in state.long_term(), "은퇴 기억이 활성 주입에 남음"
    assert old in state.persistent_facts, "은퇴가 삭제됨 — 보관식 위반(복구 불가)"


# ──────────────────────────── ③ 애매 모순 → 플래그만, 양쪽 보존
def _ambiguous_flags(tmp: Path):
    state, cons = fresh(tmp)
    state.persistent_facts.append({"text": "강무혁은 충신이다", "type": "relationship", "retired": False})
    _seed_working(state, [("강무혁의 배신은 적 기만 연기였다", True), ("잡담1", False), ("잡담2", False),
                          ("잡담3", False), ("잡담4", False), ("최근1", True), ("최근2", True)])
    _fire_and_apply(state, cons)
    old = next(m for m in state.persistent_facts if "충신" in m["text"])
    assert old.get("flagged"), "애매 모순인데 플래그 없음"
    assert not old.get("retired"), "애매 모순인데 자동 은퇴됨 (양쪽 보존 위반)"
    assert old in state.long_term(), "플래그 기억이 주입에서 빠짐"


# ──────────────────────────── ④ 중복 → 병합
def _duplicate_merges(tmp: Path):
    state, cons = fresh(tmp)
    state.persistent_facts += [{"text": "왕국의 수도는 북성이다", "type": "fact", "retired": False},
                               {"text": "왕국의 수도는 북성이다", "type": "fact", "retired": False}]
    _seed_working(state, [("새 잡담", False), ("잡담2", False), ("잡담3", False),
                          ("잡담4", False), ("잡담5", False), ("최근1", True), ("최근2", True)])
    _fire_and_apply(state, cons)
    active = [m for m in state.long_term() if m["text"] == "왕국의 수도는 북성이다"]
    assert len(active) == 1, f"병합 후 활성이 1개(통합본)가 아님: {len(active)}"
    retired = [m for m in state.persistent_facts
               if m["text"] == "왕국의 수도는 북성이다" and m.get("retired")]
    assert len(retired) == 2, f"중복 원본 2개가 은퇴(병합) 안 됨: {len(retired)}"


# ──────────────────────────── ⑤ 은퇴 복구 — retired=False로 되돌림
def _retire_recover(tmp: Path):
    state, _ = fresh(tmp)
    state.persistent_facts.append({"text": "복구 대상", "type": "fact", "retired": True,
                                   "reason": "오판 은퇴"})
    assert all(m["text"] != "복구 대상" for m in state.long_term()), "은퇴인데 활성에 보임"
    m = next(m for m in state.persistent_facts if m["text"] == "복구 대상")
    m["retired"] = False                                   # 복구 (cli /기억 은퇴목록의 코어)
    assert any(x["text"] == "복구 대상" for x in state.long_term()), "복구 실패"


# ──────────────────────────── ⑥ 상태값(trackers)이 응고 맥락으로 읽힌다 (읽기 전용)
def _trackers_read_into_consolidation(tmp: Path):
    captured: dict = {}

    class CaptureLLM(MockRouted):
        def consolidate(self, facts, span, long_term=None, trackers=None, persona=None, roster=None):
            captured["trackers"] = trackers
            captured["long_term"] = long_term
            captured["persona"] = persona
            return super().consolidate(facts, span, long_term, trackers, persona, roster)

    state = GameState.from_genesis(MockRouted().genesis("왕국"))
    cons = Consolidator(CaptureLLM(), tmp)
    state.trackers["민심"]["value"] = 20
    state.persistent_facts.append({"text": "기존 장기", "type": "fact", "retired": False})
    _seed_working(state, [("사건", True), ("잡1", False), ("잡2", False),
                          ("잡3", False), ("잡4", False), ("최근1", True), ("최근2", True)])
    v0 = state.trackers["민심"]["value"]
    _fire_and_apply(state, cons)
    assert captured.get("trackers", {}).get("민심", {}).get("value") == 20, \
        "추적값이 응고 입력 맥락으로 안 읽힘 (§5)"
    assert any(m["text"] == "기존 장기" for m in captured.get("long_term") or []), \
        "기존 장기가 모순 대조용으로 안 전달됨"
    assert state.trackers["민심"]["value"] == v0, "응고가 추적값을 바꿈 — 읽기 전용 위반 (§5)"


# ──────────────────────────── ⑦ 응고 주기 — 시간 기반 + 컨텍스트 임계 ([1])
def _time_based_fire(tmp: Path):
    state, cons = fresh(tmp)
    # 작업 기억 1건만(임계 5 미달) + 시간 미경과 → 발사 안 함
    _seed_working(state, [("사건A", True), ("최근1", True), ("최근2", True)])
    assert not cons.fire_if_due(state), "임계 미달·시간 미경과인데 발사됨"
    # 누적일이 주기(N일)를 넘으면 임계 미달이라도 발사 (시간 기반)
    state.clock = {**state.clock, "day": state.clock["day"] + CONSOLIDATE_EVERY_DAYS}
    assert state.days_elapsed() == CONSOLIDATE_EVERY_DAYS, "days_elapsed 계산 오류"
    assert cons.fire_if_due(state), "시간 주기 경과인데 발사 안 됨"
    cons.join()
    cons.apply_if_ready(state)
    assert state.flags.get("last_consolidated_day") == CONSOLIDATE_EVERY_DAYS, "시간 주기 리셋 미기록"
    # 방금 리셋됐으니 같은 시각엔 다시 발사 안 함 (잔여 작업 기억 있어도)
    state.push_facts([Fact("사건B", True)])
    state.turn += PROTECT_RECENT + 1
    assert not cons.fire_if_due(state), "주기 리셋 직후 같은 날 또 발사됨"


# ──────────────────────────── ⑧ 응고자 페르소나 정체성 갱신 (B-2)
def _persona_identity_update(tmp: Path):
    state, cons = fresh(tmp)
    state.persona = {"name": "무명", "personality": "조용함"}
    _seed_working(state, [("개명: 리안", True), ("잡담1", False), ("잡담2", False),
                          ("잡담3", False), ("잡담4", False), ("최근1", True), ("최근2", True)])
    _fire_and_apply(state, cons)
    assert state.persona.get("name") == "리안", f"정체성급 변화가 persona에 반영 안 됨: {state.persona}"
    assert state.persona.get("personality") == "조용함", "정체성 변화가 무관 필드까지 덮어씀"


# ──────────────────────────── ⑨ 일반 사실은 persona를 건드리지 않음 (경계)
def _normal_fact_keeps_persona(tmp: Path):
    state, cons = fresh(tmp)
    state.persona = {"name": "리안"}
    _seed_working(state, [("학부에 배정됐다", True), ("잡담1", False), ("잡담2", False),
                          ("잡담3", False), ("잡담4", False), ("최근1", True), ("최근2", True)])
    _fire_and_apply(state, cons)
    assert state.persona == {"name": "리안"}, f"일반 사건이 페르소나를 바꿈(경계 위반): {state.persona}"


# ──────────────────────────── ⑩ 응고자 core 선정 — 자주 등장한 db 인물 승격 (3계층)
def _core_selection(tmp: Path):
    state, cons = fresh(tmp)
    state.register_character({"name": "단골X", "name_known": True})        # db로 등록
    assert next(c for c in state.characters if c["name"] == "단골X")["tier"] == "db"
    _seed_working(state, [("단골X와 깊은 대화를 나눴다", True), ("단골X에게 마음을 열었다", True),
                          ("잡담", False), ("잡1", False), ("잡2", False), ("최근1", True), ("최근2", True)])
    _fire_and_apply(state, cons)
    assert next(c for c in state.characters if c["name"] == "단골X")["tier"] == "core", \
        "자주 등장한 db 인물이 core로 승격 안 됨 (응고자 선정)"


# ──────────────────────────── ⑪ 응고자는 말투를 안 건드림 + 방향 보존 규율
def _consolidator_keeps_speech(tmp: Path):
    state, cons = fresh(tmp)
    state.characters.append({"name": "타비스", "tier": "core", "introduced": True,
                             "speech_level": "타비스→폴: 반말", "relation": "동급생"})
    _seed_working(state, [("타비스와 더 친해졌다", True), ("잡1", False), ("잡2", False),
                          ("잡3", False), ("잡4", False), ("최근1", True), ("최근2", True)])
    _fire_and_apply(state, cons)
    tav = next(c for c in state.characters if c["name"] == "타비스")
    assert tav["speech_level"] == "타비스→폴: 반말", "② 응고자가 말투를 덮어씀(방향 훼손)"
    # 규율 문구 — 말투는 서술자 담당·방향 보존
    from engine.llm import CONSOLIDATOR_SYSTEM as CS
    assert "말투(speech_level)는 네 담당이 아니다" in CS, "응고자 말투 비개입 규율 누락"
    assert "방향(A→B)" in CS and "혼동하지 마라" in CS, "비대칭 방향 보존 규율 누락 ([4])"


CASES = [("① 승격 — 작업→장기 type", _promote),
         ("② 명확모순 → 보관식 은퇴", _clear_contradiction_retires),
         ("③ 애매모순 → 플래그·양쪽보존", _ambiguous_flags),
         ("④ 중복 → 병합", _duplicate_merges),
         ("⑤ 은퇴 복구", _retire_recover),
         ("⑥ 상태값 읽기 전용 맥락", _trackers_read_into_consolidation),
         ("⑦ 응고 주기 — 시간 기반·임계", _time_based_fire),
         ("⑧ 응고자 페르소나 정체성 갱신", _persona_identity_update),
         ("⑨ 일반 사실은 페르소나 불변(경계)", _normal_fact_keeps_persona),
         ("⑩ 응고자 core 선정 (3계층)", _core_selection),
         ("⑪ 응고자 말투 비개입·방향보존", _consolidator_keeps_speech)]


def _run(fn):
    with tempfile.TemporaryDirectory() as td:
        fn(Path(td))


def test_promote(): _run(_promote)
def test_clear_contradiction_retires(): _run(_clear_contradiction_retires)
def test_ambiguous_flags(): _run(_ambiguous_flags)
def test_duplicate_merges(): _run(_duplicate_merges)
def test_retire_recover(): _run(_retire_recover)
def test_trackers_read_into_consolidation(): _run(_trackers_read_into_consolidation)
def test_time_based_fire(): _run(_time_based_fire)
def test_persona_identity_update(): _run(_persona_identity_update)
def test_normal_fact_keeps_persona(): _run(_normal_fact_keeps_persona)
def test_core_selection(): _run(_core_selection)
def test_consolidator_keeps_speech(): _run(_consolidator_keeps_speech)


if __name__ == "__main__":
    failed = 0
    for name, fn in CASES:
        try:
            _run(fn)
            print(f"  ✅ {name}")
        except AssertionError as e:
            failed += 1
            print(f"  ❌ {name}: {e}")
    print(f"\n{'전부 통과' if not failed else f'{failed}건 실패'} — 다층 기억 {len(CASES)}각본")
    sys.exit(1 if failed else 0)
