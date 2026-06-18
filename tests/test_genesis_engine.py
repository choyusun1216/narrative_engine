"""GENESIS 엔진 통합 테스트 (GENESIS.md §5) — MockLLM, API 0원, 결정론.

완료 기준: "통닭" → genesis가 §1 형식 생성 → 엔진이 로드 → 턴 진행 + 상태변화 파싱.
검증: 빈 그릇 원칙 / tracker 클램프·끝 트리거 / events 주기 / 세계측 발의·인물 등장 /
서술자 통합 출력 / 0시간 누산 / 저장-로드 / 응고 / 메인 판정자 부재.

실행: py tests/test_genesis_engine.py   (pytest로도 수집 가능)
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.state import GameState, Fact
from engine.turn import run_turn
from engine.memory import Consolidator
from engine.llm import MockRouted, Narration, AnthropicRouted


def fresh(tmp: Path, seed: str = "통닭"):
    mock = MockRouted()
    g = mock.genesis(seed)
    state = GameState.from_genesis(g)
    cons = Consolidator(MockRouted(), tmp)
    return mock, state, cons, g


class _FakeStream:
    """messages.stream(...) 흉내 — 컨텍스트매니저 + 이터러블 + get_final_message (TTFT 스트리밍 경로용)."""
    def __init__(self, resp):
        self._resp = resp

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        yield type("Ev", (), {"type": "content_block_delta"})()   # 첫 내용 이벤트 — TTFT 측정용

    def get_final_message(self):
        return self._resp


# ──────────────────────────── ① 창세 §1 형식 생성 + 로드
def _genesis_to_load():
    mock = MockRouted()
    g = mock.genesis("통닭")
    for key in ("world", "trackers", "characters", "events", "opening"):
        assert key in g, f"창세 출력에 {key} 누락 (스키마)"
    assert "opening_tensions" not in g, "opening_tensions가 아직 생성됨 ([1] 위반)"
    assert g["world"].get("tone") and g["world"].get("viewpoint"), "tone/viewpoint 누락"
    assert all(c.get("desire") for c in g["characters"]), "인물 desire 누락"
    assert all("calendar" in e for e in g["events"]), "events가 달력 스키마가 아님 ([B])"
    assert g["opening"].get("date") and g["opening"].get("scene"), "시작 장면 누락 ([C])"
    state = GameState.from_genesis(g)
    assert "통닭" in state.world["lore"], "유저 입력이 lore에 사실로 보존 안 됨 (캐치마인드)"
    assert state.world.get("viewpoint", "").startswith("나는"), "viewpoint 1인칭 아님"
    assert state.trackers and "민심" in state.trackers, "trackers 로드 실패"
    assert all(not c["introduced"] for c in state.characters), "인물이 처음부터 등장 상태"
    assert state.start_date.get("year") and state.opening, "시작 날짜·장면이 상태로 안 실림 ([C])"
    assert not hasattr(state, "opening_tensions"), "GameState에 opening_tensions 잔존"


# ──────────────────────────── ② 빈 그릇 원칙 — 추적값·인물 0도 유효
def _empty_world():
    g = {"world": {"tone": "고요한 다실", "viewpoint": "차를 내리는 이"},
         "trackers": [], "characters": [], "events": []}
    state = GameState.from_genesis(g)
    with tempfile.TemporaryDirectory() as td:
        cons = Consolidator(MockRouted(), Path(td))
        r = run_turn(state, MockRouted(), cons, "차를 한 잔 우린다", 1)
    assert r.narrative, "빈 세계인데 서술이 안 나옴"
    assert state.clock["minute"] == 1 and not state.trackers, "빈 그릇이 깨짐"


# ──────────────────────────── ③ 서술자 통합 — 산문 + tracker 변화 파싱·적용
def _narrate_integrated():
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        v0 = state.trackers["민심"]["value"]
        r1 = run_turn(state, mock, cons, "포고를 내린다", 1)     # n=1, 변동 없음
        assert r1.narrative.startswith("[MOCK"), "서술자 산문 미출력"
        r2 = run_turn(state, mock, cons, "곳간을 푼다", 1)       # n=2, 민심 -45
        assert state.trackers["민심"]["value"] == v0 - 45, f"tracker 변화 미적용: {state.trackers['민심']}"
        assert any("민심" in a for a in r2.audit), "변화 감사 로그 누락"


# ──────────────────────────── ④ tracker 클램프 + 추적값 조건 트리거 이벤트 (on_min/on_max 폐기)
def _clamp_and_trigger():
    from engine.turn import _check_conditions
    g = {"world": {"tone": "t", "viewpoint": "v"},
         "trackers": [{"name": "민심", "value": 5, "min": 0, "max": 100}],
         "characters": [],
         "events": [{"condition": {"tracker": "민심", "op": "<=", "value": 0},
                     "content": "봉기가 일어나 권좌가 무너진다"}],
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    state = GameState.from_genesis(g)
    assert state.apply_tracker_delta("민심", -20) is None, "끝점 효과는 더는 apply가 반환하지 않는다"
    assert state.trackers["민심"]["value"] == 0, "min 클램프 실패"
    log = []
    _check_conditions(state, log)                            # 0 ≤ 0 — false→true 엣지에서 1회 발동
    assert any("봉기" in e for e in log), "추적값 조건 트리거 미발동"
    log2 = []
    _check_conditions(state, log2)                           # 조건 유지 — 엣지라 재발동 안 함
    assert not log2, "엣지 트리거가 매 턴 재발동함"
    assert state.apply_tracker_delta("없는값", 10) is None, "미등록 추적값이 처리됨"
    # max=None(무한 자원)은 상한 클램프 없음
    g["trackers"][0]["max"] = None
    s2 = GameState.from_genesis(g)
    s2.apply_tracker_delta("민심", 999)
    assert s2.trackers["민심"]["value"] == 1004, "max=None인데 상한이 걸림"


# ──────────────────────────── ⑤ events 달력 — calendar 조건 충족일에만 ([3], 분 단위 진행)
def _periodic_events():
    g = {"world": {"tone": "t", "viewpoint": "v"}, "trackers": [], "characters": [],
         "events": [{"calendar": "매 7일", "content": "보급선이 들어온다"}],
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    state = GameState.from_genesis(g)
    with tempfile.TemporaryDirectory() as td:
        cons = Consolidator(MockRouted(), Path(td))
        r = run_turn(state, MockRouted(), cons, "기다린다", 5 * 1440)   # +5일, 7 미도달
        assert not any("보급선" in e for e in r.events), "달력 전인데 발동"
        r = run_turn(state, MockRouted(), cons, "더 기다린다", 3 * 1440)  # +3일, 7일 통과
        assert any("보급선" in e for e in r.events), "달력 조건 통과인데 미발동"
        # ⑤c 겹침 묶기 — 큰 시간 도약에 같은 이벤트가 여러 번 발동하면 한 줄로(횟수 표기)
        s2 = GameState.from_genesis(g)
        r = run_turn(s2, MockRouted(), cons, "오래 기다린다", 21 * 1440)  # +21일 → 매 7일 3회(7·14·21)
        sup = [e for e in r.events if "보급선" in e]
        assert len(sup) == 1 and "3회" in sup[0], f"같은 이벤트 다회 발동이 한 줄로 안 묶임: {sup}"
        # ⑤d 폭주 캡 — 서로 다른 정기 사건이 max_events(6)를 넘으면 캡 + 요약(서술자 입력 폭주 방지)
        many = {"world": {"tone": "t", "viewpoint": "v"}, "trackers": [], "characters": [],
                "events": [{"calendar": f"매년 1월 {i}일", "content": f"사건{i}"} for i in range(2, 11)],
                "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
        s3 = GameState.from_genesis(many)
        r = run_turn(s3, MockRouted(), cons, "한 해를 보낸다", 20 * 1440)  # 1월 2~10일 다 통과 → 9건 발동
        cal_lines = [e for e in r.events if e.startswith("[달력]")]
        assert len(cal_lines) == 7, f"폭주 캡 실패(캡 6 + 요약 1 = 7 기대): {len(cal_lines)}"
        assert any("그 밖에 정기 사건" in e for e in cal_lines), "캡 초과 요약 줄 누락"


# ──────────────────────────── ⑤b 게임 시계 — 분→시→일→월→년 올림 + 달력 매칭 ([1]·[3])
def _calendar_logic():
    from engine.state import clock_add, calendar_fires
    c = {"year": 1, "month": 1, "day": 1, "hour": 9, "minute": 0}
    assert clock_add(c, 90) == {"year": 1, "month": 1, "day": 1, "hour": 10, "minute": 30}, "분→시 올림"
    assert clock_add({"year": 1, "month": 1, "day": 1, "hour": 23, "minute": 0}, 120) == \
        {"year": 1, "month": 1, "day": 2, "hour": 1, "minute": 0}, "시→일 올림"
    assert clock_add({"year": 1, "month": 1, "day": 30, "hour": 23, "minute": 0}, 120) == \
        {"year": 1, "month": 2, "day": 1, "hour": 1, "minute": 0}, "일→월 올림"
    assert clock_add({"year": 1, "month": 12, "day": 30, "hour": 23, "minute": 0}, 120) == \
        {"year": 2, "month": 1, "day": 1, "hour": 1, "minute": 0}, "월→년 올림"
    # calendar_fires(expr, year, month, day, day_index) — 날짜 단위 판정 ([3])
    assert calendar_fires("매 7일", 1, 1, 8, 7) and not calendar_fires("매 7일", 1, 1, 7, 6), "매 N일"
    assert calendar_fires("매월 1일", 1, 2, 1, 30), "매월 1일 매칭 실패"
    assert calendar_fires("매 보름", 1, 1, 15, 14), "보름(15일) 매칭 실패"
    assert calendar_fires("매년 봄", 1, 3, 1, 60), "매년 봄(3월1일) 매칭 실패"
    assert not calendar_fires("매월 1일", 1, 1, 1, 0), "시작일에 발동하면 안 됨"


# ──────────────────────────── ⑥ 세계측 발의 → 다음 턴 주입 + 미등장 인물 등장
def _initiative_and_introduce():
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        r1 = run_turn(state, mock, cons, "정무를 본다", 1)
        assert "pending_initiatives" in state.flags, "세계측 발의가 다음 턴용으로 저장 안 됨"
        actor = state.flags["pending_initiatives"][0]
        r2 = run_turn(state, mock, cons, "다음 일을 본다", 1)     # 직전 발의 주입
        assert any("[세계]" in e for e in r2.events), "발의가 다음 턴 입력에 미주입"
        assert any(c["introduced"] for c in state.characters), "발의 주체가 무대에 안 오름"


# ──────────────────────────── ⑦ 분 단위 시계 진행 — 누적 계수·sub_time 없음 ([1]·[2])
def _minute_clock():
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        assert not hasattr(state, "time_total") and not hasattr(state, "sub_time"), \
            "폐기된 time_total/sub_time 잔존"
        d0, h0 = state.clock["day"], state.clock["hour"]
        run_turn(state, mock, cons, "한마디 한다", 3)          # +3분 — 같은 날, 시각만
        assert state.clock["day"] == d0 and state.clock["minute"] == 3, f"분 진행 오류: {state.clock}"
        run_turn(state, mock, cons, "또 한마디", 3)            # +3분 더 (누적 계수 없음)
        assert state.clock["minute"] == 6, f"분이 그대로 더해지지 않음: {state.clock}"
        run_turn(state, mock, cons, "기다린다", 1440)          # +하루 → 다음 날 같은 시각
        assert state.clock["day"] == d0 + 1 and state.clock["hour"] == h0, "1440분 → 하루 올림 실패"


# ──────────────────────────── ⑧ 저장-로드 라운드트립
def _save_load():
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        run_turn(state, mock, cons, "포고", 2)
        state.save(Path(td))
        lo = GameState.load(Path(td))
        assert lo.trackers == state.trackers and lo.world == state.world, "라운드트립 손실"
        assert lo.clock == state.clock and lo.characters == state.characters, "시계 라운드트립 손실"


# ──────────────────────────── ⑨ 메인 판정자 부재 — 인터페이스에 judge 없음
def _no_main_judge():
    assert not hasattr(MockRouted(), "judge"), "메인 판정자(judge)가 잔존 — §4 폐기 위반"
    assert not hasattr(MockRouted(), "repercussions"), "여파 판정자 잔존"
    assert hasattr(MockRouted(), "narrate") and hasattr(MockRouted(), "genesis"), \
        "서술자·창세자 누락"
    assert not hasattr(AnthropicRouted, "judge"), "실물에 메인 판정자 잔존"


# ──────────────────────────── ⑩ 단계 창세 ([2]) — 산출물 격리·연속·긴장 존중
def _staged_genesis():
    mock = MockRouted()
    bg = mock.genesis_stage("background", "통닭", {})       # ① 각 단계는 그 단계 산출물만
    assert "world" in bg and "trackers" not in bg and "characters" not in bg, \
        "배경 단계가 다른 필드를 생성"
    tr = mock.genesis_stage("trackers", "통닭", bg)
    assert "trackers" in tr and "world" not in tr, "추적값 단계가 다른 필드를 생성"
    ch = mock.genesis_stage("characters", "통닭", {**bg, **tr})
    assert "characters" in ch and all(c.get("desire") for c in ch["characters"]), "인물 desire 누락"
    full = mock.genesis("통닭")                              # ③ "바로 시작" = 5단계 연속
    assert all(k in full for k in ("world", "trackers", "characters", "events", "opening")), \
        "연속 실행 누락"
    assert "opening_tensions" not in full, "긴장 항목이 아직 생성됨 ([1])"
    g_tense = mock.genesis_stage("background", "반란 직전의 변경 영지", {})["world"]  # ④ 명시 긴장 존중
    assert "반란" in g_tense["lore"] and "전제가 사실로 깔려" in g_tense["lore"], \
        "플레이어가 명시한 전제(긴장)가 lore에 보존 안 됨"
    g_calm = mock.genesis_stage("background", "평범한 찻집", {})["world"]
    assert "전제가 사실로 깔려" not in g_calm["lore"], "긴장 안 줬는데 발명함"


# ──────────────────────────── ⑪ 단계 입력에 이전 확정분이 컨텍스트로 전달 (②: 일관성)
def _stage_passes_context():
    from engine.llm import AnthropicRouted

    class _U:
        input_tokens = output_tokens = cache_creation_input_tokens = cache_read_input_tokens = 0

    class _Blk:
        def __init__(s, inp): s.type, s.input = "tool_use", inp

    class _R:
        def __init__(s, content): s.content, s.usage = content, _U()

    cap = {}

    class _Msgs:
        def stream(self, **kw):
            cap["user"] = kw["messages"][0]["content"]
            cap["tool"] = kw["tools"][0]["name"]
            return _FakeStream(_R([_Blk({"characters": []})]))

    from engine import providers
    from engine.providers import AxisConfig
    fake = type("C", (), {"messages": _Msgs()})()
    orig = providers.AnthropicAdapter._client
    providers.AnthropicAdapter._client = lambda self, cfg: fake   # 어댑터 클라이언트만 가짜로
    try:
        cfgs = {ax: AxisConfig("anthropic", "x", "claude-opus-4-6")
                for ax in ("genesis", "narrator", "consolidator")}
        rt = AnthropicRouted(configs=cfgs)
        rt.genesis_stage("characters", "통닭", {"trackers": [{"name": "수정된충성도"}]})
    finally:
        providers.AnthropicAdapter._client = orig
    assert "수정된충성도" in cap["user"], "3단계가 확정된 이전 단계를 컨텍스트로 안 받음 (②)"
    assert cap["tool"] == "stage_characters", "단계 도구가 그 단계 전용이 아님 (산출물 격리)"


# ──────────────────────────── ⑫ 유저 주도: 직접 지정 vs '제안해줘' 둘 다 작동
def _user_led_stage():
    mock = MockRouted()
    # 유저가 직접 추적값을 지정 → 그 이름 그대로 채택 (모델이 멋대로 안 만든다)
    direct = mock.genesis_stage("trackers", "마나 평판", {})
    names = {t["name"] for t in direct["trackers"]}
    assert "마나" in names and "평판" in names, f"유저 직접 지정 미채택: {names}"
    assert "민심" not in names, "직접 지정인데 모델 기본값으로 덮어씀"
    # '제안해줘' → 모델이 그 단계만 생성
    asked = mock.genesis_stage("trackers", "제안해줘", {})
    a_names = {t["name"] for t in asked["trackers"]}
    assert "민심" in a_names, f"의뢰인데 생성 안 함: {a_names}"
    assert "world" not in direct and "characters" not in direct, "추적값 단계가 경계를 넘음"
    # 이벤트 단계: '없음' 직접 지정 → 빈 배열
    none_ev = mock.genesis_stage("events", "없음", {})
    assert none_ev["events"] == [], "유저가 '없음'이라 했는데 이벤트 발명"


# ──────────────────────────── ⑬ 시작 장면 ([C]) — 유저 날짜 서술 vs 모델 의뢰
def _opening_stage():
    mock = MockRouted()
    # 유저 자유 서술 — 날짜 파싱 + 장면 보존, 그 단계 산출물만
    op = mock.genesis_stage(
        "opening", "20년 4월 3일, 입학 첫날 강당에 앉아 있다. 옆자리가 말을 건다.", {})
    assert "opening" in op and "world" not in op and "events" not in op, "시작 장면 단계가 경계를 넘음"
    d = op["opening"]["date"]
    assert (d["year"], d["month"], d["day"]) == (20, 4, 3), f"유저 날짜 미파싱: {d}"
    assert "강당" in op["opening"]["scene"], "유저가 깐 장면 미보존"
    # 의뢰 — 모델이 날짜·장면 제시 (유저가 확정)
    asked = mock.genesis_stage("opening", "알아서 만들어줘", {})
    assert asked["opening"].get("date") and asked["opening"].get("scene"), "의뢰 시 장면 미생성"


# ──────────────────────────── ⑰ 통합자 시간 산출 — 대화=수 분(같은 날), 수면=다음 날 아침 ([1][2])
def _time_progression():
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        d0 = state.clock["day"]
        r = run_turn(state, mock, cons, "재상 모씨에게 이름을 물어본다")  # minutes=None → 통합자 산출
        assert 0 < r.minutes_elapsed <= 10, f"짧은 질문이 수 분이 아님: {r.minutes_elapsed}분"
        assert state.clock["day"] == d0, "수 분 대화인데 날짜가 흐름"
        state.clock["hour"], state.clock["minute"] = 22, 0      # 늦은 밤
        run_turn(state, mock, cons, "잠을 잔다")               # 통합자가 다음 날 아침 산출
        assert state.clock["day"] == d0 + 1 and state.clock["hour"] == 9, \
            f"수면 후 다음 날 아침이 아님(0시 리셋 금지): {state.clock}"


# ──────────────────────────── ⑱ 빈손 확정 등급 정책 — 강제/권장/재량 ([차등])
def _empty_tier_policy():
    from engine.llm import STAGE_TIER, stage_is_empty
    assert STAGE_TIER["background"] == "required", "세계 배경은 강제여야"
    assert STAGE_TIER["trackers"] == "recommended", "추적값은 권장이어야"
    assert STAGE_TIER["characters"] == "discretionary" and STAGE_TIER["events"] == "discretionary", \
        "인물·이벤트는 재량이어야"
    assert stage_is_empty("background", {"world": {}}), "빈 world가 빈손으로 안 잡힘"
    assert not stage_is_empty("background", {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}})
    assert stage_is_empty("trackers", {"trackers": []}) and stage_is_empty("trackers", {})
    assert not stage_is_empty("trackers", {"trackers": [{"name": "마나"}]})
    assert stage_is_empty("characters", {"characters": []}) and stage_is_empty("events", {})


# ──────────────────────────── ⑲ 추적값 라벨 — 등급 표시 변환, 계산은 숫자 ([labels])
def _tracker_labels():
    from engine.state import display_value, is_graded
    mock = MockRouted()
    g = mock.genesis_stage("trackers", "능력 등급제로 해줘", {})
    tr = g["trackers"][0]
    labs = tr.get("labels")
    assert labs, "등급제 요청인데 labels 없음"
    assert all(str(i) in labs for i in range(int(tr["min"]), int(tr["max"]) + 1)), \
        "min~max 전 구간 라벨 미충족 (⑤)"
    state = GameState.from_genesis({
        "world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [tr],
        "characters": [], "events": [],
        "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}})
    t = state.trackers["능력 등급"]
    assert display_value(t) == "D", f"value 2 → D 아님: {display_value(t)}"     # ① 라벨 표시
    state.apply_tracker_delta("능력 등급", 1)                                  # ④ 2→3 = D→C
    assert t["value"] == 3 and display_value(t) == "C", "증감 후 표시 미변경"
    state.apply_tracker_delta("능력 등급", 100)                                # ③ 클램프 숫자 기준
    assert t["value"] == 8 and display_value(t) == "SSS", "max 클램프/표시 실패"
    assert '"현재": "SSS"' in state.snapshot(), "② 스냅샷에 라벨 미주입(숫자 추측 강요)"
    # ⑤ labels 없는 추적값은 숫자 그대로
    assert display_value({"value": 50}) == "50" and not is_graded({"value": 50}), "숫자 폴백 실패"
    # ⑥ 범위 밖 value → 숫자 폴백(크래시 금지)
    assert display_value({"value": 99, "labels": {"1": "E"}}) == "99", "범위 밖 라벨 폴백 실패"


# ──────────────────────────── ⑳ 플레이 인물 등록 — 치매 방어 핵심 ([1-A]·[1-B])
def _character_registration():
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
         "characters": [], "events": [],
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "강당에 앉아 있다"}}
    state = GameState.from_genesis(g)
    with tempfile.TemporaryDirectory() as td:
        mock = MockRouted()
        cons = Consolidator(MockRouted(), Path(td))
        run_turn(state, mock, cons, "레이나에게 말을 건다", 3)             # ① 새 인물 등장
        reina = [c for c in state.characters if (c.get("name") or "").startswith("레이나")]
        assert reina, "새 등장 인물이 characters에 등록 안 됨 (치매 뿌리)"
        assert reina[0].get("introduced"), "등록 인물이 등장 처리 안 됨"
        assert "레이나" in state.snapshot(), "② 다음 턴 스냅샷에 등록 인물 없음"
        r2 = run_turn(state, mock, cons, "레이나에게 더 묻는다", 3)          # ③ 같은 상대 이어감
        assert "레이나" in r2.narrative, "같은 상대 대화가 턴 넘어 안 이어짐"
        assert len([c for c in state.characters
                    if (c.get("name") or "").startswith("레이나")]) == 1, "인물 중복 등록"
        assert "불명" not in r2.narrative, "⑤ '대화 상대 불명' 발생"


# ──────────────────────────── ㉑ 장면 유지 — 장소 임의 점프 금지 ([1-C])
def _scene_continuity():
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
         "characters": [], "events": [],
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "강당"}}
    state = GameState.from_genesis(g)
    state.scene = {"location": "강당", "present": []}
    with tempfile.TemporaryDirectory() as td:
        mock = MockRouted()
        cons = Consolidator(MockRouted(), Path(td))
        run_turn(state, mock, cons, "레이나에게 인사한다", 3)
        assert state.scene["location"] == "강당", "④ 장소가 임의로 점프함 (강당 유지 실패)"
        assert "레이나" in state.scene["present"], "현재 장면 등장인물에 상대 미반영"


# ──────────────────────────── ㉒ 스냅샷 맥락 — 장면·최근사실·인물(성별) 주입 ([1-D]·[2])
def _snapshot_context():
    state = GameState.from_genesis(MockRouted().genesis("통닭"))
    state.turn = 5
    state.push_facts([Fact("레이나와 강당에서 대화했다", True)])
    state.scene = {"location": "강당", "present": ["레이나"]}
    import json as _J
    d = _J.loads(state.snapshot())
    assert d.get("장면", {}).get("location") == "강당", "스냅샷에 현재 장면 누락 ([1-D])"
    assert d.get("최근 사실") != "없음" and any("레이나" in f for f in d["최근 사실"]), "최근 사실 미주입"
    assert all("성별" in c for c in d["인물"]), "스냅샷 인물에 성별 누락 ([2])"


# ──────────────────────────── ㉓ 창세 인물 gender 필드 ([2])
def _character_gender():
    chars = MockRouted().genesis_stage("characters", "제안해줘", {})["characters"]
    assert all("gender" in c for c in chars), "창세 인물에 gender 필드 없음"


# ──────────────────────────── ㉕ 화자 인지 분리 — name_known·통성명·정정 ([3])
def _name_known():
    state = GameState.from_genesis(MockRouted().genesis("통닭"))
    assert all(c.get("name_known") for c in state.characters), "창세 인물은 화자가 아는 전제(true)"
    # 플레이 신규 — 고정 이름 부여하되 화자는 아직 모름
    assert state.register_character({"name": "카엘", "role": "학생", "name_known": False}) == "카엘"  # ①
    kael = next(c for c in state.characters if c["name"] == "카엘")
    assert kael["name_known"] is False, "신규 인물 name_known false 미반영"
    state.summon_to_scene("카엘")                            # db 신규 → 스냅샷에 보이게 장면으로
    import json as _J
    kc = next(c for c in _J.loads(state.snapshot())["인물"] if c["이름"] == "카엘")
    assert kc["이름알려짐"] is False, "스냅샷에 이름알려짐 false 미전달 (②: 서술자가 모르는 척할 근거)"
    state.apply_character_update({"name": "카엘", "name_known": True})                # ③ 통성명
    assert kael["name_known"] is True, "통성명 후 name_known 전환 실패"
    before = len(state.characters)                                                    # ④⑤ 정정·무중복
    state.apply_character_update({"name": "카엘", "new_name": "카엘 리스"})
    assert len(state.characters) == before, "정정이 같은 인물을 둘로 쪼갬"
    assert any(c["name"] == "카엘 리스" for c in state.characters) and \
        not any(c["name"] == "카엘" for c in state.characters), "이름 정정 미반영"


# ──────────────────────────── ㉖ 서술자 절제·인지분리 프롬프트 규율 ([1]·[3])
def _narrator_discipline_prompt():
    import engine.llm as L
    p = L._narrator_system({"lore": "L", "tone": "T", "viewpoint": "나는"})
    # 하한 압력 제거 회귀 가드 — "800 아래로 가지 마라"류 표현이 다시 들어오면 실패
    assert "목표치는 없다" in p, "분량 목표치 폐기(완급) 규율 누락 ([1])"
    assert "직전 턴보다 길게" in p, "직전 턴보다 길어지는 경향 경계 규율 누락 ([1])"
    assert "짧아도 되는 장면은 짧게" in p, "짧은 장면은 짧게 규율 누락 ([1])"
    assert "800~1200토큰" not in p, "제거된 하한 목표치(800~1200토큰)가 다시 들어옴 ([1])"
    assert "빈약" not in p, "제거된 하한 압력(빈약한 단문 금지)이 다시 들어옴 ([1])"
    assert "해석적 단정" in p and "완급" in p, "해석 단정 절제·완급 유지 규율 누락 ([1])"
    assert "사칭" in p, "플레이어 사칭 금지 누락 ([1])"
    assert "메타 서술" in p and "name_known" in p, "화자 인지 분리(메타 누설 금지) 규율 누락 ([3])"
    # 통합 서술자: 산문 + 상태를 narration 도구로 직접 제출(추출자 폐기) — 산문에 없는 상태 발명 금지
    assert "narration 도구" in p and "발명하지 마라" in p, \
        "서술자=산문+상태 통합 제출(narration 도구) 규율 누락"
    # speech_level 방향 규율은 이제 narration 도구 필드(서술자 산출) — 실제 대사 기준·혼동 금지·추정 금지·실제 우선
    sl = L.NARRATION_TOOL["input_schema"]["properties"]["character_updates"]["items"]["properties"]["speech_level"]["description"]
    assert "혼동하지 마라" in sl and "실제로 쓴 말투" in sl, "말투 방향 규율 누락 (narration, 실제 대사 기준)"
    assert "비대칭" in sl and "추정으로 채우지 마라" in sl, "비대칭/추정금지 말투 규율 누락 (narration)"
    assert "실제 대사" in sl and "뒤집지 마라" in sl, "잘못된 기록 우선순위 규율 누락 (narration)"
    # 서술자는 말투를 *따르기만* — 일관성 규율은 서술자 산문에 남는다
    assert "말투" in p and ("따르라" in p or "혼용 금지" in p), "서술자 말투 일관성(따르기) 규율 누락"


# ──────────────────────────── ㉗ 추적값 active — 서사 조건부 켜기/끄기 (A)
def _tracker_active():
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"},
         "trackers": [{"name": "평판", "value": 50, "min": 0, "max": 100, "active": True},
                      {"name": "석차", "value": 0, "min": 1, "max": 100, "active": False}],
         "characters": [], "events": [], "persona": {},
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    state = GameState.from_genesis(g)
    import json as _J
    d = _J.loads(state.snapshot())
    assert "평판" in d["추적값"] and "석차" not in d["추적값"], "① 비활성 추적값이 스냅샷에 노출"
    assert state.apply_tracker_delta("석차", 50) is None and state.trackers["석차"]["value"] == 0, \
        "⑤ 비활성 추적값이 증감/클램프 처리됨"
    state.set_tracker_active("석차", True, value=10)                      # ③④ 활성화 + 초기값
    assert state.trackers["석차"]["active"] and state.trackers["석차"]["value"] == 10, "활성화/초기값 실패"
    assert "석차" in _J.loads(state.snapshot())["추적값"], "활성화 후에도 스냅샷에 안 보임"
    state.apply_tracker_delta("석차", 5)
    assert state.trackers["석차"]["value"] == 15, "활성화 후 증감 안 됨"
    assert state.set_tracker_active("석차", False) and state.trackers["석차"]["active"] is False  # ⑥ 역방향


# ──────────────────────────── ㉘ 추적값 active — 이벤트 연동 활성화 (A-[2])
def _tracker_active_event():
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"},
         "trackers": [{"name": "석차", "value": 0, "min": 1, "max": 100, "active": False}],
         "characters": [], "persona": {},
         "events": [{"calendar": "매월 1일", "content": "중간고사", "activates": ["석차"]}],
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    state = GameState.from_genesis(g)
    with tempfile.TemporaryDirectory() as td:
        cons = Consolidator(MockRouted(), Path(td))
        r = run_turn(state, MockRouted(), cons, "30일 기다린다", 30 * 1440)  # 매월 1일 통과
        assert state.trackers["석차"]["active"] is True, "② 이벤트 발동 시 추적값 활성화 안 됨"
        assert any("활성화" in e for e in r.events), "활성화 로그 없음"


# ──────────────────────────── ㉙ 플레이어 페르소나 (B)
def _persona():
    mock = MockRouted()
    assert isinstance(mock.genesis_stage("persona", "제안해줘", {})["persona"], dict), "④ 제안 페르소나 미생성"
    p2 = mock.genesis_stage("persona", "검술에 미친 변방 소녀", {})["persona"]
    assert p2.get("personality") == "검술에 미친 변방 소녀", "직접 입력 페르소나 미반영"
    state = GameState.from_genesis(MockRouted().genesis("학원"))
    assert isinstance(state.persona, dict) and state.world.get("viewpoint"), "② persona·viewpoint 분리 저장 실패"
    import json as _J
    assert "나(페르소나)" in _J.loads(state.snapshot()), "③ 스냅샷에 persona 미포함"


# ──────────────────────────── ㉚ 인물 관계·말투 갱신 — 말투 회귀 방지 (C)
def _character_speech():
    state = GameState.from_genesis(MockRouted().genesis("통닭"))
    name = state.characters[0]["name"]
    state.apply_character_update({"name": name, "speech_level": "서로 반말", "relation": "가까운 사이",
                                  "role": "학생회장"})
    c = state.characters[0]
    assert c["speech_level"] == "서로 반말" and c["relation"] == "가까운 사이", "① 관계·말투 카드 갱신 실패"
    assert c["role"] == "학생회장", "①b role 갱신 실패 (character_updates.role 덮어쓰기)"
    import json as _J
    sc = next(x for x in _J.loads(state.snapshot())["인물"] if x["이름"] == name)
    assert sc["말투"] == "서로 반말", "④ 스냅샷에 말투 미포함 (서술자 근거)"


# ──────────────────────────── ㉟ 인물 3계층 — core/db, 스냅샷 부담 한정, db 호출/재잠듦
def _character_tiers():
    from engine.llm import Narration
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
         "characters": [{"name": "코어A", "desire": "d"}, {"name": "코어B", "desire": "d"}],
         "events": [], "persona": {}, "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    state = GameState.from_genesis(g)
    assert all(c["tier"] == "core" for c in state.characters), "창세 인물 tier core 아님"
    state.register_character({"name": "디비C", "name_known": True})
    assert next(c for c in state.characters if c["name"] == "디비C")["tier"] == "db", "① 신규 인물 db 아님"
    import json as _J
    chars = _J.loads(state.snapshot())["인물"]
    names = [c["이름"] for c in chars]
    assert "코어A" in names and "디비C" not in names, "③ db가 스냅샷에 노출됨"
    assert len(chars) == 2, f"④ 매 턴 인물 부담이 core 수가 아님: {len(chars)}"
    # ⑤ 유저 명시 호출 → db 등장
    with tempfile.TemporaryDirectory() as td:
        cons = Consolidator(MockRouted(), Path(td))
        run_turn(state, MockRouted(), cons, "디비C에게 말을 건다", 3)
        assert "디비C" in state._present_set(), "⑤ 유저 호출로 db 등장 실패"
        assert "디비C" in [c["이름"] for c in _J.loads(state.snapshot())["인물"]], "호출된 db가 스냅샷 누락"

        # ⑦ 일상 턴엔 db 무작위 호출 안 됨 (이벤트 아님) — 새 db 추가 후 평범 행동
        state.register_character({"name": "디비D", "name_known": True})
        run_turn(state, MockRouted(), cons, "조용히 거닌다", 3)
        assert "디비D" not in state._present_set(), "⑦ 일상 턴에 db가 멋대로 호출됨"

        # ⑧ 장면에서 빠지면 재잠듦 (narrator가 present 비움)
        class DropLLM(MockRouted):
            def direct(self, s, a, candidates=None, world_ref="", pressure_history=None): return {"pressure": [], "arc_note": ""}
            def narrate(self, snapshot, action, events, npc_actions=None, world_ref="", on_text=None):
                return Narration(narrative="혼자 남는다", scene={"location": "방", "present_characters": []})
        run_turn(state, DropLLM(), cons, "주위를 둘러본다", 3)
        assert not state._present_set(), "⑧ scene.present 비움이 반영 안 됨"
        assert "디비C" not in [c["이름"] for c in _J.loads(state.snapshot())["인물"]], "⑧ 빠진 db 재잠듦 실패"
    # 강등 메커니즘 (응고자 유동성) — core→db
    assert state.set_character_tier("코어A", "db"), "강등 메커니즘 실패"
    assert "코어A" not in [c["이름"] for c in _J.loads(state.snapshot())["인물"]], "강등된 인물이 여전히 스냅샷에"


# ──────────────────────────── ⑥ 정기 이벤트 발동 — 단, 연출자 재정의 후 db 자동 summon은 폐기
def _event_db_summon():
    """연출자=세계 압력 관리자로 재정의된 뒤: 달력 이벤트는 발동하되, 연출자가 더는 db를 자동 summon하지 않는다
    (NPC/인물 등장은 서술자가 산문에서 처리)."""
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
         "characters": [{"name": "코어A", "desire": "d"}, {"name": "축제담당", "desire": "d"}],
         "events": [{"calendar": "매월 1일", "content": "축제", "activates": []}],
         "persona": {}, "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    state = GameState.from_genesis(g)
    state.set_character_tier("축제담당", "db")              # db로 내려 풀에 둠
    with tempfile.TemporaryDirectory() as td:
        cons = Consolidator(MockRouted(), Path(td))
        r = run_turn(state, MockRouted(), cons, "30일을 기다린다", 30 * 1440)  # 매월 1일 발동(이벤트 턴)
        assert any("[달력]" in e for e in r.events), "이벤트 미발동(전제 실패)"
        assert "축제담당" not in state._present_set(), "연출자 폐기 후에도 db가 자동 summon됨 (재정의 위반)"


# ──────────────────────────── ㉞ 자동 새 인물 추가 토글 (ON 누적 / OFF 고정)
def _auto_characters_toggle():
    from engine.llm import Narration

    class NewCharLLM(MockRouted):
        def direct(self, s, a, candidates=None, world_ref="", pressure_history=None): return {"pressure": [], "arc_note": ""}
        def narrate(self, snapshot, action, events, npc_actions=None, world_ref="", on_text=None):
            return Narration(narrative="낯선 이가 나타난다",
                             new_characters=[{"name": "낯선이", "name_known": True}], scene={})

    base = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
            "characters": [], "events": [], "persona": {},
            "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    s_on = GameState.from_genesis(base)
    assert s_on.auto_characters is True, "④ 기본값 ON 아님"
    with tempfile.TemporaryDirectory() as td:
        run_turn(s_on, NewCharLLM(), Consolidator(MockRouted(), Path(td)), "행동", 3)
    assert any(c["name"] == "낯선이" for c in s_on.characters), "② ON일 때 새 인물 등록 안 됨"

    s_off = GameState.from_genesis({**base, "auto_characters": False})
    assert s_off.auto_characters is False, "① 토글 OFF 로드 실패"
    import json as _J
    assert _J.loads(s_off.snapshot())["새 인물 자동등장"] is False, "스냅샷에 토글 미전달"
    with tempfile.TemporaryDirectory() as td:
        run_turn(s_off, NewCharLLM(), Consolidator(MockRouted(), Path(td)), "행동", 3)
    assert not any(c["name"] == "낯선이" for c in s_off.characters), "③ OFF인데 새 인물 자동 생성됨"


# ──────────────────────────── ㉛ 연출(세계 압력) — 예산 준수 (쉼 / 정체 방지 / 정적 0)
def _director_cue():
    mock = MockRouted()
    snap = "{}"                                            # mock direct는 스냅샷을 파싱하지 않음(이력+행동 기준)
    out = mock.direct(snap, "성문을 두드린다", pressure_history=[])
    assert out["pressure"] and len(out["pressure"]) == 1, f"① 초반 비정적 턴 압력 누락: {out}"
    assert mock.direct(snap, "성문을 두드린다", pressure_history=[1])["pressure"] == [], \
        "② 직전 3턴 내 압력이 있었는데 또 압력(쉼 실패)"
    assert mock.direct(snap, "조용히 생각한다", pressure_history=[0, 0, 0, 0, 0])["pressure"], \
        "③ 5턴+ 무압력(정체)인데 압력 안 일어남"
    assert mock.direct(snap, "조용히 생각에 잠긴다", pressure_history=[0])["pressure"] == [], \
        "④ 정적 행동(최근 압력 없음)인데 압력 발생"
    # 코드 캡 — 모델이 2개 내도 1개로 잘린다 (예산 강제)
    from engine.llm import AnthropicRouted  # noqa
    assert len(mock.direct(snap, "x", pressure_history=[0, 0, 0, 0, 0])["pressure"]) <= 1, "⑤ 턴당 1개 캡 위반"


# ──────────────────────────── ㉜ 연출(압력)→서술 배선 — pressure가 events('[압력]')로 서술자에 전달
def _director_wired():
    captured = {}

    class WireLLM(MockRouted):
        def direct(self, snapshot, action, candidates=None, world_ref="", pressure_history=None):
            return {"pressure": ["성벽 너머에서 봉화가 오른다"], "arc_note": "긴장 고조"}
        def narrate(self, snapshot, action, events, npc_actions=None, world_ref="", on_text=None):
            captured["events"] = list(events)              # 서술자가 받은 사건 목록(압력 포함되어야)
            return super().narrate(snapshot, action, events, npc_actions, world_ref, on_text)

    with tempfile.TemporaryDirectory() as td:
        state = GameState.from_genesis(MockRouted().genesis("통닭"))
        cons = Consolidator(MockRouted(), Path(td))
        run_turn(state, WireLLM(), cons, "둘러본다", 3)        # 압력이 events로 통합자에 주입
    assert any("[압력]" in e and "봉화" in e for e in captured.get("events", [])), \
        "③ 세계 압력이 events('[압력]')로 통합자에 전달 안 됨"


# ──────────────────────────── ㉝ 연출(발산)·통합(거르기+시간) 프롬프트 규율
def _director_prompt():
    import engine.llm as L
    p = L._director_system({"tone": "T"})
    assert "세계 압력" in p or "압력 관리자" in p, "연출=세계 압력 관리자 규율 누락"
    assert "pressure" in p and ("최대 1" in p or "2개 이상" in p), "압력 예산(턴당 최대 1) 규율 누락"
    assert "5턴" in p and "반드시" in p, "정체 방지(5턴+ 무압력 시 1개 필수) 규율 누락"
    assert "NPC" in p and ("만들지 않" in p or "반응" in p), "연출=NPC 반응 안 만듦 규율 누락"
    assert "발명" in p, "근거 없는 발명 금지 규율 누락"
    # 통합 서술자: 산문 + 상태(시간·추적값·장면) 직접 산출
    n = L._narrator_system({"lore": "L", "tone": "T", "viewpoint": "나는"})
    assert "narration 도구" in n and "몇 분" in n, "서술=상태(시간) 직접 산출 규율 누락"
    assert "0시로 리셋하지 말" in n, "날짜 넘김 시 0시 리셋 금지 규율 누락 — 서술"
    assert "물리적으로 같은 장소" in n, "present_characters=물리적 동석만 규율 누락"
    assert "이름이 직접 안 나와도" in n, "사건→추적값 변동 규율 누락"
    # DIRECTOR_TOOL 스키마 — pressure/arc_note (구 actions/summon 폐기)
    props = L.DIRECTOR_TOOL["input_schema"]["properties"]
    assert "pressure" in props and "arc_note" in props, "DIRECTOR_TOOL=pressure/arc_note 스키마 누락"
    assert "actions" not in props and "summon" not in props, "구 director(actions/summon) 스키마 잔존"


# ──────────────────────────── ㉝-B 플레이 중 인물 desire 추론·기록·갱신 (B안)
def _play_desire_inference():
    import engine.llm as L
    # ① desire 추론·발명금지·심화 규율 — 이제 narration 도구 필드(서술자가 직접 산출)
    nc = L.NARRATION_TOOL["input_schema"]["properties"]["new_characters"]["items"]["properties"]
    cu = L.NARRATION_TOOL["input_schema"]["properties"]["character_updates"]["items"]["properties"]
    assert "추론" in nc["desire"]["description"] and "발명" in nc["desire"]["description"], \
        "new desire 추론·발명금지 규율 누락 (narration)"
    assert "심화" in cu["desire"]["description"] or "수정" in cu["desire"]["description"], \
        "desire 갱신(심화·수정) 규율 누락 (narration)"
    # ②a 서술자 프롬프트 — desire를 산문의 능동 연료로
    n = L._narrator_system({"lore": "L", "tone": "T", "viewpoint": "나는"})
    assert "욕망" in n and "능동" in n, "서술자 desire=산문 능동 연료 규율 누락 ([3])"
    # ②b 연출자 프롬프트 — 세계 압력은 인물 욕망에서도 자란다
    d = L._director_system({"tone": "T"})
    assert "욕망" in d or "desire" in d, "연출자 압력 근거에 인물 욕망 누락 ([3])"
    # ③ desire 필드 노출
    assert "desire" in nc, "new_characters에 desire 필드 없음"
    assert "desire" in cu, "character_updates에 desire 필드 없음"
    # ④ 등장 직후 단서 부족 → 빈 desire 보존(발명 안 함)
    state = GameState.from_genesis({"world": {"lore": "x", "tone": "t", "viewpoint": "나는"},
        "trackers": [], "characters": [], "events": [],
        "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}})
    state.register_character({"name": "카이로스", "role": "학생", "name_known": True})
    kairos = next(c for c in state.characters if c["name"] == "카이로스")
    assert kairos.get("desire", "") == "", "단서 없는데 desire가 발명됨"
    # ⑤ 단서 쌓이면 character_updates로 desire 기록 + 이후 심화
    state.apply_character_update({"name": "카이로스", "desire": "집안에 기대지 않고 스스로 증명하고 싶다"})
    assert kairos["desire"] == "집안에 기대지 않고 스스로 증명하고 싶다", "desire 기록(character_updates) 실패"
    state.summon_to_scene("카이로스")                          # 장면에 오르면 카드(욕망)가 연출/통합 스냅샷에 실림
    assert "카이로스" in state.snapshot() and "증명" in state.snapshot(), "기록된 desire가 스냅샷에 미주입(능동 연료 미전달)"
    state.apply_character_update({"name": "카이로스", "desire": "수석을 빼앗아 가문을 침묵시키고 싶다"})
    assert kairos["desire"] == "수석을 빼앗아 가문을 침묵시키고 싶다", "desire 갱신(심화·수정) 실패 ([4])"


# ──────────────────────────── ㊵ 모델별 경량 스냅샷 — 연출은 경량, 통합자만 풀
def _per_model_snapshots():
    import json as _J
    g = {"world": {"lore": "은하 제국", "tone": "건조한 관찰체", "viewpoint": "나는"},
         "trackers": [{"name": "사기", "value": 50, "min": 0, "max": 100}],
         "characters": [{"name": "코어A", "desire": "d", "tier": "core"}],
         "events": [], "persona": {}, "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    st = GameState.from_genesis(g)
    st.persistent_facts = [{"text": "장기사실A", "type": "fact"}]
    st.chronicle = ["연대기A"]
    d = _J.loads(st.director_snapshot())
    full = _J.loads(st.snapshot())
    # 연출자: core인물 + 장면 + 관계맥락. world(lore)/추적값/장기기억 제외 (문체만)
    assert "인물" in d and "장면" in d and "최근 관계 맥락" in d, "연출 스냅샷 필수 키 누락"
    assert "추적값" not in d and "추적값 정의" not in d, "연출 스냅샷에 추적값이 실림(경량 위반)"
    assert "장기 사실" not in d and "최근 연대기" not in d, "연출 스냅샷에 장기기억이 실림(경량 위반)"
    assert "은하 제국" not in st.director_snapshot(), "연출 스냅샷에 world lore가 실림(문체만 허용)"
    assert d["세계"].get("tone") == "건조한 관찰체", "연출 스냅샷에 문체(tone) 힌트 누락"
    # 통합자(서술): 풀 스냅샷 — world+추적값+인물+장기기억 전부
    assert all(k in full for k in ("세계", "추적값 정의", "인물", "장기 사실", "최근 연대기")), \
        "통합자 풀 스냅샷에 키 누락"
    assert "은하 제국" in st.snapshot(), "통합자 풀 스냅샷에 world lore 누락"


# ──────────────────────────── ㊶ 응고 연동 — 버려진 연출 제안은 기억에 안 남는다 (실제 일어난 것만)
def _memory_from_confirmed():
    from engine.llm import Narration

    class PipeLLM(MockRouted):
        def direct(self, s, a, candidates=None, world_ref="", pressure_history=None):
            return {"pressure": [], "arc_note": ""}
        def narrate(self, snapshot, action, events, npc_actions=None, world_ref="", on_text=None):
            # 통합 서술자가 산문에 채택한 facts만 기억에 남는다(산문에 없는 건 안 남음)
            return Narration(narrative="조용하다", minutes=3,
                             facts=[{"text": "나는 주위를 둘러봤다", "player_involved": True}], scene={})

    base = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
            "characters": [{"name": "코어A", "desire": "d"}], "events": [], "persona": {},
            "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    state = GameState.from_genesis(base)
    with tempfile.TemporaryDirectory() as td:
        run_turn(state, PipeLLM(), Consolidator(MockRouted(), Path(td)), "둘러본다", 3)
    wm = " ".join(f.text for tm in state.working_memory for f in tm.facts)
    assert "유령제안" not in wm and "폭발" not in wm, "① 버려진 연출 후보가 working_memory에 남음"
    assert "둘러봤다" in wm, "② 확정된 사실(통합자 산물)이 working_memory에 안 남음"


# ──────────────────────────── ㊷ TTFT 계측 — 스트리밍 첫 청크/생성 분리 기록 (입력처리 vs 출력)
def _ttft_logging():
    class _U:
        input_tokens, output_tokens = 10, 5
        cache_creation_input_tokens = cache_read_input_tokens = 0

    class _Blk:
        def __init__(s, inp): s.type, s.input = "tool_use", inp

    class _R:
        def __init__(s, c): s.content, s.usage = c, _U()

    class _Msgs:
        def stream(self, **kw): return _FakeStream(_R([_Blk({"narrative": "x", "scene": {}})]))

    from engine import providers
    from engine.providers import AxisConfig
    fake = type("C", (), {"messages": _Msgs()})()
    orig = providers.AnthropicAdapter._client
    providers.AnthropicAdapter._client = lambda self, cfg: fake
    try:
        rt = AnthropicRouted(configs={ax: AxisConfig("anthropic", "k", "claude-opus-4-6")
                                      for ax in ("genesis", "narrator", "consolidator", "director")})
        rt.narrate(GameState.from_genesis(MockRouted().genesis("통닭")).snapshot(), "행동", [], [])
    finally:
        providers.AnthropicAdapter._client = orig
    e = rt.usage[-1]
    assert "TTFT" in e and "생성" in e, "① usage에 TTFT/생성 기록 누락 (스트리밍 경로)"
    assert all(isinstance(e[k], int) and e[k] >= 0 for k in ("TTFT", "생성")), "② TTFT/생성 타입·값 비정상"
    assert e["입력"] == 10 and e["출력"] == 5, "③ 스트리밍 경로에서 토큰 집계 누락"


# ──────────────────────────── ㊸ 통합자 산문 스트리밍 — on_text로 산문이 흐른다 ([3] 핵심)
def _narrator_streaming():
    # (1) 엔진 경로 — run_turn(on_text=...)이 산문 조각을 흘리고, 합치면 narrative와 같다
    chunks = []
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        r = run_turn(state, mock, cons, "둘러본다", on_text=chunks.append)
    assert chunks, "① on_text로 산문 조각이 흐르지 않음"
    assert "".join(chunks) == r.narrative, "② 스트리밍 조각 합본이 최종 산문과 불일치"

    # (2) 어댑터 call_stream — 텍스트 델타(산문) 스트리밍 + 끝에 도구(상태·minutes)
    class _U:
        input_tokens, output_tokens = 7, 9
        cache_creation_input_tokens = cache_read_input_tokens = 0

    class _TextDelta:
        type = "content_block_delta"
        def __init__(s, t): s.delta = type("D", (), {"type": "text_delta", "text": t})()

    class _ToolBlk:
        type = "tool_use"
        input = {"minutes": 42, "scene": {}}

    class _Final:
        content = [type("TB", (), {"type": "text"})(), _ToolBlk()]
        usage = _U()

    class _StreamPieces:
        def __enter__(s): return s
        def __exit__(s, *a): return False
        def __iter__(s):
            yield _TextDelta("나는 ")
            yield _TextDelta("문을 연다.")
        def get_final_message(s): return _Final()

    class _Msgs:
        def stream(self, **kw): return _StreamPieces()

    from engine import providers
    from engine.providers import AxisConfig
    fake = type("C", (), {"messages": _Msgs()})()
    orig = providers.AnthropicAdapter._client
    providers.AnthropicAdapter._client = lambda self, cfg: fake
    got = []
    try:
        rt = AnthropicRouted(configs={ax: AxisConfig("anthropic", "k", "claude-opus-4-6")
                                      for ax in ("genesis", "narrator", "consolidator", "director")})
        narr = rt.narrate(GameState.from_genesis(MockRouted().genesis("통닭")).snapshot(),
                          "행동", [], [], on_text=got.append)
    finally:
        providers.AnthropicAdapter._client = orig
    assert "".join(got) == "나는 문을 연다.", "③ call_stream이 산문 텍스트 델타를 흘리지 않음"
    assert narr.narrative == "나는 문을 연다.", "④ 스트리밍 산문이 narrative로 안 들어옴(도구 narrative 칸 아님)"
    assert narr.minutes == 42, "⑤ 통합자 minutes(조율 흡수)가 도구에서 안 들어옴"
    # 단일 호출(도구 누락 없음)이면 2차 호출 기록이 없어야 한다
    assert not any(e["용도"].endswith(":도구재호출") for e in rt.usage), "⑥ 정상 단일 호출인데 2차 호출이 기록됨"


# ──────────────────────────── ㊹ 통합 서술 — 산문(Opus) + 상태(시간·추적값·기억·인물) 단일 호출
def _two_stage_extraction():
    """narrate가 **단일 호출**로 ① 산문을 스트리밍하고 ② 같은 호출의 narration 도구로 시간·추적값·기억을
    한 번에 산출하는지(추출자 Haiku 2콜 폐기), 토큰이 '서술'로만 기록되는지 검증."""
    class _Un:                                             # 서술(Opus) usage
        input_tokens, output_tokens = 200, 850
        cache_creation_input_tokens = cache_read_input_tokens = 0

    class _TextDelta:
        type = "content_block_delta"
        def __init__(s, t): s.delta = type("D", (), {"type": "text_delta", "text": t})()

    class _ToolN:                                         # 통합 narration 도구 — 시간+추적값+기억 한 번에
        type = "tool_use"; name = "narration"
        input = {"minutes": 9, "scene": {},
                 "tracker_changes": [{"name": "민심", "amount": -5.0}],
                 "facts": [{"text": "걸었다", "player_involved": True}]}

    class _Final:                                          # 산문(텍스트) + narration 도구 — 한 호출
        content = [type("TB", (), {"type": "text"})(), _ToolN()]
        usage = _Un()

    class _Stream:
        def __enter__(s): return s
        def __exit__(s, *a): return False
        def __iter__(s):
            yield _TextDelta("나는 "); yield _TextDelta("걷는다.")
        def get_final_message(s): return _Final()

    n = {"i": 0}

    class _Msgs:
        def stream(self, **kw):
            n["i"] += 1
            return _Stream()

    from engine import providers
    from engine.providers import AxisConfig
    fake = type("C", (), {"messages": _Msgs()})()
    orig = providers.AnthropicAdapter._client
    providers.AnthropicAdapter._client = lambda self, cfg: fake
    got = []
    try:
        rt = AnthropicRouted(configs={ax: AxisConfig("anthropic", "k", "claude-opus-4-6")
                                      for ax in ("genesis", "narrator", "consolidator", "director")})
        narr = rt.narrate(GameState.from_genesis(MockRouted().genesis("통닭")).snapshot(),
                          "행동", [], [], on_text=got.append)
    finally:
        providers.AnthropicAdapter._client = orig
    assert n["i"] == 1, "① 통합 서술이 단일 호출이 아님(추출 2콜 잔존)"
    assert "".join(got) == "나는 걷는다.", "② 산문이 텍스트 스트리밍에서 안 흐름"
    assert narr.narrative == "나는 걷는다.", "③ 산문이 narrative로 안 들어옴"
    assert narr.minutes == 9, "④ minutes가 narration 도구에서 안 들어옴"
    assert any("걸었다" in f.get("text", "") for f in narr.facts), "⑤ 기억(facts)이 narration 도구에서 안 합쳐짐"
    assert any(c.get("name") == "민심" for c in narr.tracker_changes), "⑥ 추적값 변동이 narration 도구에서 안 합쳐짐"
    purposes = [e["용도"] for e in rt.usage]
    assert "서술" in purposes and "추출" not in purposes, "⑦ 통합 후엔 '서술'만 기록(추출 호출 없음)"


# ──────────────────────────── ㉔ 프롬프트 f-string 포맷 — 실 API 경로 빌더가 안 터지는지
def _prompt_builders_format():
    """_narrator_system 등은 MockLLM 경로를 안 거쳐 실 API에서만 평가됨 → 중괄호 이스케이프 누락 회귀 가드."""
    import engine.llm as L
    L._narrator_system({"lore": "L", "tone": "T", "viewpoint": "나는"})
    L._LEGACY_extractor_system()                           # 롤백용 LEGACY — f-string 포맷 가드 유지
    L._director_system({"tone": "T"})
    for s in L.STAGES:
        L._stage_system(s)
    # 실제 narrate 경로(_call → 어댑터)를 가짜 클라이언트로 한 번 태워 본다
    from engine.providers import AxisConfig
    import engine.providers as P

    class _U:
        input_tokens = output_tokens = cache_creation_input_tokens = cache_read_input_tokens = 0

    class _Blk:
        def __init__(s, inp): s.type, s.input = "tool_use", inp

    class _R:
        def __init__(s, c): s.content, s.usage = c, _U()

    class _Msgs:
        def stream(self, **kw): return _FakeStream(_R([_Blk({"narrative": "x", "scene": {}})]))

    fake = type("C", (), {"messages": _Msgs()})()
    orig = P.AnthropicAdapter._client
    P.AnthropicAdapter._client = lambda self, cfg: fake
    try:
        rt = AnthropicRouted(configs={ax: AxisConfig("anthropic", "k", "claude-opus-4-6")
                                      for ax in ("genesis", "narrator", "consolidator")})
        snap = GameState.from_genesis(MockRouted().genesis("통닭")).snapshot()
        rt.narrate(snap, "레이나에게 말한다", [], ["세린이 다가온다"])  # _narrator_system 평가 — 안 터져야
    finally:
        P.AnthropicAdapter._client = orig


# ──────────────────────────── ㊲ 턴 단계별 소요 계측 (timing)
def _turn_timing():
    from engine.turn import format_timing
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        r = run_turn(state, mock, cons, "둘러본다", 3)
        for key in ("advance", "director", "narrator", "consolidator", "apply"):
            assert key in r.timing, f"timing에 단계 누락: {key}"
            assert isinstance(r.timing[key], int) and r.timing[key] >= 0, f"{key} ms 비정상"
        out = format_timing(state.turn, r.timing)           # 인터페이스 출력 문자열 (엔진은 print 안 함)
        assert "[timing] turn" in out and "narrator(서술·산문)" in out and "total" in out, "timing 포맷 누락"
        assert "API" in out and "local" in out, "모델/로컬 분리 표시 누락 ([3])"
        # usage 4종(입력·출력·캐시쓰기·캐시읽기) + TTFT/생성(입력처리 vs 출력생성 병목 분리) 표시
        sample = {"narrator": 13000, "narrator_tok": {"in": 4200, "out": 850, "cw": 0, "cr": 3000,
                                                      "ttft": 9000, "gen": 4000}}
        s = format_timing(1, sample)
        assert all(x in s for x in ("입력 4200", "출력 850", "캐시쓰기 0", "캐시읽기 3000")), \
            "usage 4종 토큰 표시 누락"
        assert "TTFT 9000ms" in s and "생성 4000ms" in s, "TTFT/생성 분리 표시 누락 (입력처리 vs 출력)"


# ──────────────────────────── ㊳ 캐시 구조 — 고정/가변 분리 + 고정 블록 캐시 분기점 ([캐시])
def _cache_structure():
    import json as _J
    st = GameState.from_genesis(MockRouted().genesis("통닭"))
    wr1 = st.world_ref()
    st.clock = {**st.clock, "minute": 30}                  # 가변만 바꿈
    st.scene = {"location": "X", "present": []}
    st.push_facts([Fact("뭔가 했다", True)])
    assert st.world_ref() == wr1, "① world_ref이 가변 변경에 흔들림 (캐시 prefix 불안정)"
    live = st.live_snapshot()
    live_d = _J.loads(live)
    assert "시점" in live_d and "세계" not in live_d and "추적값 정의" not in live_d, "live에 고정 키가 섞임"
    wr_d = _J.loads(wr1)
    assert "세계" in wr_d and "추적값 정의" in wr_d and "시점" not in wr_d, "world_ref에 고정 참조 없음/가변 섞임"
    # 어댑터: (고정,가변) 튜플 → 유저 2블록 + 고정 블록에만 cache_control ([2])
    from engine import providers
    from engine.providers import AxisConfig
    cap = {}

    class _U:
        input_tokens = output_tokens = cache_creation_input_tokens = cache_read_input_tokens = 0

    class _Blk:
        def __init__(s, inp): s.type, s.input = "tool_use", inp

    class _R:
        def __init__(s, c): s.content, s.usage = c, _U()

    class _M:
        def stream(self, **kw): cap.update(kw); return _FakeStream(_R([_Blk({})]))

    fake = type("C", (), {"messages": _M()})()
    orig = providers.AnthropicAdapter._client
    providers.AnthropicAdapter._client = lambda self, cfg: fake
    try:
        rt = AnthropicRouted(configs={ax: AxisConfig("anthropic", "k", "claude-opus-4-6")
                                      for ax in ("genesis", "narrator", "consolidator", "director")})
        rt.narrate(live, "행동", [], [], wr1)
    finally:
        providers.AnthropicAdapter._client = orig
    content = cap["messages"][0]["content"]
    assert isinstance(content, list) and len(content) == 2, "② 유저 메시지가 고정+가변 2블록이 아님"
    assert "cache_control" in content[0] and "cache_control" not in content[1], \
        "② 캐시 분기점이 고정/가변 경계에 없음"


# ──────────────────────────── ㊴ 자동 시간 경로 — 통합자가 minutes 산출 (minutes 미지정)
def _parallel_path():
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        r = run_turn(state, mock, cons, "둘러본다")          # minutes=None → 통합자가 산출
        for k in ("director", "narrator"):
            assert k in r.timing, f"파이프라인 timing 누락: {k}"
        assert "coordinator" not in r.timing and "par_wall" not in r.timing, "폐기된 조율/병렬 흔적 잔존"
        assert r.minutes_elapsed > 0, "통합자 산출 분이 적용 안 됨"


# ──────────────────────────── ⑭ 서술자: 행동 직접 응답 + 1인칭 + 장면 점프 금지 (1순위)
def _narrator_responds():
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        state.characters[0]["introduced"] = True
        name = state.characters[0]["name"].split("(")[0].strip()
        r = run_turn(state, mock, cons, f"{name}에게 이름을 물어본다", 0)
        assert name in r.narrative and "대답" in r.narrative, \
            f"대화에 상대의 대답이 없음(묘사로 회피): {r.narrative}"
        assert "나는" in r.narrative and "너는" not in r.narrative, f"1인칭 아님: {r.narrative}"
        assert "기숙사" not in r.narrative, "행동 범위 밖 장소로 무단 점프"


# ──────────────────────────── ⑮ lore/tone 분리 — 설정은 lore에 사실로, tone엔 문체만 (2순위)
def _lore_tone_split():
    mock = MockRouted()
    setting = "에테르 본류가 200년 전 대결락으로 끊겼다. 베르하임 학원은 마지막 수원 위에 섰다"
    w = mock.genesis_stage("background", setting, {})["world"]
    assert {"lore", "tone", "viewpoint"} <= set(w), f"world 3분리 안 됨: {list(w)}"
    assert "대결락" in w["lore"], "유저 설정이 lore에 사실로 보존 안 됨"
    assert "대결락" not in w["tone"] and "베르하임" not in w["tone"], "설정이 tone에 새어듦 (캐치마인드)"
    assert w["viewpoint"].startswith("나는"), f"viewpoint 1인칭 아님: {w['viewpoint']}"


# ──────────────────────────── ⑯ '제안해줘' 다양성 — 앵커 고착 없이 매번 다른 세계 (3순위)
def _propose_diversity():
    mock = MockRouted()
    lores = {mock.genesis_stage("background", "제안해줘", {})["world"]["lore"] for _ in range(3)}
    assert len(lores) == 3, f"'제안해줘'가 같은 세계에 고착됨(앵커): {lores}"


# ──────────────────────────── ㊺ 사실 폐기(retracts) — 서술자 선언 → retracted=True·취소선·응고 제외
def _fact_retraction():
    import json as _J
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        # ── 여러 턴 적재 (응고 배치가 protect_recent를 넘도록) — 턴1에 '배신'(승격 트리거, 세계 사실 pi=False) ──
        for t in range(1, 6):
            state.turn = t
            if t == 1:
                state.push_facts([Fact("재상이 배신했다", False),     # pi=False → 폐기 가능(세계 사실)
                                  Fact("내가 성문을 열었다", True)])   # pi=True → 폐기 불가(플레이어 확정)
            else:
                state.push_facts([Fact(f"턴{t}에 무언가 했다", t % 2 == 0)])
        state.turn = 5
        # ① 직접 폐기 API — 매칭 + 플래그
        done = state.retract_fact(1, "재상이 배신했다")
        assert done and done["text"] == "재상이 배신했다", f"① retract_fact 매칭 실패: {done}"
        assert state.working_memory[0].facts[0].retracted is True, "② retracted 플래그 미설정"
        # ②b 플레이어 확정 사실(player_involved)은 폐기 불가 — 상황변화→사실폐기 오용 차단 (3A)
        assert state.retract_fact(1, "내가 성문을 열었다") is None, "②b 플레이어 사실이 폐기됨(거부 실패)"
        assert state.working_memory[0].facts[1].retracted is False, "②b 플레이어 사실에 retracted가 박힘"
        # ③ 서술자 스냅샷 — 폐기 사실은 [T1] 취소선, 미폐기 사실은 평문
        rf = _J.loads(state.live_snapshot())["최근 사실"]
        assert any("[T1]" in s and "~~재상이 배신했다~~" in s for s in rf), f"③ 폐기 취소선 미표시: {rf}"
        assert any("성문을 열었다" in s and "~~" not in s for s in rf), "③ 미폐기 사실 누락"
        # ④ 연출 스냅샷 — 폐기 사실 제외(사실로 취급 금지)
        drf = _J.loads(state.director_snapshot())["최근 관계 맥락"]
        assert all("배신" not in s for s in drf), f"④ 연출 스냅샷에 폐기 사실 잔존: {drf}"
        # ⑤ 응고 제외 — 폐기된 '배신'은 승격 트리거인데도 장기로 안 올라가야
        state.flags["last_consolidated_day"] = -99            # 시간 조건 강제 충족
        assert cons.fire_if_due(state), "응고 발사 실패(배치 조건)"
        cons.join()
        cons.apply_if_ready(state)
        assert not any("배신" in m["text"] for m in state.long_term()), \
            "⑤ 폐기된 '배신' 사실이 응고로 장기 승격됨(기억 오염)"
    # ⑥ 파이프라인 — 서술자(mock)가 retracts를 직접 산출 → run_turn이 적용 (비-플레이어 사실 대상)
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        run_turn(state, mock, cons, "성문을 살핀다")
        state.working_memory[-1].facts.insert(0, Fact("성문이 부서져 있었다", False))   # 폐기 가능한 세계 사실 주입
        run_turn(state, mock, cons, "방금 본 것을 폐기한다")   # action '폐기' → mock이 직전 세계 사실 폐기 선언
        assert any(f.retracted and not f.player_involved for tm in state.working_memory for f in tm.facts), \
            "⑥ 파이프라인에서 서술자 폐기 선언이 retracted로 적용 안 됨"


# ──────────────────────────── ㊻ retracts 도구·프롬프트 규율
def _retracts_discipline():
    import engine.llm as L
    props = L.NARRATION_TOOL["input_schema"]["properties"]
    assert "retracts" in props, "NARRATION_TOOL에 retracts 필드 누락"
    item = props["retracts"]["items"]["properties"]
    assert "turn" in item and "fact" in item, "retracts 항목에 turn/fact 누락"
    n = L._narrator_system({"lore": "L", "tone": "T", "viewpoint": "나는"})
    assert "retracts" in n and "취소선" in n, "서술자 프롬프트에 retracts(취소선) 규율 누락"
    assert "[T" in n, "서술자 프롬프트에 최근 사실 턴태그([T..]) 안내 누락"
    # 3B 오용 방지 예시 + 1B 제출 직전 체크리스트 + 2B 퇴장 제거
    assert "상황 변화" in n and "오용" in n, "retracts 오용 방지 규율 누락 (3B)"
    assert "제출 직전" in n and "체크리스트" in n, "narration 제출 직전 체크리스트 누락 (1B)"
    assert "퇴장 인물 제거" in n, "scene 퇴장 인물 제거 규율 누락 (2B)"


# ──────────────────────────── ㊼ 명시 시간 도약 — 파서 + 코드 하한 강제 + 장면 리셋
def _time_jump_floor():
    import engine.state as S
    # ① 파서 단위 — 명시 표현 → 분 (없으면 None)
    assert S.parse_explicit_minutes("3일 동안 잠적한다") == 3 * 1440, "일 단위 파싱 실패"
    assert S.parse_explicit_minutes("며칠 후 돌아온다") == 3 * 1440, "며칠 파싱 실패"
    assert S.parse_explicit_minutes("몇 주 후 깨어난다") == 14 * 1440, "몇 주 파싱 실패"
    assert S.parse_explicit_minutes("2시간 기다린다") == 120, "시간 파싱 실패"
    assert S.parse_explicit_minutes("사흘간 길을 걷는다") == 3 * 1440, "한글수사(사흘) 파싱 실패"
    assert S.parse_explicit_minutes("그를 가만히 바라본다") is None, "시간 표현 없는데 오탐"
    nm = S.parse_explicit_minutes("다음날 아침에 일어난다",
                                  {"year": 1, "month": 1, "day": 1, "hour": 22, "minute": 0})
    assert nm == (1440 - 22 * 60) + 9 * 60, f"다음날 아침 환산 오류: {nm}"
    # ② 코드 하한 강제 — 서술자(mock)가 minutes를 작게 줘도 플레이어 명시 기간이 이긴다 + 장면 리셋
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        state.characters[0]["introduced"] = True
        nm0 = state.characters[0]["name"].split("(")[0].strip()
        state.scene = {"location": "방", "present": [nm0]}     # 동석 인물을 두고 시간 도약
        r = run_turn(state, mock, cons, "사흘 동안 먼 길을 떠난다")
        assert r.minutes_elapsed >= 3 * 1440, f"② 명시 시간 도약 하한 미적용: {r.minutes_elapsed}"
        assert nm0 not in state.scene.get("present", []), f"② 시간 도약인데 동석 인물 잔류: {state.scene}"
    # ③ 시간 표현 없는 보통 행동은 하한 영향 없음(현행 동작 보존)
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        r = run_turn(state, mock, cons, "주변을 천천히 둘러본다")
        assert 0 < r.minutes_elapsed < 1440, f"③ 무관 행동에 시간 하한 오작동: {r.minutes_elapsed}"


# ──────────────────────────── ㊽ 장면 울타리 — 없는 인물 명시 + 무단 등장 사후 경고 (2A)
def _scene_fence():
    import json as _J
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        c0 = state.characters[0]["name"].split("(")[0].strip()
        state.scene = {"location": "광장", "present": []}     # 동석 0 → c0는 '없는 인물'
        # ① 울타리 필드 — 없는 인물 명시 + 금지 지시문
        live = _J.loads(state.live_snapshot())
        fence = live.get("⚠️ 장면_울타리", "")
        assert c0 in fence and "없는 인물" in fence, f"① 울타리에 없는 인물 미표기: {fence}"
        assert "등장시키지 마라" in fence, "① 울타리 지시문 누락"

        class _Intruder(MockRouted):                          # 부르지 않은 인물을 산문에 무단 등장시키는 서술자
            def narrate(self, snapshot, action, events, npc_actions=None, world_ref="",
                        on_text=None, salvaged=""):
                n = super().narrate(snapshot, action, events, npc_actions, world_ref, on_text, salvaged)
                n.narrative += f" 그때 {c0}이(가) 불쑥 나타나 외쳤다."
                return n
        r = run_turn(state, _Intruder(), cons, "가만히 광장에 서 있는다")   # 액션에 c0 없음 → summon 안 됨
        assert any("장면 울타리" in a for a in r.audit), f"② 울타리 사후 경고 미발생: {r.audit}"
    # ③ 빈 그릇(인물 0) — 울타리 없음(에러 없이)
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
         "characters": [], "events": [],
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "허공"}}
    st = GameState.from_genesis(g)
    assert "⚠️ 장면_울타리" not in _J.loads(st.live_snapshot()), "③ 인물 없는 세계에 울타리 주입"


# ──────────────────────────── ㊾ retract 재분류 — 상태 변화는 폐기 아닌 새 사실 (3A)
def _retract_state_change():
    class _Retract(MockRouted):
        def narrate(self, snapshot, action, events, npc_actions=None, world_ref="",
                    on_text=None, salvaged=""):
            n = super().narrate(snapshot, action, events, npc_actions, world_ref, on_text, salvaged)
            n.retracts = [{"turn": 3, "fact": "성문이 닫혀 있다"}]   # 서술자가 폐기로 (잘못) 분류
            return n
    # 상태변화 신호(변경) + 같은 주제(성문) → 재분류: 역사 보존 + 새 사실
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        state.turn = 3
        state.push_facts([Fact("성문이 닫혀 있다", False)])    # 기록 당시 참인 세계 사실
        r = run_turn(state, _Retract(), cons, "성문을 열어 상태를 변경한다")
        f = next(x for tm in state.working_memory for x in tm.facts if "닫혀" in x.text)
        assert f.retracted is False, "① 상태변화 retract가 그대로 폐기됨(역사 미보존)"
        assert any("상태변화" in x.text for tm in state.working_memory for x in tm.facts), "② 변화가 새 사실로 미전환"
        assert any("재분류" in a for a in r.audit), f"③ 재분류 로그 누락: {r.audit}"
    # 대조 — 상태변화 신호 없는 액션이면 정상 폐기(거짓판명 경로는 살아 있어야)
    with tempfile.TemporaryDirectory() as td:
        mock, state, cons, _ = fresh(Path(td))
        state.turn = 3
        state.push_facts([Fact("성문이 닫혀 있다", False)])
        run_turn(state, _Retract(), cons, "성문을 자세히 살핀다")   # 상태변화 신호 없음 → 재분류 안 함
        f = next(x for tm in state.working_memory for x in tm.facts if "닫혀" in x.text)
        assert f.retracted is True, "④ 거짓판명 retract가 막힘(정상 폐기 실패)"


# ──────────────────────────── ㊿ 대사 prefill — 발화면 응답 첫머리를 present 인물로 채워 에코 차단
def _dialogue_prefill():
    from engine.llm import _dialogue_prefill as dp, AnthropicRouted
    from engine.providers import AxisConfig
    from engine import providers
    # ① 헬퍼 — 발화/선언 + present → '반응자+주격조사'
    assert dp("어젯밤, 김좌근이 사망하였다.", ["신헌"]) == "신헌이", "① 받침 이름 → 이"
    assert dp("어젯밤, 김좌근이 사망하였다.", ["다래"]) == "다래가", "① 받침없는 이름 → 가"
    assert dp("철종에게 조용히 고한다.", ["신헌", "철종"]) == "철종이", "② 호명된 present가 반응자"
    assert dp('"그만두게"라고 말한다.', ["신헌"]) == "신헌이", "③ 인용 대사"
    assert dp("크게 외친다.", ["신헌"]) == "신헌이", "③ 발화 동사"
    # ④ 물리 행동·present 없음 → prefill 없음
    assert dp("문을 연다", ["신헌"]) == "", "④ 물리행동 무시"
    assert dp("주변을 천천히 둘러본다", ["신헌"]) == "", "④ 물리행동 무시"
    assert dp("말을 타고 달린다", ["신헌"]) == "", "④ '말을 타다'는 발화 아님(오탐 회피)"
    assert dp("어젯밤, 김좌근이 사망하였다.", []) == "", "④ present 없으면 없음"

    # ⑤ 배선 — narrate가 prefill을 assistant 메시지로 모델에 전달 + 반환 산문 앞에 복원
    import json as _J

    class _U:
        input_tokens = output_tokens = cache_creation_input_tokens = cache_read_input_tokens = 0

    class _TU:
        type = "tool_use"
        input = {"minutes": 5, "facts": [], "scene": {"location": "x", "present_characters": ["신헌"]}}

    class _Final:
        content = [_TU()]
        usage = _U()
        stop_reason = "end_turn"

    class _StreamFake:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def __iter__(self):
            d = type("D", (), {"type": "text_delta", "text": " 멍하니 굳는다."})()
            yield type("Ev", (), {"type": "content_block_delta", "delta": d})()
        def get_final_message(self): return _Final()

    cap, chunks = {}, []

    class _M:
        def stream(self, **kw):
            cap.update(kw)
            return _StreamFake()

    fake = type("C", (), {"messages": _M()})()
    snap = _J.dumps({"세계": {"tone": "건조", "viewpoint": "나는"},
                     "장면": {"location": "내전", "present": ["신헌"]}}, ensure_ascii=False)
    orig = providers.AnthropicAdapter._client
    providers.AnthropicAdapter._client = lambda self, cfg: fake
    try:
        rt = AnthropicRouted(configs={ax: AxisConfig("anthropic", "k", "claude-opus-4-6")
                                      for ax in ("genesis", "narrator", "consolidator", "director")})
        narr = rt.narrate(snap, "어젯밤, 김좌근이 사망하였다.", [], [], "", on_text=chunks.append)
    finally:
        providers.AnthropicAdapter._client = orig
    asst = [m for m in cap.get("messages", []) if m.get("role") == "assistant"]
    assert asst and asst[0]["content"] == "신헌이", f"⑤ prefill이 assistant 메시지로 미전달: {cap.get('messages')}"
    assert narr.narrative.startswith("신헌이"), f"⑤ 반환 산문에 prefill 미복원: {narr.narrative!r}"
    assert chunks and chunks[0] == "신헌이", f"⑤ 스트리밍 첫 청크가 prefill 아님: {chunks[:2]}"


# ──────────────────────────── [1차] 인물 목소리 — voice/example_line/mannerisms 보존 + 스냅샷 카드
def _character_voice():
    import json as _J
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
         "characters": [{"name": "라이엔", "desire": "증명", "voice": "느릿하고 비꼬는 존댓말",
                         "example_line": '"글쎄요, 그게 진심이실까요?"', "mannerisms": "말끝에 헛기침"}],
         "events": [], "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    state = GameState.from_genesis(g)
    c = state.characters[0]
    assert c.get("voice") and c.get("example_line") and c.get("mannerisms"), "① 세 필드 보존 실패(from_genesis)"
    sc = next(x for x in _J.loads(state.snapshot())["인물"] if x["이름"] == "라이엔")
    assert sc.get("화법") == "느릿하고 비꼬는 존댓말", f"② 스냅샷에 화법 누락: {sc}"
    assert "대사예시" in sc and "버릇" in sc, "② 스냅샷에 대사예시/버릇 누락"
    # 빈 값(구 세이브) → 키 자체가 안 들어감 (get 처리)
    g2 = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
          "characters": [{"name": "노인", "desire": "d"}], "events": [],
          "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "x"}}
    sc2 = next(x for x in _J.loads(GameState.from_genesis(g2).snapshot())["인물"] if x["이름"] == "노인")
    assert "화법" not in sc2 and "대사예시" not in sc2 and "버릇" not in sc2, "③ 빈 값인데 키가 들어감(구 세이브 호환)"
    # 스키마에 세 필드
    import engine.llm as L
    props = L._F_CHARACTERS["items"]["properties"]
    assert all(k in props for k in ("voice", "example_line", "mannerisms")), "④ _F_CHARACTERS에 목소리 필드 누락"


# ──────────────────────────── 인물 호감도 단계(affinity) — 인덱스·라벨·연애 단계·커스텀·변동
def _character_affinity():
    import json as _J
    import engine.llm as L
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
         "characters": [{"name": "라이엔", "desire": "d", "affinity": 3},               # 호의
                        {"name": "적", "desire": "d", "affinity": 0},                   # 적대
                        {"name": "연인", "desire": "d", "affinity": 5, "romanceable": True},  # 연심(연애)
                        {"name": "무관", "desire": "d"}],                                # 미설정 → 중립(2)
         "events": [], "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "s"}}
    s = GameState.from_genesis(g)
    by = {c["name"]: c for c in s.characters}
    assert by["라이엔"]["affinity"] == 3, "① 단계 인덱스 보존"
    assert by["무관"]["affinity"] == 2, "② 미설정은 중립(2)"
    assert by["연인"]["romanceable"] is True, "③ romanceable 보존"
    # 비연애 인물은 0~4 클램프 (6 줘도 4)
    g2 = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
          "characters": [{"name": "비연애", "desire": "d", "affinity": 6}], "events": [],
          "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "s"}}
    assert GameState.from_genesis(g2).characters[0]["affinity"] == 4, "④ 비연애는 0~4 클램프(6→4)"
    # 인덱스 → 라벨
    cards = {x["이름"]: x for x in _J.loads(s.snapshot())["인물"]}
    assert cards["라이엔"]["호감도"] == "호의" and cards["적"]["호감도"] == "적대", "⑤ 인덱스→라벨"
    assert cards["연인"]["호감도"] == "연심" and cards["연인"].get("연애가능") is True, "⑥ 연애 단계(5=연심)+연애가능"
    assert "연애가능" not in cards["라이엔"], "⑥ 비연애는 연애가능 키 없음"
    # 💗(연애 단계 도달) — 연심/헌신일 때만, 연애가능이어도 신뢰 이하면 False
    assert s.in_romance_stage(by["연인"]) is True, "⑥b 연심 단계인데 in_romance False"
    by["연인"]["affinity"] = 4                            # 신뢰로 내려오면(연애가능이어도) 연애 단계 아님
    assert s.in_romance_stage(by["연인"]) is False, "⑥b 신뢰(4)인데 in_romance True"
    assert s.in_romance_stage(by["라이엔"]) is False, "⑥b 비연애 인물은 항상 False"
    # 커스텀 라벨
    gc = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는", "affinity_levels": ["혐오", "불신", "무관심", "우호", "충성"]},
          "trackers": [], "characters": [{"name": "가신", "desire": "d", "affinity": 4}], "events": [],
          "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "s"}}
    sc = next(x for x in _J.loads(GameState.from_genesis(gc).snapshot())["인물"] if x["이름"] == "가신")
    assert sc["호감도"] == "충성", "⑦ 커스텀 라벨 반영(4=충성)"
    # 변동 (character_updates — 라벨로) + 연애 개방
    s.apply_character_update({"name": "라이엔", "affinity": "신뢰"})
    assert by["라이엔"]["affinity"] == 4, "⑧ 호감도 단계 변동(호의→신뢰)"
    s.apply_character_update({"name": "무관", "romanceable": True, "affinity": "연심"})
    assert by["무관"]["romanceable"] is True and by["무관"]["affinity"] == 5, "⑨ 연애 개방+연심 단계"
    # 스키마
    props = L._F_CHARACTERS["items"]["properties"]
    assert "affinity" in props and "romanceable" in props, "⑩ _F_CHARACTERS 스키마"
    cu = L.NARRATION_TOOL["input_schema"]["properties"]["character_updates"]["items"]["properties"]
    assert "affinity" in cu and "romanceable" in cu, "⑩ character_updates 스키마"


# ──────────────────────────── [3차] opening scene → 0장 직접(서술자 우회) + 장면 코드 세팅
def _opening_scene_zero():
    import engine.llm as L
    SCENE = "비가 내렸다. 신헌이 고개를 숙였다."
    g = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [],
         "characters": [{"name": "신헌", "desire": "d"}, {"name": "철종", "desire": "d"}], "events": [],
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": SCENE,
                     "location": "편전", "present_characters": ["신헌"]}}
    state = GameState.from_genesis(g)
    assert state.scene.get("location") == "편전", "① opening.location → scene 미세팅"
    assert "신헌" in state.scene.get("present", []), "① present_characters → scene.present 미세팅"
    by = {c["name"]: c for c in state.characters}
    assert by["신헌"]["introduced"] is True, "② 시작 장면 인물 introduced 안 됨"
    assert by["철종"]["introduced"] is False, "② 무관 인물이 introduced 됨"
    assert state.opening == SCENE, "③ scene이 0장 산문(state.opening)으로 보관 안 됨"
    op_props = L._F_OPENING["properties"]
    assert "location" in op_props and "present_characters" in op_props, "④ _F_OPENING 필드 누락"
    assert "greeting" not in op_props, "④ greeting 필드가 남아있음(통합 폐기)"
    # ⑤ location 없으면 scene 미세팅, opening은 scene 그대로
    g2 = {"world": {"lore": "x", "tone": "t", "viewpoint": "나는"}, "trackers": [], "characters": [],
          "events": [], "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "광장"}}
    s2 = GameState.from_genesis(g2)
    assert s2.scene == {} and s2.opening == "광장", "⑤ location 없을 때 동작 위반"
    # ⑥ 저장-로드 라운드트립에서 opening(0장 산문) 보존
    with tempfile.TemporaryDirectory() as td:
        state.save(Path(td))
        assert GameState.load(Path(td)).opening == SCENE, "⑥ 세이브 라운드트립에서 opening 유실"


# ──────────────────────────── [2차] tone_sample — _narrator_system 문체 본보기 블록
def _tone_sample():
    import engine.llm as L
    n = L._narrator_system({"lore": "L", "tone": "T", "tone_sample": "비가 내렸다. 그는 말이 없었다.",
                            "viewpoint": "나는"})
    assert "<tone_sample>" in n and "비가 내렸다" in n and "문체 본보기" in n, "① tone_sample 블록 미주입"
    n0 = L._narrator_system({"lore": "L", "tone": "T", "viewpoint": "나는"})
    assert "<tone_sample>" not in n0, "② tone_sample 없는데 블록 주입됨(구 세이브 호환)"
    assert "tone_sample" in L._F_WORLD["properties"], "③ _F_WORLD에 tone_sample 누락"


CASES = [("① 창세 §1 생성 + 로드", _genesis_to_load),
         ("② 빈 그릇 원칙", _empty_world),
         ("③ 서술자 통합 — 산문+변화", _narrate_integrated),
         ("④ tracker 클램프·끝 트리거", _clamp_and_trigger),
         ("⑤ events 달력 — 조건 충족일만", _periodic_events),
         ("⑤b 게임 달력 — 날짜·표현 매칭", _calendar_logic),
         ("⑥ 세계측 발의·인물 등장", _initiative_and_introduce),
         ("⑦ 분 단위 시계 진행", _minute_clock),
         ("⑧ 저장-로드 라운드트립", _save_load),
         ("⑨ 메인 판정자 부재", _no_main_judge),
         ("⑩ 단계 창세 — 격리·연속·긴장", _staged_genesis),
         ("⑪ 단계 컨텍스트 전달", _stage_passes_context),
         ("⑫ 유저 주도 — 직접 vs 의뢰", _user_led_stage),
         ("⑬ 시작 장면 — 날짜 서술 vs 의뢰", _opening_stage),
         ("⑭ 서술자 — 행동 응답·1인칭·점프금지", _narrator_responds),
         ("⑮ lore/tone 분리", _lore_tone_split),
         ("⑯ '제안해줘' 다양성", _propose_diversity),
         ("⑰ 조율자 시간 산출 — 대화/수면", _time_progression),
         ("⑱ 빈손 확정 등급 정책", _empty_tier_policy),
         ("⑲ 추적값 라벨 — 등급 표시·숫자 계산", _tracker_labels),
         ("⑳ 플레이 인물 등록 — 치매 방어", _character_registration),
         ("㉑ 장면 유지 — 장소 점프 금지", _scene_continuity),
         ("㉒ 스냅샷 맥락 — 장면·최근사실·성별", _snapshot_context),
         ("㉓ 창세 인물 gender", _character_gender),
         ("㉔ 프롬프트 f-string 포맷 가드", _prompt_builders_format),
         ("㉕ 화자 인지 분리 — name_known", _name_known),
         ("㉖ 서술자 절제·인지분리 규율", _narrator_discipline_prompt),
         ("㉗ 추적값 active — 켜기/끄기", _tracker_active),
         ("㉘ 추적값 active — 이벤트 연동", _tracker_active_event),
         ("㉙ 플레이어 페르소나", _persona),
         ("㉚ 인물 관계·말투 갱신", _character_speech),
         ("㉛ 연출(발산) — desire 후보/완급", _director_cue),
         ("㉜ 연출→통합 배선", _director_wired),
         ("㉝ 연출·통합 규율", _director_prompt),
         ("㉝-B 플레이 desire 추론·기록·갱신", _play_desire_inference),
         ("㉞ 자동 새 인물 추가 토글", _auto_characters_toggle),
         ("㉟ 인물 3계층 — core/db·부담한정·호출·재잠듦", _character_tiers),
         ("㊱ 정기 이벤트 맥락 db 호출", _event_db_summon),
         ("㊲ 턴 단계별 소요 계측", _turn_timing),
         ("㊳ 캐시 구조 — 고정/가변 분리·분기점", _cache_structure),
         ("㊴ 자동 시간 경로 — 통합자 산출", _parallel_path),
         ("㊵ 모델별 경량 스냅샷 — 연출 경량/통합 풀", _per_model_snapshots),
         ("㊶ 응고 연동 — 버려진 후보는 기억 안 남음", _memory_from_confirmed),
         ("㊷ TTFT 계측 — 첫 청크/생성 분리", _ttft_logging),
         ("㊸ 통합자 산문 스트리밍 — on_text", _narrator_streaming),
         ("㊹ 추출자 분리 — 산문(서술)·상태(추출 Haiku) 2단계", _two_stage_extraction),
         ("㊺ 사실 폐기(retracts) — 취소선·응고 제외·파이프라인", _fact_retraction),
         ("㊻ retracts 도구·프롬프트 규율", _retracts_discipline),
         ("㊼ 명시 시간 도약 — 파서·하한 강제·장면 리셋", _time_jump_floor),
         ("㊽ 장면 울타리 — 없는 인물 명시·무단 등장 경고", _scene_fence),
         ("㊾ retract 재분류 — 상태변화는 새 사실", _retract_state_change),
         ("㊿ 대사 prefill — 발화면 반응자 이름으로 첫머리 채움", _dialogue_prefill),
         ("[1차] 인물 목소리 — voice/example_line/버릇 스냅샷", _character_voice),
         ("[2차] tone_sample — 문체 본보기 블록", _tone_sample),
         ("[3차] opening scene → 0장 직접·장면 세팅", _opening_scene_zero),
         ("인물 호감도 단계 — 인덱스·라벨·연애·변동", _character_affinity)]


def test_genesis_to_load(): _genesis_to_load()
def test_empty_world(): _empty_world()
def test_narrate_integrated(): _narrate_integrated()
def test_clamp_and_trigger(): _clamp_and_trigger()
def test_periodic_events(): _periodic_events()
def test_calendar_logic(): _calendar_logic()
def test_initiative_and_introduce(): _initiative_and_introduce()
def test_minute_clock(): _minute_clock()
def test_time_progression(): _time_progression()
def test_empty_tier_policy(): _empty_tier_policy()
def test_tracker_labels(): _tracker_labels()
def test_character_registration(): _character_registration()
def test_scene_continuity(): _scene_continuity()
def test_snapshot_context(): _snapshot_context()
def test_character_gender(): _character_gender()
def test_prompt_builders_format(): _prompt_builders_format()
def test_name_known(): _name_known()
def test_narrator_discipline_prompt(): _narrator_discipline_prompt()
def test_tracker_active(): _tracker_active()
def test_tracker_active_event(): _tracker_active_event()
def test_persona(): _persona()
def test_character_speech(): _character_speech()
def test_director_cue(): _director_cue()
def test_director_wired(): _director_wired()
def test_director_prompt(): _director_prompt()
def test_play_desire_inference(): _play_desire_inference()
def test_auto_characters_toggle(): _auto_characters_toggle()
def test_character_tiers(): _character_tiers()
def test_event_db_summon(): _event_db_summon()
def test_turn_timing(): _turn_timing()
def test_cache_structure(): _cache_structure()
def test_parallel_path(): _parallel_path()
def test_per_model_snapshots(): _per_model_snapshots()
def test_memory_from_confirmed(): _memory_from_confirmed()
def test_ttft_logging(): _ttft_logging()
def test_narrator_streaming(): _narrator_streaming()
def test_two_stage_extraction(): _two_stage_extraction()
def test_fact_retraction(): _fact_retraction()
def test_retracts_discipline(): _retracts_discipline()
def test_time_jump_floor(): _time_jump_floor()
def test_scene_fence(): _scene_fence()
def test_retract_state_change(): _retract_state_change()
def test_dialogue_prefill(): _dialogue_prefill()
def test_character_voice(): _character_voice()
def test_tone_sample(): _tone_sample()
def test_opening_scene_zero(): _opening_scene_zero()
def test_character_affinity(): _character_affinity()
def test_save_load(): _save_load()
def test_no_main_judge(): _no_main_judge()
def test_staged_genesis(): _staged_genesis()
def test_stage_passes_context(): _stage_passes_context()
def test_user_led_stage(): _user_led_stage()
def test_opening_stage(): _opening_stage()
def test_narrator_responds(): _narrator_responds()
def test_lore_tone_split(): _lore_tone_split()
def test_propose_diversity(): _propose_diversity()


if __name__ == "__main__":
    failed = 0
    for name, fn in CASES:
        try:
            fn()
            print(f"  ✅ {name}")
        except AssertionError as e:
            failed += 1
            print(f"  ❌ {name}: {e}")
    print(f"\n{'전부 통과' if not failed else f'{failed}건 실패'} — GENESIS 엔진 {len(CASES)}각본")
    sys.exit(1 if failed else 0)
