"""프로바이더 어댑터 — 모델 호출을 provider 값에 따라 분기한다.

키는 코드에 하드코딩하지 않는다 — 호출 시점에 AxisConfig로 주입된다(유저가 입력한 키).
새 프로바이더 추가 = 어댑터 클래스 하나 + PROVIDERS 등록 + get_adapter 분기. 그게 전부.
모델 축(창세·연출·통합·응고)별로 서로 다른 provider/key/model을 쓸 수 있다.
"""
from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass
class AxisConfig:
    """한 모델 축의 호출 설정. 키는 메모리에만 — 디스크·state.json에 저장 금지."""
    provider: str = "anthropic"
    api_key: str = ""
    model: str = ""
    base_url: str = ""


class ProviderError(Exception):
    """검증/호출 실패. kind로 원인 구분 → UI가 명확히 안내."""
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind            # auth | balance | provider | network | config
        self.message = message


# ── UI 메타데이터 (키는 절대 포함하지 않음) ──
PROVIDERS = [
    {"id": "anthropic", "label": "Anthropic (Claude)", "key_hint": "sk-ant-...",
     "models": ["claude-opus-4-8", "claude-sonnet-4-6", "claude-haiku-4-5-20251001"],
     "defaults": {"genesis": "claude-opus-4-6", "narrator": "claude-opus-4-6",
                  "consolidator": "claude-opus-4-6", "director": "claude-sonnet-4-6",
                  "extractor": "claude-haiku-4-5-20251001"}},
    {"id": "deepseek", "label": "DeepSeek", "key_hint": "sk-...",
     "base_url": "https://api.deepseek.com",
     "models": ["deepseek-chat", "deepseek-reasoner"],
     "defaults": {"genesis": "deepseek-chat", "narrator": "deepseek-chat",
                  "consolidator": "deepseek-chat", "director": "deepseek-chat",
                  "extractor": "deepseek-chat"}},
    {"id": "openai", "label": "OpenAI", "key_hint": "sk-...",
     "models": ["gpt-4o", "gpt-4o-mini"],
     "defaults": {"genesis": "gpt-4o", "narrator": "gpt-4o",
                  "consolidator": "gpt-4o", "director": "gpt-4o",
                  "extractor": "gpt-4o-mini"}},
]
PROVIDER_BY_ID = {p["id"]: p for p in PROVIDERS}

# 강제 tool_choice를 400으로 거부하는(사고 기본) 모델 — 런타임 학습으로 자가 확장
FORCE_INCOMPATIBLE: set[str] = {"claude-fable-5"}
# 함수 도구 자체를 지원하지 않는 모델 — 런타임 학습. 이 모델은 JSON 모드(도구 없이 스키마 강제)로 폴백.
TOOLS_UNSUPPORTED: set[str] = set()


def _toolchoice_unsupported(e: Exception) -> bool:
    """강제 tool_choice(특정 함수 지정)를 거부하는 오류인가 — auto로 내려 재시도."""
    s = str(e).lower()
    return "tool_choice" in s or "tool choice" in s or "function_call" in s


def _tools_unsupported(e: Exception) -> bool:
    """함수 도구 자체를 지원하지 않는 오류인가 — JSON 모드로 폴백."""
    s = str(e).lower()
    if "function calling" in s and ("not" in s or "unsupport" in s):
        return True
    return ("does not support tools" in s or "tools is not supported" in s
            or "tools are not supported" in s or "tool use is not supported" in s
            or ("'tools'" in s and "unsupport" in s))


def _strip_json(s: str) -> str:
    """모델 산문에서 JSON 객체만 발라낸다 — 코드펜스·여는 말 제거(JSON 모드 폴백 파서)."""
    s = (s or "").strip()
    if s.startswith("```"):                            # ```json ... ``` 펜스 제거
        body = s[3:]
        if body[:4].lower() == "json":
            body = body[4:]
        s = body.split("```", 1)[0].strip()
    i, j = s.find("{"), s.rfind("}")
    return s[i:j + 1] if 0 <= i < j else s


def _safe_json(s: str) -> dict:
    import json as _json
    try:
        v = _json.loads(s or "{}")
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}

