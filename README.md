# PIXEL TRADING FLOOR · 데모 버전

13명의 픽셀 트레이더가 사무실에서 일하는 모습과, 실시간 바이비트 시세 기반의 모의 트레이딩 화면을 담은 정적 웹 데모입니다.

## 바로 열기

- 웹: https://ghddnjs2003-ship-it.github.io/pixel-trading-floor/
- 휴대폰은 세로 화면(9:16) 레이아웃으로 자동 전환됩니다. 강제로 켜려면 `?vertical=1`, 끄려면 `?vertical=0`.

## 구성

- `index.html` — 사무실(13인 데스크) 화면과 진입점
- `app.js`, `hq.js`, `stage.js`, `qr.js` — 사무실 연출·UI
- `style.css`, `hq.css` — 사무실 화면 스타일, `lite/lite.css` — 모바일·데모 레이어
- `lite/` — 서버 없이 도는 데모 엔진(모의 매매·차트·지표, `shim.js`가 `/api/*`를 가로챕니다)
- `lite/chart.js` — 픽셀 오피스 상단 차트는 **트레이딩뷰 공식 위젯 하나**(`BYBIT:BTCUSDT.P`). 2026-11-20 홍원 님 지시로 자체 캔버스 차트는 없앴고, 데모 트레이딩 탭(`lite/trading.js`)도 같은 위젯만 씁니다. 종목을 바꾸면 두 탭 위젯 심볼이 함께 바뀝니다
- `lite/context.js`, `lite/reports.js` — AI 요청에 싣는 **내 책·복기·국면·일정·고래·헤드라인** 문맥 조립과 **판정 리포트 아카이브**(이 브라우저, 복사·.md 저장)
- `lite/screener.js`, `lite/screener.css` — `[스크리너]` 탭(바이비트 무기한·현물 USDT 종목, 실시간 웹소켓 시세)
- `lite/global.js`, `lite/global.css` — 글로벌 시황: `[사무실]`·`[트레이딩]` 탭의 상단 슬림 전광판(36px)과 `[스크리너]` 탭의 7칸 요약 카드(좁은 화면은 한 줄 요약 칩 + 접기/펼치기)
- `lite/pro.js`, `lite/pro.css` — `[트레이딩]` 실전 기능 3종: 선물 수급 3대장(펀딩비·미결제약정·롱숏 비율), 손절 기준 수량 계산기, 모의 매매 성적표
- `lite/paperfeed.js` — 성적표 모달의 **🤖 30분봉 Gemini AI 모의매매 현황**. `backend/paper_loop.py`가 30분마다 남기는 `data/paper_state.json`·`data/paper_log.jsonl`을 읽어 모의 자본·마지막 스캔(관망/진입/청산)·승률·PF·킬스위치·판단 로그를 보여 줍니다(키는 서버 `.env`에만 있어 화면에 나오지 않습니다)
- `data/paper_state.json`, `data/paper_log.jsonl`, `data/paper_killswitch.json` — 모의매매 루프의 상태·판단 기록(모의 계좌 숫자만). 위 화면이 읽을 수 있게 저장소에 함께 커밋하고, 30분 루프가 갱신해 푸시합니다
- `lite/whale.js`, `lite/whale.css` — `[고래·일정]` 탭: 실시간 TRC20 고래 입출금(50만 달러 이상)과 이번 주 미국 주요 경제 일정
- `data/calendar.json` — 이번 주 미국 주요 지표(High·Medium)를 한국 시간·한국어로 담은 일정표. `scripts/update-global.py --calendar`가 만들고 `.github/workflows/update-global.yml`이 함께 갱신합니다
- `data/global.json` — 미 선물·달러 인덱스·원/달러 스냅숏(24시간 스파크 포함). `scripts/update-global.py`가 만들고 `.github/workflows/update-global.yml`이 10분마다 갱신합니다
- `backend/` — 선택 사항인 Python 서버. 13인 LLM 분석(무료 API·로컬 Ollama 공용 어댑터), **더블 S+MDS v7 룰 엔진**, **과거 캔들 백테스트**, **AI 맥락 필터**(Gemini가 M1 후보를 PASS/REJECT), **실시간 모의매매 루프**(`/api/paper`), **킬스위치**, **테스트넷 오토 모드**(모의 50 USDT로 바이비트 테스트넷에 실제 주문)가 있습니다. GitHub Pages에는 쓰이지 않습니다 — `backend/README.md`, 실행 안내는 [`TESTNET_AUTO.md`](TESTNET_AUTO.md).

