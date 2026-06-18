"""OpenAI 호환 어댑터 — 도구 강제 폴백 단계 검증 (item 8).

실 API 0원 — openai SDK의 클라이언트/예외를 스텁으로 갈아끼워 결정론 테스트.
검증: ① 정상 강제 호출 / ② 강제 거부 → auto 폴백(FORCE_INCOMPATIBLE 학습) /
③ 도구 자체 미지원 → JSON 모드 폴백(TOOLS_UNSUPPORTED 학습) / ④ 헬퍼 파서.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


# ── 가짜 openai 모듈 (예외 타입 + 스텁 클라이언트) ──
class _BadRequest(Exception):
    pass


def _install_fake_openai():
    m = types.ModuleType("openai")
    m.BadRequestError = _BadRequest
    m.AuthenticationError = type("AuthenticationError", (Exception,), {})
    m.PermissionDeniedError = type("PermissionDeniedError", (Exception,), {})
    m.NotFoundError = type("NotFoundError", (Exception,), {})
    m.RateLimitError = type("RateLimitError", (Exception,), {})
    m.APIStatusError = type("APIStatusError", (Exception,), {})
    m.APIConnectionError = type("APIConnectionError", (Exception,), {})
    m.OpenAI = lambda **kw: None
    sys.modules["openai"] = m
    return m


_install_fake_openai()

from engine.providers import (OpenAICompatAdapter, AxisConfig, FORCE_INCOMPATIBLE,
                              TOOLS_UNSUPPORTED, _strip_json, _safe_json,
                              _tools_unsupported, _toolchoice_unsupported)


# ── 스트림 청크 흉내 ──
class _Fn:
    def __init__(self, args): self.arguments = args
class _TC:
    def __init__(self, args): self.function = _Fn(args)
class _Delta:
    def __init__(self, content=None, tool_args=None):
        self.content = content
        self.tool_calls = [_TC(tool_args)] if tool_args is not None else None
class _Choice:
    def __init__(self, delta): self.delta = delta
class _Chunk:
    def __init__(self, choices=None, usage=None): self.choices = choices or []; self.usage = usage
class _Usage:
    prompt_tokens = 10; completion_tokens = 5
class _Msg:
    def __init__(self, content): self.message = types.SimpleNamespace(content=content)
class _Resp:
    def __init__(self, content): self.choices = [_Msg(content)]; self.usage = _Usage()


class _FakeCompletions:
    """tool_choice 종류에 따라 다른 동작 — 시나리오를 self.mode로 제어."""
    def __init__(self, mode): self.mode = mode; self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        tc = kw.get("tool_choice")
        rf = kw.get("response_format")
        if self.mode == "ok":                                  # 강제 호출 정상 — 도구 args 스트림
            if isinstance(tc, dict):
                return iter([_Chunk([_Choice(_Delta(tool_args='{"minutes": 7}'))], _Usage())])
            raise AssertionError("강제 tool_choice가 와야 함")
        if self.mode == "force_reject":                        # 강제 거부 → auto면 통과
            if isinstance(tc, dict):
                raise _BadRequest("Invalid tool_choice: this model does not allow forcing a specific function")
            return iter([_Chunk([_Choice(_Delta(tool_args='{"minutes": 9}'))], _Usage())])
        if self.mode == "no_tools":                            # 도구 자체 미지원 → JSON 모드만 통과
            if "tools" in kw:
                raise _BadRequest("This model does not support tools.")
            return _Resp('{"minutes": 11}') if rf else _Resp('```json\n{"minutes": 11}\n```')
        raise AssertionError("unknown mode")


class _FakeClient:
    def __init__(self, mode):
        self.chat = types.SimpleNamespace(completions=_FakeCompletions(mode))


def _adapter(mode):
    a = OpenAICompatAdapter()
    a._client = lambda cfg: _FakeClient(mode)                  # 실 클라이언트 우회
    return a


SYS, USER = "system", "user text"
TOOL = {"name": "extraction", "description": "d",
        "input_schema": {"type": "object", "properties": {"minutes": {"type": "integer"}}}}


def _helpers():
    assert _safe_json(_strip_json('앞 ```json\n{"a": 1}\n``` 뒤')) == {"a": 1}, "펜스 파서 실패"
    assert _safe_json(_strip_json('설명문 {"b": 2} 끝')) == {"b": 2}, "중괄호 추출 실패"
    assert _safe_json("not json") == {}, "깨진 JSON → 빈 dict"
    assert _tools_unsupported(Exception("This model does not support tools"))
    assert _toolchoice_unsupported(Exception("invalid tool_choice"))
    assert not _tools_unsupported(Exception("bad api key"))


def _normal_forced():
    a = _adapter("ok")
    cfg = AxisConfig("openai", "k", "gpt-ok-1")
    inp, u = a.call(cfg, SYS, USER, [TOOL], "extraction", 100, False)
    assert inp == {"minutes": 7}, f"강제 호출 결과 파싱 실패: {inp}"
    assert u["input"] == 10 and u["output"] == 5, "usage 미집계"


def _force_reject_falls_to_auto():
    FORCE_INCOMPATIBLE.discard("gpt-reject-1")
    a = _adapter("force_reject")
    cfg = AxisConfig("openai", "k", "gpt-reject-1")
    inp, _ = a.call(cfg, SYS, USER, [TOOL], "extraction", 100, False)
    assert inp == {"minutes": 9}, f"auto 폴백 결과 실패: {inp}"
    assert "gpt-reject-1" in FORCE_INCOMPATIBLE, "FORCE_INCOMPATIBLE 미학습"


def _no_tools_falls_to_json():
    TOOLS_UNSUPPORTED.discard("gpt-notools-1")
    a = _adapter("no_tools")
    cfg = AxisConfig("openai", "k", "gpt-notools-1")
    inp, _ = a.call(cfg, SYS, USER, [TOOL], "extraction", 100, False)
    assert inp == {"minutes": 11}, f"JSON 모드 폴백 결과 실패: {inp}"
    assert "gpt-notools-1" in TOOLS_UNSUPPORTED, "TOOLS_UNSUPPORTED 미학습"
    # 학습 후엔 곧장 JSON 모드 (도구 시도 없이)
    a2 = _adapter("no_tools")
    inp2, _ = a2.call(cfg, SYS, USER, [TOOL], "extraction", 100, False)
    assert inp2 == {"minutes": 11}, "학습 후 JSON 모드 직행 실패"


CASES = [("④ 헬퍼 파서·오류분류", _helpers),
         ("① 강제 호출 정상", _normal_forced),
         ("② 강제 거부 → auto 폴백", _force_reject_falls_to_auto),
         ("③ 도구 미지원 → JSON 모드 폴백", _no_tools_falls_to_json)]


def test_helpers(): _helpers()
def test_normal_forced(): _normal_forced()
def test_force_reject_falls_to_auto(): _force_reject_falls_to_auto()
def test_no_tools_falls_to_json(): _no_tools_falls_to_json()


if __name__ == "__main__":
    failed = 0
    for name, fn in CASES:
        try:
            fn(); print(f"  ✅ {name}")
        except AssertionError as e:
            failed += 1; print(f"  ❌ {name}: {e}")
    print(f"\n{'전부 통과' if not failed else f'{failed}건 실패'} — 프로바이더 폴백 {len(CASES)}각본")
    sys.exit(1 if failed else 0)
