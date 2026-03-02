"""Quick Reddit auth test: verifies credentials and fetches a few comments."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from dotenv import load_dotenv
load_dotenv()

from reddit_wiki_linker.config import load_settings, resolve_settings
from reddit_wiki_linker.reddit_client import RedditService


async def main() -> None:
    settings = load_settings()
    resolved = resolve_settings("default", settings)

    print(f"Connecting as user agent: {resolved.reddit_user_agent}")
    print(f"Target subreddit: r/{resolved.reddit_subreddit}")
    print()

    service = RedditService(resolved)

    print("Fetching 5 recent comments from r/pathofexile...")
    comments = await service.fetch_new_comments(resolved.reddit_subreddit, limit=5)

    if not comments:
        print("No comments returned (subreddit may be slow or creds wrong).")
        sys.exit(1)

    print(f"Got {len(comments)} comments:\n")
    for c in comments:
        body_preview = c.body[:80].replace('\n', ' ')
        print(f"  u/{c.author}: {body_preview!r}")

    print(f"\nAuth OK. Bot would reply as: {service._reddit.user.me()}")


if __name__ == "__main__":
    asyncio.run(main())
