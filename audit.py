"""audit.py — GENESIS 엔진 전수 점검 러너. 실패 항목만 리포트. API 0원, 결정론.

모든 수정 후 `py audit.py`로 재실행하는 것이 기본 절차 (자동 회귀 스위트).
자동 항목 = 기계 판정 / 👁 = 사람 눈 (실 API 플레이 시 육안).

실행: py audit.py        (실패 있으면 exit 1)
"""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from engine.state import GameState
from engine.turn import run_turn
from engine.memory import Consolidator
from engine.llm import MockRouted, AnthropicRouted


def _delegate(fnname):
    import test_genesis_engine as t
    with contextlib.redirect_stdout(io.StringIO()):
        getattr(t, fnname)()


# ── G1 창세→로드 / G2 빈 그릇 / G3 서술 통합 / G4 클램프·트리거 / G5 주기 ──
def g1(): _delegate("_genesis_to_load")
def g2(): _delegate("_empty_world")
def g3(): _delegate("_narrate_integrated")
def g4(): _delegate("_clamp_and_trigger")
def g5(): _delegate("_periodic_events")
def g6(): _delegate("_initiative_and_introduce")
def g7(): _delegate("_minute_clock")
def g8(): _delegate("_save_load")


def a1():
    """메인 판정자 폐기 (§4) — judge·repercussions 잔존 없음, 서술자 통합."""
    _delegate("_no_main_judge")


def a2():
    """trackers 단일 형식 — 게이지/자원/sectors/econ 분리 흔적 없음 (칼질 완료)."""
    st = GameState.from_genesis(MockRouted().genesis("x"))
    for legacy in ("gauges", "resources", "sectors", "econ", "constitution"):
        assert not hasattr(st, legacy), f"레거시 필드 {legacy} 잔존 — trackers 통일 미완"
    assert hasattr(st, "trackers"), "trackers 필드 없음"


def a3():
    """1953 엔진 콘텐츠 잔재 없음 — 세계는 창세 JSON이 전부 (장르 무지).
    "통닭·민심"은 §2 프롬프트 예시·mock 각본이라 허용(장르 무지를 가르치는 예시);
    "백시현·정부미·1953"은 1953 전용 콘텐츠라 새 엔진에 남으면 칼질 미완 잔재."""
    banned = ["1953", "백시현", "정부미", "특무부", "강무혁", "도진광"]
    hits = []
    for f in (ROOT / "engine").glob("*.py"):
        txt = f.read_text(encoding="utf-8")
        for b in banned:
            if b in txt:
                hits.append(f"{f.name}: '{b}'")
    assert not hits, f"엔진에 1953 콘텐츠 잔재: {hits}"


def a4():
    """창세 출력이 5필드 + 인물 desire 의무 + 긴장 항목 폐기 ([1]) + events 달력 ([B])."""
    g = MockRouted().genesis("아무거나")
    for k in ("world", "trackers", "characters", "events", "opening"):
        assert k in g, f"필드 {k} 누락"
    assert "opening_tensions" not in g, "긴장 항목이 아직 생성됨 ([1])"
    assert all(c.get("desire") for c in g["characters"]), "인물 desire 의무 위반"
    assert all("calendar" in e and "interval" not in e for e in g["events"]), \
        "events가 달력 스키마가 아님 ([B])"


def a7():
    """단계 창세 ([2]·[C]) — genesis_stage가 그 단계 산출물만 생성 (절단 차단), 5단계."""
    from engine.llm import STAGES
    m = MockRouted()
    assert hasattr(m, "genesis_stage") and len(STAGES) == 6, "단계 창세 미구현 (6단계 아님)"
    bg = m.genesis_stage("background", "x", {})
    assert "world" in bg and "trackers" not in bg, "단계 산출물 격리 실패"


def a8():
    """게임 달력 ([B]) — 날짜 계산 + calendar 표현 매칭 + 턴 발동."""
    _delegate("_calendar_logic")
    _delegate("_periodic_events")


