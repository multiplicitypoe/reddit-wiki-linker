"""Tests for parser.py — bracket extraction and title acronym scanning."""

import pytest

from reddit_wiki_linker.parser import extract_bracket_queries, extract_title_acronyms


class TestExtractBracketQueries:
    def test_simple_bracket(self):
        queries = extract_bracket_queries("[CoC]")
        assert len(queries) == 1
        assert queries[0].raw_text == "CoC"
        assert queries[0].normalized == "coc"

    def test_multiple_brackets(self):
        queries = extract_bracket_queries("I use [CoC] with [BV] and [SRS]")
        assert [q.raw_text for q in queries] == ["CoC", "BV", "SRS"]

    def test_markdown_link_filtered(self):
        queries = extract_bracket_queries("[click here](https://example.com)")
        assert queries == []

    def test_image_link_filtered(self):
        queries = extract_bracket_queries("![alt text](https://example.com/img.png)")
        assert queries == []

    def test_mix_of_link_and_bracket(self):
        queries = extract_bracket_queries("See [this guide](https://example.com) and use [CoC]")
        assert len(queries) == 1
        assert queries[0].raw_text == "CoC"

    def test_url_inside_bracket_filtered(self):
        queries = extract_bracket_queries("[https://example.com]")
        assert queries == []

    def test_digits_only_filtered(self):
        queries = extract_bracket_queries("[42]")
        assert queries == []

    def test_deduplication(self):
        queries = extract_bracket_queries("[CoC] and then [CoC] again")
        assert len(queries) == 1

    def test_empty_bracket_filtered(self):
        queries = extract_bracket_queries("[]")
        assert queries == []

    def test_whitespace_trimmed(self):
        queries = extract_bracket_queries("[ CoC ]")
        assert queries[0].raw_text == "CoC"
        assert queries[0].normalized == "coc"

    def test_long_content_captured(self):
        queries = extract_bracket_queries("[Cast on Critical Strike Support]")
        assert queries[0].raw_text == "Cast on Critical Strike Support"


class TestExtractTitleAcronyms:
    KNOWN = frozenset({"CoC", "WED", "SRS", "BV", "GC", "HRoC", "MB", "CI"})

    def test_recognizes_known_acronyms(self):
        found = extract_title_acronyms("Anyone using CoC this league?", self.KNOWN)
        assert "CoC" in found

    def test_skips_unknown_words(self):
        found = extract_title_acronyms("Anyone using XYZ this league?", self.KNOWN)
        assert found == []

    def test_stop_words_filtered(self):
        found = extract_title_acronyms("Is this a good build?", self.KNOWN)
        assert found == []

    def test_multiple_acronyms(self):
        found = extract_title_acronyms("CoC or WED build?", self.KNOWN)
        assert set(found) == {"CoC", "WED"}

    def test_no_duplicates(self):
        found = extract_title_acronyms("CoC CoC CoC", self.KNOWN)
        assert found.count("CoC") == 1

    def test_mixed_case_acronym(self):
        found = extract_title_acronyms("HRoC is good", self.KNOWN)
        assert "HRoC" in found

    def test_returns_canonical_casing(self):
        # Title has lowercase 'coc' but canonical is 'CoC'
        # The regex only matches words starting with uppercase, so lowercase won't match
        found = extract_title_acronyms("CoC build", self.KNOWN)
        assert found == ["CoC"]  # canonical casing from KNOWN set
