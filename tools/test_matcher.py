"""Interactive CLI for testing the matcher against the live DB or extra_terms.txt."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Allow running as: python -m tools.test_matcher
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from reddit_wiki_linker.bot import _load_extra_terms
from reddit_wiki_linker.matcher import Matcher
from reddit_wiki_linker.models import BracketQuery
from reddit_wiki_linker.parser import extract_bracket_queries


def _color(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m"


def _confidence_bar(conf: float) -> str:
    filled = int(conf * 20)
    bar = "█" * filled + "░" * (20 - filled)
    if conf >= 0.9:
        color = "32"  # green
    elif conf >= 0.7:
        color = "33"  # yellow
    else:
        color = "31"  # red
    return _color(f"[{bar}] {conf:.0%}", color)


async def _load_matcher_from_db(db_path: str, setup_id: str) -> Matcher:
    from reddit_wiki_linker.store import BotStore
    store = BotStore(db_path)
    await store.connect()
    terms = await store.load_terms(setup_id)
    await store.close()
    matcher = Matcher()
    matcher.reload(terms)
    return matcher, len(terms)


def _load_matcher_from_file() -> tuple[Matcher, int]:
    terms = _load_extra_terms()
    matcher = Matcher()
    matcher.reload(terms)
    return matcher, len(terms)


def _print_match_set(ms) -> None:
    query_display = _color(f'[{ms.query.raw_text}]', "1")  # bold

    if not ms.matches:
        print(f"  {query_display} → {_color('no match', '31')}")
        return

    if ms.is_ambiguous:
        print(f"  {query_display} → {_color('AMBIGUOUS', '33')} ({len(ms.matches)} matches)")
    else:
        print(f"  {query_display} → {_color('matched', '32')}")

    for result in ms.matches[:5]:
        entry = result.entry
        print(f"    {_confidence_bar(result.confidence)}  [{result.match_type}]")
        print(f"    {_color(entry.abbreviation, '1')} = {entry.full_name}")
        if entry.description:
            print(f"    {_color(entry.description[:100], '2')}")
        if entry.wiki_url:
            print(f"    {_color(entry.wiki_url, '34')}")
        print()


async def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Test the wiki-linker matcher interactively")
    parser.add_argument("--db", default="data/reddit_wiki_linker.sqlite3", help="SQLite DB path")
    parser.add_argument("--setup", default="default", help="Setup ID to load terms from")
    parser.add_argument("--file", action="store_true", help="Use extra_terms.txt instead of DB")
    parser.add_argument("--threshold", type=int, default=80, help="Fuzzy threshold (default 80)")
    parser.add_argument("query", nargs="*", help="Query to test (non-interactive mode)")
    args = parser.parse_args()

    if args.file or not Path(args.db).exists():
        matcher, count = _load_matcher_from_file()
        print(_color(f"Loaded {count} terms from extra_terms.txt", "2"))
    else:
        matcher, count = await _load_matcher_from_db(args.db, args.setup)
        print(_color(f"Loaded {count} terms from {args.db} (setup={args.setup})", "2"))

    matcher._fuzzy_threshold = args.threshold

    if args.query:
        # Non-interactive: test each query argument
        for q in args.query:
            # Support [bracket] format or bare word
            if "[" in q:
                queries = extract_bracket_queries(q)
            else:
                queries = [BracketQuery(raw_text=q, normalized=q.lower())]
            for bq in queries:
                ms = matcher.match(bq)
                _print_match_set(ms)
        return

    # Interactive mode
    print(_color("Interactive matcher — type queries like [CoC] or [cast on crit]. Empty line to quit.", "1"))
    print()

    while True:
        try:
            line = input("query> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break

        if not line:
            break

        if "[" in line:
            queries = extract_bracket_queries(line)
            if not queries:
                print(_color("  No bracket queries found (markdown link filtered?)", "33"))
                continue
        else:
            queries = [BracketQuery(raw_text=line, normalized=line.lower())]

        for bq in queries:
            ms = matcher.match(bq)
            _print_match_set(ms)


if __name__ == "__main__":
    asyncio.run(main())
