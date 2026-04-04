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
uv run ct trade --market us --dry-run      # US 자동매매 (시뮬레이션)
uv run ct trade --market us                # US 자동매매 (실행)
uv run ct verify                           # 규칙 신뢰도 검증

# Autotrade (cron용 — ingest → compile → signal → trade 한번에)
uv run python scripts/autotrade.py --market us --dry-run
bash scripts/setup_cron.sh                 # cron 설치

uv run pytest tests/ -v                    # 전체 테스트 (63개)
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

- **`ct/ingest/`** — `BaseScraper` ABC. 소스 타입별 scraper (youtube, naver_blog, etc.). `registry.py`로 type → class 매핑.
- **`ct/knowledge/`** — `WikiCompiler` → `RuleExtractor` (LLM) → `RuleMerger` → `Indexer`. 규칙은 `wiki/rules/*.md`에 개별 파일로 저장.
- **`ct/signals/`** — `MarketStateProvider` (yfinance/pykrx/ccxt) → `RuleMatcher` (LLM) → `SignalAggregator`.
- **`ct/broker/`** — `BaseBroker` ABC → `PaperBroker` (기본), `KISBroker` (US), `CCXTBroker` (crypto). `TradeSafety` + `DrawdownGuard`. `TradeExecutor`가 signal → orders 변환.
- **`ct/verify/`** — `VerificationTracker`: 과거 신호의 실제 성과 추적, Bayesian confidence 업데이트, 자동 deprecation.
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
- Telegram 알림: `CT_TELEGRAM_BOT_TOKEN`, `CT_TELEGRAM_CHAT_ID` 환경변수

## Phase Status

- Phase 1 (완료): ingest + compile + signal (MVP)
- Phase 2 (완료): trade + verify + Telegram + cron
- Phase 3 (완료): Notion, TradingView, local md scrapers
- Phase 4: 규칙 간 상호작용, 복합 조건, 포트폴리오 최적화
