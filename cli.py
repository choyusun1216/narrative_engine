"""GENESIS 터미널 껍데기 — 세계 입력 → 창세 → (수정) → 턴 루프.

실행:
    py cli.py                       # 진짜 API — 세계를 입력하면 창세가 펼친다
    py cli.py --mock                # 배관 테스트 (비용 0)
    py cli.py --save mygame         # 저장 슬롯 (이어하기 자동)
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt, Confirm

from engine.state import GameState, clock_str, fmt_duration, display_value, is_graded
from engine.turn import run_turn, format_timing
from engine.memory import Consolidator
from engine.llm import AnthropicRouted, MockRouted, PRICES

console = Console()


def manuscript_append(save_dir: Path, text: str) -> None:
    """원고 — 플레이어용 산출물. append-only, UTF-8. 모델 입력엔 절대 안 들어간다."""
    save_dir.mkdir(parents=True, exist_ok=True)
    with open(save_dir / "manuscript.md", "a", encoding="utf-8") as f:
        f.write(text)


def _usd(rows: list[dict]) -> float:
    tot = 0.0
    for r in rows:
        pin, pout = PRICES.get(r["모델"], (0.0, 0.0))
        tot += (r["입력"] * pin + r["캐시쓰기"] * pin * 2.0
                + r["캐시읽기"] * pin * 0.1 + r["출력"] * pout) / 1e6
    return tot


def drain_usage(llm, save_dir: Path, turn: int) -> list[dict]:
    rows = list(getattr(llm, "usage", []) or [])
    if not rows:
        return []
    llm.usage.clear()
    import json, time
    save_dir.mkdir(parents=True, exist_ok=True)
    with open(save_dir / "usage.jsonl", "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({"턴": turn, "시각": time.strftime("%Y-%m-%d %H:%M:%S"),
                                **r, "$": round(_usd([r]), 5)}, ensure_ascii=False) + "\n")
    return rows


def draw(state: GameState) -> None:
    """상태 패널 — 추적값·인물·끓는 긴장."""
    from rich.table import Table
    t = Table.grid(padding=(0, 2))
    for n, tr in state.trackers.items():
        if not tr.get("active", True):                     # 비활성(서사 조건부) 추적값은 숨김 (A-[1])
            continue
        if is_graded(tr):                                  # 등급제는 라벨 단독
            t.add_row(f"[bold]{n}[/]", display_value(tr))
        else:
            hi = tr.get("max")
            rng = f" / {hi:.0f}" if hi is not None else ""
            t.add_row(f"[bold]{n}[/]", f"{display_value(tr)}{rng}")
    intro = [c for c in state.characters if c.get("introduced")]
    if intro:
        t.add_row("[dim]인물[/]", "[dim]" + " · ".join(c["name"] for c in intro) + "[/]")
    console.print(Panel(t, title=f"{state.world.get('viewpoint', '세계')} · "
                                 f"{clock_str(state.clock)} · 턴 {state.turn}",
                        border_style="dim"))


def _show_stage(stage: str, data: dict) -> None:
    """단계 산출물 표시 — tone은 라벨 없는 도입부, 나머지는 라벨."""
    if stage == "background":
        w = data.get("world", {})
        body = (f"[dim]사실[/] {w.get('lore', '')}\n\n"
                f"[dim]문체[/] [italic]{w.get('tone', '')}[/]\n"
                f"[dim]시점[/] {w.get('viewpoint', '')}")
        title = "🌍 1. 세계 배경"
    elif stage == "trackers":
        rows = []
        for t in data.get("trackers", []):
            if is_graded(t):                               # 등급제 — 현재 라벨 + 범위
                labels = t["labels"]
                lo = labels.get(str(int(t["min"]))) if t.get("min") is not None else None
                hi = labels.get(str(int(t["max"]))) if t.get("max") is not None else None
                rng = f" ({lo}~{hi})" if lo and hi else ""
                rows.append(f"  • {t['name']}: {display_value(t)}{rng} 등급제")
            else:
                rows.append(f"  • {t['name']} ({display_value(t)}"
                            + (f"/{t['max']:.0f}" if t.get('max') is not None else "") + ")"
                            + (" [dim](나중에 시작)[/]" if t.get("active") is False else "")
                            + (f" — 바닥: {t['on_min']}" if t.get('on_min') else ""))
        body = "\n".join(rows) or "(추적값 없음 — 순수 대화형)"
        title = "📊 2. 추적값"
    elif stage == "characters":
        body = "\n".join(f"  • [bold]{c['name']}[/] ({c.get('role', '')}) — {c.get('disposition', '')}"
                         f"\n      욕망: {c.get('desire', '')}"
                         for c in data.get("characters", [])) or "(인물 없음)"
        title = "👥 3. 인물"
    elif stage == "events":
        body = "\n".join(f"  • [bold]{e.get('calendar', '')}[/] — {e.get('content', '')}"
                         + (f"  → 활성화: {', '.join(e['activates'])}" if e.get("activates") else "")
                         for e in data.get("events", [])) or "(달력 사건 없음)"
        title = "🔁 4. 달력 이벤트"
    elif stage == "persona":
        p = data.get("persona", {})
        rows = [f"  • {k}: {v}" for k, v in p.items() if v]
        body = "\n".join(rows) or "(페르소나 미입력 — 플레이 중 자연히 드러남)"
        title = "🧑 5. 나 (페르소나)"
    else:
        op = data.get("opening", {})
        dt = op.get("date", {})
        body = (f"[bold]{dt.get('year', '?')}년 {dt.get('month', '?')}월 {dt.get('day', '?')}일[/]\n\n"
                f"{op.get('scene', '')}")
        title = "🎬 6. 시작 장면"
    console.print(Panel(body, title=title, border_style="magenta", padding=(1, 2)))


# 유저 주도 4단계 ([2]) — 각 단계는 유저에게 먼저 묻는다. 직접 정하거나 '제안해줘'로 맡긴다.
_STAGE_ASK = {
    "background": "[bold green]어떤 세계인가요?[/] [dim](직접 묘사하거나 '제안해줘')[/]",
    "trackers": "[bold green]추적할 값이 있나요?[/] [dim](예: 마나, 평판 — 직접 적거나 '제안해줘', 없으면 '없음')[/]",
    "characters": "[bold green]어떤 인물이 등장하나요?[/] [dim](이름·성향을 적거나 '제안해줘')[/]",
    "events": "[bold green]달력에 박을 주기 사건이 있나요?[/] [dim](예: '매년 입학식', '매 보름' — 또는 '제안해줘'/'없음')[/]",
    "persona": ("[bold green]당신(\"나\")은 누구인가요?[/] [dim](이름·성별·나이·성격 등 — 멀티라인, "
                "빈손/'제안해줘' 가능)[/]"),
    "opening": ("[bold green]시작 장면은?[/] [dim](언제·어디서 무엇을 하는 중인지, 막 일어나려는 정황까지 "
                "한 문단. 예: '20XX년 4월 3일, 입학 첫날 강당에 앉아 있다. 옆자리가 말을 건다.' "
                "— 또는 '알아서 만들어줘')[/]"),
}
_QUICK_KEYS = ("전부 알아서", "다 만들어", "전부 만들어", "알아서 다", "한 번에 다")


def create_world(llm, save_dir: Path) -> GameState:
    """유저 주도 순차 창세 ([2]) — 배경→추적값→인물→이벤트. 단계마다 유저가 먼저 정하거나 맡긴다.
    모델은 그 단계 산출물만 처리한 뒤 멈춘다. '전부 알아서 만들어줘'일 때만 4단계 연속 자동 실행."""
    console.print(Panel.fit("세계를 한 단계씩 함께 빚습니다 — 배경 → 추적값 → 인물 → 이벤트.\n"
                            "[dim]각 단계에서 직접 정하거나 '제안해줘'로 맡기면 됩니다. "
                            "한 번에 끝내려면 '전부 알아서 만들어줘'.[/]", border_style="green"))
    from engine.llm import (STAGES, STAGE_TIER, STAGE_FIELD, stage_is_empty,
                            EMPTY_BLOCK_MSG, EMPTY_WARN_MSG)
    ctx: dict = {}

    first = Prompt.ask(_STAGE_ASK["background"], default="제안해줘")
    if any(k in first for k in _QUICK_KEYS):                # 빠른 경로 — 명시할 때만 연속 자동
        with console.status("[dim]다섯 단계를 연속으로 빚는 중...[/]"):
            ctx = llm.genesis(first)
        for stage in STAGES:
            _show_stage(stage, ctx)
    else:
        for i, stage in enumerate(STAGES):                  # 단계별 유저 주도
            req = first if i == 0 else Prompt.ask(_STAGE_ASK[stage], default="제안해줘")
            with console.status(f"[dim]{stage} 단계를 처리하는 중...[/]"):
                d = llm.genesis_stage(stage, req, ctx)
            while True:                                     # 확정 / 자연어 수정
                _show_stage(stage, {**ctx, **d})
                ans = Prompt.ask("[cyan]확정(y) / 자연어로 수정[/]", default="y")
                if ans.strip().lower() not in ("y", "yes", ""):
                    with console.status("[dim]이 단계를 고치는 중...[/]"):
                        d = llm.genesis_revise(d, ans.strip(), stage=stage, context=ctx)
                    continue
                if stage_is_empty(stage, d):                # 빈손 확정 — 등급 차등 ([차등])
                    tier = STAGE_TIER[stage]
                    if tier == "required":                  # 강제 — 막는다 (제안해줘로는 통과)
                        console.print(f"[yellow]{EMPTY_BLOCK_MSG[stage]}[/]")
                        req = Prompt.ask(_STAGE_ASK[stage], default="제안해줘")
                        with console.status(f"[dim]{stage} 단계를 처리하는 중...[/]"):
                            d = llm.genesis_stage(stage, req, ctx)
                        continue
                    if tier == "recommended":               # 권장 — 경고 후 허용
                        if not Confirm.ask(f"[yellow]{EMPTY_WARN_MSG[stage]}[/]", default=False):
                            req = Prompt.ask(_STAGE_ASK[stage], default="제안해줘")
                            with console.status(f"[dim]{stage} 단계를 처리하는 중...[/]"):
                                d = llm.genesis_stage(stage, req, ctx)
                            continue
                    d = {STAGE_FIELD[stage]: []}            # 재량/권장 진행 — 빈 배열로 통과
                break
            ctx.update(d)
            if stage == "characters":                       # 자동 새 인물 추가 토글 (기본 ON)
                ctx["auto_characters"] = Confirm.ask(
                    "[cyan]플레이 중 새 인물이 자연히 등장하게 할까요?[/] "
                    "[dim](끄면 지금 인물로 고정 — 밀실·추리극)[/]", default=True)

    state = GameState.from_genesis(ctx)
    w = state.world
    manuscript_append(save_dir, f"# {w.get('viewpoint', '세계')}\n\n_{w.get('tone', '')}_\n\n")
    return state


def main() -> None:
    args = sys.argv[1:]
    mock = "--mock" in args

    def opt(name, default):
        return args[args.index(name) + 1] if name in args else default

    slot = opt("--save", "default")
    from engine.llm import (DEFAULT_GENESIS, DEFAULT_NARRATOR,
                            DEFAULT_CONSOLIDATOR, DEFAULT_DIRECTOR, DEFAULT_EXTRACTOR)
    llm = MockRouted() if mock else AnthropicRouted(
        genesis_model=opt("--genesis", DEFAULT_GENESIS),
        narrator_model=opt("--narrator", DEFAULT_NARRATOR),
        consolidator_model=opt("--consolidator", DEFAULT_CONSOLIDATOR),
        director_model=opt("--director", DEFAULT_DIRECTOR),
        extractor_model=opt("--extractor", DEFAULT_EXTRACTOR))

    save_dir = Path("saves") / slot
    fresh_start = not (save_dir / "state.json").exists()
    if not fresh_start:                                    # 구 엔진 세이브는 GENESIS와 호환 안 됨
        try:
            ok = GameState.load(save_dir).is_genesis_world()
        except Exception:
            ok = False
        if not ok:
            console.print(f"[yellow]'{slot}'은 구 엔진(또는 손상) 세이브 — GENESIS 세계로 새로 시작합니다."
                          f"\n(다른 슬롯을 쓰려면 --save 이름)[/]")
            fresh_start = True
    cons = Consolidator(llm, save_dir)
    session_usage: list[dict] = []

    if not mock:
        console.print(f"[dim]모델 — 창세: {opt('--genesis', DEFAULT_GENESIS)} / "
                      f"연출: {opt('--director', DEFAULT_DIRECTOR)} / "
                      f"서술: {opt('--narrator', DEFAULT_NARRATOR)} / "
                      f"추출: {opt('--extractor', DEFAULT_EXTRACTOR)} / "
                      f"응고: {opt('--consolidator', DEFAULT_CONSOLIDATOR)}[/]")

    if fresh_start:
        state = create_world(llm, save_dir)
        # 0장 — 유저가 깐 시작 장면([C])을 서술자 우회로 그대로 연다 (창세 단계에서 이미 확정된 산문)
        zero = state.opening or "(이야기의 막이 오른다)"
        console.print(Panel(zero, border_style="magenta", padding=(1, 2)))
        manuscript_append(save_dir, f"## 0장\n\n{zero}\n\n")
        state.save(save_dir)
    else:
        state = GameState.load(save_dir)
        console.print(f"[dim]세이브 '{slot}' 이어하기 (턴 {state.turn})[/]")
        para = ""
        ms = save_dir / "manuscript.md"
        if ms.exists():
            paras = [p for p in ms.read_text(encoding="utf-8").split("\n\n") if p.strip()
                     and not p.startswith(("#", "_"))]
            para = paras[-1] if paras else ""
        if para:
            console.print(Panel(para, title="─── 지난 이야기 ───", border_style="dim", padding=(1, 2)))

    session_usage += drain_usage(llm, save_dir, state.turn)
    console.print(Panel.fit("행동을 문장으로 입력하라. [dim]명령: 기억 · 기억 은퇴목록 · 기억 점검 · "
                            "인물 · 비용 / 종료: quit (자동 저장)[/]", border_style="green"))

    while True:
        draw(state)
        action = Prompt.ask("[bold green]행동[/]")
        cmd = action.strip()
        if cmd.lower() in ("quit", "exit", "q"):
            break
        if cmd in ("기억", "연대기"):                       # 장기 사실 (type별) + 연대기
            lt = state.long_term()
            by_type: dict[str, list[str]] = {}
            for m in lt:
                by_type.setdefault(m.get("type", "fact"), []).append(
                    m["text"] + (f" [dim]⚠{m['flagged']}[/]" if m.get("flagged") else ""))
            body = "\n".join(f"[bold]{t}[/]\n" + "\n".join(f"  • {x}" for x in xs)
                             for t, xs in by_type.items()) or "(장기 기억 없음)"
            body += "\n\n[bold]연대기[/]\n" + ("\n".join(state.chronicle[-8:]) or "(없음)")
            console.print(Panel(body, title="📖 기억", border_style="dim"))
            continue
        if cmd == "기억 은퇴목록":                          # 보관된 은퇴 기억 + 복구
            retired = [m for m in state.persistent_facts if m.get("retired")]
            if not retired:
                console.print("[dim]은퇴된 기억이 없다.[/]")
                continue
            for i, m in enumerate(retired):
                console.print(f"  [{i}] {m['text']} [dim]— {m.get('reason', '')}[/]")
            pick = Prompt.ask("[cyan]복구할 번호 (취소: enter)[/]", default="")
            if pick.strip().isdigit() and 0 <= int(pick) < len(retired):
                retired[int(pick)]["retired"] = False
                retired[int(pick)].pop("reason", None)
                console.print(f"[italic]복구됨: {retired[int(pick)]['text']}[/]")
                state.save(save_dir)
            continue
        if cmd == "기억 점검":                              # 마지막 응답이 장기와 모순되는지 수동 검사
            console.print("[dim]최근 산문이 아래 장기 사실과 모순되면 다음 응고가 정리한다 — 수동 안전망:[/]")
            for m in state.long_term():
                console.print(f"  • [{m.get('type', 'fact')}] {m['text']}")
            continue
        if cmd == "인물":
            rows = [f"{c['name']} — {c.get('role', '')}: {c.get('disposition', '')}"
                    for c in state.characters if c.get("introduced")]
            console.print(Panel("\n".join(rows) or "(아직 무대에 오른 인물이 없다)",
                                title="👤 인물", border_style="dim"))
            continue
        if cmd == "비용":
            console.print(f"[dim]세션 누계: {len(session_usage)}호출 · ≈ ${_usd(session_usage):.3f}[/]")
            continue

        # 서술(통합) 산문을 실시간 스트리밍 — 첫 문장이 ~1초에 떠 체감 즉시 ([3])
        streamed = {"on": False}
        with console.status("[dim]이야기를 잇는 중...[/]") as _st:
            def _on(chunk):                                # 첫 토큰에 spinner 멈추고 산문을 흘림
                if not streamed["on"]:
                    _st.stop()
                    streamed["on"] = True
                console.print(chunk, end="", markup=False, highlight=False, soft_wrap=True)

            r = run_turn(state, llm, cons, action, on_text=_on)
            _t = time.perf_counter()
            state.save(save_dir)
            r.timing["state_save"] = round((time.perf_counter() - _t) * 1000)

        if streamed["on"]:
            console.print("\n")                            # 스트리밍 끝 — 줄바꿈
        else:                                              # 스트림 없으면(폴백) 패널로
            console.print(Panel(r.narrative, border_style="white", padding=(1, 2)))
        manuscript_append(save_dir, f"## 제{state.turn}장\n\n{r.narrative}\n\n")  # 원고엔 내부 라벨 유지
        console.print(f"[dim]{format_timing(state.turn, r.timing)}[/]")
        session_usage += drain_usage(llm, save_dir, state.turn)
        if r.game_over:
            console.print(Panel(f"[bold red]{r.game_over}[/]", title="⚰ 끝", border_style="red"))
            manuscript_append(save_dir, f"## 끝\n\n{r.game_over}\n")
            break

    cons.join()
    cons.apply_if_ready(state)
    state.save(save_dir)
    console.print(f"[dim]저장됨: saves/{slot}. 세션 종료.[/]")


if __name__ == "__main__":
    main()