## ✨ 픽셀 오피스 ◆ 정밀 분석 = Gemini AI 13인 (2026-11-20)

- `◆ 정밀 분석`을 누르면 브라우저 안 규칙 대신 **진짜 Gemini AI 13인 팀**(애널리스트 4 · 리서치룸 BULL/BEAR 2라운드 · ACE 결재 · 리스크 위원회 3 · PM 승인)이 회의하고 판정합니다. 말풍선·Agent Console·최종 판정이 모두 Gemini가 쓴 한국어입니다.
- 키는 **Cloudflare Worker Secret `GEMINI_API_KEY`** 에만 있습니다 — 브라우저 JS·저장소에 키가 없습니다. `lite/gemini.js`가 `https://pixel-global.jooyon124.workers.dev/ai-analyze`(POST)만 호출합니다. Worker·배포 방법은 `worker/README.md`.
- **숫자는 AI가 아니라 규칙이 정합니다.** Gemini는 방향·확신도·근거를 말하고, 진입·손절·목표·청산가는 `lite/brain.js`가 다시 계산합니다. 그래서 손절이 청산가 안쪽인지 보는 리스크 게이트와 화면 스키마가 그대로 유지됩니다(게이트 강등 시 HOLD).
- 판정 패널 머리에 **`✨ Gemini AI 통합 · 3.5 flash lite`** / **`체험 규칙 B안`** 배지로 이번 판정의 출처를 표시합니다(웹은 Gemini **1회 호출**이 13역할의 대사를 함께 쓰고, 역할별 13회 호출은 `backend/orchestrator.py`의 13인 분석입니다 — 배지에 마우스를 올리면 이 설명이 나옵니다).
- **내 책·복기·국면을 함께 심사합니다 (2026-11-20 P0)** — `lite/context.js`가 이 브라우저에 이미 있는 데이터를 모아 AI 요청에 싣습니다: 모의계좌 잔고·보유 포지션(`lite/paper.js`), 최근 청산 3건에서 만든 복기 3줄, 시장 국면(5분봉 ATR 비율·ATR% 백분위·추세강도, 공포탐욕), 경제 일정(`data/calendar.json`), 고래 입출금, 헤드라인. Worker가 이 중 필요한 값만 Gemini 프롬프트에 넣습니다(`worker/ai-part.js`의 `aiContext`). 없는 자료는 `입력: 없음`으로 남겨 AI가 지어내지 않게 합니다.
- **판정 권위 통일** — AI는 이제 **규칙이 선 방향을 뒤집지 않습니다.** 규칙 편향과 반대 방향을 AI가 고르면 진입 대신 관망(`AI_VS_RULE`)으로 두고 그 사실을 콘솔·판정 패널에 적습니다. 숫자(진입·손절·목표·청산)는 여전히 규칙이 정합니다.
- **📄 리포트 아카이브** — 분석이 끝날 때마다 판정 한 장을 이 브라우저에 남기고(최근 10장, `lite/reports.js`), 판정 패널의 **`📄 리포트`** 버튼에서 다시 보고 **복사**하거나 **`.md` 저장**할 수 있습니다. 서버(`backend/reports.py`)는 13인 분석 1회를 `data/reports/`에 md·json으로 남깁니다.
- 응답 실패·무료 한도(429)·연결 오류면 **체험 규칙(B안)으로 자동 폴백**해 화면이 멈추지 않습니다. 프론트는 15초 쿨다운, 시연(`?kiosk=1`)·`?ai=0`에서는 AI를 부르지 않습니다.
- 모델 폴백 `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`(실사이트에서 3.1로 자동 전환되는 것까지 확인). 응답 2~4초.
- **분석과 진입은 따로 (2026-11-20 홍원 님 요청)** — `◆ 정밀 분석`은 판정까지만 하고 모의 포지션을 자동으로 열지 않습니다. 판정이 BUY/SELL이고 리스크 게이트를 통과하면 `lite/engine.js`가 진입 계획만 `pendingEntry`로 잡고 `entry:ready` 이벤트로 알리며, 판정 패널(휴대폰은 판정 줄 아래)의 **`🚀 모의 진입`** 버튼을 눌렀을 때(`POST /api/positions/enter`)만 `lite/paper.js`가 포지션을 엽니다. HOLD·게이트 탈락·소개 화면 시연(`?kiosk=1`)에서는 버튼이 나오지 않고, 새 분석을 시작하면 이전 계획은 버려집니다.

