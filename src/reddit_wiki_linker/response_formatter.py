"""Format bot reply markdown from match results."""

from __future__ import annotations

from .matcher import MatchSet
from .models import MatchResult, TermEntry

_BOT_FOOTER = "^(I am a bot. | [Learn more](https://github.com/multiplicitypoe/reddit-wiki-linker))"


def format_reply(match_sets: list[MatchSet], max_terms: int = 10) -> str | None:
    """
    Format a full reply for one or more bracket queries.

    Returns None if there are no matches to report (bot stays silent).
    """
    lines: list[str] = []
    terms_shown = 0

    for ms in match_sets:
        if not ms.matches:
            continue
        if terms_shown >= max_terms:
            break

        if ms.is_ambiguous:
            block = _format_ambiguous(ms)
        else:
            block = _format_single(ms.matches[0])

        if block:
            lines.append(block)
            terms_shown += 1

    if not lines:
        return None

    body = "\n".join(lines)
    if len(lines) > 1:
        # Multiple matches: use bullet list
        bullet_lines = []
        for ms in match_sets:
            if not ms.matches:
                continue
            if ms.is_ambiguous:
                bullet_lines.append(_format_ambiguous_inline(ms))
            else:
                bullet_lines.append(_format_single_inline(ms.matches[0]))
        body = "\n".join(f"- {line}" for line in bullet_lines if line)

    return f"{body}\n\n{_BOT_FOOTER}"


def format_title_reply(match_sets: list[MatchSet], max_terms: int = 10) -> str | None:
    """
    Format a reply for post title auto-scan.

    Returns None if nothing matched.
    """
    lines: list[str] = []

    for ms in match_sets[:max_terms]:
        if not ms.matches:
            continue
        if ms.is_ambiguous:
            lines.append(_format_ambiguous_inline(ms))
        else:
            lines.append(_format_single_inline(ms.matches[0]))

    if not lines:
        return None

    body = "**Acronyms used in this post:**\n" + "\n".join(
        f"- {line}" for line in lines
    )
    return f"{body}\n\n{_BOT_FOOTER}"


# ------------------------------------------------------------------
# Single-match formatting
# ------------------------------------------------------------------

def _format_single(result: MatchResult) -> str:
    entry = result.entry
    parts = [f"**{entry.abbreviation}** — [{entry.full_name}]({entry.wiki_url})"]
    if entry.description:
        parts.append(f"— {entry.description}")
    return " ".join(parts)


def _format_single_inline(result: MatchResult) -> str:
    """Compact one-liner for bullet lists."""
    entry = result.entry
    name_link = f"[{entry.full_name}]({entry.wiki_url})" if entry.wiki_url else entry.full_name
    parts = [f"**{entry.abbreviation}** — {name_link}"]
    if entry.description:
        # Truncate description for inline use
        desc = entry.description
        if len(desc) > 120:
            desc = desc[:117] + "..."
        parts.append(f"— {desc}")
    return " ".join(parts)


# ------------------------------------------------------------------
# Ambiguous-match formatting
# ------------------------------------------------------------------

def _format_ambiguous(ms: MatchSet) -> str:
    """Full-block format for an ambiguous match."""
    query_display = ms.query.raw_text
    top_conf = ms.matches[0].confidence
    top_matches = [r for r in ms.matches if r.confidence >= top_conf - 0.001]

    lines = [f"**{query_display}** could refer to:"]
    for i, result in enumerate(top_matches[:4], 1):
        entry = result.entry
        name_link = f"[{entry.full_name}]({entry.wiki_url})" if entry.wiki_url else entry.full_name
        line = f"{i}. {name_link}"
        if entry.description:
            line += f" — {entry.description}"
        if entry.disambiguation_note:
            line += f" *({entry.disambiguation_note})*"
        lines.append(line)

    # Hint for disambiguation
    if len(top_matches) >= 2:
        ex1 = top_matches[0].entry.full_name
        ex2 = top_matches[1].entry.full_name
        lines.append(f"\n*Use [{ex1}] or [{ex2}] to be specific.*")

    return "\n".join(lines)


def _format_ambiguous_inline(ms: MatchSet) -> str:
    """Compact one-liner for bullet lists."""
    query_display = ms.query.raw_text
    top_conf = ms.matches[0].confidence
    top_matches = [r for r in ms.matches if r.confidence >= top_conf - 0.001]
    names = " | ".join(r.entry.full_name for r in top_matches[:3])
    return f"**{query_display}** — {names} *(ambiguous)*"
