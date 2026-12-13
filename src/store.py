"""The stateful shell: file storage, per-workspace locking, guarded writes.

One JSON file per workspace holds its metadata and every page. Writes follow the
copy -> edit -> batch -> overwrite pattern:

  1. take the workspace's transaction lock,
  2. load + deserialize (a fresh in-memory copy),
  3. apply the pure-core mutation(s) in memory,
  4. serialize to a temp file and copy it over the destination.

Each workspace has two locks because neither prevents the other's failure: the
transaction lock serializes writers over steps 1-4, and the readers-writer lock keeps
a reader out of step 4's copy, which readers reach without the transaction lock. They
never nest in a cycle: the readers-writer lock is taken and released inside the other.

The reads are the module-level functions at the end of this file: pure projections of a
Workspace that a caller loads once with Store.load_workspace, the one read of a workspace file.

Concurrency is in-process.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import threading
import time
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast, final

from . import activity_log, cleanup, commands, fsm, render
from .activity_log import ActivityEntry, page_additions
from .archive_state import archive_state
from .errors import ConflictError, PastaError, IllegalCommandError, NotFoundError, ValidationError
from .event_log import LOG_SUFFIX, Event, PageMark, lifecycle_events, page_marks, parse_jsonl, to_jsonl
from .ids import IdFactory, RevisionFactory, default_id_factory, default_revision_factory, new_id
from .model import Deleted, JSONValue, Page, Workspace
from .pagetypes.core.specs import BLOCK_ARRAY, LIST, RefCheck, WorkspaceGuidanceSpec, status_guidance
from .pagetypes.core.commands import (
    AddElementCommand,
    AddLinkCommand,
    CommandSpec,
    CompoundCommand,
    StatusTransitionCommand,
)
from .pagetypes.core.pagetype import PageType, get_pagetype_command
from .pagetypes.core.validation import collect_ref_ids
from .pagetypes._stage_guidance import PAGE_STATUS_GUIDANCE
from .pagetypes._registry import (
    get_page_type,
    is_auto_child_type,
    registered_pagetypes,
    workspace_guidance_fields,
)
from .render_listing import board_counts
from .rwlock import ReadWriteLock
from .serialize import page_file_bytes, workspace_data_problem, workspace_from_dict, workspace_to_dict
from .status_category import ENDED

# The search prefix that switches a query from text matching to page-id resolution.
ID_QUERY_PREFIX = "id:"

# Emphasis and quote marks wrap a word in prose without being part of it. Stripping them from
# each end leaves the word reachable by a bare term, while punctuation inside it is kept.
NON_SEARCH_CHARS = "`*_'\"‘’“”"

# Subdirectory for pre-prune backups. Not beside the live files: list_workspaces globs
# "*.json" non-recursively, so a backup there would be listed as a duplicate workspace.
BACKUP_DIRNAME = "backups"

# How every workspace file's name starts, named for its "ws:" id. Any other "*.json" in the data dir
# is no workspace, whatever it holds.
WORKSPACE_FILE_PREFIX = "ws_"
NOT_NAMED_LIKE_A_WORKSPACE = f"it is not named {WORKSPACE_FILE_PREFIX}<id>.json"

# How the name of a data dir meant for pasta ends. Another is likely a project folder set by mistake.
DATA_DIR_SUFFIX = ".pasta-data"

# Uvicorn's status logger, so a failed log append shows beside the server's own output.
logger = logging.getLogger("uvicorn.error")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def search_words(text: str) -> list[str]:
    """`text` lowercased and split into the words search matches on, each stripped of its
    wrapping characters.

    The one tokeniser for both sides of the match, so a bare term and a wrapped one reach the
    same word. A word of only wrappers drops out rather than matching as an empty prefix.
    """
    return [stripped for word in text.lower().split()
            if (stripped := word.strip(NON_SEARCH_CHARS))]


def workspace_guidance(page_type: PageType, status: str,
                           config: dict[str, str]) -> dict[str, str]:
    """Given a page type at a status, the stored text for each of its workspace guidance fields
    shown at that status (an empty value clears the field)."""
    out: dict[str, str] = {}
    for spec in page_type.workspace_guidance:
        if status in spec.guidance_for:
            text = config.get(spec.field)
            if text:
                out[f"guidance_{spec.field}"] = spec.label + text
    return out


def workspace_guidance_overview(declared: dict[str, WorkspaceGuidanceSpec],
                                config: dict[str, str]) -> dict[str, Any]:
    """Every declared guidance field with its description and stored text (None when unset or
    cleared), sorted by field, plus the stored text of any field no page type declares."""
    return {
        "fields": [
            {"field": name, "description": declared[name].description,
             "text": config.get(name) or None}
            for name in sorted(declared)
        ],
        "undeclared": {name: text for name, text in sorted(config.items())
                       if name not in declared and text},
    }


@dataclass(frozen=True)
class DiskUsage:
    """The sizes of a workspace's file and its two logs on disk, and the file's last change."""
    workspace_bytes: int
    workspace_mtime_ns: int
    events_bytes: int
    activity_bytes: int


@dataclass
class CreatePageResult:
    page: Page
    children: list[Page] = field(default_factory=list)   # auto-created pinned children, if any
    workspace: Workspace = field(kw_only=True)           # the workspace as this write saved it


@dataclass
class MutatePageResult:
    page: Page
    created_ids: list[str | None]
    transitioned: bool                                   # whether the batch moved the page to a new status
    workspace: Workspace                                 # the workspace as this write saved it


@final
class Store:
    def __init__(self, root: str | os.PathLike[str], id_factory: IdFactory = default_id_factory,
                 revision_factory: RevisionFactory = default_revision_factory) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._id_factory = id_factory
        self._revision_factory = revision_factory
        self._transaction_locks: dict[str, threading.Lock] = {}
        self._rw_locks: dict[str, ReadWriteLock] = {}
        self._activity_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _next_revision(self, current: str | None) -> str:
        """A fresh status-revision token that differs from `current`, so a stale token a caller
        still holds can never accidentally re-match the page after it moved."""
        token = self._revision_factory()
        while token == current:
            token = self._revision_factory()
        return token

    # --- paths & locks -------------------------------------------------------
    def _path_for(self, workspace_id: str) -> Path:
        # ":" is not a legal Windows filename character; the true id lives in the file.
        return self.root / f"{workspace_id.replace(':', '_')}.json"

    @staticmethod
    def _id_for_path(path: Path) -> str:
        """The inverse of _path_for, so the listing can lock a file before parsing its id."""
        return path.stem.replace("_", ":", 1)

    def _transaction_lock_for(self, workspace_id: str) -> threading.Lock:
        """Serializes write transactions, so no update is lost. Readers never take it."""
        with self._locks_guard:
            lock = self._transaction_locks.get(workspace_id)
            if lock is None:
                lock = threading.Lock()
                self._transaction_locks[workspace_id] = lock
            return lock

    def _rw_lock_for(self, workspace_id: str) -> ReadWriteLock:
        """Keeps a reader out of the copy that replaces a workspace file.

        Held per file operation, not per transaction. One lock per workspace covers
        every file it is stored in, backups included.
        """
        with self._locks_guard:
            lock = self._rw_locks.get(workspace_id)
            if lock is None:
                lock = ReadWriteLock()
                self._rw_locks[workspace_id] = lock
            return lock

    def _activity_lock_for(self, workspace_id: str) -> threading.Lock:
        """Serializes appends to and rewrites of one workspace's activity log. Taken inside the
        transaction lock by writes, and never the other way round."""
        with self._locks_guard:
            lock = self._activity_locks.get(workspace_id)
            if lock is None:
                lock = threading.Lock()
                self._activity_locks[workspace_id] = lock
            return lock

    # --- low-level persistence ----------------------------------------------
    def _write_file(self, path: Path, workspace: Workspace) -> None:
        text = json.dumps(workspace_to_dict(workspace), indent=2, ensure_ascii=False)
        tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                _ = handle.write(text)
            with self._rw_lock_for(workspace.id).write():  # atomic replace but guarded with the lock
                try:
                    os.replace(tmp, path)
                except Exception:
                    time.sleep(0.1)  # Permission error moving the tmp file can be retried.
                    os.replace(tmp, path)
        except OSError:
            with contextlib.suppress(OSError):  # a partial copy left on a full disk only fills it further
                tmp.unlink(missing_ok=True)
            raise

    def _save(self, workspace: Workspace) -> None:
        """Write the workspace file. The OS refusing the write - a full disk, a read-only volume, a
        denied permission - is the environment, not a bug, so it is an expected failure: a
        PastaError the caller is told in one line, never an OSError that reaches it as a crash."""
        path = self._path_for(workspace.id)
        try:
            self._write_file(path, workspace)
        except OSError as exc:
            reason = exc.strerror or str(exc)
            hint = " Free some disk space and retry." if exc.errno == errno.ENOSPC else ""
            raise PastaError(f"Could not save workspace '{workspace.id}' to {path}: {reason}. Nothing was saved.{hint}") from exc

    def _touch_and_save(self, workspace: Workspace, before: Mapping[str, PageMark] | None = None,
                        agent_id: str | None = None) -> None:
        """Save the workspace and, given the page marks it was loaded with, append the lifecycle
        events the write produced, naming the agent it was made for - after the save and inside the
        caller's lock, so the log's order is the commit order and a write that never saved logs
        nothing."""
        at = _now()
        workspace.updated_at = at
        self._save(workspace)
        if before is not None:
            self._append_events(workspace.id, lifecycle_events(before, workspace, at, agent_id))

    # --- lifecycle event log -------------------------------------------------
    def events_path(self, workspace_id: str) -> Path:
        # Beside the workspace file; the '.jsonl' suffix keeps the listing from taking it for a workspace.
        return self.root / f"{workspace_id.replace(':', '_')}{LOG_SUFFIX}"

    def read_events(self, workspace_id: str) -> list[Event]:
        # Lines are only ever appended and a torn last line is skipped on parsing, so no lock is needed.
        path = self.events_path(workspace_id)
        return parse_jsonl(path.read_text(encoding="utf-8")) if path.exists() else []

    def _append_events(self, workspace_id: str, events: list[Event]) -> None:
        """Append to the log. The workspace file is already saved and is the source of truth, so a
        log that cannot be written is reported rather than allowed to fail the write."""
        if not events:
            return
        try:
            with open(self.events_path(workspace_id), "a", encoding="utf-8") as handle:
                _ = handle.write(to_jsonl(events))
        except OSError:
            logger.warning("[events] could not append to the %s event log", workspace_id, exc_info=True)

    # --- activity log --------------------------------------------------------
    def activity_path(self, workspace_id: str) -> Path:
        # Beside the events log; the '.jsonl' suffix keeps the listing from taking it for a workspace.
        return self.root / f"{workspace_id.replace(':', '_')}{activity_log.LOG_SUFFIX}"

    def read_activity(self, workspace_id: str) -> list[ActivityEntry]:
        # Appended line by line and replaced whole when rewritten, so no lock is needed.
        path = self.activity_path(workspace_id)
        return activity_log.parse_jsonl(path.read_text(encoding="utf-8")) if path.exists() else []

    def append_activity(self, workspace_id: str, entries: list[ActivityEntry], now: float | None = None) -> None:
        """Append to the activity log, rewriting it once its oldest line is well past the window. A log
        that cannot be written is reported rather than allowed to fail what it records."""
        if not entries:
            return
        try:
            with self._activity_lock_for(workspace_id):
                path = self.activity_path(workspace_id)
                with open(path, "a", encoding="utf-8") as handle:
                    _ = handle.write(activity_log.to_jsonl(entries))
                with open(path, encoding="utf-8") as handle:
                    first_line = handle.readline()
                at = time.time() if now is None else now
                if activity_log.needs_prune(first_line, at):
                    self._rewrite_activity(workspace_id, at)
        except OSError:
            logger.warning("[activity] could not append to the %s activity log", workspace_id, exc_info=True)

    def prune_activity(self, workspace_id: str, now: float) -> None:
        """Drop the activity older than the window from the log."""
        try:
            with self._activity_lock_for(workspace_id):
                if self.activity_path(workspace_id).exists():
                    self._rewrite_activity(workspace_id, now)
        except OSError:
            logger.warning("[activity] could not prune the %s activity log", workspace_id, exc_info=True)

    def _rewrite_activity(self, workspace_id: str, now: float) -> None:
        """Keep only the window. The caller holds the activity lock."""
        path = self.activity_path(workspace_id)
        kept = activity_log.within_window(activity_log.parse_jsonl(path.read_text(encoding="utf-8")), now)
        tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
        with open(tmp, "w", encoding="utf-8") as handle:
            _ = handle.write(activity_log.to_jsonl(kept))
        try:
            os.replace(tmp, path)
        except OSError:
            time.sleep(0.1)  # a reader holding the file open can be waited out
            os.replace(tmp, path)

    def write_backup(self, workspace: Workspace, now: datetime) -> Path:
        """Write a full copy of `workspace` under `backups/` and return its path.

        The timestamp is colon-free because ':' is not a legal Windows filename
        character - the same reason _path_for maps 'ws:' to 'ws_'.
        """
        token = workspace.id.replace(":", "_")
        stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        directory = self.root / BACKUP_DIRNAME / token
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{stamp}.json"
        self._write_file(path, workspace)
        return path

    # --- the sanity check -----------------------------------------------------
    def _warn_failed_sanity(self, path: Path, reason: str) -> None:
        """Warn on the console that `path` failed the sanity check, each time it does, with a hint when
        the data dir is not named for pasta."""
        data_dir = self.root.resolve()
        line = f"[store] {path.name} in the data dir {data_dir} failed the sanity check: {reason}."
        if not data_dir.name.endswith(DATA_DIR_SUFFIX):
            line += (f" The data dir does not end with {DATA_DIR_SUFFIX}: check that PASTA_DATA_DIR points at "
                     "pasta's data and not at a project folder.")
        logger.warning("%s", line)

    def _refuse_failed_sanity(self, workspace_id: str, reason: str) -> PastaError:
        """Warn about the file of `workspace_id`, and the error that refuses it."""
        path = self._path_for(workspace_id)
        self._warn_failed_sanity(path, reason)
        return PastaError(f"Workspace '{workspace_id}' file {path.name} failed the sanity check: {reason}.")

    def _read_workspace_data(self, workspace_id: str) -> dict[str, Any]:
        """The parsed file of `workspace_id` once it passed the sanity check. Raises NotFoundError for no
        file, and a PastaError, warned about on the console, for a file that fails the check."""
        path = self._path_for(workspace_id)
        with self._rw_lock_for(workspace_id).read():
            if not path.exists():
                raise NotFoundError(f"Workspace '{workspace_id}' not found.")
            if not path.name.startswith(WORKSPACE_FILE_PREFIX):
                raise self._refuse_failed_sanity(workspace_id, NOT_NAMED_LIKE_A_WORKSPACE)
            text = path.read_text(encoding="utf-8")
        try:
            data: object = json.loads(text)
        except json.JSONDecodeError as exc:
            raise self._refuse_failed_sanity(workspace_id, f"it is not valid JSON ({exc})") from exc
        if (problem := workspace_data_problem(data, workspace_id)) is not None:
            raise self._refuse_failed_sanity(workspace_id, problem)
        return cast(dict[str, Any], data)

    def load_workspace(self, workspace_id: str) -> Workspace:
        data = self._read_workspace_data(workspace_id)
        try:
            return workspace_from_dict(data)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:     # deeper than the shape check
            raise self._refuse_failed_sanity(workspace_id, f"it cannot be read as a workspace ({type(exc).__name__}: {exc})"
                               ) from exc

    # --- workspace operations ------------------------------------------------
    def _workspace_paths(self) -> list[Path]:
        """Every file in the data dir named like a workspace's, in file-name order. Any other "*.json" is
        warned about and left out unread."""
        paths: list[Path] = []
        for path in sorted(self.root.glob("*.json")):
            if path.name.startswith(WORKSPACE_FILE_PREFIX):
                paths.append(path)
            else:
                self._warn_failed_sanity(path, NOT_NAMED_LIKE_A_WORKSPACE)
        return paths

    def list_workspaces(self) -> list[dict[str, str]]:
        result: list[dict[str, str]] = []
        for path in self._workspace_paths():
            try:
                data = self._read_workspace_data(self._id_for_path(path))
            except (PastaError, OSError):
                continue  # failed the check (already warned about), removed since the glob, or unreadable
            result.append({"id": data["id"], "name": data["name"], "status": data.get("status", "active")})
        return result

    def workspace_ids(self) -> list[str]:
        """The id of every workspace file in the data dir, in file-name order, without reading any."""
        return [self._id_for_path(path) for path in self._workspace_paths()]

    def disk_usage(self, workspace_id: str) -> DiskUsage:
        """The sizes of the workspace file and its two logs, and the file's last change. A missing log
        is empty; a missing workspace file raises FileNotFoundError."""
        stat = self._path_for(workspace_id).stat()

        def size(path: Path) -> int:
            try:
                return path.stat().st_size
            except FileNotFoundError:
                return 0

        return DiskUsage(stat.st_size, stat.st_mtime_ns, size(self.events_path(workspace_id)),
                         size(self.activity_path(workspace_id)))

    def count_events(self, workspace_id: str) -> int:
        """The lines in the lifecycle event log, 0 without one. It is only ever appended, so a line
        still being written is simply not counted yet."""
        path = self.events_path(workspace_id)
        return path.read_bytes().count(b"\n") if path.exists() else 0

    def create_workspace(self, name: str) -> Workspace:
        if not name or not name.strip():
            raise ValidationError("Workspace name must be a non-empty string.")
        workspace = Workspace(id=new_id("ws"), name=name, created_at=_now(), updated_at=_now())
        with self._transaction_lock_for(workspace.id):
            self._save(workspace)
        return workspace

    # --- page reads ----------------------------------------------------------
    @staticmethod
    def _snippet(text: str, terms: list[str], width: int = 140) -> str:
        lower = text.lower()
        found = [pos for pos in (lower.find(term) for term in terms) if pos != -1]
        idx = min(found) if found else 0
        start = max(0, idx - width // 4)
        chunk = text[start:start + width].strip()
        return ("…" if start > 0 else "") + chunk + ("…" if start + width < len(text) else "")

    # --- self-direction (next / attention) ----------------------------------
    @staticmethod
    def _awaits_human(element: dict[str, Any]) -> bool:
        """The model's awaiting-a-human predicate: an escalated, still-open question."""
        return bool(element.get("needsHuman")) and element.get("status") == "open"

    @staticmethod
    def _page_attention(page: Page, page_type: PageType) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for section in page_type.sections:
            for field_spec in section.fields:
                if field_spec.kind != LIST:
                    continue
                for element in page.sections.get(section.key, {}).get(field_spec.key, []):
                    if Store._awaits_human(element):
                        items.append({
                            "pageId": page.id, "pageTitle": page.title,
                            "sectionKey": section.key, "field": field_spec.key,
                            "itemId": element.get("id"), "status": element.get("status"),
                        })
        return items

    @staticmethod
    def _subtree_pages(workspace: Workspace, page_id: str | None) -> list[Page]:
        if page_id is None:
            return list(workspace.pages.values())
        root = workspace.get_page(page_id)
        if root is None:
            raise NotFoundError(f"Page '{page_id}' not found in workspace '{workspace.id}'.")
        collected: list[Page] = []

        def walk(page: Page) -> None:
            collected.append(page)
            for child_id in page.child_ids:
                child = workspace.pages.get(child_id)
                if child is not None:
                    walk(child)

        walk(root)
        return collected

    # --- page write transactions --------------------------------------------
    def create_page(
        self, workspace_id: str, type_tag: str, title: str, parent_id: str | None = None, *,
        agent_id: str | None = None,
    ) -> CreatePageResult:
        page_type = get_page_type(type_tag)
        if page_type is None:
            raise ValidationError(
                f"Unknown page type '{type_tag}'. Registered: {', '.join(sorted(registered_pagetypes()))}."
            )
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            before = page_marks(workspace)
            if parent_id is not None and parent_id not in workspace.pages:
                raise NotFoundError(f"Parent page '{parent_id}' not found in workspace '{workspace_id}'.")
            page = commands.create_page(page_type, title, parent_id, self._id_factory)
            page.status_revision_token = self._revision_factory()
            workspace.pages[page.id] = page
            if parent_id is None:
                workspace.root_page_ids.append(page.id)
            else:
                workspace.pages[parent_id].child_ids.append(page.id)
            # Some types (feature-brief) create pinned children in the same commit.
            children = self._create_auto_children(workspace, page, page_type)
            self._touch_and_save(workspace, before, agent_id)
            return CreatePageResult(page=page, children=children, workspace=workspace)

    def mutate_page_batch(
        self, workspace_id: str, page_id: str, batch: list[dict[str, Any]], *, agent_id: str | None = None
    ) -> MutatePageResult:
        """Apply an ordered batch of commands to a page as a single atomic commit.

        Each command is decided against the state left by the previous one; if any is rejected the
        whole batch aborts and nothing is written (the error names the failing index + command).
        Every command must present the page's current `statusRevisionToken`; a status transition
        regenerates it, so a command after a transition carries a stale token and the batch aborts.
        A token regenerated mid-batch dies with the abort, so a rejection reports the revision the
        page is left holding rather than the one the discarded working copy had reached.
        The result's `transitioned` says whether the batch moved the page to a new status.
        """
        if not batch:
            raise ValidationError("mutatePageBatch requires at least one command.")
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            before = page_marks(workspace)
            page = workspace.get_page(page_id)
            if page is None:
                raise NotFoundError(f"Page '{page_id}' not found in workspace '{workspace_id}'.")
            if page.archived:
                raise IllegalCommandError(f"Page '{page_id}' is archived; unarchive it before mutating.")
            page_type = get_page_type(page.type)
            if page_type is None:
                raise PastaError(f"Page '{page_id}' has unregistered type '{page.type}'.")

            working = page
            # The revision on disk. A transition mid-batch moves the working copy's token, but an
            # abort writes nothing, so this is the one a rejected caller is still holding.
            stored_revision = page.status_revision_token
            created_ids: list[str | None] = []
            created_so_far: set[str] = set()
            for index, entry in enumerate(batch):
                command = entry.get("command")
                try:
                    args = commands.batch_args(entry)
                    presented_revision = args.pop("statusRevisionToken", None)
                    command_spec = get_pagetype_command(page_type, command) if command else None
                    if command is None:
                        raise ValidationError("Unknown command None.")
                    if presented_revision != working.status_revision_token:
                        raise ConflictError(self._revision_conflict(
                            presented_revision, working.status_revision_token, stored_revision))
                    if command_spec is not None:
                        check_specs: list[tuple[CommandSpec, dict[str, Any]]] = [(command_spec, args)]
                        if isinstance(command_spec, CompoundCommand):
                            check_specs += [(step, commands.step_args(step, args))
                                            for step in command_spec.steps]
                        for spec, spec_args in check_specs:
                            self._check_ref(workspace, working, spec, spec_args)
                            self._check_block_refs(workspace, working, spec, spec_args)
                            self._check_inline_refs(workspace, spec, spec_args)
                            self._check_guards(workspace, working, spec)
                            self._check_link(workspace, workspace_id, working, spec, spec_args)
                    status_before = working.status
                    result = commands.apply_command(
                        working, page_type, command, args, self._id_factory,
                        batch_context=commands.BatchContext(frozenset(created_so_far)),
                    )
                except PastaError as exc:
                    raise type(exc)(
                        f"Batch aborted at command {index} ('{command}'): {exc}"
                    ) from exc
                working = result.page
                # A status change is only ever a transition, so regenerate the stamp when it moves.
                if working.status != status_before:
                    working.status_revision_token = self._next_revision(working.status_revision_token)
                created_ids.append(result.created_id)
                if result.created_id is not None:
                    created_so_far.update(result.created_ids)

            workspace.pages[page_id] = working
            self._touch_and_save(workspace, before, agent_id)
            self.append_activity(workspace_id, page_additions(page, working, workspace.updated_at, agent_id))
            return MutatePageResult(page=working, created_ids=created_ids,
                                    transitioned=working.status != page.status, workspace=workspace)

    @staticmethod
    def _revision_conflict(presented: object, reached: str | None, stored: str | None) -> str:
        """Why a batch command's token was rejected, in terms of the revision that outlives the abort.

        `reached` is the token the batch had got to, which a transition earlier in the same batch may
        have regenerated in memory; the abort writes nothing, so that one is discarded and `stored` -
        the revision the page keeps - is what a retry must present.
        """
        if reached == stored:
            return (f"statusRevisionToken {presented!r} does not match the page's current revision "
                    f"{stored!r}, which the page keeps - nothing was written. Each command must carry "
                    f"the current token; a status transition regenerates it, so a batch may hold at "
                    f"most one transition and only as its final command.")
        return (f"statusRevisionToken {presented!r} is stale for this command: the status transition "
                f"earlier in this batch regenerated the token, and every command after it must carry "
                f"the new one. Nothing was written, so that regenerated token is discarded with the "
                f"batch and the page keeps revision {stored!r} - present that one when you retry. A "
                f"batch may hold at most one status transition, and only as its final command.")

    # --- scheduled cleanup ---------------------------------------------------
    def cleanup_workspace(
        self, workspace_id: str, now: datetime | None = None
    ) -> cleanup.SweepReport:
        """Stamp, back up and prune one workspace as a single atomic commit.

        The whole pass runs inside the workspace lock, so nothing can land between the
        backup and the deletion it protects. A backup that fails to write aborts the
        pass - no stamps either, leaving the workspace as it was.
        """
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValidationError("cleanup_workspace requires a timezone-aware datetime.")
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            sweep = cleanup.classify(workspace, now)
            if not (sweep.stamp or sweep.clear or sweep.prune):
                return cleanup.SweepReport(workspace_id, 0, 0, [], None, None)

            backup: str | None = None
            if sweep.prune:
                # Written before any mutation: a prune only happens on top of a backup.
                try:
                    backup = str(self.write_backup(workspace, now))
                except OSError as exc:
                    return cleanup.SweepReport(workspace_id, 0, 0, [], None, f"could not write the backup: {exc}")

            for page_id in sweep.clear:
                workspace.pages[page_id].expires_at = None
            for page_id, expiry in sweep.stamp.items():
                workspace.pages[page_id].expires_at = expiry
            pruned = [page_id for removed in sweep.prune.values() for page_id in removed]
            if pruned:
                workspace.deleted = workspace.deleted.plus(delete_pages(workspace, pruned, os.linesep))
            self._touch_and_save(workspace)
            return cleanup.SweepReport(
                workspace_id, len(sweep.stamp), len(sweep.clear), pruned, backup, None,
                pruned_roots=len(sweep.prune), waiting=sweep.waiting,
            )

    # --- archiving -----------------------------------------------------------
    def _set_page_archive_state(
        self, workspace_id: str, page_id: str, *,
        archived: bool | None = None, delete_scheduled: bool | None = None, kept: bool | None = None,
        now: datetime | None = None, agent_id: str | None = None,
    ) -> Page:
        """Set any archive flag on a page, leaving a flag passed as None as it was.

        Every archive flag moves through here so the archive rules are applied once, each derived
        from the flags the action sets: the flags never disagree on a pinned child, Keep and un-Keep
        belong to the roots the archive lists, archiving, restoring and keeping a page call off every
        deletion beneath it, setting a root to delete starts its countdown, and a restored
        disconnected root returns at the top level.
        """
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            before = page_marks(workspace)
            page = workspace.get_page(page_id)
            if page is None:
                raise NotFoundError(f"Page '{page_id}' not found in workspace '{workspace_id}'.")
            state = archive_state(workspace)
            # A disconnected root has no parent in the tree, so it is never pinned to one.
            disconnected = state.is_disconnected_root(page_id)
            if not disconnected and self._is_pinned_child(workspace, page):
                raise IllegalCommandError(
                    f"Page '{page_id}' is a pinned auto-created child; archive/unarchive its parent instead."
                )
            # Keep and un-Keep move only Keep; Restore clears it too but also moves the archived flag.
            keep_action = kept is not None and archived is None
            if keep_action and not state.is_root(page_id):
                raise IllegalCommandError(
                    f"Page '{page_id}' is not an archive root; only a page listed with Keep in the Archive " +
                    f"view can be kept or un-kept.")
            # Only a deletion newly set starts a countdown, so repeating it never moves the deadline.
            starts_countdown = delete_scheduled is True and not page.delete_scheduled
            if archived is not None or kept is True:
                clear_descendant_deletions(workspace, page_id)
            self._apply_with_pinned_children(workspace, page, _now(), archived=archived,
                                             delete_scheduled=delete_scheduled, kept=kept)
            if archived is False and disconnected:
                refile_at_top_level(workspace, page_id)
            if starts_countdown:
                start_countdowns(workspace, [page_id], cleanup.expiry_for(now or datetime.now(timezone.utc)))
            self._touch_and_save(workspace, before, agent_id)
            return page

    @staticmethod
    def _apply_with_pinned_children(
        workspace: Workspace, page: Page, at: str, *,
        archived: bool | None = None, delete_scheduled: bool | None = None, kept: bool | None = None,
    ) -> None:
        """apply_archive_state on `page` and on each of its pinned auto-children, whose archive state
        mirrors their parent's."""
        apply_archive_state(page, at, archived=archived, delete_scheduled=delete_scheduled, kept=kept)
        parent_type = get_page_type(page.type)
        for child_id in page.child_ids:
            child = workspace.pages.get(child_id)
            if child is not None and is_auto_child_type(parent_type, child.type):
                apply_archive_state(child, at, archived=archived, delete_scheduled=delete_scheduled, kept=kept)

    def archive_page(self, workspace_id: str, page_id: str, *, agent_id: str | None = None) -> Page:
        return self._set_page_archive_state(workspace_id, page_id, archived=True, agent_id=agent_id)

    def unarchive_page(self, workspace_id: str, page_id: str, *, agent_id: str | None = None) -> Page:
        # Unarchiving is the rescue path (Restore), so it also calls off a scheduled deletion and
        # drops Keep: a page archived again later starts unkept. An orphan has nowhere else to go,
        # so it returns at the top level.
        return self._set_page_archive_state(workspace_id, page_id, archived=False, delete_scheduled=False,
                                            kept=False, agent_id=agent_id)

    def schedule_page_deletion(self, workspace_id: str, page_id: str, now: datetime | None = None) -> Page:
        # Scheduling implies archiving, so a page queued for deletion is never left in a live view.
        return self._set_page_archive_state(workspace_id, page_id, archived=True, delete_scheduled=True,
                                            now=now)

    def unschedule_page_deletion(self, workspace_id: str, page_id: str) -> Page:
        # The page stays archived; only the deletion is called off.
        return self._set_page_archive_state(workspace_id, page_id, delete_scheduled=False)

    def keep_page(self, workspace_id: str, page_id: str) -> Page:
        # Keep in archive, and call off a scheduled deletion in the same write.
        return self._set_page_archive_state(workspace_id, page_id, kept=True, delete_scheduled=False)

    def unkeep_page(self, workspace_id: str, page_id: str) -> Page:
        return self._set_page_archive_state(workspace_id, page_id, kept=False)

    def schedule_archive_deletion(self, workspace_id: str, ids: list[str],
                                  now: datetime | None = None) -> list[str]:
        """Set the named archive roots to delete in one commit and return the ids set.

        whole_archive_targets keeps only the named archive roots that are not kept, not already set
        and not pinned. Only delete_scheduled moves, cascading onto pinned children like
        schedule_page_deletion, and starts each one's countdown, so the sweep deletes it only once
        the grace period is over, behind a backup. Nothing is saved when no id qualifies.
        """
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            before = page_marks(workspace)
            targets = whole_archive_targets(workspace, ids)
            if targets:
                at = _now()
                for page_id in targets:
                    self._apply_with_pinned_children(workspace, workspace.pages[page_id], at,
                                                     delete_scheduled=True)
                start_countdowns(workspace, targets, cleanup.expiry_for(now or datetime.now(timezone.utc)))
                self._touch_and_save(workspace, before)
            return targets

    # --- direct status override ---------------------------------------------
    def set_page_status(self, workspace_id: str, page_id: str, status: str) -> Page:
        """Set a page's lifecycle status directly to any valid status of its type's FSM, bypassing
        the modelled transition guards. This is a human admin override (the web page view's status
        dropdown), not a modelled FSM edge - it exists so a person can correct a page's status from
        the browser. Rejects a missing page, an unregistered type, and a status that isn't one of
        the type's declared statuses. Returns the updated page.
        """
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            before = page_marks(workspace)
            page = workspace.get_page(page_id)
            if page is None:
                raise NotFoundError(f"Page '{page_id}' not found in workspace '{workspace_id}'.")
            page_type = get_page_type(page.type)
            if page_type is None:
                raise PastaError(f"Page '{page_id}' has unregistered type '{page.type}'.")
            if not fsm.is_valid_status(page_type.fsm, status):
                raise ValidationError(
                    f"'{status}' is not a valid status for page type '{page.type}'. " +
                    f"Valid statuses: {', '.join(page_type.fsm.states)}."
                )
            page.status = status
            # A direct status edit regenerates the stamp too, so an out-of-band move invalidates held tokens.
            page.status_revision_token = self._next_revision(page.status_revision_token)
            self._touch_and_save(workspace, before)
            return page

    # --- page-tree structure (reparent / reorder / rename) ------------------
    @staticmethod
    def _sibling_ids(workspace: Workspace, parent_id: str | None) -> list[str]:
        """The ordered sibling list for `parent_id`: the workspace root list, or a parent's children.

        Returns the live list (mutating it edits the tree); it includes archived siblings.
        """
        return workspace.root_page_ids if parent_id is None else workspace.pages[parent_id].child_ids

    @staticmethod
    def _is_pinned_child(workspace: Workspace, page: Page) -> bool:
        """Whether `page` is an auto-created pinned child - its parent's type declares its type as an
        auto-child. Derived from the type registry (no field on the Page). A pinned page cannot be
        reparented, reordered, or archived/unarchived on its own."""
        if page.parent_id is None:
            return False
        parent = workspace.pages.get(page.parent_id)
        return parent is not None and is_auto_child_type(get_page_type(parent.type), page.type)

    def reparent_page(
        self, workspace_id: str, page_id: str, new_parent_id: str | None = None
    ) -> tuple[Page, list[str]]:
        """Move `page_id` under `new_parent_id` (or to top level when None), appended to the new
        siblings. Rejects a missing page/parent and a cycle (the new parent being the page itself or
        one of its descendants). Sibling titles are not reserved, so a same-titled sibling is fine.
        Positioning is reorder_page's job. Returns the moved page and the resulting sibling id order.
        """
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            page = workspace.get_page(page_id)
            if page is None:
                raise NotFoundError(f"Page '{page_id}' not found in workspace '{workspace_id}'.")
            if self._is_pinned_child(workspace, page):
                raise IllegalCommandError(
                    f"Page '{page_id}' is a pinned auto-created child; it cannot be reparented."
                )
            if new_parent_id is not None:
                if new_parent_id not in workspace.pages:
                    raise NotFoundError(
                        f"New parent '{new_parent_id}' not found in workspace '{workspace_id}'."
                    )
                # A page cannot become its own ancestor: the new parent must lie outside its subtree.
                subtree_ids = {member.id for member in self._subtree_pages(workspace, page_id)}
                if new_parent_id in subtree_ids:
                    raise ConflictError(
                        f"Cannot reparent '{page_id}' under '{new_parent_id}': that would create a " +
                        f"cycle (the new parent is the page itself or one of its descendants)."
                    )
            self._sibling_ids(workspace, page.parent_id).remove(page_id)
            page.parent_id = new_parent_id
            new_siblings = self._sibling_ids(workspace, new_parent_id)
            new_siblings.append(page_id)
            self._touch_and_save(workspace)
            return page, list(new_siblings)

    def reorder_page(
        self, workspace_id: str, page_id: str, to_index: int, preceding_id: str | None = None
    ) -> tuple[Page, list[str]]:
        """Move `page_id` to an anchored position among its CURRENT siblings, mirroring block/element
        reorder via the same guard: the sibling now before `to_index` must equal `preceding_id`
        (None iff `to_index` is 0), else a stale-read ConflictError. Operates on the stored sibling
        order (archived siblings included). Returns the moved page and the resulting sibling id order.
        """
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            page = workspace.get_page(page_id)
            if page is None:
                raise NotFoundError(f"Page '{page_id}' not found in workspace '{workspace_id}'.")
            if self._is_pinned_child(workspace, page):
                raise IllegalCommandError(
                    f"Page '{page_id}' is a pinned auto-created child; it cannot be reordered."
                )
            siblings = self._sibling_ids(workspace, page.parent_id)
            context = ("the top-level pages" if page.parent_id is None
                       else f"the children of '{page.parent_id}'")
            siblings.remove(page_id)
            slot = commands.resolve_anchored_slot(siblings, to_index, preceding_id, context)
            siblings.insert(slot, page_id)
            self._touch_and_save(workspace)
            return page, list(siblings)

    def rename_page(self, workspace_id: str, page_id: str, title: str) -> Page:
        """Change a page's title. Sibling titles are not reserved anywhere (create/reparent don't
        reserve them either): a title is a display label, never an identifier (pages are addressed
        only by id), so a duplicate cannot dangle a reference or break a lookup. Rejects a missing
        page and a blank title; permitted on archived and pinned pages, since a rename alters no tree
        structure or lifecycle status. Returns the renamed page.
        """
        if not title or not title.strip():
            raise ValidationError("Page title must be a non-empty string.")
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            page = workspace.get_page(page_id)
            if page is None:
                raise NotFoundError(f"Page '{page_id}' not found in workspace '{workspace_id}'.")
            page.title = title
            self._touch_and_save(workspace)
            return page

    # --- page reference graph (link / unlink) --------------------------------
    @staticmethod
    def _link_source(workspace: Workspace, workspace_id: str, from_id: str, to_id: str) -> Page:
        """The source page for a link/unlink, with both endpoints validated to exist and the source
        (which a link mutates) required to be non-archived. The target may be archived."""
        source = workspace.get_page(from_id)
        if source is None:
            raise NotFoundError(f"Page '{from_id}' not found in workspace '{workspace_id}'.")
        if to_id not in workspace.pages:
            raise NotFoundError(f"Page '{to_id}' not found in workspace '{workspace_id}'.")
        if source.archived:
            raise IllegalCommandError(f"Page '{from_id}' is archived; unarchive it before linking.")
        return source

    @staticmethod
    def _validate_link(
        workspace: Workspace, workspace_id: str, source: Page, to_id: Any, role: Any
    ) -> str:
        """Validate adding a typed edge `source --role--> to_id`, returning the cleaned role. Rejects a
        missing target, an archived source, a self-link, an empty role, and a duplicate (to, role) edge.
        The target MAY be archived - references still resolve. Shared by `link_page` and the universal
        `addLink` page command, and it reads `source.links` directly so it is correct against the working
        copy mid-batch. The caller is responsible for the source existing."""
        if to_id not in workspace.pages:
            raise NotFoundError(f"Page '{to_id}' not found in workspace '{workspace_id}'.")
        if source.archived:
            raise IllegalCommandError(f"Page '{source.id}' is archived; unarchive it before linking.")
        role = role.strip() if isinstance(role, str) else role
        if source.id == to_id:
            raise ValidationError(f"A page cannot link to itself ('{source.id}').")
        if not role:
            raise ValidationError("Link 'role' must be a non-empty string.")
        if any(link["to"] == to_id and link["role"] == role for link in source.links):
            raise ConflictError(f"A '{role}' link from '{source.id}' to '{to_id}' already exists.")
        return role

    def link_page(
        self, workspace_id: str, from_id: str, to_id: str, role: str, *, agent_id: str | None = None
    ) -> tuple[Page, list[dict[str, Any]]]:
        """Add a directed typed edge `from_id --role--> to_id` (a reference beyond the parent/child
        tree), stored on the source page. Rejects a missing endpoint, an archived source, a self-link,
        an empty role, and a duplicate (to, role) edge. The target MAY be archived - references still
        resolve. Returns the source page and its resulting outgoing links.
        """
        role = role.strip()
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            source = workspace.get_page(from_id)
            if source is None:
                raise NotFoundError(f"Page '{from_id}' not found in workspace '{workspace_id}'.")
            role = self._validate_link(workspace, workspace_id, source, to_id, role)
            before = source.copy()
            source.links.append({"to": to_id, "role": role})
            self._touch_and_save(workspace)
            self.append_activity(workspace_id, page_additions(before, source, workspace.updated_at, agent_id))
            return source, list(source.links)

    def unlink_page(
        self, workspace_id: str, from_id: str, to_id: str, role: str
    ) -> tuple[Page, list[dict[str, Any]]]:
        """Remove the directed edge `from_id --role--> to_id`. Rejects a missing endpoint, an archived
        source, and an edge that isn't present. Returns the source page and its resulting links.
        """
        role = role.strip()
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            source = self._link_source(workspace, workspace_id, from_id, to_id)
            edge = next(
                (link for link in source.links if link["to"] == to_id and link["role"] == role), None
            )
            if edge is None:
                raise NotFoundError(f"No '{role}' link from '{from_id}' to '{to_id}' to remove.")
            source.links.remove(edge)
            self._touch_and_save(workspace)
            return source, list(source.links)

    def _set_workspace_status(self, workspace_id: str, status: str) -> Workspace:
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            workspace.status = status
            self._touch_and_save(workspace)
            return workspace

    def archive_workspace(self, workspace_id: str) -> Workspace:
        return self._set_workspace_status(workspace_id, "archived")

    def unarchive_workspace(self, workspace_id: str) -> Workspace:
        return self._set_workspace_status(workspace_id, "active")

    # --- workspace guidance configuration -----------------------------------
    def set_workspace_guidance(self, workspace_id: str, field: str, text: str) -> Workspace:
        """Store `text` under `field` on the workspace's guidance config. Rejects a field no page
        type declares; an empty string clears the field. Returns the updated workspace."""
        valid = workspace_guidance_fields()
        if field not in valid:
            raise ValidationError(
                f"'{field}' is not a workspace guidance field. " +
                f"Declared: {', '.join(sorted(valid)) or '(none)'}."
            )
        with self._transaction_lock_for(workspace_id):
            workspace = self.load_workspace(workspace_id)
            workspace.guidance_config[field] = text
            self._touch_and_save(workspace)
            return workspace

    # --- helpers -------------------------------------------------------------
    def _create_auto_children(
        self, workspace: Workspace, parent: Page, parent_type: PageType
    ) -> list[Page]:
        """Mint each `auto_children` page type as a pinned child of `parent`, same transaction."""
        children: list[Page] = []
        for spec in parent_type.auto_children:
            child_type = get_page_type(spec.type)
            if child_type is None:
                raise PastaError(
                    f"Page type '{parent_type.tag}' declares unknown auto-child '{spec.type}'."
                )
            child = commands.create_page(child_type, child_type.name, parent.id, self._id_factory)
            child.status_revision_token = self._revision_factory()
            workspace.pages[child.id] = child
            parent.child_ids.append(child.id)
            children.append(child)
        return children

    @staticmethod
    def _resolve_ref(workspace: Workspace, page: Page, ref: RefCheck, ref_value: JSONValue,
                     command_name: str) -> None:
        """Enforce one cross-page ref: the referenced id must exist on the target page.

        A missing/None value is left to `apply_command`'s arg validation; a present-but-dangling
        id aborts here before anything is written. The value is not validated yet, and only a
        string can be an element id, so any other value references nothing and aborts the same
        way. Shared by the command-level check and the per-block one, so the rule and its message
        live once.
        """
        if ref_value is None:
            return
        target = workspace.pages.get(page.parent_id) if page.parent_id and ref.scope == "parent" else None
        candidates: list[dict[str, Any]] = (target.sections.get(ref.section, {}).get(ref.field, [])
                                            if target else [])
        if not isinstance(ref_value, str) or ref_value not in {element.get("id") for element in candidates}:
            where = f"{ref.scope} page's {ref.section}.{ref.field}"
            raise ValidationError(
                f"Command '{command_name}': '{ref.arg}={ref_value}' does not reference an " +
                f"existing element in the {where} - the commit is aborted."
            )

    @staticmethod
    def _check_ref(workspace: Workspace, page: Page, command: CommandSpec, args: dict[str, Any]) -> None:
        """Enforce a command's cross-page ref - a list add naming an element on the parent."""
        if isinstance(command, AddElementCommand) and command.ref_check is not None:
            Store._resolve_ref(workspace, page, command.ref_check,
                               args.get(command.ref_check.arg), command.name)

    @staticmethod
    def _check_block_refs(workspace: Workspace, page: Page, command: CommandSpec,
                          args: dict[str, Any]) -> None:
        """Enforce every cross-page ref carried inside a block argument.

        A block kind declares its own ref_check, because the referencing argument lives in the
        block rather than flat on the command. Covers the array add and - through a list add's
        block arguments - blocks created together with their element, which the command-level
        check could never see: it reads one scalar arg and cannot reach into an array entry.
        """
        for arg in command.args:
            if arg.content != BLOCK_ARRAY or arg.block_kinds is None:
                continue
            value: JSONValue = args.get(arg.name)
            for entry in value if isinstance(value, list) else []:
                if not isinstance(entry, dict):
                    continue                  # left for the grammar validation to reject
                block = next((block for block in arg.block_kinds
                              if block.kind == entry.get("kind")), None)
                if block is not None and block.ref_check is not None:
                    Store._resolve_ref(workspace, page, block.ref_check,
                                       entry.get(block.ref_check.arg), command.name)

    @staticmethod
    def _check_inline_refs(workspace: Workspace, command: CommandSpec, args: dict[str, Any]) -> None:
        """Enforce that every inline `{ref: pageId}` in the command's rich-text args exists.

        A `blocks`-field command carries its text as inline runs; a run may be a page reference
        `{ref: <pageId>}`. The run *grammar* is validated in the pure core, but a ref's *existence*
        is cross-page - so, like `_check_ref`, it is enforced here before anything is written. A
        dangling page-ref (referenced page absent from this workspace) aborts the whole commit. A
        ref to an archived page resolves: archived pages remain in `workspace.pages`.
        """
        for arg in command.args:
            if arg.content is None:
                continue
            for ref_id in collect_ref_ids(arg.content, args.get(arg.name), arg.block_kinds):
                if ref_id not in workspace.pages:
                    raise ValidationError(
                        f"Command '{command.name}': inline reference '{ref_id}' does not match " +
                        f"any page in this workspace - the commit is aborted."
                    )

    @staticmethod
    def _first_guard_failure(workspace: Workspace, page: Page, command: CommandSpec) -> str | None:
        """The message of the first cross-page guard `command` fails on `page`, or None if all pass.

        Checks the command's hold (looking up at `page`'s parent), then its child-state guards
        (looking down at `page`'s children), then its link guards (looking across at the pages
        `page` links to), then its parent-state guards (looking up at `page`'s parent) - the four
        below, in that order.
        """
        return (Store._hold_failure(workspace, page, command)
                or Store._child_guard_failure(workspace, page, command)
                or Store._link_guard_failure(workspace, page, command)
                or Store._parent_guard_failure(workspace, page, command))

    @staticmethod
    def _child_guard_failure(workspace: Workspace, page: Page, command: CommandSpec) -> str | None:
        """The message of the first CHILD-state guard `command` fails on `page`, or None.

        Looks DOWN at `page`'s children. A failure says other pages' work is unfinished; it does not
        make authoring on THIS page premature, so it never suppresses a field setter. Only live
        children count, and a page with no live child of the guarded type fails the guard.
        """
        if not isinstance(command, StatusTransitionCommand):
            return None
        for guard in command.guards:
            children = [child for child_id in page.child_ids
                        if (child := workspace.pages.get(child_id)) is not None
                        and child.type == guard.child_type and not child.archived]
            if not children:
                return f"{guard.message} (there is no '{guard.child_type}' child page)"
            for child in children:
                if guard.section is None or guard.field is None:
                    # page-status form: the child page's own status must be allowed
                    if child.status not in guard.allowed:
                        return (f"{guard.message} ('{child.id}' is '{child.status}')")
                    continue
                for element in child.sections.get(guard.section, {}).get(guard.field, []):
                    if element.get("status") not in guard.allowed:
                        return (f"{guard.message} ('{child.id}' has an item in "
                                f"status '{element.get('status')}')")
        return None

    @staticmethod
    def _link_guard_failure(workspace: Workspace, page: Page, command: CommandSpec) -> str | None:
        """The message of the first link guard `command` fails on `page`, or None.

        Looks across at the pages `page` links to. Like a child-guard failure it says work it waits
        on is not finished, and adding the link on this page clears it, so it never suppresses a
        field setter. Only a live target of the guarded type counts.
        """
        if not isinstance(command, StatusTransitionCommand):
            return None
        for guard in command.link_guards:
            targets = [workspace.pages.get(link["to"]) for link in page.links if link["role"] == guard.role]
            if not any(target is not None and target.type == guard.target_type and not target.archived
                       for target in targets):
                return (f"{guard.message} (there is no '{guard.role}' link to a live "
                        f"'{guard.target_type}' page)")
        return None

    @staticmethod
    def _parent_guard_failure(workspace: Workspace, page: Page, command: CommandSpec) -> str | None:
        """The message of the first PARENT-state guard `command` fails on `page`, or None.

        Looks UP at `page`'s parent. A failure holds this one transition and withholds nothing, like
        a child or link guard; a hold is what keeps a page waiting.
        """
        if not isinstance(command, StatusTransitionCommand):
            return None
        for parent_guard in command.parent_guards:
            parent = workspace.pages.get(page.parent_id) if page.parent_id else None
            # Only constrain a page that actually hangs under a parent of the guarded type; a page
            # with no parent, or a parent of another type, is unconstrained.
            if parent is None or parent.type != parent_guard.parent_type:
                continue
            if parent.status not in parent_guard.required_statuses:
                return f"{parent_guard.message} ('{parent.id}' is '{parent.status}')"
        return None

    @staticmethod
    def _hold_failure(workspace: Workspace, page: Page, command: CommandSpec) -> str | None:
        """The message of the first hold `command` fails on `page`, or None.

        Looks up at `page`'s parent like a parent guard, but a failure means the page is on hold in
        the status this transition leaves, so that status's fields are withheld too.
        """
        if not isinstance(command, StatusTransitionCommand):
            return None
        parent = workspace.pages.get(page.parent_id) if page.parent_id else None
        for hold in command.holds:
            if parent is None or parent.type != hold.parent_type:
                continue
            if parent.status not in hold.required_statuses:
                return f"{hold.message} ('{parent.id}' is '{parent.status}')"
        return None

    @staticmethod
    def _check_guards(workspace: Workspace, page: Page, command: CommandSpec) -> None:
        """Enforce a transition's child-state guards (e.g. `ship` needs all steps done)."""
        failure = Store._first_guard_failure(workspace, page, command)
        if failure is not None:
            raise IllegalCommandError(f"Cannot {command.name}: {failure}.")

    @staticmethod
    def _check_link(workspace: Workspace, workspace_id: str, page: Page, command: CommandSpec,
                    args: dict[str, Any]) -> None:
        """Cross-page precheck for the universal `addLink` command: validate the outgoing edge against
        the live workspace (and the working copy's links) before the pure core appends it, so it obeys
        exactly the same rules as the top-level `link` tool. A no-op for any other command."""
        if not isinstance(command, AddLinkCommand):
            return
        _ = Store._validate_link(workspace, workspace_id, page, args.get("toId"), args.get("role"))


