"""Configuration loading from .env and optional multi-server JSON."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

UNSET = object()


# ---------------------------------------------------------------------------
# Env-var helpers
# ---------------------------------------------------------------------------

def _env(name: str, default: str) -> str:
    return os.getenv(name, default)


def _env_optional(name: str) -> str | None:
    return os.getenv(name) or None


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("Invalid int for %s=%r, using default %d", name, raw, default)
        return default


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name)
    if not raw or not raw.strip():
        return default
    return [item.strip() for item in raw.split(",") if item.strip()]


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _required(name: str) -> str:
    val = os.getenv(name)
    if not val:
        raise ValueError(f"Required env var {name} is not set")
    return val


# ---------------------------------------------------------------------------
# Settings dataclasses
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    """Global settings loaded from environment variables."""

    # Reddit
    reddit_client_id: str
    reddit_client_secret: str
    reddit_refresh_token: str
    reddit_user_agent: str
    reddit_subreddit: str

    # Polling
    poll_interval_seconds: int
    max_terms_per_reply: int
    scan_post_titles: bool
    fuzzy_threshold: int

    # Wiki
    wiki_shorthand_url: str
    wiki_shorthand_ttl_minutes: int
    wiki_page_ttl_days: int
    wiki_request_interval_seconds: int

    # Discord (optional — for activity notifications and health/sync commands only)
    discord_token: str | None
    discord_notification_channel_id: int | None

    # Storage
    db_path: str
    extra_terms_path: str
    title_scan_exclude: list[str]

    # Multi-server
    multi_server_config_path: str | None
    server_overrides: dict[str, SettingsOverrides] = field(default_factory=dict)

    # Runtime
    demo_mode: bool = False
    debug_logs: bool = False


@dataclass(frozen=True)
class SettingsOverrides:
    """Per-subreddit overrides. UNSET fields fall through to base Settings."""

    reddit_client_id: str | object = UNSET
    reddit_client_secret: str | object = UNSET
    reddit_refresh_token: str | object = UNSET
    reddit_user_agent: str | object = UNSET
    reddit_subreddit: str | object = UNSET
    poll_interval_seconds: int | object = UNSET
    max_terms_per_reply: int | object = UNSET
    scan_post_titles: bool | object = UNSET
    fuzzy_threshold: int | object = UNSET
    wiki_shorthand_url: str | None | object = UNSET
    wiki_shorthand_ttl_minutes: int | object = UNSET
    wiki_page_ttl_days: int | object = UNSET
    wiki_request_interval_seconds: int | object = UNSET
    discord_notification_channel_id: int | None | object = UNSET
    db_path: str | object = UNSET
    extra_terms_path: str | object = UNSET
    title_scan_exclude: list[str] | object = UNSET


@dataclass(frozen=True)
class ResolvedSettings:
    """Fully resolved settings for a single setup (base + overrides merged)."""

    setup_id: str
    reddit_client_id: str
    reddit_client_secret: str
    reddit_refresh_token: str
    reddit_user_agent: str
    reddit_subreddit: str
    poll_interval_seconds: int
    max_terms_per_reply: int
    scan_post_titles: bool
    fuzzy_threshold: int
    wiki_shorthand_url: str
    wiki_shorthand_ttl_minutes: int
    wiki_page_ttl_days: int
    wiki_request_interval_seconds: int
    discord_notification_channel_id: int | None
    db_path: str
    extra_terms_path: str
    title_scan_exclude: list[str]
    demo_mode: bool
    debug_logs: bool


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def load_settings() -> Settings:
    """Load settings from environment variables and optional JSON config."""
    reddit_client_id = _required("REDDIT_CLIENT_ID")
    reddit_client_secret = _required("REDDIT_CLIENT_SECRET")
    reddit_refresh_token = _required("REDDIT_REFRESH_TOKEN")

    config_path = _env_optional("MULTI_SERVER_CONFIG_PATH")
    overrides = _load_multi_server_config(config_path) if config_path else {}

    discord_token = _env_optional("DISCORD_TOKEN")
    notification_ch = _env_optional("DISCORD_NOTIFICATION_CHANNEL_ID")

    return Settings(
        reddit_client_id=reddit_client_id,
        reddit_client_secret=reddit_client_secret,
        reddit_refresh_token=reddit_refresh_token,
        reddit_user_agent=_env("REDDIT_USER_AGENT", "reddit-wiki-linker/0.1"),
        reddit_subreddit=_env("REDDIT_SUBREDDIT", "pathofexile"),
        poll_interval_seconds=max(_env_int("POLL_INTERVAL_SECONDS", 30), 10),
        max_terms_per_reply=max(_env_int("MAX_TERMS_PER_REPLY", 10), 1),
        scan_post_titles=_env_bool("SCAN_POST_TITLES", True),
        fuzzy_threshold=max(_env_int("FUZZY_THRESHOLD", 80), 50),
        wiki_shorthand_url=_env(
            "WIKI_SHORTHAND_URL",
            "https://www.poewiki.net/wiki/Guide:Community_shorthand",
        ),
        wiki_shorthand_ttl_minutes=max(_env_int("WIKI_SHORTHAND_TTL_MINUTES", 60), 5),
        wiki_page_ttl_days=max(_env_int("WIKI_PAGE_TTL_DAYS", 90), 1),
        wiki_request_interval_seconds=max(_env_int("WIKI_REQUEST_INTERVAL_SECONDS", 5), 1),
        discord_token=discord_token,
        discord_notification_channel_id=int(notification_ch) if notification_ch else None,
        db_path=_env("DB_PATH", "data/reddit_wiki_linker.sqlite3"),
        extra_terms_path=_env("EXTRA_TERMS_PATH", "data/extra_terms.txt"),
        title_scan_exclude=_env_list("TITLE_SCAN_EXCLUDE", []),
        multi_server_config_path=config_path,
        server_overrides=overrides,
        demo_mode=_env_bool("DEMO_MODE", False),
        debug_logs=_env_bool("DEBUG_LOGS", False),
    )


# ---------------------------------------------------------------------------
# Multi-server JSON config
# ---------------------------------------------------------------------------

def _load_multi_server_config(path: str) -> dict[str, SettingsOverrides]:
    """Load per-setup overrides from a JSON file."""
    config_file = Path(path)
    if not config_file.exists():
        logger.info("Multi-server config %s not found, skipping", path)
        return {}

    with open(config_file) as f:
        raw = json.load(f)

    if not isinstance(raw, dict):
        raise ValueError(f"Multi-server config must be a JSON object, got {type(raw).__name__}")

    result: dict[str, SettingsOverrides] = {}
    for setup_id, overrides_dict in raw.items():
        result[setup_id] = _parse_overrides(setup_id, overrides_dict)
    return result


def _parse_overrides(setup_id: str, d: dict) -> SettingsOverrides:
    """Parse a single setup's override dict into SettingsOverrides."""
    return SettingsOverrides(
        reddit_client_id=_as_optional_str(d, "reddit_client_id"),
        reddit_client_secret=_as_optional_str(d, "reddit_client_secret"),
        reddit_refresh_token=_as_optional_str(d, "reddit_refresh_token"),
        reddit_user_agent=_as_optional_str(d, "reddit_user_agent"),
        reddit_subreddit=_as_optional_str(d, "reddit_subreddit"),
        poll_interval_seconds=_as_optional_int(d, "poll_interval_seconds"),
        max_terms_per_reply=_as_optional_int(d, "max_terms_per_reply"),
        scan_post_titles=_as_optional_bool(d, "scan_post_titles"),
        fuzzy_threshold=_as_optional_int(d, "fuzzy_threshold"),
        wiki_shorthand_url=_as_optional_str(d, "wiki_shorthand_url"),
        wiki_shorthand_ttl_minutes=_as_optional_int(d, "wiki_shorthand_ttl_minutes"),
        wiki_page_ttl_days=_as_optional_int(d, "wiki_page_ttl_days"),
        wiki_request_interval_seconds=_as_optional_int(d, "wiki_request_interval_seconds"),
        discord_notification_channel_id=_as_optional_int(d, "discord_notification_channel_id"),
        db_path=_as_optional_str(d, "db_path"),
        extra_terms_path=_as_optional_str(d, "extra_terms_path"),
        title_scan_exclude=d.get("title_scan_exclude", UNSET),
    )


