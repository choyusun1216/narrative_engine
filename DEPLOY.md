# 배포 가이드 — 클라우드 멀티유저 + 모바일

narrative_engine 웹을 클라우드에 올려 **여러 사람이 각자 계정으로 플레이**하게 한다.
엔진은 그대로, `web/server.py`(얇은 FastAPI 래퍼)만 멀티테넌시·계정·HTTPS를 담당한다.

## 한 줄 요약 아키텍처
```
폰/PC 브라우저 ──HTTPS──> Caddy(자동 인증서) ──http──> uvicorn(web.server:app) ──> 영구 볼륨(/data)
                                                          │
   신원: 로그인 세션(ne_sess)=계정 / 없으면 익명(ne_uid)   ├─ saves/users/<uid>/<slot>/  (세이브)
   API 키: 세션 메모리 전용(디스크 저장 안 함)              └─ auth.db                     (계정·세션)
```
- **유저별 격리**: 요청마다 신원 쿠키로 자기 `Session`을 찾는다(`SessionManager`). 상태·세이브·키가 안 섞인다.
- **계정**: 이메일 매직링크 로그인 → 안정적 id(`acct-N`). 기기를 바꿔 같은 이메일로 로그인하면 세이브가 따라온다.
- **익명도 가능**: 로그인 없이 바로 플레이(진입장벽 0). 로그인하면 그 시점부터 계정 네임스페이스를 쓴다.
- **API 키 불변**: 키는 브라우저 localStorage ↔ 서버 메모리만. 디스크·DB·계정에 절대 저장하지 않는다.

## VPS 배포 — 단계별 (Docker + Caddy)

### 0. 준비물
- VPS 1대(Ubuntu 22.04+ 권장. DigitalOcean·Vultr·Hetzner 등 월 5~6$짜리면 충분).
- 도메인 1개(또는 서브도메인). 무료 도메인도 가능.
- (권장) SMTP 제공자 — 매직링크 메일 발송용. **LLM API 키는 불필요**(사용자가 각자 브라우저에서 입력).

### 1. 도메인 DNS 연결
도메인 관리에서 **A 레코드**를 VPS의 공인 IP로 지정한다. 예: `play.example.com → 203.0.113.10`.
(전파에 몇 분~수십 분. `ping play.example.com`으로 IP 확인.)

### 2. VPS에 접속 + Docker 설치
```bash
ssh root@<VPS_IP>
curl -fsSL https://get.docker.com | sh          # Docker + compose 플러그인
ufw allow 80 && ufw allow 443 && ufw allow OpenSSH && ufw --force enable   # 방화벽 80/443
```

### 3. 코드를 VPS로 올리기 (둘 중 하나)
- **git**(권장): 로컬에서 `git init && git add . && git commit -m init` 후 GitHub 등에 push →
  VPS에서 `git clone <repo> narrative_engine`. (이후 업데이트가 `git pull` 한 줄)
- **scp/rsync**: 로컬(이 PC)에서 `scp -r . root@<VPS_IP>:/root/narrative_engine`.

### 4. .env 작성 (도메인 + SMTP)
```bash
cd narrative_engine/deploy
cp .env.example .env
nano .env            # NE_DOMAIN 채우고, SMTP 줄 주석 해제해 채운다(운영 시 강력 권장)
```

### 5. 기동
```bash
cd narrative_engine/deploy        # .env 가 여기 있으므로 deploy 폴더에서 실행
docker compose up -d --build
```
Caddy가 Let's Encrypt 인증서를 자동 발급한다(80/443 열려 있어야 함). 1~2분 후 `https://<도메인>` 접속.

### 6. 확인 · 운영
```bash
docker compose ps                 # 두 컨테이너(app·caddy)가 up 인지
docker compose logs -f app        # 서버 로그 (턴 타이밍 등)
docker compose logs -f caddy      # 인증서 발급 로그
```
- **업데이트**: 코드 갱신(`git pull` 또는 scp) 후 `docker compose up -d --build` 다시.
- **백업**: 세이브·계정은 `ne_data` 볼륨에. `docker run --rm -v deploy_ne_data:/d -v $PWD:/b busybox tar czf /b/backup.tgz -C /d .` 로 통째 백업.
- **재시작/중지**: `docker compose restart` / `docker compose down`(볼륨은 보존).

## Oracle Cloud 무료 등급 — 단계별 (권장: 평생 무료)
위 VPS 절차와 docker 부분은 동일하다. Oracle만의 차이는 **VM 생성**과 **이중 방화벽** 두 가지.

### O-1. 인스턴스 생성
콘솔 → **Compute → Instances → Create instance**
- Image: **Canonical Ubuntu 22.04**
- Shape: **Ampere(ARM) `VM.Standard.A1.Flex`** 선택 → OCPU `1`, RAM `6GB` (Always Free 한도 4 OCPU·24GB 안).
  - ⚠️ "Out of capacity" 뜨면: 다른 Availability Domain로 바꾸거나, 잠시 후 재시도, 또는 x86 `VM.Standard.E2.1.Micro`(1GB)로 대체.
  - 우리 이미지는 멀티아키텍처라 **ARM/x86 둘 다 그대로 빌드**된다.
