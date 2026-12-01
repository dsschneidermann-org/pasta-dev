"""The recurring workspace cleanup job: stamp, back up, prune.

Hourly at five past, each workspace is swept, and every root set to delete whose countdown
has run out is deleted with every page beneath it, backup first. Setting a root to delete
starts its countdown; the sweep starts one itself only for a root set to delete that has none.

Classification is pure, so it unit-tests with no filesystem; the store owns the
transaction. This module never imports store - the dependency runs store -> cleanup.

The timer is one module-level task, started through an idempotent `start_scheduler`
from both `server.app_lifespan` and `hmr_server.reloader_lifespan` (only the latter
runs under the dev server). The dev server stops the sweep on the old module before a
reload swaps it out, and starts it on the new one.

The loop wakes every `MAX_SLEEP_SECONDS` and sweeps when the tick has just gone by,
rather than sleeping the whole hour to it.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Collection
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .archive_state import archive_state
from .model import Workspace

CLEANUP_MINUTE = 5           # the sweep fires at :05 past every hour
GRACE_DAYS = 5               # an expiry lands this many days ahead...
EXPIRY_HOUR_UTC = 12         # ...at exactly 12:00 UTC
MAX_SLEEP_SECONDS = 30       # the loop wakes this often instead of sleeping to the tick
SWEEP_PERIOD_SECONDS = 3600  # the hour that seconds_until_next_run counts down within

# Uvicorn's status logger, so sweep results land beside its own output (see hmr_server).
logger = logging.getLogger("uvicorn.error")


def expiry_for(now: datetime) -> str:
    """12:00 UTC on the date `GRACE_DAYS` after `now`.

    Uniform, so pages stamped on the same day share one deadline; real grace therefore
    ranges from 4 days 12 hours to 5 days 12 hours.
    """
    day = (now.astimezone(timezone.utc) + timedelta(days=GRACE_DAYS)).date()
    return datetime(day.year, day.month, day.day, EXPIRY_HOUR_UTC, tzinfo=timezone.utc).isoformat()


def seconds_until_next_run(now: datetime) -> float:
    """Seconds to the next HH:05:00 UTC - never 0, so the loop cannot spin."""
    now = now.astimezone(timezone.utc)
    target = now.replace(minute=CLEANUP_MINUTE, second=0, microsecond=0)
    if target <= now:
        target += timedelta(hours=1)
    return (target - now).total_seconds()


# --- classification (pure) ---------------------------------------------------


@dataclass(frozen=True)
class Sweep:
    stamp: dict[str, str]          # root id -> expiry to write; only a root set to delete that has none
    clear: list[str]               # page ids that are no target - drop the countdown
    prune: dict[str, list[str]]    # expired root id -> every page id removed with it, root included
    waiting: tuple[str, ...]       # deadline of each root still set to delete after the pass, earliest first


@dataclass(frozen=True)
class SweepReport:
    """What one workspace's pass did. `error` set means nothing was written."""
    workspace_id: str
    stamped: int            # countdowns the sweep started for roots set to delete without one
    cleared: int
    pruned: list[str]       # every page id removed, subtrees expanded
    backup: str | None      # path written, or None when nothing was pruned
    error: str | None
    pruned_roots: int = 0          # roots deleted; `pruned` lists them with every page beneath
    waiting: tuple[str, ...] = ()  # as Sweep.waiting


def _descendants(workspace: Workspace, page_id: str) -> set[str]:
    """`page_id` and every page reachable from it through child_ids (cycle-safe)."""
    out: set[str] = set()
    stack = [page_id]
    while stack:
        current = stack.pop()
        if current in out:
            continue
        out.add(current)
        page = workspace.pages.get(current)
        if page is not None:
            stack.extend(page.child_ids)
    return out


def classify(workspace: Workspace, now: datetime) -> Sweep:
    """Decide one workspace's pass: what to stamp, clear and prune.

    Only a root someone set to delete is a target - an archive root or a disconnected root - and it
    goes with every page the rule lists beneath it. A delete flag beneath a root is ignored. A page
    already carrying an expiry is never re-stamped, or the deadline would move every hour.
    """
    state = archive_state(workspace)
    targets = {root for root in (*state.archive_roots, *state.disconnected_roots)
               if workspace.pages[root].delete_scheduled}
    expiry = expiry_for(now)
    stamp = {page_id: expiry for page_id in sorted(targets)
             if workspace.pages[page_id].expires_at is None}
    clear = [page_id for page_id in sorted(workspace.pages)
             if page_id not in targets and workspace.pages[page_id].expires_at is not None]
    prune = {root: sorted(state.subtree(root)) for root in sorted(targets)
             if (stamped := workspace.pages[root].expires_at) is not None
             and datetime.fromisoformat(stamped) <= now}
    waiting = tuple(sorted(workspace.pages[root].expires_at or expiry
                           for root in targets if root not in prune))
    return Sweep(stamp=stamp, clear=clear, prune=prune, waiting=waiting)


