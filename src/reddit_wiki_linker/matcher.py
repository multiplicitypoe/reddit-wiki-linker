"""Deterministic matching engine: maps bracket queries to TermEntry objects."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from rapidfuzz import fuzz, process

from .models import BracketQuery, MatchResult, TermEntry

logger = logging.getLogger(__name__)

# Confidence thresholds
_EXACT_CONFIDENCE = 1.0
_PREFIX_CONFIDENCE = 0.85
_SUBSTRING_CONFIDENCE = 0.75
_FUZZY_ABBREV_THRESHOLD = 80   # rapidfuzz score (0–100)
_FUZZY_NAME_THRESHOLD = 75
_FUZZY_DESC_THRESHOLD = 70
_FUZZY_DESC_WEIGHT = 0.7       # scale desc fuzzy scores down

# Minimum query lengths for partial/fuzzy matching
_MIN_PREFIX_LEN = 4
_MIN_FUZZY_LEN = 2
_MIN_DESC_LEN = 8

# For very short queries (2-3 chars), raise the fuzzy bar to avoid false positives
_SHORT_FUZZY_EXTRA_THRESHOLD = 10  # adds to the threshold for len<=3 queries


@dataclass
class MatchSet:
    """Result of matching one BracketQuery against the term database."""

    query: BracketQuery
    matches: list[MatchResult]   # all matches above threshold, sorted by confidence desc
    is_ambiguous: bool           # True if multiple distinct full_names at top confidence


class Matcher:
    """
    Stateful matcher that holds the loaded term list.
    Call reload() whenever the term database changes.
    """

    def __init__(self, fuzzy_threshold: int = 80) -> None:
        self._terms: list[TermEntry] = []
        self._fuzzy_threshold = fuzzy_threshold

        # Indexed lookups (rebuilt on reload)
        self._by_abbrev: dict[str, list[TermEntry]] = {}     # lower(abbrev) -> [entries]
        self._by_full_name: dict[str, list[TermEntry]] = {}  # lower(full_name) -> [entries]
        self._by_alias: dict[str, list[TermEntry]] = {}      # lower(alias) -> [entries]

    def reload(self, terms: list[TermEntry]) -> None:
        """Replace the current term list and rebuild indexes."""
        self._terms = list(terms)
        self._by_abbrev = {}
        self._by_full_name = {}
        self._by_alias = {}

        for entry in self._terms:
            key_abbrev = entry.abbreviation.lower()
            self._by_abbrev.setdefault(key_abbrev, []).append(entry)

            key_name = entry.full_name.lower()
            self._by_full_name.setdefault(key_name, []).append(entry)

            for alias in entry.aliases:
                key_alias = alias.lower()
                self._by_alias.setdefault(key_alias, []).append(entry)

        logger.debug("Matcher reloaded with %d terms", len(self._terms))

    def match(self, query: BracketQuery) -> MatchSet:
        """Run the full matching pipeline for a single query."""
        q = query.normalized
        results: list[MatchResult] = []

        # 1. Exact abbreviation match
        if q in self._by_abbrev:
            for entry in self._by_abbrev[q]:
                results.append(MatchResult(entry, _EXACT_CONFIDENCE, "exact_abbrev"))

        # 2. Exact full-name match
        if q in self._by_full_name:
            for entry in self._by_full_name[q]:
                if not _already_matched(results, entry):
                    results.append(MatchResult(entry, _EXACT_CONFIDENCE, "exact_name"))

        # 3. Exact alias match
        if q in self._by_alias:
            for entry in self._by_alias[q]:
                if not _already_matched(results, entry):
                    results.append(MatchResult(entry, _EXACT_CONFIDENCE, "exact_alias"))

        # If we have exact matches, return them (may be ambiguous)
        if results:
            return _build_match_set(query, results)

        # 4. Prefix / substring of full name (4+ char queries)
        if len(q) >= _MIN_PREFIX_LEN:
            for entry in self._terms:
                lower_name = entry.full_name.lower()
                if lower_name.startswith(q):
                    if not _already_matched(results, entry):
                        results.append(MatchResult(entry, _PREFIX_CONFIDENCE, "prefix_name"))
                elif q in lower_name:
                    if not _already_matched(results, entry):
                        results.append(MatchResult(entry, _SUBSTRING_CONFIDENCE, "substring_name"))

        if results:
            results.sort(key=lambda r: r.confidence, reverse=True)
            return _build_match_set(query, results)

        # 5. Fuzzy abbreviation match
        if len(q) >= _MIN_FUZZY_LEN:
            threshold = self._fuzzy_threshold
            if len(q) <= 3:
                threshold = min(threshold + _SHORT_FUZZY_EXTRA_THRESHOLD, 95)

            abbrev_keys = list(self._by_abbrev.keys())
            if abbrev_keys:
                fuzzy_results = process.extract(
                    q, abbrev_keys, scorer=fuzz.ratio, limit=5
                )
                for matched_key, score, _ in fuzzy_results:
                    if score >= threshold:
                        for entry in self._by_abbrev[matched_key]:
                            if not _already_matched(results, entry):
                                results.append(
                                    MatchResult(entry, score / 100.0, "fuzzy_abbrev")
                                )

        # 6. Fuzzy full-name match
        if len(q) >= _MIN_FUZZY_LEN:
            name_keys = list(self._by_full_name.keys())
            if name_keys:
                fuzzy_results = process.extract(
                    q, name_keys, scorer=fuzz.token_set_ratio, limit=5
                )
                for matched_key, score, _ in fuzzy_results:
                    if score >= _FUZZY_NAME_THRESHOLD:
                        for entry in self._by_full_name[matched_key]:
                            if not _already_matched(results, entry):
                                results.append(
                                    MatchResult(entry, score / 100.0, "fuzzy_name")
                                )

        if results:
            results.sort(key=lambda r: r.confidence, reverse=True)
            return _build_match_set(query, results)

        # 7. Token set match on descriptions (8+ char queries only)
        if len(q) >= _MIN_DESC_LEN:
            for entry in self._terms:
                score = fuzz.token_set_ratio(q, entry.description.lower())
                if score >= _FUZZY_DESC_THRESHOLD:
                    if not _already_matched(results, entry):
                        results.append(
                            MatchResult(
                                entry, (score / 100.0) * _FUZZY_DESC_WEIGHT, "fuzzy_desc"
                            )
                        )

        results.sort(key=lambda r: r.confidence, reverse=True)
        return _build_match_set(query, results)

    @property
    def term_count(self) -> int:
        return len(self._terms)

    @property
    def known_abbreviations(self) -> frozenset[str]:
        """All known abbreviations (original casing), for title scanning."""
        return frozenset(e.abbreviation for e in self._terms)


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _already_matched(results: list[MatchResult], entry: TermEntry) -> bool:
    return any(r.entry.term_id == entry.term_id for r in results)


def _build_match_set(query: BracketQuery, results: list[MatchResult]) -> MatchSet:
    """Deduplicate by full_name, determine ambiguity, and return the MatchSet."""
    if not results:
        return MatchSet(query=query, matches=[], is_ambiguous=False)

    # Sort by confidence descending
    results = sorted(results, key=lambda r: r.confidence, reverse=True)

    # Deduplicate by full_name (keep highest-confidence entry for each full_name)
    seen_names: set[str] = set()
    deduped: list[MatchResult] = []
    for r in results:
        key = r.entry.full_name.lower()
        if key not in seen_names:
            seen_names.add(key)
            deduped.append(r)
    results = deduped

    # Ambiguous if multiple distinct full_names at the top confidence level
    top_conf = results[0].confidence
    top_matches = [r for r in results if r.confidence >= top_conf - 0.001]
    is_ambiguous = len(top_matches) > 1

    return MatchSet(query=query, matches=results, is_ambiguous=is_ambiguous)
