# CloneTrading Bot Design Spec

## Overview

투자를 잘하는 유튜버/블로거의 콘텐츠를 LLM으로 분석하여 조건부 매매 규칙을 추출하고, 시장 상황에 맞는 규칙이 발동되면 자동으로 매매하는 봇. Karpathy-style markdown wiki로 지식을 관리하며, 실제 매매 성과를 통해 규칙 신뢰도가 자연스럽게 진화한다.

## Requirements

- **Markets**: US (KIS), Korean stocks, Crypto (CCXT)
- **Sources**: YouTube (한국어), 네이버 블로그, Notion, TradingView blog, 로컬 .md 파일
- **Strategy**: LLM이 비정형 콘텐츠에서 "상황 X → 액션 Y" 조건부 규칙 추출
- **Knowledge**: Karpathy-style markdown wiki (Obsidian 호환)
- **Evolution**: 예측 검증으로 규칙 confidence 자동 업데이트
- **Execution**: 완전 자동 (cron + 브로커 API)
- **Interface**: CLI (Typer) + Telegram 알림

## Architecture: Pipeline CLI

QTS 패턴을 따르는 독립 CLI 커맨드 파이프라인. cron으로 연결.

```
ct ingest → ct compile → ct signal → ct trade → ct verify
```

각 단계가 독립 실행 가능하고 디버깅이 쉬움.

### Directory Structure

```
clonetrading/
├── pyproject.toml
├── config/
│   ├── sources.yaml          # 소스 목록 (YouTube, blog, Notion, etc.)
│   ├── markets.yaml          # 마켓별 설정 (브로커, 안전장치)
│   └── llm.yaml              # LLM provider 설정
├── ct/                       # Main package
│   ├── cli.py                # Typer CLI entry point
│   ├── ingest/               # 콘텐츠 수집
│   │   ├── base.py           # BaseScraper ABC
│   │   ├── youtube.py        # youtube-transcript-api + yt-dlp
│   │   ├── naver_blog.py     # requests + BeautifulSoup
│   │   ├── notion.py         # Notion API
│   │   ├── tradingview.py    # TradingView blog scraper
│   │   └── local_md.py       # 로컬 .md 파일 watcher
│   ├── knowledge/            # LLM wiki compiler
│   │   ├── compiler.py       # Raw → Rule extraction → Wiki update
│   │   ├── rule_extractor.py # LLM 조건부 규칙 추출
│   │   ├── rule_merger.py    # 기존 규칙과 병합/충돌 해결
│   │   ├── profile_builder.py# 소스별 투자 성향 프로필
│   │   └── indexer.py        # INDEX.md, backlinks 자동 관리
│   ├── signals/              # 시장 상태 매칭
│   │   ├── market_state.py   # 시장 데이터 스냅샷 (VIX, 섹터, 지수)
│   │   ├── rule_matcher.py   # 규칙 condition vs 현재 시장 매칭
│   │   └── aggregator.py     # 복수 규칙 종합 → 최종 포지션
│   ├── broker/               # 브로커 어댑터
│   │   ├── base.py           # BaseBroker ABC
│   │   ├── kis.py            # US stocks (QTS 재사용)
│   │   ├── kis_kr.py         # Korean stocks
│   │   ├── ccxt_broker.py    # Crypto (CTS 패턴)
│   │   └── safety.py         # TradeSafety (QTS 재사용)
│   ├── verify/               # 검증 루프
│   │   ├── tracker.py        # 발동 규칙 성과 추적
│   │   └── confidence.py     # Bayesian confidence 업데이트
│   └── notify/               # Telegram 알림
│       └── telegram.py
├── wiki/                     # Markdown knowledge base (LLM 관리)
│   ├── raw/                  # 원본 콘텐츠
│   │   ├── syuka/
│   │   └── tv_ideas/
│   ├── sources/              # 소스별 프로필
│   ├── rules/                # 추출된 조건부 규칙 (핵심)
│   ├── concepts/             # 개념/용어
│   ├── signals/              # 발동 신호 기록
│   └── INDEX.md              # 자동 관리 인덱스
├── scripts/
│   ├── autotrade.py          # cron entry point
│   ├── setup_cron.sh         # cron 설치 스크립트
│   └── monitor.py            # Telegram morning report
└── tests/
```

## Module Details

### 1. Ingest (`ct ingest`)

**Purpose**: 5종 소스에서 새 콘텐츠를 수집하여 wiki/raw/에 markdown으로 저장.

**Source Config** (`config/sources.yaml`):
```yaml
sources:
  - id: syuka
    type: youtube
    channel_id: UCsJ6RuBiTVWRX156FVbeaGg
    market: [us, kr]
    scan_interval: daily
  - id: my_notion
    type: notion
    page_id: xxxxx
    market: [us]
  - id: local_notes
    type: local_md
    path: ~/notes/trading/
  - id: tv_ideas
    type: tradingview
    username: some_user
    market: [us]
  - id: blog_example
    type: naver_blog
    blog_id: xxxxx
    market: [kr]
```

