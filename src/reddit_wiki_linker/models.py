"""Data models for the Reddit Wiki Linker bot."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TermEntry:
    """A single term/acronym with its definition and metadata."""

    term_id: str                        # e.g. "coc_cast_on_crit"
    abbreviation: str                   # "CoC"
    full_name: str                      # "Cast on Critical Strike Support"
    description: str                    # Brief context
    wiki_url: str                       # Link to wiki page
    category: str = "mechanic"          # "skill" | "item" | "currency" | "mechanic" | "slang"
    aliases: tuple[str, ...] = ()       # Additional search terms
    disambiguation_note: str = ""       # "the support gem" (for multi-meaning terms)
    source: str = "manual"              # "poewiki" | "poe2wiki" | "subreddit_wiki" | "manual"


@dataclass(frozen=True)
class MatchResult:
    """A single match from the matching engine."""

    entry: TermEntry
    confidence: float       # 0.0 to 1.0
    match_type: str         # "exact_abbrev" | "exact_name" | "exact_alias" |
                            # "prefix_name" | "substring_name" |
                            # "fuzzy_abbrev" | "fuzzy_name" | "fuzzy_desc"


@dataclass(frozen=True)
class BracketQuery:
    """A parsed bracket query from a comment or post."""

    raw_text: str           # Original text inside brackets, e.g. "CoC"
    normalized: str         # Lowercased/stripped for matching


