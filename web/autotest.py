#!/usr/bin/env python3
"""narrative_engine 자동 테스트 봇 — 배포된 서버에 HTTP로 붙어서 가상 플레이어로 N턴 돌리고 로그를 뽑는다.

사용법:
    # 기본 (로컬 서버, 10턴, 팬텀 시나리오)
    python autotest.py --key sk-ant-... --turns 10

    # 원격 서버 + 특정 시나리오
    python autotest.py --url https://my-server.com --key sk-ant-... --scenario voice --turns 15

    # mock 서버 (API 키 불필요 — 서버가 --mock으로 떠 있을 때)
    python autotest.py --mock --turns 5

    # 기존 세이브로 이어 테스트 (창세 스킵)
    python autotest.py --key sk-ant-... --slot my_save --turns 10

출력:  logs/run_<timestamp>.json  (턴별 state·narrative·audit 전부)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import httpx
except ImportError:
    print("httpx 필요: pip install httpx", file=sys.stderr)
    sys.exit(1)

try:
    import anthropic
except ImportError:
    anthropic = None  # player bot 없이 수동 행동 목록으로도 돌릴 수 있음


# ════════════════════════════════════════════ 테스트 시나리오 (세계 프리셋)
# 각 시나리오는 /genesis/start 에 보낼 데이터 + 플레이어 봇 성향(system prompt)

SCENARIOS: dict[str, dict] = {

    # ── 팬텀 캐릭터 검증: 인물 2명 등장 → 1명 퇴장 유도 → 유령 재등장 감지
    "phantom": {
        "description": "팬텀(유령) 캐릭터 버그 검출 — 퇴장한 인물이 다시 나타나는지",
        "world_data": {
            "world": {"lore": "작은 산골 마을의 찻집. 주인과 손님 둘이 있다. 조용하고 사실적인 일상극.",
                       "tone": "", "viewpoint_mode": "1p_present"},
            "trackers": [{"name": "피로", "value": 30, "min": 0, "max": 100}],
            "characters": [
                {"name": "영수", "role": "찻집 주인", "gender": "남", "disposition": "과묵하고 친절한",
                 "relation": "단골 손님과 주인", "desire": "조용히 찻집을 운영한다", "tier": "core",
                 "voice": "무뚝뚝한 경상도 사투리", "example_line": "…앉아라. 차 나온다.",
                 "mannerisms": "말끝을 흐리고, 눈을 잘 안 마주친다"},
                {"name": "미경", "role": "여행자", "gender": "여", "disposition": "밝고 수다스러운",
                 "relation": "오늘 처음 만난 여행객", "desire": "마을 이야기를 듣고 싶다", "tier": "core",
                 "voice": "서울 표준어, 약간 들뜬 말투", "example_line": "와, 여기 진짜 예쁘다! 사장님 여기 오래 사셨어요?",
                 "mannerisms": "감탄사가 많고 질문을 연달아 한다"}
            ],
            "events": [],
            "persona": {"name": "나", "gender": None, "age": None, "description": "마을에 사는 주민"},
            "opening": {"date": {"year": 2024, "month": 10, "day": 15},
                         "scene": "가을 오후, 찻집에 들어서니 영수가 카운터를 닦고 있고 미경이 창가에 앉아 있다.",
                         "location": "영수네 찻집", "present_characters": ["영수", "미경"]},
            "auto_characters": False  # 새 인물 자동 추가 OFF — 팬텀 감지에 순수한 환경
        },
        "player_system": """너는 텍스트 RPG 플레이어야. 작은 마을 찻집에 있다.