## 글로벌 시황

- `[사무실]`·`[트레이딩]` 탭 — 화면 맨 위에 한 줄 전광판: NQ 선물 · ES 선물 · DXY · 원/달러 · 김프 · BTC 도미넌스 · 공포탐욕
- `[스크리너]` 탭 — 필터 줄 아래 7칸 요약 카드: 미 선물은 24시간 스파크라인, 도미넌스는 BTC/ETH 비중 막대, 공포탐욕은 게이지. 좁은 화면(≤820px)에서는 카드가 기본으로 접혀 한 줄 요약 칩만 보이고, `카드 펼치기` 버튼으로 전체 카드를 폅니다(선택은 브라우저에 기억).
- 값은 서버 없이 브라우저가 직접 받습니다: 업비트 웹소켓 실시간 체결가 + 코인베이스 달러(60초)로 김프, CoinGecko `/api/v3/global`(3분, 429면 Coinlore로 자동 전환), alternative.me 공포탐욕(10분).
- 업비트 REST·웹소켓은 사이트 주소(Origin)당 호출 수가 작아, 붙지 못하면 빗썸 공개 시세로 물러나 김프를 계속 계산합니다(카드에 출처를 그대로 표시).
- 미 선물(NQ·ES)·달러 인덱스·원/달러는 야후 파이낸스에 CORS 헤더가 없어 브라우저가 직접 못 받습니다. 그래서 Cloudflare Worker(`https://pixel-global.jooyon124.workers.dev/global.json`, 45초 캐시·CORS 허용)가 대신 받아 내주고, 페이지는 1분마다 그 값을 다시 받습니다. 워커가 막히면 GitHub Actions가 커밋해 둔 `data/global.json` 스냅숏으로 물러납니다(그때는 스냅숏의 `updatedAt`이 곧 값의 나이).
- 값이 30분보다 낡으면 SYNC 표시가 노랗게 바뀝니다.

## 실전 기능 3종 (`[트레이딩]`, `lite/pro.js`)

- **선물 수급 3대장** — 차트 위 서브바. 펀딩비와 다음 정산 카운트다운(1초 틱), 미결제약정 규모·24시간 변동률·스파크라인, 롱/숏 계정 비율 게이지. 바이비트 V5 공개 API(`/v5/market/tickers`·`/open-interest`·`/account-ratio`)에서 키 없이 받아 30초마다 갱신하고, 종목을 바꾸면 즉시 다시 받습니다. 한 엔드포인트가 실패해도 나머지는 그대로 보이고 상태 줄에 `OI 지연`처럼 표시합니다.
- **손절 기준 수량 계산기** — 주문 패널의 `[손실 한도 | 증거금 직접]` 토글. 최대 손실 금액(모의 잔고 0.5%·1%·2% 칩)과 손절가만 넣으면 진입 수량·필요 증거금·손익비를 계산해 주문 증거금에 자동으로 넣습니다. 손실 한도 모드에서는 증거금 직접 입력칸을 접습니다.
- **모의 매매 성적표** — 마켓바의 `📊 매매 성적`. 실제 모의 계좌 체결 기록으로 누적 수익·승률·평균 손익비·MDD·수익 곡선·최근 복기 표를 집계합니다(기간 오늘/7일/30일/전체). 거래가 없으면 빈 상태 안내만 보여 줍니다.
- **🤖 30분봉 Gemini AI 모의매매 현황** — 같은 모달 안, 모의 계좌 카드 아래. 백엔드 `paper_loop`의 최신 스냅숏(모의 자본 10,000 USDT·마지막 스캔·체결·승률·PF·킬스위치)과 봉별 판단 로그(관망/진입/청산 + Gemini PASS/REJECT)를 읽기 전용으로 보여 줍니다. 모달을 열 때 새로 받고, 열어 둔 동안 60초마다 갱신합니다.

