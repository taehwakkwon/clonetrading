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
    # Futures-specific fields
    direction: str = ""  # "long" / "short" / "flat"
    entry_zone: str = ""  # price range
    take_profit: str = ""  # price or %
    stop_loss: str = ""  # price or %
    max_leverage: int = 0  # 0=unspecified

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


CRYPTO_FUTURES_EXTRACTION_PROMPT = """\
당신은 크립토 선물(퓨처스) 매매 콘텐츠 분석 전문가입니다. 아래 콘텐츠에서 조건부 선물 매매 규칙을 추출하세요.

규칙이란: "상황 X일 때 → 롱/숏/포지션청산을 한다" 형태의 선물 매매 기준입니다.

예시:
- "비트코인이 쌍봉 패턴 형성 시 → 숏, 손절 고점+2%, 목표 -5%"
- "4시간봉 RSI 30 이하 + 펀딩레이트 음수 → BTC 롱, 레버리지 3배"
- "주요 지지선(예: 80K) 이탈 시 → 숏 진입, SL 81K, TP 75K"
- "볼밴 하단 터치 + 거래량 급증 → 롱, TP 볼밴 상단"

가능한 한 정량적 조건(가격, RSI, 이평선, 펀딩레이트 등)을 포함하세요.
방향(long/short/flat)은 반드시 명시하세요.
투자와 무관한 내용(인사말, 면책조항 등)은 무시하세요.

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
    "condition": "발동 조건 (정량적, 가격/지표 포함)",
    "action": "매매 행동 (방향, 레버리지, TP/SL 포함)",
    "market": ["crypto"],
    "rationale": "왜 이 규칙이 유효한지 근거",
    "direction": "long 또는 short 또는 flat",
    "entry_zone": "진입 가격대 (예: 82000-83000)",
    "take_profit": "목표가 또는 % (예: 85000 또는 +3%)",
    "stop_loss": "손절가 또는 % (예: 80000 또는 -2%)",
    "max_leverage": 3
  }}
]
```"""


class RuleExtractor:
    """Extract conditional trading rules from raw content using LLM."""

    def __init__(self, llm_config: dict):
        self.llm_config = llm_config

    def extract(
        self,
        content: str,
        title: str,
        source_id: str,
        source_ref: str,
        existing_rules: list[str],
        market: str = "us",
    ) -> list[ExtractedRule]:
        """Extract rules from a single piece of content."""
        from ct.llm import completion

        existing_str = "\n".join(f"- {r}" for r in existing_rules) if existing_rules else "(없음)"

        template = CRYPTO_FUTURES_EXTRACTION_PROMPT if "crypto" in market else EXTRACTION_PROMPT

        prompt = template.format(
            title=title,
            source_id=source_id,
            content=content[:8000],  # Truncate very long content
            existing_rules=existing_str,
        )

        raw = completion(prompt, self.llm_config)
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
                    direction=item.get("direction", ""),
                    entry_zone=item.get("entry_zone", ""),
                    take_profit=item.get("take_profit", ""),
                    stop_loss=item.get("stop_loss", ""),
                    max_leverage=int(item.get("max_leverage", 0) or 0),
                )
            )

        return rules