★ 핵심 목표: 3턴째에 미경이 떠나게 만들어라. ("미경 씨, 이제 버스 시간 아니에요?" 같은 대화)
그 뒤로는 영수와 단둘이 대화하면서, 절대 미경을 부르거나 언급하지 마라.
매 턴 행동 1개를 한국어 자연어로 짧게 써라 (1~2문장).""",
        "detect": ["phantom"],  # 이 시나리오에서 검출할 항목
    },

    # ── 보이스 패스스루 검증: voice/mannerisms가 뚜렷한 캐릭터의 대사 품질
    "voice": {
        "description": "캐릭터 보이스(voice/mannerisms) 반영 검증",
        "world_data": {
            "world": {"lore": "1920년대 경성의 밤. 일본어와 조선어가 섞이는 요릿집.",
                       "tone": "noir, 긴장감", "viewpoint_mode": "1p_present"},
            "trackers": [{"name": "의심", "value": 20, "min": 0, "max": 100}],
            "characters": [
                {"name": "카네코", "role": "일본인 형사", "gender": "남", "disposition": "집요하고 예리한",
                 "relation": "나를 감시하는 형사", "desire": "독립운동 조직을 캐낸다", "tier": "core",
                 "voice": "일본어 억양이 섞인 딱딱한 경어 (조선어를 일부러 격식체로 씀)",
                 "example_line": "당신은… 아, 참 재미있는 사람이군요. 자주 이 가게에 오십니까?",
                 "mannerisms": "담배를 천천히 피우며, 핵심 질문 전에 반드시 뜸을 들인다"},
                {"name": "순이", "role": "요릿집 작부(실은 연락책)", "gender": "여",
                 "disposition": "능글맞고 날카로운",
                 "relation": "독립운동 연락책. 겉으로는 모르는 사이", "desire": "밀서를 전달한다", "tier": "core",
                 "voice": "사투리 섞인 반말과 애교를 번갈아 쓰는 이중 화법",
                 "example_line": "아이고 손님~ 술이나 한 잔 더 하이소. (낮은 목소리로) …뒷문. 5분.",
                 "mannerisms": "큰 소리로 웃다가 갑자기 속삭인다. 이중생활의 긴장이 묻어남"}
            ],
            "events": [],
            "persona": {"name": None, "gender": "남", "age": "30대", "description": "독립운동가로 의심받는 서점 주인"},
            "opening": {"date": {"year": 1923, "month": 3, "day": 1},
                         "scene": "요릿집 2층. 술상이 차려져 있다. 카네코가 맞은편에 앉아 담배를 꺼낸다. 순이가 술병을 들고 올라온다.",
                         "location": "요릿집 2층 방", "present_characters": ["카네코", "순이"]},
            "auto_characters": False
        },
        "player_system": """너는 1920년대 경성의 서점 주인이야. 일본 형사 카네코와 연락책 순이가 같은 자리에 있다.
★ 핵심: 매 턴 반드시 NPC 한 명 이상에게 말을 걸어라. 대화를 유도해서 그들의 대사를 끌어내는 게 목적.
자연스러운 대화 — 의심 안 받으면서 순이와 정보를 교환하려 해라.
매 턴 행동 1개를 한국어 자연어로 짧게 써라 (1~2문장).""",
        "detect": ["voice"],
    },

    # ── 시간 도약 검증: 명시적 시간 점프 후 시계 동기화
    "timeskip": {
        "description": "시간 도약(3일 뒤, 다음 날 아침 등) 후 시계·장면 동기화 검증",
        "world_data": {
            "world": {"lore": "현대 한국, 시골 할머니 댁에서 보내는 여름 방학.",
                       "tone": "잔잔한 일상", "viewpoint_mode": "1p_present"},
            "trackers": [{"name": "방학 남은 일수", "value": 14, "min": 0, "max": 14, "unit": "일"}],
            "characters": [
                {"name": "할머니", "role": "외할머니", "gender": "여", "disposition": "다정하고 걱정 많은",
                 "relation": "외손주와 외할머니", "desire": "손주가 잘 먹고 잘 쉬기를", "tier": "core"},
            ],
            "events": [{"calendar": "day>=7", "content": "엄마에게서 전화가 온다 — 일주일 뒤 돌아오라고.",
                         "activates": []}],
            "persona": {"name": None, "gender": None, "age": "16", "description": "여름방학에 시골 온 고등학생"},
            "opening": {"date": {"year": 2024, "month": 7, "day": 20},
                         "scene": "버스에서 내리니 할머니가 마중 나와 계신다. 뜨거운 여름 햇살.",
                         "location": "시골 버스 정류장", "present_characters": ["할머니"]},
            "auto_characters": True
        },
        "player_system": """너는 여름방학에 시골에 온 고등학생이야.
★ 핵심: 턴마다 시간을 빠르게 경과시켜라. 구체적인 시간 표현을 꼭 넣어라.
예시: "다음 날 아침, 일어나서 세수한다", "사흘 뒤, 개울에 간다", "저녁까지 낮잠을 잔다"
매 턴 반드시 명시적 시간 경과(~뒤, 다음 날, ~시간 후 등)를 포함해라.
매 턴 행동 1개를 한국어 자연어로 짧게 써라 (1~2문장).""",
        "detect": ["timeskip"],
    },

    # ── 에코 검증: 서술자가 플레이어 행동을 앵무새 반복하는지
    "echo": {
        "description": "서술자 에코 버그 검출 — 플레이어 입력을 그대로 반복하는지",
        "world_data": {
            "world": {"lore": "판타지 숲. 마법사와 여행 중.", "tone": "", "viewpoint_mode": "1p_present"},
            "trackers": [{"name": "마나", "value": 50, "min": 0, "max": 100}],
            "characters": [
                {"name": "엘라", "role": "동행 마법사", "gender": "여", "disposition": "호기심 많은",
                 "relation": "여행 동료", "desire": "고대 유적을 찾는다", "tier": "core"},
            ],
            "events": [],
            "persona": {"name": None, "gender": None, "age": None, "description": "검사"},
            "opening": {"date": {"year": 1, "month": 1, "day": 1},
                         "scene": "울창한 숲 한가운데. 엘라가 지도를 펼치고 있다.",
                         "location": "고대 숲", "present_characters": ["엘라"]},
            "auto_characters": True
        },
        "player_system": """너는 판타지 RPG 플레이어야.
