"""Integration tests for the store's activity log: the per-workspace `.activity.jsonl`, what reads it
back, what keeps it to the last day, and which writes record the links and refs they added."""

import logging
import time
from datetime import datetime, timezone

import pytest

from src.activity_log import to_jsonl
from src.errors import ValidationError
from src.store import Store
from src import store


@pytest.fixture
def STORE(tmp_path):
    return Store(tmp_path)


def _entry(hours_ago: float, tool: str = "getPage") -> dict:
    at = datetime.fromtimestamp(time.time() - hours_ago * 3600, timezone.utc).isoformat()
    return {"at": at, "kind": "call", "pageId": "p", "tool": tool, "write": False, "bytes": 1}


def test_appended_entries_read_back_in_order(STORE):
    workspace = STORE.create_workspace("demo")
    first, second = _entry(0.1, "getPage"), _entry(0, "tree")
    STORE.append_activity(workspace.id, [first])
    STORE.append_activity(workspace.id, [second])
    assert STORE.read_activity(workspace.id) == [first, second]


def test_a_workspace_without_activity_reads_none(STORE):
    assert STORE.read_activity(STORE.create_workspace("demo").id) == []


def test_the_activity_file_is_not_listed_as_a_workspace(STORE, tmp_path):
    workspace = STORE.create_workspace("demo")
    STORE.append_activity(workspace.id, [_entry(0)])
    assert STORE.activity_path(workspace.id) == tmp_path / f"{workspace.id.replace(':', '_')}.activity.jsonl"
    assert [entry["id"] for entry in STORE.list_workspaces()] == [workspace.id]


def test_an_append_rewrites_the_file_once_its_oldest_line_is_an_hour_past_the_window(STORE):
    workspace = STORE.create_workspace("demo")
    stale, fresh = _entry(26), _entry(0)
    STORE.activity_path(workspace.id).write_text(to_jsonl([stale]), encoding="utf-8")
    STORE.append_activity(workspace.id, [fresh])
    assert STORE.read_activity(workspace.id) == [fresh]


def test_an_append_leaves_lines_just_past_the_window_on_disk(STORE):
    workspace = STORE.create_workspace("demo")
    recent_past, fresh = _entry(24.5), _entry(0)
    STORE.activity_path(workspace.id).write_text(to_jsonl([recent_past]), encoding="utf-8")
    STORE.append_activity(workspace.id, [fresh])
    assert STORE.read_activity(workspace.id) == [recent_past, fresh]


def test_prune_drops_every_line_older_than_the_window(STORE):
    workspace = STORE.create_workspace("demo")
    old, fresh = _entry(24.5), _entry(1)
    STORE.activity_path(workspace.id).write_text(to_jsonl([old, fresh]), encoding="utf-8")
    STORE.prune_activity(workspace.id, time.time())
    assert STORE.read_activity(workspace.id) == [fresh]


def test_prune_of_a_workspace_without_activity_writes_nothing(STORE):
    workspace = STORE.create_workspace("demo")
    STORE.prune_activity(workspace.id, time.time())
    assert not STORE.activity_path(workspace.id).exists()


def test_an_activity_log_that_cannot_be_written_never_raises(STORE, caplog):
    workspace = STORE.create_workspace("demo")
    STORE.activity_path(workspace.id).mkdir()           # a directory where the file should be
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        STORE.append_activity(workspace.id, [_entry(0)])
        STORE.prune_activity(workspace.id, time.time())
    assert "could not append to the" in caplog.text and "could not prune the" in caplog.text


def _mutate(STORE, workspace_id, page_id, commands):
    token = store.get_page(STORE.load_workspace(workspace_id), page_id).status_revision_token
    stamped = [{**command, "args": {"statusRevisionToken": token, **(command.get("args") or {})}}
               for command in commands]
    return STORE.mutate_page_batch(workspace_id, page_id, stamped)


def _ref_paragraph(target_id: str) -> dict:
    return {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": ["see ", {"ref": target_id}]}]}}


def _added(STORE, workspace_id):
    return [(entry["kind"], entry["pageId"], entry["to"]) for entry in STORE.read_activity(workspace_id)]


def test_a_batch_records_the_link_and_ref_it_newly_added_at_its_save_instant(STORE):
    workspace = STORE.create_workspace("demo")
    target = STORE.create_page(workspace.id, "test-fields", "Target").page
    doc = STORE.create_page(workspace.id, "test-blocks", "Doc").page
    _mutate(STORE, workspace.id, doc.id, [{"command": "addLink", "args": {"toId": target.id, "role": "relates-to"}},
                                          _ref_paragraph(target.id)])
    assert _added(STORE, workspace.id) == [("link", doc.id, target.id), ("ref", doc.id, target.id)]
    saved_at = STORE.load_workspace(workspace.id).updated_at
    assert {entry["at"] for entry in STORE.read_activity(workspace.id)} == {saved_at}


def test_mentioning_a_page_again_records_nothing_more(STORE):
    workspace = STORE.create_workspace("demo")
    target = STORE.create_page(workspace.id, "test-fields", "Target").page
    doc = STORE.create_page(workspace.id, "test-blocks", "Doc").page
    _mutate(STORE, workspace.id, doc.id, [_ref_paragraph(target.id)])
    _mutate(STORE, workspace.id, doc.id, [_ref_paragraph(target.id)])
    assert _added(STORE, workspace.id) == [("ref", doc.id, target.id)]


def test_a_rejected_batch_records_nothing(STORE):
    workspace = STORE.create_workspace("demo")
    target = STORE.create_page(workspace.id, "test-fields", "Target").page
    doc = STORE.create_page(workspace.id, "test-blocks", "Doc").page
    with pytest.raises(ValidationError):
        _mutate(STORE, workspace.id, doc.id, [_ref_paragraph(target.id), _ref_paragraph("test-fields:nope")])
    assert STORE.read_activity(workspace.id) == []


def test_the_link_tool_path_records_its_link(STORE):
    workspace = STORE.create_workspace("demo")
    source = STORE.create_page(workspace.id, "test-fields", "Source").page
    target = STORE.create_page(workspace.id, "test-fields", "Target").page
    STORE.link_page(workspace.id, source.id, target.id, "depends-on")
    [entry] = STORE.read_activity(workspace.id)
    assert (entry["kind"], entry["pageId"], entry["to"], entry["role"]) == ("link", source.id, target.id, "depends-on")


def test_creating_renaming_and_unlinking_record_nothing(STORE):
    workspace = STORE.create_workspace("demo")
    source = STORE.create_page(workspace.id, "test-fields", "Source").page
    target = STORE.create_page(workspace.id, "test-fields", "Target").page
    STORE.link_page(workspace.id, source.id, target.id, "depends-on")
    STORE.unlink_page(workspace.id, source.id, target.id, "depends-on")
    STORE.rename_page(workspace.id, source.id, "Renamed")
    assert [entry["kind"] for entry in STORE.read_activity(workspace.id)] == ["link"]
