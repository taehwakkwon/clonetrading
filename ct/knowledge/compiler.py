"""Wiki compiler — orchestrates the raw → rules pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import frontmatter

from ct.knowledge.indexer import Indexer
from ct.knowledge.rule_extractor import RuleExtractor
from ct.knowledge.rule_merger import RuleMerger


@dataclass
class CompileResult:
    """Result of compiling a single raw content file."""

    new_count: int = 0
    merged_count: int = 0
    skipped_count: int = 0


class WikiCompiler:
    """Compile raw content into structured rules and update the wiki."""

    def __init__(self, wiki_dir: Path, llm_config: dict):
        self.wiki_dir = wiki_dir
        self.raw_dir = wiki_dir / "raw"
        self.rules_dir = wiki_dir / "rules"
        self.extractor = RuleExtractor(llm_config)
        self.merger = RuleMerger(self.rules_dir)
        self.indexer = Indexer(wiki_dir)
        self._source_market_cache: dict[str, str] | None = None

    def _get_source_market(self, source_id: str) -> str:
        """Look up the market for a source_id from sources.yaml."""
        if self._source_market_cache is None:
            self._source_market_cache = {}
            try:
                import yaml

                config_path = self.wiki_dir.parent / "config" / "sources.yaml"
                with open(config_path) as f:
                    cfg = yaml.safe_load(f) or {}
                for src in cfg.get("sources") or []:
                    markets = src.get("market", [])
                    sid = src.get("id", "")
                    # Use first market entry as primary
                    if markets:
                        self._source_market_cache[sid] = markets[0]
            except Exception:
                pass
        return self._source_market_cache.get(source_id, "us")

    def find_uncompiled(self) -> list[Path]:
        """Find raw content files that haven't been compiled yet."""
        uncompiled: list[Path] = []
        if not self.raw_dir.exists():
            return uncompiled

        for f in sorted(self.raw_dir.rglob("*.md")):
            try:
                post = frontmatter.load(f)
                if not post.get("compiled", False):
                    uncompiled.append(f)
            except Exception:
                continue

        return uncompiled

    def compile_one(self, raw_path: Path) -> CompileResult:
        """Compile a single raw content file into rules."""
        post = frontmatter.load(raw_path)
        title = post.get("title", raw_path.stem)
        source_id = post.get("source_id", "unknown")
        source_ref = str(raw_path.relative_to(self.wiki_dir))

        existing_names = self.merger.get_existing_names()

        market = self._get_source_market(source_id)
        rules = self.extractor.extract(
            content=post.content,
            title=title,
            source_id=source_id,
            source_ref=source_ref,
            existing_rules=existing_names,
            market=market,
        )

        result = CompileResult()
        for rule in rules:
            merge_result = self.merger.merge(rule)
            if merge_result.action == "new":
                result.new_count += 1
            elif merge_result.action == "merged":
                result.merged_count += 1
            else:
                result.skipped_count += 1

        # Mark as compiled
        post["compiled"] = True
        raw_path.write_text(frontmatter.dumps(post), encoding="utf-8")

        return result

    def rebuild_index(self) -> None:
        """Rebuild the wiki INDEX.md."""
        self.indexer.rebuild()
