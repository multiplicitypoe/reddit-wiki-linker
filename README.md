# reddit-wiki-linker

A Reddit bot that replies to `[acronym]` bracket queries with wiki definitions. Designed for r/pathofexile and r/pathofexile2.

When a user writes `[CoC]` in a comment, the bot replies with a link and description from the poewiki.net community shorthand page. Ambiguous terms (like `[GC]`) show all options.

## How it works

- Comments are polled every 30s via PRAW
- Bracket queries `[term]` are extracted (markdown links like `[text](url)` are filtered out)
- Terms are matched against the wiki data: exact → prefix → fuzzy (rapidfuzz)
- Post titles are auto-scanned for recognized acronyms and replied to when 1+ found
- Wiki data is fetched via the **MediaWiki API** (mwclient), not HTML scraping, with a 1-hour TTL cache

## Data sources

**Primary (source of truth):** The [poewiki.net Community Shorthand](https://www.poewiki.net/wiki/Guide:Community_shorthand) page, updated by the community on the wiki.

**Supplemental:** `data/extra_terms.txt` — manually curated terms not yet on the wiki (e.g. legacy acronyms like WED/EDwA, community slang like pRAW, BAMA). This file is a temporary holding area; terms should eventually be added to the wiki itself.

### Acronym update workflow

1. Terms missing from the wiki but found in community discussion go into `data/extra_terms.txt`
2. A future tool (`tools/find_new_acronyms.py`) will scan r/pathofexile for unrecognized bracket queries and surface candidates
3. The wiki maintainer (with a community account) reviews and adds confirmed terms to the wiki page
4. On next bot sync (1-hour TTL), the new terms are live

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .

cp .env.example .env
# Fill in REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET, REDDIT_REFRESH_TOKEN

# Get a refresh token (one-time):
python -m tools.obtain_refresh_token
```

## Running

```bash
# Normal mode
python -m reddit_wiki_linker

# Demo mode (logs replies, doesn't post)
DEMO_MODE=true python -m reddit_wiki_linker

# Docker
docker compose up -d
```

## Multi-subreddit

Copy `multi_server_config.json.example` to `multi_server_config.json` and set `MULTI_SERVER_CONFIG_PATH=multi_server_config.json` in `.env`. Each key is a setup ID with per-subreddit overrides (different wiki URL, different DB file, etc).

## Testing

```bash
# Full test suite
python -m pytest tests/ -v

# Interactive matcher (type queries, see match results)
python -m tools.test_matcher --file

# Scrape wiki to JSON (dry run)
python -m tools.scrape_wiki --no-cache

# Demo end-to-end output
python -m tools.demo
```

## extra_terms.txt format

```
# Comments start with #
# Fields are pipe-separated:
ABBREV | Full Name | Description | wiki_url | aliases (comma-sep) | category
```

Category options: `skill`, `item`, `currency`, `mechanic`, `slang`