def delete_subtree(workspace: Workspace, removed: Collection[str]) -> None:
    """Remove the pages in `removed` in place, unlinking each from wherever it was filed and
    stripping links that survivors hold to them, so nothing is left dangling."""
    gone = set(removed)
    for page_id in gone:
        _ = workspace.pages.pop(page_id, None)
    workspace.root_page_ids = [page_id for page_id in workspace.root_page_ids if page_id not in gone]
    for page in workspace.pages.values():
        page.child_ids = [child_id for child_id in page.child_ids if child_id not in gone]
        page.links = [link for link in page.links if link.get("to") not in gone]


def _when(deadline: str) -> str:
    """A deadline as the Archive view writes it: to the minute, in UTC."""
    return f"{deadline[:16].replace('T', ' ')} UTC"


def describe(report: SweepReport) -> str | None:
    """The console line for one workspace's pass, or None when it deleted nothing, dropped no
    countdown and did not fail. A countdown the sweep started itself shows only in what waits."""
    prefix = f"[cleanup] {report.workspace_id}: "
    if report.error is not None:
        return f"{prefix}nothing changed, {report.error}"
    if not (report.pruned or report.cleared):
        return None
    clauses: list[str] = []
    if report.pruned:
        roots, beneath = report.pruned_roots, len(report.pruned) - report.pruned_roots
        deleted = f"deleted {roots}"
        if beneath:
            deleted += (f" with the {beneath} {'page' if beneath == 1 else 'pages'}"
                        f" beneath {'it' if roots == 1 else 'them'}")
        clauses.append(f"{deleted}, backup {report.backup}")
    if report.cleared:
        clauses.append(f"{report.cleared} no longer set to delete")
    if report.waiting:
        first = report.waiting[0]
        due = report.waiting.count(first)
        later = len(report.waiting) - due
        next_due = f"next {due} {'goes' if due == 1 else 'go'} after {_when(first)}"
        clauses.append(next_due + (f", then {later} set to delete later" if later else ""))
    return prefix + "; ".join(clauses)


# --- the sweep pass ----------------------------------------------------------


def run_once(store: Any, now: datetime | None = None) -> list[SweepReport]:
    """One pass over every workspace. Blocking; the scheduler runs it in a thread.

    Each workspace is swept in its own try/except, so one bad workspace neither ends
    the pass nor kills the timer. `store` is loosely typed to keep this module free of
    a store import.
    """
    now = now or datetime.now(timezone.utc)
    reports: list[SweepReport] = []
    for entry in store.list_workspaces():
        workspace_id = entry["id"]
        try:
            report = store.cleanup_workspace(workspace_id, now)
            store.prune_activity(workspace_id, now.timestamp())
        except Exception as exc:               # one bad workspace must not end the pass
            logger.exception("[cleanup] %s failed", workspace_id)
            report = SweepReport(workspace_id, 0, 0, [], None, str(exc))
        if report.stamped or report.cleared or report.pruned or report.error:
            logger.info("[cleanup] %s stamped=%d cleared=%d pruned=%d backup=%s",
                        workspace_id, report.stamped, report.cleared,
                        len(report.pruned), report.backup)
        reports.append(report)
    return reports


# --- the timer ---------------------------------------------------------------

# The single live sweep task, module-level so start_scheduler is idempotent across the
# two lifespans that both call it.
_task: asyncio.Task[None] | None = None


def scheduler_enabled() -> bool:
    """False when PASTA_CLEANUP=0; any other value (or unset) enables the timer."""
    return os.environ.get("PASTA_CLEANUP", "1") != "0"


async def _loop(store: Any) -> None:
    while True:
        await asyncio.sleep(MAX_SLEEP_SECONDS)
        # Sweep when the tick has just gone by - within one sleep of waking.
        elapsed = SWEEP_PERIOD_SECONDS - seconds_until_next_run(datetime.now(timezone.utc))
        if elapsed >= MAX_SLEEP_SECONDS:
            continue
        try:
            _ = await asyncio.to_thread(run_once, store)   # blocking I/O off the loop
        except asyncio.CancelledError:
            raise                              # stop_scheduler's cancel must propagate
        except Exception:
            logger.exception("[cleanup] sweep failed; the timer continues")


def start_scheduler(store: Any) -> None:
    """Start the hourly sweep. Idempotent, so both lifespans can safely call it."""
    global _task
    if _task is not None and not _task.done():
        return
    if not scheduler_enabled():
        logger.info("[cleanup] disabled by PASTA_CLEANUP=0")
        return
    _task = asyncio.create_task(_loop(store))
    logger.info("[cleanup] scheduled hourly at :%02d UTC", CLEANUP_MINUTE)


async def stop_scheduler() -> None:
    """Cancel the sweep task and await its exit. Safe when none is running."""
    global _task
    task, _task = _task, None
    if task is None:
        return
    _ = task.cancel()
    with suppress(asyncio.CancelledError):
        await task