# 서버사이드 웹 검색 (Anthropic 전용) — 창세에서 유저가 토글로 켤 때만 도구에 붙는다.
# 모델이 자율적으로 검색을 돌리고(서버 실행) 결과를 받아 제출 도구를 부른다. 별도 실행 코드 불필요.
# ★ max_uses — 한 호출당 검색 횟수 상한. 없으면 '답을 찾기 어려운 고증' 프롬프트에서 폭주(비용 폭발).
WEB_SEARCH_MAX_USES = 5
WEB_SEARCH_TOOL = {"type": "web_search_20260209", "name": "web_search",
                   "max_uses": WEB_SEARCH_MAX_USES}


def _usage(input=0, output=0, cache_w=0, cache_r=0, ttft_ms=0, gen_ms=0) -> dict:
    return {"input": input or 0, "output": output or 0,
            "cache_w": cache_w or 0, "cache_r": cache_r or 0,
            "ttft_ms": ttft_ms or 0, "gen_ms": gen_ms or 0}    # TTFT(입력처리) vs 생성(출력) 분리


# ──────────────────────────────────────────── Anthropic
class AnthropicAdapter:
    name = "anthropic"

    def __init__(self):
        self._clients: dict = {}

    def _client(self, cfg: AxisConfig):
        import anthropic
        k = (cfg.api_key, cfg.base_url)
        if k not in self._clients:
            kw = {}
            if cfg.api_key:
                kw["api_key"] = cfg.api_key
            if cfg.base_url:
                kw["base_url"] = cfg.base_url
            self._clients[k] = anthropic.Anthropic(**kw)
        return self._clients[k]

    @staticmethod
    def _blocks(system, user, cache):
        """system 블록 + user content(튜플이면 고정/가변 2블록 + 캐시 분기점) 구성."""
        sb = {"type": "text", "text": system}
        if cache:
            sb["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
        if isinstance(user, tuple):                         # (고정, 가변) → 고정 블록 끝에 캐시 분기점 ([캐시] [2])
            fixed, var = user
            fb = {"type": "text", "text": fixed}
            if cache:
                fb["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
            content = [fb, {"type": "text", "text": var}]
        else:
            content = user
        return sb, content

    def call(self, cfg, system, user, tools, tool_name, max_tokens, cache, web_search=False):
        import anthropic
        client = self._client(cfg)
        sb, content = self._blocks(system, user, cache)
        if web_search:                                          # 검색 가능 경로 — auto + pause_turn 루프
            return self._call_searched(client, cfg, sb, content, tools, tool_name, max_tokens)
        kw = dict(model=cfg.model, max_tokens=max_tokens, system=[sb],
                  messages=[{"role": "user", "content": content}], tools=tools)
        forced = cfg.model not in FORCE_INCOMPATIBLE
        kw["tool_choice"] = {"type": "tool", "name": tool_name} if forced else {"type": "auto"}
        try:
            r, t = self._stream(client, kw)                        # 스트리밍 — 첫 청크=TTFT, 끝=생성 종료
        except anthropic.BadRequestError as e:
            if not (forced and "tool_choice" in str(e)):
                raise
            FORCE_INCOMPATIBLE.add(cfg.model)
            kw["tool_choice"] = {"type": "auto"}
            r, t = self._stream(client, kw)
        if not any(b.type == "tool_use" for b in r.content):       # 도구 미호출 → 재요청
            kw["messages"] = kw["messages"] + [
                {"role": "assistant", "content": r.content},
                {"role": "user", "content": f"{tool_name} 도구를 호출해 제출하라."}]
            r2, t2 = self._stream(client, kw)
            inp = next((b.input for b in r2.content if b.type == "tool_use"), {})
            # 재요청 시: TTFT는 첫 호출 기준, 생성은 첫 토큰 이후 전부(두 호출 합)
            return inp, self._u(r, r2, ttft_ms=t[0], gen_ms=t[1] + t2[0] + t2[1])
        inp = next((b.input for b in r.content if b.type == "tool_use"), {})
        return inp, self._u(r, ttft_ms=t[0], gen_ms=t[1])

    def _call_searched(self, client, cfg, sb, content, tools, tool_name, max_tokens):
        """창세 + 서버사이드 웹 검색. 검색은 서버가 자율 실행하고(도구 max_uses로 횟수 상한),
        그래도 pause_turn으로 끊기면 누적 content로 이어간다(최대 3회 — 매 재개가 누적 결과를 재전송하므로
        비용이 빠르게 는다). tool_choice=auto라 모델이 검색한 뒤 제출 도구를 부른다. 끝까지 미제출이면
        검색 도구를 빼고 제출을 강제 재요청한다."""
        import anthropic
        search_tools = list(tools) + [WEB_SEARCH_TOOL]
        messages = [{"role": "user", "content": content}]
        base = dict(model=cfg.model, max_tokens=max_tokens, system=[sb],
                    tools=search_tools, tool_choice={"type": "auto"})
        responses: list = []
        ttft0, gen_total = None, 0
        for _ in range(3):                                      # pause_turn 안전 상한 (재전송 비용 차단)
            r, t = self._stream(client, {**base, "messages": messages})
            responses.append(r)
            if ttft0 is None:
                ttft0 = t[0]
            gen_total += t[1]
            if getattr(r, "stop_reason", "") == "pause_turn":   # 검색 더 필요 → 누적해 이어감
                messages = messages + [{"role": "assistant", "content": r.content}]
                continue
            break
        sub = next((b.input for b in responses[-1].content
                    if b.type == "tool_use" and b.name == tool_name), None)
        if sub is None:                                         # 검색만 하고 미제출 → 제출 강제(검색 도구 제외)
            msgs = messages + [
                {"role": "assistant", "content": responses[-1].content},
                {"role": "user", "content": f"{tool_name} 도구를 호출해 제출하라."}]
            forced = cfg.model not in FORCE_INCOMPATIBLE
            kw2 = dict(model=cfg.model, max_tokens=max_tokens, system=[sb], tools=tools,
                       messages=msgs, tool_choice={"type": "tool", "name": tool_name}
                                                   if forced else {"type": "auto"})
            try:
                r2, t2 = self._stream(client, kw2)
            except anthropic.BadRequestError as e:
                if not (forced and "tool_choice" in str(e)):
                    raise
                FORCE_INCOMPATIBLE.add(cfg.model)
                kw2["tool_choice"] = {"type": "auto"}
                r2, t2 = self._stream(client, kw2)
            responses.append(r2)
            gen_total += t2[0] + t2[1]
            sub = next((b.input for b in r2.content
                        if b.type == "tool_use" and b.name == tool_name), {})
        return sub or {}, self._u(*responses, ttft_ms=ttft0 or 0, gen_ms=gen_total)

    def call_stream(self, cfg, system, user, tools, tool_name, max_tokens, cache, on_text, prefill=""):
        """산문(텍스트) 스트리밍 + 끝에 도구(상태변화). tool_choice=auto — 텍스트와 도구 둘 다 허용.
        반환: (도구 입력, 산문 텍스트, usage). TTFT = 첫 *텍스트* 토큰(산문 시작) — 체감 지표.
        prefill: 비면 무시. 있으면 assistant 첫머리로 박아(끝 공백 금지) 모델이 그 뒤를 잇게 한다([반응 강제]) —
        반환 텍스트엔 prefill을 다시 앞에 붙여 완전한 산문으로 돌려준다(스트리밍도 prefill을 먼저 흘림)."""
        client = self._client(cfg)
        sb, content = self._blocks(system, user, cache)
        prefill = (prefill or "").rstrip()                      # Anthropic prefill 규칙: 끝 공백 금지

        def _build_kw(pf: str):
            msgs = [{"role": "user", "content": content}]
            if pf:
                msgs.append({"role": "assistant", "content": pf})
            return dict(model=cfg.model, max_tokens=max_tokens, system=[sb],
                        messages=msgs, tools=tools, tool_choice={"type": "auto"})

        kw = _build_kw(prefill)
        start = time.perf_counter()
        ttft, last_text, text = None, None, ""
        prefill_sent = False
        # ★ prefill 안전장치: stream 생성이든 __enter__()든, prefill 에러가 터지면 빼고 재시도
        try:
            _stream_ctx = client.messages.stream(**kw)
            stream = _stream_ctx.__enter__()
        except Exception as e:
            if prefill and "prefill" in str(e).lower():
                prefill = ""
                kw = _build_kw("")
                start = time.perf_counter()
                _stream_ctx = client.messages.stream(**kw)
                stream = _stream_ctx.__enter__()
            else:
                raise
        if prefill and on_text:                                # prefill 성공 확인 후에만 UI에 흘림
            on_text(prefill)
            prefill_sent = True
        try:
            for ev in stream:
                if getattr(ev, "type", "") == "content_block_delta":
                    delta = getattr(ev, "delta", None)
                    if getattr(delta, "type", "") == "text_delta" and getattr(delta, "text", ""):
                        now = round((time.perf_counter() - start) * 1000)
                        if ttft is None:
                            ttft = now                       # 첫 산문 토큰
                        last_text = now                      # 마지막 산문 토큰 — 이후는 도구(JSON) 생성
                        text += delta.text
                        if on_text:
                            on_text(delta.text)
            msg = stream.get_final_message()
        finally:
            _stream_ctx.__exit__(None, None, None)           # with 블록 대체 — 스트림 정리
        total = round((time.perf_counter() - start) * 1000)
        ttft = ttft if ttft is not None else total
        gen = max(0, total - ttft)
        # ★ 밀림 진단: 산문 스트리밍이 끝난 뒤 도구(상태 JSON) 생성에 걸린 시간 (같은 호출 내, 화면엔 안 보임)
        tail = max(0, total - (last_text if last_text is not None else ttft))
        if not any(b.type == "tool_use" for b in msg.content):   # 산문만 오고 도구 누락 → ★ 2차 모델 호출
            kw2 = dict(model=cfg.model, max_tokens=max_tokens, system=[sb], tools=tools,
                       messages=[{"role": "user", "content": content},
                                 {"role": "assistant", "content": msg.content or
                                  [{"type": "text", "text": (prefill + text) or "..."}]},
                                 {"role": "user", "content": f"이제 {tool_name} 도구로 상태변화·소요시간을 제출하라."}],
                       tool_choice={"type": "tool", "name": tool_name}
                                   if cfg.model not in FORCE_INCOMPATIBLE else {"type": "auto"})
            r2, t2 = self._stream(client, kw2)
            inp = next((b.input for b in r2.content if b.type == "tool_use"), {})
            u = self._u(msg, ttft_ms=ttft, gen_ms=gen)       # 1차(산문) usage
            u["tail_ms"] = tail
            u["retry"] = {**self._u(r2, ttft_ms=t2[0], gen_ms=t2[1]), "total_ms": t2[0] + t2[1]}
            return inp, prefill + text, u                    # prefill을 산문 앞에 복원 (2차 호출 정보 별도)
        inp = next((b.input for b in msg.content if b.type == "tool_use"), {})
        u = self._u(msg, ttft_ms=ttft, gen_ms=gen)
        u["tail_ms"] = tail                                  # 단일 호출이어도 산문 뒤 도구 생성 tail은 잰다
        return inp, prefill + text, u                        # prefill을 산문 앞에 복원

    def stream_text(self, cfg, system, user, max_tokens, cache, on_text):
        """산문(텍스트)만 스트리밍 — 도구 없음. 반환: (산문 텍스트, usage).
        TTFT = 첫 텍스트 토큰(산문 시작). 도구가 없으니 tail·도구재호출도 없다(서술자 전용)."""
        client = self._client(cfg)
        sb, content = self._blocks(system, user, cache)
        kw = dict(model=cfg.model, max_tokens=max_tokens, system=[sb],
                  messages=[{"role": "user", "content": content}])
        start = time.perf_counter()
        ttft, text = None, ""
        with client.messages.stream(**kw) as stream:
            for ev in stream:
                if getattr(ev, "type", "") == "content_block_delta":
                    delta = getattr(ev, "delta", None)
                    if getattr(delta, "type", "") == "text_delta" and getattr(delta, "text", ""):
                        if ttft is None:
                            ttft = round((time.perf_counter() - start) * 1000)
                        text += delta.text
                        if on_text:
                            on_text(delta.text)
            msg = stream.get_final_message()
        total = round((time.perf_counter() - start) * 1000)
        ttft = ttft if ttft is not None else total
        return text, self._u(msg, ttft_ms=ttft, gen_ms=max(0, total - ttft))

    @staticmethod
    def _stream(client, kw) -> tuple:
        """스트리밍 호출 → (최종 메시지, (TTFT_ms, 생성_ms)).
        TTFT = 요청~첫 이벤트(입력 처리 시간), 생성 = 첫 이벤트~완료(출력 생성 시간)."""
        start = time.perf_counter()
        ttft = None
        with client.messages.stream(**kw) as stream:
            for ev in stream:
                # message_start는 토큰 전에 오므로 제외 — 첫 *내용* 이벤트가 진짜 첫 토큰(TTFT)
                if ttft is None and getattr(ev, "type", "") in ("content_block_start", "content_block_delta"):
                    ttft = round((time.perf_counter() - start) * 1000)
            msg = stream.get_final_message()
        total = round((time.perf_counter() - start) * 1000)
        ttft = ttft if ttft is not None else total
        return msg, (ttft, max(0, total - ttft))

    @staticmethod
    def _u(*rs, ttft_ms=0, gen_ms=0) -> dict:
        i = o = cw = cr = 0
        for r in rs:
            u = r.usage
            i += getattr(u, "input_tokens", 0) or 0
            o += getattr(u, "output_tokens", 0) or 0
            cw += getattr(u, "cache_creation_input_tokens", 0) or 0
            cr += getattr(u, "cache_read_input_tokens", 0) or 0
        return _usage(i, o, cw, cr, ttft_ms, gen_ms)

    def verify(self, cfg: AxisConfig) -> None:
        import anthropic
        if not cfg.api_key:
            raise ProviderError("auth", "API 키가 비어 있습니다.")
        try:
            self._client(cfg).messages.create(
                model=cfg.model, max_tokens=4,
                messages=[{"role": "user", "content": "hi"}])
        except anthropic.AuthenticationError:
            raise ProviderError("auth", "API 키가 올바르지 않습니다.")
        except anthropic.PermissionDeniedError:
            raise ProviderError("auth", "이 키로는 접근 권한이 없습니다.")
        except anthropic.NotFoundError:
            raise ProviderError("provider", f"모델 '{cfg.model}'을(를) 찾을 수 없습니다.")
        except anthropic.RateLimitError:
            raise ProviderError("balance", "요청 한도 초과 또는 잔액 부족입니다.")
        except anthropic.APIStatusError as e:
            kind = "balance" if getattr(e, "status_code", 0) in (402, 429) else "provider"
            raise ProviderError(kind, f"프로바이더 오류 ({getattr(e, 'status_code', '?')}).")
        except anthropic.APIConnectionError:
            raise ProviderError("network", "네트워크 연결 실패 — 인터넷을 확인하세요.")


# ──────────────────────────────────────────── OpenAI 호환 (OpenAI · DeepSeek)
class OpenAICompatAdapter:
    """OpenAI Chat Completions 호환 — OpenAI, DeepSeek(base_url만 다름) 등.
    Google 등 비호환 프로바이더는 별도 어댑터를 추가하면 된다(이 클래스 복제 → 변환부만 교체)."""
    name = "openai-compat"

    def __init__(self):
        self._clients: dict = {}

    def _client(self, cfg: AxisConfig):
        try:
            import openai
        except ImportError:
            raise ProviderError("config", f"'{cfg.provider}' 사용엔 openai 패키지가 필요합니다 (pip install openai).")
        base = cfg.base_url or (PROVIDER_BY_ID.get(cfg.provider, {}) or {}).get("base_url", "")
        k = (cfg.api_key, base)
        if k not in self._clients:
            kw = {"api_key": cfg.api_key or "none"}
            if base:
                kw["base_url"] = base
            self._clients[k] = openai.OpenAI(**kw)
        return self._clients[k]

    @staticmethod
    def _oai_tools(tools):
        return [{"type": "function", "function": {
            "name": t["name"], "description": t.get("description", ""),
            "parameters": t["input_schema"]}} for t in tools]

    def call(self, cfg, system, user, tools, tool_name, max_tokens, cache, web_search=False):
        """도구 강제 제출 + 모델별 호환 폴백 (Anthropic 경로와 대칭):
        강제 tool_choice 거부 → auto(FORCE_INCOMPATIBLE 학습), 도구 자체 미지원 → JSON 모드(TOOLS_UNSUPPORTED 학습).
        web_search(서버사이드 검색)는 Anthropic 전용 — 이 경로에선 무시."""
        import openai
        client = self._client(cfg)
        if isinstance(user, tuple):                        # OpenAI는 자동 prefix 캐싱 — 고정+가변 이어붙임
            user = user[0] + "\n\n" + user[1]
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        if cfg.model in TOOLS_UNSUPPORTED:                 # 학습된 도구 미지원 모델 → 바로 JSON 모드
            return self._call_json(client, cfg, messages, tools, tool_name, max_tokens)
        oai_tools = self._oai_tools(tools)
        forced = cfg.model not in FORCE_INCOMPATIBLE
        tc = {"type": "function", "function": {"name": tool_name}} if forced else "auto"
        try:
            return self._tool_stream(client, cfg, messages, oai_tools, tc, max_tokens)
        except openai.BadRequestError as e:
            if _tools_unsupported(e):                      # 도구 미지원 → JSON 모드로 폴백(학습)
                TOOLS_UNSUPPORTED.add(cfg.model)
                return self._call_json(client, cfg, messages, tools, tool_name, max_tokens)
            if forced and _toolchoice_unsupported(e):      # 강제만 거부 → auto로 폴백(학습)
                FORCE_INCOMPATIBLE.add(cfg.model)
                return self._tool_stream(client, cfg, messages, oai_tools, "auto", max_tokens)
            raise

    def _tool_stream(self, client, cfg, messages, oai_tools, tool_choice, max_tokens):
        """함수 도구 호출(스트리밍) → (도구 입력, usage). auto에서 도구 미호출 시 산문 속 JSON도 시도."""
        start = time.perf_counter()
        ttft = None
        args, content, usage = "", "", None
        stream = client.chat.completions.create(
            model=cfg.model, max_tokens=max_tokens, messages=messages,
            tools=oai_tools, tool_choice=tool_choice,
            stream=True, stream_options={"include_usage": True})
        for chunk in stream:                                # 델타 누적 — 첫 청크=TTFT
            if ttft is None:
                ttft = round((time.perf_counter() - start) * 1000)
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            for ch in (chunk.choices or []):
                d = ch.delta if ch.delta else None
                if not d:
                    continue
                if getattr(d, "content", None):
                    content += d.content
                tcs = getattr(d, "tool_calls", None)
                if tcs and tcs[0].function and tcs[0].function.arguments:
                    args += tcs[0].function.arguments
        total = round((time.perf_counter() - start) * 1000)
        ttft = ttft or total
        inp = _safe_json(args) if args.strip() else _safe_json(_strip_json(content))  # 도구 미호출이면 산문 JSON
        return inp, _usage(getattr(usage, "prompt_tokens", 0) if usage else 0,
                           getattr(usage, "completion_tokens", 0) if usage else 0,
                           ttft_ms=ttft, gen_ms=max(0, total - ttft))

    def _call_json(self, client, cfg, messages, tools, tool_name, max_tokens):
        """도구 미지원 모델 폴백 — 스키마를 시스템에 박고 JSON 객체만 받아 파싱(response_format 있으면 사용)."""
        import json as _json
        schema = next((t["input_schema"] for t in tools if t["name"] == tool_name), {})
        sys_extra = ("\n\n## 출력 형식 (도구 미지원 모델)\n반드시 아래 JSON 스키마에 맞는 JSON 객체 "
                     "**하나만** 출력하라. 코드블록·설명·여는 말 금지:\n"
                     f"{_json.dumps(schema, ensure_ascii=False)}")
        msgs = [{"role": "system", "content": messages[0]["content"] + sys_extra}] + messages[1:]
        start = time.perf_counter()

        def _create(use_rf):
            kw = dict(model=cfg.model, max_tokens=max_tokens, messages=msgs)
            if use_rf:
                kw["response_format"] = {"type": "json_object"}
            return client.chat.completions.create(**kw)

        try:
            r = _create(True)                              # JSON 모드 우선
        except Exception:
            r = _create(False)                             # response_format 미지원이면 평문
        total = round((time.perf_counter() - start) * 1000)
        content = (r.choices[0].message.content or "") if getattr(r, "choices", None) else ""
        u = getattr(r, "usage", None)
        return _safe_json(_strip_json(content)), _usage(
            getattr(u, "prompt_tokens", 0) if u else 0,
            getattr(u, "completion_tokens", 0) if u else 0, ttft_ms=total, gen_ms=0)

    def call_stream(self, cfg, system, user, tools, tool_name, max_tokens, cache, on_text, prefill=""):
        """산문(content) 스트리밍 + tool_call(상태변화) 누적. tool_choice=auto. 반환: (도구입력, 산문, usage).
        prefill: 비면 무시. 있으면 trailing assistant 메시지로 박아 모델이 그 뒤를 잇게 한다([반응 강제], best-effort) —
        반환 텍스트엔 prefill을 앞에 복원한다."""
        client = self._client(cfg)
        if isinstance(user, tuple):
            user = user[0] + "\n\n" + user[1]
        oai_tools = [{"type": "function", "function": {
            "name": t["name"], "description": t.get("description", ""),
            "parameters": t["input_schema"]}} for t in tools]
        import json as _json
        prefill = (prefill or "").rstrip()
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        if prefill:
            messages.append({"role": "assistant", "content": prefill})
            if on_text:
                on_text(prefill)                                # 반응 첫머리를 UI에 먼저 흘림
        start = time.perf_counter()
        ttft, last_text, text, args, usage = None, None, "", "", None
        stream = client.chat.completions.create(
            model=cfg.model, max_tokens=max_tokens,
            messages=messages,
            tools=oai_tools, tool_choice="auto",
            stream=True, stream_options={"include_usage": True})
        for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            for ch in (chunk.choices or []):
                d = ch.delta
                if not d:
                    continue
                if getattr(d, "content", None):             # 산문 — 첫 텍스트 토큰=TTFT
                    now = round((time.perf_counter() - start) * 1000)
                    if ttft is None:
                        ttft = now
                    last_text = now                          # 마지막 산문 토큰 — 이후는 도구(JSON)
                    text += d.content
                    if on_text:
                        on_text(d.content)
                tcs = getattr(d, "tool_calls", None)
                if tcs and tcs[0].function and tcs[0].function.arguments:
                    args += tcs[0].function.arguments
        total = round((time.perf_counter() - start) * 1000)
        ttft = ttft if ttft is not None else total
        inp = _safe_json(args) if args.strip() else {}
        u = _usage(getattr(usage, "prompt_tokens", 0) if usage else 0,
                   getattr(usage, "completion_tokens", 0) if usage else 0,
                   ttft_ms=ttft, gen_ms=max(0, total - ttft))
        u["tail_ms"] = max(0, total - (last_text if last_text is not None else ttft))  # 산문 뒤 도구 생성 tail
        if not args.strip():                                # 산문만 오고 도구 미호출 → 2차 강제 호출로 상태 회수(Anthropic 경로와 대칭)
            msgs2 = [{"role": "system", "content": system}, {"role": "user", "content": user},
                     {"role": "assistant", "content": (prefill + text) or "..."},
                     {"role": "user", "content": f"이제 {tool_name} 함수로 그 산문의 상태(시간·추적값·기억·인물·장면)를 제출하라."}]
            try:
                forced = cfg.model not in FORCE_INCOMPATIBLE
                tc = {"type": "function", "function": {"name": tool_name}} if forced else "auto"
                inp2, u2 = self._tool_stream(client, cfg, msgs2, oai_tools, tc, max_tokens)
                if inp2:
                    inp = inp2
                u["retry"] = {**u2, "total_ms": u2.get("ttft_ms", 0) + u2.get("gen_ms", 0)}
            except Exception:
                pass                                        # 2차 실패해도 1차 산문은 유지(빈 상태로 진행)
        return inp, prefill + text, u                       # prefill을 산문 앞에 복원

    def stream_text(self, cfg, system, user, max_tokens, cache, on_text):
        """산문(content)만 스트리밍 — 도구 없음. 반환: (산문 텍스트, usage). 서술자 전용."""
        client = self._client(cfg)
        if isinstance(user, tuple):
            user = user[0] + "\n\n" + user[1]
        start = time.perf_counter()
        ttft, text, usage = None, "", None
        stream = client.chat.completions.create(
            model=cfg.model, max_tokens=max_tokens,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            stream=True, stream_options={"include_usage": True})
        for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            for ch in (chunk.choices or []):
                d = ch.delta
                if d and getattr(d, "content", None):
                    if ttft is None:
                        ttft = round((time.perf_counter() - start) * 1000)
                    text += d.content
                    if on_text:
                        on_text(d.content)
        total = round((time.perf_counter() - start) * 1000)
        ttft = ttft if ttft is not None else total
        return text, _usage(getattr(usage, "prompt_tokens", 0) if usage else 0,
                            getattr(usage, "completion_tokens", 0) if usage else 0,
                            ttft_ms=ttft, gen_ms=max(0, total - ttft))

    def verify(self, cfg: AxisConfig) -> None:
        if not cfg.api_key:
            raise ProviderError("auth", "API 키가 비어 있습니다.")
        client = self._client(cfg)                      # ImportError → Provider(config)
        try:
            import openai
        except ImportError:
            raise ProviderError("config", "openai 패키지가 필요합니다.")
        try:
            client.chat.completions.create(
                model=cfg.model, max_tokens=4,
                messages=[{"role": "user", "content": "hi"}])
        except openai.AuthenticationError:
            raise ProviderError("auth", "API 키가 올바르지 않습니다.")
        except openai.PermissionDeniedError:
            raise ProviderError("auth", "이 키로는 접근 권한이 없습니다.")
        except openai.NotFoundError:
            raise ProviderError("provider", f"모델 '{cfg.model}'을(를) 찾을 수 없습니다.")
        except openai.RateLimitError:
            raise ProviderError("balance", "요청 한도 초과 또는 잔액 부족입니다.")
        except openai.APIStatusError as e:
            kind = "balance" if getattr(e, "status_code", 0) in (402, 429) else "provider"
            raise ProviderError(kind, f"프로바이더 오류 ({getattr(e, 'status_code', '?')}).")
        except openai.APIConnectionError:
            raise ProviderError("network", "네트워크 연결 실패 — 인터넷을 확인하세요.")


_ANTHROPIC = AnthropicAdapter()
_OPENAI = OpenAICompatAdapter()


def get_adapter(provider: str):
    """provider → 어댑터. 새 프로바이더는 여기 한 줄 + 위에 어댑터 클래스 하나."""
    if provider == "anthropic":
        return _ANTHROPIC
    if provider in ("openai", "deepseek"):
        return _OPENAI
    raise ProviderError("config", f"지원하지 않는 프로바이더: {provider}")


def verify_config(cfg: AxisConfig) -> None:
    """가벼운 테스트 호출로 키 유효성 확인. 실패 시 ProviderError(kind, message)."""
    get_adapter(cfg.provider).verify(cfg)


AXES = ("genesis", "narrator", "consolidator", "director", "extractor")


def build_axis_configs(provider: str, api_key: str, models: dict | None = None,
                       axes: dict | None = None) -> dict:
    """유저 입력 → 축별 AxisConfig. 단순 설정: 한 provider/key를 네 축에 채움(모델은 축별).
    axes={axis:{provider,api_key,model}}로 특정 축만 다른 프로바이더/키/모델로 덮어쓸 수 있다."""
    models = models or {}
    base_def = (PROVIDER_BY_ID.get(provider, {}) or {}).get("defaults", {})
    cfgs = {ax: AxisConfig(provider, api_key, models.get(ax) or base_def.get(ax) or "")
            for ax in AXES}
    for ax, o in (axes or {}).items():
        if ax not in AXES:
            continue
        p = o.get("provider") or provider
        k = o.get("api_key") or (api_key if p == provider else "")
        m = o.get("model") or (PROVIDER_BY_ID.get(p, {}) or {}).get("defaults", {}).get(ax) or ""
        cfgs[ax] = AxisConfig(p, k, m)
    return cfgs
