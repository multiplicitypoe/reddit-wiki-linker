"""Load a scraped JSON mapping file into SQLite."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from reddit_wiki_linker.models import TermEntry
from reddit_wiki_linker.store import BotStore


async def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Import JSON term mapping into SQLite")
    parser.add_argument("--input", default="data/scraped_terms.json", help="Input JSON file")
    parser.add_argument("--db", default="data/reddit_wiki_linker.sqlite3", help="DB path")
    parser.add_argument("--setup", default="default", help="Setup ID to import terms under")
    args = parser.parse_args()

    input_file = Path(args.input)
    if not input_file.exists():
        print(f"Error: {args.input} not found. Run tools/scrape_wiki.py first.", file=sys.stderr)
        sys.exit(1)

    with open(input_file, encoding="utf-8") as f:
        raw = json.load(f)

    terms = [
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

    store = BotStore(args.db)
    await store.connect()
    await store.upsert_terms_bulk(args.setup, terms)
    count = await store.count_terms(args.setup)
    await store.close()

    print(f"Imported {len(terms)} terms. DB now has {count} terms for setup '{args.setup}'.")


if __name__ == "__main__":
    asyncio.run(main())
