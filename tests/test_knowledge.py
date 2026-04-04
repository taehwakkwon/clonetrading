"""Tests for the knowledge module."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import frontmatter
import pytest

from ct.knowledge.rule_extractor import ExtractedRule, RuleExtractor
from ct.knowledge.rule_merger import RuleMerger
from ct.knowledge.indexer import Indexer
from ct.knowledge.compiler import WikiCompiler


class TestExtractedRule:
    def test_slug_korean(self):
        rule = ExtractedRule(
            name="VIX 급등 시 방어주 전환",
            condition="VIX > 30",
            action="buy XLU",
            market=["us"],
            rationale="test",
            source_id="s",
            source_ref="r",
        )
        slug = rule.slug()
        assert len(slug) > 0
        assert "/" not in slug

    def test_slug_english(self):
        rule = ExtractedRule(
            name="Earnings Surprise Buy",
            condition="earnings > 10%",
            action="buy",
            market=["us"],
            rationale="test",
            source_id="s",
            source_ref="r",
        )
        assert rule.slug() == "earnings-surprise-buy"


class TestRuleExtractor:
    def test_parse_response_array(self):
        extractor = RuleExtractor({"extraction_model": "test"})
        raw = '''[
            {
                "name": "VIX 방어",
                "condition": "VIX > 30",
                "action": "buy XLU",
                "market": ["us"],
                "rationale": "공포 구간"
            }
        ]'''
        rules = extractor._parse_response(raw, "src1", "raw/src1/file.md")
        assert len(rules) == 1
        assert rules[0].name == "VIX 방어"
        assert rules[0].source_id == "src1"

    def test_parse_response_dict_wrapper(self):
        extractor = RuleExtractor({"extraction_model": "test"})
        raw = '{"rules": [{"name": "test", "condition": "x > 1", "action": "buy"}]}'
        rules = extractor._parse_response(raw, "s", "r")
        assert len(rules) == 1

    def test_parse_response_empty(self):
        extractor = RuleExtractor({"extraction_model": "test"})
        rules = extractor._parse_response("[]", "s", "r")
        assert len(rules) == 0

    def test_parse_response_invalid_json(self):
        extractor = RuleExtractor({"extraction_model": "test"})
        rules = extractor._parse_response("not json at all", "s", "r")
        assert len(rules) == 0

    def test_parse_response_code_block(self):
        extractor = RuleExtractor({"extraction_model": "test"})
        raw = '```json\n[{"name": "test", "condition": "x", "action": "buy"}]\n```'
        rules = extractor._parse_response(raw, "s", "r")
        assert len(rules) == 1


class TestRuleMerger:
    def _make_rule(self, name="Test Rule", condition="VIX > 30"):
        return ExtractedRule(
            name=name,
            condition=condition,
            action="buy XLU",
            market=["us"],
            rationale="test reason",
            source_id="src1",
            source_ref="raw/src1/file.md",
        )

    def test_create_new_rule(self, tmp_path):
        rules_dir = tmp_path / "rules"
        merger = RuleMerger(rules_dir)

        rule = self._make_rule()
        result = merger.merge(rule)

        assert result.action == "new"
        assert result.path is not None
        assert result.path.exists()

        post = frontmatter.load(result.path)
        assert post["name"] == "Test Rule"
        assert post["confidence"] == 0.5
        assert post["hit_count"] == 0
        assert post["status"] == "active"

    def test_merge_duplicate_adds_source(self, tmp_path):
        rules_dir = tmp_path / "rules"
        merger = RuleMerger(rules_dir)

        # Create first rule
        rule1 = self._make_rule()
        merger.merge(rule1)

        # Create same rule from different source
        rule2 = ExtractedRule(
            name="Test Rule",
            condition="VIX > 30",
            action="buy XLU",
            market=["us"],
            rationale="different reason",
            source_id="src2",
            source_ref="raw/src2/file.md",
        )
        # Re-init merger to reload existing
        merger = RuleMerger(rules_dir)
        result = merger.merge(rule2)

        assert result.action == "merged"
        post = frontmatter.load(result.path)
        assert "src2" in post["sources"]

    def test_get_existing_names(self, tmp_path):
        rules_dir = tmp_path / "rules"
        merger = RuleMerger(rules_dir)

        merger.merge(self._make_rule())
        names = merger.get_existing_names()
        assert len(names) == 1
        assert "VIX > 30" in names[0]


class TestIndexer:
    def test_rebuild_empty_wiki(self, tmp_path):
        indexer = Indexer(tmp_path)
        indexer.rebuild()

        index = (tmp_path / "INDEX.md").read_text()
        assert "Knowledge Base" in index
        assert "아직 추출된 규칙 없음" in index

    def test_rebuild_with_rules(self, tmp_path):
        rules_dir = tmp_path / "rules"
        rules_dir.mkdir()

        post = frontmatter.Post(
            "test body",
            name="VIX 방어",
            confidence=0.72,
            status="active",
        )
        (rules_dir / "vix-defense.md").write_text(frontmatter.dumps(post))

        indexer = Indexer(tmp_path)
        indexer.rebuild()

        index = (tmp_path / "INDEX.md").read_text()
        assert "VIX 방어" in index
        assert "0.72" in index


class TestWikiCompiler:
    def test_find_uncompiled(self, tmp_path):
        raw_dir = tmp_path / "raw" / "test"
        raw_dir.mkdir(parents=True)

        # Uncompiled file
        post1 = frontmatter.Post("content1", compiled=False, title="t1", source_id="test")
        (raw_dir / "2026-04-01-v1.md").write_text(frontmatter.dumps(post1))

        # Compiled file
        post2 = frontmatter.Post("content2", compiled=True, title="t2", source_id="test")
        (raw_dir / "2026-04-02-v2.md").write_text(frontmatter.dumps(post2))

        compiler = WikiCompiler(tmp_path, {"extraction_model": "test"})
        uncompiled = compiler.find_uncompiled()

        assert len(uncompiled) == 1
        assert "v1" in uncompiled[0].name
