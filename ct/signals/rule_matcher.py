"""Match wiki rules against current market state using LLM."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import frontmatter


@dataclass
class RuleMatch:
    """A rule that matched current market conditions."""

    rule_name: str
    rule_slug: str
    condition: str
    action: str
    confidence: float
    match_score: float  # 0-1, how well current state matches condition
    reasoning: str


MATCHING_PROMPT = """\
당신은 시장 분석 전문가입니다. 아래 규칙의 발동 조건이 현재 시장 상태와 매칭되는지 판단하세요.

## 현재 시장 상태
{market_state}

## 규칙 목록
{rules_json}

각 규칙에 대해 현재 시장 상태가 규칙의 condition을 만족하는지 0~1 점수로 평가하세요.
- 1.0: 조건이 완벽히 충족됨
- 0.7~0.9: 대부분 충족, 일부 불확실
- 0.3~0.6: 부분적으로 충족
- 0~0.2: 충족되지 않음

JSON으로 응답:
```json
[
  {{
    "slug": "규칙 slug",
    "match_score": 0.85,
    "reasoning": "왜 매칭/비매칭되는지 한 줄 설명"
  }}
]
```"""


class RuleMatcher:
    """Match wiki rules against current market state."""

    def __init__(self, wiki_dir: Path, llm_config: dict):
        self.rules_dir = wiki_dir / "rules"
        self.model = llm_config.get("matching_model", "openai/gpt-4o-mini")
        self.threshold = llm_config.get("confidence_threshold", 0.5)

    def match(self, market_state: dict, market: str) -> list[RuleMatch]:
        """Find rules whose conditions match current market state."""
        rules = self._load_active_rules(market)
        if not rules:
            return []

        scored = self._score_rules(rules, market_state)

        # Filter by combined score (rule confidence * match score)
        matches: list[RuleMatch] = []
        for item in scored:
            slug = item["slug"]
            if slug not in rules:
                continue
            meta = rules[slug]
            confidence = meta.get("confidence", 0.5)
            match_score = item.get("match_score", 0)
            combined = confidence * match_score

            if combined >= self.threshold * 0.5 and match_score >= 0.5:
                matches.append(
                    RuleMatch(
                        rule_name=meta.get("name", slug),
                        rule_slug=slug,
                        condition=meta.get("condition", ""),
                        action=meta.get("action", ""),
                        confidence=confidence,
                        match_score=match_score,
                        reasoning=item.get("reasoning", ""),
                    )
                )

        return sorted(matches, key=lambda m: m.confidence * m.match_score, reverse=True)

    def _load_active_rules(self, market: str) -> dict[str, dict]:
        """Load active rules for the given market."""
        rules: dict[str, dict] = {}
        if not self.rules_dir.exists():
            return rules

        for f in self.rules_dir.glob("*.md"):
            try:
                post = frontmatter.load(f)
                if post.get("status") == "deprecated":
                    continue
                rule_markets = post.get("market", [])
                if market in rule_markets or not rule_markets:
                    rules[f.stem] = dict(post.metadata)
            except Exception:
                continue

        return rules

    def _score_rules(self, rules: dict[str, dict], market_state: dict) -> list[dict]:
        """Use LLM to score how well each rule's condition matches market state."""
        import litellm

        rules_json = json.dumps(
            [
                {
                    "slug": slug,
                    "name": meta.get("name", slug),
                    "condition": meta.get("condition", ""),
                }
                for slug, meta in rules.items()
            ],
            ensure_ascii=False,
            indent=2,
        )

        state_str = json.dumps(market_state, ensure_ascii=False, indent=2)

        prompt = MATCHING_PROMPT.format(
            market_state=state_str,
            rules_json=rules_json,
        )

        response = litellm.completion(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0.1,
        )

        raw = response.choices[0].message.content
        return self._parse_scores(raw)

    def _parse_scores(self, raw: str) -> list[dict]:
        """Parse LLM scoring response."""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            import re

            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if match:
                data = json.loads(match.group())
            else:
                return []

        if isinstance(data, dict):
            data = data.get("rules", data.get("results", []))

        return [d for d in data if isinstance(d, dict)]
