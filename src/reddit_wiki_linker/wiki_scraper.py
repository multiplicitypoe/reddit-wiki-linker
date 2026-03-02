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

# {{il|Item Name}} or {{il|Item Name|display text}}
_IL_RE = re.compile(r'\{\{il\|([^|}]+)(?:\|[^}]*)?\}\}', re.IGNORECASE)
# [[Target#section|Display]] or [[Target|Display]] or [[Target]]
_WIKILINK_RE = re.compile(r'\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]*))?\]\]')


def _parse_shorthand_wikitext(wikitext: str, host: str) -> list[TermEntry]:
    """
    Parse the community shorthand page wikitext into TermEntry objects.

    The page uses MediaWiki definition list syntax:
      ;ABBREV       (or ;abbrev1, abbrev2 for aliases)
      : definition  (one or more lines; multiple = ambiguous meanings)

    Definitions use {{il|Item Name}} for item links and [[Page]] for wiki links.
    """
    terms: list[TermEntry] = []
    current_abbrev: str | None = None
    current_aliases: list[str] = []

    for line in wikitext.splitlines():
        stripped = line.strip()

        if stripped.startswith(';'):
            raw = stripped[1:].strip()
            # Strip parenthetical examples before comma-splitting
            # e.g. ";T# (T1, T3, T15, etc.)" → "T#"
            raw_clean = re.sub(r'\s*\([^)]*\)', '', raw).strip()
            parts = [p.strip() for p in raw_clean.split(',')]
            current_abbrev = parts[0] if parts else None
            current_aliases = [a for a in parts[1:] if a]

        elif stripped.startswith(':') and current_abbrev:
            content = stripped[1:].strip()
            entry = _parse_definition_line(content, current_abbrev, current_aliases, host)
            if entry:
                terms.append(entry)

    return terms


def _parse_definition_line(
    content: str, abbreviation: str, aliases: list[str], host: str
) -> TermEntry | None:
    """Parse a single definition line (`: content`) into a TermEntry."""
    il_names = _IL_RE.findall(content)
    wikilink_matches = _WIKILINK_RE.findall(content)

    first_il_pos = content.lower().find('{{il|')
    first_wl_pos = content.find('[[')

    # A wikilink is the "subject" only when it appears at the very start of the line
    # (nothing meaningful before it). If text precedes the wikilink, it's embedded in
    # a description sentence (e.g. "Out of [[Mana]]", "Free For All [[item]] allocation").
    wikilink_is_subject = (
        wikilink_matches
        and first_wl_pos != -1
        and not content[:first_wl_pos].strip()
    )
    # Prefer wikilink over il template only when wikilink is the subject and comes first
    wikilink_leads = wikilink_is_subject and (
        first_il_pos == -1 or first_wl_pos < first_il_pos
    )

    if il_names and not wikilink_leads:
        if len(il_names) == 1:
            full_name = il_names[0].strip()
        else:
            # Check for descriptive text alongside multiple item links
            leftover = _IL_RE.sub('', content)
            leftover = _WIKILINK_RE.sub('', leftover)
            leftover = re.sub(r'<[^>]+>', '', leftover)
            leftover = re.sub(r'^[,\s./]+|[,\s./]+$', '', leftover).strip()
            if leftover:
                # Descriptive context — first item is primary name
                full_name = il_names[0].strip()
            else:
                # Pure compound abbreviation (e.g. BAMA = Blink Arrow + Mirror Arrow)
                full_name = ' / '.join(n.strip() for n in il_names)
        wiki_url = f"https://{host}/wiki/{il_names[0].strip().replace(' ', '_')}"
    elif wikilink_is_subject:
        target, display = wikilink_matches[0]
        full_name = (display or target).strip()
        wiki_url = f"https://{host}/wiki/{target.strip().replace(' ', '_')}"
    else:
        # Plain text — wikilinks are embedded in a sentence, not the primary subject.
        # Split on the first comma or em dash to get a short name vs description.
        full_text = _clean_wikitext(content)
        split_match = re.search(r'\s*[,\u2014]\s*', full_text)  # \u2014 = —
        if split_match:
            full_name = full_text[:split_match.start()].strip()
        else:
            full_name = full_text
        # Still use the first wikilink's URL as a destination even in plain-text mode
        if wikilink_matches:
            target = wikilink_matches[0][0]
            wiki_url = f"https://{host}/wiki/{target.strip().replace(' ', '_')}"
        else:
            wiki_url = ""

    if not full_name or not abbreviation:
        return None

    description = _build_description(content, full_name)

    return TermEntry(
        term_id=_make_term_id(abbreviation, full_name),
        abbreviation=abbreviation,
        full_name=full_name,
        description=description,
        wiki_url=wiki_url,
        category=_guess_category(full_name, description),
        aliases=tuple(aliases),
        disambiguation_note="",
        source="poewiki",
    )


def _build_description(content: str, full_name: str) -> str:
    """Strip wikitext markup and return only the descriptive text."""
    # Replace il templates with their name (space-separated so adjacent ones don't merge)
    text = _IL_RE.sub(lambda m: ' ' + m.group(1) + ' ', content)
    # Internal section links [[#sec|display]] → display; [[#sec]] → remove
    text = re.sub(r'\[\[#[^\]|]+\|([^\]]*)\]\]', r'\1', text)
    text = re.sub(r'\[\[#[^\]|]+\]\]', '', text)
    text = _WIKILINK_RE.sub(lambda m: (m.group(2) or m.group(1)).strip(), text)
    text = re.sub(r'\{\{[^}]+\}\}', '', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r"'{2,3}", '', text)
    text = ' '.join(text.split()).strip()
    if text.lower() == full_name.lower():
        return ""
    # Strip if text merely leads with the full name
    if text.lower().startswith(full_name.lower()):
        # Strip leading punctuation including em dash (—) after removing the name
        text = re.sub(r'^[,\s.;/\u2014—]+', '', text[len(full_name):]).strip()
    # Clear description if it's just restating the full_name words (e.g. compound "X / Y")
    full_words = set(re.sub(r'[^a-z0-9 ]', ' ', full_name.lower()).split())
    text_words = set(re.sub(r'[^a-z0-9 ]', ' ', text.lower()).split())
    if text_words and text_words <= full_words:
        return ""
    # Strip matching outer parentheses: "(Ascendancy trial)" → "Ascendancy trial"
    text = re.sub(r'^\((.+)\)$', r'\1', text)
    return text


def _clean_wikitext(text: str) -> str:
    """Strip all wikitext markup and return plain text."""
    text = _IL_RE.sub(lambda m: m.group(1), text)
    text = re.sub(r'\[\[#[^\]|]+\|([^\]]*)\]\]', r'\1', text)
    text = re.sub(r'\[\[#[^\]|]+\]\]', '', text)
    text = _WIKILINK_RE.sub(lambda m: (m.group(2) or m.group(1)).strip(), text)
    text = re.sub(r'\{\{[^}]+\}\}', '', text)
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r"'{2,3}", '', text)
    return ' '.join(text.split()).strip()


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
