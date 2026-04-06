# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

CloneTrading — 유튜버/블로거의 투자 콘텐츠를 LLM으로 분석하여 조건부 매매 규칙을 추출하고, 시장 상황에 맞는 규칙이 발동되면 자동매매하는 봇. Karpathy-style markdown wiki로 지식을 관리하며, 실제 매매 성과로 규칙 신뢰도가 진화한다.

## Commands

```bash
uv venv && uv pip install -e ".[dev]"     # Setup

uv run ct ingest --all                     # 모든 소스에서 새 콘텐츠 수집
uv run ct ingest --source syuka            # 특정 소스만
uv run ct compile                          # LLM 규칙 추출 + wiki 갱신
uv run ct signal --market us               # US 시장 신호 생성
uv run ct signal --market kr               # KR 시장 신호 생성
uv run ct signal --market crypto           # 크립토 선물 신호 (방향성+레벨)
uv run ct trade --market us --dry-run      # US 자동매매 (시뮬레이션)
uv run ct trade --market us                # US 자동매매 (실행)
uv run ct trade --market crypto --dry-run  # 크립토 선물 매매 (시뮬레이션)
uv run ct signal --market us -o risk_parity # 포트폴리오 최적화 적용 (risk_parity, min_variance, signal_blend)
uv run ct analyze                          # 규칙 간 상호작용 분석 (충돌/보강/체인)
uv run ct verify                           # 규칙 신뢰도 검증
uv run ct webhook start                    # TradingView webhook 서버 시작
uv run ct webhook start --dry-run          # Webhook 서버 (dry-run)
uv run ct webhook status                   # 최근 webhook 이벤트 조회

# Autotrade (cron용 — ingest → compile → signal → trade 한번에)
uv run python scripts/autotrade.py --market us --dry-run
uv run python scripts/autotrade.py --market crypto --dry-run  # 크립토 선물
bash scripts/setup_cron.sh                 # cron 설치

uv run pytest tests/ -v                    # 전체 테스트 (124개)
uv run pytest tests/test_crypto_futures.py -v  # 크립토 선물 테스트
uv run pytest tests/test_webhook.py -v     # Webhook 테스트
uv run pytest tests/test_broker.py -v      # 브로커 테스트만
```

## Architecture

Pipeline CLI: `ct ingest → ct compile → ct signal → ct trade → ct verify`

```
콘텐츠 소스 (YouTube, 블로그, Notion, ...) 
    ↓ ingest
wiki/raw/ (원본 markdown)
    ↓ compile (LLM)
wiki/rules/ (조건부 규칙 md, frontmatter에 confidence/hit/miss)
    ↓ signal (LLM + market data)
wiki/signals/ (발동 신호 기록)
    ↓ trade
브로커 API (KIS US/KR, CCXT crypto, Paper)
    ↓ verify
wiki/rules/ confidence Bayesian 업데이트
```

### Key Modules

- **`ct/ingest/`** — `BaseScraper` ABC. 소스 타입별 scraper (youtube, naver_blog, sqlite_db, etc.). `registry.py`로 type → class 매핑. `SqliteDbScraper`로 라이브 요약본 DB 직접 수집.
- **`ct/knowledge/`** — `WikiCompiler` → `RuleExtractor` (LLM) → `RuleMerger` → `Indexer`. `RuleInteractionDetector`: 규칙 간 충돌/보강/체인 관계 감지. 규칙은 `wiki/rules/*.md`에 개별 파일로 저장. 크립토 선물 규칙은 direction/entry_zone/tp/sl/max_leverage 포함.
- **`ct/signals/`** — `MarketStateProvider` (yfinance/pykrx/ccxt) → `RuleMatcher` (LLM) → `SignalAggregator` (spot) / `FuturesSignalAggregator` (선물). `DirectionExtractor`: 최근 요약본에서 스트리머 방향성 추출. `PortfolioOptimizer` (risk_parity/min_variance/signal_blend).
- **`ct/broker/`** — `BaseBroker` ABC → `PaperBroker` (기본), `KISBroker` (US), `CCXTBroker` (spot), `CCXTFuturesBroker` (선물, OKX). `TradeSafety` + `FuturesTradeSafety` + `DrawdownGuard`. `TradeExecutor` (spot) / `FuturesTradeExecutor` (선물).
- **`ct/verify/`** — `VerificationTracker`: 과거 신호의 실제 성과 추적, Bayesian confidence 업데이트, 자동 deprecation. 선물은 TP/SL 도달 순서로 HIT/MISS 판정.
- **`ct/webhook/`** — `WebhookProcessor` + FastAPI 서버. TradingView Pine Script alert을 수신하여 기존 선물 파이프라인에 보조 투표로 반영. HMAC 검증, rate limiting, 이벤트 로그(SQLite).
- **`ct/notify/`** — `TelegramNotifier`: 신호/매매/검증 알림, 모닝 리포트.

