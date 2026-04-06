# CloneTrading 아키텍처

## 한 줄 요약

유튜버/블로거의 투자 콘텐츠를 LLM으로 분석하여 매매 규칙을 추출하고, 시장 상태에 맞는 규칙이 발동되면 자동매매하는 봇.

---

## 전체 흐름

```
┌──────────────────────────────────────────────────────────────────┐
│                        콘텐츠 소스                                │
│   YouTube  │  Naver 블로그  │  Notion  │  SQLite DB  │  로컬 md   │
└──────┬───────────┬───────────┬──────────┬────────────┬───────────┘
       │           │           │          │            │
       ▼           ▼           ▼          ▼            ▼
┌──────────────────────────────────────────────────────────────────┐
│  ① INGEST                                                       │
│  BaseScraper → 소스별 구현체 → wiki/raw/{source_id}/*.md 저장     │
└──────────────────────────────┬───────────────────────────────────┘
                               │
                               ▼
┌──────────────────────────────────────────────────────────────────┐
│  ② COMPILE                                                      │
│  WikiCompiler → RuleExtractor(LLM) → RuleMerger → Indexer       │
│  wiki/raw/*.md  →  "이 조건이면 이렇게 매매하라"  →  wiki/rules/  │
└──────────────────────────────┬───────────────────────────────────┘
                               │
                               ▼
┌──────────────────────────────────────────────────────────────────┐
│  ③ SIGNAL                                                       │
│                                                                  │
│  MarketStateProvider ─────────────────────────────┐              │
│   · US: yfinance (VIX, S&P, 섹터 ETF)            │              │
│   · KR: pykrx (KOSPI, KOSDAQ)                     │              │
│   · Crypto: CCXT/Binance (OHLCV, 펀딩, OI)        │              │
│   · + RegimeDetector (close vs MA200 → bull/bear)  │              │
│   · + DirectionExtractor (스트리머 방향성)           │              │
│                                                    ▼              │
│                                              시장 상태 dict        │
│                                                    │              │
│  RuleMatcher(LLM) ◄───────────────────────────────┘              │
│   · wiki/rules/ 로드 → LLM이 현재 시장과 매칭                      │
│   · confidence ≥ 0.5 인 규칙만 사용                                │
│                    │                                              │
│                    ▼                                              │
│         ┌─── Spot 시장 ───┐  ┌─── Crypto 선물 ──────────────┐    │
│         │ SignalAggregator │  │ FuturesSignalAggregator      │    │
│         │ · 규칙 가중 합산  │  │ · 규칙 투표 (long/short/flat) │    │
│         │ · 포트폴리오 최적화│  │ · 스트리머 방향성 투표         │    │
│         │ · 종목별 비중 산출│  │ · TV webhook alert 투표       │    │
│         │                  │  │ · 레짐(bull/bear) 투표        │    │
│         └────────┬─────────┘  │ · 최종 방향 + TP/SL/레버리지  │    │
│                  │            └──────────────┬────────────────┘    │
│                  ▼                           ▼                    │
│           wiki/signals/                wiki/signals/              │
└──────────────────┬───────────────────────────┬───────────────────┘
                   │                           │
                   ▼                           ▼
┌──────────────────────────────────────────────────────────────────┐
│  ④ TRADE                                                        │
│                                                                  │
│  ┌─── Spot ──────────┐  ┌─── Futures ───────────────────────┐   │
│  │ TradeExecutor      │  │ FuturesTradeExecutor              │   │
│  │  · TradeSafety     │  │  · FuturesTradeSafety             │   │
│  │  · DrawdownGuard   │  │  · DrawdownGuard                  │   │
│  └────────┬───────────┘  └──────────────┬────────────────────┘   │
│           │                             │                        │
│           ▼                             ▼                        │
│  ┌──────────────┐  ┌───────────┐  ┌──────────────────────────┐  │
│  │ PaperBroker  │  │ KISBroker │  │ CCXTFuturesBroker (OKX)  │  │
│  │ (시뮬레이션)  │  │ (US/KR)   │  │ (크립토 선물)             │  │
│  └──────────────┘  └───────────┘  └──────────────────────────┘  │
└──────────────────────────────────────────────────────────────────┘
                               │
                               ▼
┌──────────────────────────────────────────────────────────────────┐
│  ⑤ VERIFY                                                       │
│  VerificationTracker                                             │
│   · 과거 신호 vs 실제 가격 비교                                    │
│   · 선물: TP/SL 도달 순서로 HIT/MISS 판정                         │
│   · 규칙 confidence Bayesian 업데이트                              │
│   · confidence < 0.3 → 자동 deprecated                            │
└──────────────────────────────────────────────────────────────────┘
```

