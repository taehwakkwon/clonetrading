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

    console.print(f"[bold]📊 {market.upper()} 시장 상태 조회 중...[/bold]")
    state_provider = MarketStateProvider(market, mkt_cfg)
    state = state_provider.snapshot()
    console.print(f"  VIX: {state.get('VIX', 'N/A')}")

    console.print("[bold]🔎 규칙 매칭 중...[/bold]")
    matcher = RuleMatcher(wiki_dir=WIKI_DIR, llm_config=llm_config)
    matches = matcher.match(state, market=market)

    if not matches:
        console.print("[yellow]발동된 규칙이 없습니다.[/yellow]")
        return

    console.print(f"  {len(matches)}개 규칙 발동:")
    for m in matches:
        console.print(f"    • {m.rule_name} (confidence: {m.confidence:.2f})")

    console.print("[bold]📈 포지션 산출 중...[/bold]")
    aggregator = SignalAggregator()
    positions = aggregator.aggregate(matches)

    # Save signal to wiki
    from datetime import date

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
    from ct.broker.executor import TradeExecutor, load_latest_signal
    from ct.broker.safety import TradeSafety

    market_config = _load_yaml(CONFIG_DIR / "markets.yaml")
    if market not in (market_config.get("markets") or {}):
        console.print(f"[red]시장 '{market}'이 config/markets.yaml에 없습니다.[/red]")
        raise typer.Exit(1)

    positions = load_latest_signal(WIKI_DIR, market)
    if not positions:
        console.print(f"[yellow]{market.upper()} 시장의 신호가 없습니다. 먼저 ct signal을 실행하세요.[/yellow]")
        raise typer.Exit(1)

    console.print(f"[bold]💰 {market.upper()} 자동매매 {'(DRY RUN)' if dry_run else ''}[/bold]")
    console.print(f"  타겟 포지션: {len(positions)}개 종목")

    broker = _get_broker(market, market_config["markets"][market])
    safety_config = market_config["markets"][market].get("safety", {})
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


def _get_broker(market: str, config: dict):
    """Create a broker instance for the given market."""
    from pathlib import Path

    broker_type = config.get("broker", "paper")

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

    raise ValueError(f"Unknown broker type: {broker_type}")
