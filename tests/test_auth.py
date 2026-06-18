"""계정 인증 테스트 — 아이디·비밀번호 (FastAPI TestClient + SQLite 임시 + MockLLM, API 0원).

검증: 회원가입/로그인 / 세션 쿠키 / 비밀번호 해시(평문 미저장) / 중복 아이디·틀린 비번 거부 /
기기 간 세이브 동기화(같은 계정) / 계정 간 격리 / 로그아웃 후 익명 복귀 / 입력 검증 / UI 배선.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ["NE_MOCK"] = "1"                       # 서버가 MockRouted 쓰도록 (import 전에)
os.environ.setdefault("NE_SAVE_ROOT", tempfile.mkdtemp(prefix="ne_auth_"))  # 실제 saves·auth.db 격리
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
import web.server as W
from web.server import app, auth

_N = [0]


def _client() -> TestClient:
    c = TestClient(app)
    c.get("/")                                    # 익명 신원 쿠키 발급
    return c


def _uniq(prefix: str) -> str:
    _N[0] += 1
    return f"{prefix}{_N[0]}"


def _register(c: TestClient, username: str, password: str = "secret123"):
    r = c.post("/auth/register", json={"username": username, "password": password})
    assert r.status_code == 200, f"회원가입 실패: {r.status_code} {r.text}"
    assert "ne_sess" in r.headers.get("set-cookie", ""), "회원가입 후 세션 쿠키 미발급"
    return r


# ── ① 회원가입 → 로그인 상태 + 아이디 노출 ──
def _register_flow():
    c = _client()
    assert c.get("/auth/me").json()["authenticated"] is False, "가입 전인데 인증됨"
    name = _uniq("alice")
    _register(c, name)
    me = c.get("/auth/me").json()
    assert me["authenticated"] and me["username"] == name, f"가입 후 상태 오류: {me}"
    assert "password" not in str(me) and "pw" not in str(me), "응답에 비번 흔적 노출"


# ── ② 비밀번호 해시 — 평문 저장 안 함 ──
def _password_hashed():
    h = auth._hash_pw("hunter2")
    assert "hunter2" not in h, "비밀번호가 평문으로 저장됨"
    assert auth._verify_pw("hunter2", h), "올바른 비번 검증 실패"
    assert not auth._verify_pw("wrong", h), "틀린 비번이 통과됨"


# ── ③ 중복 아이디·틀린 비번·짧은 입력 거부 ──
def _validation():
    c = _client()
    name = _uniq("bob")
    _register(c, name, "goodpw1")
    # 중복 아이디
    dup = _client().post("/auth/register", json={"username": name, "password": "another1"})
    assert dup.status_code == 400, "중복 아이디가 허용됨"
    # 짧은 비번
    short = _client().post("/auth/register", json={"username": _uniq("x"), "password": "123"})
    assert short.status_code == 400, "짧은 비밀번호가 허용됨"
    # 틀린 비번 로그인
    bad = _client().post("/auth/login", json={"username": name, "password": "WRONG"})
    assert bad.status_code == 401, "틀린 비밀번호가 로그인됨"
    # 없는 아이디 로그인
    none = _client().post("/auth/login", json={"username": "no-such-user-xyz", "password": "whatever"})
    assert none.status_code == 401, "없는 아이디가 로그인됨"


# ── ④ 기기 간 세이브 동기화 — 같은 계정 = 같은 네임스페이스 ──
def _cross_device_sync():
    name = _uniq("sync"); pw = "syncpw12"
    a = _client(); _register(a, name, pw)
    a.post("/new", json={})
    a.post("/genesis/auto", json={"request": "왕국"})
    a.post("/turn", json={"action": "포고를 내린다"})
    a.post("/save", json={"name": "동기화캠페인"})

    b = _client()                                  # 다른 기기(쿠키 잼 별도)
    assert b.post("/auth/login", json={"username": name, "password": pw}).status_code == 200, "다른 기기 로그인 실패"
    slots = b.get("/saves").json()["slots"]
    assert any(s["name"] == "동기화캠페인" for s in slots), \
        f"같은 계정인데 다른 기기에서 세이브가 안 보임: {[s['name'] for s in slots]}"
    lo = b.post("/load", json={"name": "동기화캠페인"}).json()
    assert lo["started"] and len(lo["messages"]) >= 2, "다른 기기에서 세이브 복원 실패"


# ── ⑤ 계정 간 격리 — 다른 아이디는 서로의 세이브를 못 본다 ──
def _account_isolation():
    a = _client(); na = _uniq("owner"); _register(a, na)
    a.post("/new", json={}); a.post("/genesis/auto", json={"request": "비밀왕국"})
    a.post("/save", json={"name": "비밀세이브"})
    b = _client(); nb = _uniq("other"); _register(b, nb)
    assert not any(s["name"] == "비밀세이브" for s in b.get("/saves").json()["slots"]), \
        "다른 계정 세이브가 노출됨"
    ua = auth.session_user(a.cookies.get("ne_sess"))
    ub = auth.session_user(b.cookies.get("ne_sess"))
    assert ua and ub and ua != ub, "다른 아이디가 같은 계정 id를 받음"
    assert ua.startswith("acct-") and W.MANAGER.get(ua).user_root != W.MANAGER.get(ub).user_root, \
        "계정 세이브 루트 미분리"


# ── ⑥ 로그아웃 → 익명 복귀 + 익명 플레이 가능 ──
def _logout_flow():
    c = _client(); _register(c, _uniq("bye"))
    assert c.get("/auth/me").json()["authenticated"]
    assert c.post("/auth/logout", json={}).json()["ok"], "로그아웃 실패"
    assert c.get("/auth/me").json()["authenticated"] is False, "로그아웃 후에도 인증 상태"
    c.post("/new", json={})
    assert c.post("/genesis/auto", json={"request": "익명왕국"}).json()["done"], "로그아웃 후 익명 플레이 불가"


# ── ⑦ 재로그인 — 같은 계정 다시 들어가기 ──
def _relogin():
    name = _uniq("again"); pw = "relogin7"
    c = _client(); _register(c, name, pw)
    c.post("/auth/logout", json={})
    assert c.post("/auth/login", json={"username": name, "password": pw}).status_code == 200, "재로그인 실패"
    assert c.get("/auth/me").json()["username"] == name, "재로그인 후 아이디 불일치"


# ── ⑧ 프런트 로그인 UI 배선 ──
def _auth_ui_wiring():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    for tok in ("doLogin", "doRegister", "/auth/login", "/auth/register", "/auth/me",
                "loginUser", "loginPw", "회원가입"):
        assert tok in html, f"로그인 UI 배선 누락: {tok}"


CASES = [("① 회원가입 → 로그인 상태", _register_flow),
         ("② 비밀번호 해시(평문 미저장)", _password_hashed),
         ("③ 중복·틀린 비번·짧은 입력 거부", _validation),
         ("④ 기기 간 세이브 동기화", _cross_device_sync),
         ("⑤ 계정 간 격리", _account_isolation),
         ("⑥ 로그아웃 → 익명 복귀", _logout_flow),
         ("⑦ 재로그인", _relogin),
         ("⑧ 프런트 로그인 UI 배선", _auth_ui_wiring)]


def test_register_flow(): _register_flow()
def test_password_hashed(): _password_hashed()
def test_validation(): _validation()
def test_cross_device_sync(): _cross_device_sync()
def test_account_isolation(): _account_isolation()
def test_logout_flow(): _logout_flow()
def test_relogin(): _relogin()
def test_auth_ui_wiring(): _auth_ui_wiring()


if __name__ == "__main__":
    failed = 0
    for name, fn in CASES:
        try:
            fn()
            print(f"  OK  {name}")
        except AssertionError as e:
            failed += 1
            print(f"  XX  {name}: {e}")
    print(f"\n{'전부 통과' if not failed else f'{failed}건 실패'} — 계정 인증 {len(CASES)}각본")
    sys.exit(1 if failed else 0)