## 체험판 판정 규칙 (2026-11-20 B안 확정, `lite/brain.js`)

- **익절 +20% / 손절 −30%(손익비 0.67)** — 증거금 기준(100배에서 가격 +0.2%/−0.3%). 손익분기 승률 **60%**이고, 손절이 청산가(−0.5%)보다 앞에 있습니다. (기존 +15%/−30%는 손익분기 67%라 61% 승률이면 손실 구간이었습니다.)
- **관망(HOLD)은 두 경우만** — 1시간 추세가 불명확(EMA50 ±0.1% 안)하거나 RSI 추격(롱 75 이상·숏 25 이하) 구간이면 진입하지 않고 관망합니다. 트리거(6시간 박스 돌파·볼린저 되돌림)는 **있으면 확신도 가점, 없어도 추세가 서 있으면 진입**합니다(`RULES.requireTrigger: false`). 화면에는 `HOLD`와 함께 왜 거뒀는지·다음에 볼 조건이 표시됩니다.
- 실측(OKX BTC 5분봉 3,785봉·약 15일, 100배): 옛 15/30(전부 진입) 승률 61.4%·손익분기 67%로 마이너스, A안(20/20·트리거까지 요구) 47.6%로 마이너스, **B안(20/30·트리거 없는 추세 진입 허용) 승률 57.5%·건당 기대 +0.94%p**(2시간 보유 기준 62.7%·+2.05%p). 표본이 짧아 확정된 엣지가 아니라 참고값입니다.

## 고래·일정 (`lite/whale.js`)

- **실시간 고래 입출금** — TRC20 USDT 이체 중 **50만 달러(≈7억원) 이상**만 모아 30초마다 새로 훑습니다.
  - 이체 목록은 TronGrid 공개 API(`/v1/contracts/{USDT}/events`, 한 번에 200건)에서 받습니다. 키 없이 1초에 1회까지 허용되어 장 사이를 1.1초씩 띄웁니다.
  - 거래소 이름표(`Binance-Hot 16`, `Bybit`, `Bitfinex` …)는 TronScan 공개 API에서 90초에 한 장씩 받아 **주소 → 이름** 표를 쌓아 두고 모든 줄에 함께 씁니다(TronScan은 익명 호출을 자주 막아 429면 4분 쉽니다).
  - 한 장이 1~3초 분량이라 흐름 전체를 볼 수는 없습니다. 그래서 훑은 것 중 50만 달러 이상만 최근 3시간·26건까지 쌓아 두고, 화면의 `최근 15분 N건 · 합계` 는 **관측된 것 기준**입니다.
  - 원화는 `data/global.json`의 원/달러(없으면 글로벌 시황의 실시간 환율)로 환산하고, 환율이 없으면 달러만 보여 줍니다. 줄을 누르면 tronscan.org의 그 거래가 새 탭으로 열립니다.
- **이번 주 경제 일정** — `data/calendar.json`. 미국 지표 중 중요도 ★★(Medium)·★★★(High)만, 한국 시간(KST)·한국어로 보여 줍니다.
  - 오늘은 노란 띠로 강조하고, 다가오는 일정은 `3시간 15분 뒤`처럼 10초마다 다시 세며, 지난 일정은 흐리게 `완료`로 바꿉니다. 예상·이전 값이 있으면 함께 적습니다.
  - 일정표가 이번 주 것이 아니면(자동 갱신이 멈췄으면) 화면에 그 사실을 밝힙니다.
- 휴대폰(≤900px)에서는 실시간 고래가 먼저, 일정이 아래로 쌓입니다. 탭을 벗어나면 TronGrid·TronScan 호출과 타이머를 모두 멈춥니다.

## 🤖 테스트넷·데모 오토 모드 (2026-11-23)