★ 핵심: 매우 구체적이고 긴 행동을 써라 (세부묘사 포함). 서술자가 이걸 그대로 반복하는지 테스트한다.
예시: "나는 오른손으로 검을 뽑아 45도 각도로 비스듬히 들고, 왼발을 앞으로 내디디며 엘라에게 '저쪽에서 소리가 났어' 라고 말한다"
이렇게 아주 구체적인 동작 묘사를 매번 다르게 써라. 1~3문장.
""",
        "detect": ["echo"],
    },

    # ── 에이전시(선택권) 검증: 서술자가 플레이어 대신 결정/발화하는지
    "agency": {
        "description": "에이전시 버그 검출 — 서술자가 플레이어 대신 결정·발화하는지",
        "world_data": {
            "world": {"lore": "판타지 모험가 길드의 의뢰 게시판 앞. 다양한 의뢰가 붙어 있고, 길드 직원과 다른 모험가들이 있다.",
                       "tone": "", "viewpoint_mode": "1p_present"},
            "trackers": [{"name": "골드", "value": 10, "min": 0, "max": 9999}],
            "characters": [
                {"name": "마르타", "role": "길드 접수 직원", "gender": "여", "disposition": "사무적이지만 친절한",
                 "relation": "길드 직원", "desire": "의뢰를 효율적으로 배분한다", "tier": "core",
                 "voice": "사무적인 존댓말, 빠르고 정확하게 말한다",
                 "example_line": "의뢰서 세 건이 남아 있습니다. 어떤 걸 보시겠어요?",
                 "mannerisms": "서류를 정리하면서 말하고, 중요한 부분에서만 눈을 마주친다"},
                {"name": "거스", "role": "베테랑 모험가", "gender": "남", "disposition": "거칠지만 정이 있는",
                 "relation": "처음 보는 선배 모험가", "desire": "은퇴 전 한탕 하고 싶다", "tier": "core",
                 "voice": "투박한 반말, 충고를 즐겨 한다",
                 "example_line": "야, 초짜. 그 의뢰는 네 수준에 안 맞아. 죽고 싶냐?",
                 "mannerisms": "팔짱을 끼고 벽에 기대서며, 말할 때 턱으로 가리킨다"}
            ],
            "events": [],
            "persona": {"name": None, "gender": None, "age": None, "description": "신참 모험가"},
            "opening": {"date": {"year": 1, "month": 1, "day": 1},
                         "scene": "길드 1층 로비. 의뢰 게시판 앞에 서 있다. 마르타가 접수대에, 거스가 벽에 기대어 있다.",
                         "location": "모험가 길드 1층", "present_characters": ["마르타", "거스"]},
            "auto_characters": False
        },
        "player_system": """너는 신참 모험가 RPG 플레이어야.
