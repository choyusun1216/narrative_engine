"""narrative_engine 웹 서버 — 엔진을 import해 감싸는 얇은 FastAPI 계층.

엔진 로직은 건드리지 않는다. 서버는 상태(GameState)·턴(run_turn)·창세(llm.genesis_*)·
응고(Consolidator) 호출만 중개하고, 채팅용 산문 메시지와 undo 스택만 자체 관리한다.

실행: py web/server.py [--mock] [--port 8000]
멀티테넌시: 요청마다 신원(ne_uid 쿠키)으로 자기 Session을 찾는다 — 유저별 상태·키·세이브 격리.
상태의 진실은 서버(브라우저 localStorage 금지), 단 API 키는 세션 메모리에만(디스크 저장 금지).
"""
from __future__ import annotations

import copy
import json
import os
import queue
import re
import shutil
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, HTTPException, Request, Depends
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from engine.state import GameState, clock_str, fmt_duration, display_value, is_graded
from engine.turn import run_turn, format_timing
from engine.memory import Consolidator
from engine.llm import (STAGES, STAGE_FIELD, STAGE_TIER, EMPTY_BLOCK_MSG, EMPTY_WARN_MSG,
                        stage_is_empty, AnthropicRouted, MockRouted)
from engine.providers import (PROVIDERS, AXES, AxisConfig, ProviderError,
                              build_axis_configs, verify_config)
from web import auth

WEB = Path(__file__).resolve().parent
SAVE_ROOT = Path(os.environ.get("NE_SAVE_ROOT") or (ROOT / "saves"))   # 슬롯 루트 (테스트는 env로 격리)
USER_ROOT = SAVE_ROOT / "users"                       # 유저별 네임스페이스 (saves/users/<uid>/<slot>)
UNDO_CAP = 20                                          # undo 스택 상한 — 장기 플레이 시 session.json 폭발 방지
# 무활동 세션 축출 TTL(초). 0 이하면 비활성(테스트·단일 인스턴스). 폐기돼도 다음 요청에 디스크 복원,
# 키만 브라우저가 /config로 재주입 — 그래서 키를 서버에 영속하지 않아도 끊김 없이 굴러간다.
SESSION_TTL = int(os.environ.get("NE_SESSION_TTL", "1800"))
UID_COOKIE = "ne_uid"                                  # 익명 신원 쿠키 (HttpOnly). 로그인 전 기기별 신원.
SESS_COOKIE = "ne_sess"                                # 로그인 세션 쿠키 (HttpOnly). 있으면 계정 신원이 우선.

auth.init(SAVE_ROOT)                                   # 계정 DB(auth.db)를 영구 볼륨(SAVE_ROOT) 위에 보장


def _safe_slot(name: str) -> str:
    """슬롯/유저 이름 정화 — 경로 구분자·.. 차단 (디렉터리 탈출 방지)."""
    name = (name or "").strip() or "web"
    name = re.sub(r"[^\w.\- 가-힣]", "_", name)
    return (name[:60].strip() or "web")


def _list_slots(root: Path) -> list[dict]:
    """한 유저의 세이브 슬롯 목록 + 메타 (키 없음). 최근 수정 순."""
    out: list[dict] = []
    if not root.exists():
        return out
    for d in sorted(root.iterdir()):
        if not d.is_dir():
            continue
        sj, stj = d / "session.json", d / "state.json"
        if not (sj.exists() or stj.exists()):
            continue
        m = {"name": d.name, "started": False, "turn": 0, "messages": 0,
             "title": d.name, "date": "", "updated": 0,
             "has_world": (d / "world.json").exists()}      # 창세 원본 있으면 재시작 가능
        try:
            if sj.exists():
                s = json.loads(sj.read_text(encoding="utf-8"))
                m["started"] = bool(s.get("started"))
                msgs = s.get("messages") or []
                m["messages"] = len(msgs)
                m["turn"] = msgs[-1].get("turn", 0) if msgs else 0
            if stj.exists():
                st = GameState.load(d)
                m["title"] = st.world.get("viewpoint") or d.name
                m["date"] = clock_str(st.clock)
            m["updated"] = (sj if sj.exists() else stj).stat().st_mtime
        except Exception:
            pass
        out.append(m)
    out.sort(key=lambda x: x.get("updated", 0), reverse=True)
    return out