30분봉 후보1(M1)이 서고 Gemini가 PASS를 주면 **바이비트 테스트넷 또는 Demo Trading**에 모의 50 USDT로
시장가 주문을 냅니다(손절 3ATR·목표 4R·레버리지 3배, 주문에 TP/SL 동봉). **실돈은 움직이지 않습니다** —
주소가 `api-testnet.bybit.com`(테스트넷)·`api-demo.bybit.com`(데모) 두 곳으로만 고정되어 있고
메인넷 주소·`BYBIT_TESTNET=false`는 코드가 거부합니다.

- 한국 IP에서 테스트넷 키 발급이 막혀(10024) 있을 때는 `backend\.env`에 `BYBIT_DEMO=true`(또는
  `BYBIT_ENV=demo`)를 넣고 Demo Trading 키를 씀니다 — 둘 다 켜져 있으면 데모가 우선합니다.

- 집 PC(Windows)에서 더블클릭으로 돌리는 3개 파일: `run_testnet_auto_mock.bat`(드라이런 1회) ·
  `run_testnet_auto_status.bat`(상태) · `run_testnet_auto.bat`(30분 봉마다 자동 · 1분마다 상태 한 줄 · 상황 맞춤 감시)
- **포지션 보유 중에는 5초마다 현재가**를 보고 +1.5R에서 50% reduce-only 분할 익절 + 손절을 본절(진입 +0.1%)로
  이동합니다(소액이라 최소 주문 수량 미달이면 본절 이동만). AI는 여전히 새 M1 후보에서만 부릅니다.
- 코드: `backend/testnet_auto.py` · 주문 클라이언트: `backend/bybit_client.py` · 테스트: `backend/test_testnet_auto.py`
- 데모는 테스트넷과 다른 계좌라 상태·로그도 `*.demo`로 따로 쌓입니다. 데모에서 청산 손익 조회가 제한되면
  청산은 기록하고 손익만 '미확인'으로 남기며 루프는 계속 돕니다.
- 모의매매(`paper_loop`, `data/paper_*.json`)와는 **파일부터 분리**되어 있어 서로를 건드리지 않습니다.
- 단계·한계·오류 대처는 [`TESTNET_AUTO.md`](TESTNET_AUTO.md).

### 데모 전용 AI 자율 실험 모드 (AI가 스스로 판단)

기존 오토 모드가 '후보1 규칙 + AI 심사'라면, 이 모드는 **기계 규칙 없이 AI가 직접** 15분봉·4시간봉을 읽고
`LONG`/`SHORT`/`HOLD`와 손절·목표 배수(1.5~3.0)를 정해 데모 계좌에 주문하고, 보유 중에는 AI가
`HOLD`/`CLOSE`를 판단합니다. 하루 최대 4회 진입 · 일일 손실 10% 킬스위치 · 레버리지 3배 상한 ·
TP/SL 동봉 · 메인넷 차단이며 기록은 `data/demo_ai_experiment_*`로만 남습니다(paper·testnet_auto 무관).

- 집 PC: `run_demo_ai_experiment.bat` 더블클릭(15분 봉 마감 +60초 판단 · 1분마다 상태 한 줄)
- 코드: `backend/demo_ai_experiment.py` · 테스트: `backend/test_demo_ai_experiment.py`
- 안내: [`DEMO_AI_EXPERIMENT.md`](DEMO_AI_EXPERIMENT.md)

### 델타 1h 규칙 모드 (`--mode delta`, 2026-12-03)

코인 가이드북 전수 분석(234개 콘텐츠)에서 **유일하게 아웃샘플을 통과한 정량 규칙**을 데모에서 따로 검증합니다.
AI를 부르지 않고 **1시간봉 EMA12/26 교차 + 6봉 거래량 델타(±15%)** 로 진입하고 **2 ATR 손절 · 반대 크로스 청산**입니다.
진입 전 **변동성 비중**(ATR%가 평소의 1.5배면 위험 절반, 2배면 진입 금지)과 **청산가까지 거리** 검사를 통과해야 합니다.
기록은 `data/demo_ai_experiment_*delta*`로 따로 쌓여 AI 모드 성적과 섞이지 않습니다.