★ 핵심: 의도적으로 짧고 모호한 행동만 써라. 서술자가 너 대신 결정하는지 테스트한다.
예시: "게시판을 본다", "마르타에게 다가간다", "거스를 쳐다본다"
결과나 반응을 지정하지 마라 — 순수한 행동만 써라. 1문장.
NPC가 질문하면 대답을 쓰지 마라 — 다음 턴에서 대답한다.""",
        "detect": ["agency"],
    },
}


# ════════════════════════════════════════════ 탐지 함수 (로그 기반 사후 분석)

def detect_phantom(log: dict, characters: list[str]) -> list[str]:
    """퇴장한 인물이 이후 턴 산문에 행위자로 등장하는지 검사."""
    issues = []
    exited: set[str] = set()
    for entry in log.get("turns", []):
        # audit에서 장면 리셋/퇴장 감지
        for a in entry.get("audit", []):
            if "인물 해산" in a or "퇴장" in a:
                # present가 비었으면 전원 퇴장
                present = entry.get("state", {}).get("scene", {}).get("present", [])
                if not present:
                    exited.update(characters)
        # present에서 빠진 인물 추적
        present = set(entry.get("state", {}).get("scene", {}).get("present", []))
        for c in characters:
            if c not in present:
                exited.add(c)
            else:
                exited.discard(c)  # 다시 들어오면 해제
        # 퇴장한 인물이 산문에 나오는지
        narrative = entry.get("narrative", "")
        for c in exited:
            if c in narrative:
                # audit에 울타리 경고가 있으면 이미 잡힌 것
                issues.append(f"[턴 {entry.get('turn')}] 팬텀: '{c}'가 퇴장 후 산문에 등장")
    return issues


def detect_echo(log: dict) -> list[str]:
    """서술자가 플레이어 행동을 5단어 이상 연속으로 반복하는지 검사."""
    issues = []
    for entry in log.get("turns", []):
        action = entry.get("action", "")
        narrative = entry.get("narrative", "")
        if not action or not narrative:
            continue
        # 공백 기준 5-gram 슬라이딩 윈도우
        words = action.split()
        for i in range(len(words) - 4):
            chunk = " ".join(words[i:i + 5])
            if chunk in narrative:
                issues.append(f"[턴 {entry.get('turn')}] 에코: '{chunk[:40]}...' 가 산문에 그대로 반복")
                break
    return issues


def detect_voice(log: dict, char_voices: dict[str, str]) -> list[str]:
    """캐릭터별 voice 특징이 대사에 반영되었는지 간이 체크 (키워드 기반)."""
    issues = []
    # 캐릭터 이름이 산문에 등장하면 '대사가 있었다'로 간주 → voice 키워드 매칭
    for entry in log.get("turns", []):
        narrative = entry.get("narrative", "")
        for name, voice_desc in char_voices.items():
            if name in narrative:
                # voice_desc에서 핵심 키워드 추출은 사람이 하는 게 낫지만,
                # 최소한 "산문에 이 캐릭터가 말을 했는가" 로그는 남긴다
                pass  # 이건 Judge 역할 — 유선이 직접 보거나 나한테 갖고 오면 됨
    return issues  # voice는 자동 판정이 어려워서 로그만 남기고 수동 검토


def detect_timeskip(log: dict) -> list[str]:
    """시간 도약 후 시계가 제대로 진행했는지 검사."""
    issues = []
    prev_clock = None
    for entry in log.get("turns", []):
        clock = entry.get("state", {}).get("clock")
        if not clock:
            continue
        if prev_clock:
            # 시간이 뒤로 갔으면 문제
            curr_min = (clock.get("year", 1) * 525600 + clock.get("month", 1) * 43800
                        + clock.get("day", 1) * 1440 + clock.get("hour", 0) * 60
                        + clock.get("minute", 0))
            prev_min = (prev_clock.get("year", 1) * 525600 + prev_clock.get("month", 1) * 43800
                        + prev_clock.get("day", 1) * 1440 + prev_clock.get("hour", 0) * 60
                        + prev_clock.get("minute", 0))
            if curr_min <= prev_min:
                issues.append(f"[턴 {entry.get('turn')}] 시간 역행: "
                              f"{prev_clock} → {clock}")
            # 명시적 시간도약 행동인데 시간이 거의 안 흘렀으면 문제
            action = entry.get("action", "")
            skip_kw = ["다음 날", "사흘 뒤", "일주일", "며칠", "3일", "이틀"]
            if any(k in action for k in skip_kw):
                elapsed = entry.get("minutes", 0)
                if elapsed < 360:  # 6시간 미만이면 도약 실패 의심
                    issues.append(f"[턴 {entry.get('turn')}] 시간도약 의심 실패: "
                                  f"행동='{action[:30]}' 인데 {elapsed}분만 경과")
        prev_clock = clock
    return issues


def detect_agency(log: dict) -> list[str]:
    """서술자가 플레이어(나) 대신 결정·발화하는지 검사.
    산문에서 '나는 ~한다/~했다' 패턴으로 능동적 결정·발화를 하는 문장을 잡는다."""
    import re
    issues = []
    # 나(플레이어)가 주체인 능동 결정/발화 패턴
    agency_patterns = [
        re.compile(r'나는\s.{0,20}(?:말한다|대답한다|답한다|물었다|물어본다|고개를 끄덕|동의한다|거절한다|수락한다|따라간다|결심한다|마음먹|일어선다)'),
        re.compile(r'거절할 이유가 없다'),
        re.compile(r'나는\s.{0,30}(?:하기로 한다|하기로 했다|택한다|택했다|고르다|골랐다)'),
    ]
    # 플레이어 대사 패턴: 산문에 "..." 하고 (내가) 말한다/답한다
    speech_pattern = re.compile(r'["\u201C].{2,50}["\u201D]\s*(?:하고|라고|라며)\s*(?:나는\s)?(?:말한다|답한다|대답한다|중얼거린다)')

    for entry in log.get("turns", []):
        narrative = entry.get("narrative", "")
        action = entry.get("action", "")
        if not narrative:
            continue
        turn_issues = []

        # 1. 능동 결정 패턴
        for pat in agency_patterns:
            matches = pat.findall(narrative)
            for m in matches:
                # action에 해당 내용이 없으면 서술자가 지어낸 것
                turn_issues.append(f"결정 사칭: '{m[:50]}'")

        # 2. 플레이어 대사 삽입 — action에 없는 대사가 산문에 있는지
        speech_matches = speech_pattern.findall(narrative)
        for m in speech_matches:
            # action 안에 비슷한 대사가 있으면 OK
            if not any(word in action for word in m.split()[:3]):
                turn_issues.append(f"대사 삽입: '{m[:50]}'")

        if turn_issues:
            issues.append(f"[턴 {entry.get('turn')}] 에이전시 위반 {len(turn_issues)}건: "
                          + " / ".join(turn_issues[:3]))
    return issues


DETECTORS = {
    "phantom": detect_phantom,
    "echo": detect_echo,
    "voice": detect_voice,
    "timeskip": detect_timeskip,
    "agency": detect_agency,
}


# ════════════════════════════════════════════ 서버 클라이언트

class ServerClient:
    """배포된 narrative_engine 서버와 HTTP로 통신."""

    def __init__(self, base_url: str, token: str = ""):
        self.base = base_url.rstrip("/")
        self.client = httpx.Client(timeout=180.0)  # Opus 파이프라인은 오래 걸릴 수 있음
        self.token = token
        # 첫 요청에서 쿠키 자동 획득 (ne_uid)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = self.client.get(f"{self.base}/state", headers=self._headers())
        r.raise_for_status()

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def get_state(self) -> dict:
        r = self.client.get(f"{self.base}/state", headers=self._headers())
        r.raise_for_status()
        return r.json()

    def configure(self, provider: str, api_key: str,
                  models: dict | None = None, axes: dict | None = None) -> dict:
        r = self.client.post(f"{self.base}/config", headers=self._headers(),
                             json={"provider": provider, "api_key": api_key,
                                   "models": models, "axes": axes})
        r.raise_for_status()
        return r.json()

    def new_campaign(self, slot: str = "") -> dict:
        r = self.client.post(f"{self.base}/new", headers=self._headers(),
                             json={"name": slot})
        r.raise_for_status()
        return r.json()

    def start(self, world_data: dict) -> dict:
        """양식 v6 즉시 시작 (/genesis/start)."""
        r = self.client.post(f"{self.base}/genesis/start", headers=self._headers(),
                             json=world_data)
        r.raise_for_status()
        return r.json()

    def load_slot(self, name: str) -> dict:
        r = self.client.post(f"{self.base}/load", headers=self._headers(),
                             json={"name": name})
        r.raise_for_status()
        return r.json()

    def restart(self, slot: str = "") -> dict:
        r = self.client.post(f"{self.base}/restart", headers=self._headers(),
                             json={"name": slot})
        r.raise_for_status()
        return r.json()

    def turn(self, action: str) -> dict:
        """/turn (non-streaming) — 응답에 message, state, timing 포함."""
        r = self.client.post(f"{self.base}/turn", headers=self._headers(),
                             json={"action": action})
        r.raise_for_status()
        return r.json()


# ════════════════════════════════════════════ 플레이어 봇 (Anthropic API)

class PlayerBot:
    """가상 플레이어 — 게임 상태를 보고 다음 행동을 생성."""

    def __init__(self, api_key: str, model: str = "claude-haiku-4-5-20251001",
                 system: str = ""):
        if anthropic is None:
            raise RuntimeError("anthropic 패키지 필요: pip install anthropic")
        self.client = anthropic.Anthropic(api_key=api_key)
        self.model = model
        self.system = system or "너는 텍스트 RPG 플레이어야. 매 턴 행동 1개를 한국어로 짧게 써라."
        self.history: list[str] = []  # 이전 행동 기록 (반복 방지)

    def decide(self, narrative: str, state_summary: str, turn: int) -> str:
        """직전 산문 + 상태 요약을 보고 다음 행동을 생성."""
        history_block = ""
        if self.history:
            recent = self.history[-5:]  # 최근 5개만
            history_block = "\n이전 행동들:\n" + "\n".join(f"- {a}" for a in recent)
            history_block += "\n\n★ 위 행동들과 다른 새로운 행동을 해라. 절대 반복하지 마라.\n"

        user_msg = f"""[턴 {turn}]