- SSH 키: 로컬 공개키 붙여넣기(`~/.ssh/id_*.pub`). 없으면 `ssh-keygen`으로 생성.
- Create. 만들어지면 **Public IP** 메모.

### O-2. 클라우드 방화벽 (Security List) — 80·443 열기
인스턴스의 서브넷 → **Security List → Add Ingress Rules**:
- Source `0.0.0.0/0`, IP Protocol `TCP`, Destination Port `80` → 추가
- 같은 방식으로 `443` 추가

### O-3. ⭐ VM 내부 방화벽 (Oracle Ubuntu의 함정)
Oracle Ubuntu 이미지는 iptables가 **SSH 빼고 전부 막아** 둔다. 클라우드 방화벽만 열면 안 되고 VM 안에서도 열어야 한다:
```bash
sudo iptables -I INPUT -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save        # 재부팅 후에도 유지 (없으면: sudo apt install -y iptables-persistent)
```
이 단계를 빼먹으면 "도메인 접속이 안 됨"의 99%다.

### O-4. 이후는 공통
DNS A 레코드 → Public IP 지정. 그다음 SSH 접속 후:
```bash
curl -fsSL https://get.docker.com | sh
git clone <레포> narrative_engine          # 또는 scp 업로드
cd narrative_engine/deploy
cp .env.example .env && nano .env          # NE_DOMAIN + SMTP
docker compose up -d --build               # ARM에서도 그대로 빌드(첫 빌드는 몇 분 걸릴 수 있음)
```
`https://<도메인>` 접속 → 끝. (Always Free 안에서 쓰면 과금 0, 가입 시 카드 인증만 필요.)

## 환경변수
| 변수 | 기본 | 설명 |
|---|---|---|
| `NE_SAVE_ROOT` | `./saves` | **영구 볼륨 경로.** 세이브(`users/`)와 계정 DB(`auth.db`)가 여기 산다. 컨테이너는 `/data`. |
| `NE_REQUIRE_HTTPS` | off | `1`이면 `/config`·`/auth` 평문 차단 + 쿠키 `Secure`. 프록시 뒤에서 `X-Forwarded-Proto`로 판별. |
| `NE_SESSION_TTL` | `1800` | 무활동 세션을 메모리에서 축출하는 초. 폐기돼도 다음 요청에 디스크 복원(키만 브라우저가 재주입). |
| `NE_HOST` | LAN(`0.0.0.0`) | 바인딩 주소. |
| `NE_AUTH_TOKEN` | off | 설정 시 **서버 전체**를 공유 토큰으로 잠금(계정과 별개의 단순 게이트). 비공개 데모용. |
| `NE_SMTP_HOST` 등 | off | 매직링크 **실제 메일 발송**. 미설정이면 로그인 링크가 응답(`dev_link`)·콘솔에 노출되니 **운영선 반드시 설정**. |

### SMTP 설정 예 (매직링크 메일)
```
NE_SMTP_HOST=smtp.sendgrid.net
NE_SMTP_PORT=587
NE_SMTP_USER=apikey
NE_SMTP_PASS=<키>
NE_SMTP_FROM=no-reply@example.com
```

## 영속화 — 무엇이 어디에
- **세이브·계정**: `NE_SAVE_ROOT` 볼륨. 컨테이너가 죽어도 `ne_data` 볼륨에 남는다.
- **API 키**: 어디에도 영속하지 않는다. 세션이 축출/재시작되면 브라우저가 `/config`로 다시 넣는다(설계상 정상).
- ⚠️ 따라서 **휘발성 서버리스(Vercel/Workers 등)는 부적합** — 볼륨이 붙는 곳(Fly.io·Railway·VPS)을 쓴다.

## 모바일
- 프런트는 이미 반응형(viewport + `@media`)이고 SSE 스트리밍을 쓴다. HTTPS 주소가 생기면 폰 브라우저로 바로 접속.
- SSE는 Caddy `flush_interval -1` + 서버 `X-Accel-Buffering: no`로 버퍼링을 막아 산문이 실시간으로 흐른다.
- "홈 화면에 추가"(PWA)는 후속 — 현재도 모바일 웹으로 완전 동작.

## 로컬에서 멀티유저 확인 (도메인 없이)
```bash
pip install -r requirements.txt
py web/server.py            # 같은 와이파이의 폰에서 http://<PC IP>:8000
```
HTTPS·계정 메일 없이도 익명 멀티유저·세이브 격리는 그대로 동작한다(쿠키 신원 기준).

## 테스트
```bash
py tests/test_web.py        # 멀티테넌시·격리 등 29각본
py tests/test_auth.py       # 계정 매직링크·동기화·격리 7각본
```