### Knowledge Base (wiki/)

Karpathy-style markdown wiki. Obsidian 호환. LLM이 관리하고 직접 수정하지 않음.

- `wiki/raw/{source_id}/` — 원본 콘텐츠 (frontmatter: source_id, date, url)
- `wiki/rules/` — 조건부 규칙 (frontmatter: condition, action, confidence, hit_count, miss_count)
- `wiki/sources/` — 소스별 프로필 (투자 성향, 주요 전략)
- `wiki/signals/` — 발동 신호 기록
- `wiki/INDEX.md` — 자동 관리 인덱스

### Config

- `config/sources.yaml` — 소스 목록 (id, type, channel_id/blog_id/path)
- `config/llm.yaml` — LLM provider 설정 (litellm 기반)
- `config/markets.yaml` — 시장별 설정 (data provider, indices, benchmark)
- `config/webhook.yaml` — TradingView webhook 설정 (port, secret, rate_limit, tv_alert_weight)

## Key Conventions

- LLM은 `claude --print` CLI로 Max plan 사용 (기본). `backend: litellm`으로 전환 가능
- 규칙 confidence는 Bayesian update: `(hits + 1) / (hits + misses + 2)`
- confidence < 0.3이면 규칙 deprecated
- confidence_threshold (기본 0.5) 이상인 규칙만 시그널에 사용
- wiki/raw/ 파일의 `compiled: true` frontmatter로 컴파일 여부 추적
- QTS 패턴 참고: CLI (Typer+Rich), 브로커 안전장치, cron 자동매매

## Safety

- Paper mode default (config/markets.yaml에서 `broker: paper`)
- Max single order: US $50K, KR 5000만원, Crypto $10K
- Daily order cap: 30
- Drawdown guard: -25% 시 exposure 축소, 점진적 디레버리지
- Market hours 체크 (US/KR만, crypto 24/7)
- 선물 안전장치: max_leverage=5 하드캡, 포지션 비중 30% 한도, 청산가 5% 이내 진입 거부
- OKX 선물 인증: `CT_OKX_API_KEY`, `CT_OKX_SECRET`, `CT_OKX_PASSPHRASE` 환경변수
- Telegram 알림: `CT_TELEGRAM_BOT_TOKEN`, `CT_TELEGRAM_CHAT_ID` 환경변수
- Webhook 서버: `TV_WEBHOOK_SECRET` 환경변수 (HMAC 검증), TV alert은 보조 신호(가중치 0.3)로만 반영
- Webhook + cron 동시 실행 시 파일 락(`data/.trade_lock`)으로 충돌 방지

## Phase Status

- Phase 1 (완료): ingest + compile + signal (MVP)
- Phase 2 (완료): trade + verify + Telegram + cron
- Phase 3 (완료): Notion, TradingView, local md scrapers
- Phase 4 (완료): 규칙 간 상호작용, 복합 조건, 포트폴리오 최적화
- Phase 5 (완료): 불장단타왕 크립토 선물 클론 트레이딩 (SQLite ingest, 선물 규칙 추출, 방향성 추출, CCXT 시장데이터, OKX 선물 브로커, TP/SL 검증)
- Phase 6 (완료): TradingView 차트 연동 (Pine Script 패턴 시각화, Webhook alert 수신, FastAPI 서버, TV alert 보조 투표 통합)
