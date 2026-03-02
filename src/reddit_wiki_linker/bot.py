"""Main bot orchestrator: poll loops, Discord client, SetupRuntime per server."""

from __future__ import annotations

import asyncio
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from .config import ResolvedSettings, Settings, load_settings, resolve_settings
from .matcher import Matcher
from .models import TermEntry
from .parser import extract_bracket_queries, extract_title_acronyms
from .reddit_client import DemoRedditService, RedditService
from .response_formatter import format_reply, format_title_reply
from .store import BotStore
from .wiki_scraper import lookup_page_as_term, scrape_shorthand_page

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# SetupRuntime
# ------------------------------------------------------------------

@dataclass
class SetupRuntime:
    setup_id: str
    settings: ResolvedSettings
    reddit: RedditService | DemoRedditService
    store: BotStore
    matcher: Matcher
    poll_task: asyncio.Task | None = None
    title_poll_task: asyncio.Task | None = None
    wiki_sync_task: asyncio.Task | None = None
    poll_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def reload_terms(self) -> None:
        """Load terms from DB and (re)load the matcher."""
        terms = await self.store.load_terms(self.setup_id)
        self.matcher.reload(terms)
        logger.info(
            "[%s] Matcher loaded with %d terms", self.setup_id, self.matcher.term_count
        )


# ------------------------------------------------------------------
# Bot entry point (Discord-optional)
# ------------------------------------------------------------------