---

## 모듈 상세

### 1. Ingest (`ct/ingest/`)

콘텐츠 소스에서 새 글/영상을 수집하여 wiki/raw/에 markdown으로 저장.

```
ct/ingest/
├── base.py          # BaseScraper ABC (run, fetch, save)
├── registry.py      # type → Scraper 클래스 매핑
├── youtube.py       # YouTube 자막 수집
├── naver_blog.py    # 네이버 블로그 크롤링
├── notion.py        # Notion API 블록 수집
├── sqlite_db.py     # 불장단타왕 라이브 요약본 DB 직접 수집
├── local_md.py      # 로컬 markdown 파일 수집
└── tradingview.py   # TradingView 아이디어 수집
```

**작동 방식:**
1. `config/sources.yaml`에서 소스 목록 로드
2. 소스 type에 맞는 Scraper 인스턴스 생성
3. `last_fetched` 이후 새 콘텐츠만 수집
4. `wiki/raw/{source_id}/{date}-{id}.md`로 저장 (frontmatter 포함)

### 2. Compile (`ct/knowledge/`)

raw 콘텐츠를 LLM으로 분석하여 조건부 매매 규칙을 추출.

```
ct/knowledge/
├── compiler.py          # WikiCompiler: 파이프라인 오케스트레이터
├── rule_extractor.py    # RuleExtractor: LLM으로 규칙 추출
├── rule_merger.py       # RuleMerger: 기존 규칙과 병합/중복 제거
├── rule_interactions.py # RuleInteractionDetector: 충돌/보강/체인 감지
└── indexer.py           # Indexer: wiki/INDEX.md 자동 생성
```

