"""계정 인증 — 아이디·비밀번호 (SQLite, stdlib만).

이메일/SMTP 불필요. 회원가입 시 아이디+비밀번호를 받아 비밀번호는 pbkdf2 해시로 저장(평문 저장 금지).
로그인 성공 시 서버측 세션 토큰을 발급해 쿠키(ne_sess)에 담는다. DB는 영구 볼륨(SAVE_ROOT) 위.

흐름:
  register(username, password) → 신규 계정 생성 + 세션 토큰
  login(username, password)    → 검증 후 세션 토큰
  session_user(token)          → 안정적 user_id 'acct-N' (없거나 만료면 None)
  logout(token)                → 세션 삭제

비밀번호 분실 복구는 없다(이메일이 없으므로) — 관리자가 DB에서 직접 초기화.
API 키는 여기 절대 저장하지 않는다 — 계정은 '어느 세이브 네임스페이스를 보느냐'만 결정한다.
"""
from __future__ import annotations

import hmac
import re
import secrets
import sqlite3
import threading
import time
from hashlib import pbkdf2_hmac
from pathlib import Path

SESSION_TTL = 60 * 60 * 24 * 30       # 세션 30일
_PBKDF2_ITERS = 200_000               # 비밀번호 해시 반복 (느릴수록 무차별 대입 방어 ↑)
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_가-힣][A-Za-z0-9_.\-가-힣]{1,31}$")   # 2~32자
_MIN_PW = 6

_DB: Path | None = None
_LOCK = threading.Lock()              # SQLite 쓰기 직렬화 (저빈도 — 인증 경로만)


class AuthError(Exception):
    """잘못된 아이디/비번·중복 아이디 등 — 라우트가 4xx로 변환."""


def init(save_root: Path) -> None:
    """DB 경로를 SAVE_ROOT 아래로 고정하고 스키마 보장. 서버 기동 시 1회.
    구(이메일/매직링크) 스키마가 남아 있으면 재생성한다(실계정 없다는 전제)."""
    global _DB
    save_root.mkdir(parents=True, exist_ok=True)
    _DB = save_root / "auth.db"
    with _connect() as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()]
        if cols and "username" not in cols:        # 구 스키마(email 기반) → 갈아엎기
            c.executescript("DROP TABLE IF EXISTS users; DROP TABLE IF EXISTS sessions; "
                            "DROP TABLE IF EXISTS magics;")
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                pw_hash TEXT NOT NULL,
                created REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires REAL NOT NULL
            );
            """
        )


def _connect() -> sqlite3.Connection:
    if _DB is None:
        raise RuntimeError("auth.init(save_root)를 먼저 호출하세요")
    c = sqlite3.connect(_DB, timeout=10)
    c.execute("PRAGMA journal_mode=WAL")
    return c


def _hash_pw(password: str, salt: bytes | None = None) -> str:
    """pbkdf2 해시 — 'iters$salt_hex$hash_hex' 한 문자열로 자급자족 저장."""
    salt = salt or secrets.token_bytes(16)
    h = pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERS)
    return f"{_PBKDF2_ITERS}${salt.hex()}${h.hex()}"


def _verify_pw(password: str, stored: str) -> bool:
    try:
        iters, salt_hex, hash_hex = stored.split("$")
        h = pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(h.hex(), hash_hex)        # 타이밍 공격 방어
    except Exception:
        return False


def _new_session(c: sqlite3.Connection, uid: int) -> str:
    sess = secrets.token_urlsafe(32)
    now = time.time()
    c.execute("DELETE FROM sessions WHERE expires < ?", (now,))   # 만료 청소
    c.execute("INSERT INTO sessions(token, user_id, expires) VALUES(?,?,?)",
              (sess, uid, now + SESSION_TTL))
    return sess


def register(username: str, password: str) -> str:
    """신규 계정 생성 → 세션 토큰. 아이디 중복·형식 오류면 AuthError."""
    username = (username or "").strip()
    if not _USERNAME_RE.match(username):
        raise AuthError("아이디는 2~32자, 한글·영문·숫자·_.- 만 쓸 수 있어요")
    if len(password or "") < _MIN_PW:
        raise AuthError(f"비밀번호는 {_MIN_PW}자 이상이어야 해요")
    now = time.time()
    with _LOCK, _connect() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise AuthError("이미 있는 아이디예요")
        cur = c.execute("INSERT INTO users(username, pw_hash, created) VALUES(?,?,?)",
                        (username, _hash_pw(password), now))
        return _new_session(c, cur.lastrowid)


def login(username: str, password: str) -> str:
    """아이디·비번 검증 → 세션 토큰. 실패 시 AuthError(아이디 존재 여부는 노출 안 함)."""
    username = (username or "").strip()
    with _LOCK, _connect() as c:
        row = c.execute("SELECT id, pw_hash FROM users WHERE username=?", (username,)).fetchone()
        if not row or not _verify_pw(password or "", row[1]):
            raise AuthError("아이디 또는 비밀번호가 올바르지 않아요")
        return _new_session(c, row[0])


def session_user(token: str) -> str | None:
    """세션 토큰 → 안정적 user_id('acct-N'). 없거나 만료면 None."""
    if not token:
        return None
    with _connect() as c:
        row = c.execute("SELECT user_id, expires FROM sessions WHERE token=?", (token,)).fetchone()
    if not row or row[1] < time.time():
        return None
    return f"acct-{row[0]}"


def session_username(token: str) -> str | None:
    if not token:
        return None
    with _connect() as c:
        row = c.execute(
            "SELECT u.username FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token=? AND s.expires>=?", (token, time.time())).fetchone()
    return row[0] if row else None


def logout(token: str) -> None:
    if not token:
        return
    with _LOCK, _connect() as c:
        c.execute("DELETE FROM sessions WHERE token=?", (token,))
