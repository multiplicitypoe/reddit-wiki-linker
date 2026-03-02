"""PRAW wrapper: async-safe Reddit API access via asyncio.to_thread + Lock."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Protocol

import praw
import praw.models

from .config import ResolvedSettings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Data types returned by the client
# ------------------------------------------------------------------

@dataclass
class CommentData:
    fullname: str           # "t1_xxxxx"
    author: str
    body: str
    subreddit: str
    post_fullname: str      # "t3_xxxxx"
    post_title: str
    created_utc: float
    permalink: str
    is_mod_post: bool = False


@dataclass
class PostData:
    fullname: str           # "t3_xxxxx"
    author: str
    title: str
    selftext: str
    subreddit: str
    created_utc: float
    permalink: str
    url: str


# ------------------------------------------------------------------
# Protocol
# ------------------------------------------------------------------

class RedditApi(Protocol):
    async def fetch_new_comments(self, subreddit: str, limit: int) -> list[CommentData]: ...
    async def fetch_new_posts(self, subreddit: str, limit: int) -> list[PostData]: ...
    async def reply_to_comment(self, fullname: str, body: str) -> str | None: ...
    async def reply_to_post(self, fullname: str, body: str) -> str | None: ...
    async def fetch_wiki_page(self, subreddit: str, page: str) -> str | None: ...


# ------------------------------------------------------------------
# Real implementation
# ------------------------------------------------------------------

class RedditService:
    def __init__(self, settings: ResolvedSettings) -> None:
        self._reddit = praw.Reddit(
            client_id=settings.reddit_client_id,
            client_secret=settings.reddit_client_secret,
            refresh_token=settings.reddit_refresh_token,
            user_agent=settings.reddit_user_agent,
        )
        self._lock = asyncio.Lock()
        logger.info("RedditService initialized for u/%s", self._reddit.user.me())

    async def _run(self, fn, *args, **kwargs):
        """Run a blocking PRAW call in a thread, serialized by lock."""
        async with self._lock:
            return await asyncio.to_thread(fn, *args, **kwargs)

    # ------------------------------------------------------------------
    # Comment fetching
    # ------------------------------------------------------------------

    async def fetch_new_comments(self, subreddit: str, limit: int = 100) -> list[CommentData]:
        return await self._run(self._fetch_new_comments_sync, subreddit, limit)

    def _fetch_new_comments_sync(self, subreddit: str, limit: int) -> list[CommentData]:
        results = []
        sub = self._reddit.subreddit(subreddit)
        for comment in sub.comments(limit=limit):
            try:
                results.append(CommentData(
                    fullname=comment.fullname,
                    author=str(comment.author) if comment.author else "[deleted]",
                    body=comment.body,
                    subreddit=str(comment.subreddit),
                    post_fullname=comment.link_id,  # already "t3_xxx"
                    post_title=comment.link_title,
                    created_utc=comment.created_utc,
                    permalink=f"https://reddit.com{comment.permalink}",
                ))
            except Exception as exc:
                logger.debug("Skipping comment due to error: %s", exc)
        return results

    # ------------------------------------------------------------------
    # Post fetching
    # ------------------------------------------------------------------

    async def fetch_new_posts(self, subreddit: str, limit: int = 100) -> list[PostData]:
        return await self._run(self._fetch_new_posts_sync, subreddit, limit)

    def _fetch_new_posts_sync(self, subreddit: str, limit: int) -> list[PostData]:
        results = []
        sub = self._reddit.subreddit(subreddit)
        for post in sub.new(limit=limit):
            try:
                results.append(PostData(
                    fullname=post.fullname,
                    author=str(post.author) if post.author else "[deleted]",
                    title=post.title,
                    selftext=post.selftext or "",
                    subreddit=str(post.subreddit),
                    created_utc=post.created_utc,
                    permalink=f"https://reddit.com{post.permalink}",
                    url=post.url,
                ))
            except Exception as exc:
                logger.debug("Skipping post due to error: %s", exc)
        return results

    # ------------------------------------------------------------------
    # Replies
    # ------------------------------------------------------------------

    async def reply_to_comment(self, fullname: str, body: str) -> str | None:
        return await self._run(self._reply_sync, fullname, body)

    async def reply_to_post(self, fullname: str, body: str) -> str | None:
        return await self._run(self._reply_sync, fullname, body)

    def _reply_sync(self, fullname: str, body: str) -> str | None:
        prefix = fullname.split("_")[0]
        thing_id = fullname.split("_")[1]
        try:
            if prefix == "t1":
                thing = self._reddit.comment(thing_id)
            elif prefix == "t3":
                thing = self._reddit.submission(thing_id)
            else:
                logger.error("Unknown fullname prefix: %s", fullname)
                return None
            reply = thing.reply(body)
            return reply.fullname
        except Exception as exc:
            logger.error("Failed to reply to %s: %s", fullname, exc)
            return None

    # ------------------------------------------------------------------
    # Wiki
    # ------------------------------------------------------------------

    async def fetch_wiki_page(self, subreddit: str, page: str) -> str | None:
        return await self._run(self._fetch_wiki_sync, subreddit, page)

    def _fetch_wiki_sync(self, subreddit: str, page: str) -> str | None:
        try:
            wiki_page = self._reddit.subreddit(subreddit).wiki[page]
            return wiki_page.content_md
        except Exception as exc:
            logger.error("Failed to fetch wiki %s/%s: %s", subreddit, page, exc)
            return None

    # ------------------------------------------------------------------
    # Auth test
    # ------------------------------------------------------------------

    @staticmethod
    async def test_auth() -> None:
        """Quick auth test — prints the authenticated username."""
        from dotenv import load_dotenv
        from .config import load_settings, resolve_settings
        load_dotenv()
        settings = load_settings()
        resolved = resolve_settings("default", settings)
        service = RedditService(resolved)
        me = await service._run(lambda: service._reddit.user.me())
        print(f"Authenticated as: u/{me}")


# ------------------------------------------------------------------
# Demo stub
# ------------------------------------------------------------------

class DemoRedditService:
    """Fake Reddit client for demo/test mode. Logs instead of posting."""

    async def fetch_new_comments(self, subreddit: str, limit: int = 100) -> list[CommentData]:
        return []

    async def fetch_new_posts(self, subreddit: str, limit: int = 100) -> list[PostData]:
        return []

    async def reply_to_comment(self, fullname: str, body: str) -> str | None:
        logger.info("[DEMO] Would reply to %s:\n%s", fullname, body)
        return f"t1_demo_{fullname}"

    async def reply_to_post(self, fullname: str, body: str) -> str | None:
        logger.info("[DEMO] Would reply to post %s:\n%s", fullname, body)
        return f"t1_demo_{fullname}"

    async def fetch_wiki_page(self, subreddit: str, page: str) -> str | None:
        logger.info("[DEMO] Would fetch wiki %s/%s", subreddit, page)
        return None