def a9():
    """시작 장면 ([C]) — 5단계 opening, 유저 날짜 서술 vs 모델 의뢰."""
    _delegate("_opening_stage")


def a10():
    """서술자 — 플레이어 행동 직접 응답 + 1인칭 + 장면 점프 금지 (실플레이 결함 1순위)."""
    _delegate("_narrator_responds")


def a11():
    """창세자 — lore(사실)/tone(문체) 분리, viewpoint 1인칭 (캐치마인드 결함 2순위)."""
    _delegate("_lore_tone_split")


def a12():
    """창세자 — '제안해줘' 다양성, 단일 예시 앵커 고착 없음 (3순위)."""
    _delegate("_propose_diversity")


def a13():
    """조율자 시간 산출 — 분 단위(대화=수 분/수면=다음 날 아침), instant 분류 폐기."""
    _delegate("_time_progression")
    from engine.state import GameState
    st = GameState.from_genesis(MockRouted().genesis("x"))
    for legacy in ("time_total", "sub_time", "instant_action_cost"):
        assert not hasattr(st, legacy), f"폐기된 시간 장치 {legacy} 잔존"
    assert set(st.clock) >= {"year", "month", "day", "hour", "minute"}, "시계 구조 누락"


def a14():
    """빈손 확정 등급 — 강제(배경)/권장(추적값)/재량(인물·이벤트) 정책 ([차등])."""
    _delegate("_empty_tier_policy")


def a15():
    """추적값 라벨 — 등급 표시 변환, 계산은 숫자(증감·클램프·스냅샷 라벨) ([labels])."""
    _delegate("_tracker_labels")


def a16():
    """플레이 인물 등록 + 장면 유지 + 스냅샷 맥락 — 치매 방어 핵심 ([1])."""
    _delegate("_character_registration")
    _delegate("_scene_continuity")
    _delegate("_snapshot_context")
    _delegate("_character_gender")
    _delegate("_prompt_builders_format")              # 실 API 프롬프트 f-string 회귀 가드
    _delegate("_name_known")                          # [3] 화자 인지 분리·통성명·정정
    _delegate("_narrator_discipline_prompt")          # [1] 절제·분량 상한·사칭 금지 규율


def a17():
    """추적값 active(서사 조건부) + 페르소나 + 인물 관계·말투 갱신."""
    _delegate("_tracker_active")
    _delegate("_tracker_active_event")
    _delegate("_persona")
    _delegate("_character_speech")


def a18():
    """연출 = 세계 압력 관리자 — 압력 예산(쉼/정체 방지) + pressure→events 전달 + NPC 반응 안 만듦 규율."""
    _delegate("_director_cue")
    _delegate("_director_wired")
    _delegate("_director_prompt")


def a19():
    """자동 새 인물 추가 토글 — ON 누적 / OFF 고정 명단, 기본 ON."""
    _delegate("_auto_characters_toggle")


def a20():
    """인물 3계층 — core/db, 스냅샷 부담 한정, 유저 db 호출, 재잠듦 + 응고자 core 선정 (이벤트 자동 summon은 폐기)."""
    _delegate("_character_tiers")
    _delegate("_event_db_summon")
    _mem("_core_selection")


def a21():
    """턴 단계별 소요 계측 — timing dict + format_timing(모델/로컬 분리) + TTFT/생성 분리."""
    _delegate("_turn_timing")
    _delegate("_ttft_logging")


def a22():
    """캐시 최적화 — 고정/가변 입력 분리 + 캐시 분기점 + 연출→조율→서술 파이프라인."""
    _delegate("_cache_structure")
    _delegate("_parallel_path")


def a23():
    """모델별 경량 스냅샷 + 응고 연동(버려진 연출 후보는 기억 안 남음 — 실제 일어난 것만)."""
    _delegate("_per_model_snapshots")
    _delegate("_memory_from_confirmed")


