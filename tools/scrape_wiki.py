"""One-shot tool: scrape poewiki shorthand page and dump to JSON."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from reddit_wiki_linker.wiki_scraper import scrape_shorthand_page, _wiki_site, _page_name_from_url, _parse_shorthand_wikitext
from reddit_wiki_linker.store import BotStore
from urllib.parse import urlparse


async def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Scrape poewiki shorthand page to JSON")
    parser.add_argument(
        "--url",
        default="https://www.poewiki.net/wiki/Guide:Community_shorthand",
        help="Wiki URL to scrape",
    )
    parser.add_argument("--output", default="data/scraped_terms.json", help="Output JSON file")
    parser.add_argument("--no-cache", action="store_true", help="Bypass DB cache")
    parser.add_argument("--db", default="data/reddit_wiki_linker.sqlite3", help="DB path for cache")
    args = parser.parse_args()

    Path(args.output).parent.mkdir(parents=True, exist_ok=True)

    if args.no_cache:
        # Direct fetch via mwclient without DB cache
        import asyncio
        print(f"Fetching {args.url} via MediaWiki API (no cache)...")
        host = urlparse(args.url).netloc
        page_name = _page_name_from_url(args.url)

        def _fetch():
            site = _wiki_site(args.url)
            page = site.pages[page_name]
            return page.text() if page.exists else None

        wikitext = await asyncio.to_thread(_fetch)
        if not wikitext:
            print("Error: page not found or empty.")
            return
        terms = _parse_shorthand_wikitext(wikitext, host)
    else:
        store = BotStore(args.db)
        await store.connect()
        print(f"Fetching {args.url} via MediaWiki API (with cache)...")
        terms, changed = await scrape_shorthand_page(
            url=args.url,
            store=store,
            ttl_seconds=3600,
            request_interval=5,
        )
        await store.close()

    output = [
        {
            "term_id": t.term_id,
            "abbreviation": t.abbreviation,
            "full_name": t.full_name,
            "description": t.description,
            "wiki_url": t.wiki_url,
            "category": t.category,
            "aliases": list(t.aliases),
            "disambiguation_note": t.disambiguation_note,
            "source": t.source,
        }
        for t in terms
    ]

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"Wrote {len(terms)} terms to {args.output}")


if __name__ == "__main__":
    asyncio.run(main())