**Scraper Interface**:
```python
class BaseScraper(ABC):
    @abstractmethod
    def fetch_new(self, since: datetime) -> list[RawContent]: ...
    
    @abstractmethod
    def to_markdown(self, content: RawContent) -> str: ...
```

**Output format** (raw md frontmatter):
```markdown
---
source_id: syuka
source_type: youtube
content_id: dQw4w9WgXcQ
title: "VIX 급등 시 대응 전략"
date: 2026-04-01
url: https://youtube.com/watch?v=...
language: ko
---

(transcript or post body here)
```

**CLI**:
- `ct ingest --source syuka` — 특정 소스만
- `ct ingest --all` — 전체
- `ct ingest --since 2026-03-01` — 특정 날짜 이후

### 2. Knowledge Compile (`ct compile`)

**Purpose**: raw 콘텐츠를 LLM으로 분석하여 조건부 규칙 추출, wiki 갱신.

**Process**:
1. `wiki/raw/` 에서 아직 컴파일되지 않은 파일 찾기 (frontmatter `compiled: false`)
2. LLM에 raw content + 기존 rules context 전달
3. 규칙 추출:
   - condition: 발동 조건 (자연어 + 정량화 가능한 부분은 수치로)
   - action: 매매 행동 (종목, 방향, 비중)
   - market: 해당 시장
   - rationale: 근거
4. 기존 규칙과 비교:
   - 동일 규칙 → 출처 추가, confidence 유지
   - 유사 규칙 → LLM이 병합 판단
   - 충돌 규칙 → 양쪽 유지하되 conflict 표시
5. source profile 업데이트
6. INDEX.md 재생성

**Rule format** (`wiki/rules/*.md`):
```markdown
---
name: VIX 급등 시 방어주 전환
condition: VIX > 30 for 3+ consecutive days
action: reduce_equity_to 40%, increase XLU,XLP,SHY
market: [us]
sources: [syuka, another_youtuber]
confidence: 0.72
hit_count: 5
miss_count: 2
last_verified: 2026-03-15
created: 2025-12-01
status: active
---

## 설명
(LLM이 작성한 규칙 설명)

## 출처
- [슈카월드 2025-12-01](../raw/syuka/2025-12-01-xxx.md): "VIX가 30 넘으면..."

## 검증 이력
| 날짜 | 상황 | 결과 | 성과 |
|------|------|------|------|
| 2026-01-20 | VIX 32 | HIT | +3.2% vs SPY -5.1% |
| 2026-03-10 | VIX 31 | MISS | -0.5% |
```

**LLM 사용**:
- Provider: config/llm.yaml로 설정 (OpenAI, Anthropic, etc.)
- Rule extraction: structured output (JSON mode) → md 변환
- Rule merge: context에 기존 규칙 목록 포함하여 중복 판단

### 3. Signal Generation (`ct signal`)

**Purpose**: 현재 시장 상태를 wiki/rules/와 대조하여 매매 신호 생성.

**Process**:
1. **Market State Snapshot** (`market_state.py`):
   - US: yfinance — VIX, S&P500, 섹터 ETFs, 주요 종목
   - KR: pykrx — KOSPI, KOSDAQ, 주요 업종
   - Crypto: CCXT — BTC, ETH, altcoins
2. **Rule Matching** (`rule_matcher.py`):
   - 모든 active 규칙 로드 (wiki/rules/ 파싱)
   - LLM이 각 규칙의 condition을 현재 market state와 매칭
   - confidence_threshold (config, 기본 0.5) 이상만 통과
3. **Signal Aggregation** (`aggregator.py`):
   - 통과한 규칙들을 종목별로 그룹핑
   - confidence 가중 합산으로 최종 방향/비중 결정
   - 충돌 시 (매수 vs 매도) 더 높은 confidence 우선

**Output**: `wiki/signals/YYYY-MM-DD-{market}.md`에 기록
```markdown
---
date: 2026-04-04
market: us
triggered_rules: [vix-defensive, earnings-momentum]
positions:
  XLU: 0.20
  XLP: 0.15
  SHY: 0.25
  AAPL: 0.10
---
```

### 4. Auto-Trade (`ct trade`)

**Purpose**: 신호를 실제 주문으로 변환하여 실행.

**Broker Adapter**:
```python
class BaseBroker(ABC):
    @abstractmethod
    def get_portfolio(self) -> Portfolio: ...
    @abstractmethod
    def submit_order(self, order: Order) -> OrderResult: ...
    @abstractmethod
    def get_price(self, ticker: str) -> float: ...
```

**Implementations**:
- `KISBroker` — US stocks. QTS의 `KISClient` + `KISAuth` 재사용
- `KISKRBroker` — Korean stocks. KIS 국내주식 API
- `CCXTBroker` — Crypto. CTS 패턴 참고, Binance 등