# --- reads of a loaded workspace --------------------------------------------
# --- archive rules (pure) ---------------------------------------------------
def apply_archive_state(page: Page, at: str, *, archived: bool | None = None,
                        delete_scheduled: bool | None = None, kept: bool | None = None) -> None:
    """Set the given archive flags on `page`, leaving a flag passed as None as it was. Archiving a
    page that is not archived stamps archived_at with `at`; an already-archived page keeps its
    stamp, and unarchiving clears it. Calling off a deletion drops its countdown."""
    if archived is True and not page.archived:
        page.archived_at = at
    elif archived is False:
        page.archived_at = None
    if archived is not None:
        page.archived = archived
    if delete_scheduled is not None:
        page.delete_scheduled = delete_scheduled
        if not delete_scheduled:
            page.expires_at = None
    if kept is not None:
        page.kept = kept


def descendants(workspace: Workspace, page_id: str) -> set[str]:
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


def clear_descendant_deletions(workspace: Workspace, page_id: str) -> None:
    """Call off a deletion, and its countdown, on every page below `page_id`; the page itself is
    left as it is."""
    for descendant_id in descendants(workspace, page_id) - {page_id}:
        descendant = workspace.pages.get(descendant_id)
        if descendant is not None:
            descendant.delete_scheduled = False
            descendant.expires_at = None


