"""CloneTrading CLI entry point."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console

app = typer.Typer(help="CloneTrading - 유튜버/블로거 투자 전략 추출 및 자동매매")
console = Console()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
WIKI_DIR = PROJECT_ROOT / "wiki"


def _load_yaml(path: Path) -> dict:
    import yaml

    with open(path) as f:
        return yaml.safe_load(f) or {}


@app.command()
def ingest(
    source: str | None = typer.Option(None, "--source", "-s", help="특정 소스 ID만 수집"),
    all_sources: bool = typer.Option(False, "--all", "-a", help="모든 소스 수집"),
    since: str | None = typer.Option(None, "--since", help="이 날짜 이후만 수집 (YYYY-MM-DD)"),
) -> None:
    """콘텐츠 소스에서 새 콘텐츠를 수집합니다."""
    from datetime import datetime

    from ct.ingest.registry import get_scraper

    if not source and not all_sources:
        console.print("[red]--source 또는 --all 옵션을 지정하세요.[/red]")
        raise typer.Exit(1)

    config = _load_yaml(CONFIG_DIR / "sources.yaml")
    sources = config.get("sources") or []
    if not sources:
        console.print("[yellow]config/sources.yaml에 등록된 소스가 없습니다.[/yellow]")
        raise typer.Exit(1)

    since_dt = datetime.fromisoformat(since) if since else None

    targets = sources if all_sources else [s for s in sources if s["id"] == source]
    if not targets:
        console.print(f"[red]소스 '{source}'를 찾을 수 없습니다.[/red]")
        raise typer.Exit(1)

    total_new = 0
    for src in targets:
        console.print(f"\n[bold]📡 {src['id']}[/bold] ({src['type']}) 수집 중...")
        try:
            scraper = get_scraper(src, wiki_dir=WIKI_DIR)
            items = scraper.run(since=since_dt)
            total_new += len(items)
            console.print(f"  ✅ {len(items)}개 새 콘텐츠 저장")
        except Exception as e:
            console.print(f"  [red]❌ 오류: {e}[/red]")

    console.print(f"\n[bold green]총 {total_new}개 새 콘텐츠 수집 완료[/bold green]")


@app.command("compile")
def compile_cmd() -> None:
    """raw 콘텐츠를 분석하여 조건부 규칙을 추출합니다."""
    from ct.knowledge.compiler import WikiCompiler

    llm_config = _load_yaml(CONFIG_DIR / "llm.yaml")
    compiler = WikiCompiler(wiki_dir=WIKI_DIR, llm_config=llm_config)

    console.print("[bold]🔍 컴파일되지 않은 콘텐츠 검색 중...[/bold]")
    uncompiled = compiler.find_uncompiled()

    if not uncompiled:
        console.print("[yellow]컴파일할 새 콘텐츠가 없습니다.[/yellow]")
        return

    console.print(f"[bold]{len(uncompiled)}개 콘텐츠 컴파일 시작[/bold]\n")

    new_rules = 0
    merged_rules = 0
    for path in uncompiled:
        console.print(f"  📄 {path.name}...")
        result = compiler.compile_one(path)
        new_rules += result.new_count
        merged_rules += result.merged_count
        console.print(f"    → 새 규칙 {result.new_count}개, 병합 {result.merged_count}개")

    compiler.rebuild_index()
    console.print(
        f"\n[bold green]컴파일 완료: 새 규칙 {new_rules}개, 병합 {merged_rules}개[/bold green]"
    )


@app.command()
def signal(
    market: str = typer.Option("us", "--market", "-m", help="시장 (us, kr, crypto)"),
    optimize: str = typer.Option(None, "--optimize", "-o", help="포트폴리오 최적화 (risk_parity, min_variance, signal_blend)"),
) -> None:
    """현재 시장 상태와 규칙을 대조하여 매매 신호를 생성합니다."""
    from ct.signals.aggregator import SignalAggregator
    from ct.signals.market_state import MarketStateProvider
    from ct.signals.rule_matcher import RuleMatcher

    llm_config = _load_yaml(CONFIG_DIR / "llm.yaml")
    market_config = _load_yaml(CONFIG_DIR / "markets.yaml")

    if market not in (market_config.get("markets") or {}):
        console.print(f"[red]시장 '{market}'이 config/markets.yaml에 없습니다.[/red]")
        raise typer.Exit(1)

    mkt_cfg = market_config["markets"][market]

    console.print(f"[bold]�� {market.upper()} 시장 상태 조회 중...[/bold]")
    state_provider = MarketStateProvider(market, mkt_cfg, wiki_dir=WIKI_DIR, llm_config=llm_config)
    state = state_provider.snapshot()

    if market == "crypto":
        console.print(f"  BTC: ${state.get('price', 'N/A'):,.0f}")
        console.print(f"  RSI(14): {state.get('rsi_14', 'N/A')}")
        bias = state.get("streamer_bias")
        if bias:
            console.print(f"  스트리머 방향: {bias['direction']} ({bias['confidence']:.0%})")
    else:
        console.print(f"  VIX: {state.get('VIX', 'N/A')}")

    console.print("[bold]🔎 규칙 매칭 중...[/bold]")
    matcher = RuleMatcher(wiki_dir=WIKI_DIR, llm_config=llm_config)
    matches = matcher.match(state, market=market)

    if not matches and market != "crypto":
        console.print("[yellow]발동된 규칙이 없습���다.[/yellow]")
        return

    if matches:
        console.print(f"  {len(matches)}개 규칙 발동:")
        for m in matches:
            console.print(f"    • {m.rule_name} (confidence: {m.confidence:.2f})")

    # Crypto futures: use FuturesSignalAggregator
    from datetime import date

    if market == "crypto":
        from ct.signals.aggregator import FuturesSignalAggregator
        from ct.signals.direction_extractor import DirectionBias

        console.print("[bold]📈 선물 신호 산출 중...[/bold]")
        safety_cfg = mkt_cfg.get("safety", {})
        futures_agg = FuturesSignalAggregator(safety_config=safety_cfg)
        streamer_bias_data = state.get("streamer_bias")
        streamer_bias = None
        if streamer_bias_data:
            streamer_bias = DirectionBias(
                direction=streamer_bias_data["direction"],
                confidence=streamer_bias_data["confidence"],
                key_levels=streamer_bias_data.get("key_levels", {}),
                entry_zone=streamer_bias_data.get("entry_zone", ""),
                stop_loss=streamer_bias_data.get("stop_loss", ""),
                take_profit=streamer_bias_data.get("take_profit", ""),
                reasoning=streamer_bias_data.get("reasoning", ""),
                source_date=streamer_bias_data.get("source_date", ""),
            )

        futures_signal = futures_agg.aggregate(matches, streamer_bias)

        if not futures_signal or futures_signal.direction == "flat":
            console.print("[yellow]선물 신호: FLAT (관망)[/yellow]")
            return

        console.print(f"  방향: {futures_signal.direction.upper()}")
        console.print(f"  사이즈: {futures_signal.size:.0%}")
        console.print(f"  레버리지: {futures_signal.leverage}x")
        console.print(f"  TP: {futures_signal.tp:,.0f}  SL: {futures_signal.sl:,.0f}")
        console.print(f"  확신��: {futures_signal.confidence:.0%}")

        # Save signal
        signal_path = WIKI_DIR / "signals" / f"{date.today().isoformat()}-crypto.md"
        signal_path.parent.mkdir(parents=True, exist_ok=True)
        import frontmatter as fm

        meta = {
            "date": date.today().isoformat(),
            "market": "crypto",
            "triggered_rules": [m.rule_slug for m in matches],
            "futures_signal": {
                "direction": futures_signal.direction,
                "size": futures_signal.size,
                "entry": futures_signal.entry,
                "tp": futures_signal.tp,
                "sl": futures_signal.sl,
                "leverage": futures_signal.leverage,
                "confidence": futures_signal.confidence,
                "symbol": mkt_cfg.get("symbols", ["BTC/USDT:USDT"])[0],
            },
        }
        body_lines = ["## Futures Signal\n"]
        body_lines.append(f"- **Direction**: {futures_signal.direction}")
        body_lines.append(f"- **Size**: {futures_signal.size:.0%}")
        body_lines.append(f"- **Leverage**: {futures_signal.leverage}x")
        body_lines.append(f"- **TP**: {futures_signal.tp:,.0f}")
        body_lines.append(f"- **SL**: {futures_signal.sl:,.0f}")
        body_lines.append(f"- **Confidence**: {futures_signal.confidence:.0%}")
        if matches:
            body_lines.append("\n## Triggered Rules\n")
            for m in matches:
                body_lines.append(f"- {m.rule_name}: {m.reasoning}")
        if streamer_bias:
            body_lines.append(f"\n## Streamer Bias\n")
            body_lines.append(f"- {streamer_bias.direction} ({streamer_bias.confidence:.0%}): {streamer_bias.reasoning}")

        post = fm.Post("\n".join(body_lines), **meta)
        signal_path.write_text(fm.dumps(post), encoding="utf-8")
        console.print(f"\n[bold green]신호 저장: {signal_path.name}[/bold green]")
        return

    # Spot markets: existing aggregation
    console.print("[bold]📈 포지션 산출 중...[/bold]")
    aggregator = SignalAggregator(wiki_dir=WIKI_DIR, optimize=optimize)
    positions = aggregator.aggregate(matches)

    # Save signal to wiki
    signal_path = WIKI_DIR / "signals" / f"{date.today().isoformat()}-{market}.md"
    aggregator.save_signal(signal_path, market, matches, positions)

    console.print(f"\n[bold green]신호 저장: {signal_path.name}[/bold green]")
    for ticker, weight in sorted(positions.items(), key=lambda x: -x[1]):
        console.print(f"  {ticker}: {weight:.1%}")


@app.command()
def trade(
    market: str = typer.Option("us", "--market", "-m", help="시장 (us, kr, crypto)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="실제 주문 없이 시뮬레이션"),
) -> None:
    """최신 신호를 기반으로 자동매매를 실행합니다."""
    market_config = _load_yaml(CONFIG_DIR / "markets.yaml")
    if market not in (market_config.get("markets") or {}):
        console.print(f"[red]시장 '{market}'이 config/markets.yaml에 없습니다.[/red]")
        raise typer.Exit(1)

    mkt_cfg = market_config["markets"][market]

    # Crypto futures path
    if market == "crypto":
        from ct.broker.executor import FuturesTradeExecutor, load_latest_futures_signal
        from ct.broker.safety import FuturesTradeSafety

        futures_signal = load_latest_futures_signal(WIKI_DIR)
        if not futures_signal:
            console.print("[yellow]크립토 선물 신호가 없습니다. 먼저 ct signal --market crypto를 실행하세요.[/yellow]")
            raise typer.Exit(1)

        console.print(f"[bold]💰 CRYPTO 선물 매매 {'(DRY RUN)' if dry_run else ''}[/bold]")
        console.print(f"  방향: {futures_signal.direction} {futures_signal.leverage}x")

        broker = _get_broker(market, mkt_cfg)
        safety = FuturesTradeSafety(mkt_cfg.get("safety", {}))
        executor = FuturesTradeExecutor(broker, safety)
        symbol = mkt_cfg.get("symbols", ["BTC/USDT:USDT"])[0]
        report = executor.execute(futures_signal, symbol=symbol, dry_run=dry_run)

        if report.safety_warnings:
            for w in report.safety_warnings:
                console.print(f"  [yellow]⚠️ {w}[/yellow]")

        if report.orders_submitted:
            console.print(f"\n  {'시뮬레이션' if dry_run else '실행'} 결과:")
            for r in report.orders_submitted:
                status_icon = "✅" if r.status in ("filled", "submitted", "dry_run") else "❌"
                console.print(f"    {status_icon} {r.side} {r.ticker} x{r.quantity} — {r.status}")
                if r.message:
                    console.print(f"      {r.message}")
        elif report.orders_skipped:
            console.print(f"  [yellow]건너뜀: {', '.join(report.orders_skipped)}[/yellow]")

        console.print(f"\n[bold green]매매 {'시뮬레이션' if dry_run else '실행'} 완료[/bold green]")
        return

    # Spot markets path
    from ct.broker.executor import TradeExecutor, load_latest_signal
    from ct.broker.safety import TradeSafety

    positions = load_latest_signal(WIKI_DIR, market)
    if not positions:
        console.print(f"[yellow]{market.upper()} 시장의 신호가 없습니다. 먼저 ct signal을 실행하세요.[/yellow]")
        raise typer.Exit(1)

    console.print(f"[bold]💰 {market.upper()} 자동매매 {'(DRY RUN)' if dry_run else ''}[/bold]")
    console.print(f"  타겟 포지션: {len(positions)}개 종목")

    broker = _get_broker(market, mkt_cfg)
    safety_config = mkt_cfg.get("safety", {})
    safety = TradeSafety(safety_config, market=market)

    executor = TradeExecutor(broker, safety)
    report = executor.execute(positions, dry_run=dry_run)

    if report.safety_warnings:
        for w in report.safety_warnings:
            console.print(f"  [yellow]⚠️ {w}[/yellow]")

    if report.orders_submitted:
        console.print(f"\n  {'시뮬레이션' if dry_run else '실행'} 결과:")
        for r in report.orders_submitted:
            status_icon = "✅" if r.status in ("filled", "submitted", "dry_run") else "❌"
            console.print(f"    {status_icon} {r.side} {r.ticker} x{r.quantity} — {r.status}")
    elif report.orders_skipped:
        console.print(f"  [yellow]건너뜀: {', '.join(report.orders_skipped)}[/yellow]")

    console.print(f"\n[bold green]매매 {'시뮬레이션' if dry_run else '실행'} 완료[/bold green]")


@app.command()
def verify() -> None:
    """과거 신호의 실제 성과를 검증하고 규칙 신뢰도를 업데이트합니다."""
    from ct.verify.tracker import VerificationTracker

    llm_config = _load_yaml(CONFIG_DIR / "llm.yaml")
    market_config = _load_yaml(CONFIG_DIR / "markets.yaml")

    tracker = VerificationTracker(wiki_dir=WIKI_DIR, market_config=market_config)

    console.print("[bold]🔍 검증 대상 신호 검색 중...[/bold]")
    pending = tracker.find_pending()

    if not pending:
        console.print("[yellow]검증할 신호가 없습니다.[/yellow]")
        return

    console.print(f"  {len(pending)}개 신호 검증 시작\n")

    total_hits, total_misses = 0, 0
    for signal_path in pending:
        console.print(f"  📊 {signal_path.name}...")
        result = tracker.verify_one(signal_path)
        total_hits += result.hits
        total_misses += result.misses
        console.print(f"    → HIT: {result.hits}, MISS: {result.misses}")

    console.print(
        f"\n[bold green]검증 완료: HIT {total_hits}, MISS {total_misses}[/bold green]"
    )


@app.command()
def analyze() -> None:
    """규칙 간 상호작용(충돌, 보강, 체인)을 분석합니다."""
    from ct.knowledge.rule_interactions import RuleInteractionDetector

    rules_dir = WIKI_DIR / "rules"
    if not rules_dir.exists() or not list(rules_dir.glob("*.md")):
        console.print("[yellow]분석할 규칙이 없습니다. 먼저 ct compile을 실행하세요.[/yellow]")
        raise typer.Exit(1)

    detector = RuleInteractionDetector(rules_dir)
    console.print(f"[bold]🔍 {len(detector.rules)}개 활성 규칙 분석 중...[/bold]\n")

    interactions = detector.detect_all()

    if not interactions:
        console.print("[green]규칙 간 상호작용이 감지되지 않았습니다.[/green]")
        return

    conflicts = [i for i in interactions if i.interaction_type == "conflict"]
    complements = [i for i in interactions if i.interaction_type == "complement"]
    chains = [i for i in interactions if i.interaction_type == "chain"]

    if conflicts:
        console.print(f"[bold red]⚠️ 충돌 ({len(conflicts)}건)[/bold red]")
        for c in conflicts:
            console.print(f"  • {c.description}")
            console.print(f"    해결: {c.resolution}")

    if complements:
        console.print(f"\n[bold green]✅ 상호 보강 ({len(complements)}건)[/bold green]")
        for c in complements:
            console.print(f"  • {c.description}")

    if chains:
        console.print(f"\n[bold blue]🔗 체인 ({len(chains)}건)[/bold blue]")
        for c in chains:
            console.print(f"  • {c.description}")

    groups = detector.build_groups()
    if groups:
        console.print(f"\n[bold]📦 규칙 그룹 ({len(groups)}개)[/bold]")
        for g in groups:
            console.print(f"  • [{g.compound_type.upper()}] {g.description}")


@app.command()
def webhook(
    action: str = typer.Argument("start", help="start 또는 status"),
    port: int = typer.Option(None, "--port", "-p", help="서버 포트 (기본: config에서)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="dry-run 모드"),
) -> None:
    """TradingView webhook 서버를 시작하거나 상태를 확인합니다."""
    import os

    import yaml

    webhook_config: dict = {}
    webhook_yaml = CONFIG_DIR / "webhook.yaml"
    if webhook_yaml.exists():
        with open(webhook_yaml) as f:
            webhook_config = (yaml.safe_load(f) or {}).get("webhook", {})

    if action == "status":
        db_path = PROJECT_ROOT / webhook_config.get("db_path", "data/webhook_events.db")
        if not db_path.exists():
            console.print("[yellow]Webhook 이벤트 DB가 없습니다. 서버가 아직 실행되지 않았습니다.[/yellow]")
            return
        import sqlite3

        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM webhook_events ORDER BY received_at DESC LIMIT 10"
        ).fetchall()
        conn.close()

        if not rows:
            console.print("[yellow]이벤트 없음[/yellow]")
            return

        from rich.table import Table

        table = Table(title="Recent Webhook Events")
        table.add_column("Time")
        table.add_column("Alert")
        table.add_column("Direction")
        table.add_column("Price")
        table.add_column("Result")
        for r in rows:
            table.add_row(
                r["received_at"][:19],
                r["alert_type"],
                r["direction"],
                f"{r['price']:,.0f}",
                r["result"] or "pending",
            )
        console.print(table)
        return

    if action == "start":
        if dry_run:
            os.environ["CT_WEBHOOK_DRY_RUN"] = "true"

        server_port = port or webhook_config.get("port", 8000)
        console.print(f"[bold]🌐 Webhook 서버 시작: 0.0.0.0:{server_port}[/bold]")
        if dry_run:
            console.print("[yellow]  DRY RUN 모드 활성화[/yellow]")

        import uvicorn

        uvicorn.run("ct.webhook.server:app", host="0.0.0.0", port=server_port)
    else:
        console.print(f"[red]알 수 없는 action: {action}. 'start' 또는 'status'를 사용하세요.[/red]")
        raise typer.Exit(1)


def _get_broker(market: str, config: dict):
    """Create a broker instance for the given market."""
    broker_type = config.get("broker", "paper")

    # Crypto defaults to ccxt_futures if no explicit broker set
    if market == "crypto" and broker_type == "paper":
        # Check if paper_mode is true in safety
        if config.get("safety", {}).get("paper_mode", True):
            from ct.broker.paper import PaperBroker
            state_path = PROJECT_ROOT / ".state" / f"paper_{market}.json"
            return PaperBroker(state_path, initial_cash=config.get("initial_cash", 10000))
        broker_type = "ccxt_futures"

    if broker_type == "paper":
        from ct.broker.paper import PaperBroker
        state_path = PROJECT_ROOT / ".state" / f"paper_{market}.json"
        return PaperBroker(state_path, initial_cash=config.get("initial_cash", 100000))

    elif broker_type == "kis":
        from ct.broker.kis import KISBroker
        return KISBroker(config)

    elif broker_type == "ccxt":
        from ct.broker.ccxt_broker import CCXTBroker
        return CCXTBroker(config)

    elif broker_type == "ccxt_futures":
        from ct.broker.ccxt_broker import CCXTFuturesBroker
        return CCXTFuturesBroker(config)

    raise ValueError(f"Unknown broker type: {broker_type}")