**Safety** (QTS `TradeSafety` 패턴 재사용):
- Max single order: market별 설정 (US: $50K, KR: 5000만원, Crypto: $10K)
- Daily order cap: 30
- Drawdown guard: -25% 시 전량 매도
- Market hours check (US/KR만, crypto는 24/7)
- Paper mode default

**Trade CLI**:
- `ct trade --market us` — US 시장 주문 실행
- `ct trade --market all --dry-run` — 전체 시장 시뮬레이션

### 5. Verification (`ct verify`)

**Purpose**: 과거 발동된 규칙의 실제 성과를 추적하여 confidence 업데이트.

**Process**:
1. `wiki/signals/` 에서 과거 신호 기록 로드
2. 신호 발동 후 일정 기간 (기본 20 거래일) 경과한 것만 검증
3. 각 규칙의 추천 포지션 vs 실제 시장 성과 비교
4. Hit/Miss 판정 (벤치마크 대비 초과수익 여부)
5. `wiki/rules/*.md` 의 hit_count/miss_count/confidence 업데이트
6. confidence < 0.3 인 규칙은 status: deprecated 로 변경

**Confidence 계산** (Bayesian):
```
confidence = (hit_count + prior_a) / (hit_count + miss_count + prior_a + prior_b)
```
- prior_a=1, prior_b=1 (uniform prior, 새 규칙은 0.5에서 시작)

### 6. Cron Schedule

```bash
# 매일 새 콘텐츠 수집 (오전 9시)
0 9 * * * cd ~/workspace/invest/quant/clonetrading && uv run ct ingest --all

# 수집 후 wiki 컴파일 (오전 9:30)
30 9 * * * cd ~/workspace/invest/quant/clonetrading && uv run ct compile

# US 시장: 신호 생성 + 자동매매 (KST 23:00, 장 시작 30분 전)
0 23 * * 1-5 cd ~/workspace/invest/quant/clonetrading && uv run ct signal --market us && uv run ct trade --market us

# KR 시장: 신호 생성 + 자동매매 (KST 08:30, 장 시작 30분 전)
30 8 * * 1-5 cd ~/workspace/invest/quant/clonetrading && uv run ct signal --market kr && uv run ct trade --market kr

# Crypto: 4시간마다 신호 + 매매
0 */4 * * * cd ~/workspace/invest/quant/clonetrading && uv run ct signal --market crypto && uv run ct trade --market crypto

# 매주 일요일 검증 루프
0 10 * * 0 cd ~/workspace/invest/quant/clonetrading && uv run ct verify

# 매일 아침 Telegram 리포트 (QTS monitor.py 패턴)
0 7 * * * cd ~/workspace/invest/quant/clonetrading && uv run python scripts/monitor.py
```

### 7. Telegram Notifications

QTS의 morning report 패턴 재사용:
- 새 콘텐츠 인제스트 완료 알림
- 규칙 발동 시 즉시 알림 (어떤 규칙, 왜, 무슨 액션)
- 주문 실행 결과
- 매일 아침 포트폴리오 현황 + 활성 규칙 요약
- 검증 결과 (규칙 신뢰도 변동)

## Tech Stack

- **Language**: Python 3.12+
- **CLI**: Typer + Rich (QTS 패턴)
- **Package**: pyproject.toml + uv
- **LLM**: litellm (provider-agnostic) — OpenAI, Anthropic, etc.
- **YouTube**: youtube-transcript-api, yt-dlp
- **Blog scraping**: requests, beautifulsoup4
- **Notion**: notion-client (공식 SDK)
- **Market data**: yfinance (US), pykrx (KR), ccxt (crypto)
- **Broker**: httpx + tenacity (KIS API), ccxt (crypto)
- **Telegram**: python-telegram-bot
- **Scheduling**: system cron (QTS 패턴)
- **Testing**: pytest
- **Knowledge**: Plain markdown files (Obsidian-compatible)

## Reusable Components from Existing Projects

| Component | Source | Reuse Method |
|-----------|--------|-------------|
| KIS broker client | `traditional/qts/broker/kis_client.py` | Copy + adapt BaseBroker interface |
| KIS auth | `traditional/qts/broker/kis_auth.py` | Copy as-is |
| Trade safety | `traditional/qts/broker/safety.py` | Copy + generalize for multi-market |
| Drawdown guard | `traditional/qts/risk/drawdown_guard.py` | Copy as-is |
| Autotrade cron pattern | `traditional/scripts/autotrade.py` | Pattern reference |
| Morning report | `traditional/scripts/monitor.py` | Pattern reference |
| CCXT pattern | `timeseries/` (if exists) | Pattern reference |

## Phase Plan

**Phase 1 (MVP)**: YouTube + 네이버 블로그 ingest → compile → US market signal 생성 (수동 확인)
**Phase 2**: Auto-trade (KIS US) + verification loop + Telegram
**Phase 3**: KR stocks + crypto brokers
**Phase 4**: Notion + TradingView + local md sources
**Phase 5**: Advanced — 규칙 간 상호작용, 복합 조건, 포트폴리오 최적화
