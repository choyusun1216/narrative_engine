# narrative_engine 웹 — 프로덕션 컨테이너
FROM python:3.12-slim

WORKDIR /app

# 의존성 먼저 (레이어 캐시)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 앱 코드
COPY . .

# 영구 볼륨 마운트 지점 — 세이브(saves/users/...)와 계정 DB(auth.db)가 함께 산다
ENV NE_SAVE_ROOT=/data \
    NE_HOST=0.0.0.0 \
    NE_REQUIRE_HTTPS=1 \
    PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8000

# uvicorn으로 직접 기동 (web.server:app 은 모듈 레벨 — main()의 브라우저 자동열기 우회)
CMD ["python", "-m", "uvicorn", "web.server:app", "--host", "0.0.0.0", "--port", "8000", "--log-level", "warning"]