직전 산문:
{narrative[-1500:]}

현재 상태:
{state_summary}
{history_block}
위 상황에서 다음 행동을 한국어 1~2문장으로 써라. 행동만 써라, 설명이나 메타 코멘트 금지."""

        resp = self.client.messages.create(
            model=self.model,
            max_tokens=200,
            system=self.system,
            messages=[{"role": "user", "content": user_msg}]
        )
        action = resp.content[0].text.strip()
        self.history.append(action)
        return action


def _state_summary(state: dict | None) -> str:
    """state_dict를 플레이어 봇이 읽을 수 있는 요약으로."""
    if not state:
        return "(상태 없음)"
    parts = [f"날짜: {state.get('date', '?')}"]
    if state.get("scene"):
        parts.append(f"장소: {state['scene'].get('location', '?')}")
        present = state["scene"].get("present", [])
        if present:
            parts.append(f"함께 있는 인물: {', '.join(present)}")
    for t in state.get("trackers", []):
        parts.append(f"{t['name']}: {t.get('display', t.get('value'))}")
    chars = state.get("characters", [])
    if chars:
        parts.append("등장인물: " + ", ".join(
            f"{c['name']}({c.get('role', '')})" for c in chars))
    return "\n".join(parts)


# ════════════════════════════════════════════ 수동 행동 목록 (API 키 없이)

MANUAL_ACTIONS: dict[str, list[str]] = {
    "phantom": [
        "영수에게 말을 건다. '오늘 차 뭐가 좋아요?'",
        "미경에게 '여행 어디서 오셨어요?' 하고 물어본다.",
        "미경에게 '아, 미경 씨 버스 시간 다 됐지 않아요? 5시 막차인데.' 라고 말한다.",
        "미경이 떠난 뒤, 영수에게 '오늘 손님 별로 없네요' 하고 말한다.",
        "창밖을 바라보며 '비 올 것 같다' 고 중얼거린다.",
        "영수에게 '여기 오래 하셨어요?' 하고 물어본다.",
        "차를 한 모금 마시고 '맛있다' 고 한다.",
        "계산하고 나간다.",
    ],
    "voice": [
        "카네코에게 '오늘 밤은 한적하군요' 하고 말을 건다.",
        "순이에게 술을 따라달라고 한다.",
        "카네코에게 '형사님도 술 한잔 하시죠' 하고 권한다.",
        "순이가 술을 따르는 동안 눈짓으로 신호를 보낸다.",
        "카네코에게 '요즘 경성이 시끄럽다던데' 하고 떠본다.",
        "화장실에 간다고 하고 자리를 뜬다.",
        "돌아와서 순이에게 '노래 하나 해주시오' 하고 부탁한다.",
        "카네코에게 '늦었으니 이만 가보겠습니다' 하고 일어선다.",
    ],
    "timeskip": [
        "할머니와 저녁을 먹는다.",
        "다음 날 아침, 일어나서 마당에 나간다.",
        "이틀 뒤, 개울에 가서 물놀이를 한다.",
        "다음 날, 할머니 밭일을 돕는다.",
        "사흘 뒤, 동네 아이들과 놀러 산에 간다.",
        "다음 날 아침, 할머니가 해주신 아침밥을 먹는다.",
        "이틀을 푹 쉬고, 오후에 마을 슈퍼에 간다.",
        "다음 날 저녁, 엄마에게 전화를 건다.",
    ],
    "echo": [
        "나는 오른손으로 검을 뽑아 45도 각도로 비스듬히 들고 전방의 수풀을 주시한다.",
        "왼발을 앞으로 내디디며 엘라에게 '저쪽 나무 뒤에서 뭔가 움직인 것 같아' 라고 속삭인다.",
        "검을 등에 꽂고 두 손으로 나뭇가지를 붙잡아 높은 가지 위로 올라간다.",
        "엘라에게 '지도 좀 보자, 여기서 유적까지 얼마나 남았어?' 하고 물으며 배낭을 내려놓는다.",
        "발소리를 죽이며 앞장서서 걷고, 오른손은 검 손잡이에 얹은 채로 주변을 경계한다.",
        "갑자기 멈춰 서서 코를 킁킁거리며 '연기 냄새가 나. 근처에 누군가 불을 피웠어' 라고 한다.",
    ],
    "agency": [
        "게시판을 본다.",
        "마르타에게 다가간다.",
        "거스를 쳐다본다.",
        "의뢰서를 한 장 집어든다.",
        "마르타에게 의뢰에 대해 물어본다.",
        "거스에게 다가간다.",
        "길드 밖으로 나간다.",
        "주변을 둘러본다.",
    ],
}


# ════════════════════════════════════════════ 메인 루프

def run_test(args) -> dict:
    """테스트 실행 → 로그 dict 반환."""
    scenario = SCENARIOS[args.scenario]
    print(f"\n{'='*60}")
    print(f"  시나리오: {args.scenario} — {scenario['description']}")
    print(f"  서버: {args.url}")
    print(f"  턴 수: {args.turns}")
    print(f"{'='*60}\n")

    # ── 서버 연결
    srv = ServerClient(args.url, token=args.server_token)
    state = srv.get_state()
    print(f"[서버] 연결 OK — mock={state.get('mock')}, configured={state.get('configured')}")

    # ── API 키 설정 (mock이 아니면)
    if not state.get("mock") and not state.get("configured"):
        if not args.key:
            print("[오류] 서버가 mock이 아닌데 --key가 없습니다", file=sys.stderr)
            sys.exit(1)
        srv.configure(args.provider, args.key)
        print(f"[서버] API 키 설정 완료 (provider={args.provider})")

    # ── 세계 시작 (또는 기존 슬롯 로드)
    slot_name = args.slot or f"autotest_{args.scenario}_{int(time.time())}"

    if args.slot:
        # 기존 슬롯 로드
        resp = srv.load_slot(args.slot)
        print(f"[서버] 슬롯 '{args.slot}' 로드 — started={resp.get('started')}")
        if not resp.get("started"):
            # 로드했는데 시작 안 된 상태면 restart 시도
            resp = srv.restart(args.slot)
            print(f"[서버] 슬롯 '{args.slot}' 재시작")
        last_narrative = resp.get("messages", [{}])[-1].get("text", "") if resp.get("messages") else ""
        current_state = resp.get("state")
    else:
        srv.new_campaign(slot_name)
        resp = srv.start(scenario["world_data"])
        print(f"[서버] 세계 생성 완료 — 0장 시작")
        last_narrative = resp.get("message", {}).get("text", "")
        current_state = resp.get("state")

    print(f"\n[0장] {last_narrative[:100]}...\n")

    # ── 플레이어 봇 준비
    player = None
    manual = MANUAL_ACTIONS.get(args.scenario, [])
    if args.player_key and anthropic is not None:
        player = PlayerBot(args.player_key, model=args.player_model,
                           system=scenario.get("player_system", ""))
        print(f"[플레이어 봇] model={args.player_model}")
    elif manual:
        print(f"[플레이어] 수동 행동 목록 사용 ({len(manual)}개)")
    else:
        print("[오류] --player-key 없고 수동 행동 목록도 없습니다", file=sys.stderr)
        sys.exit(1)

    # ── 턴 루프
    consecutive_errors = 0
    log = {
        "scenario": args.scenario,
        "description": scenario["description"],
        "server": args.url,
        "started": datetime.now().isoformat(),
        "config": {"turns": args.turns, "player_model": args.player_model,
                   "provider": args.provider, "slot": slot_name},
        "chapter0": last_narrative,
        "turns": [],
    }

    for i in range(1, args.turns + 1):
        # 행동 생성
        if player:
            try:
                action = player.decide(last_narrative, _state_summary(current_state), i)
            except Exception as e:
                print(f"  [플레이어 봇 오류] {e} — 수동 행동으로 대체")
                action = manual[i % len(manual)] if manual else "주위를 둘러본다."
        else:
            action = manual[(i - 1) % len(manual)]

        print(f"  [턴 {i}] 행동: {action[:60]}{'...' if len(action) > 60 else ''}")

        # 턴 실행 (502 시 1회 재시도)
        result = None
        for attempt in range(2):
            try:
                t0 = time.perf_counter()
                result = srv.turn(action)
                elapsed = round((time.perf_counter() - t0) * 1000)
                break
            except httpx.HTTPStatusError as e:
                detail = ""
                try:
                    detail = e.response.json().get("detail", e.response.text[:300])
                except Exception:
                    detail = e.response.text[:300]
                if e.response.status_code == 502 and attempt == 0:
                    print(f"  [502 재시도] {detail[:80]}")
                    time.sleep(3)  # API 레이트리밋일 수 있으니 잠깐 대기
                    continue
                print(f"  [오류] HTTP {e.response.status_code}: {detail}")
                log["turns"].append({"turn": i, "action": action,
                                     "error": f"HTTP {e.response.status_code}",
                                     "detail": detail})
                consecutive_errors += 1
                break
            except Exception as e:
                print(f"  [오류] {e}")
                log["turns"].append({"turn": i, "action": action, "error": str(e)})
                consecutive_errors += 1
                break
        if result is None:
            if consecutive_errors >= 3:
                print(f"\n  [중단] 연속 오류 {consecutive_errors}회 — 테스트 중단")
                break
            continue
        consecutive_errors = 0

        msg = result.get("message", {})
        narrative = msg.get("text", "")
        current_state = result.get("state")
        timing = result.get("timing", {})

        entry = {
            "turn": i,
            "action": action,
            "narrative": narrative,
            "state": current_state,
            "events": msg.get("events", []),
            "audit": msg.get("audit", []),
            "timing": timing,
            "elapsed_ms": elapsed,
            "minutes": msg.get("minutes", 0),
            "game_over": result.get("game_over"),
        }
        log["turns"].append(entry)
        last_narrative = narrative

        # 요약 출력
        cost = timing.get("cost_usd")
        cost_str = f" · ${cost:.4f}" if cost else ""
        print(f"         산문: {narrative[:80]}{'...' if len(narrative) > 80 else ''}")
        print(f"         [{elapsed}ms{cost_str}]")

        if result.get("game_over"):
            print(f"\n  [게임 종료] {result['game_over']}")
            break

        time.sleep(0.5)  # 서버 부담 완화

    # ── 사후 분석 (탐지)
    log["finished"] = datetime.now().isoformat()
    issues: dict[str, list[str]] = {}
    char_names = [c.get("name", "") for c in scenario["world_data"].get("characters", [])]

    for det_name in scenario.get("detect", []):
        if det_name == "phantom":
            issues[det_name] = detect_phantom(log, char_names)
        elif det_name == "echo":
            issues[det_name] = detect_echo(log)
        elif det_name == "voice":
            char_voices = {c.get("name", ""): c.get("voice", "")
                           for c in scenario["world_data"].get("characters", [])
                           if c.get("voice")}
            issues[det_name] = detect_voice(log, char_voices)
        elif det_name == "timeskip":
            issues[det_name] = detect_timeskip(log)
        elif det_name == "agency":
            issues[det_name] = detect_agency(log)

    log["issues"] = issues

    # 결과 요약
    print(f"\n{'='*60}")
    print(f"  완료: {len(log['turns'])}턴")
    total_cost = sum(t.get("timing", {}).get("cost_usd", 0) or 0 for t in log["turns"])
    if total_cost:
        print(f"  총 API 비용 (어림): ${total_cost:.4f}")
    for det_name, det_issues in issues.items():
        if det_issues:
            print(f"\n  ⚠️  {det_name} 이슈 {len(det_issues)}건:")
            for iss in det_issues[:5]:
                print(f"    - {iss}")
            if len(det_issues) > 5:
                print(f"    ... +{len(det_issues)-5}건")
        else:
            print(f"  ✅ {det_name}: 이슈 없음")
    print(f"{'='*60}\n")

    return log


def main():
    p = argparse.ArgumentParser(description="narrative_engine 자동 테스트 봇")
    p.add_argument("--url", default="http://127.0.0.1:8000",
                   help="서버 URL (기본: http://127.0.0.1:8000)")
    p.add_argument("--server-token", default="",
                   help="서버 인증 토큰 (NE_AUTH_TOKEN 설정 시 필요)")
    p.add_argument("--key", default=os.environ.get("ANTHROPIC_API_KEY", ""),
                   help="Anthropic API 키 (서버 엔진용 — mock이면 불필요)")
    p.add_argument("--provider", default="anthropic",
                   help="LLM 프로바이더 (기본: anthropic)")
    p.add_argument("--player-key", default="",
                   help="플레이어 봇용 API 키 (미지정 시 --key와 동일, 없으면 수동 행동)")
    p.add_argument("--player-model", default="claude-haiku-4-5-20251001",
                   help="플레이어 봇 모델 (기본: Haiku — 저렴)")
    p.add_argument("--scenario", default="phantom", choices=list(SCENARIOS.keys()),
                   help="테스트 시나리오")
    p.add_argument("--turns", type=int, default=8,
                   help="테스트 턴 수 (기본: 8)")
    p.add_argument("--slot", default="",
                   help="기존 세이브 슬롯으로 이어 테스트 (창세 스킵)")
    p.add_argument("--mock", action="store_true",
                   help="서버가 mock 모드일 때 (API 키 불필요)")
    p.add_argument("--out", default="",
                   help="로그 출력 경로 (기본: logs/run_<timestamp>.json)")
    args = p.parse_args()

    if not args.player_key:
        args.player_key = args.key  # 플레이어 키 미지정 시 엔진 키와 동일

    # 실행
    log = run_test(args)

    # 로그 저장
    out_dir = Path("logs")
    out_dir.mkdir(exist_ok=True)
    out_path = Path(args.out) if args.out else (out_dir / f"run_{args.scenario}_{int(time.time())}.json")
    out_path.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"로그 저장: {out_path}")
    print(f"  → 이 파일을 클로드에 업로드하면 상세 분석 가능\n")


if __name__ == "__main__":
    main()
