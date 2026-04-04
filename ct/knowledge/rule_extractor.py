"""LLM-based rule extraction from raw content."""

from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass
class ExtractedRule:
    """A conditional trading rule extracted from content."""

    name: str
    condition: str
    action: str
    market: list[str]
    rationale: str
    source_id: str
    source_ref: str  # path to raw content

    def slug(self) -> str:
        """Generate a filesystem-safe slug from name."""
        import re

        s = self.name.lower().strip()
        s = re.sub(r"[^\w\s가-힣-]", "", s)
        s = re.sub(r"\s+", "-", s)
        return s[:60]


EXTRACTION_PROMPT = """\
당신은 투자 콘텐츠 분석 전문가입니다. 아래 콘텐츠에서 조건부 매매 규칙을 추출하세요.

규칙이란: "상황 X일 때 → 액션 Y를 한다" 형태의 투자 판단 기준입니다.

예시:
- "VIX가 30을 3일 연속 초과하면 → 주식 비중을 40%로 줄이고 방어주(XLU, XLP) 비중 확대"
- "실적 서프라이즈가 10% 이상이면 → 해당 종목 매수"
- "금리 인상 사이클이 끝나면 → 성장주 비중 확대"

가능한 한 정량적 조건을 포함하세요 (숫자, 기간, 비율 등).
투자와 무관한 내용은 무시하세요.

기존에 이미 추출된 규칙 목록:
{existing_rules}

위 기존 규칙과 동일하거나 매우 유사한 규칙은 제외하세요.

---
콘텐츠 제목: {title}
콘텐츠 출처: {source_id}

{content}
---

JSON 형태로 응답하세요. 규칙이 없으면 빈 배열을 반환하세요:
```json
[
  {{
    "name": "규칙 이름 (한국어, 간결하게)",
    "condition": "발동 조건 (가능한 한 정량적으로)",
    "action": "매매 행동 (종목, 방향, 비중 포함)",
    "market": ["us"],
    "rationale": "왜 이 규칙이 유효한지 근거"
  }}
]
```"""


class RuleExtractor:
    """Extract conditional trading rules from raw content using LLM."""

    def __init__(self, llm_config: dict):
        self.model = llm_config.get("extraction_model", "openai/gpt-4o")

    def extract(
        self,
        content: str,
        title: str,
        source_id: str,
        source_ref: str,
        existing_rules: list[str],
    ) -> list[ExtractedRule]:
        """Extract rules from a single piece of content."""
        import litellm

        existing_str = "\n".join(f"- {r}" for r in existing_rules) if existing_rules else "(없음)"

        prompt = EXTRACTION_PROMPT.format(
            title=title,
            source_id=source_id,
            content=content[:8000],  # Truncate very long content
            existing_rules=existing_str,
        )

        response = litellm.completion(
            model=self.model,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0.2,
        )

        raw = response.choices[0].message.content
        return self._parse_response(raw, source_id, source_ref)

    def _parse_response(
        self, raw: str, source_id: str, source_ref: str
    ) -> list[ExtractedRule]:
        """Parse LLM JSON response into ExtractedRule objects."""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            # Try to extract JSON array from markdown code block
            import re

            match = re.search(r"\[.*\]", raw, re.DOTALL)
            if match:
                data = json.loads(match.group())
            else:
                return []

        # Handle both {"rules": [...]} and [...] formats
        if isinstance(data, dict):
            data = data.get("rules", [])

        rules: list[ExtractedRule] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            if not item.get("name") or not item.get("condition"):
                continue

            rules.append(
                ExtractedRule(
                    name=item["name"],
                    condition=item["condition"],
                    action=item.get("action", ""),
                    market=item.get("market", ["us"]),
                    rationale=item.get("rationale", ""),
                    source_id=source_id,
                    source_ref=source_ref,
                )
            )

        return rules
