"""Tests for response_formatter.py."""

import json
from pathlib import Path

import pytest

from reddit_wiki_linker.matcher import Matcher
from reddit_wiki_linker.models import BracketQuery, TermEntry
from reddit_wiki_linker.response_formatter import format_reply, format_title_reply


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


class TestFormatReply:
    def test_single_match_contains_name_and_url(self, matcher):
        ms = matcher.match(_q("BV"))
        reply = format_reply([ms])
        assert reply is not None
        assert "Blade Vortex" in reply
        assert "poewiki.net" in reply

    def test_includes_footer(self, matcher):
        ms = matcher.match(_q("BV"))
        reply = format_reply([ms])
        assert "I am a bot" in reply

    def test_no_match_returns_none(self, matcher):
        ms = matcher.match(_q("zzznomatch"))
        assert format_reply([ms]) is None

    def test_all_no_match_returns_none(self, matcher):
        ms1 = matcher.match(_q("zzz1"))
        ms2 = matcher.match(_q("zzz2"))
        assert format_reply([ms1, ms2]) is None

    def test_ambiguous_shows_options(self, matcher):
        ms = matcher.match(_q("CoC"))
        reply = format_reply([ms])
        assert reply is not None
        assert "could refer to" in reply
        assert "Cast on Critical Strike Support" in reply
        assert "Chains of Command" in reply

    def test_ambiguous_shows_disambiguation_hint(self, matcher):
        ms = matcher.match(_q("CoC"))
        reply = format_reply([ms])
        assert "Use [" in reply

    def test_multiple_queries_bullet_list(self, matcher):
        ms1 = matcher.match(_q("BV"))
        ms2 = matcher.match(_q("SRS"))
        reply = format_reply([ms1, ms2])
        assert reply is not None
        assert reply.startswith("- ")

    def test_max_terms_respected(self, matcher):
        queries = [_q("BV"), _q("SRS"), _q("CI")]
        match_sets = [matcher.match(q) for q in queries]
        reply = format_reply(match_sets, max_terms=1)
        # Only first term shown
        assert "Blade Vortex" in reply
        assert "Summon Raging Spirits" not in reply


class TestFormatTitleReply:
    def test_title_reply_has_header(self, matcher):
        ms = matcher.match(_q("BV"))
        reply = format_title_reply([ms])
        assert reply is not None
        assert "Acronyms used in this post" in reply

    def test_title_reply_no_match_returns_none(self, matcher):
        ms = matcher.match(_q("zzznomatch"))
        assert format_title_reply([ms]) is None

    def test_title_reply_includes_footer(self, matcher):
        ms = matcher.match(_q("BV"))
        reply = format_title_reply([ms])
        assert "I am a bot" in reply
