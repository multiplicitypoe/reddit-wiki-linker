"""Quick demo showing the matcher and formatter working end-to-end."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from reddit_wiki_linker.bot import _load_extra_terms
from reddit_wiki_linker.matcher import Matcher
from reddit_wiki_linker.models import BracketQuery, TermEntry
from reddit_wiki_linker.parser import extract_bracket_queries, extract_title_acronyms
from reddit_wiki_linker.response_formatter import format_reply, format_title_reply


def section(title: str) -> None:
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")


def _load_fixtures() -> list[TermEntry]:
    fixture_path = Path(__file__).parent.parent / "tests" / "fixtures" / "sample_mapping.json"
    with open(fixture_path) as f:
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


def main() -> None:
    extra_terms = _load_extra_terms()
    fixture_terms = _load_fixtures()
    # Merge: fixture terms first, extra terms supplement (no duplicates by term_id)
    seen = {t.term_id for t in fixture_terms}
    terms = fixture_terms + [t for t in extra_terms if t.term_id not in seen]
    print(f"Loaded {len(terms)} terms ({len(fixture_terms)} fixtures + {len(extra_terms)} extra)")

    matcher = Matcher(fuzzy_threshold=80)
    matcher.reload(terms)

    # 1. Single exact match
    section("1. Single exact match: [CoC]")
    q = BracketQuery("CoC", "coc")
    ms = matcher.match(q)
    print(format_reply([ms]))

    # 2. Multiple queries in one comment
    section("2. Multiple queries in one comment")
    comment = "Anyone using [CoC] with [WED] this league? Also curious about [MB]"
    queries = extract_bracket_queries(comment)
    print(f"Comment: {comment!r}")
    print(f"Parsed:  {[q.raw_text for q in queries]}")
    print()
    match_sets = [matcher.match(q) for q in queries]
    print(format_reply(match_sets))

    # 3. Ambiguous match
    section("3. Ambiguous match: [GC]")
    q = BracketQuery("GC", "gc")
    ms = matcher.match(q)
    print(format_reply([ms]))

    # 4. Alias lookup (WED -> EDwA -> same entry)
    section("4. Alias lookup: [EDwA] finds same entry as [WED]")
    for raw in ("WED", "EDwA"):
        q = BracketQuery(raw, raw.lower())
        ms = matcher.match(q)
        if ms.matches:
            print(f"  [{raw}] -> {ms.matches[0].entry.full_name}  ({ms.matches[0].match_type})")

    # 5. Fuzzy match
    section("5. Fuzzy match: [bladevortex] (no exact entry, expects no match in seed data)")
    q = BracketQuery("bladevortex", "bladevortex")
    ms = matcher.match(q)
    if ms.matches:
        top = ms.matches[0]
        print(f"  Matched: {top.entry.full_name}  type={top.match_type}  conf={top.confidence:.0%}")
    else:
        print("  No match (only extra_terms.txt loaded; BV not in seed data)")

    # 6. Markdown link filtering
    section("6. Markdown link filtering")
    text = "Check [this guide](https://example.com) but definitely use [CoC] for the build and [BV] maybe"
    queries = extract_bracket_queries(text)
    print(f"  Text:    {text!r}")
    print(f"  Parsed:  {[q.raw_text for q in queries]}  (markdown link skipped)")

    # 7. Post title acronym scanning
    section("7. Post title acronym scan")
    title = "Anyone running CoC or HRoC this league? Curious about WED usage"
    found = extract_title_acronyms(title, matcher.known_abbreviations)
    print(f"  Title:     {title!r}")
    print(f"  Recognized: {found}")
    print()
    match_sets = [matcher.match(BracketQuery(a, a.lower())) for a in found]
    print(format_title_reply(match_sets))

    # 8. No match = silence
    section("8. No match = bot stays silent")
    q = BracketQuery("zzznomatch", "zzznomatch")
    ms = matcher.match(q)
    result = format_reply([ms])
    print(f"  Reply: {result!r}  (None = bot stays silent)")

    # 9. Wiki page fallback (simulated — avoids live network call in demo)
    section("9. Wiki page fallback: [Mageblood] (simulated)")
    from reddit_wiki_linker.matcher import MatchSet
    from reddit_wiki_linker.models import MatchResult

    # Simulate what lookup_page_as_term returns for Mageblood
    simulated_entry = TermEntry(
        term_id="mageblood_mageblood",
        abbreviation="Mageblood",
        full_name="Mageblood",
        description=(
            "Mageblood is a unique Leather Belt. "
            "It causes all utility flasks to be permanent and not consume charges, "
            "as if they had infinite flask charges."
        ),
        wiki_url="https://www.poewiki.net/wiki/Mageblood",
        category="item",
        source="wiki_lookup",
    )
    simulated_ms = MatchSet(
        query=BracketQuery("Mageblood", "mageblood"),
        matches=[MatchResult(simulated_entry, 1.0, "wiki_page")],
        is_ambiguous=False,
    )
    print("  (In production, [Mageblood] falls through acronym matching,")
    print("   then hits the MediaWiki API for the page intro.)\n")
    print(format_reply([simulated_ms]))


if __name__ == "__main__":
    main()