# ──────────────────────────────────────────── 세션 (서버가 진실, 유저 단위)
class Session:
    """한 유저의 한 캠페인 상태. 엔진 객체 + 창세 누적 ctx + 채팅 메시지 + undo 스택.
    API 키는 self.llm.cfg 메모리에만 — state.json·디스크에 절대 쓰지 않는다(개인 비밀).
    세이브는 user_root(saves/users/<uid>/) 아래로 격리 — 유저 간 세이브가 섞이지 않는다."""

    def __init__(self, mock: bool, user_id: str = "local"):
        self.mock = mock
        self.user_id = _safe_slot(user_id)
        self.user_root = USER_ROOT / self.user_id          # 이 유저의 세이브 네임스페이스
        # 키 설정 (메모리 전용). mock은 키 불필요, 실 API는 /config 전까지 llm=None
        self.llm = MockRouted() if mock else None
        self.config_meta: dict | None = None    # {axis:{provider,model}} — 키는 포함 안 함
        self.turn_lock = threading.Lock()       # /turn 계열 동시 진입 차단 (세션 단위 보호)
        self.slot = "web"
        self.save_dir = self.user_root / self.slot
        self.cons = Consolidator(self.llm, self.save_dir)
        self.reset_campaign()
        self.load_into(self.slot)               # 재시작 이어하기 — 기본 슬롯이 있으면 복원

    def push_undo(self, pre: dict) -> None:
        """직전 상태를 undo 스택에 쌓되 상한(UNDO_CAP)을 넘으면 오래된 것부터 버린다."""
        self.undo_stack.append({"payload": pre, "msglen": len(self.messages)})
        if len(self.undo_stack) > UNDO_CAP:
            del self.undo_stack[:-UNDO_CAP]

    def rollback_to(self, pre: dict) -> None:
        """API 실패 시 반쪽 턴 자동 복구 — 직전 상태로 되돌리고 방금 쌓은 undo 항목을 뺀다."""
        self.state = GameState.from_payload(copy.deepcopy(pre))
        if self.undo_stack:
            self.undo_stack.pop()

    def reset_campaign(self) -> None:
        """현재 캠페인만 메모리에서 초기화 — 키 설정(self.llm)·슬롯은 유지."""
        self.state: GameState | None = None
        self.ctx: dict = {}                 # 확정된 창세 단계 누적
        self.stage_out: dict = {}           # 단계별 마지막(미확정) 산출물 — revise/accept 대상
        self.started = False
        self.messages: list[dict] = []      # {id, turn, chapter, text, minutes, elapsed, date, ...}
        self.undo_stack: list[dict] = []    # [{payload, msglen}]
        self.last_turn: dict | None = None  # 재생성용 {payload(직전 상태), action, minutes}
        self._mid = 0

    # ── 슬롯 전환 + 영속화 (다중 캠페인) ──
    def _set_slot(self, name: str) -> None:
        self.cons.join()                    # 진행 중 응고 마무리 후 슬롯 교체
        self.slot = _safe_slot(name)
        self.save_dir = self.user_root / self.slot
        self.cons = Consolidator(self.llm, self.save_dir)

    def save_world(self) -> None:
        """창세 데이터(불변 원본)를 world.json에 저장 — 같은 세계 재시작·공유용 ([1]·[2])."""
        if not self.ctx:
            return
        self.save_dir.mkdir(parents=True, exist_ok=True)
        (self.save_dir / "world.json").write_text(
            json.dumps(self.ctx, ensure_ascii=False), encoding="utf-8")

    def restart_from_world(self) -> bool:
        """저장된 창세 데이터로 새 플레이 시작 — 5단계 생략, 플레이 상태만 초기화 ([2] 디버깅 핵심).
        trackers 초기값·clock=start·기억 비움. 현재 슬롯의 world.json 사용."""
        wf = self.save_dir / "world.json"
        if not wf.exists():
            return False
        try:
            world = json.loads(wf.read_text(encoding="utf-8"))
        except Exception:
            return False
        self.reset_campaign()                              # 플레이 상태(기억·메시지·시계) 비움
        self.ctx = world                                   # 창세 원본 복원
        self.stage_out = {}
        self.finalize()                                    # from_genesis(초기값) + 0장
        return True

    def save_session(self) -> None:
        """현재 캠페인 전체를 슬롯에 영속 — 상태(state.json) + 채팅 산문·창세 진행(session.json).
        API 키는 절대 포함하지 않는다."""
        self.save_dir.mkdir(parents=True, exist_ok=True)
        if self.state is not None:
            self.state.save(self.save_dir)
        payload = {"started": self.started, "messages": self.messages, "ctx": self.ctx,
                   "stage_out": self.stage_out, "last_turn": self.last_turn,
                   "mid": self._mid, "undo_stack": self.undo_stack}
        (self.save_dir / "session.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def load_into(self, name: str) -> bool:
        """슬롯을 현재 세션으로 로드 — 상태·채팅 산문 복원. 없으면 False (키는 그대로 메모리)."""
        slot = _safe_slot(name)
        d = self.user_root / slot
        sj, stj = d / "session.json", d / "state.json"
        if not (sj.exists() or stj.exists()):
            return False
        self._set_slot(slot)
        self.reset_campaign()
        try:
            self.state = GameState.load(d) if stj.exists() else None
        except Exception:
            self.state = None
        if sj.exists():
            try:
                s = json.loads(sj.read_text(encoding="utf-8"))
            except Exception:
                s = {}
            self.messages = s.get("messages") or []
            self.ctx = s.get("ctx") or {}
            self.stage_out = s.get("stage_out") or {}
            self.last_turn = s.get("last_turn")
            self.undo_stack = (s.get("undo_stack") or [])[-UNDO_CAP:]   # 구 세이브의 비대 스택도 상한 적용
            self._mid = int(s.get("mid", len(self.messages)))
            self.started = bool(s.get("started", self.state is not None))
        else:
            self.started = self.state is not None
        return True

    def configure(self, provider: str, api_key: str, models: dict | None, axes: dict | None) -> None:
        """유저 키로 LLM 클라이언트 구성 (메모리 전용). 새 캠페인은 건드리지 않음."""
        cfgs = build_axis_configs(provider, api_key, models, axes)
        self.llm = AnthropicRouted(configs=cfgs)
        self.cons = Consolidator(self.llm, self.save_dir)
        self.config_meta = {ax: {"provider": c.provider, "model": c.model}
                            for ax, c in cfgs.items()}   # 키 제외 — 노출 금지

    @property
    def configured(self) -> bool:
        return self.mock or self.llm is not None

    # ── 채팅 메시지 ──
    def add_message(self, narrative: str, chapter: str, minutes: int,
                    events: list[str], audit: list[str], action: str = "") -> dict:
        self._mid += 1
        msg = {"id": self._mid, "turn": self.state.turn, "chapter": chapter,
               "action": action,                          # 플레이어 직전 행동 ([2]) — 0장은 빈 문자열
               "text": narrative, "minutes": minutes, "elapsed": fmt_duration(minutes),
               "date": clock_str(self.state.clock),
               "events": events, "audit": audit}
        self.messages.append(msg)
        return msg

    # ── 창세 확정 후 세계 빚기 + 0장 ──
    def finalize(self) -> dict:
        self.state = GameState.from_genesis(self.ctx)
        self.started = True
        zero = self.state.opening or "(이야기의 막이 오른다)"  # 시작 장면 산문을 서술자 우회로 그대로 0장 ([C])
        msg = self.add_message(zero, "0장", 0, [], [])
        self.save_world()                                  # 창세 직후 원본 자동 저장 ([2])
        self.save_session()
        return msg

    def next_stage(self) -> str | None:
        for s in STAGES:
            if STAGE_FIELD[s] not in self.ctx:
                return s
        return None

    def state_dict(self) -> dict | None:
        st = self.state
        if st is None:
            return None
        return {
            "date": clock_str(st.clock), "clock": st.clock,
            "day": st.days_elapsed(), "turn": st.turn, "scene": st.scene,
            "persona": st.persona,                         # 플레이어 '나' (B)
            "trackers": [{"name": n, "value": t["value"], "min": t["min"], "max": t["max"],
                          "unit": t.get("unit"),
                          "display": display_value(t), "graded": is_graded(t)}  # 표시는 display 단독
                         for n, t in st.trackers.items() if t.get("active", True)],  # 비활성 숨김 (A-[1])
            # 상황 — 장기 사실 중 type='fact'(확립된 세계 사실)만. 패널 '상황' 섹션이 읽기 전용으로 노출.
            "situation": [m["text"] for m in st.long_term()
                          if m.get("type", "fact") == "fact"][-8:],
            "characters": [{"name": (c.get("name") if c.get("name_known", True) else "이름 미상"),
                            "role": c.get("role", ""), "gender": c.get("gender"),
                            "disposition": c.get("disposition", ""), "desire": c.get("desire", ""),
                            "affinity": st.affinity_label(c),               # 호감도 단계 라벨(커스텀 라벨 반영)
                            "romanceable": bool(c.get("romanceable")),      # 연애 가능 인물
                            "in_romance": st.in_romance_stage(c),           # 연심·헌신 단계 도달(💗 표시 기준)
                            "name_known": bool(c.get("name_known", True)),
                            "introduced": bool(c.get("introduced")),
                            "tier": c.get("tier", "core"),
                            "present": st._base(c.get("name")) in st._present_set()}
                           for c in st.characters],
        }


# ──────────────────────────────────────────── 세션 매니저 (멀티테넌시)
class SessionManager:
    """유저ID → Session 사전. 요청마다 자기 세션을 찾고, 없으면 만들고, 무활동 시 축출한다.
    축출은 메모리(특히 API 키)를 비우는 것 — 디스크 세이브는 남으므로 다음 접속에 복원된다."""

    def __init__(self, mock: bool):
        self.mock = mock
        self._sessions: dict[str, Session] = {}
        self._seen: dict[str, float] = {}        # uid → 마지막 접근 시각 (TTL 축출용)
        self._lock = threading.Lock()

    def get(self, user_id: str) -> Session:
        uid = _safe_slot(user_id)
        dead: list[Session] = []
        with self._lock:
            if SESSION_TTL > 0:                  # 무활동 세션 수거 (락 안에서 목록만 뽑고 join은 밖에서)
                cutoff = time.time() - SESSION_TTL
                for u in [u for u, t in self._seen.items() if t < cutoff and u != uid]:
                    s = self._sessions.pop(u, None)
                    self._seen.pop(u, None)
                    if s is not None:
                        dead.append(s)
            sess = self._sessions.get(uid)
            if sess is None:
                sess = Session(self.mock, uid)
                self._sessions[uid] = sess
            self._seen[uid] = time.time()
        for s in dead:                           # 진행 중 응고 마무리 후 폐기 (락 밖 — 다른 유저 안 막음)
            try:
                s.cons.join()
            except Exception:
                pass
        return sess


MOCK = os.environ.get("NE_MOCK") == "1"
MANAGER = SessionManager(MOCK)

app = FastAPI(title="narrative_engine web")

# ── 배포 보안 (모두 opt-in — 미설정 시 로컬 동작 그대로) ──
import secrets
from fastapi.responses import JSONResponse

AUTH_TOKEN = os.environ.get("NE_AUTH_TOKEN", "")          # 설정 시 모든 요청에 토큰 요구 (인덱스 GET 제외)
REQUIRE_HTTPS = os.environ.get("NE_REQUIRE_HTTPS") == "1"  # 설정 시 키 경로(/config*)는 HTTPS만 허용


def get_session(request: Request) -> Session:
    """요청의 신원(ne_uid)으로 해당 유저의 세션을 돌려준다 (라우트 의존성)."""
    return MANAGER.get(getattr(request.state, "user_id", "local"))


def _request_token(request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-ne-token") or request.query_params.get("token") or ""


@app.middleware("http")
async def _identity(request, call_next):
    """신원 결정 — 유저별 세션·세이브를 가르는 열쇠.
    ① 로그인 세션(ne_sess)이 유효하면 계정의 안정적 id('acct-N') — 기기가 바뀌어도 같은 세이브.
    ② 아니면 익명 ne_uid 쿠키(없으면 발급) — 진입장벽 0(로그인 없이 바로 플레이)."""
    acct = auth.session_user(request.cookies.get(SESS_COOKIE) or "")
    if acct:
        request.state.user_id = acct
        return await call_next(request)
    uid = request.cookies.get(UID_COOKIE) or ""
    issue = not uid
    if issue:
        uid = secrets.token_urlsafe(16)
    request.state.user_id = uid
    response = await call_next(request)
    if issue:
        response.set_cookie(UID_COOKIE, uid, max_age=60 * 60 * 24 * 365,
                            httponly=True, samesite="lax", secure=REQUIRE_HTTPS)
    return response


@app.middleware("http")
async def _security(request, call_next):
    # ① 키·로그인이 오가는 경로는 평문(HTTP) 차단 — 리버스 프록시면 X-Forwarded-Proto로 판별
    if REQUIRE_HTTPS and request.url.path.startswith(("/config", "/auth")):
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        if proto != "https":
            return JSONResponse({"detail": "이 경로는 HTTPS로만 접근할 수 있습니다"}, status_code=403)
    # ② 토큰 인증 — 인덱스 GET("/")만 토큰 없이 허용(페이지가 토큰을 붙여 이후 요청)
    if AUTH_TOKEN and not (request.method == "GET" and request.url.path == "/"):
        if not secrets.compare_digest(_request_token(request), AUTH_TOKEN):
            return JSONResponse({"detail": "인증 토큰이 필요합니다"}, status_code=401)
    return await call_next(request)


# ──────────────────────────────────────────── 요청 바디
class GenReq(BaseModel):
    request: str = ""
    web_search: bool = False            # 창세 단계 웹 검색 토글 (유저 옵션, Anthropic 전용)


class ReviseReq(BaseModel):
    request: str = ""
    web_search: bool = False


class AcceptReq(BaseModel):
    data: dict | None = None            # 직접 편집값 (없으면 마지막 산출물 채택)
    confirm_empty: bool = False         # 권장 단계 빈손 경고를 본 뒤 '그래도 진행'
    auto_characters: bool | None = None  # 인물 단계 토글 — 플레이 중 새 인물 자동 추가 여부


class AutoReq(BaseModel):
    request: str = "제안해줘"
    web_search: bool = False


# ── 양식 v6 — 칸별 생성 / 정제 / 시작 ──
class SectionGenReq(BaseModel):
    request: str = ""
    context: dict | None = None         # 현재 양식(세계관 lore 등) — 칸 생성의 맥락
    web_search: bool = False


class RefineLoreReq(BaseModel):
    lore: str = ""


class StartReq(BaseModel):
    """양식 전체 → 즉시 시작(genesis 단계 스킵). 프런트가 드롭다운·라벨을 엔진 형식으로 변환해 보낸다."""
    world: dict = {}                    # {lore, tone, viewpoint_mode}
    trackers: list = []                 # {name,value,min,max,unit,active,labels?}
    characters: list = []               # {name,role,gender,disposition,relation,desire,tier}
    events: list = []                   # {calendar|condition, content, activates}  (프런트가 트리거를 변환)
    persona: dict = {}                  # {name,gender,age,description}
    opening: dict = {}                  # {date:{year,month,day}, scene}
    auto_characters: bool = True


class TurnReq(BaseModel):
    action: str


class RegenReq(BaseModel):
    tone: str = ""


class EditReq(BaseModel):
    id: int
    text: str | None = None
    trackers: dict | None = None        # {name: value} 직접 수정 (플레이어 확정 권위)


class ConfigReq(BaseModel):
    provider: str = "anthropic"
    api_key: str = ""
    models: dict | None = None          # {axis: model} — 단순 설정(축별 모델)
    axes: dict | None = None            # {axis: {provider, api_key, model}} — 축별 다른 프로바이더


class SlotReq(BaseModel):
    name: str = ""                       # 세이브 슬롯 이름


class VerifyReq(BaseModel):
    provider: str = "anthropic"
    api_key: str = ""
    model: str = ""


class AuthReq(BaseModel):
    username: str = ""
    password: str = ""


# ──────────────────────────────────────────── 라우트: 화면
@app.get("/")
def index():
    # no-cache — 프론트 수정이 항상 반영되도록(브라우저가 옛 index.html을 붙들지 않게)
    return FileResponse(str(WEB / "index.html"),
                        headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@app.get("/state")
def get_state(sess: Session = Depends(get_session)):
    return {"started": sess.started, "mock": sess.mock,
            "configured": sess.configured, "slot": sess.slot,
            "stages": list(STAGES), "next_stage": sess.next_stage(),
            "committed": [s for s in STAGES if STAGE_FIELD[s] in sess.ctx],
            "state": sess.state_dict(), "messages": sess.messages}


@app.post("/new")
def new_campaign(body: SlotReq, sess: Session = Depends(get_session)):
    """새 캠페인 — 메모리 초기화. name을 주면 그 슬롯으로 전환(빈 캠페인으로 시작)."""
    if body.name:
        sess._set_slot(body.name)
    sess.reset_campaign()
    return {"ok": True, "slot": sess.slot, "next_stage": sess.next_stage()}


# ──────────────────────────────────────────── 라우트: 세이브 슬롯 (다중 캠페인)
@app.get("/saves")
def saves_list(sess: Session = Depends(get_session)):
    return {"current": sess.slot, "slots": _list_slots(sess.user_root)}


@app.post("/save")
def save_campaign(body: SlotReq, sess: Session = Depends(get_session)):
    """현재 캠페인 저장. name을 주면 그 이름으로 저장(이후 자동저장도 그 슬롯으로)."""
    if body.name:
        sess._set_slot(body.name)
    sess.save_session()
    return {"ok": True, "slot": sess.slot, "slots": _list_slots(sess.user_root)}


@app.post("/load")
def load_campaign(body: SlotReq, sess: Session = Depends(get_session)):
    """슬롯 불러오기 — 상태·채팅 산문 복원. 키는 기기 localStorage 그대로."""
    if not sess.load_into(body.name):
        raise HTTPException(404, "그런 세이브가 없습니다")
    return {"ok": True, "slot": sess.slot, "started": sess.started,
            "state": sess.state_dict(), "messages": sess.messages,
            "next_stage": sess.next_stage()}


@app.post("/restart")
def restart_campaign(body: SlotReq, sess: Session = Depends(get_session)):
    """이 세계로 새로 시작 — 저장된 창세로 5단계 없이 즉시 재시작(플레이 상태만 초기화). 디버깅 재사용."""
    _require_config(sess)
    if body.name:
        sess._set_slot(body.name)
    if not sess.restart_from_world():
        raise HTTPException(404, "이 슬롯에 창세 데이터(world.json)가 없습니다")
    return {"ok": True, "slot": sess.slot, "started": sess.started,
            "state": sess.state_dict(), "messages": sess.messages}


@app.post("/delete")
def delete_campaign(body: SlotReq, sess: Session = Depends(get_session)):
    """슬롯 삭제 (디스크에서 제거). 현재 슬롯이면 메모리 캠페인은 남는다. 본인 네임스페이스만."""
    d = sess.user_root / _safe_slot(body.name)
    if d.is_dir() and d.parent == sess.user_root:          # 유저 루트 밖 삭제 방지
        shutil.rmtree(d, ignore_errors=True)
    return {"ok": True, "slots": _list_slots(sess.user_root)}


# ──────────────────────────────────────────── 라우트: API 키 (기기 로컬 — 서버 미저장)
@app.get("/config/status")
def config_status(sess: Session = Depends(get_session)):
    """UI용 — 프로바이더 메타데이터 + 현재 설정 요약(키는 절대 포함 안 함)."""
    return {"configured": sess.configured, "mock": sess.mock,
            "providers": PROVIDERS, "axes": list(AXES), "current": sess.config_meta}


@app.post("/config")
def set_config(body: ConfigReq, sess: Session = Depends(get_session)):
    """유저 키로 LLM 구성 — 메모리에만 보유, 디스크 저장 안 함. (mock 모드는 무시)"""
    if sess.mock:
        return {"ok": True, "configured": True, "mock": True}
    sess.configure(body.provider, body.api_key, body.models, body.axes)
    return {"ok": True, "configured": True, "current": sess.config_meta}


@app.post("/config/verify")
def verify_key(body: VerifyReq, sess: Session = Depends(get_session)):
    """가벼운 테스트 호출로 키 유효성 확인 — 실패 원인(auth/balance/provider/network) 구분."""
    if sess.mock:
        return {"ok": True, "mock": True}
    try:
        verify_config(AxisConfig(body.provider, body.api_key, body.model))
        return {"ok": True}
    except ProviderError as e:
        return {"ok": False, "kind": e.kind, "message": e.message}
    except Exception as e:
        return {"ok": False, "kind": "provider", "message": str(e)[:200]}


# ──────────────────────────────────────────── 라우트: 계정 (아이디·비밀번호)
def _auth_cookie(token: str) -> JSONResponse:
    """세션 쿠키를 담은 응답 — register/login 공용."""
    resp = JSONResponse({"ok": True})
    resp.set_cookie(SESS_COOKIE, token, max_age=auth.SESSION_TTL,
                    httponly=True, samesite="lax", secure=REQUIRE_HTTPS)
    return resp


@app.post("/auth/register")
def auth_register(body: AuthReq):
    """회원가입 — 아이디·비번으로 계정 생성 후 바로 로그인(세션 쿠키 발급)."""
    try:
        token = auth.register(body.username, body.password)
    except auth.AuthError as e:
        raise HTTPException(400, str(e))
    return _auth_cookie(token)


@app.post("/auth/login")
def auth_login(body: AuthReq):
    """로그인 — 아이디·비번 검증 후 세션 쿠키 발급."""
    try:
        token = auth.login(body.username, body.password)
    except auth.AuthError as e:
        raise HTTPException(401, str(e))
    return _auth_cookie(token)


@app.post("/auth/logout")
def auth_logout(request: Request):
    """로그아웃 — 세션 삭제 + 쿠키 제거. 이후 요청은 다시 익명 신원으로."""
    auth.logout(request.cookies.get(SESS_COOKIE) or "")
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESS_COOKIE)
    return resp


@app.get("/auth/me")
def auth_me(request: Request):
    """현재 로그인 상태 — UI 헤더 표시용 (아이디만, 세션 토큰·비번 비노출)."""
    username = auth.session_username(request.cookies.get(SESS_COOKIE) or "")
    return {"authenticated": bool(username), "username": username}


# ──────────────────────────────────────────── 라우트: 창세 (유저 주도 5단계)
def _require_config(sess: Session) -> None:
    if not sess.configured:
        raise HTTPException(428, "키를 먼저 입력하세요")


def _check_stage(sess: Session, stage: str) -> None:
    _require_config(sess)
    if stage not in STAGES:
        raise HTTPException(404, f"알 수 없는 단계: {stage}")
    if sess.started:
        raise HTTPException(409, "이미 창세가 끝난 캠페인 — /new 로 새로 시작")


@app.post("/genesis/auto")
def genesis_auto(body: AutoReq, sess: Session = Depends(get_session)):
    """'전부 알아서' — 5단계 연속 자동 실행 후 세계 완성+0장. ({stage} 라우트보다 먼저 선언)"""
    _require_config(sess)
    if sess.started:
        raise HTTPException(409, "이미 창세가 끝난 캠페인 — /new 로 새로 시작")
    sess.ctx = sess.llm.genesis(body.request or "제안해줘", web_search=body.web_search)
    msg = sess.finalize()
    return {"done": True, "message": msg, "state": sess.state_dict()}


# ── 양식 v6 라우트 ([4]·[6]·[7]) — {stage} 캐치올보다 먼저 선언 (경로 우선순위) ──
@app.post("/genesis/generate/{section}")
def genesis_generate(section: str, body: SectionGenReq, sess: Session = Depends(get_session)):
    """칸 하나만 생성([생성하기]). 세계관(lore)을 맥락으로 받아 채운다. events는 구조화 출력."""
    _require_config(sess)
    if sess.started:
        raise HTTPException(409, "이미 창세가 끝난 캠페인 — /new 로 새로 시작")
    from engine.llm import SECTIONS
    if section not in SECTIONS:
        raise HTTPException(404, f"알 수 없는 칸: {section}")
    out = sess.llm.genesis_section(section, body.request, body.context or {},
                                   web_search=body.web_search)
    return {"section": section, "result": out}


@app.post("/genesis/refine-lore")
def genesis_refine_lore(body: RefineLoreReq, sess: Session = Depends(get_session)):
    """세계관(lore)만 ~1000자로 압축([정제하기]). 나머지 칸 불가침 — lore만 반환."""
    _require_config(sess)
    return sess.llm.refine_lore(body.lore)


@app.post("/genesis/start")
def genesis_start(body: StartReq, sess: Session = Depends(get_session)):
    """양식 전체로 즉시 시작([시작하기]) — 단계 accept 스킵, from_genesis + 0장."""
    _require_config(sess)
    if sess.started:
        raise HTTPException(409, "이미 창세가 끝난 캠페인 — /new 로 새로 시작")
    sess.ctx = {"world": body.world, "trackers": body.trackers,
                "characters": body.characters, "events": body.events,
                "persona": body.persona, "opening": body.opening,
                "auto_characters": body.auto_characters}
    msg = sess.finalize()
    return {"done": True, "message": msg, "state": sess.state_dict()}


@app.post("/genesis/{stage}")
def genesis_stage(stage: str, body: GenReq, sess: Session = Depends(get_session)):
    """그 단계 산출물만 생성 (단계 경계 강제 — 엔진의 genesis_stage가 격리). [구 위저드 호환]"""
    _check_stage(sess, stage)
    out = sess.llm.genesis_stage(stage, body.request, sess.ctx, web_search=body.web_search)
    sess.stage_out[stage] = out
    return {"stage": stage, "index": STAGES.index(stage), "total": len(STAGES), "result": out}


@app.post("/genesis/{stage}/revise")
def genesis_revise(stage: str, body: ReviseReq, sess: Session = Depends(get_session)):
    """자연어 수정 — 그 단계만 재생성."""
    _check_stage(sess, stage)
    cur = sess.stage_out.get(stage) or {}
    out = sess.llm.genesis_revise(cur, body.request, stage=stage, context=sess.ctx,
                                  web_search=body.web_search)
    sess.stage_out[stage] = out
    return {"stage": stage, "result": out}


@app.post("/genesis/{stage}/accept")
def genesis_accept(stage: str, body: AcceptReq, sess: Session = Depends(get_session)):
    """확정 — 직접 편집값(data) 또는 마지막 산출물을 ctx에 커밋. 빈손 확정은 등급대로 차등 처리.
    opening이면 세계 완성+0장."""
    _check_stage(sess, stage)
    data = body.data if body.data is not None else (sess.stage_out.get(stage) or {})

    if stage != "opening" and stage_is_empty(stage, data):  # 빈손 확정 — 등급 차등 ([차등])
        tier = STAGE_TIER[stage]
        if tier == "required":                              # 강제 — 막는다 (제안해줘로는 통과)
            raise HTTPException(422, EMPTY_BLOCK_MSG[stage])
        if tier == "recommended" and not body.confirm_empty:  # 권장 — 경고 후 허용
            return {"warn": True, "stage": stage, "message": EMPTY_WARN_MSG[stage]}
        data = {STAGE_FIELD[stage]: []}                     # 재량(또는 권장 진행) — 빈 배열로 통과

    sess.ctx.update(data)
    sess.stage_out[stage] = data
    if stage == "characters" and body.auto_characters is not None:   # 인물 단계 토글 저장
        sess.ctx["auto_characters"] = bool(body.auto_characters)
    if stage == "opening":
        msg = sess.finalize()
        return {"done": True, "message": msg, "state": sess.state_dict()}
    return {"accepted": stage, "next_stage": sess.next_stage(), "result": data}


# ──────────────────────────────────────────── 라우트: 플레이
def _require_play(sess: Session) -> None:
    _require_config(sess)
    if not sess.started or sess.state is None:
        raise HTTPException(409, "아직 창세가 끝나지 않음")


@app.post("/turn")
def turn(body: TurnReq, sess: Session = Depends(get_session)):
    """행동 → 연출(발산) → 통합(거르기+시간+산문) → 달력 이벤트(다음 턴) → 산문+변경상태."""
    _require_play(sess)
    if not sess.turn_lock.acquire(blocking=False):         # 동시 진입 차단 (이중 제출 등)
        raise HTTPException(409, "이미 처리 중인 턴이 있습니다 — 잠시 후 다시 시도하세요")
    try:
        st = sess.state
        pre = copy.deepcopy(st.to_payload())
        sess.push_undo(pre)
        try:
            r = run_turn(st, sess.llm, sess.cons, body.action)   # 연출→조율→서술 (내부)
        except Exception as e:                              # 추출(Haiku) 실패 등 반쪽 턴 → 자동 롤백
            sess.rollback_to(pre)
            raise HTTPException(502, f"턴 처리 실패 — 상태를 직전으로 되돌렸습니다: {str(e)[:200]}")
        sess.last_turn = {"payload": pre, "action": body.action, "minutes": r.minutes_elapsed}
        msg = sess.add_message(r.narrative, f"제{st.turn}장", r.minutes_elapsed,
                               r.events, r.audit, action=body.action)
        _t = time.perf_counter()
        sess.save_session()
        r.timing["state_save"] = round((time.perf_counter() - _t) * 1000)
        print(format_timing(st.turn, r.timing), flush=True)    # 서버 콘솔 로그
        return {"message": msg, "state": sess.state_dict(),
                "game_over": r.game_over, "timing": r.timing}
    finally:
        sess.turn_lock.release()


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/turn/stream")
def turn_stream(body: TurnReq, sess: Session = Depends(get_session)):
    """스트리밍 턴 ([3]) — 통합자 산문을 SSE delta로 흘리고, 끝에 done(상태·시간) 1회.
    체감: TTFT~1초에 첫 문장이 뜨고 산문이 흐르는 동안 나머지 생성. 상태 패널은 done 후 갱신."""
    _require_play(sess)
    if not sess.turn_lock.acquire(blocking=False):         # 동시 진입 차단 (스트림 전 구간 점유 — gen finally에서 해제)
        raise HTTPException(409, "이미 처리 중인 턴이 있습니다 — 잠시 후 다시 시도하세요")
    st = sess.state
    pre = copy.deepcopy(st.to_payload())
    sess.push_undo(pre)
    q: queue.Queue = queue.Queue()
    box: dict = {}

    def worker():                                          # run_turn은 동기 — 워커 스레드에서 돌리고 큐로 흘린다
        try:
            box["r"] = run_turn(st, sess.llm, sess.cons, body.action,
                                on_text=lambda c: q.put(("delta", c)))
        except Exception as e:                             # 산문 일부가 이미 갔어도 error로 마무리
            box["err"] = str(e)
        finally:
            q.put(("end", None))

    threading.Thread(target=worker, daemon=True).start()

    def gen():
        try:
            while True:
                kind, val = q.get()
                if kind == "end":
                    break
                yield _sse("delta", {"text": val})
            if "err" in box:                               # 추출 실패 등 → 자동 롤백 + 안내(반쪽 턴 방지)
                sess.rollback_to(pre)
                sess.save_session()
                yield _sse("error", {"message": f"턴 처리 실패 — 상태를 직전으로 되돌렸습니다: {box['err'][:200]}",
                                     "rolled_back": True})
                return
            r = box["r"]                                   # 워커 완료 — 이제 상태 확정·저장 (경합 없음)
            sess.last_turn = {"payload": pre, "action": body.action, "minutes": r.minutes_elapsed}
            msg = sess.add_message(r.narrative, f"제{st.turn}장", r.minutes_elapsed,
                                   r.events, r.audit, action=body.action)
            sess.save_session()
            print(format_timing(st.turn, r.timing), flush=True)
            yield _sse("done", {"message": msg, "state": sess.state_dict(),
                                "game_over": r.game_over, "timing": r.timing})
        finally:
            sess.turn_lock.release()                       # 스트림 종료(정상·에러·연결 끊김) 시 항상 해제

    # X-Accel-Buffering: no — 리버스 프록시(nginx 등)의 SSE 버퍼링 방지(산문이 뭉쳐 나오지 않게)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})


@app.post("/turn/regenerate")
def regenerate(body: RegenReq, sess: Session = Depends(get_session)):
    """마지막 턴 서술자 재호출 — 직전 상태로 되감고 같은 행동 재실행(선택적 톤 지시)."""
    _require_play(sess)
    lt = sess.last_turn
    if not lt:
        raise HTTPException(400, "재생성할 직전 턴이 없음")
    if not sess.turn_lock.acquire(blocking=False):
        raise HTTPException(409, "이미 처리 중인 턴이 있습니다 — 잠시 후 다시 시도하세요")
    try:
        sess.state = GameState.from_payload(copy.deepcopy(lt["payload"]))
        st = sess.state
        action = lt["action"]
        if body.tone.strip():
            action = f"{action}\n\n(같은 장면을 다시 써라 — 이런 톤으로: {body.tone.strip()})"
        try:
            r = run_turn(st, sess.llm, sess.cons, action, lt["minutes"])
        except Exception as e:                              # 재생성 실패 → 되감은 직전 상태 유지(반쪽 방지)
            sess.state = GameState.from_payload(copy.deepcopy(lt["payload"]))
            raise HTTPException(502, f"재생성 실패 — 상태를 직전으로 되돌렸습니다: {str(e)[:200]}")
        if sess.messages:
            sess.messages.pop()
        msg = sess.add_message(r.narrative, f"제{st.turn}장", r.minutes_elapsed,
                               r.events, r.audit, action=lt["action"])
        sess.last_turn = {"payload": lt["payload"], "action": lt["action"], "minutes": lt["minutes"]}
        sess.save_session()
        return {"message": msg, "state": sess.state_dict()}
    finally:
        sess.turn_lock.release()


@app.post("/turn/edit")
def edit_turn(body: EditReq, sess: Session = Depends(get_session)):
    """특정 턴 산문 직접 수정 + (선택) 추적값 직접 지정(플레이어 확정 권위)."""
    _require_play(sess)
    msg = next((m for m in sess.messages if m["id"] == body.id), None)
    if msg is None:
        raise HTTPException(404, "해당 메시지 없음")
    if body.text is not None:
        msg["text"] = body.text
    if body.trackers:
        for name, val in body.trackers.items():
            if name in sess.state.trackers:
                sess.state.trackers[name]["value"] = float(val)
    sess.save_session()
    return {"message": msg, "state": sess.state_dict()}


@app.post("/undo")
def undo(sess: Session = Depends(get_session)):
    """직전 상태로 롤백 — 마지막 턴 이전 스냅샷 복원."""
    _require_play(sess)
    if not sess.undo_stack:
        raise HTTPException(400, "되돌릴 이력이 없음")
    snap = sess.undo_stack.pop()
    sess.state = GameState.from_payload(copy.deepcopy(snap["payload"]))
    sess.messages = sess.messages[:snap["msglen"]]
    sess.last_turn = None
    sess.save_session()
    return {"state": sess.state_dict(), "messages": sess.messages}


# ──────────────────────────────────────────── 실행 포장
def _lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main() -> None:
    import uvicorn
    args = sys.argv[1:]
    if "--mock" in args:
        os.environ["NE_MOCK"] = "1"
        global MANAGER
        MANAGER = SessionManager(True)
    port = int(args[args.index("--port") + 1]) if "--port" in args else 8000
    # 바인딩: 기본은 LAN 공유(폰 접속) 0.0.0.0. 배포·민감 시 --localhost(또는 NE_HOST)로 127.0.0.1만.
    host = os.environ.get("NE_HOST") or ("127.0.0.1" if "--localhost" in args else "0.0.0.0")
    ip = _lan_ip()
    print("\n" + "=" * 56)
    print("  narrative_engine 웹 — 브라우저가 자동으로 열립니다")
    print(f"  이 PC:     http://127.0.0.1:{port}")
    if host == "0.0.0.0":
        print(f"  같은 와이파이의 폰에서:  http://{ip}:{port}")
    else:
        print(f"  바인딩: {host} (로컬 전용 — 외부 접속 차단)")
    print(f"  모드: {'MOCK (비용 0)' if MANAGER.mock else '실 API'}")
    if AUTH_TOKEN:
        print("  🔒 토큰 인증 ON (NE_AUTH_TOKEN) — 접속: ?token=<토큰>")
    if REQUIRE_HTTPS:
        print("  🔒 /config HTTPS 강제 ON (NE_REQUIRE_HTTPS)")
    print("  종료: 이 창에서 Ctrl+C")
    print("=" * 56 + "\n")
    threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
