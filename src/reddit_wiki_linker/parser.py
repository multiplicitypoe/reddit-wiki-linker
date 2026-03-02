"""Parse bracket queries and title acronyms from Reddit comments/posts."""

from __future__ import annotations

import re

from .models import BracketQuery

# Matches [term] but NOT [text](url) (markdown links) or ![alt](img) (images).
# Also rejects bare URLs inside brackets.
_BRACKET_RE = re.compile(r'(?<!\!)\[([^\[\]]{1,100})\](?!\()')

# Looks like a URL inside brackets
_URL_RE = re.compile(r'https?://')

# Only digits/whitespace — not a term
_DIGITS_ONLY_RE = re.compile(r'^[\d\s]+$')

# Title acronym detection: 2+ uppercase letters (with optional lowercase letters for mixed like HRoC)
# Matches words that are primarily uppercase (at least 2 uppercase chars, short words)
_TITLE_ACRONYM_RE = re.compile(r'\b([A-Z][A-Za-z]{1,10})\b')

# Common English words to exclude from title acronym scanning (stop-list)
_STOP_WORDS: frozenset[str] = frozenset({
    "I", "In", "It", "Is", "If", "An", "As", "At", "Be", "By", "Do",
    "Go", "He", "Hi", "Me", "My", "No", "Of", "On", "Or", "So", "To",
    "Up", "Us", "We", "A", "The", "And", "But", "For", "Not", "You",
    "Are", "Was", "Has", "Had", "Can", "Did", "Get", "Got", "Let",
    "New", "Now", "Old", "One", "Our", "Own", "See", "Set", "She",
    "Too", "Two", "Use", "Way", "Who", "Why", "Yes", "Yet",
    # PoE-specific common non-acronym words that appear capitalized
    "Path", "Exile", "Act", "Map", "Boss", "Gem", "Lab", "Loot",
    "Fire", "Cold", "Mana", "Life", "Area", "Flask", "Node", "Tree",
    "PoE", "GGG",  # These are known abbreviations but not term lookups
})


def extract_bracket_queries(text: str) -> list[BracketQuery]:
    """Extract [term] queries from a comment body, filtering markdown links."""
    results: list[BracketQuery] = []
    seen: set[str] = set()

    for match in _BRACKET_RE.finditer(text):
        raw = match.group(1).strip()

        # Skip if looks like a URL
        if _URL_RE.search(raw):
            continue

        # Skip if only digits/whitespace
        if _DIGITS_ONLY_RE.match(raw):
            continue

        # Skip empty
        if not raw:
            continue

        normalized = raw.lower().strip()

        # Deduplicate within the same comment
        if normalized in seen:
            continue
        seen.add(normalized)

        results.append(BracketQuery(raw_text=raw, normalized=normalized))

    return results


def extract_title_acronyms(
    title: str,
    known_abbreviations: frozenset[str],
    exclude: frozenset[str] = frozenset(),
) -> list[str]:
    """
    Scan a post title for recognized acronyms.

    Returns list of recognized abbreviation strings (case-preserved as in known_abbreviations).
    Only returns acronyms that are in the known_abbreviations set (case-insensitive).
    Terms in `exclude` (case-insensitive) are suppressed.
    """
    found: list[str] = []
    seen: set[str] = set()

    # Build lowercase exclusion set
    lower_exclude = {e.lower() for e in exclude}

    # Build a lowercase lookup map from known abbreviations
    lower_known = {a.lower(): a for a in known_abbreviations}

    for match in _TITLE_ACRONYM_RE.finditer(title):
        word = match.group(1)

        if word in _STOP_WORDS:
            continue

        lower_word = word.lower()

        if lower_word in lower_exclude:
            continue

        if lower_word in lower_known and lower_word not in seen:
            seen.add(lower_word)
            found.append(lower_known[lower_word])  # return canonical casing

    return found