**규칙 파일 구조 (wiki/rules/*.md):**
```yaml
---
name: "VIX 30 이상이면 방어주 전환"
condition: "VIX > 30"
action: "XLU, XLP, SHY 비중 확대"
confidence: 0.75          # Bayesian update: (hits+1)/(hits+misses+2)
hit_count: 5
miss_count: 1
sources: [syuka, bulja]
market: us
# 크립토 선물 전용 필드
direction: short
entry_zone: "95000-96000"
tp: "91000"
sl: "97500"
max_leverage: 3
---
상세 설명 본문...
```

**규칙 간 상호작용:**
- **충돌**: 같은 종목에 대해 매수/매도 동시 발동 → 높은 confidence 우선
- **보강**: 서로 다른 소스가 같은 방향 → confidence boost
- **체인**: A 규칙 발동 → B 규칙 조건 충족 → 복합 전략

### 3. Signal (`ct/signals/`)

시장 데이터를 조회하고, 규칙을 매칭하여 매매 신호를 생성.

```
ct/signals/
├── market_state.py        # MarketStateProvider: 시장 데이터 수집
├── regime.py              # RegimeDetector: 상승장/하락장 판별
├── rule_matcher.py        # RuleMatcher: LLM으로 규칙-시장 매칭
├── aggregator.py          # SignalAggregator / FuturesSignalAggregator
├── direction_extractor.py # DirectionExtractor: 스트리머 방향성 추출
└── optimizer.py           # PortfolioOptimizer: 포트폴리오 최적화
```

#### 레짐 감지 시스템 (Phase 7)

```
                 OHLCV 1500봉
                      │
                      ▼
              ┌───────────────┐
              │ RegimeDetector │
              │               │
              │  close > MA200 │──── YES ──→ Bull (상승장)
              │       ?       │              → long_score += weight
              │               │
              │  close < MA200 │──── YES ──→ Bear (하락장)
              │               │              → short_score += weight
              └───────────────┘

  상승장: 홀딩 (B&H)       하락장: 숏 전략 실행 (오름숏 등)
```

**324개 조합 백테스트 결과:**
- 최적 레짐: `price > MA200` (6/6 코인 alpha 달성)
- 최적 전략: 오름숏(하락추세) TP5%/SL2%/48bar hold
- OOS 평균: +91.7%, alpha +152.2%p vs B&H, Sharpe 3.77

#### 선물 투표 시스템 (FuturesSignalAggregator)

```
                    투표 소스                    가중치
              ┌──────────────────┐
              │ 1. 규칙 매칭      │   confidence × match_score
              │ 2. 스트리머 방향성  │   confidence (0-1)
              │ 3. TV webhook    │   alert_weight × 0.3
              │ 4. 레짐 투표      │   confidence × 0.5
              └────────┬─────────┘
                       │
                       ▼
              long_score  vs  short_score  vs  flat_score
                       │
                       ▼
              방향 결정 + 사이즈/레버리지/TP/SL 산출
                       │
                       ▼
                 FuturesSignal
```

### 4. Broker (`ct/broker/`)

매매 주문 실행 및 안전장치.

```
ct/broker/
├── base.py         # BaseBroker ABC
├── paper.py        # PaperBroker: 시뮬레이션 (기본값)
├── kis.py          # KISBroker: 한국투자증권 US/KR
├── ccxt_broker.py  # CCXTBroker (spot) + CCXTFuturesBroker (OKX 선물)
├── executor.py     # TradeExecutor / FuturesTradeExecutor
└── safety.py       # TradeSafety / FuturesTradeSafety / DrawdownGuard
```

**안전장치:**

| 항목 | Spot (US/KR) | Crypto 선물 |
|------|-------------|------------|
| 기본 모드 | Paper (시뮬) | Paper (시뮬) |
| 최대 단일 주문 | $50K / 5000만원 | $10K |
| 일일 주문 한도 | 30건 | 30건 |
| 낙폭 가드 | -25% → 축소 | -25% → 점진적 디레버리지 |
| 레버리지 | — | 최대 5x 하드캡 |
| 포지션 비중 | — | 30% 한도 |
| 청산가 | — | 5% 이내 진입 거부 |
| 시장 시간 | US/KR 장중만 | 24/7 |

**DrawdownGuard 작동:**
```
현재 낙폭           포지션 유지 비율
  0% ~ -10%         100% (정상)
-10% ~ -15%          50% (절반 축소)
-15% ~ -20%          20% (대부분 축소)
-20% ~               0% (전량 청산)
```

### 5. Verify (`ct/verify/`)

과거 신호의 실제 성과를 추적하여 규칙 신뢰도를 업데이트.

```
신호 발생 → 7일 후 검증
  · Spot: 목표가 도달 여부 + 방향 일치 확인
  · Futures: TP/SL 도달 순서로 HIT/MISS 판정
      → HIT: TP 먼저 도달
      → MISS: SL 먼저 도달 또는 방향 반대
  · 규칙 confidence Bayesian 업데이트
      confidence = (hits + 1) / (hits + misses + 2)
  · confidence < 0.3 → deprecated
```

### 6. Webhook (`ct/webhook/`)

TradingView 차트의 Pine Script alert을 수신하여 보조 신호로 활용.

```
TradingView Pine Script
    │ HTTP POST
    ▼
┌──────────────────┐
│ FastAPI 서버      │  ← HMAC 검증 + rate limiting
│  /api/tv-alert   │
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ WebhookProcessor │  ← SQLite 이벤트 로그
│  → TVAlert 파싱   │
│  → 방향/패턴 추출  │
└────────┬─────────┘
         │
         ▼
FuturesSignalAggregator에 보조 투표 (가중치 0.3)
```

### 7. Notify (`ct/notify/`)

Telegram 봇으로 알림 전송: 신호 발생, 매매 체결, 검증 결과, 모닝 리포트.

---

## Knowledge Base (wiki/)

Karpathy-style markdown wiki. Obsidian에서 직접 열어볼 수 있음.

```
wiki/
├── raw/                    # 원본 콘텐츠
│   ├── syuka/              #   소스별 디렉토리
│   │   ├── 2024-01-15-xxx.md
│   │   └── ...
│   └── bulja/
├── rules/                  # 추출된 규칙 (LLM이 관리)
│   ├── vix-30-이상-방어주-전환.md
│   ├── btc-50선-눌림-롱.md
│   └── ...
├── signals/                # 발동 신호 기록
│   ├── 2024-01-20-us.md
│   ├── 2024-01-20-crypto.md
│   └── ...
├── sources/                # 소스 프로필
└── INDEX.md                # 자동 생성 인덱스
```

---

## 자동매매 (Cron)

`scripts/autotrade.py`가 전체 파이프라인을 한번에 실행:

```
ingest → compile → signal → trade
```

```bash
# scripts/setup_cron.sh 로 설치되는 cron:
0 */4 * * *  autotrade.py --market crypto --dry-run   # 4시간마다 크립토
0 23 * * 1-5 autotrade.py --market us --dry-run       # 평일 23시 US
```

Webhook 서버와 cron 동시 실행 시 `data/.trade_lock` 파일 락으로 충돌 방지.

---

## 설정 파일

| 파일 | 역할 |
|------|------|
| `config/sources.yaml` | 콘텐츠 소스 목록 (id, type, channel_id 등) |
| `config/llm.yaml` | LLM 프로바이더 설정 (기본: Claude Max via CLI) |
| `config/markets.yaml` | 시장별 설정 (데이터, 지표, 레짐, 브로커, 안전장치) |
| `config/webhook.yaml` | TradingView webhook 설정 (port, secret, rate limit) |

---

## 리서치 스크립트

| 스크립트 | 용도 | 주요 결과 |
|----------|------|----------|
| `scripts/research_strategies.py` | BTC 단일 코인 전략 탐색 (8전략 × 3 TP/SL) | 니은자+거래량 PF 1.87 |
| `scripts/research_multi.py` | 6코인 × 5TF × 8전략 (1,080 조합) | 4h 최적, 코인별 베스트 |
| `scripts/backtest_regime.py` | 레짐 전환 검증 (4 레짐지표 × 6코인) | price>MA200 6/6 alpha |
| `scripts/backtest_strategies_full.py` | 전수 탐색 (18전략 × 3 TP/SL × 6코인) | 오름숏 TP5/SL2 최적 |
| `scripts/backtest_mtf.py` | 다중 TF 검증 (15m/1h/4h × 5전략) | 4h Sharpe 3.77 최적 |

---

## 환경변수

| 변수 | 용도 |
|------|------|
| `CT_OKX_API_KEY` | OKX 선물 거래소 API 키 |
| `CT_OKX_SECRET` | OKX 시크릿 |
| `CT_OKX_PASSPHRASE` | OKX 패스프레이즈 |
| `CT_TELEGRAM_BOT_TOKEN` | Telegram 알림 봇 토큰 |
| `CT_TELEGRAM_CHAT_ID` | Telegram 채팅 ID |
| `TV_WEBHOOK_SECRET` | TradingView HMAC 검증 시크릿 |

---

## Phase 이력

| Phase | 내용 | 상태 |
|-------|------|------|
| 1 | Ingest + Compile + Signal (MVP) | 완료 |
| 2 | Trade + Verify + Telegram + Cron | 완료 |
| 3 | Notion, TradingView, 로컬 md scrapers | 완료 |
| 4 | 규칙 간 상호작용, 복합 조건, 포트폴리오 최적화 | 완료 |
| 5 | 크립토 선물 클론 트레이딩 (SQLite, CCXT, OKX) | 완료 |
| 6 | TradingView 차트 연동 (Pine Script, Webhook) | 완료 |
| 7 | 레짐 기반 전략 전환 (regime detection, 백테스트 검증) | 완료 |

---

## 디렉토리 구조

```
clonetrading/
├── ct/                         # 메인 패키지
│   ├── cli.py                  #   Typer CLI 엔트리포인트
│   ├── llm.py                  #   LLM 호출 (Claude CLI / litellm)
│   ├── types.py                #   공통 데이터 타입
│   ├── ingest/                 #   콘텐츠 수집
│   ├── knowledge/              #   규칙 추출/관리
│   ├── signals/                #   신호 생성 + 레짐 감지
│   ├── broker/                 #   매매 실행 + 안전장치
│   ├── verify/                 #   성과 검증
│   ├── webhook/                #   TradingView 연동
│   └── notify/                 #   Telegram 알림
├── config/                     # YAML 설정
├── wiki/                       # Karpathy-style 지식 베이스
├── scripts/                    # 자동매매 + 리서치 스크립트
├── tests/                      # pytest (143개)
├── data/                       # 백테스트 결과 + DB
└── docs/                       # 문서
```
