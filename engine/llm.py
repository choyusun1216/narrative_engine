"""LLM 경계 (skeleton §3, §6) — 판정자/서술자/응고자 3칸 다이얼.

프롬프트는 엔진 골격 + 팩 텍스트(world_brief, gauge desc, style_card)로 조립.
장르가 바뀌어도 이 파일은 안 바뀐다 — 바뀌는 건 팩뿐.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .world import WorldPack

DEFAULT_JUDGE = "claude-sonnet-4-6"
DEFAULT_NARRATOR = "claude-sonnet-4-6"
DEFAULT_CONSOLIDATOR = "claude-opus-4-8"     # 위계는 판단의 무게로 (skeleton §3)


# ──────────────────────────────────────────── 출력 계약
@dataclass
class Judgement:
    deltas: list[dict] = field(default_factory=list)
    documents_proposed: list[dict] = field(default_factory=list)
    facts: list[dict] = field(default_factory=list)        # {text, player_involved}


@dataclass
class Consolidation:
    verdicts: dict[str, str] = field(default_factory=dict)  # fact_id -> promote|compress|drop
    chronicle_line: str = ""
    anchor: str = ""                                         # 정서적 닻 (면허 1개)


class LLMClient(Protocol):
    def judge(self, snapshot: str, action: str, events: list[str]) -> Judgement: ...
    def narrate(self, snapshot: str, action: str, events: list[str],
                judgement: Judgement, audit: list[str], recall: list[str]) -> str: ...
    def consolidate(self, facts: list[tuple[str, str, bool]], span: str) -> Consolidation: ...


# ──────────────────────────────────────────── 프롬프트 조립 (골격 + 팩)
def _judge_system(p: WorldPack) -> str:
    gauge_doc = "\n".join(f"- {n}: {g.get('desc', '')}" for n, g in p.gauges.items())
    res_doc = ", ".join(p.resources) or "(없음)"
    return f"""너는 참여형 소설 엔진의 판정자다. 세계: {p.world_brief}

## 분업 — 너는 판단만 한다. 산문은 쓰지 않는다.
플레이어 행동과 코드 이벤트가 세계에 무엇을 의미하는지 판단해 구조 데이터로만 제출하라.
새로운 사건을 발명하지 마라 — 입력에 없는 일은 일어나지 않았다.

## 게이지 정의 (이 이름들만 유효)
{gauge_doc}
자원(절대값): {res_doc}
{p.judge_extra}

## 심각도 — 크기는 코드가 환산한다
minor: 일상적·국지적. moderate: 분명한 전환, 눈에 띄는 사건. major: 세계를 흔드는 결정 — 한 턴에 드물어야 정상.

## facts (자기압축, 3~5줄)
이 턴에 일어난 일 중 다음 턴이 기억해야 할 사실만, 건조한 사실 문장으로. 산문체 금지.
플레이어가 직접 행하거나 언급한 일에는 player_involved=true.

## 문서
상태를 바꾸는 합의·선언은 documents_proposed로 발의만 하라. 허용 타입: {", ".join(p.doc_types)}.
서명은 플레이어가 결정한다."""


def _narrator_system(p: WorldPack) -> str:
    return f"""너는 참여형 소설의 서술자다. 세계: {p.world_brief}

## 분업 — 너는 번역만 한다
진실은 이미 확정되어 입력으로 주어진다(판정 결과·상태 변화). 너는 그것을 한 편의 章으로 직조한다.
확정 입력에 없는 중대 사실(사망·합의 성립·세력 변화)을 창조하지 마라. 이름 없는 풍경·날씨·소문은 자유다.

## 클리프행어 규칙
발의된 문서가 입력에 있으면, 그 문서의 결과를 절대 묘사하지 마라 — 서명은 이 章 뒤에 플레이어가 결정한다.
문서가 탁자에 놓이는 결정의 문턱에서 章을 끝내라.

## 회상
"회상 후보"가 입력에 있으면 자연스럽게 녹일 수 있을 때만 써라. 의무가 아니다.

## 문체
{p.style_card}
plaintext로만, 마크다운 서식 금지. {p.narrator_extra}"""


CONSOLIDATOR_SYSTEM = """너는 참여형 소설 엔진의 기억 응고자다. 주인공의 단기 기억(턴별 사실 목록)을 심사해
무엇이 영구히 기억될 가치가 있는지 선별한다.