- 집 PC: `run_demo_delta_experiment.bat` 더블클릭(1시간 봉 마감 +60초 · 1분마다 상태 한 줄)
- 코드: `backend/strategy.py`(`DeltaParams`·`delta_series`·`ema_cross_delta_signals`·`backtest_delta`) · `backend/risk.py`(`size_scale`·`liquidation_guard`)
- 테스트: `backend/test_delta.py` · `backend/test_demo_delta.py` · `backend/test_risk_guard.py`

### 데모 전용 타 AI(B안) 박스 물타기(DCA) 실험 모드 (2026-12-03 업그레이드)

리치 트레이딩 컨트롤러의 `dcaRules`·`followRules`를 바탕으로, 1차 진입을 **타 AI 에이전트 방식(B안)** 으로
바꾼 물타기 엔진입니다. **1시간봉 24봉 박스 + 5분봉 RSI14·볼린저(20, 2.0σ)·EMA(20/50/200)** 로 후보를 만들고
Gemini가 **BULL/BEAR 양측을 정리한 뒤 LONG/SHORT/HOLD**를 고릅니다(키가 없으면 기술 점수).
익절은 평단 대비 **증거금 +10% 전량**(타 AI처럼 빠른 회전, `--split-tp`면 기존 2단계 분할),
**손실 상한은 그 판 자본의 15%(기본)** 로 1~4차 어느 단계든 닿으면 즉시 reduce-only 청산하고,
상한이 청산가보다 안쪽이면(보통 2차부터) 거래소 STOP도 함께 겁니다 → 4차 올인(-79%) 한 방을 막습니다. 2·3·4차는 증거금 -25/-40/-60%에서
RSI14·볼린저(20, 2.5σ) 조건(강제선 -40/-60/-80%)으로 15%/33%/100% 추가, 4차 뒤 자동 손절도 유지됩니다.
원본 리치식 진입은 `--strategy rich`. **데모 전용**이고 기록은 `data/demo_dca_*`로만 남습니다.

- 집 PC: `run_demo_dca_experiment.bat` 더블클릭(포지션 없으면 30초 · 있으면 **5초** 현재가 감시 · 1분 상태 한 줄 · 5분봉 마감마다 1차 판단)
- 코드: `backend/demo_dca_experiment.py` · 테스트: `backend/test_demo_dca_experiment.py`
- 안내: [`DEMO_DCA_EXPERIMENT.md`](DEMO_DCA_EXPERIMENT.md) — 손실 상한을 읽는 법(15%면 대개 1~2차에서 판이 끝남,
  4차까지 보려면 `--max-loss-pct 45`, 타 AI 화면처럼 `12.4`)과 원본 그대로 맞추는 옵션도 적어 두었습니다.
- 같은 데모 계좌에서 오토 모드·AI 실험과 **동시에 켜지 마세요**(다른 엔진 잠금을 감지해 실행을 거부합니다).

## 배포

GitHub Pages는 `gh-pages` 브랜치의 내용을 그대로 올립니다. 파일을 고칠 때는 `main`과 `gh-pages` 두 브랜치를 같은 내용으로 맞춰 주세요(`git push origin main:gh-pages`).

## 참고

- 고래 입출금·경제 일정은 공개 API의 관측값입니다. 모든 이체를 빠짐없이 보여 주는 목록이 아니며, 투자 조언이 아닙니다.

- 실시간 시세는 바이비트 공개 웹소켓(`wss://stream.bybit.com/v5/public/linear`)에서 받습니다.
- 스크리너는 `wss://stream.bybit.com/v5/public/linear`·`/spot`의 `tickers.{종목}`을 구독해 가격·24h 등락률·거래대금을 즉시 갱신하고, 전체 목록은 45초마다 REST로 보충합니다. 스크리너 탭을 벗어나면 소켓을 닫습니다.
- `.env.example`은 형식만 있는 빈 예시이며 실제 키는 포함되어 있지 않습니다.
- 글로벌 시황 값은 각 거래소·지수 제공처의 지연 시세입니다. 투자 조언이 아닙니다.