class WikiLinkerBot:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._runtimes: dict[str, SetupRuntime] = {}
        self._startup_done = False
        self._discord_client = None

    async def start(self) -> None:
        """Start all poll loops and optionally the Discord client."""
        await self._build_runtimes()

        for runtime in self._runtimes.values():
            await self._init_runtime(runtime)

        tasks = []
        for runtime in self._runtimes.values():
            runtime.poll_task = asyncio.create_task(
                self._comment_poll_loop(runtime), name=f"comments-{runtime.setup_id}"
            )
            if runtime.settings.scan_post_titles:
                runtime.title_poll_task = asyncio.create_task(
                    self._title_poll_loop(runtime), name=f"titles-{runtime.setup_id}"
                )
            runtime.wiki_sync_task = asyncio.create_task(
                self._wiki_sync_loop(runtime), name=f"wiki-{runtime.setup_id}"
            )
            tasks.extend([t for t in [
                runtime.poll_task, runtime.title_poll_task, runtime.wiki_sync_task
            ] if t is not None])

        if self.settings.discord_token:
            tasks.append(asyncio.create_task(self._run_discord(), name="discord"))

        logger.info("WikiLinkerBot started with %d setup(s)", len(self._runtimes))
        await asyncio.gather(*tasks)

    async def stop(self) -> None:
        for runtime in self._runtimes.values():
            for task in [runtime.poll_task, runtime.title_poll_task, runtime.wiki_sync_task]:
                if task and not task.done():
                    task.cancel()
        await asyncio.gather(
            *[t for r in self._runtimes.values()
              for t in [r.poll_task, r.title_poll_task, r.wiki_sync_task]
              if t is not None],
            return_exceptions=True,
        )
        for runtime in self._runtimes.values():
            await runtime.store.close()

    # ------------------------------------------------------------------
    # Runtime setup
    # ------------------------------------------------------------------

    async def _build_runtimes(self) -> None:
        """Create one SetupRuntime per configured server (or just one default)."""
        overrides_map = self.settings.server_overrides

        if overrides_map:
            for setup_id, overrides in overrides_map.items():
                resolved = resolve_settings(setup_id, self.settings, overrides)
                await self._add_runtime(setup_id, resolved)
        else:
            resolved = resolve_settings("default", self.settings)
            await self._add_runtime("default", resolved)

    async def _add_runtime(self, setup_id: str, settings: ResolvedSettings) -> None:
        store = BotStore(settings.db_path)
        await store.connect()

        reddit: RedditService | DemoRedditService
        if settings.demo_mode:
            reddit = DemoRedditService()
            logger.info("[%s] Running in DEMO mode", setup_id)
        else:
            reddit = RedditService(settings)

        matcher = Matcher(fuzzy_threshold=settings.fuzzy_threshold)

        runtime = SetupRuntime(
            setup_id=setup_id,
            settings=settings,
            reddit=reddit,
            store=store,
            matcher=matcher,
        )
        self._runtimes[setup_id] = runtime

    async def _init_runtime(self, runtime: SetupRuntime) -> None:
        """Load terms and do initial wiki sync if DB is empty."""
        count = await runtime.store.count_terms(runtime.setup_id)
        if count == 0:
            logger.info("[%s] No terms in DB, running initial wiki sync", runtime.setup_id)
            await self._sync_wiki(runtime)
        else:
            await runtime.reload_terms()

    # ------------------------------------------------------------------
    # Comment poll loop
    # ------------------------------------------------------------------

    async def _comment_poll_loop(self, runtime: SetupRuntime) -> None:
        await asyncio.sleep(2)  # Brief startup delay
        while True:
            try:
                await self._poll_comments_once(runtime)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[%s] Error in comment poll loop", runtime.setup_id)
            await asyncio.sleep(runtime.settings.poll_interval_seconds)

    async def _poll_comments_once(self, runtime: SetupRuntime) -> None:
        async with runtime.poll_lock:
            settings = runtime.settings
            comments = await runtime.reddit.fetch_new_comments(
                settings.reddit_subreddit, limit=100
            )

            for comment in comments:
                if await runtime.store.is_processed(runtime.setup_id, comment.fullname):
                    continue

                # Check for bracket queries
                queries = extract_bracket_queries(comment.body)
                if not queries:
                    await runtime.store.mark_processed(runtime.setup_id, comment.fullname)
                    continue

                match_sets = [runtime.matcher.match(q) for q in queries]
                match_sets = await self._fill_wiki_lookups(match_sets, runtime)
                reply_body = format_reply(match_sets, settings.max_terms_per_reply)

                # Record usage regardless of whether we reply
                await _record_usage(runtime, match_sets)

                if reply_body:
                    logger.info(
                        "[%s] Replying to comment %s by u/%s",
                        runtime.setup_id, comment.fullname, comment.author,
                    )
                    reply_fullname = await runtime.reddit.reply_to_comment(
                        comment.fullname, reply_body
                    )
                    await runtime.store.mark_processed(
                        runtime.setup_id, comment.fullname, reply_fullname
                    )
                else:
                    await runtime.store.mark_processed(runtime.setup_id, comment.fullname)

    # ------------------------------------------------------------------
    # Post title poll loop
    # ------------------------------------------------------------------

    async def _title_poll_loop(self, runtime: SetupRuntime) -> None:
        await asyncio.sleep(5)  # Offset from comment poll
        while True:
            try:
                await self._poll_titles_once(runtime)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[%s] Error in title poll loop", runtime.setup_id)
            await asyncio.sleep(runtime.settings.poll_interval_seconds)

    async def _poll_titles_once(self, runtime: SetupRuntime) -> None:
        from .models import BracketQuery

        settings = runtime.settings
        posts = await runtime.reddit.fetch_new_posts(
            settings.reddit_subreddit, limit=50
        )

        known_abbrevs = runtime.matcher.known_abbreviations

        for post in posts:
            if await runtime.store.is_processed(runtime.setup_id, post.fullname):
                continue

            title_acronyms = extract_title_acronyms(
                post.title,
                known_abbrevs,
                exclude=frozenset(runtime.settings.title_scan_exclude),
            )

            # Bracket queries in the post body (skip empty / removed bodies)
            body_text = post.selftext
            body_queries: list = []
            if body_text and body_text not in ("[removed]", "[deleted]"):
                body_queries = extract_bracket_queries(body_text)

            if not title_acronyms and not body_queries:
                await runtime.store.mark_processed(runtime.setup_id, post.fullname)
                continue

            # Build combined match set, deduplicating by normalized query
            seen: set[str] = set()
            all_match_sets = []

            for acr in title_acronyms:
                norm = acr.lower()
                if norm not in seen:
                    seen.add(norm)
                    q = BracketQuery(raw_text=acr, normalized=norm)
                    all_match_sets.append(runtime.matcher.match(q))

            for q in body_queries:
                if q.normalized not in seen:
                    seen.add(q.normalized)
                    all_match_sets.append(runtime.matcher.match(q))

            all_match_sets = await self._fill_wiki_lookups(all_match_sets, runtime)

            # Title format if any title acronyms triggered, otherwise regular reply
            if title_acronyms:
                reply_body = format_title_reply(
                    all_match_sets,
                    settings.max_terms_per_reply,
                    shorthand_url=settings.wiki_shorthand_url,
                )
            else:
                reply_body = format_reply(all_match_sets, settings.max_terms_per_reply)

            if reply_body:
                logger.info(
                    "[%s] Auto-reply to post %s: title_acronyms=%s body_queries=%d",
                    runtime.setup_id, post.fullname, title_acronyms, len(body_queries),
                )
                reply_fullname = await runtime.reddit.reply_to_post(post.fullname, reply_body)
                await runtime.store.mark_processed(
                    runtime.setup_id, post.fullname, reply_fullname
                )
            else:
                await runtime.store.mark_processed(runtime.setup_id, post.fullname)

    # ------------------------------------------------------------------
    # Wiki page fallback lookup
    # ------------------------------------------------------------------

    async def _fill_wiki_lookups(
        self,
        match_sets: list,
        runtime: SetupRuntime,
    ) -> list:
        """
        For any bracket query that returned no match, try looking up the exact
        text as a wiki page (e.g. [Mageblood] -> poewiki.net/wiki/Mageblood).

        Returns an updated match_sets list with wiki_lookup MatchSets inserted
        for previously unmatched queries.
        """
        from .matcher import MatchSet
        from .models import BracketQuery, MatchResult

        settings = runtime.settings
        updated = []
        for ms in match_sets:
            if ms.matches:
                updated.append(ms)
                continue

            # No match — try wiki page lookup
            entry = await lookup_page_as_term(
                query=ms.query.raw_text,
                wiki_base_url=settings.wiki_shorthand_url,
                store=runtime.store,
                ttl_days=settings.wiki_page_ttl_days,
                request_interval=settings.wiki_request_interval_seconds,
            )
            if entry:
                logger.debug(
                    "[%s] Wiki page fallback: [%s] -> %s",
                    runtime.setup_id, ms.query.raw_text, entry.wiki_url,
                )
                result = MatchResult(entry=entry, confidence=1.0, match_type="wiki_page")
                updated.append(MatchSet(query=ms.query, matches=[result], is_ambiguous=False))
            else:
                updated.append(ms)  # still no match

        return updated

    # ------------------------------------------------------------------
    # Wiki sync loop
    # ------------------------------------------------------------------

    async def _wiki_sync_loop(self, runtime: SetupRuntime) -> None:
        await asyncio.sleep(60)  # Don't re-sync immediately after startup
        while True:
            try:
                await self._sync_wiki(runtime)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[%s] Error in wiki sync loop", runtime.setup_id)
            await asyncio.sleep(runtime.settings.wiki_shorthand_ttl_minutes * 60)

    async def _sync_wiki(self, runtime: SetupRuntime) -> None:
        settings = runtime.settings
        logger.info("[%s] Syncing wiki from %s", runtime.setup_id, settings.wiki_shorthand_url)

        terms, changed = await scrape_shorthand_page(
            url=settings.wiki_shorthand_url,
            store=runtime.store,
            ttl_seconds=settings.wiki_shorthand_ttl_minutes * 60,
            request_interval=settings.wiki_request_interval_seconds,
        )

        # Also load extra terms from the per-setup file
        extra_terms = _load_extra_terms(runtime.settings.extra_terms_path)
        all_terms = terms + extra_terms

        if all_terms:
            if changed or not terms:
                await runtime.store.upsert_terms_bulk(runtime.setup_id, all_terms)
                await runtime.reload_terms()
                logger.info(
                    "[%s] Wiki sync complete: %d terms (%d wiki, %d extra)",
                    runtime.setup_id, len(all_terms), len(terms), len(extra_terms),
                )
            else:
                # Still load extra terms even if wiki didn't change
                if extra_terms:
                    await runtime.store.upsert_terms_bulk(runtime.setup_id, extra_terms)
                    await runtime.reload_terms()
        else:
            logger.warning("[%s] Wiki sync returned no terms", runtime.setup_id)

    # ------------------------------------------------------------------
    # Discord
    # ------------------------------------------------------------------

    async def _run_discord(self) -> None:
        """Initialize and run the Discord client if token is set (notifications only)."""
        logger.info("Discord integration not yet implemented; token set but client not started")
        # Placeholder: wire up notification-only Discord client here when needed


