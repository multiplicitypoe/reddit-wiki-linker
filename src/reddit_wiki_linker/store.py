"""SQLite persistence layer using aiosqlite."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path

import aiosqlite

from .models import TermEntry

logger = logging.getLogger(__name__)


class BotStore:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._ensure_schema()
        logger.info("Store connected: %s", self.db_path)

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("BotStore is not connected. Call connect() first.")
        return self._conn

    # ------------------------------------------------------------------
    # Schema
    # ------------------------------------------------------------------

    async def _ensure_schema(self) -> None:
        conn = self._require_conn()
        await conn.executescript("""
            CREATE TABLE IF NOT EXISTS term_mappings (
                term_id             TEXT NOT NULL,
                setup_id            TEXT NOT NULL,
                abbreviation        TEXT NOT NULL,
                full_name           TEXT NOT NULL,
                description         TEXT NOT NULL DEFAULT '',
                wiki_url            TEXT NOT NULL DEFAULT '',
                category            TEXT NOT NULL DEFAULT 'mechanic',
                aliases_json        TEXT NOT NULL DEFAULT '[]',
                disambiguation_note TEXT NOT NULL DEFAULT '',
                source              TEXT NOT NULL DEFAULT 'manual',
                created_at          REAL NOT NULL DEFAULT (unixepoch()),
                PRIMARY KEY (term_id, setup_id)
            );

            CREATE INDEX IF NOT EXISTS idx_term_abbrev
                ON term_mappings (setup_id, abbreviation COLLATE NOCASE);

            CREATE INDEX IF NOT EXISTS idx_term_full_name
                ON term_mappings (setup_id, full_name COLLATE NOCASE);

            CREATE TABLE IF NOT EXISTS processed_items (
                setup_id            TEXT NOT NULL,
                reddit_fullname     TEXT NOT NULL,
                bot_reply_fullname  TEXT,
                processed_at        REAL NOT NULL DEFAULT (unixepoch()),
                PRIMARY KEY (setup_id, reddit_fullname)
            );

            CREATE TABLE IF NOT EXISTS wiki_page_cache (
                url                 TEXT PRIMARY KEY,
                content             TEXT NOT NULL,
                content_hash        TEXT NOT NULL,
                fetched_at          REAL NOT NULL,
                ttl_seconds         INTEGER NOT NULL,
                etag                TEXT,
                last_modified       TEXT
            );

            CREATE TABLE IF NOT EXISTS wiki_scrape_state (
                setup_id            TEXT PRIMARY KEY,
                source_url          TEXT NOT NULL,
                last_scraped_at     REAL NOT NULL,
                content_hash        TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS term_usage (
                setup_id            TEXT NOT NULL,
                term_id             TEXT NOT NULL,
                use_count           INTEGER NOT NULL DEFAULT 0,
                last_seen_at        REAL NOT NULL DEFAULT (unixepoch()),
                PRIMARY KEY (setup_id, term_id)
            );

            CREATE TABLE IF NOT EXISTS unmatched_queries (
                setup_id            TEXT NOT NULL,
                query_normalized    TEXT NOT NULL,
                use_count           INTEGER NOT NULL DEFAULT 0,
                last_seen_at        REAL NOT NULL DEFAULT (unixepoch()),
                PRIMARY KEY (setup_id, query_normalized)
            );
        """)
        await conn.commit()

    # ------------------------------------------------------------------
    # Term mappings
    # ------------------------------------------------------------------

    async def load_terms(self, setup_id: str) -> list[TermEntry]:
        """Load all terms for a setup."""
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM term_mappings WHERE setup_id = ? ORDER BY abbreviation",
            (setup_id,),
        )
        rows = await cursor.fetchall()
        return [_row_to_term(row) for row in rows]

    async def upsert_term(self, setup_id: str, entry: TermEntry) -> None:
        """Insert or update a term mapping."""
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT INTO term_mappings
                (term_id, setup_id, abbreviation, full_name, description, wiki_url,
                 category, aliases_json, disambiguation_note, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(term_id, setup_id) DO UPDATE SET
                abbreviation        = excluded.abbreviation,
                full_name           = excluded.full_name,
                description         = excluded.description,
                wiki_url            = excluded.wiki_url,
                category            = excluded.category,
                aliases_json        = excluded.aliases_json,
                disambiguation_note = excluded.disambiguation_note,
                source              = excluded.source
            """,
            (
                entry.term_id,
                setup_id,
                entry.abbreviation,
                entry.full_name,
                entry.description,
                entry.wiki_url,
                entry.category,
                json.dumps(list(entry.aliases)),
                entry.disambiguation_note,
                entry.source,
            ),
        )
        await conn.commit()

    async def upsert_terms_bulk(self, setup_id: str, entries: list[TermEntry]) -> None:
        """Bulk upsert term mappings."""
        conn = self._require_conn()
        await conn.executemany(
            """
            INSERT INTO term_mappings
                (term_id, setup_id, abbreviation, full_name, description, wiki_url,
                 category, aliases_json, disambiguation_note, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(term_id, setup_id) DO UPDATE SET
                abbreviation        = excluded.abbreviation,
                full_name           = excluded.full_name,
                description         = excluded.description,
                wiki_url            = excluded.wiki_url,
                category            = excluded.category,
                aliases_json        = excluded.aliases_json,
                disambiguation_note = excluded.disambiguation_note,
                source              = excluded.source
            """,
            [
                (
                    e.term_id,
                    setup_id,
                    e.abbreviation,
                    e.full_name,
                    e.description,
                    e.wiki_url,
                    e.category,
                    json.dumps(list(e.aliases)),
                    e.disambiguation_note,
                    e.source,
                )
                for e in entries
            ],
        )
        await conn.commit()
        logger.info("Upserted %d terms for setup %s", len(entries), setup_id)

    async def delete_term(self, setup_id: str, term_id: str) -> None:
        conn = self._require_conn()
        await conn.execute(
            "DELETE FROM term_mappings WHERE setup_id = ? AND term_id = ?",
            (setup_id, term_id),
        )
        await conn.commit()

    async def count_terms(self, setup_id: str) -> int:
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT COUNT(*) FROM term_mappings WHERE setup_id = ?", (setup_id,)
        )
        row = await cursor.fetchone()
        return row[0] if row else 0

    # ------------------------------------------------------------------
    # Processed items (deduplication)
    # ------------------------------------------------------------------

    async def is_processed(self, setup_id: str, reddit_fullname: str) -> bool:
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT 1 FROM processed_items WHERE setup_id = ? AND reddit_fullname = ?",
            (setup_id, reddit_fullname),
        )
        return await cursor.fetchone() is not None

    async def mark_processed(
        self,
        setup_id: str,
        reddit_fullname: str,
        bot_reply_fullname: str | None = None,
    ) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT OR IGNORE INTO processed_items
                (setup_id, reddit_fullname, bot_reply_fullname)
            VALUES (?, ?, ?)
            """,
            (setup_id, reddit_fullname, bot_reply_fullname),
        )
        await conn.commit()

    async def prune_processed_items(self, max_age_days: int = 90) -> int:
        """Remove old processed items to keep the table small."""
        conn = self._require_conn()
        cutoff = time.time() - max_age_days * 86400
        cursor = await conn.execute(
            "DELETE FROM processed_items WHERE processed_at < ?", (cutoff,)
        )
        await conn.commit()
        return cursor.rowcount

    # ------------------------------------------------------------------
    # Wiki page cache
    # ------------------------------------------------------------------

    async def get_cached_page(self, url: str) -> dict | None:
        """Return cached page data if not expired, else None."""
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM wiki_page_cache WHERE url = ?", (url,)
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        if time.time() > row["fetched_at"] + row["ttl_seconds"]:
            return None  # expired
        return {
            "content": row["content"],
            "content_hash": row["content_hash"],
            "etag": row["etag"],
            "last_modified": row["last_modified"],
        }

    async def get_cached_page_headers(self, url: str) -> dict | None:
        """Return etag/last_modified for conditional requests, regardless of TTL."""
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT etag, last_modified FROM wiki_page_cache WHERE url = ?", (url,)
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return {"etag": row["etag"], "last_modified": row["last_modified"]}

    async def set_cached_page(
        self,
        url: str,
        content: str,
        ttl_seconds: int,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> bool:
        """Cache a page. Returns True if content changed."""
        new_hash = hashlib.sha256(content.encode()).hexdigest()

        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT content_hash FROM wiki_page_cache WHERE url = ?", (url,)
        )
        row = await cursor.fetchone()
        changed = row is None or row["content_hash"] != new_hash

        await conn.execute(
            """
            INSERT INTO wiki_page_cache (url, content, content_hash, fetched_at, ttl_seconds, etag, last_modified)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url) DO UPDATE SET
                content       = excluded.content,
                content_hash  = excluded.content_hash,
                fetched_at    = excluded.fetched_at,
                ttl_seconds   = excluded.ttl_seconds,
                etag          = excluded.etag,
                last_modified = excluded.last_modified
            """,
            (url, content, new_hash, time.time(), ttl_seconds, etag, last_modified),
        )
        await conn.commit()
        return changed

    async def update_cache_timestamp(self, url: str) -> None:
        """Touch the fetched_at for a URL without changing content (304 Not Modified)."""
        conn = self._require_conn()
        await conn.execute(
            "UPDATE wiki_page_cache SET fetched_at = ? WHERE url = ?",
            (time.time(), url),
        )
        await conn.commit()

    # ------------------------------------------------------------------
    # Wiki scrape state
    # ------------------------------------------------------------------

    async def get_scrape_state(self, setup_id: str) -> dict | None:
        conn = self._require_conn()
        cursor = await conn.execute(
            "SELECT * FROM wiki_scrape_state WHERE setup_id = ?", (setup_id,)
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return {
            "source_url": row["source_url"],
            "last_scraped_at": row["last_scraped_at"],
            "content_hash": row["content_hash"],
        }

    async def set_scrape_state(
        self, setup_id: str, source_url: str, content_hash: str
    ) -> None:
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT INTO wiki_scrape_state (setup_id, source_url, last_scraped_at, content_hash)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(setup_id) DO UPDATE SET
                source_url      = excluded.source_url,
                last_scraped_at = excluded.last_scraped_at,
                content_hash    = excluded.content_hash
            """,
            (setup_id, source_url, time.time(), content_hash),
        )
        await conn.commit()

    # ------------------------------------------------------------------
    # Usage tracking
    # ------------------------------------------------------------------

    async def record_term_usage(self, setup_id: str, term_ids: list[str]) -> None:
        """Increment use_count for each matched term_id."""
        if not term_ids:
            return
        conn = self._require_conn()
        now = time.time()
        await conn.executemany(
            """
            INSERT INTO term_usage (setup_id, term_id, use_count, last_seen_at)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(setup_id, term_id) DO UPDATE SET
                use_count    = use_count + 1,
                last_seen_at = excluded.last_seen_at
            """,
            [(setup_id, tid, now) for tid in term_ids],
        )
        await conn.commit()

    async def record_unmatched_query(self, setup_id: str, query_normalized: str) -> None:
        """Increment use_count for a bracket query that produced no match."""
        conn = self._require_conn()
        await conn.execute(
            """
            INSERT INTO unmatched_queries (setup_id, query_normalized, use_count, last_seen_at)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(setup_id, query_normalized) DO UPDATE SET
                use_count    = use_count + 1,
                last_seen_at = excluded.last_seen_at
            """,
            (setup_id, query_normalized, time.time()),
        )
        await conn.commit()

    async def get_top_terms(
        self, setup_id: str, limit: int = 20
    ) -> list[dict]:
        """Return most-used terms (term_id, use_count, last_seen_at)."""
        conn = self._require_conn()
        cursor = await conn.execute(
            """
            SELECT tu.term_id, tu.use_count, tu.last_seen_at,
                   tm.abbreviation, tm.full_name
            FROM term_usage tu
            LEFT JOIN term_mappings tm
                ON tm.term_id = tu.term_id AND tm.setup_id = tu.setup_id
            WHERE tu.setup_id = ?
            ORDER BY tu.use_count DESC
            LIMIT ?
            """,
            (setup_id, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_top_unmatched(
        self, setup_id: str, limit: int = 20
    ) -> list[dict]:
        """Return most-queried bracket terms that never matched anything."""
        conn = self._require_conn()
        cursor = await conn.execute(
            """
            SELECT query_normalized, use_count, last_seen_at
            FROM unmatched_queries
            WHERE setup_id = ?
            ORDER BY use_count DESC
            LIMIT ?
            """,
            (setup_id, limit),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


# ------------------------------------------------------------------
# Row converters
# ------------------------------------------------------------------

def _row_to_term(row: aiosqlite.Row) -> TermEntry:
    aliases_raw = row["aliases_json"]
    try:
        aliases = tuple(json.loads(aliases_raw))
    except (json.JSONDecodeError, TypeError):
        aliases = ()
    return TermEntry(
        term_id=row["term_id"],
        abbreviation=row["abbreviation"],
        full_name=row["full_name"],
        description=row["description"],
        wiki_url=row["wiki_url"],
        category=row["category"],
        aliases=aliases,
        disambiguation_note=row["disambiguation_note"],
        source=row["source"],
    )