## 판정 — 각 사실 id에 하나
- promote: 영구 기억으로 승격 (이후 모든 턴에 배달됨 — 엄격하게, 한 회 0~2개)
- compress: 연대기 한 줄에 포괄되는 것으로 충분
- drop: 잊어도 되는 디테일

## 헌법 (위반 시 코드가 거부권 행사)
1. player_involved=true 사실은 drop 불가 — 최소 compress.
2. 응고는 압축이지 부정이 아니다 — 일어난 일을 없던 일로 만들 수 없다.

## chronicle_line — 이 기간 전체를 역사책의 한 줄로 (기간 표기는 코드가 붙이니 내용만 쓰라)
건조하게, 정치·경제·인물·일상에 고르게 주의하라. 극적인 사건만 남기는 편향을 경계하라.

## anchor (선택, 최대 1개)
이 기간의 체온을 보존할 생생한 디테일·대사 한 토막. 없으면 빈 문자열."""


# ──────────────────────────────────────────── tool 스키마 (팩에서 생성)
def _judge_tool(p: WorldPack) -> dict:
    names = list(p.gauges) + list(p.resources)
    return {"name": "judgement", "description": "이번 턴의 판단을 제출한다.",
            "input_schema": {"type": "object", "properties": {
                "deltas": {"type": "array", "items": {"type": "object", "properties": {
                    "gauge": {"type": "string", "enum": names},
                    "direction": {"type": "string", "enum": ["up", "down"]},
                    "severity": {"type": "string", "enum": ["minor", "moderate", "major"]}},
                    "required": ["gauge", "direction", "severity"]}},
                "documents_proposed": {"type": "array", "items": {"type": "object", "properties": {
                    "type": {"type": "string", "enum": p.doc_types or ["문서"]},
                    "with": {"type": "string"}, "terms": {"type": "string"}},
                    "required": ["type", "terms"]}},
                "facts": {"type": "array", "minItems": 1, "maxItems": 5,
                          "items": {"type": "object", "properties": {
                              "text": {"type": "string"},
                              "player_involved": {"type": "boolean"}},
                              "required": ["text", "player_involved"]}}},
                "required": ["deltas", "facts"]}}


CONSOLIDATE_TOOL = {"name": "consolidation", "description": "기억 심사 결과를 제출한다.",
    "input_schema": {"type": "object", "properties": {
        "verdicts": {"type": "object",
                     "additionalProperties": {"type": "string", "enum": ["promote", "compress", "drop"]}},
        "chronicle_line": {"type": "string"},
        "anchor": {"type": "string"}},
        "required": ["verdicts", "chronicle_line"]}}


# ──────────────────────────────────────────── 실물
class AnthropicRouted:
    """판정/서술/응고 3칸 — 모델은 칸별 독립 다이얼 (skeleton §3)."""

    def __init__(self, pack: WorldPack, judge_model=DEFAULT_JUDGE,
                 narrator_model=DEFAULT_NARRATOR, consolidator_model=DEFAULT_CONSOLIDATOR,
                 target_tokens: int = 1100):
        import anthropic
        self.c = anthropic.Anthropic()
        self.pack = pack
        self.jm, self.nm, self.cm = judge_model, narrator_model, consolidator_model
        self.target_tokens = target_tokens
        self._hist: list[int] = []

    def _call(self, model, system, user, tools=None, tool_name=None, max_tokens=3500):
        kw = dict(model=model, max_tokens=max_tokens,
                  system=[{"type": "text", "text": system,
                           "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
                  messages=[{"role": "user", "content": user}])
        if tools:
            kw |= dict(tools=tools, tool_choice={"type": "tool", "name": tool_name})
        return self.c.messages.create(**kw)

    def judge(self, snapshot, action, events) -> Judgement:
        ev = "\n".join(f"- {e}" for e in events) if events else "(없음)"
        user = (f"## 상태 스냅샷\n{snapshot}\n\n## 플레이어 행동\n{action}\n\n"
                f"## 코드 이벤트 (이것 외의 사건 없음)\n{ev}")
        r = self._call(self.jm, _judge_system(self.pack), user,
                       tools=[_judge_tool(self.pack)], tool_name="judgement", max_tokens=1500)
        d = next((b.input for b in r.content if b.type == "tool_use"), {})
        return Judgement(d.get("deltas") or [], d.get("documents_proposed") or [],
                         d.get("facts") or [])

    def narrate(self, snapshot, action, events, judgement, audit, recall) -> str:
        ev = "\n".join(f"- {e}" for e in events) if events else "(없음)"
        docs = "\n".join(f"- [{d['type']}] {d.get('terms', '')} — 문턱에서 끝내라"
                         for d in judgement.documents_proposed) or "(없음)"
        rec = "\n".join(f"- {r}" for r in recall) or "(없음)"
        corr = self._length_correction()
        user = (f"## 상태 스냅샷\n{snapshot}\n\n## 플레이어 행동\n{action}\n\n"
                f"## 일어난 일 (확정)\n{ev}\n상태 변화: {', '.join(audit) or '없음'}\n"
                f"확정 사실: {'; '.join(f['text'] for f in judgement.facts)}\n\n"
                f"## 발의된 문서 (미확정 — 결과 묘사 금지)\n{docs}\n\n## 회상 후보 (재량)\n{rec}\n\n"
                f"## 길이\n2~3문단으로 완결하라.{corr}")
        r = self._call(self.nm, _narrator_system(self.pack), user)
        self._hist.append(r.usage.output_tokens)
        return "".join(b.text for b in r.content if b.type == "text").strip()

    def consolidate(self, facts, span) -> Consolidation:
        lines = "\n".join(f"- id={fid} [{'P' if pi else ' '}] {text}" for fid, text, pi in facts)
        user = (f"## 심사 대상 기간: {span}\n([P] = player_involved, drop 불가)\n\n"
                f"## 사실 목록\n{lines}")
        r = self._call(self.cm, CONSOLIDATOR_SYSTEM, user,
                       tools=[CONSOLIDATE_TOOL], tool_name="consolidation", max_tokens=1200)
        d = next((b.input for b in r.content if b.type == "tool_use"), {})
        return Consolidation(d.get("verdicts") or {}, d.get("chronicle_line", ""),
                             d.get("anchor", ""))

    def _length_correction(self) -> str:
        h = self._hist[-3:]
        if h and sum(h) / len(h) > self.target_tokens * 1.3:
            return " 직전 章들이 길었다. 이번엔 2문단을 넘기지 마라."
        return ""


# ──────────────────────────────────────────── Mock (배관 테스트, 비용 0)
class MockRouted:
    def __init__(self, pack: WorldPack):
        self.pack, self.n = pack, 0

    def judge(self, snapshot, action, events) -> Judgement:
        self.n += 1
        g = next(iter(self.pack.gauges))
        out = Judgement(
            deltas=[{"gauge": g, "direction": "up", "severity": "moderate"}],
            facts=[{"text": f"[T{self.n}] 플레이어: {action[:24]}", "player_involved": True},
                   {"text": f"[T{self.n}] 배경 소문이 돌았다", "player_involved": False}])
        if self.n == 2 and self.pack.doc_types:
            out.documents_proposed = [{"type": self.pack.doc_types[0],
                                       "with": "이웃 세력", "terms": "상호 불가침"}]
        return out

    def narrate(self, snapshot, action, events, judgement, audit, recall) -> str:
        tail = " 문서가 탁자에 놓였다. 펜이 잉크에 닿았다." if judgement.documents_proposed else ""
        rec = f" (회상: {recall[0][:20]}…)" if recall else ""
        return f"[MOCK 章{self.n}] '{action[:30]}'의 여파가 퍼졌다.{rec}{tail}"

    def consolidate(self, facts, span) -> Consolidation:
        v = {}
        for i, (fid, text, pi) in enumerate(facts):
            if i == 0:
                v[fid] = "promote"
            elif pi:
                v[fid] = "drop"          # 헌법 위반 고의 — 코드 거부권 테스트
            else:
                v[fid] = "drop" if i % 2 else "compress"   # 진짜 탈락 → 아카이브행
        return Consolidation(v, f"{span}: 조용한 정비의 시기", "장터에 첫눈이 내렸다")