# ------------------------------------------------------------------
# Usage recording
# ------------------------------------------------------------------

async def _record_usage(runtime: SetupRuntime, match_sets: list) -> None:
    """
    Record term usage and unmatched queries to the DB.

    - Matched terms: increment term_usage.use_count for each term_id that appeared in a reply.
    - Unmatched queries: increment unmatched_queries.use_count for bracket text with no match.
    """
    matched_term_ids: list[str] = []
    for ms in match_sets:
        if ms.matches:
            # Record the top match (or all in an ambiguous set)
            for result in ms.matches:
                tid = result.entry.term_id
                if tid not in matched_term_ids:
                    matched_term_ids.append(tid)
        else:
            await runtime.store.record_unmatched_query(
                runtime.setup_id, ms.query.normalized
            )

    if matched_term_ids:
        await runtime.store.record_term_usage(runtime.setup_id, matched_term_ids)


# ------------------------------------------------------------------
# Extra terms file loader
# ------------------------------------------------------------------

def _load_extra_terms(path: str) -> list[TermEntry]:
    """Load manually-curated terms from the given pipe-delimited text file."""
    extra_file = Path(path)
    if not extra_file.exists():
        return []

    from .wiki_scraper import _make_term_id, _guess_category
    terms: list[TermEntry] = []

    with open(extra_file, encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            # Skip comments and blank lines
            if not line or line.startswith("#"):
                continue

            # Format: ABBREV | Full Name | Description | wiki_url | aliases (comma-sep) | category
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 2:
                continue

            abbreviation = parts[0]
            full_name = parts[1]
            description = parts[2] if len(parts) > 2 else ""
            wiki_url = parts[3] if len(parts) > 3 else ""
            aliases_raw = parts[4] if len(parts) > 4 else ""
            category = parts[5] if len(parts) > 5 else _guess_category(full_name, description)

            aliases = tuple(a.strip() for a in aliases_raw.split(",") if a.strip())

            term_id = _make_term_id(abbreviation, full_name)
            terms.append(TermEntry(
                term_id=term_id,
                abbreviation=abbreviation,
                full_name=full_name,
                description=description,
                wiki_url=wiki_url,
                category=category,
                aliases=aliases,
                source="manual",
            ))

    logger.debug("Loaded %d extra terms from %s", len(terms), path)
    return terms


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------

def main() -> None:
    load_dotenv()

    try:
        settings = load_settings()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(1)

    logging.basicConfig(
        level=logging.DEBUG if settings.debug_logs else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    bot = WikiLinkerBot(settings)

    try:
        asyncio.run(bot.start())
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        asyncio.run(bot.stop())