def start_countdowns(workspace: Workspace, page_ids: Iterable[str], expires_at: str) -> None:
    """Start the deletion countdown of pages just set to delete: each one that is a root the sweep
    deletes gets `expires_at`, and a page beneath an archived page, which goes with its root, gets none."""
    state = archive_state(workspace)
    for page_id in page_ids:
        if state.is_root(page_id):
            workspace.pages[page_id].expires_at = expires_at


def refile_at_top_level(workspace: Workspace, page_id: str) -> None:
    """File a page last at the top level, out of every list that held it."""
    workspace.root_page_ids = [root_id for root_id in workspace.root_page_ids if root_id != page_id]
    for page in workspace.pages.values():
        if page_id in page.child_ids:
            page.child_ids = [child_id for child_id in page.child_ids if child_id != page_id]
    workspace.pages[page_id].parent_id = None
    workspace.root_page_ids.append(page_id)


def whole_archive_targets(workspace: Workspace, ids: Iterable[str]) -> list[str]:
    """Of `ids`, in first-seen order and without repeats, the roots Set whole archive to delete may
    set: an archive root that is not kept, not already set to delete and not a pinned auto-child, or
    a disconnected root that is not kept and not already set (it has no parent to be pinned to). A
    live page, a page beneath a root and an unknown id are dropped, so a stale request never reaches
    a page nobody saw listed."""
    state = archive_state(workspace)
    candidates = {page_id for page_id in state.archive_roots
                  if not (page := workspace.pages[page_id]).kept and not page.delete_scheduled
                  and not Store._is_pinned_child(workspace, page)}
    candidates |= {page_id for page_id in state.disconnected_roots
                   if not workspace.pages[page_id].kept and not workspace.pages[page_id].delete_scheduled}
    return [page_id for page_id in dict.fromkeys(ids) if page_id in candidates]