def a24():
    """통합 서술(산문 스트리밍 + 상태 단일 호출 산출) — 추출자 Haiku 2콜 폐기, '서술'로만 기록."""
    _delegate("_director_prompt")          # 연출=세계 압력 관리자 / 통합 서술=산문+상태(시간·추적값·장면)
    _delegate("_narrator_streaming")       # on_text 산문 흐름 + 통합 narration 도구
    _delegate("_two_stage_extraction")     # 통합 서술 단일 호출(산문+상태 합산)
    import engine.llm as L
    assert not hasattr(MockRouted(), "coordinate") and not hasattr(AnthropicRouted, "coordinate"), \
        "조율자(coordinate)가 폐기되지 않음"
    assert not hasattr(L, "_coordinator_system"), "조율자 시스템 프롬프트 잔존"


def a5():
    """genesis_revise — 자연어 수정 호출 존재 (§3)."""
    assert hasattr(MockRouted(), "genesis_revise") and hasattr(AnthropicRouted, "genesis_revise"), \
        "genesis_revise 누락 (§3)"


def a6():
    """비용 로그 — 매 호출 사용량 기록 (실물 _log)."""
    src = (ROOT / "cli.py").read_text(encoding="utf-8")
    assert "drain_usage" in src and "usage.jsonl" in src, "비용 로그 경로 누락"


def _mem(fnname):
    import test_memory as t
    with contextlib.redirect_stdout(io.StringIO()):
        with tempfile.TemporaryDirectory() as td:
            getattr(t, fnname)(Path(td))


def m1(): _mem("_promote")                                # 승격 — 작업→장기 type
def m2(): _mem("_clear_contradiction_retires")            # 명확모순 → 보관식 은퇴
def m3(): _mem("_ambiguous_flags")                        # 애매모순 → 플래그·양쪽보존
def m4(): _mem("_duplicate_merges")                       # 중복 → 병합
def m5(): _mem("_retire_recover")                         # 은퇴 복구
def m6(): _mem("_trackers_read_into_consolidation")       # 상태값 읽기 전용 맥락
def m8(): _mem("_time_based_fire")                         # 응고 주기 — 시간 기반 + 임계 ([1])
def m9(): _mem("_persona_identity_update")                # 응고자 페르소나 정체성 갱신 (B-2)
def m10(): _mem("_normal_fact_keeps_persona")             # 일반 사실은 페르소나 불변 (경계)
def m11(): _mem("_consolidator_keeps_speech")             # 응고자 말투 비개입·방향 보존


def m7():
    """장기 사실 구조 — type·retired 필드, 은퇴는 보관(삭제 아님)."""
    from engine.state import GameState
    from engine.llm import MockRouted
    st = GameState.from_genesis(MockRouted().genesis("x"))
    st.persistent_facts.append({"text": "보관 시험", "type": "fact", "retired": True})
    assert st.persistent_facts and st.long_term() == [], "은퇴가 활성에 보임 or 저장 손실"


