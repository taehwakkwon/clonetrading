"""Merge extracted rules with existing wiki/rules/ files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import frontmatter

from ct.knowledge.rule_extractor import ExtractedRule


@dataclass
class MergeResult:
    """Result of merging one extracted rule."""

    action: str  # "new", "merged", "skipped"
    path: Path | None = None


class RuleMerger:
    """Compare new rules against existing ones and merge/create."""

    def __init__(self, rules_dir: Path):
        self.rules_dir = rules_dir
        self.rules_dir.mkdir(parents=True, exist_ok=True)
        self._existing = self._load_existing()

    def _load_existing(self) -> dict[str, tuple[Path, dict]]:
        """Load all existing rules. Returns {slug: (path, frontmatter_dict)}."""
        existing: dict[str, tuple[Path, dict]] = {}
        for f in self.rules_dir.glob("*.md"):
            try:
                post = frontmatter.load(f)
                name = post.get("name", f.stem)
                existing[f.stem] = (f, dict(post.metadata))
            except Exception:
                continue
        return existing

    def get_existing_names(self) -> list[str]:
        """Get names of all existing rules for deduplication context."""
        names: list[str] = []
        for slug, (path, meta) in self._existing.items():
            name = meta.get("name", slug)
            condition = meta.get("condition", "")
            names.append(f"{name}: {condition}")
        return names

    def merge(self, rule: ExtractedRule) -> MergeResult:
        """Merge a single extracted rule into the wiki."""
        slug = rule.slug()

        # Check for exact slug match (same rule)
        if slug in self._existing:
            return self._merge_into_existing(slug, rule)

        # Check for similar slugs (fuzzy match)
        for existing_slug, (path, meta) in self._existing.items():
            if self._is_similar(rule, meta):
                return self._merge_into_existing(existing_slug, rule)

        # New rule
        return self._create_new(slug, rule)

    def _is_similar(self, rule: ExtractedRule, existing_meta: dict) -> bool:
        """Simple similarity check between new and existing rule."""
        existing_name = existing_meta.get("name", "").lower()
        new_name = rule.name.lower()

        # Check word overlap
        existing_words = set(existing_name.split())
        new_words = set(new_name.split())
        if not existing_words or not new_words:
            return False
        overlap = len(existing_words & new_words) / max(len(existing_words), len(new_words))
        return overlap > 0.6

    def _merge_into_existing(self, slug: str, rule: ExtractedRule) -> MergeResult:
        """Add new source reference to existing rule."""
        path, meta = self._existing[slug]
        post = frontmatter.load(path)

        # Add source to list
        sources = post.get("sources", [])
        if rule.source_id not in sources:
            sources.append(rule.source_id)
            post["sources"] = sources

        # Append source reference
        body = post.content
        ref_line = f"\n- [{rule.source_id}]({rule.source_ref}): {rule.rationale[:100]}"
        if "## 출처" in body:
            body = body.replace("## 출처", f"## 출처\n{ref_line}", 1)
        else:
            body += f"\n\n## 출처{ref_line}"
        post.content = body

        path.write_text(frontmatter.dumps(post), encoding="utf-8")
        return MergeResult(action="merged", path=path)

    def _create_new(self, slug: str, rule: ExtractedRule) -> MergeResult:
        """Create a new rule markdown file."""
        path = self.rules_dir / f"{slug}.md"

        # Avoid collision
        counter = 1
        while path.exists():
            path = self.rules_dir / f"{slug}-{counter}.md"
            counter += 1

        meta = {
            "name": rule.name,
            "condition": rule.condition,
            "action": rule.action,
            "market": rule.market,
            "sources": [rule.source_id],
            "confidence": 0.5,
            "hit_count": 0,
            "miss_count": 0,
            "last_verified": None,
            "created": __import__("datetime").date.today().isoformat(),
            "status": "active",
        }

        # Include futures-specific fields when present
        if rule.direction:
            meta["direction"] = rule.direction
        if rule.entry_zone:
            meta["entry_zone"] = rule.entry_zone
        if rule.take_profit:
            meta["take_profit"] = rule.take_profit
        if rule.stop_loss:
            meta["stop_loss"] = rule.stop_loss
        if rule.max_leverage:
            meta["max_leverage"] = rule.max_leverage

        body = f"""## 설명
{rule.rationale}

## 출처
- [{rule.source_id}]({rule.source_ref}): {rule.rationale[:100]}

## 검증 이력
| 날짜 | 상황 | 결과 | 성과 |
|------|------|------|------|
"""

        post = frontmatter.Post(body, **meta)
        path.write_text(frontmatter.dumps(post), encoding="utf-8")

        # Update cache
        self._existing[path.stem] = (path, meta)
        return MergeResult(action="new", path=path)
