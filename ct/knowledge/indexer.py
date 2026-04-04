"""Rebuild wiki INDEX.md with all rules, sources, and signals."""

from __future__ import annotations

from pathlib import Path

import frontmatter


class Indexer:
    """Rebuild the wiki INDEX.md file."""

    def __init__(self, wiki_dir: Path):
        self.wiki_dir = wiki_dir

    def rebuild(self) -> None:
        """Regenerate INDEX.md from current wiki state."""
        sections: list[str] = [
            "# CloneTrading Knowledge Base\n",
            "이 인덱스는 LLM에 의해 자동 관리됩니다. 직접 수정하지 마세요.\n",
        ]

        # Sources
        sections.append("## Sources\n")
        sources_dir = self.wiki_dir / "sources"
        if sources_dir.exists():
            for f in sorted(sources_dir.glob("*.md")):
                post = self._safe_load(f)
                name = post.get("name", f.stem) if post else f.stem
                sections.append(f"- [{name}](sources/{f.name})")
        if not any(l.startswith("- ") for l in sections[-3:]):
            sections.append("(아직 등록된 소스 없음)")
        sections.append("")

        # Rules
        sections.append("## Rules\n")
        rules_dir = self.wiki_dir / "rules"
        active_rules: list[str] = []
        deprecated_rules: list[str] = []
        if rules_dir.exists():
            for f in sorted(rules_dir.glob("*.md")):
                post = self._safe_load(f)
                if not post:
                    continue
                name = post.get("name", f.stem)
                confidence = post.get("confidence", 0.5)
                status = post.get("status", "active")
                line = f"- [{name}](rules/{f.name}) — confidence: {confidence:.2f}"
                if status == "deprecated":
                    deprecated_rules.append(line + " ⚠️ deprecated")
                else:
                    active_rules.append(line)

        if active_rules:
            sections.extend(active_rules)
        else:
            sections.append("(아직 추출된 규칙 없음)")

        if deprecated_rules:
            sections.append("\n### Deprecated")
            sections.extend(deprecated_rules)
        sections.append("")

        # Recent Signals
        sections.append("## Recent Signals\n")
        signals_dir = self.wiki_dir / "signals"
        if signals_dir.exists():
            signal_files = sorted(signals_dir.glob("*.md"), reverse=True)[:10]
            for f in signal_files:
                post = self._safe_load(f)
                if not post:
                    continue
                date = post.get("date", f.stem)
                market = post.get("market", "?")
                triggered = post.get("triggered_rules", [])
                sections.append(
                    f"- [{date} {market.upper()}](signals/{f.name})"
                    f" — {len(triggered)} rules triggered"
                )
        if not any(l.startswith("- ") for l in sections[-3:]):
            sections.append("(아직 생성된 신호 없음)")

        # Write
        index_path = self.wiki_dir / "INDEX.md"
        index_path.write_text("\n".join(sections) + "\n", encoding="utf-8")

    def _safe_load(self, path: Path) -> dict | None:
        try:
            post = frontmatter.load(path)
            return dict(post.metadata)
        except Exception:
            return None
