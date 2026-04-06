"""Extract streamer's current directional bias from recent summaries."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import frontmatter


@dataclass
class DirectionBias:
    """Streamer's current directional view."""

    direction: str  # "long", "short", "flat"
    confidence: float  # 0-1
    key_levels: dict = field(default_factory=dict)  # {"support": [...], "resistance": [...]}
    entry_zone: str = ""
    stop_loss: str = ""
    take_profit: str = ""
    reasoning: str = ""
    source_date: str = ""
    source_id: str = ""


DIRECTION_PROMPT = """\
당신은 크립토 선물 트레이더의 방향성 분석 전문가입니다.
아래 최근 라이브 요약본들을 읽고 이 트레이더의 **현재** 방향성과 핵심 가격 레벨을 추출하세요.

가장 최근 요약본의 관점을 우선하되, 이전 요약본과의 일관성도 고려하세요.

---
{summaries}
---

JSON으로 응답하세요:
```json
{{
  "direction": "long 또는 short 또는 flat",
  "confidence": 0.8,
  "key_levels": {{
    "support": [80000, 78000],
    "resistance": [85000, 87000]
  }},
  "entry_zone": "진입 가격대 (예: 82000-83000)",
  "stop_loss": "손절 기준 (예: 79500 또는 -3%)",
  "take_profit": "목표가 (예: 86000 또는 +4%)",
  "reasoning": "방향성 판단 근거 한 줄 요약"
}}
```"""


class DirectionExtractor:
    """Extract current directional bias from recent raw summaries."""

    def __init__(self, wiki_dir: Path, llm_config: dict, source_id: str = "bulljangdantawang"):
        self.raw_dir = wiki_dir / "raw" / source_id
        self.llm_config = llm_config
        self.source_id = source_id

    def extract(self, n_recent: int = 3) -> DirectionBias | None:
        """Read the most recent n summaries and extract directional bias."""
        if not self.raw_dir.exists():
            return None

        files = sorted(self.raw_dir.glob("*.md"), reverse=True)[:n_recent]
        if not files:
            return None

        summaries_parts: list[str] = []
        latest_date = ""
        for f in files:
            post = frontmatter.load(f)
            title = post.get("title", f.stem)
            date_str = post.get("date", "")
            if not latest_date:
                latest_date = str(date_str)
            summaries_parts.append(f"### {title} ({date_str})\n{post.content[:3000]}")

        combined = "\n\n---\n\n".join(summaries_parts)
        prompt = DIRECTION_PROMPT.format(summaries=combined)

        from ct.llm import completion

        raw = completion(prompt, self.llm_config)
        return self._parse(raw, latest_date)

    def _parse(self, raw: str, source_date: str) -> DirectionBias | None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                data = json.loads(match.group())
            else:
                return None

        direction = data.get("direction", "flat")
        if direction not in ("long", "short", "flat"):
            direction = "flat"

        return DirectionBias(
            direction=direction,
            confidence=float(data.get("confidence", 0.5)),
            key_levels=data.get("key_levels", {}),
            entry_zone=str(data.get("entry_zone", "")),
            stop_loss=str(data.get("stop_loss", "")),
            take_profit=str(data.get("take_profit", "")),
            reasoning=str(data.get("reasoning", "")),
            source_date=source_date,
            source_id=self.source_id,
        )