def get_page(workspace: Workspace, page_id: str) -> Page:
    page = workspace.get_page(page_id)
    if page is None:
        raise NotFoundError(f"Page '{page_id}' not found in workspace '{workspace.id}'.")
    return page


def tree(workspace: Workspace) -> dict[str, Any]:
    """An ordered outline of the live page tree - structure/metadata only, no body content.

    Only live pages are listed - archived pages, their subtrees and pages filed nowhere are always
    left out - and the rest keep their stored order. The web UI's archive listing is archive_tree.
    """
    live = archive_state(workspace).live

    def node(page_id: str) -> dict[str, Any] | None:
        if page_id not in live:
            return None
        page = workspace.pages[page_id]
        return {
            "id": page.id,
            "title": page.title,
            "type": page.type,
            "status": page.status,
            "children": [child for child in map(node, page.child_ids) if child is not None],
        }

    return {
        "workspaceId": workspace.id,
        "name": workspace.name,
        "nodes": [root for root in map(node, workspace.root_page_ids) if root is not None],
    }


def archive_tree(workspace: Workspace) -> dict[str, Any]:
    """The archive as a listing for the web UI: every root of archive_state with the pages beneath it.

    An archive root is listed with the pages beneath it (each a plain node, whatever its own flag)
    and an "archive" object saying when it was archived and what is set for it. A live toc is kept
    as context and dropped when nothing under it is archived. A live page that is no toc is never
    listed: what its children produce takes its place, so an archived page under a live brief sits
    under the nearest toc, or at the top level. The disconnected roots follow last, under a
    "Disconnected pages" node that is no page. Each page is visited once and a dangling id is
    skipped. Same top-level shape as tree().
    """
    state = archive_state(workspace)
    seen: set[str] = set()

    def pages(ids: list[str]) -> list[Page]:
        found: list[Page] = []
        for page_id in ids:
            page = workspace.pages.get(page_id)
            if page is not None and page_id not in seen:
                seen.add(page_id)
                found.append(page)
        return found

    def plain(page: Page, children: list[dict[str, Any]]) -> dict[str, Any]:
        return {"id": page.id, "title": page.title, "type": page.type, "status": page.status,
                "children": children}

    def whole(page: Page, root_id: str) -> dict[str, Any]:
        beneath = [child_id for child_id in page.child_ids if state.root_of.get(child_id) == root_id]
        return plain(page, [whole(child, root_id) for child in pages(beneath)])

    def root_node(page: Page, pinned: bool) -> dict[str, Any]:
        node = whole(page, page.id)
        node["archive"] = {"archivedAt": page.archived_at, "deleteScheduled": page.delete_scheduled,
                           "expiresAt": page.expires_at, "kept": page.kept, "pinned": pinned}
        return node

    def walk(ids: list[str]) -> list[dict[str, Any]]:
        nodes: list[dict[str, Any]] = []
        for page in pages(ids):
            if state.is_root(page.id):
                nodes.append(root_node(page, Store._is_pinned_child(workspace, page)))
            elif page.type == "toc":
                children = walk(page.child_ids)
                if children:
                    nodes.append(plain(page, children))
            else:
                nodes.extend(walk(page.child_ids))
        return nodes

    nodes = walk(workspace.root_page_ids)
    seen.update(state.disconnected_roots)
    # A disconnected root has no parent in the tree, so it is never pinned to one.
    disconnected = [root_node(workspace.pages[root_id], False) for root_id in state.disconnected_roots]
    if disconnected:
        nodes.append({"id": "disconnected", "title": "Disconnected pages", "type": "toc",
                      "status": "active", "disconnected": True, "children": disconnected})
    return {"workspaceId": workspace.id, "name": workspace.name, "nodes": nodes}


