"""Integration tests for the deleted tallies a workspace keeps (src.store, src.serialize): what a page
takes in the workspace file, what cleanup's deletions add, and the backfill from the backups.

Workspaces are built from Page objects and written with the store's own writer where the bytes on disk
matter, because a toc cannot be created through the store in test mode and the file is what is measured.
"""

import json
import os

from src.model import Page, Workspace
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


def test_a_crlf_file_adds_one_byte_per_line_of_the_entry():
    page = _flow("test-flow:a", "draft")
    # The entry's lines are the page object's own, each ended by a break (the last by the separator).
    lines = json.dumps(page_to_dict(page), indent=2).count("\n") + 1
    assert page_file_bytes(page, "\r\n") - page_file_bytes(page, "\n") == lines
