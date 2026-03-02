"""Tests for matcher.py — the deterministic matching pipeline."""

import json
from pathlib import Path

import pytest

from reddit_wiki_linker.matcher import Matcher
from reddit_wiki_linker.models import BracketQuery, TermEntry


def _load_sample_terms() -> list[TermEntry]:
    fixture = Path(__file__).parent / "fixtures" / "sample_mapping.json"
    with open(fixture) as f:
        raw = json.load(f)
    return [
        TermEntry(
            term_id=item["term_id"],
            abbreviation=item["abbreviation"],
            full_name=item["full_name"],
            description=item.get("description", ""),
            wiki_url=item.get("wiki_url", ""),
            category=item.get("category", "mechanic"),
            aliases=tuple(item.get("aliases", [])),
            disambiguation_note=item.get("disambiguation_note", ""),
            source=item.get("source", "manual"),
        )
        for item in raw
    ]


@pytest.fixture
def matcher() -> Matcher:
    m = Matcher(fuzzy_threshold=80)
    m.reload(_load_sample_terms())
    return m


def _q(text: str) -> BracketQuery:
    return BracketQuery(raw_text=text, normalized=text.lower())


class TestExactMatches:
    def test_exact_abbrev(self, matcher):
        ms = matcher.match(_q("BV"))
        assert ms.matches
        assert ms.matches[0].match_type == "exact_abbrev"
        assert ms.matches[0].entry.full_name == "Blade Vortex"
        assert ms.matches[0].confidence == 1.0

    def test_exact_abbrev_case_insensitive(self, matcher):
        ms = matcher.match(_q("bv"))
        assert ms.matches
        assert ms.matches[0].entry.full_name == "Blade Vortex"

    def test_exact_full_name(self, matcher):
        ms = matcher.match(_q("blade vortex"))
        assert ms.matches
        assert ms.matches[0].match_type == "exact_name"

    def test_exact_alias(self, matcher):
        # WED has alias "EDwA"
        ms = matcher.match(_q("edwa"))
        assert ms.matches
        assert ms.matches[0].match_type in ("exact_abbrev", "exact_alias")
        assert ms.matches[0].entry.full_name == "Elemental Damage with Attacks Support"


class TestAmbiguousMatches:
    def test_coc_is_ambiguous(self, matcher):
        ms = matcher.match(_q("CoC"))
        assert ms.is_ambiguous
        full_names = {r.entry.full_name for r in ms.matches}
        assert "Cast on Critical Strike Support" in full_names
        assert "Chains of Command" in full_names

    def test_ambiguous_dedup_by_full_name(self, matcher):
        """Duplicate entries with same full_name should be deduped."""
        ms = matcher.match(_q("CoC"))
        full_names = [r.entry.full_name for r in ms.matches]
        assert len(full_names) == len(set(full_names))


class TestFuzzyMatches:
    def test_fuzzy_name_match(self, matcher):
        ms = matcher.match(_q("bladevortex"))
        assert ms.matches
        assert ms.matches[0].entry.full_name == "Blade Vortex"
        assert ms.matches[0].confidence >= 0.9

    def test_short_query_higher_threshold(self, matcher):
        # 2-3 char queries need higher confidence to avoid false positives
        ms = matcher.match(_q("bx"))  # shouldn't match BV (too different)
        # If it matches, confidence must be high
        if ms.matches:
            assert ms.matches[0].confidence >= 0.9

    def test_no_match_returns_empty(self, matcher):
        ms = matcher.match(_q("zzznomatch"))
        assert not ms.matches
        assert not ms.is_ambiguous


class TestNoMatch:
    def test_empty_known_abbreviations_on_no_terms(self):
        m = Matcher()
        m.reload([])
        assert m.known_abbreviations == frozenset()

    def test_known_abbreviations_populated(self, matcher):
        known = matcher.known_abbreviations
        assert "CoC" in known
        assert "BV" in known
        assert "SRS" in known