def ended_items(workspace: Workspace) -> int:
    """The Ended items the board view counts in the live listing and in the archive listing."""
    return board_counts(tree(workspace))[ENDED] + board_counts(archive_tree(workspace))[ENDED]


def delete_pages(workspace: Workspace, removed: Collection[str], newline: str) -> Deleted:
    """Delete `removed` from `workspace` in place and return what went: the pages that were there, the
    bytes they took in the workspace file, and the Ended items the board's count lost with them."""
    present = [page_id for page_id in dict.fromkeys(removed) if page_id in workspace.pages]
    if not present:
        return Deleted()
    size = sum(page_file_bytes(workspace.pages[page_id], newline) for page_id in present)
    ended_before = ended_items(workspace)
    cleanup.delete_subtree(workspace, present)
    return Deleted(len(present), size, ended_before - ended_items(workspace))


def in_archive(workspace: Workspace, page_id: str) -> bool:
    """Whether a page is out of the live tree - archived, beneath an archived page, or disconnected."""
    return not archive_state(workspace).is_live(page_id)


def outline(workspace: Workspace, page_id: str) -> dict[str, Any]:
    """A page's current status and section tree (key, name, order, field kinds) - structure,
    no body."""
    page = get_page(workspace, page_id)
    page_type = get_page_type(page.type)
    if page_type is None:
        raise PastaError(f"Page '{page_id}' has unregistered type '{page.type}'.")
    return {
        "pageId": page.id,
        "type": page.type,
        "title": page.title,
        "status": page.status,
        "sections": [
            {
                "key": section.key,
                "name": section.name,
                "order": order,
                "fields": [{"key": f.key, "kind": f.kind} for f in section.fields],
            }
            for order, section in enumerate(page_type.sections)
        ],
    }