ITEMS = [
    ("G1", "창세 §1 생성 + 엔진 로드", g1),
    ("G2", "빈 그릇 원칙 (추적값·인물 0도 유효)", g2),
    ("G3", "서술자 통합 — 산문 + 상태변화 파싱", g3),
    ("G4", "tracker 클램프 + 추적값 조건 트리거", g4),
    ("G5", "events 주기 — 경계 통과 시에만", g5),
    ("G6", "세계측 발의 → 다음 턴 주입 + 인물 등장", g6),
    ("G7", "분 단위 시계 진행 (분→시→일 올림)", g7),
    ("G8", "저장-로드 라운드트립", g8),
    ("A1", "메인 판정자 폐기 (서술자 통합)", a1),
    ("A2", "trackers 단일 형식 (레거시 분리 제거)", a2),
    ("A3", "엔진에 콘텐츠 고유명사 없음", a3),
    ("A4", "창세 §1 스키마 + desire 의무", a4),
    ("A5", "genesis_revise (자연어 수정)", a5),
    ("A6", "비용 로그", a6),
    ("A7", "단계 창세 — 산출물 격리·5단계 ([2])", a7),
    ("A8", "게임 달력 — 날짜·발동 ([B])", a8),
    ("A9", "시작 장면 — opening 5단계 ([C])", a9),
    ("A10", "서술자 — 행동 응답·1인칭·점프금지", a10),
    ("A11", "창세 — lore/tone 분리·1인칭", a11),
    ("A12", "창세 — '제안해줘' 다양성", a12),
    ("A13", "조율자 분 단위 시간 산출 (instant 폐기)", a13),
    ("A14", "빈손 확정 등급 — 강제/권장/재량 ([차등])", a14),
    ("A15", "추적값 라벨 — 등급 표시·숫자 계산 ([labels])", a15),
    ("A16", "플레이 인물 등록·장면 유지·스냅샷 맥락 ([1] 치매 방어)", a16),
    ("A17", "추적값 active · 페르소나 · 인물 관계·말투 갱신", a17),
    ("A18", "연출 보조 — NPC 능동/완급·서술자 전달·규율", a18),
    ("A19", "자동 새 인물 추가 토글 — ON 누적/OFF 고정", a19),
    ("A20", "인물 3계층 — core/db·부담한정·db호출·재잠듦·core선정", a20),
    ("A21", "턴 단계별 소요 계측 (timing) + TTFT/생성 분리", a21),
    ("A22", "캐시 최적화 — 고정/가변 분리·분기점·파이프라인", a22),
    ("A23", "모델별 경량 스냅샷 + 응고 연동(확정만 기억)", a23),
    ("A24", "조율자 흡수(연출→통합) + 통합자 산문 스트리밍", a24),
    ("M1", "기억 승격 — 작업→장기 type", m1),
    ("M2", "명확 모순 → 보관식 은퇴", m2),
    ("M3", "애매 모순 → 플래그·양쪽 보존", m3),
    ("M4", "중복 → 병합", m4),
    ("M5", "은퇴 복구", m5),
    ("M6", "상태값 읽기 전용 응고 맥락 (§5)", m6),
    ("M7", "장기 사실 type·retired 보관 구조", m7),
    ("M8", "응고 주기 — 시간 기반 + 컨텍스트 임계 ([1])", m8),
    ("M9", "응고자 페르소나 정체성 갱신 (B-2)", m9),
    ("M10", "일반 사실은 페르소나 불변 (경계)", m10),
    ("M11", "응고자 말투 비개입·비대칭 방향 보존", m11),
]

MANUAL = [
    ("B-품질", "창세가 빈약한 입력을 일관·재미있는 세계로 펼치는가 (실 API: '통닭' 1회)"),
    ("B-서술", "산문이 1인칭이고, 플레이어 행동(대화·질문)에 상대가 그 자리에서 응답하며, "
              "장면을 범위 밖으로 점프하지 않고, lore(사실)를 추측 없이 tone 문체로 쓰는가 (실 API 육안)"),
    ("B-발의", "인물이 제 desire를 들고 다가오는 발의가 실제로 뜨는가 (실 API 5턴 육안)"),
    ("B-기억", "응고자가 실제 모순(배신 vs 충신)을 정확히 은퇴/플래그 구분하는가 (실 API 육안)"),
]


def main() -> int:
    fails, passed = [], 0
    for code, desc, fn in ITEMS:
        try:
            fn()
            passed += 1
        except Exception as e:
            msg = (str(e).splitlines() or [type(e).__name__])[0] or type(e).__name__
            fails.append((code, desc, msg))
    print(f"AUDIT (GENESIS 엔진) — 자동 {passed + len(fails)}항목 중 {passed} 통과, {len(fails)} 실패\n")
    if fails:
        print("── ❌ 실패 항목 ──")
        for code, desc, msg in fails:
            print(f"  ❌ {code}  {desc}\n        └ {msg}")
        print()
    else:
        print("✅ 자동 항목 전부 통과\n")
    print("── 👁 사람 눈 체크리스트 (실 API 플레이 시) ──")
    for code, desc in MANUAL:
        print(f"  [ ] {code}  {desc}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
