"""Rule interaction detection — conflicts, complements, and chains."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import frontmatter


@dataclass
class RuleInteraction:
    """Detected interaction between two rules."""

    rule_a: str  # slug
    rule_b: str  # slug
    interaction_type: str  # "conflict", "complement", "chain"
    description: str
    resolution: str = ""  # how to handle it


@dataclass
class RuleGroup:
    """A group of related rules that should be evaluated together."""

    group_id: str
    rules: list[str]  # slugs
    compound_type: str  # "and" | "or"
    description: str


class RuleInteractionDetector:
    """Detect interactions between wiki rules."""

    # Opposing action keywords
    BUY_WORDS = {"매수", "buy", "increase", "확대", "long", "add"}
    SELL_WORDS = {"매도", "sell", "decrease", "축소", "short", "reduce", "줄이"}

    def __init__(self, rules_dir: Path):
        self.rules_dir = rules_dir
        self._rules: dict[str, dict] = {}
        self._load_rules()

    def _load_rules(self) -> None:
        if not self.rules_dir.exists():
            return
        for f in self.rules_dir.glob("*.md"):
            try:
                post = frontmatter.load(f)
                if post.get("status") == "deprecated":
                    continue
                self._rules[f.stem] = dict(post.metadata)
            except Exception:
                continue

    @property
    def rules(self) -> dict[str, dict]:
        return self._rules

    def detect_all(self) -> list[RuleInteraction]:
        """Detect all interactions between active rules."""
        interactions: list[RuleInteraction] = []
        slugs = list(self._rules.keys())

        for i, slug_a in enumerate(slugs):
            for slug_b in slugs[i + 1 :]:
                meta_a = self._rules[slug_a]
                meta_b = self._rules[slug_b]

                conflict = self._check_conflict(slug_a, meta_a, slug_b, meta_b)
                if conflict:
                    interactions.append(conflict)

                complement = self._check_complement(slug_a, meta_a, slug_b, meta_b)
                if complement:
                    interactions.append(complement)

                chain = self._check_chain(slug_a, meta_a, slug_b, meta_b)
                if chain:
                    interactions.append(chain)
                else:
                    chain = self._check_chain(slug_b, meta_b, slug_a, meta_a)
                    if chain:
                        interactions.append(chain)

        return interactions

    def detect_conflicts(self) -> list[RuleInteraction]:
        return [i for i in self.detect_all() if i.interaction_type == "conflict"]

    def detect_complements(self) -> list[RuleInteraction]:
        return [i for i in self.detect_all() if i.interaction_type == "complement"]

    def detect_chains(self) -> list[RuleInteraction]:
        return [i for i in self.detect_all() if i.interaction_type == "chain"]

    def _extract_tickers(self, text: str) -> set[str]:
        """Extract ticker symbols from action text."""
        tickers = set(re.findall(r"\b([A-Z]{2,5})\b", text))
        skip = {"ETF", "VIX", "USD", "KRW", "BTC", "ETH", "THE", "AND", "FOR"}
        return tickers - skip

    def _action_direction(self, action: str) -> str:
        """Determine if action is buy or sell direction."""
        action_lower = action.lower()
        buy_score = sum(1 for w in self.BUY_WORDS if w in action_lower)
        sell_score = sum(1 for w in self.SELL_WORDS if w in action_lower)
        if buy_score > sell_score:
            return "buy"
        if sell_score > buy_score:
            return "sell"
        return "neutral"

    def _check_conflict(
        self, slug_a: str, meta_a: dict, slug_b: str, meta_b: dict
    ) -> RuleInteraction | None:
        """Conflict: same tickers, opposing directions, overlapping markets."""
        action_a = meta_a.get("action", "")
        action_b = meta_b.get("action", "")

        tickers_a = self._extract_tickers(action_a)
        tickers_b = self._extract_tickers(action_b)
        common = tickers_a & tickers_b

        if not common:
            return None

        dir_a = self._action_direction(action_a)
        dir_b = self._action_direction(action_b)

        if dir_a == "neutral" or dir_b == "neutral" or dir_a == dir_b:
            return None

        # Check market overlap
        markets_a = set(meta_a.get("market", []))
        markets_b = set(meta_b.get("market", []))
        if markets_a and markets_b and not (markets_a & markets_b):
            return None

        conf_a = meta_a.get("confidence", 0.5)
        conf_b = meta_b.get("confidence", 0.5)
        winner = slug_a if conf_a >= conf_b else slug_b

        return RuleInteraction(
            rule_a=slug_a,
            rule_b=slug_b,
            interaction_type="conflict",
            description=(
                f"{', '.join(common)} 종목에 대해 상반된 방향: "
                f"{slug_a}({dir_a}) vs {slug_b}({dir_b})"
            ),
            resolution=f"신뢰도 기준 {winner} 우선 (confidence: {max(conf_a, conf_b):.2f})",
        )

    def _check_complement(
        self, slug_a: str, meta_a: dict, slug_b: str, meta_b: dict
    ) -> RuleInteraction | None:
        """Complement: same tickers, same direction — reinforcing signal."""
        action_a = meta_a.get("action", "")
        action_b = meta_b.get("action", "")

        tickers_a = self._extract_tickers(action_a)
        tickers_b = self._extract_tickers(action_b)
        common = tickers_a & tickers_b

        if not common:
            return None

        dir_a = self._action_direction(action_a)
        dir_b = self._action_direction(action_b)

        if dir_a != dir_b or dir_a == "neutral":
            return None

        return RuleInteraction(
            rule_a=slug_a,
            rule_b=slug_b,
            interaction_type="complement",
            description=(
                f"{', '.join(common)} 종목에 대해 동일 방향({dir_a}): "
                f"{slug_a} + {slug_b} 상호 보강"
            ),
        )

    def _check_chain(
        self, slug_a: str, meta_a: dict, slug_b: str, meta_b: dict
    ) -> RuleInteraction | None:
        """Chain: one rule's action outcome is part of another's condition."""
        action_a = meta_a.get("action", "")
        condition_b = meta_b.get("condition", "")

        # Check if action keywords appear in condition
        action_tokens = set(re.findall(r"[\w가-힣]+", action_a.lower()))
        condition_tokens = set(re.findall(r"[\w가-힣]+", condition_b.lower()))

        # Meaningful overlap (exclude very common words)
        stop_words = {"을", "를", "이", "가", "의", "에", "a", "the", "is", "to", "and", "or"}
        action_tokens -= stop_words
        condition_tokens -= stop_words

        if not action_tokens or not condition_tokens:
            return None

        overlap = action_tokens & condition_tokens
        overlap_ratio = len(overlap) / min(len(action_tokens), len(condition_tokens))

        if overlap_ratio < 0.3 or len(overlap) < 2:
            return None

        return RuleInteraction(
            rule_a=slug_a,
            rule_b=slug_b,
            interaction_type="chain",
            description=f"{slug_a}의 행동이 {slug_b}의 조건에 영향: {', '.join(list(overlap)[:5])}",
        )

    def build_groups(self) -> list[RuleGroup]:
        """Build compound rule groups from detected interactions."""
        interactions = self.detect_all()
        groups: list[RuleGroup] = []
        used: set[str] = set()

        # Group complementary rules as AND (all must fire for boosted signal)
        complements = [i for i in interactions if i.interaction_type == "complement"]
        for inter in complements:
            if inter.rule_a in used and inter.rule_b in used:
                continue
            # Find all rules complementary to this pair
            group_slugs = {inter.rule_a, inter.rule_b}
            for other in complements:
                if other.rule_a in group_slugs or other.rule_b in group_slugs:
                    group_slugs.add(other.rule_a)
                    group_slugs.add(other.rule_b)

            group_id = f"complement-{'_'.join(sorted(group_slugs)[:3])}"
            groups.append(
                RuleGroup(
                    group_id=group_id,
                    rules=sorted(group_slugs),
                    compound_type="and",
                    description=f"상호 보강 규칙 그룹: {', '.join(sorted(group_slugs))}",
                )
            )
            used |= group_slugs

        # Group conflicting rules as OR (pick higher confidence)
        conflicts = [i for i in interactions if i.interaction_type == "conflict"]
        for inter in conflicts:
            if inter.rule_a in used and inter.rule_b in used:
                continue
            group_id = f"conflict-{inter.rule_a}_{inter.rule_b}"
            groups.append(
                RuleGroup(
                    group_id=group_id,
                    rules=[inter.rule_a, inter.rule_b],
                    compound_type="or",
                    description=f"상충 규칙: {inter.rule_a} vs {inter.rule_b}",
                )
            )

        return groups

    def resolve_conflicts(
        self, matched_slugs: list[str], scores: dict[str, float]
    ) -> list[str]:
        """Remove lower-confidence side of conflicting rule pairs from matched set.

        Args:
            matched_slugs: slugs of rules that matched current market state
            scores: {slug: combined_score} for each matched rule

        Returns:
            Filtered list of slugs with conflicts resolved.
        """
        conflicts = self.detect_conflicts()
        to_remove: set[str] = set()

        for conflict in conflicts:
            a, b = conflict.rule_a, conflict.rule_b
            if a in matched_slugs and b in matched_slugs:
                # Remove the lower-scored one
                score_a = scores.get(a, 0)
                score_b = scores.get(b, 0)
                loser = b if score_a >= score_b else a
                to_remove.add(loser)

        return [s for s in matched_slugs if s not in to_remove]

    def boost_complements(
        self, matched_slugs: list[str], scores: dict[str, float]
    ) -> dict[str, float]:
        """Boost scores when complementary rules both fire.

        When two complementary rules both match, boost each by 20%.

        Args:
            matched_slugs: slugs of rules that matched
            scores: {slug: combined_score}

        Returns:
            Updated scores dict.
        """
        complements = self.detect_complements()
        boosted = dict(scores)
        boost_factor = 1.2

        for comp in complements:
            a, b = comp.rule_a, comp.rule_b
            if a in matched_slugs and b in matched_slugs:
                boosted[a] = min(boosted.get(a, 0) * boost_factor, 1.0)
                boosted[b] = min(boosted.get(b, 0) * boost_factor, 1.0)

        return boosted
