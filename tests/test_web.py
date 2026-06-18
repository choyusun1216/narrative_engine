"""웹 서버 통합 테스트 — FastAPI TestClient + MockLLM (API 0원, 결정론).

검증: 멀티라인 입력 / 5단계 순차·단계 경계 / 유저 직접 vs 제안 / '전부 알아서' /
턴·재생성·되돌리기·수정 / 달력 발동 / 창세 프롬프트 비노출 / 엔진 무수정(호출 중개만).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["NE_MOCK"] = "1"                       # 서버가 MockRouted 쓰도록 (import 전에)
os.environ.setdefault("NE_SAVE_ROOT", tempfile.mkdtemp(prefix="ne_saves_"))  # 실제 saves 격리
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
import web.server as W
from web.server import app

C = TestClient(app)
C.get("/")                                        # 신원 쿠키(ne_uid) 발급 — 이후 모든 요청이 같은 uid
UID = C.cookies.get("ne_uid")                     # 이 클라이언트의 실제 uid (세션을 결정론적으로 집기)


def S():
    """현재 테스트 클라이언트(UID)의 세션 — 구 W.SESSION 직접 접근을 대체."""
    return W.MANAGER.get(UID)


def _reset():
    assert C.post("/new", json={}).status_code == 200


# ── ① 멀티라인 + 5단계 순차 + 단계 경계 ──
def _multiline_and_stages():
    _reset()
    s = C.get("/state").json()
    assert not s["started"] and s["next_stage"] == "background", "시작 단계가 배경이 아님"

    # 배경: 멀티라인 직접 입력
    bg = C.post("/genesis/background", json={"request": "마법이 흔한 변방 마을.\n\n전쟁이 막 끝났다."}).json()
    assert "world" in bg["result"], "배경 산출물 없음"
    for k in ("trackers", "characters", "events", "opening"):       # 단계 경계 — 다른 필드 금지
        assert k not in bg["result"], f"배경 단계가 {k}를 넘겨 생성 (경계 위반)"
    assert C.post("/genesis/background/accept", json={"data": None}).json()["next_stage"] == "trackers"

    # 추적값: 유저 직접 지정 → 그대로 채택
    tr = C.post("/genesis/trackers", json={"request": "마나 평판"}).json()["result"]
    names = {t["name"] for t in tr["trackers"]}
    assert names == {"마나", "평판"}, f"직접 지정 미채택: {names}"
    assert "world" not in tr, "추적값 단계 경계 위반"
    C.post("/genesis/trackers/accept", json={"data": None})

    # 인물: 제안
    ch = C.post("/genesis/characters", json={"request": "제안해줘"}).json()["result"]
    assert ch["characters"] and all(c.get("desire") for c in ch["characters"]), "인물 desire 누락"
    C.post("/genesis/characters/accept", json={"data": None})

    # 이벤트: 직접 달력 지정
    ev = C.post("/genesis/events", json={"request": "매 보름"}).json()["result"]
    assert ev["events"][0]["calendar"] == "매 보름", f"달력 직접 지정 실패: {ev}"
    C.post("/genesis/events/accept", json={"data": None})

    # 시작 장면: 멀티라인 + 날짜 → 확정 시 0장 생성
    op = C.post("/genesis/opening", json={
        "request": "20년 4월 3일.\n\n입학 첫날 강당에 앉아 있다.\n옆자리가 말을 건다."}).json()["result"]
    assert (op["opening"]["date"] == {"year": 20, "month": 4, "day": 3}), f"날짜 파싱 실패: {op}"
    fin = C.post("/genesis/opening/accept", json={"data": None}).json()
    assert fin["done"] and fin["message"]["chapter"] == "0장", "0장 미생성"
    assert fin["state"]["date"] == "20년 4월 3일 09시 00분", f"시작 시각(기본 09시) 미설정: {fin['state']['date']}"


# ── ② '전부 알아서' 연속 — 인물·이벤트(재량)까지 전부 생성 ([4]) ──
def _auto():
    _reset()
    r = C.post("/genesis/auto", json={"request": "통닭 세계"}).json()
    assert r["done"] and r["state"]["trackers"], "자동 생성이 세계를 못 빚음"
    assert r["state"]["characters"], "'전부 알아서'인데 인물(재량)이 미생성 — 빈손 확정과 구분 안 됨"
    assert C.get("/state").json()["started"], "자동 후 플레이 상태 아님"


# ── ⑦ 빈손 확정 3등급 — 강제/권장/재량 ([차등]) ──
def _empty_confirm_tiers():
    _reset()
    # [1] 배경 강제 — 빈손 확정 차단, '제안해줘'로는 통과
    assert C.post("/genesis/background/accept", json={"data": None}).status_code == 422, \
        "세계 배경 빈손 확정이 차단되지 않음"
    C.post("/genesis/background", json={"request": "제안해줘"})
    assert C.post("/genesis/background/accept", json={"data": None}).json()["next_stage"] == "trackers"
    # [2] 추적값 권장 — 빈손 → 경고, '그래도 진행' → 빈 배열 허용
    w = C.post("/genesis/trackers/accept", json={"data": None}).json()
    assert w.get("warn") and "순수 서사극" in w.get("message", ""), f"추적값 빈손 경고 없음: {w}"
    ok = C.post("/genesis/trackers/accept", json={"data": None, "confirm_empty": True}).json()
    assert ok["next_stage"] == "characters" and ok["result"]["trackers"] == [], "권장 빈손 진행 실패"
    # [3] 인물·이벤트 재량 — 경고 없이 빈 배열 통과
    cp = C.post("/genesis/characters/accept", json={"data": None}).json()
    assert not cp.get("warn") and cp["result"]["characters"] == [] and cp["next_stage"] == "events", \
        "인물 빈손에 경고/차단이 붙음 (재량 위반)"
    ep = C.post("/genesis/events/accept", json={"data": None}).json()
    assert not ep.get("warn") and ep["next_stage"] == "persona", "이벤트 빈손 통과 실패"
    pp = C.post("/genesis/persona/accept", json={"data": None}).json()  # 페르소나 빈손 재량
    assert not pp.get("warn") and pp["next_stage"] == "opening", "페르소나 빈손 통과 실패"
    # opening 확정 → 플레이. 빈손 인물 세계에서도 턴이 돌고, 인물은 비어 있다(서술자가 채울 몫)
    C.post("/genesis/opening", json={"request": "1년 1월 1일, 길 위에 서 있다"})
    fin = C.post("/genesis/opening/accept", json={"data": None}).json()
    assert fin["done"] and fin["state"]["characters"] == [], "빈손인데 창세가 인물을 발명함"
    t = C.post("/turn", json={"action": "걷는다"}).json()
    assert t["message"]["text"], "빈 인물 세계에서 플레이 불가"


# ── ③ 턴 → 재생성 → 되돌리기 → 수정 ──
def _play_cycle():
    _reset()
    C.post("/genesis/auto", json={"request": "통닭"})
    base = C.get("/state").json()
    n0 = len(base["messages"])

    t = C.post("/turn", json={"action": "포고를 내린다.\n\n백성을 모은다."}).json()  # 멀티라인 행동
    assert t["message"]["text"], "턴 산문 없음"
    after = C.get("/state").json()
    assert len(after["messages"]) == n0 + 1, "턴 메시지 미추가"

    rg = C.post("/turn/regenerate", json={"tone": "더 비장하게"}).json()
    assert len(C.get("/state").json()["messages"]) == n0 + 1, "재생성이 메시지를 중복 추가"
    assert rg["message"]["text"], "재생성 산문 없음"

    mid = rg["message"]["id"]
    ed = C.post("/turn/edit", json={"id": mid, "text": "직접 고쳐 쓴 산문."}).json()
    assert ed["message"]["text"] == "직접 고쳐 쓴 산문.", "수정 미반영"

    u = C.post("/undo", json={}).json()
    assert len(u["messages"]) == n0, "되돌리기가 직전 상태로 복원 못 함"
    assert u["state"]["turn"] == base["state"]["turn"], "되돌리기 후 턴 수 불일치"


# ── ⑮ 스트리밍 턴 — SSE delta(산문)가 흐르고 done(상태)로 마무리 ([3]) ──
def _turn_stream():
    _reset()
    C.post("/genesis/auto", json={"request": "통닭"})
    base = C.get("/state").json()
    n0 = len(base["messages"])
    deltas, done = [], None
    with C.stream("POST", "/turn/stream", json={"action": "백성에게 묻는다"}) as r:
        assert r.status_code == 200, "스트림 시작 실패"
        ev, data = "message", ""
        for line in r.iter_lines():
            if line.startswith("event:"):
                ev = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data = line.split(":", 1)[1].strip()
            elif line == "":                                  # 빈 줄 = 한 이벤트 끝
                if ev == "delta":
                    deltas.append(json.loads(data).get("text", ""))
                elif ev == "done":
                    done = json.loads(data)
                ev, data = "message", ""
    assert deltas, "① 산문 delta가 흐르지 않음(스트리밍 실패)"
    assert done and done["message"]["text"], "② done 이벤트(상태) 누락"
    joined = "".join(deltas)
    assert joined and joined == done["message"]["text"], "③ delta 합본이 최종 산문과 불일치"
    after = C.get("/state").json()
    assert len(after["messages"]) == n0 + 1, "④ 스트리밍 턴이 메시지로 영속 안 됨"


# ── ④ 달력 — 시작일 기준 날짜 흐름 + 이벤트 발동 ──
def _calendar_fire():
    _reset()
    C.post("/genesis/auto", json={"request": "왕국"})        # mock 이벤트 '매월 1일'
    st0 = C.get("/state").json()["state"]
    assert st0["date"] == "1년 1월 1일 09시 00분", f"기본 시작 시각 오류: {st0['date']}"
    assert "시" in st0["date"] and "분" in st0["date"], "상태 패널에 시·분 미표시 (⑥)"
    t = C.post("/turn", json={"action": "30일을 기다린다"}).json()   # +30일 → 다음달 1일
    assert t["state"]["date"] == "1년 2월 1일 09시 00분", f"날짜 미진행: {t['state']['date']}"
    assert any("[달력]" in e for e in t["message"]["events"]), f"달력 이벤트 미발동: {t['message']['events']}"


# ── ⑤ 창세 시스템 프롬프트 비노출 ──
def _no_prompt_leak():
    _reset()
    r = C.post("/genesis/background", json={"request": "통닭"})
    body = r.text
    for leak in ("당신은 텍스트 롤플레이", "genesis 도구", "규칙:", "## 현재 단계"):
        assert leak not in body, f"창세 시스템 프롬프트 노출: '{leak}'"


# ── ⑥ API 키 — 멀티 프로바이더·키 없이 차단·키 비노출 ──
def _apikey_flow():
    import json as J
    orig = W.MANAGER._sessions.get(UID)
    W.MANAGER._sessions[UID] = W.Session(False, UID)   # 키 없는 실 API 세션을 이 유저 자리에 주입
    try:
        st = C.get("/config/status").json()
        assert not st["configured"], "키 없는데 configured=true"
        assert any(p["id"] == "anthropic" for p in st["providers"]), "프로바이더 메타데이터 없음"

        assert C.post("/genesis/background", json={"request": "통닭"}).status_code == 428, \
            "키 없이 창세가 차단되지 않음"
        assert C.post("/turn", json={"action": "x"}).status_code == 428, "키 없이 플레이가 차단되지 않음"

        v = C.post("/config/verify", json={"provider": "anthropic", "api_key": "", "model": "claude-opus-4-6"}).json()
        assert v["ok"] is False and v["kind"] == "auth", f"빈 키 검증 분류 실패: {v}"

        # 멀티 프로바이더: 축별 다른 provider/model (검증 없이 구성만)
        S().configure("anthropic", "sk-test", {"narrator": "claude-sonnet-4-6"},
                      {"director": {"provider": "deepseek", "api_key": "sk-ds", "model": "deepseek-chat"}})
        cur = C.get("/config/status").json()["current"]
        assert cur["director"]["provider"] == "deepseek", "축별 다른 프로바이더 미반영"
        assert cur["narrator"]["model"] == "claude-sonnet-4-6", "축별 모델 미반영"
        assert "sk-test" not in J.dumps(cur) and "sk-ds" not in J.dumps(cur), "설정 요약에 키 노출됨"
    finally:
        if orig is not None:
            W.MANAGER._sessions[UID] = orig
        else:
            W.MANAGER._sessions.pop(UID, None)


# ── ⑧ 세이브/로드 — 다중 슬롯·산문 영속·재시작 이어하기 ──
def _save_load_slots():
    _reset()
    C.post("/genesis/auto", json={"request": "왕국"})
    C.post("/turn", json={"action": "포고를 내린다"})
    before = C.get("/state").json()
    assert before["started"] and len(before["messages"]) >= 2, "사전 캠페인 준비 실패"

    # 이름 붙여 저장 → 목록에 보임
    C.post("/save", json={"name": "내캠페인"})
    slots = C.get("/saves").json()["slots"]
    assert any(s["name"] == "내캠페인" for s in slots), f"세이브 목록에 없음: {[s['name'] for s in slots]}"

    # 다른 슬롯으로 새 캠페인 → 진행 비워짐
    C.post("/new", json={"name": "다른판"})
    assert not C.get("/state").json()["started"], "새 캠페인인데 진행이 남음"

    # 불러오기 → 상태 + 산문(messages) 복원
    lo = C.post("/load", json={"name": "내캠페인"}).json()
    assert lo["started"] and lo["slot"] == "내캠페인", "불러오기 슬롯 전환 실패"
    assert len(lo["messages"]) == len(before["messages"]), "산문(messages)이 복원 안 됨 (영속 실패)"
    assert lo["state"]["date"] == before["state"]["date"], "시계 상태 복원 실패"

    # 재시작 이어하기 — 새 Session이 기본 아닌 '내캠페인'? 기본은 web. load_into로 확인
    fresh = W.Session(True, UID)                       # 같은 유저 네임스페이스로 디스크 복원
    assert fresh.load_into("내캠페인"), "디스크 슬롯 로드 실패"
    assert fresh.started and len(fresh.messages) == len(before["messages"]), "재시작 복원 실패"

    # 삭제
    C.post("/delete", json={"name": "내캠페인"})
    assert not any(s["name"] == "내캠페인" for s in C.get("/saves").json()["slots"]), "삭제 실패"


# ── ⑨ 추적값 라벨 — 상태 패널에 등급으로 표시 ([labels]) ──
def _tracker_labels_web():
    _reset()
    C.post("/genesis/background", json={"request": "검술 학원"})
    C.post("/genesis/background/accept", json={"data": None})
    C.post("/genesis/trackers", json={"request": "능력 등급제로"})
    C.post("/genesis/trackers/accept", json={"data": None})
    C.post("/genesis/characters/accept", json={"data": None})
    C.post("/genesis/events/accept", json={"data": None})
    C.post("/genesis/opening", json={"request": "1년 1월 1일, 연무장에 선다"})
    fin = C.post("/genesis/opening/accept", json={"data": None}).json()
    tr = [t for t in fin["state"]["trackers"] if t["name"] == "능력 등급"]
    GR = {1: "E", 2: "D", 3: "C", 4: "B", 5: "A", 6: "S", 7: "SS", 8: "SSS"}
    assert tr and tr[0]["graded"] and tr[0]["display"] == GR[int(tr[0]["value"])], \
        f"패널 표시가 등급(display)으로 안 나옴/value와 불일치: {tr}"


# ── ⑩ 내부 과정 UI 비노출 — 산문+상태패널만 ([3]) ──
def _no_process_exposure():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    cli_src = (ROOT / "cli.py").read_text(encoding="utf-8")
    assert "참모" not in html and "참모" not in cli_src, "시간 추정(참모) 노출 (3-A)"
    assert "m.chapter" not in html, "메시지에 장 번호 렌더 잔존 (3-C)"
    assert "esc(m.elapsed)" not in html, "메시지에 시간 델타(+N분) 렌더 잔존 (3-B)"
    assert 'title=f"제' not in cli_src and 'title="0장"' not in cli_src, "cli 장 번호 노출 (3-C)"
    # 새 인물·장면 필드가 통합 서술자 도구·출력에 실제로 연결됐는지(치매 방어 배선)
    from engine.llm import NARRATION_TOOL
    props = NARRATION_TOOL["input_schema"]["properties"]
    assert "new_characters" in props and "scene" in props, "통합 서술자 출력에 new_characters/scene 미배선 ([1-A]·[1-C])"


# ── ⑪ 플레이어 행동 블록 + name_known 패널 마스킹 ([2]·[3]) ──
def _action_block_and_masking():
    _reset()
    C.post("/genesis/auto", json={"request": "왕국"})
    t = C.post("/turn", json={"action": "포고를 내린다"}).json()
    assert t["message"]["action"] == "포고를 내린다", "플레이어 행동이 메시지에 별도 저장 안 됨 ([2])"
    msgs = C.get("/state").json()["messages"]
    assert msgs[0]["action"] == "", "0장에 플레이어 행동 블록이 붙음 (행동 없음)"
    # name_known=false 인물은 패널에서 실명 가림 ([3])
    S().state.characters.append(
        {"name": "비밀인물", "role": "?", "name_known": False, "introduced": True})
    chars = C.get("/state").json()["state"]["characters"]
    assert any(c["name"] == "이름 미상" for c in chars), "name_known=false 인물이 패널에 실명 노출"
    assert not any(c["name"] == "비밀인물" for c in chars), "미상 인물 실명이 패널로 새어나감"
    # UI가 행동 말풍선을 렌더하는지(배선)
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert "ububble" in html and "m.action" in html, "플레이어 행동 말풍선 미배선 ([2])"


# ── ⑫ 페르소나 단계 + 추적값 active 패널 숨김 (B·A) ──
def _persona_and_active_web():
    _reset()
    # 페르소나 단계가 창세 흐름에 있고 입력 가능
    C.post("/genesis/background", json={"request": "검술 학원"}); C.post("/genesis/background/accept", json={"data": None})
    C.post("/genesis/trackers/accept", json={"data": None, "confirm_empty": True})
    C.post("/genesis/characters/accept", json={"data": None})
    C.post("/genesis/events/accept", json={"data": None})
    pr = C.post("/genesis/persona", json={"request": "변방 출신 검술 소녀"}).json()
    assert "persona" in pr["result"], "① 페르소나 단계 입력 불가 (B-2)"
    assert C.post("/genesis/persona/accept", json={"data": None}).json()["next_stage"] == "opening"
    C.post("/genesis/opening", json={"request": "1년 1월 1일, 연무장"})
    fin = C.post("/genesis/opening/accept", json={"data": None}).json()
    assert isinstance(fin["state"]["persona"], dict), "② persona 상태에 분리 저장 안 됨"
    # 비활성 추적값은 패널(state)에서 숨김
    S().state.trackers["석차"] = {"value": 0, "min": 1, "max": 100, "active": False}
    names = [t["name"] for t in C.get("/state").json()["state"]["trackers"]]
    assert "석차" not in names, "비활성 추적값이 패널에 노출 (A-1)"


# ── ⑬ 자동 새 인물 추가 토글 (창세 인물 단계) ──
def _auto_characters_web():
    _reset()
    C.post("/genesis/background", json={"request": "밀실 저택"}); C.post("/genesis/background/accept", json={"data": None})
    C.post("/genesis/trackers/accept", json={"data": None, "confirm_empty": True})
    C.post("/genesis/characters", json={"request": "제안해줘"})
    C.post("/genesis/characters/accept", json={"data": None, "auto_characters": False})  # ① 토글 OFF
    C.post("/genesis/events/accept", json={"data": None})
    C.post("/genesis/persona/accept", json={"data": None})
    C.post("/genesis/opening", json={"request": "1년 1월 1일, 응접실"})
    C.post("/genesis/opening/accept", json={"data": None})
    assert S().state.auto_characters is False, "토글 OFF가 상태에 반영 안 됨"
    # UI 배선
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert "autoChars" in html and "auto_characters" in html, "토글 UI 미배선"


# ── ⑭ 창세/플레이 분리 + "이 세계로 새로 시작" (디버깅 재사용) ──
def _world_separation_restart():
    _reset()
    S()._set_slot("디버그월드")
    C.post("/genesis/auto", json={"request": "왕국"})
    # ① 창세 데이터가 별도 파일로 자동 저장
    wf = S().save_dir / "world.json"
    assert wf.exists(), "① 창세 데이터(world.json) 자동 저장 안 됨"
    # 플레이로 상태 변화 (추적값·기억·시계)
    t = C.post("/turn", json={"action": "30일을 기다린다"}).json()
    moved = C.get("/state").json()
    base_tr = {x["name"]: x["value"] for x in moved["state"]["trackers"]}
    msgs_before = len(moved["messages"])
    assert msgs_before >= 2 and moved["state"]["date"] != "1년 1월 1일 09시 00분", "플레이 진행 전제 실패"
    # ② 이 세계로 새로 시작 — 5단계 없이 즉시, 플레이 상태만 초기화
    r = C.post("/restart", json={}).json()
    assert r["started"], "② 재시작 후 즉시 플레이 아님"
    assert len(r["messages"]) == 1 and r["messages"][0]["chapter"] == "0장", "③ 기억/메시지 초기화 안 됨"
    assert r["state"]["date"] == "1년 1월 1일 09시 00분", "③ clock이 start_date로 리셋 안 됨"
    # ⑤ trackers 정의+초기값으로 병합·리셋 (world.json 정의값과 일치)
    fresh_tr = {x["name"]: x["value"] for x in r["state"]["trackers"]}
    world = json.loads(wf.read_text(encoding="utf-8"))
    init_tr = {t["name"]: float(t.get("value", 0)) for t in world.get("trackers", [])}
    assert all(fresh_tr.get(n) == v for n, v in init_tr.items()), \
        f"⑤ 초기값 병합/리셋 실패: {fresh_tr} vs {init_tr}"
    # ④ 진행 중 창세 불변 — world.json 그대로
    assert world.get("world"), "④ 창세 데이터 손상"


# ── ⑯ 양식 v6 — 칸별 [생성하기] (lore/tone/trackers/events 구조화) ──
def _form_section_generate():
    _reset()
    r = C.post("/genesis/generate/lore", json={"request": "검술 학원"}).json()
    assert r["result"].get("lore"), f"① lore 생성 실패: {r}"
    assert "tone" not in r["result"] and "trackers" not in r["result"], "칸 경계 위반 — lore만 나와야"
    assert "tone" in C.post("/genesis/generate/tone", json={"request": "제안해줘"}).json()["result"], "② tone 생성 실패"
    tr = C.post("/genesis/generate/trackers", json={"request": "마나 평판"}).json()["result"]
    assert {t["name"] for t in tr["trackers"]} == {"마나", "평판"}, f"③ 추적값 직접 지정 미채택: {tr}"
    ev = C.post("/genesis/generate/events", json={"request": "제안해줘"}).json()["result"]["events"][0]
    assert "type" in ev and "content" in ev and "calendar" not in ev, f"④ events 구조화 출력 아님: {ev}"
    assert C.post("/genesis/generate/nope", json={"request": "x"}).status_code == 404, "⑤ 미지 칸 404 아님"


# ── ⑰ 양식 v6 — [정제하기] (lore만 ~1000자 압축) ──
def _form_refine_lore():
    _reset()
    r = C.post("/genesis/refine-lore", json={"lore": "아주 긴 세계관 " * 400}).json()
    assert len(r["lore"]) <= 1000, f"① 정제가 1000자 이하로 압축 못 함: {len(r['lore'])}"
    assert "lore" in r and "trackers" not in r, "② 정제가 lore 외 필드를 건드림(불가침 위반)"
    assert C.post("/genesis/refine-lore", json={"lore": ""}).json()["lore"] == "", "③ 빈 lore 정제 비안전"


# ── ⑱ 양식 v6 — [시작하기] (단계 스킵 → 0장, viewpoint_mode·description·tier·라벨 반영) ──
def _form_start():
    _reset()
    payload = {
        "world": {"lore": "검술 학원", "tone": "건조", "viewpoint_mode": "3p_limited"},
        "trackers": [{"name": "실력", "value": 3, "min": 1, "max": 8, "on_min": None, "on_max": None,
                      "active": True, "labels": {"1": "E", "2": "D", "3": "C", "4": "B",
                                                 "5": "A", "6": "S", "7": "SS", "8": "SSS"}}],
        "characters": [{"name": "동료", "role": "친구", "gender": "여", "disposition": "밝음",
                        "relation": "동급생", "desire": "1등", "tier": "db"}],
        "events": [{"calendar": "매월 1일", "content": "정기 시험", "activates": []}],
        "persona": {"name": "나", "gender": "남", "age": "17", "description": "변방 출신 검사"},
        "opening": {"date": {"year": 1, "month": 3, "day": 2}, "scene": "연무장에 선다"},
        "auto_characters": False}
    r = C.post("/genesis/start", json=payload).json()
    assert r["done"] and r["message"]["chapter"] == "0장", "① 0장 미생성"
    assert r["state"]["date"] == "1년 3월 2일 09시 00분", f"② 시작 날짜·시각: {r['state']['date']}"
    st = S().state
    assert st.world.get("viewpoint_mode") == "3p_limited", "③ viewpoint_mode 미반영"
    assert st.persona.get("description") == "변방 출신 검사", "④ persona.description 미반영"
    assert st.auto_characters is False, "⑤ auto_characters 미반영"
    trk = [t for t in r["state"]["trackers"] if t["name"] == "실력"][0]   # 값은 mock 변동분 무관 — 라벨 매핑만 검증
    GR = {1: "E", 2: "D", 3: "C", 4: "B", 5: "A", 6: "S", 7: "SS", 8: "SSS"}
    assert trk["graded"] and trk["display"] == GR[int(trk["value"])], f"⑥ 라벨 등급 표시 실패: {trk}"
    assert any(c["tier"] == "db" for c in r["state"]["characters"]), "⑦ tier=db 미반영"
    assert C.post("/genesis/start", json=payload).status_code == 409, "⑧ 이미 시작된 캠페인 재시작 미차단"


# ── ⑲ 양식 v6 — 시작 후 달력 발동 (프런트가 보낸 calendar 문자열이 엔진에 먹힘) ──
def _form_start_calendar():
    _reset()
    payload = {"world": {"lore": "왕국", "tone": "건조", "viewpoint_mode": "1p_present"},
               "trackers": [], "characters": [],
               "events": [{"calendar": "매월 1일", "content": "보름 의회", "activates": []}],
               "persona": {}, "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "길 위"},
               "auto_characters": True}
    assert C.post("/genesis/start", json=payload).json()["done"], "시작 실패"
    t = C.post("/turn", json={"action": "30일을 기다린다"}).json()    # +30일 → 다음달 1일
    assert t["state"]["date"] == "1년 2월 1일 09시 00분", f"날짜 미진행: {t['state']['date']}"
    assert any("[달력]" in e for e in t["message"]["events"]), f"calendar 문자열 미발동: {t['message']['events']}"


# ── ⑳ viewpoint_mode 분기 — 서술자·추출자·페르소나 키 (4곳) + 구 세이브 폴백 ──
def _viewpoint_mode_branch():
    from engine.llm import _narrator_system, _LEGACY_extractor_system as _extractor_system
    from engine.state import GameState, viewpoint_text
    w3 = {"lore": "x", "tone": "y", "viewpoint_mode": "3p_limited"}
    w1 = {"lore": "x", "tone": "y", "viewpoint_mode": "1p_present"}
    n3, n1 = _narrator_system(w3), _narrator_system(w1)
    assert "3인칭 과거형" in n3 and "플레이어(주인공)" in n3, "① narrator 3인칭 분기 실패"
    assert "1인칭 현재형" in n1 and "플레이어(나)" in n1, "② narrator 1인칭 유지 실패"
    assert "주인공" in _extractor_system(w3) and "주인공" not in _extractor_system(w1), "③ extractor 분기 실패"
    assert viewpoint_text({"lore": "x", "viewpoint": "옛 시점"}) == "옛 시점", "④ 구 세이브 viewpoint 폴백 실패"
    assert "주인공(페르소나)" in GameState(world=w3).live_snapshot(), "⑤ 3인칭 페르소나 키 실패"
    assert "나(페르소나)" in GameState(world=w1).live_snapshot(), "⑥ 1인칭 페르소나 키 실패"


# ── ㉑ 양식 v6 UI 배선 + 구 위저드 잔재 제거 ──
def _form_ui_wiring():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    for tok in ("f_lore", "genSection(", "/genesis/start", "/genesis/refine-lore", "viewpoint_mode",
                "refineLore", "3p_limited", "eventToCalendar", "collectForm", "프리셋", "validateLabels"):
        assert tok in html, f"① 양식 UI 토큰 누락: {tok}"
    for dead in ("renderProgress", "STAGE_TITLE", "genGenerate", 'bindEnter("genInput"'):
        assert dead not in html, f"② 구 위저드 JS 잔존: {dead}"


# ── ㉒ undo 스택 상한 — 장기 플레이에서 session.json 폭발 방지 (item 1) ──
def _undo_cap():
    _reset()
    C.post("/genesis/auto", json={"request": "왕국"})
    for i in range(W.UNDO_CAP + 6):                        # 상한보다 많이 진행
        C.post("/turn", json={"action": f"{i}걸음 걷는다"})
    assert len(S().undo_stack) == W.UNDO_CAP, f"undo 스택 상한 미적용: {len(S().undo_stack)}"
    assert C.post("/undo", json={}).status_code == 200, "상한 적용 후에도 undo는 동작해야"


# ── ㉓ 동시 진입 차단 — /turn 계열 lock (item 2) ──
def _turn_lock():
    _reset()
    C.post("/genesis/auto", json={"request": "왕국"})
    C.post("/turn", json={"action": "한 걸음"})            # last_turn 생성(재생성 가능 상태)
    S().turn_lock.acquire()                                # 진행 중 상황 흉내
    try:
        assert C.post("/turn", json={"action": "x"}).status_code == 409, "동시 진입이 차단되지 않음"
        assert C.post("/turn/regenerate", json={"tone": ""}).status_code == 409, "재생성 동시 진입 미차단"
    finally:
        S().turn_lock.release()
    assert C.post("/turn", json={"action": "정상"}).status_code == 200, "락 해제 후 정상 동작해야"


# ── ㉔ API 실패 시 자동 롤백 — 반쪽 턴 방지 (item 3) ──
def _auto_rollback():
    _reset()
    C.post("/genesis/auto", json={"request": "왕국"})
    base = C.get("/state").json()
    n0, turn0, undo0 = len(base["messages"]), base["state"]["turn"], len(S().undo_stack)
    orig = S().llm.narrate
    def boom(*a, **k):
        raise RuntimeError("추출 실패(테스트)")
    S().llm.narrate = boom
    try:
        r = C.post("/turn", json={"action": "포고를 내린다"})
        assert r.status_code == 502, f"실패 턴이 502로 안 옴: {r.status_code}"
    finally:
        S().llm.narrate = orig
    after = C.get("/state").json()
    assert len(after["messages"]) == n0, "롤백인데 메시지가 남음(반쪽 턴)"
    assert after["state"]["turn"] == turn0, "롤백인데 턴 수가 진행됨"
    assert len(S().undo_stack) == undo0, "롤백인데 undo 항목이 쌓임"
    assert C.post("/turn", json={"action": "정상 행동"}).status_code == 200, "롤백 후 정상 진행 불가"


# ── ㉕ 배포 보안 — 토큰 인증 + /config HTTPS 강제 (item 7) ──
def _security_guards():
    import web.server as W
    _reset()
    W.AUTH_TOKEN = "s3cret"                                # 미들웨어가 런타임에 모듈 글로벌 참조
    try:
        assert C.get("/state").status_code == 401, "토큰 없이 접근이 허용됨"
        assert C.get("/").status_code == 200, "인덱스 GET은 토큰 없이 로드돼야"
        ok = C.get("/state", headers={"Authorization": "Bearer s3cret"})
        assert ok.status_code == 200, "올바른 토큰인데 차단됨"
        assert C.get("/state", headers={"Authorization": "Bearer wrong"}).status_code == 401, "틀린 토큰 통과"
    finally:
        W.AUTH_TOKEN = ""
    W.REQUIRE_HTTPS = True                                 # 키 경로 평문 차단
    try:
        assert C.get("/config/status").status_code == 403, "HTTP에서 /config가 차단되지 않음"
        ok = C.get("/config/status", headers={"x-forwarded-proto": "https"})
        assert ok.status_code == 200, "HTTPS 헤더인데 차단됨"
        assert C.get("/state").status_code == 200, "비-키 경로는 HTTPS 강제 대상 아님"
    finally:
        W.REQUIRE_HTTPS = False


# ── ㉖ 프런트 토큰 배선 (item 7 클라이언트) ──
def _token_ui_wiring():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    for tok in ("ne_token", "authHeaders", "Authorization", "?token"):
        assert tok in html or "token" in html, f"프런트 토큰 배선 누락: {tok}"
    assert "authHeaders" in html and "ne_token" in html, "토큰 헤더/저장 배선 누락"


# ── ㉗ [3차] opening scene → 0장 직접(서술자 우회) + 장면 코드 세팅 ──
def _opening_scene_zero_web():
    SCENE = "비가 내렸다. 신헌이 고개를 숙였다."
    _reset()
    p = {"world": {"lore": "궁궐", "tone": "건조", "viewpoint_mode": "1p_present"},
         "trackers": [], "characters": [{"name": "신헌", "desire": "d", "tier": "core"}],
         "events": [], "persona": {},
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": SCENE,
                     "location": "편전", "present_characters": ["신헌"]},
         "auto_characters": True}
    r = C.post("/genesis/start", json=p).json()
    assert r["done"] and r["message"]["chapter"] == "0장", "① 0장 미생성"
    # scene이 서술자 우회로 그대로 0장 (MockLLM '[MOCK]' 마커가 안 나와야)
    assert r["message"]["text"] == SCENE and "[MOCK]" not in r["message"]["text"], \
        f"② scene이 서술자 우회로 0장 그대로 안 쓰임: {r['message']['text']}"
    st = S().state
    assert st.scene.get("location") == "편전" and "신헌" in st.scene.get("present", []), "③ 0장 장면 미세팅"
    assert next(c for c in st.characters if c["name"] == "신헌")["introduced"], "③ 시작 인물 introduced 안 됨"


# ── ㉘ 인물 호감도 state_dict 노출 + 상태 패널 '상황' 섹션 제거 ──
def _affinity_and_situation_panel():
    _reset()
    p = {"world": {"lore": "궁궐", "tone": "건조", "viewpoint_mode": "1p_present"},
         "trackers": [], "characters": [{"name": "신헌", "desire": "d", "affinity": 3,
                                         "romanceable": True, "tier": "core"}],
         "events": [], "persona": {},
         "opening": {"date": {"year": 1, "month": 1, "day": 1}, "scene": "비가 내린다",
                     "location": "편전", "present_characters": ["신헌"]},
         "auto_characters": True}
    C.post("/genesis/start", json=p)
    st = C.get("/state").json()["state"]
    sin = next(c for c in st["characters"] if c["name"] == "신헌")
    assert sin.get("affinity") == "호의", f"① state_dict 호감도 라벨(3=호의) 누락: {sin}"
    assert sin.get("romanceable") is True, "① romanceable 노출 누락"
    assert sin.get("in_romance") is False, "① 호의(연애가능이나 신뢰 이하)인데 in_romance True(💗 잘못 켜짐)"
    # 연심(5) 단계면 in_romance True
    _reset()
    p2 = {**p, "characters": [{"name": "연인", "desire": "d", "affinity": 5, "romanceable": True, "tier": "core"}],
          "opening": {**p["opening"], "present_characters": ["연인"]}}
    C.post("/genesis/start", json=p2)
    yeon = next(c for c in C.get("/state").json()["state"]["characters"] if c["name"] == "연인")
    assert yeon.get("in_romance") is True, "① 연심 단계인데 in_romance False(💗 안 켜짐)"
    # 상태 패널(index.html): '상황' 섹션(<h3>상황</h3>) 제거 + 호감도 단계·연애 UI 배선
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert "상황</h3>" not in html, "② 상태 패널에서 '상황' 섹션 미제거"
    assert "c_affinity" in html and "c_romance" in html and "💗" in html, "③ 호감도/연애 표시 배선 누락"
    assert "in_romance" in html, "③ 💗 표시 기준이 in_romance(연심·헌신 도달)이 아님"
    assert "aff_lv" in html and "refreshAffinityOptions" in html, "③ 단계 라벨 커스텀 UI 배선 누락"


# ── ㉙ 멀티테넌시 — 유저별 세션·세이브·키 격리 (클라우드 핵심 불변) ──
def _user_isolation():
    """서로 다른 신원(ne_uid 쿠키)은 서로의 상태·세이브·키를 절대 보지 못한다."""
    A = TestClient(app); A.get("/"); uid_a = A.cookies.get("ne_uid")   # 각자 다른 신원 쿠키 자동 발급
    B = TestClient(app); B.get("/"); uid_b = B.cookies.get("ne_uid")
    assert uid_a and uid_b and uid_a != uid_b, "별도 클라이언트가 같은 uid를 받음(신원 격리 실패)"
    A.post("/new", json={}); B.post("/new", json={})
    # ① 상태 격리 — alice가 창세·플레이해도 bob엔 안 샌다
    A.post("/genesis/auto", json={"request": "앨리스 왕국"})
    A.post("/turn", json={"action": "포고를 내린다"})
    sb = B.get("/state").json()
    assert not sb["started"] and sb["messages"] == [], "다른 유저에게 캠페인/메시지가 샘"
    sa = A.get("/state").json()
    assert sa["started"] and len(sa["messages"]) >= 2, "본인 진행이 유지되지 않음"
    # ② 세션 객체·세이브 루트 분리
    assert W.MANAGER.get(uid_a) is not W.MANAGER.get(uid_b), "유저별 세션 객체 미분리"
    assert W.MANAGER.get(uid_a).user_root != W.MANAGER.get(uid_b).user_root, "세이브 루트 미분리"
    # ③ 키 격리 — 키는 세션 메모리에만, 세션 간 공유되지 않는다(디스크 미저장 불변과 직결)
    al = W.Session(False, "alice_k"); al.configure("anthropic", "sk-alice", None, None)
    bo = W.Session(False, "bob_k")
    assert al.configured and not bo.configured, "한 유저의 키가 다른 세션에 누수"
    assert al.config_meta is not None and bo.config_meta is None, "키 구성 메타가 세션 간 공유됨"
    # ④ 세이브 격리 — alice의 슬롯이 bob의 목록에 안 보인다
    A.post("/save", json={"name": "앨리스세이브"})
    assert not any(s["name"] == "앨리스세이브" for s in B.get("/saves").json()["slots"]), \
        "다른 유저 세이브가 목록에 노출"


CASES = [("① 멀티라인+5단계 순차·경계", _multiline_and_stages),
         ("② 전부 알아서 연속", _auto),
         ("③ 턴·재생성·되돌리기·수정", _play_cycle),
         ("④ 달력 발동", _calendar_fire),
         ("⑤ 창세 프롬프트 비노출", _no_prompt_leak),
         ("⑥ API 키 — 멀티 프로바이더·차단·비노출", _apikey_flow),
         ("⑦ 빈손 확정 3등급 — 강제/권장/재량", _empty_confirm_tiers),
         ("⑧ 세이브/로드 — 다중 슬롯·산문 영속", _save_load_slots),
         ("⑨ 추적값 라벨 — 등급 패널 표시", _tracker_labels_web),
         ("⑩ 내부 과정 UI 비노출 ([3])", _no_process_exposure),
         ("⑪ 행동 블록 + name_known 마스킹", _action_block_and_masking),
         ("⑫ 페르소나 단계 + active 패널 숨김", _persona_and_active_web),
         ("⑬ 자동 새 인물 추가 토글", _auto_characters_web),
         ("⑭ 창세/플레이 분리 + 이 세계로 새로 시작", _world_separation_restart),
         ("⑮ 스트리밍 턴 — SSE delta·done", _turn_stream),
         ("⑯ 양식 v6 — 칸별 생성·구조화 events", _form_section_generate),
         ("⑰ 양식 v6 — 정제(lore만 ~1000자)", _form_refine_lore),
         ("⑱ 양식 v6 — 시작(스킵→0장·mode·tier·라벨)", _form_start),
         ("⑲ 양식 v6 — 시작 후 달력 발동", _form_start_calendar),
         ("⑳ viewpoint_mode 분기(4곳)+폴백", _viewpoint_mode_branch),
         ("㉑ 양식 v6 UI 배선·구 위저드 제거", _form_ui_wiring),
         ("㉒ undo 스택 상한", _undo_cap),
         ("㉓ 동시 진입 차단(lock)", _turn_lock),
         ("㉔ API 실패 자동 롤백", _auto_rollback),
         ("㉕ 배포 보안 — 토큰·HTTPS 강제", _security_guards),
         ("㉖ 프런트 토큰 배선", _token_ui_wiring),
         ("㉗ [3차] opening scene → 0장 직접(서술자 우회)", _opening_scene_zero_web),
         ("㉘ 호감도 state_dict 노출 + '상황' 패널 제거", _affinity_and_situation_panel),
         ("㉙ 멀티테넌시 — 유저별 세션·세이브·키 격리", _user_isolation)]


def test_multiline_and_stages(): _multiline_and_stages()
def test_auto(): _auto()
def test_play_cycle(): _play_cycle()
def test_calendar_fire(): _calendar_fire()
def test_no_prompt_leak(): _no_prompt_leak()
def test_apikey_flow(): _apikey_flow()
def test_empty_confirm_tiers(): _empty_confirm_tiers()
def test_save_load_slots(): _save_load_slots()
def test_tracker_labels_web(): _tracker_labels_web()
def test_no_process_exposure(): _no_process_exposure()
def test_action_block_and_masking(): _action_block_and_masking()
def test_persona_and_active_web(): _persona_and_active_web()
def test_auto_characters_web(): _auto_characters_web()
def test_world_separation_restart(): _world_separation_restart()
def test_turn_stream(): _turn_stream()
def test_form_section_generate(): _form_section_generate()
def test_form_refine_lore(): _form_refine_lore()
def test_form_start(): _form_start()
def test_form_start_calendar(): _form_start_calendar()
def test_viewpoint_mode_branch(): _viewpoint_mode_branch()
def test_form_ui_wiring(): _form_ui_wiring()
def test_undo_cap(): _undo_cap()
def test_turn_lock(): _turn_lock()
def test_auto_rollback(): _auto_rollback()
def test_security_guards(): _security_guards()
def test_token_ui_wiring(): _token_ui_wiring()
def test_opening_scene_zero_web(): _opening_scene_zero_web()
def test_affinity_and_situation_panel(): _affinity_and_situation_panel()
def test_user_isolation(): _user_isolation()


if __name__ == "__main__":
    failed = 0
    for name, fn in CASES:
        try:
            fn()
            print(f"  ✅ {name}")
        except AssertionError as e:
            failed += 1
            print(f"  ❌ {name}: {e}")
    print(f"\n{'전부 통과' if not failed else f'{failed}건 실패'} — 웹 서버 {len(CASES)}각본")
    sys.exit(1 if failed else 0)
