"""Integration tests for the deleted tallies a workspace keeps (src.store, src.serialize): what a page
takes in the workspace file, what cleanup's deletions add, and the backfill from the backups.

Workspaces are built from Page objects and written with the store's own writer where the bytes on disk
matter, because a toc cannot be created through the store in test mode and the file is what is measured.
"""

import json
import os
from datetime import datetime, timezone

from src import store
from src.model import Deleted, Page, Workspace
from src.serialize import page_file_bytes, page_to_dict
from src.store import Store


def _flow(page_id, status, *, parent=None, archived=False, title=None):
    return Page(id=page_id, type="test-flow", title=title or page_id, status=status, parent_id=parent,
                archived=archived)


def _write(store, workspace):
    path = store.root / f"{workspace.id.replace(':', '_')}.json"
    store._write_file(path, workspace)
    return path


def test_a_page_takes_exactly_its_page_file_bytes_in_the_written_file(tmp_path):
    store = Store(tmp_path)
    pages = [_flow("test-flow:a", "draft"), _flow("test-flow:b", "open", title="Grüße ✓ – non-ASCII"),
             _flow("test-flow:c", "closed")]
    for removed in ("test-flow:b", "test-flow:a"):
        workspace = Workspace(id="ws:bytes", name="Bytes", root_page_ids=[page.id for page in pages],
                              pages={page.id: page.copy() for page in pages})
        path = _write(store, workspace)
        before = path.stat().st_size
        page = workspace.pages.pop(removed)                  # the entry alone, nothing else changed
        _write(store, workspace)
        assert before - path.stat().st_size == page_file_bytes(page, os.linesep)


def _change(page_id, status, *, archived=False):
    """A production simple-change page (draft is To do, open In progress, closed Ended): the archive
    listing resolves a toc's type, so a test with a toc runs in production_mode."""
    return Page(id=page_id, type="simple-change", title=page_id, status=status, archived=archived)


def _features(*children):
    """A workspace whose one root is a Features toc holding `children` directly."""
    toc = Page(id="toc:f", type="toc", title="Features", status="active",
               child_ids=[child.id for child in children])
    pages = {toc.id: toc}
    for child in children:
        child.parent_id = toc.id
        pages[child.id] = child
    return Workspace(id="ws:f", name="F", root_page_ids=[toc.id], pages=pages)


def test_ended_items_counts_the_live_and_the_archived_ended_items_the_board_shows(production_mode):
    workspace = _features(_change("simple-change:done", "closed"), _change("simple-change:old", "closed", archived=True),
                          _change("simple-change:busy", "open"), _change("simple-change:new", "draft", archived=True))
    assert store.ended_items(workspace) == 2


def test_delete_pages_removes_them_and_says_what_went(production_mode):
    old = _change("simple-change:old", "closed", archived=True)
    workspace = _features(_change("simple-change:done", "closed"), old, _change("simple-change:busy", "open"))
    size = page_file_bytes(old, "\n")

    gone = store.delete_pages(workspace, ["simple-change:old"], "\n")

    assert gone == Deleted(1, size, 1)
    assert "simple-change:old" not in workspace.pages
    assert workspace.pages["toc:f"].child_ids == ["simple-change:done", "simple-change:busy"]


def test_delete_pages_ignores_an_id_it_does_not_hold(production_mode):
    workspace = _features(_change("simple-change:done", "closed"))
    assert store.delete_pages(workspace, ["simple-change:nope"], "\n") == Deleted()
    assert list(workspace.pages) == ["toc:f", "simple-change:done"]


def test_history_deleted_sums_what_each_snapshot_lost_to_the_next(production_mode):
    def snapshot(*kept):
        pages = {"a": _change("simple-change:a", "closed", archived=True),
                 "b": _change("simple-change:b", "draft", archived=True),
                 "c": _change("simple-change:c", "open"), "d": _change("simple-change:d", "open")}
        return _features(*(pages[key] for key in kept))
    first, second, live = snapshot("a", "b", "c", "d"), snapshot("c", "d"), snapshot("c")
    expected_bytes = sum(page_file_bytes(first.pages[page_id], "\n")
                         for page_id in ("simple-change:a", "simple-change:b"))
    expected_bytes += page_file_bytes(second.pages["simple-change:d"], "\n")

    assert store.history_deleted([first, second, live], "\n") == Deleted(3, expected_bytes, 1)
    assert store.history_deleted([live], "\n") == Deleted()
    assert store.history_deleted([], "\n") == Deleted()


# --- the store's writes keep the tallies ------------------------------------

NOW = datetime(2026, 11, 30, 13, 0, tzinfo=timezone.utc)
PAST = "2026-11-29T12:00:00+00:00"


def test_a_created_workspace_starts_with_nothing_deleted(tmp_path):
    created = Store(tmp_path).create_workspace("Fresh")
    assert Store(tmp_path).load_workspace(created.id).deleted == Deleted()


def _swept(tmp_path, deleted, expires_at):
    """Write a workspace holding an archived closed item set to delete, sweep it, and return the
    stored workspace before the sweep and after it."""
    store = Store(tmp_path)
    doomed = _change("simple-change:old", "closed", archived=True)
    doomed.delete_scheduled, doomed.expires_at = True, expires_at
    workspace = _features(_change("simple-change:busy", "open"), doomed)
    workspace.id, workspace.deleted = "ws:sweep", deleted
    _write(store, workspace)
    before = store.load_workspace("ws:sweep")
    store.cleanup_workspace("ws:sweep", NOW)
    return before, store.load_workspace("ws:sweep")


def test_cleanup_adds_what_it_prunes_to_the_tallies(tmp_path, production_mode):
    before, after = _swept(tmp_path, Deleted(1, 10, 0), PAST)
    pruned = page_file_bytes(before.pages["simple-change:old"], os.linesep)
    assert "simple-change:old" not in after.pages
    assert after.deleted == Deleted(1, 10, 0).plus(Deleted(1, pruned, 1))


def test_cleanup_leaves_a_workspace_without_tallies_to_the_backfill(tmp_path, production_mode):
    _before, after = _swept(tmp_path, None, PAST)
    assert "simple-change:old" not in after.pages and after.deleted is None


def test_a_sweep_that_only_stamps_changes_no_tally(tmp_path, production_mode):
    _before, after = _swept(tmp_path, Deleted(1, 10, 0), None)
    assert after.pages["simple-change:old"].expires_at is not None
    assert after.deleted == Deleted(1, 10, 0)


def test_a_crlf_file_adds_one_byte_per_line_of_the_entry():
    page = _flow("test-flow:a", "draft")
    # The entry's lines are the page object's own, each ended by a break (the last by the separator).
    lines = json.dumps(page_to_dict(page), indent=2).count("\n") + 1
    assert page_file_bytes(page, "\r\n") - page_file_bytes(page, "\n") == lines