def _as_optional_str(d: dict, key: str) -> str | object:
    return d[key] if key in d else UNSET


def _as_optional_int(d: dict, key: str) -> int | object:
    if key not in d:
        return UNSET
    val = d[key]
    return int(val) if val is not None else UNSET


def _as_optional_bool(d: dict, key: str) -> bool | object:
    if key not in d:
        return UNSET
    return bool(d[key])


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------

def _resolve_value(override, fallback):
    """Return override if set, otherwise fallback."""
    return fallback if override is UNSET else override


def resolve_settings(
    setup_id: str,
    base: Settings,
    overrides: SettingsOverrides | None = None,
) -> ResolvedSettings:
    """Merge base Settings with per-setup overrides into ResolvedSettings."""
    if overrides is None:
        overrides = SettingsOverrides()

    return ResolvedSettings(
        setup_id=setup_id,
        reddit_client_id=_resolve_value(overrides.reddit_client_id, base.reddit_client_id),
        reddit_client_secret=_resolve_value(overrides.reddit_client_secret, base.reddit_client_secret),
        reddit_refresh_token=_resolve_value(overrides.reddit_refresh_token, base.reddit_refresh_token),
        reddit_user_agent=_resolve_value(overrides.reddit_user_agent, base.reddit_user_agent),
        reddit_subreddit=_resolve_value(overrides.reddit_subreddit, base.reddit_subreddit),
        poll_interval_seconds=_resolve_value(overrides.poll_interval_seconds, base.poll_interval_seconds),
        max_terms_per_reply=_resolve_value(overrides.max_terms_per_reply, base.max_terms_per_reply),
        scan_post_titles=_resolve_value(overrides.scan_post_titles, base.scan_post_titles),
        fuzzy_threshold=_resolve_value(overrides.fuzzy_threshold, base.fuzzy_threshold),
        wiki_shorthand_url=_resolve_value(overrides.wiki_shorthand_url, base.wiki_shorthand_url),
        wiki_shorthand_ttl_minutes=_resolve_value(overrides.wiki_shorthand_ttl_minutes, base.wiki_shorthand_ttl_minutes),
        wiki_page_ttl_days=_resolve_value(overrides.wiki_page_ttl_days, base.wiki_page_ttl_days),
        wiki_request_interval_seconds=_resolve_value(overrides.wiki_request_interval_seconds, base.wiki_request_interval_seconds),
        discord_notification_channel_id=_resolve_value(overrides.discord_notification_channel_id, base.discord_notification_channel_id),
        db_path=_resolve_value(overrides.db_path, base.db_path),
        extra_terms_path=_resolve_value(overrides.extra_terms_path, base.extra_terms_path),
        title_scan_exclude=_resolve_value(overrides.title_scan_exclude, base.title_scan_exclude),
        demo_mode=base.demo_mode,
        debug_logs=base.debug_logs,
    )
