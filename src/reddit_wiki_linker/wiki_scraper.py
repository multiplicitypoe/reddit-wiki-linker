"""
Scrape poewiki.net/poe2wiki.net community shorthand page into TermEntry objects.

Uses the MediaWiki API via mwclient rather than HTML scraping.
- mwclient fetches raw wikitext (structured, not HTML)
- mwparserfromhell parses wikitext tables into rows
- Cargo API fetches structured game data for richer descriptions
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import mwclient
import mwparserfromhell

from .models import TermEntry

if TYPE_CHECKING:
    from .store import BotStore

logger = logging.getLogger(__name__)

USER_AGENT = "reddit-wiki-linker/0.1 (https://github.com/multiplicitypoe/reddit-wiki-linker; MediaWiki API)"

# Rate limiting: no more than 1 request per N seconds per wiki host
_last_request_time: dict[str, float] = {}
_rate_limit_lock = asyncio.Lock()


def _wiki_site(wiki_url: str) -> mwclient.Site:
    """Create an mwclient Site from a full wiki URL."""
    parsed = urlparse(wiki_url)
    host = parsed.netloc  # e.g. "www.poewiki.net"
    path = "/w/"  # MediaWiki API path for both sites
    return mwclient.Site(host, path=path, clients_useragent=USER_AGENT)


def _page_name_from_url(wiki_url: str) -> str:
    """Extract the wiki page name from a full URL."""
    # e.g. "https://www.poewiki.net/wiki/Guide:Community_shorthand" -> "Guide:Community_shorthand"
    parsed = urlparse(wiki_url)
    path = parsed.path  # "/wiki/Guide:Community_shorthand"
    return path.split("/wiki/", 1)[-1] if "/wiki/" in path else path.lstrip("/")


async def _rate_limited(host: str, interval_seconds: int) -> None:
    async with _rate_limit_lock:
        now = time.monotonic()
        last = _last_request_time.get(host, 0.0)
        wait = interval_seconds - (now - last)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request_time[host] = time.monotonic()


# ------------------------------------------------------------------
# High-level entry point
# ------------------------------------------------------------------

async def scrape_shorthand_page(
    url: str,
    store: "BotStore",
    ttl_seconds: int,
    request_interval: int,
) -> tuple[list[TermEntry], bool]:
    """
    Fetch and parse the community shorthand wiki page via the MediaWiki API.

    Returns (terms, changed) where changed=True if content differed from cache.
    """
    host = urlparse(url).netloc
    page_name = _page_name_from_url(url)

    # Try cache first
    cached = await store.get_cached_page(url)
    if cached:
        logger.debug("Using cached wikitext for %s", url)
        terms = _parse_shorthand_wikitext(cached["content"], host)
        return terms, False

    await _rate_limited(host, request_interval)

    def _fetch() -> str | None:
        try:
            site = _wiki_site(url)
            page = site.pages[page_name]
            if not page.exists:
                logger.error("Wiki page does not exist: %s", page_name)
                return None
            return page.text()
        except Exception as exc:
            logger.error("mwclient fetch failed for %s: %s", url, exc)
            return None

    wikitext = await asyncio.to_thread(_fetch)
    if wikitext is None:
        return [], False

    changed = await store.set_cached_page(
        url=url,
        content=wikitext,
        ttl_seconds=ttl_seconds,
    )

    terms = _parse_shorthand_wikitext(wikitext, host)
    logger.info("Scraped %d terms from %s (changed=%s)", len(terms), url, changed)
    return terms, changed


# ------------------------------------------------------------------
# Wikitext parsing
# ------------------------------------------------------------------

def _parse_shorthand_wikitext(wikitext: str, host: str) -> list[TermEntry]:
    """
    Parse the community shorthand page wikitext into TermEntry objects.

    The page uses a standard MediaWiki table with columns:
    Shorthand | Full name | Description | Notes
    """
    parsed = mwparserfromhell.parse(wikitext)
    terms: list[TermEntry] = []

    for table in parsed.filter_tags(matches="table"):
        rows = _extract_table_rows(str(table))
        if not rows or len(rows) < 2:
            continue

        # Detect column positions from header
        header = rows[0]
        col_abbrev = _find_col(header, ["shorthand", "abbreviation", "acronym", "short"])
        col_name = _find_col(header, ["full name", "full", "name", "term", "expansion"])
        col_desc = _find_col(header, ["description", "notes", "meaning", "explanation", "use"])

        if col_abbrev is None or col_name is None:
            continue

        for row in rows[1:]:
            if len(row) <= max(col_abbrev, col_name):
                continue

            abbreviation = _clean_cell(row[col_abbrev])
            full_name_raw = row[col_name]
            full_name = _clean_cell(full_name_raw)
            description = _clean_cell(row[col_desc]) if col_desc is not None and col_desc < len(row) else ""

            if not abbreviation or not full_name:
                continue

            # Extract wiki link from the full name cell
            wiki_url = _extract_wiki_link(full_name_raw, host)

            term_id = _make_term_id(abbreviation, full_name)
            terms.append(TermEntry(
                term_id=term_id,
                abbreviation=abbreviation,
                full_name=full_name,
                description=description,
                wiki_url=wiki_url,
                category=_guess_category(full_name, description),
                aliases=(),
                disambiguation_note="",
                source="poewiki",
            ))

    return terms


def _extract_table_rows(table_wikitext: str) -> list[list[str]]:
    """Extract rows from a wikitext table as list-of-cell-lists."""
    rows: list[list[str]] = []
    current_row: list[str] = []
    in_header = False

    for line in table_wikitext.splitlines():
        stripped = line.strip()

        if stripped.startswith("|-"):
            # Row separator — save current row and start new
            if current_row:
                rows.append(current_row)
            current_row = []
            in_header = False

        elif stripped.startswith("!"):
            # Header cells
            in_header = True
            cells = stripped[1:].split("!!")
            current_row.extend(c.strip() for c in cells)

        elif stripped.startswith("|") and not stripped.startswith("|+") and not stripped.startswith("|}"):
            # Data cells
            cells = stripped[1:].split("||")
            current_row.extend(c.strip() for c in cells)

    if current_row:
        rows.append(current_row)

    return rows


def _clean_cell(cell: str) -> str:
    """Strip wikitext markup from a cell value."""
    # Remove wikitext link syntax [[target|label]] -> label (or target if no label)
    cell = re.sub(r'\[\[([^\]|]+)\|([^\]]+)\]\]', r'\2', cell)
    cell = re.sub(r'\[\[([^\]]+)\]\]', r'\1', cell)
    # Remove template markup {{...}}
    cell = re.sub(r'\{\{[^}]+\}\}', '', cell)
    # Remove HTML tags
    cell = re.sub(r'<[^>]+>', '', cell)
    # Remove bold/italic
    cell = re.sub(r"'{2,3}", '', cell)
    # Collapse whitespace
    cell = ' '.join(cell.split())
    return cell.strip()


def _extract_wiki_link(cell: str, host: str) -> str:
    """Extract the first [[link]] from a cell and convert to full URL."""
    match = re.search(r'\[\[([^\]|#]+)', cell)
    if not match:
        return ""
    page = match.group(1).strip().replace(" ", "_")
    return f"https://{host}/wiki/{page}"


def _find_col(headers: list[str], candidates: list[str]) -> int | None:
    for i, h in enumerate(headers):
        h_lower = _clean_cell(h).lower()
        for c in candidates:
            if c in h_lower:
                return i
    return None


def _make_term_id(abbreviation: str, full_name: str) -> str:
    combined = f"{abbreviation.lower()}_{full_name.lower()}"
    combined = re.sub(r'[^a-z0-9_]', '_', combined)
    combined = re.sub(r'_+', '_', combined).strip('_')
    return combined[:80]


def _guess_category(full_name: str, description: str) -> str:
    lower = (full_name + " " + description).lower()
    if any(w in lower for w in ["support gem", "active skill gem", " gem", "support"]):
        return "skill"
    if any(w in lower for w in ["unique", "flask", "orb", "shard", "splinter"]):
        return "item"
    if any(w in lower for w in ["currency", "divine", "chaos", "exalted"]):
        return "currency"
    return "mechanic"


# ------------------------------------------------------------------
# Cargo API — structured game data enrichment
# ------------------------------------------------------------------

async def fetch_cargo_description(
    host: str,
    page_name: str,
    request_interval: int,
) -> str | None:
    """
    Fetch a short description for a skill/item from the Cargo API.

    Uses the 'gems' or 'items' Cargo table depending on what's available.
    Returns None if not found or on error.
    """
    await _rate_limited(host, request_interval)

    def _fetch() -> str | None:
        try:
            site = mwclient.Site(host, path="/w/", clients_useragent=USER_AGENT)
            # Try gems table first (for skill gems)
            result = site.api(
                "cargoquery",
                tables="gems",
                fields="description",
                where=f'gems._pageName="{page_name}"',
                format="json",
            )
            rows = result.get("cargoquery", [])
            if rows:
                return rows[0].get("title", {}).get("description", "")

            # Fall back to items table
            result = site.api(
                "cargoquery",
                tables="items",
                fields="description",
                where=f'items._pageName="{page_name}"',
                format="json",
            )
            rows = result.get("cargoquery", [])
            if rows:
                return rows[0].get("title", {}).get("description", "")

            return None
        except Exception as exc:
            logger.debug("Cargo query failed for %s/%s: %s", host, page_name, exc)
            return None

    return await asyncio.to_thread(_fetch)


# ------------------------------------------------------------------
# On-demand page lookup: [Mageblood], [Determination], any wiki page
# ------------------------------------------------------------------

_HTML_TAG_RE = re.compile(r'<[^>]+>')
_WIKI_TEMPLATE_RE = re.compile(r'\{\{[^}]+\}\}')


def _strip_html(text: str) -> str:
    """Strip HTML tags and collapse whitespace."""
    text = _HTML_TAG_RE.sub('', text)
    return ' '.join(text.split()).strip()


async def lookup_page_as_term(
    query: str,
    wiki_base_url: str,
    store: "BotStore",
    ttl_days: int,
    request_interval: int,
) -> TermEntry | None:
    """
    Look up any wiki page by name and return a TermEntry with its intro description.

    Used as a fallback when bracket query doesn't match any known acronym.
    E.g. [Mageblood] -> fetches https://www.poewiki.net/wiki/Mageblood intro text.

    Caches results with ttl_days TTL. Returns None if page doesn't exist.
    """
    host = urlparse(wiki_base_url).netloc
    # Capitalize first letter (wiki page names are case-sensitive after the first char)
    page_name = query[0].upper() + query[1:] if query else query
    cache_url = f"https://{host}/wiki/{page_name.replace(' ', '_')}__extract"

    # Check cache first
    cached = await store.get_cached_page(cache_url)
    if cached:
        if cached["content"] == "__NOT_FOUND__":
            return None
        return _extract_to_term(cached["content"], page_name, host)

    await _rate_limited(host, request_interval)

    def _fetch() -> str | None:
        """Returns HTML extract string, or None if page missing."""
        try:
            site = mwclient.Site(host, path="/w/", clients_useragent=USER_AGENT)
            result = site.api(
                "query",
                prop="extracts",
                exintro=True,
                exsentences=3,
                explaintext=True,
                titles=page_name,
                format="json",
            )
            pages = result.get("query", {}).get("pages", {})
            page = next(iter(pages.values()))
            if page.get("missing") is not None or "-1" in pages:
                return None
            return page.get("extract", "") or None
        except Exception as exc:
            logger.debug("Page extract failed for %s/%s: %s", host, page_name, exc)
            return None

    extract = await asyncio.to_thread(_fetch)

    ttl_seconds = ttl_days * 86400
    if extract is None:
        # Cache negative result to avoid hammering wiki for non-existent pages
        await store.set_cached_page(cache_url, "__NOT_FOUND__", ttl_seconds=3600)
        return None

    await store.set_cached_page(cache_url, extract, ttl_seconds=ttl_seconds)
    return _extract_to_term(extract, page_name, host)


def _extract_to_term(extract: str, page_name: str, host: str) -> TermEntry:
    """Convert a MediaWiki extract string into a TermEntry."""
    # Truncate to ~200 chars at a sentence boundary
    description = extract.strip()
    if len(description) > 200:
        # Try to cut at the last sentence end before 200 chars
        cutoff = description[:200].rfind('.')
        if cutoff > 100:
            description = description[:cutoff + 1]
        else:
            description = description[:197] + "..."

    wiki_url = f"https://{host}/wiki/{page_name.replace(' ', '_')}"
    return TermEntry(
        term_id=_make_term_id(page_name, page_name),
        abbreviation=page_name,
        full_name=page_name,
        description=description,
        wiki_url=wiki_url,
        category=_guess_category(page_name, description),
        aliases=(),
        disambiguation_note="",
        source="wiki_lookup",
    )


# ------------------------------------------------------------------
# Subreddit wiki parsing (via PRAW-fetched wikitext/markdown)
# ------------------------------------------------------------------

def parse_subreddit_wiki_markdown(markdown: str, source_url: str) -> list[TermEntry]:
    """
    Parse a subreddit wiki page in markdown format into TermEntry objects.

    Expects table rows like:
        | ABBREV | Full Name | Description |
    or bold lines like:
        **ABBREV** — Full Name — Description
    """
    terms: list[TermEntry] = []
    table_re = re.compile(r'^\s*\|([^|]+)\|([^|]+)\|([^|]*)\|?\s*$')

    for line in markdown.splitlines():
        if re.match(r'^\s*\|[-| :]+\|\s*$', line):
            continue  # separator row

        m = table_re.match(line)
        if m:
            abbrev = m.group(1).strip().strip('*').strip()
            full_name = m.group(2).strip()
            description = m.group(3).strip()
            if abbrev.lower() in ("shorthand", "abbreviation", "acronym", "term"):
                continue
            if abbrev and full_name:
                terms.append(TermEntry(
                    term_id=_make_term_id(abbrev, full_name),
                    abbreviation=abbrev,
                    full_name=full_name,
                    description=description,
                    wiki_url="",
                    category=_guess_category(full_name, description),
                    source="subreddit_wiki",
                ))
            continue

        bold_re = re.compile(r'\*\*([^*]+)\*\*\s*[—-]\s*([^—-]+?)(?:\s*[—-]\s*(.+))?$')
        m2 = bold_re.match(line)
        if m2:
            abbrev = m2.group(1).strip()
            full_name = m2.group(2).strip()
            description = (m2.group(3) or "").strip()
            if abbrev and full_name:
                terms.append(TermEntry(
                    term_id=_make_term_id(abbrev, full_name),
                    abbreviation=abbrev,
                    full_name=full_name,
                    description=description,
                    wiki_url="",
                    category=_guess_category(full_name, description),
                    source="subreddit_wiki",
                ))

    return terms
