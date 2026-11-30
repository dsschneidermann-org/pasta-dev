"""The web UI's front page: a totals strip, a panel per workspace, and how to create one's own. Pure: the
workspaces' figures and the current time in, an HTML string out, every leaf HTML-escaped.

Every class is st-*, its own visual language; nothing of the rows or board views is reused. The fourth
tile of each panel and of the totals holds three faces in one cell, and the page's script turns them.
"""

from __future__ import annotations

import html
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from .workspace_stats import WorkspaceStats, estimated_words

# The page's script puts the name typed into the box in place of <project name>.
PROMPT = "\n".join([
    'Set up a new pasta workspace for my project, "<project name>".',
    "1. Call instructions, then createWorkspace with that name, then tree on it.",
    ('2. If it is empty, create the four toc pages and a document page titled "Project Overview" under '
     "Documentation and fill it from the repository's README."),
    "3. Report to the user and ask if the workspace id and name should be stored in memory.",
])

_UNITS = ("B", "KB", "MB", "GB", "TB")


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def format_bytes(count: int) -> str:
    """Decimal units, one decimal under 10 of a unit and none from 10, never 1000 of a unit."""
    value = float(count)
    for unit in _UNITS:
        text = f"{value:.0f}" if unit == "B" or value >= 9.95 else f"{value:.1f}"
        if float(text) < 1000 or unit == _UNITS[-1]:
            return f"{text} {unit}"
        value /= 1000
    raise AssertionError("unreachable: the last unit always returns")


def _instant(value: str) -> datetime | None:
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def _plural(count: int, unit: str) -> str:
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"


def relative_time(instant: str, now: datetime) -> str:
    """How long before `now` the instant was, the way a person would say it; 'unknown' when unparsable."""
    at = _instant(instant)
    if at is None:
        return "unknown"
    minutes = (now - at).total_seconds() / 60
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{round(minutes)} min ago"
    if minutes < 24 * 60:
        return f"{round(minutes / 60)} h ago"
    days = minutes / (24 * 60)
    if days < 60:
        return f"{_plural(round(days), 'day')} ago"
    return f"{_plural(round(days / 30), 'month')} ago"


def utc_stamp(instant: str) -> str:
    """The instant to the minute in UTC, or nothing when unparsable."""
    at = _instant(instant)
    return "" if at is None else at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _words(lifetime_bytes: int) -> str | None:
    words = estimated_words(lifetime_bytes)
    return None if words is None else f"~{words:,}"


def _tile(value: str, label: str, sub: str, extra_class: str = "", tail: str = "") -> str:
    return (f'<span class="st-tile{extra_class}"><span class="st-v">{_escape(value)}</span>'
            f'<span class="st-k">{_escape(label)}</span><span class="st-s">{_escape(sub)}</span>{tail}</span>')


def _face(index: int, value: str, label: str, sub: str = "", title: str = "") -> str:
    attribute = f' title="{_escape(title)}"' if title else ""
    sub_html = f'<span class="st-s">{_escape(sub)}</span>' if sub else ""
    return (f'<span class="st-face st-face-{index}"{attribute}><span class="st-v">{_escape(value)}</span>'
            f'<span class="st-k">{_escape(label)}</span>{sub_html}</span>')


_DOTS = '<span class="st-dots" aria-hidden="true"><i></i><i></i></span>'


def _events_note(events: int) -> str:
    return "1 timeline event" if events == 1 else f"{events:,} timeline events"


def _archive_tile(stats: WorkspaceStats) -> str:
    archive = stats.figures.archive_bytes
    if archive == 0:
        return _tile(format_bytes(0), "Archive", "nothing archived", " st-archive")
    whole = stats.usage.workspace_bytes
    percent = 100 if whole == 0 else min(100, max(1, round(100 * archive / whole)))
    bar = f'<span class="st-bar"><i style="width:{percent}%"></i></span>'
    return _tile(format_bytes(archive), "Archive", f"{percent}% of the workspace", " st-archive", bar)


