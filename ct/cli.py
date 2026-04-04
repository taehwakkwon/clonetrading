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
