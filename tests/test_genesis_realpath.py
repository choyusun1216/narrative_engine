"""양식 v6 — AnthropicRouted '실 경로' 도구 스키마 검증 (API 0원, 스텁 어댑터).

MockRouted는 _section_tool을 건너뛰므로 도구 스키마 버그(이중 중첩 등)를 못 잡는다.
여기서는 실제 AnthropicRouted.genesis_section/refine_lore가 만드는 도구 스키마에
스키마 적합 응답을 합성해 돌려주고, 프런트(applySection)가 기대하는 모양으로 나오는지 검증한다.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import engine.llm as L
from engine.providers import AxisConfig


def _synth(schema):
    """JSON 스키마를 따르는 최소 유효값 합성 (도구가 받을 법한 모델 응답 흉내)."""
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    if t == "string":
        return "샘플 텍스트"
    if t in ("number", "integer"):
        return 1
    if t == "boolean":
        return True
    if t == "array":
        items = schema.get("items") or {}
        return [_synth(items)] if items else []
    if t == "object":
        return {k: _synth(v) for k, v in (schema.get("properties") or {}).items()}
    return None


class _FakeAdapter:
    """도구 스키마를 받아 적합한 응답을 합성. 마지막 도구를 기록(검사용)."""
    def __init__(self):
        self.tools_seen = []

    def call(self, cfg, system, user, tools, tool_name, max_tokens, cache, web_search=False):
        self.tools_seen.append(tools[0])
        return _synth(tools[0]["input_schema"]), {}


def _routed(fake):
    L.get_adapter = lambda provider: fake               # 실 어댑터 우회
    axes = ("genesis", "narrator", "consolidator", "director", "extractor")
    return L.AnthropicRouted(configs={ax: AxisConfig("fake", "k", "m") for ax in axes})


# ── ① 칸별 생성 결과 모양 = 프런트 applySection 기대치 ──
def _section_shapes():
    orig = L.get_adapter
    fake = _FakeAdapter()
    try:
        rt = _routed(fake)
        checks = {
            "lore": lambda o: isinstance(o.get("lore"), str),          # [object Object] 아님
            "tone": lambda o: isinstance(o.get("tone"), str),
            "trackers": lambda o: isinstance(o.get("trackers"), list),
            "characters": lambda o: isinstance(o.get("characters"), list),
            "events": lambda o: isinstance(o.get("events"), list),
            "persona": lambda o: isinstance(o.get("persona"), dict),
            "opening": lambda o: isinstance(o.get("opening"), dict),
        }
        for sec, ok in checks.items():
            out = rt.genesis_section(sec, "제안해줘", {})
            assert ok(out), f"'{sec}' 칸 생성 결과 모양 불일치(도구 스키마 버그?): {out}"
        # events 구조화 필드 확인
        ev = rt.genesis_section("events", "제안", {})["events"]
        assert ev and "type" in ev[0] and "content" in ev[0], f"events 구조화 출력 아님: {ev}"
    finally:
        L.get_adapter = orig


# ── ② 도구 스키마가 이중 중첩이 아니어야 (lore/tone 회귀 가드) ──
def _no_double_nest():
    for sec in L.SECTIONS:
        t = L._section_tool(sec)
        field = t["input_schema"]["required"][0]
        inner = t["input_schema"]["properties"][field]
        assert not (inner.get("type") == "object" and field in (inner.get("properties") or {})), \
            f"'{sec}' 도구 스키마가 이중 중첩됨 — 모델이 {{{field}:{{{field}:…}}}} 반환"


# ── ③ refine_lore 실 경로 — {lore: str} ──
def _refine_shape():
    orig = L.get_adapter
    try:
        rt = _routed(_FakeAdapter())
        out = rt.refine_lore("아주 긴 세계관 " * 50)
        assert isinstance(out.get("lore"), str), f"정제 결과 모양 불일치: {out}"
    finally:
        L.get_adapter = orig


CASES = [("① 칸별 생성 결과 모양", _section_shapes),
         ("② 도구 스키마 이중중첩 가드", _no_double_nest),
         ("③ refine_lore 실 경로", _refine_shape)]


def test_section_shapes(): _section_shapes()
def test_no_double_nest(): _no_double_nest()
def test_refine_shape(): _refine_shape()


if __name__ == "__main__":
    failed = 0
    for name, fn in CASES:
        try:
            fn(); print(f"  ✅ {name}")
        except AssertionError as e:
            failed += 1; print(f"  ❌ {name}: {e}")
    print(f"\n{'전부 통과' if not failed else f'{failed}건 실패'} — 창세 실 경로 {len(CASES)}각본")
    sys.exit(1 if failed else 0)