def _panel(stats: WorkspaceStats, now: datetime) -> str:
    figures = stats.figures
    words = _words(stats.lifetime_bytes)
    if words is None:
        headline = ('<span class="st-big st-soft">Just getting started</span>'
                    '<span class="st-sub">too little written yet to estimate</span>')
    else:
        headline = f'<span class="st-big">{words}</span><span class="st-sub">words over its lifetime</span>'
    last_activity = relative_time(figures.updated_at, now)
    faces = (_face(0, last_activity, "Last activity", utc_stamp(figures.updated_at), title=figures.updated_at)
             + _face(1, str(figures.in_progress), "In progress",
                     f"{figures.todo:,} to do · {figures.lifetime_ended:,} ended"))
    tiles = (_tile(format_bytes(stats.total_bytes), "Total size", "incl. timeline and activity")
             + _tile(f"{figures.lifetime_pages:,}", "Lifetime Pages", _events_note(stats.events))
             + _archive_tile(stats)
             + f'<span class="st-tile"><span class="st-rot" aria-hidden="true">{faces}</span>{_DOTS}</span>')
    spoken = (f"Last activity {last_activity}. In progress {figures.in_progress}, to do {figures.todo}, "
              f"ended {figures.lifetime_ended:,}.")
    name = _escape(figures.name)
    return (f'<a class="st-panel" href="/{_escape(figures.id)}">'
            f'<span class="st-panel-head"><span class="st-name" title="{name}">{name}</span>'
            f'<span class="st-open" aria-hidden="true">Open &rarr;</span></span>'
            f'<span class="st-id">{_escape(figures.id)}</span>'
            f'<span class="st-headline">{headline}</span>'
            f'<span class="st-tiles">{tiles}</span>'
            f'<span class="st-sr-only">{_escape(spoken)}</span></a>')


def _total(value: str, label: str) -> str:
    return f'<div class="st-total"><span class="st-n">{_escape(value)}</span><span class="st-l">{_escape(label)}</span></div>'


def _newest(instants: Iterable[str]) -> str | None:
    parsed = [(at, instant) for instant in instants if (at := _instant(instant)) is not None]
    return max(parsed)[1] if parsed else None


def _totals(workspaces: list[WorkspaceStats], now: datetime) -> str:
    count = len(workspaces)
    tiles = [_total(str(count), "Workspace" if count == 1 else "Workspaces"),
             _total(format_bytes(sum(stats.total_bytes for stats in workspaces)), "On disk"),
             _total(f"{sum(stats.figures.lifetime_pages for stats in workspaces):,}", "Pages (lifetime)")]
    words = _words(sum(stats.lifetime_bytes for stats in workspaces))
    if words is not None:
        tiles.append(_total(words, "Words (est.)"))
    archive = sum(stats.figures.archive_bytes for stats in workspaces)
    if archive:
        tiles.append(_total(format_bytes(archive), "Archived"))
    tiles.append(_total(f"{sum(stats.events for stats in workspaces):,}", "Timeline events"))
    newest = _newest(stats.figures.updated_at for stats in workspaces)
    faces = [(relative_time(newest, now) if newest else "unknown", "Last activity (any)"),
             (f"{sum(stats.figures.in_progress for stats in workspaces):,}", "In progress")]
    rotating = "".join((f'<span class="st-face st-face-{index}"><span class="st-n">{_escape(value)}</span>'
                        f'<span class="st-l">{_escape(label)}</span></span>')
                       for index, (value, label) in enumerate(faces))
    tiles.append(f'<div class="st-total"><span class="st-rot" aria-hidden="true">{rotating}</span>{_DOTS}</div>')
    return f'<div class="st-totals">{"".join(tiles)}</div>'


# The name box and the prompt keep what the reader typed through an agent write's in-place update.
_HOWTO = ('<section class="st-howto" aria-labelledby="st-howto-title">'
          '<h2 id="st-howto-title">Create your own workspace with an agent</h2>'
          '<p><label for="st-project">Your agent creates the workspace over MCP: paste this into it, with your '
          "project&#x27;s name:</label> "
          '<input type="text" id="st-project" class="st-project" placeholder="project name" autocomplete="off" '
          'data-morph-keep="value"></p>'
          '<textarea class="st-prompt" id="st-prompt" rows="6" readonly data-morph-keep="value">'
          f"{_escape(PROMPT)}</textarea>"
          '<button type="button" class="st-copy" data-copy="st-prompt">Copy prompt</button></section>')


def render_overview_html(workspaces: list[WorkspaceStats], now: datetime) -> str:
    """The front page's body: the totals strip and a panel per workspace, in the given order, then the
    create-your-own-workspace section. With no workspaces, only the section."""
    if not workspaces:
        return _HOWTO
    panels = "".join(_panel(stats, now) for stats in workspaces)
    return f'{_totals(workspaces, now)}<div class="st-grid">{panels}</div>{_HOWTO}'