def render_markdown(workspace: Workspace, page_id: str | None = None) -> str:
    """Render one page, or the whole (non-archived) workspace tree, to Markdown.

    The Markdown is never markdown-escaped and never carries web-only fixed text: it is what the
    renderPage tool returns.
    """
    if page_id is None:
        return render.render_tree(workspace)
    page = workspace.get_page(page_id)
    if page is None:
        raise NotFoundError(f"Page '{page_id}' not found in workspace '{workspace.id}'.")
    page_type = get_page_type(page.type)
    if page_type is None:
        raise PastaError(f"Page '{page_id}' has unregistered type '{page.type}'.")
    ref_context = render.build_ref_context(workspace)
    return render.render_page(page, page_type, ref_context=ref_context)


def search(workspace: Workspace, query: str, limit: int = 20) -> dict[str, Any]:
    """Rank live pages by a case-insensitive word-prefix match of `query`'s terms against
    their content. A page is live when the walk down from the top of the tree reaches it with no
    archived page on the way - the rule `tree` reads too, so the two agree on what exists, and an
    archived page, its descendants and a page filed nowhere are all left out. An `id:<token>` query
    instead resolves `token` against every page id - archived pages included, since an id you
    hold may since have been archived - and each hit's `archived` says it is not live."""
    query = query.strip()
    best: dict[str, dict[str, Any]] = {}
    live = archive_state(workspace).live

    def add(page: Page, score: int, snippet: str) -> None:
        prior = best.get(page.id)
        if prior is None or score > prior["score"]:
            best[page.id] = {"pageId": page.id, "title": page.title, "type": page.type,
                             "archived": page.id not in live, "score": score, "snippet": snippet}

    token = query[len(ID_QUERY_PREFIX):].strip().lower() \
        if query.lower().startswith(ID_QUERY_PREFIX) else ""
    if token:                                      # page-id resolution, archived included
        for page in workspace.pages.values():
            if token in page.id.lower():
                add(page, 10_001 if token == page.id.lower() else 10_000, f"id: {page.id}")
    else:
        terms = search_words(query)
        for page in workspace.pages.values():
            page_type = get_page_type(page.type)
            if page_type is None or not terms or page.id not in live:
                continue
            text = render.page_text(page, page_type)
            words = search_words(text)
            score = sum(1 for word in words for term in terms if word.startswith(term))
            if score:
                add(page, score, Store._snippet(text, terms))

    ranked = sorted(best.values(), key=lambda hit: -hit["score"])[: max(1, limit)]
    return {"workspaceId": workspace.id, "query": query, "hits": ranked}


