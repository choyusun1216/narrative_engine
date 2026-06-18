"""델타 파이프라인 (skeleton §1) — 모델은 범주, 숫자·캡은 팩 상수.

엔진은 게이지 이름을 모른다. 팩이 정의한 이름이면 받고, 아니면 버린다(화이트리스트).
"""
from __future__ import annotations

from .state import GameState
from .world import WorldPack


def apply_deltas(state: GameState, pack: WorldPack, deltas: list[dict], log: list[str]) -> None:
    spent: dict[str, float] = {}                      # 게이지별 턴 누적 (캡)
    for d in deltas or []:
        name = d.get("gauge", "")
        sign = -1.0 if d.get("direction") == "down" else 1.0

        if name in state.gauges:
            n = sign * pack.severity.get(d.get("severity", ""), 0.0)
            room = pack.turn_cap - abs(spent.get(name, 0.0))
            n = max(-room, min(room, n))
            if n:
                spent[name] = spent.get(name, 0.0) + n
                state.gauges[name] = max(0.0, min(100.0, state.gauges[name] + n))
                log.append(f"{name} {n:+.0f}")

        elif name in state.resources:
            smap = pack.resources[name].get("severity_map",
                                            {"minor": 30, "moderate": 80, "major": 200})
            n = sign * float(smap.get(d.get("severity", ""), 0))
            if n:
                state.resources[name] += n
                log.append(f"{name} {n:+.0f}")
        # 팩에 없는 이름 → 무시 (모델이 게이지를 발명 못 함)


def convergence_tick(state: GameState, pack: WorldPack) -> None:
    """팩 선언형 수렴: target ← source (예: 정통성 ← 민심). 장르 규칙이지 엔진 규칙이 아님."""
    for c in pack.convergence:
        t, s, rate = c["target"], c["source"], float(c["rate"])
        if t in state.gauges and s in state.gauges:
            state.gauges[t] += (state.gauges[s] - state.gauges[t]) * rate
            state.gauges[t] = max(0.0, min(100.0, state.gauges[t]))