def next_actions(workspace: Workspace, page_id: str | None = None, *,
                 trimmed: bool = False) -> dict[str, Any]:
    """Partition the model-declared edges over a subtree (or the whole workspace) into
    `do` (agent edges to drive now), `available` (commands to use when the work calls for them),
    `blocked` (agent transitions with the unmet precondition to fix), `humanGates` (sign-off
    transitions - stop), and `attention` (items awaiting a human).

    Every edge carries a singular `command`, so the lists read alike. `do` holds the agent
    transitions legal now (`edge='transition'`) and the setters of the still-empty fields a
    transition out of the current status requires (`edge='field'`, with the field's instruction).
    `available` holds the other commands on fields, including those setters once their field
    holds content; `commands.field_command_edges` splits the two. A page on hold contributes to
    neither.

    `trimmed` is for a write that did not move its page to a new status: the `available` list and
    the focused page's guidance keys are left out."""
    do: list[dict[str, Any]] = []
    available: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    human_gates: list[dict[str, Any]] = []
    attention: list[dict[str, Any]] = []

    for page in Store._subtree_pages(workspace, page_id):
        if page.archived:
            continue
        page_type = get_page_type(page.type)
        if page_type is None:
            continue
        allowed = fsm.allowed_events(page_type.fsm, page.status)
        legal = commands.legal_commands(page, page_type)
        setters = commands.legal_field_setters(page_type, legal)
        # Events whose hold fails: any one puts the page on hold in this status.
        held: set[str] = set()
        for command in page_type.commands:
            if not isinstance(command, StatusTransitionCommand):
                continue
            if command.event not in allowed:
                continue                        # not available from the current status
            hold_reason = Store._hold_failure(workspace, page, command)
            if hold_reason is not None:
                held.add(command.event)
            # Same order as _first_guard_failure: hold, then child, link and parent guards.
            guard_reason = (hold_reason or Store._child_guard_failure(workspace, page, command)
                            or Store._link_guard_failure(workspace, page, command)
                            or Store._parent_guard_failure(workspace, page, command))
            if command.agency == "human":
                edge = {"pageId": page.id, "pageType": page.type, "command": command.name,
                        "statusRevisionToken": page.status_revision_token}
                if guard_reason:
                    edge["blockedReason"] = guard_reason
                human_gates.append(edge)
            elif legal.get(command.name) and guard_reason is None:
                do.append({"pageId": page.id, "pageType": page.type,
                           "edge": "transition", "command": command.name,
                           "statusRevisionToken": page.status_revision_token})
            else:
                unmet = commands.unmet_requirements(page, command)
                if hold_reason is not None:
                    # A failing hold outranks unmet content: while the page is on hold the content
                    # is not the fix, and its setters are absent from `do`.
                    reason = hold_reason
                elif unmet:
                    reason = commands.requires_reason(unmet, setters)
                else:
                    reason = guard_reason or "blocked"
                blocked.append({"pageId": page.id, "pageType": page.type,
                                "command": command.name, "reason": reason,
                                "statusRevisionToken": page.status_revision_token})
        # A page on hold offers nothing in its status; its held transition is listed as blocked
        # above, and its other transitions as their own legality and guards decide.
        if not held:
            field_do, field_available = commands.field_command_edges(page, page_type)
            do.extend(field_do)
            if not trimmed:
                available.extend(field_available)
        attention.extend(Store._page_attention(page, page_type))

    result: dict[str, Any] = {"do": do}
    if not trimmed:
        result["available"] = available
    result.update({"blocked": blocked, "humanGates": human_gates, "attention": attention})
    # Guidance for the focused page: its stage guidance for the current status, and any
    # configured guidance texts for that status. A whole-workspace roll-up has no focused page.
    if page_id is not None and not trimmed:
        focus = workspace.get_page(page_id)
        if focus is not None and not focus.archived:
            focus_type = get_page_type(focus.type)
            if focus_type is not None:
                guidance = status_guidance(focus_type.fsm, focus.status)
                if guidance is not None:
                    result["guidance"] = PAGE_STATUS_GUIDANCE + guidance
                result.update(workspace_guidance(
                    focus_type, focus.status, workspace.guidance_config))
    return result


def attention(workspace: Workspace) -> dict[str, Any]:
    """Workspace-wide scan for element instances awaiting a human (escalated open questions)."""
    items: list[dict[str, Any]] = []
    for page in workspace.pages.values():
        if page.archived:
            continue
        page_type = get_page_type(page.type)
        if page_type is not None:
            items.extend(Store._page_attention(page, page_type))
    return {"workspaceId": workspace.id, "attention": items}


def get_workspace_guidance(workspace: Workspace) -> dict[str, Any]:
    """Every workspace guidance field with its stored text."""
    return {"workspaceId": workspace.id,
            **workspace_guidance_overview(workspace_guidance_fields(), workspace.guidance_config)}
