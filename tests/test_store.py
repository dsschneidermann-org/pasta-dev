"""Integration tests for the stateful storage shell (src.store).

These exercise real files: persistence across reload, atomic writes, and - importantly -
that the per-workspace lock prevents lost updates under concurrent writers.

The store is page-type-agnostic (it routes everything through get_page_type), so these use the
hand-authored fixtures (src.testtypes) rather than production types: test-fields as a generic
content page, test-flow as a simple leaf, test-blocks for inline-run refs, and the
test-lifecycle/test-child family for auto-children, cross-page refs, guards, and pinning.
"""

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.serialize import workspace_from_dict, workspace_to_dict
from src.describe import describe_mutations
from src.model import Page, Workspace
from src.pagetypes._registry import get_page_type
from src.errors import (
    ConflictError,
    PastaError,
    IllegalCommandError,
    NotFoundError,
    ValidationError,
)
from src.store import Store
from src import store


def _child(result, page_type):
    """The auto-created child page of a given type from a create_page result."""
    return next(child for child in result.children if child.type == page_type)


@pytest.fixture
def STORE(tmp_path):
    return Store(tmp_path)


def _mutate(STORE, workspace_id, page_id, commands):
    """Run a batch presenting the page's current status_revision_token on each command - the ordinary
    single-batch caller pattern (read the token, then write against it). A batch that transitions
    mid-sequence is deliberately not expressible this way: the transition regenerates the token, so
    a later command's stamp is stale - such tests present tokens explicitly instead."""
    token = store.get_page(STORE.load_workspace(workspace_id), page_id).status_revision_token
    stamped = [{**command, "args": {"statusRevisionToken": token, **(command.get("args") or {})}}
               for command in commands]
    return STORE.mutate_page_batch(workspace_id, page_id, stamped)


def _closed_flow_child(STORE, workspace_id, parent_id):
    """A non-pinned test-flow child of `parent_id`, taken to `closed` - what the test-lifecycle
    ship guard over its test-flow children accepts."""
    flow = STORE.create_page(workspace_id, "test-flow", "Change", parent_id=parent_id).page
    _mutate(STORE, workspace_id, flow.id, [{"command": "open"}])
    _mutate(STORE, workspace_id, flow.id, [
        {"command": "close", "args": {"sha": "abc123", "message": "Ship it"}}])
    return flow


def test_create_and_list_workspace(STORE):
    workspace = STORE.create_workspace("demo")
    assert workspace.id.startswith("ws:")
    listed = STORE.list_workspaces()
    assert [w["name"] for w in listed] == ["demo"]
    assert listed[0]["id"] == workspace.id


def test_create_page_persists_across_reload(STORE, tmp_path):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page

    # A brand-new Store over the same directory must see the page (it's on disk).
    reopened = Store(tmp_path)
    fetched = store.get_page(reopened.load_workspace(workspace.id), page.id)
    assert fetched.title == "Page title"
    assert fetched.status == "active"

    tree = store.tree(reopened.load_workspace(workspace.id))
    assert tree["nodes"][0]["id"] == page.id


def test_mutate_persists(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-flow", "A change").page
    _mutate(STORE, workspace.id, page.id, [
        {"command": "setSummary", "args": {"text": "The body."}}
    ])
    _mutate(STORE, workspace.id, page.id, [
        {"command": "open"}
    ])

    fetched = store.get_page(STORE.load_workspace(workspace.id), page.id)
    assert fetched.sections["summary"]["body"] == "The body."
    assert fetched.status == "open"


def test_create_page_returns_the_workspace_it_saved(STORE):
    workspace_id = STORE.create_workspace("demo").id
    result = STORE.create_page(workspace_id, "test-lifecycle", "Feature")
    assert result.workspace.pages[result.page.id] is result.page
    assert result.children and all(result.workspace.pages[child.id] is child for child in result.children)
    assert workspace_to_dict(result.workspace) == workspace_to_dict(STORE.load_workspace(workspace_id))


def test_mutate_page_batch_returns_the_workspace_it_saved(STORE):
    workspace_id = STORE.create_workspace("demo").id
    page = STORE.create_page(workspace_id, "test-fields", "Page title").page
    result = STORE.mutate_page_batch(workspace_id, page.id, [
        {"command": "setBody", "args": {"statusRevisionToken": page.status_revision_token, "text": "The body."}}])
    assert result.workspace.pages[page.id] is result.page
    assert result.workspace.pages[page.id].sections["basics"]["body"] == "The body."
    assert workspace_to_dict(result.workspace) == workspace_to_dict(STORE.load_workspace(workspace_id))


def test_child_page_and_tree(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-flow", "A change", parent_id=parent.id).page
    tree = store.tree(STORE.load_workspace(workspace.id))
    assert tree["nodes"][0]["id"] == parent.id
    assert tree["nodes"][0]["children"][0]["id"] == child.id


def test_the_reads_project_a_loaded_workspace_without_opening_its_file(STORE):
    workspace_id = STORE.create_workspace("demo").id
    page = STORE.create_page(workspace_id, "test-fields", "Lantern notes").page
    workspace = STORE.load_workspace(workspace_id)
    STORE._path_for(workspace_id).unlink()   # a read that opened the file would raise NotFoundError now

    assert store.get_page(workspace, page.id).title == "Lantern notes"
    assert store.tree(workspace)["nodes"][0]["id"] == page.id
    assert store.outline(workspace, page.id)["pageId"] == page.id
    assert "Lantern notes" in store.render_markdown(workspace, page.id)
    assert "Lantern notes" in store.render_markdown(workspace)
    assert [hit["pageId"] for hit in store.search(workspace, "lantern")["hits"]] == [page.id]
    assert {"do", "blocked", "humanGates", "attention"} <= set(store.next_actions(workspace, page.id))
    assert store.attention(workspace) == {"workspaceId": workspace_id, "attention": []}
    assert store.get_workspace_guidance(workspace)["workspaceId"] == workspace_id
    with pytest.raises(NotFoundError, match=f"Page 'test-fields:missing' not found in workspace '{workspace_id}'"):
        store.get_page(workspace, "test-fields:missing")


def test_duplicate_sibling_title_allowed(STORE):
    # Sibling titles are not reserved: two siblings may share a title (a title is a label, not an id).
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "Same").page
    b = STORE.create_page(workspace.id, "test-flow", "Same").page
    assert a.id != b.id
    titles = [store.get_page(STORE.load_workspace(workspace.id), pid).title
              for pid in STORE.load_workspace(workspace.id).root_page_ids]
    assert titles == ["Same", "Same"]


def test_unknown_type_and_missing_ids(STORE):
    workspace = STORE.create_workspace("demo")
    with pytest.raises(ValidationError):
        STORE.create_page(workspace.id, "nonexistent-type", "x")
    with pytest.raises(NotFoundError):
        store.get_page(STORE.load_workspace(workspace.id), "test-fields:missing")
    with pytest.raises(NotFoundError):
        STORE.load_workspace("ws:missing")


def test_no_temp_files_left_after_writes(STORE, tmp_path):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page
    _mutate(STORE, workspace.id, page.id, [
        {"command": "setBody", "args": {"text": "x"}}
    ])
    leftovers = [p.name for p in tmp_path.iterdir() if ".tmp-" in p.name]
    assert leftovers == [], f"atomic write left temp files: {leftovers}"


def test_a_write_on_a_full_disk_fails_with_a_readable_error_and_saves_nothing(STORE, tmp_path, disk_full):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page
    path = tmp_path / f"{workspace.id.replace(':', '_')}.json"
    saved = path.read_bytes()
    disk_full()
    with pytest.raises(PastaError) as raised:
        _mutate(STORE, workspace.id, page.id, [{"command": "setBody", "args": {"text": "x"}}])
    assert str(raised.value) == (
        f"Could not save workspace '{workspace.id}' to {path}: No space left on device. "
        "Nothing was saved. Free some disk space and retry.")
    assert path.read_bytes() == saved
    assert [p.name for p in tmp_path.iterdir() if ".tmp-" in p.name] == []


def test_creating_a_workspace_on_a_full_disk_fails_with_a_readable_error_and_leaves_no_file(
        STORE, tmp_path, disk_full):
    disk_full()
    with pytest.raises(PastaError, match=r"^Could not save workspace 'ws:[^']+' to .+: No space left on device\. "
                                         r"Nothing was saved\. Free some disk space and retry\.$"):
        STORE.create_workspace("demo")
    assert list(tmp_path.iterdir()) == []


def test_lifecycle_auto_creates_children(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    assert sorted(child.type for child in result.children) == ["test-child"]
    # It is pinned into the tree under the parent.
    root = store.tree(STORE.load_workspace(workspace.id))["nodes"][0]
    assert {child["type"] for child in root["children"]} == {"test-child"}


def test_add_decision_ref_integrity(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    parent, child = result.page, _child(result, "test-child")
    # A decision referencing a non-existent question aborts the commit.
    with pytest.raises(ValidationError):
        _mutate(STORE, workspace.id, child.id, [
            {"command": "addDecisions", "args": {"blocks": [{"kind": "decision", "questionId": "nope", "text": "x"}]}}
        ])
    # Mint the question on the parent, then the same decision resolves.
    asked_created = _mutate(STORE, workspace.id, parent.id, [
        {"command": "askQuestion", "args": {"text": "contrast?"}}
    ]).created_ids
    result = _mutate(STORE, workspace.id, child.id, [
        {"command": "addDecisions", "args": {"blocks": [{"kind": "decision", "questionId": asked_created[0], "text": "WCAG AA"}]}}
    ]).page
    assert result.sections["decisions"]["body"][0]["questionId"] == asked_created[0]


@pytest.mark.parametrize("text", [5, ["x"], {"a": 1}])
def test_a_block_text_arg_of_the_wrong_type_is_rejected_not_stored(STORE, text):
    """A block's plain-text arg is type-checked like the same arg on a command, so a value that is
    not a string aborts the batch instead of being written."""
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    parent, child = result.page, _child(result, "test-child")
    asked = _mutate(STORE, workspace.id, parent.id, [
        {"command": "askQuestion", "args": {"text": "contrast?"}}
    ]).created_ids
    with pytest.raises(ValidationError, match="must be of type 'string'"):
        _mutate(STORE, workspace.id, child.id, [
            {"command": "addDecisions", "args": {"blocks": [
                {"kind": "decision", "questionId": asked[0], "text": text}]}}
        ])
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).sections["decisions"]["body"] == []


def test_list_add_ref_check_rejects_a_dangling_parent_reference(STORE):
    """The ref check is kind-agnostic: a list add carries it as the blocks addDecision above does,
    so a dangling id aborts the whole batch before anything is written."""
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    parent, child = result.page, _child(result, "test-child")
    with pytest.raises(ValidationError, match="does not reference an existing element"):
        _mutate(STORE, workspace.id, child.id, [
            {"command": "addNote", "args": {"questionId": "nope", "text": "x"}}
        ])
    # All-or-nothing: the rejected batch wrote nothing.
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).sections["notes"]["items"] == []
    # Mint the question on the parent, then the same note resolves.
    asked_created = _mutate(STORE, workspace.id, parent.id, [
        {"command": "askQuestion", "args": {"text": "contrast?"}}
    ]).created_ids
    noted = _mutate(STORE, workspace.id, child.id, [
        {"command": "addNote", "args": {"questionId": asked_created[0], "text": "checked at AA"}}
    ]).page
    assert len(noted.sections["notes"]["items"]) == 1
    assert noted.sections["notes"]["items"][0]["questionId"] == asked_created[0]


@pytest.mark.parametrize("command", [
    {"command": "addNote", "args": {"questionId": ["x"], "text": "x"}},
    {"command": "addNote", "args": {"questionId": {"a": 1}, "text": "x"}},
    {"command": "addDecisions", "args": {"blocks": [
        {"kind": "decision", "questionId": ["x"], "text": "x"}]}},
])
def test_a_ref_argument_that_is_not_an_id_is_rejected_not_crashed(STORE, command):
    """The ref check reads its argument before it is validated, so an array or object where an id
    belongs must be rejected as a reference to nothing rather than crash the check."""
    workspace = STORE.create_workspace("demo")
    child = _child(STORE.create_page(workspace.id, "test-lifecycle", "Dark mode"), "test-child")
    with pytest.raises(ValidationError, match="does not reference an existing element"):
        _mutate(STORE, workspace.id, child.id, [command])
    page = store.get_page(STORE.load_workspace(workspace.id), child.id)
    assert page.sections["notes"]["items"] == []
    assert page.sections["decisions"]["body"] == []


def test_inline_ref_integrity_mutate_page(STORE):
    workspace = STORE.create_workspace("demo")
    target = STORE.create_page(workspace.id, "test-fields", "Target").page
    doc = STORE.create_page(workspace.id, "test-blocks", "Doc").page
    # A dangling inline page-ref aborts the commit and writes nothing.
    with pytest.raises(ValidationError):
        _mutate(STORE, workspace.id, doc.id, [
            {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": ["see ", {"ref": "test-fields:nope"}]}]}}
        ])
    assert store.get_page(STORE.load_workspace(workspace.id), doc.id).sections["body"]["body"] == []
    # A ref to an existing page is accepted and stored verbatim.
    _mutate(STORE, workspace.id, doc.id, [
        {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": [{"ref": target.id}]}]}}
    ])
    assert store.get_page(STORE.load_workspace(workspace.id), doc.id).sections["body"]["body"][0]["inlines"] == [{"ref": target.id}]
    # A self-ref (the page referencing itself) resolves.
    _mutate(STORE, workspace.id, doc.id, [
        {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": [{"ref": doc.id}]}]}}
    ])
    # A ref to an archived page still resolves - archived pages remain in the workspace.
    STORE.archive_page(workspace.id, target.id)
    _mutate(STORE, workspace.id, doc.id, [
        {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": [{"ref": target.id}]}]}}
    ])
    assert len(store.get_page(STORE.load_workspace(workspace.id), doc.id).sections["body"]["body"]) == 3


def test_inline_ref_integrity_batch_all_or_nothing(STORE):
    workspace = STORE.create_workspace("demo")
    target = STORE.create_page(workspace.id, "test-fields", "Target").page
    doc = STORE.create_page(workspace.id, "test-blocks", "Doc").page
    # A dangling ref anywhere in the batch aborts the whole batch - nothing commits.
    with pytest.raises(ValidationError):
        _mutate(STORE, workspace.id, doc.id, [
            {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": [{"ref": target.id}]}]}},
            {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": [{"ref": "test-fields:nope"}]}]}},
        ])
    assert store.get_page(STORE.load_workspace(workspace.id), doc.id).sections["body"]["body"] == []
    # An all-valid batch commits every command.
    _mutate(STORE, workspace.id, doc.id, [
        {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": [{"ref": target.id}]}]}},
        {"command": "addBody", "args": {"blocks": [{"kind": "heading", "level": 2, "inlines": ["ok ", {"ref": target.id}]}]}},
    ])
    assert len(store.get_page(STORE.load_workspace(workspace.id), doc.id).sections["body"]["body"]) == 2


def test_render_markdown_resolves_ref_title(STORE):
    workspace = STORE.create_workspace("demo")
    target = STORE.create_page(workspace.id, "test-fields", "Page title").page
    doc = STORE.create_page(workspace.id, "test-blocks", "Doc").page
    _mutate(STORE, workspace.id, doc.id, [
        {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": ["see ", {"ref": target.id}]}]}}
    ])
    # render_markdown resolves the ref to the target title and the real page route.
    md = store.render_markdown(STORE.load_workspace(workspace.id), doc.id)
    assert f"[Page title](/{workspace.id}/page/{target.id})" in md


def test_ship_guard_blocks_until_child_complete(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    parent = result.page
    child = _child(result, "test-child")

    # The child's markReady is parent-gated, so take the parent to `planning` first. Then author the
    # child's step + check (structural, draft-only) and mark it ready - a ready child is what the
    # beginImplementation page-status guard requires before building.
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "A dark theme."}},
        {"command": "beginPlanning"},
    ])
    step_created = _mutate(STORE, workspace.id, child.id, [
        {"command": "addStep", "args": {"text": "build"}}
    ]).created_ids
    check_created = _mutate(STORE, workspace.id, child.id, [
        {"command": "addCheck", "args": {"text": "renders"}}
    ]).created_ids
    _mutate(STORE, workspace.id, child.id, [{"command": "markReady"}])

    # Reach building. The review gate now refuses to advance while the step is todo and the check
    # pending (the two element-status guards on submitForReview).
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "addPart", "args": {"name": "Renderer"}},
        {"command": "beginImplementation"},
    ])
    with pytest.raises(IllegalCommandError):
        _mutate(STORE, workspace.id, parent.id, [{"command": "submitForReview"}])

    # Marks are recordable while the child is `ready`; address both, then review and a (human) ship
    # both pass the guard.
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markStepDone", "args": {"stepId": step_created[0]}}
    ])
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markCheckPassed", "args": {"checkId": check_created[0]}}
    ])
    _mutate(STORE, workspace.id, parent.id, [{"command": "submitForReview"}])
    _closed_flow_child(STORE, workspace.id, parent.id)
    shipped = _mutate(STORE, workspace.id, parent.id, [{"command": "ship"}]).page
    assert shipped.status == "done"


def test_skip_counts_as_addressed_for_review_and_ship(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    parent = result.page
    child = _child(result, "test-child")

    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "A dark theme."}},
        {"command": "beginPlanning"},
    ])
    step_created = _mutate(STORE, workspace.id, child.id, [
        {"command": "addStep", "args": {"text": "build"}}
    ]).created_ids
    check_created = _mutate(STORE, workspace.id, child.id, [
        {"command": "addCheck", "args": {"text": "renders"}}
    ]).created_ids
    _mutate(STORE, workspace.id, child.id, [{"command": "markReady"}])
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "addPart", "args": {"name": "Renderer"}},
        {"command": "beginImplementation"},
    ])

    # A deliberately skipped step and check are addressed: the review gate opens and the (human)
    # ship gate passes, because skipped is in each guard's allowed set.
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markStepSkipped", "args": {"stepId": step_created[0]}}
    ])
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markCheckSkipped", "args": {"checkId": check_created[0]}}
    ])
    _mutate(STORE, workspace.id, parent.id, [{"command": "submitForReview"}])
    _closed_flow_child(STORE, workspace.id, parent.id)
    shipped = _mutate(STORE, workspace.id, parent.id, [{"command": "ship"}]).page
    assert shipped.status == "done"


def _lifecycle_in_review(STORE):
    """A test-lifecycle page in `review` whose pinned test-child step is done and check passed, so
    only ship's guard over its test-flow children is left to decide ship."""
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    parent, child = result.page, _child(result, "test-child")
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "A dark theme."}},
        {"command": "beginPlanning"},
    ])
    step_id = _mutate(STORE, workspace.id, child.id, [
        {"command": "addStep", "args": {"text": "build"}}]).created_ids[0]
    check_id = _mutate(STORE, workspace.id, child.id, [
        {"command": "addCheck", "args": {"text": "renders"}}]).created_ids[0]
    _mutate(STORE, workspace.id, child.id, [{"command": "markReady"}])
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markStepDone", "args": {"stepId": step_id}},
        {"command": "markCheckPassed", "args": {"checkId": check_id}},
    ])
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "addPart", "args": {"name": "Renderer"}},
        {"command": "beginImplementation"},
    ])
    _mutate(STORE, workspace.id, parent.id, [{"command": "submitForReview"}])
    return workspace, parent


def test_child_guard_refuses_a_page_with_no_child_of_its_type(STORE):
    workspace, parent = _lifecycle_in_review(STORE)
    with pytest.raises(IllegalCommandError, match="there is no 'test-flow' child page"):
        _mutate(STORE, workspace.id, parent.id, [{"command": "ship"}])


def test_child_guard_ignores_an_archived_child(STORE):
    workspace, parent = _lifecycle_in_review(STORE)
    stalled = STORE.create_page(workspace.id, "test-flow", "Stalled", parent_id=parent.id).page
    _mutate(STORE, workspace.id, stalled.id, [{"command": "open"}])
    _closed_flow_child(STORE, workspace.id, parent.id)
    with pytest.raises(IllegalCommandError, match="is 'open'"):
        _mutate(STORE, workspace.id, parent.id, [{"command": "ship"}])
    STORE.archive_page(workspace.id, stalled.id)
    shipped = _mutate(STORE, workspace.id, parent.id, [{"command": "ship"}]).page
    assert shipped.status == "done"


def test_child_guard_refuses_when_its_only_child_is_archived(STORE):
    workspace, parent = _lifecycle_in_review(STORE)
    flow = _closed_flow_child(STORE, workspace.id, parent.id)
    STORE.archive_page(workspace.id, flow.id)
    with pytest.raises(IllegalCommandError, match="there is no 'test-flow' child page"):
        _mutate(STORE, workspace.id, parent.id, [{"command": "ship"}])


def test_link_guard_refuses_a_page_with_no_link(STORE):
    workspace = STORE.create_workspace("demo")
    page, _ = _page_with_one_item(STORE, workspace.id)
    with pytest.raises(IllegalCommandError, match="there is no 'evidence' link to a live 'test-flow' page"):
        _mutate(STORE, workspace.id, page.id, [{"command": "markReady"}])


def test_link_guard_ignores_a_link_with_another_role_or_target_type(STORE):
    workspace = STORE.create_workspace("demo")
    page, _ = _page_with_one_item(STORE, workspace.id)
    flow = STORE.create_page(workspace.id, "test-flow", "Evidence").page
    fields = STORE.create_page(workspace.id, "test-fields", "Not evidence").page
    _mutate(STORE, workspace.id, page.id, [
        {"command": "addLink", "args": {"toId": flow.id, "role": "relates-to"}},
        {"command": "addLink", "args": {"toId": fields.id, "role": "evidence"}},
    ])
    with pytest.raises(IllegalCommandError, match="a test-flow page must be linked as evidence"):
        _mutate(STORE, workspace.id, page.id, [{"command": "markReady"}])


def test_link_guard_ignores_an_archived_target(STORE):
    workspace = STORE.create_workspace("demo")
    page, _ = _page_with_one_item(STORE, workspace.id)
    flow = STORE.create_page(workspace.id, "test-flow", "Evidence").page
    _mutate(STORE, workspace.id, page.id, [
        {"command": "addLink", "args": {"toId": flow.id, "role": "evidence"}}])
    STORE.archive_page(workspace.id, flow.id)
    with pytest.raises(IllegalCommandError, match="a test-flow page must be linked as evidence"):
        _mutate(STORE, workspace.id, page.id, [{"command": "markReady"}])
    STORE.unarchive_page(workspace.id, flow.id)
    ready = _mutate(STORE, workspace.id, page.id, [{"command": "markReady"}]).page
    assert ready.status == "ready"


def test_link_guard_passes_on_a_link_added_in_the_same_batch(STORE):
    workspace = STORE.create_workspace("demo")
    page, _ = _page_with_one_item(STORE, workspace.id)
    flow = STORE.create_page(workspace.id, "test-flow", "Evidence").page
    ready = _mutate(STORE, workspace.id, page.id, [
        {"command": "addLink", "args": {"toId": flow.id, "role": "evidence"}},
        {"command": "markReady"},
    ]).page
    assert ready.status == "ready"


def test_next_actions_reports_a_link_guard_as_the_blocked_reason(STORE):
    workspace = STORE.create_workspace("demo")
    page, _ = _page_with_one_item(STORE, workspace.id)
    actions = store.next_actions(STORE.load_workspace(workspace.id), page.id)
    blocked = {edge["command"]: edge["reason"] for edge in actions["blocked"]}
    assert "a test-flow page must be linked as evidence" in blocked["markReady"]
    assert "markReady" not in [edge.get("command") for edge in actions["do"]]


def test_next_actions_ranks_unmet_content_ahead_of_a_link_guard(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-element-blocks", "Plan").page
    blocked = {edge["command"]: edge["reason"]
               for edge in store.next_actions(STORE.load_workspace(workspace.id), page.id)["blocked"]}
    assert blocked["markReady"] == "requires: items.items (addItem)"


def test_next_actions_blocked_reason_names_each_fields_setter(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-lifecycle", "F").page
    blocked = {edge["command"]: edge["reason"]
               for edge in store.next_actions(STORE.load_workspace(workspace.id), page.id)["blocked"]}
    assert blocked["beginPlanning"] == "requires: summary.body (setSummary)"


def test_reopen_unskips_a_step(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feature")
    parent = result.page
    child = _child(result, "test-child")

    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "x"}},
        {"command": "beginPlanning"},
    ])
    step_created = _mutate(STORE, workspace.id, child.id, [
        {"command": "addStep", "args": {"text": "build"}}
    ]).created_ids
    _mutate(STORE, workspace.id, child.id, [{"command": "markReady"}])
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "addPart", "args": {"name": "R"}},
        {"command": "beginImplementation"},
    ])

    # skip fires todo -> skipped; reopen fires skipped -> todo (the same reopen event that also
    # fires done -> todo). The reopened step is unaddressed again, so the review gate rejects it.
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markStepSkipped", "args": {"stepId": step_created[0]}}
    ])
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).sections["steps"]["items"][0]["status"] == "skipped"
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markStepTodo", "args": {"stepId": step_created[0]}}
    ])
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).sections["steps"]["items"][0]["status"] == "todo"
    with pytest.raises(IllegalCommandError):
        _mutate(STORE, workspace.id, parent.id, [{"command": "submitForReview"}])


def test_begin_implementation_blocked_until_children_ready(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feature")
    parent, child = result.page, _child(result, "test-child")

    # Reach planning and satisfy the required-content gate (a part), leaving the child in draft. The
    # transition takes its own batch: a command after a transition would carry the now-stale token.
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "x"}},
        {"command": "beginPlanning"},
    ])
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "addPart", "args": {"name": "R"}},
    ])

    # The child is still draft, so beginImplementation is rejected (page-status guard) and surfaces
    # in nextActions as a blocked agent edge whose reason names the unmet 'ready' status.
    with pytest.raises(IllegalCommandError):
        _mutate(STORE, workspace.id, parent.id, [{"command": "beginImplementation"}])
    blocked = {edge["command"]: edge for edge in store.next_actions(STORE.load_workspace(workspace.id), parent.id)["blocked"]}
    assert "beginImplementation" in blocked and "ready" in blocked["beginImplementation"]["reason"]

    # Once the child has its step and is ready, beginImplementation succeeds.
    _mutate(STORE, workspace.id, child.id, [
        {"command": "addStep", "args": {"text": "build"}},
        {"command": "markReady"},
    ])
    advanced = _mutate(STORE, workspace.id, parent.id, [{"command": "beginImplementation"}]).page
    assert advanced.status == "building"


def test_outline_returns_section_tree(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "A").page
    outline = store.outline(STORE.load_workspace(workspace.id), page.id)
    keys = [section["key"] for section in outline["sections"]]
    assert keys[0] == "basics" and "items" in keys
    assert outline["sections"][0]["order"] == 0


def test_outline_carries_the_current_status_and_no_content(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-flow", "A").page
    outline = store.outline(STORE.load_workspace(workspace.id), page.id)
    assert set(outline) == {"pageId", "type", "title", "status", "sections"}
    assert outline["status"] == "draft"
    _mutate(STORE, workspace.id, page.id, [{"command": "open"}])
    assert store.outline(STORE.load_workspace(workspace.id), page.id)["status"] == "open"


def test_render_markdown_page_and_tree(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page
    _mutate(STORE, workspace.id, page.id, [
        {"command": "setBody", "args": {"text": "The body."}}
    ])
    md = store.render_markdown(STORE.load_workspace(workspace.id), page.id)
    assert "# Page title" in md and "The body." in md
    tree_md = store.render_markdown(STORE.load_workspace(workspace.id))            # whole tree
    assert "# demo" in tree_md and "Page title" in tree_md


def test_web_only_text_never_reaches_the_markdown_render(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page
    text = "Fixture presentation: shown to people on the web UI only."
    assert text not in store.render_markdown(STORE.load_workspace(workspace.id), page.id)
    assert text not in store.render_markdown(STORE.load_workspace(workspace.id))               # whole tree
    assert "body" not in store.get_page(STORE.load_workspace(workspace.id), page.id).sections["presentation"]
    assert store.search(STORE.load_workspace(workspace.id), "presentation")["hits"] == []


def test_render_markdown_child_pages_links(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-flow", "Child", parent_id=parent.id).page
    # a single-page render lists the parent's direct child as a titled link
    md = store.render_markdown(STORE.load_workspace(workspace.id), parent.id)
    assert "## Child pages" in md
    assert f"- [Child](/{workspace.id}/page/{child.id})" in md
    # and the whole-tree render resolves it too (build_ref_context supplies the titles)
    tree_md = store.render_markdown(STORE.load_workspace(workspace.id))
    assert f"- [Child](/{workspace.id}/page/{child.id})" in tree_md


def test_search_ranks_and_resolves_partial_id(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "Concurrency model").page
    _mutate(STORE, workspace.id, a.id, [
        {"command": "setBody", "args": {"text": "concurrency and locking"}}
    ])
    STORE.create_page(workspace.id, "test-fields", "Rendering")

    hits = store.search(STORE.load_workspace(workspace.id), "concur")["hits"]
    assert hits and hits[0]["pageId"] == a.id               # word-prefix finds "concurrency"
    assert hits[0]["archived"] is False                     # every hit reports its archived state

    token = a.id.rsplit("-", 1)[1]                          # a genuinely PARTIAL id: the suffix
    assert [hit["pageId"] for hit in store.search(STORE.load_workspace(workspace.id), f"id:{token}")["hits"]] == [a.id]
    assert store.search(STORE.load_workspace(workspace.id), f"id:{a.id}")["hits"][0]["pageId"] == a.id      # full id too
    assert store.search(STORE.load_workspace(workspace.id), f"ID:{token.upper()}")["hits"][0]["pageId"] == a.id  # no case

    # a colon-bearing query WITHOUT the id: prefix is ordinary text search, not id resolution
    assert all(hit["pageId"] != a.id for hit in store.search(STORE.load_workspace(workspace.id), f"type:{token}")["hits"])

    STORE.archive_page(workspace.id, a.id)
    assert all(hit["pageId"] != a.id                        # text search still excludes archived
               for hit in store.search(STORE.load_workspace(workspace.id), "concur")["hits"])
    archived = store.search(STORE.load_workspace(workspace.id), f"id:{token}")["hits"]      # an id search does not
    assert [hit["pageId"] for hit in archived] == [a.id]
    assert archived[0]["archived"] is True


def test_search_matches_a_term_wrapped_in_emphasis_or_quotes(STORE):
    # A wrapped term is the same word to a reader, so search has to reach it. Stripping the
    # query too keeps the two sides symmetric, so either may carry the wrapper and still meet.
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(
        workspace.id, "test-fields", "Move `ElementBlocksSpec` from `args.py` to `fields.py`").page
    _mutate(STORE, workspace.id, page.id, [
        {"command": "setBody", "args": {"text": "declare *groundingTool*, _mergeProcess_, "
                                                "'testingTool' and \"statusRevisionToken\" here"}}])

    def ids(query):
        return [hit["pageId"] for hit in store.search(STORE.load_workspace(workspace.id), query)["hits"]]

    # the reported case: a backticked identifier carried only by the title
    assert ids("ElementBlocksSpec") == [page.id]
    assert ids("elementblocksspec") == [page.id]          # still case-insensitive
    assert ids("args") == [page.id]                       # `args.py` keeps its internal dot
    # every other wrapper an author reaches for
    assert ids("groundingTool") == [page.id]              # *emphasis*
    assert ids("mergeProcess") == [page.id]               # _emphasis_
    assert ids("testingTool") == [page.id]                # 'single quotes'
    assert ids("statusRevisionToken") == [page.id]        # "double quotes"
    # and a query that carries the wrapper reaches the bare word just the same
    assert ids("`ElementBlocksSpec`") == [page.id]
    assert ids('"groundingTool"') == [page.id]


def test_text_search_excludes_descendants_of_an_archived_page(STORE):
    # Archiving cascades onto PINNED children only, so an ordinary descendant keeps archived=False.
    # The tree hides it anyway (it recurses and stops at the archived ancestor), so text search has
    # to hide it too - otherwise search reports an archived subtree as live work.
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id).page
    grandchild = STORE.create_page(workspace.id, "test-fields", "Grandchild", parent_id=child.id).page
    for page in (child, grandchild):
        _mutate(STORE, workspace.id, page.id, [
            {"command": "setBody", "args": {"text": "zarquon marker"}}])

    found = {hit["pageId"] for hit in store.search(STORE.load_workspace(workspace.id), "zarquon")["hits"]}
    assert found == {child.id, grandchild.id}               # both visible while the parent is live

    STORE.archive_page(workspace.id, parent.id)
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).archived is False        # only the ancestor is
    assert store.get_page(STORE.load_workspace(workspace.id), grandchild.id).archived is False   # flagged, not these two
    assert store.tree(STORE.load_workspace(workspace.id))["nodes"] == []                         # tree hides the subtree
    assert store.search(STORE.load_workspace(workspace.id), "zarquon")["hits"] == []             # so search must as well

    id_hits = store.search(STORE.load_workspace(workspace.id), f"id:{child.id}")["hits"]   # id: still reaches them
    assert [hit["pageId"] for hit in id_hits] == [child.id]


def test_text_search_leaves_out_a_page_filed_nowhere_and_id_search_flags_it(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    loose = STORE.create_page(workspace.id, "test-fields", "Loose", parent_id=parent.id).page
    _mutate(STORE, workspace.id, loose.id, [{"command": "setBody", "args": {"text": "zarquon marker"}}])
    loaded = STORE.load_workspace(workspace.id)
    loaded.pages[parent.id].child_ids.remove(loose.id)           # parent_id still names a live page
    STORE._touch_and_save(loaded)
    assert store.search(STORE.load_workspace(workspace.id), "zarquon")["hits"] == []
    [hit] = store.search(STORE.load_workspace(workspace.id), f"id:{loose.id}")["hits"]
    assert hit["pageId"] == loose.id and hit["archived"] is True


def test_archive_hides_from_tree_and_blocks_mutation(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-flow", "Child", parent_id=parent.id).page

    STORE.archive_page(workspace.id, child.id)
    assert store.tree(STORE.load_workspace(workspace.id))["nodes"][0]["children"] == []            # hidden by default
    shown = store.archive_tree(STORE.load_workspace(workspace.id))["nodes"]
    assert [node["id"] for node in shown] == [child.id] and "archive" in shown[0]   # lifted past its live parent

    with pytest.raises(IllegalCommandError):
        _mutate(STORE, workspace.id, child.id, [
            {"command": "setSummary", "args": {"text": "x"}}
        ])

    STORE.unarchive_page(workspace.id, child.id)
    assert store.tree(STORE.load_workspace(workspace.id))["nodes"][0]["children"][0]["id"] == child.id


def test_archive_hides_whole_subtree(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    STORE.create_page(workspace.id, "test-flow", "Child", parent_id=parent.id)
    STORE.archive_page(workspace.id, parent.id)
    assert store.tree(STORE.load_workspace(workspace.id))["nodes"] == []                           # parent + subtree gone


def test_tree_leaves_archived_pages_out_and_keeps_the_stored_order(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    a, b, c, d = (STORE.create_page(workspace.id, "test-flow", title, parent_id=parent.id).page
                  for title in "ABCD")
    STORE.archive_page(workspace.id, b.id)
    STORE.archive_page(workspace.id, d.id)
    loaded = STORE.load_workspace(workspace.id)
    children = store.tree(loaded)["nodes"][0]["children"]
    assert [node["id"] for node in children] == [a.id, c.id]
    assert all(set(node) == {"id", "title", "type", "status", "children"} for node in children)


def test_archive_workspace_toggles_status(STORE):
    workspace = STORE.create_workspace("demo")
    STORE.archive_workspace(workspace.id)
    assert {w["id"]: w["status"] for w in STORE.list_workspaces()}[workspace.id] == "archived"
    STORE.unarchive_workspace(workspace.id)
    assert {w["id"]: w["status"] for w in STORE.list_workspaces()}[workspace.id] == "active"


def _hand_built(*specs):
    """A workspace from (id, type, parent_id, archived) tuples in stored order."""
    pages, roots = {}, []
    for page_id, page_type, parent_id, archived in specs:
        pages[page_id] = Page(id=page_id, type=page_type, title=page_id, status="active",
                              parent_id=parent_id, archived=archived)
        (pages[parent_id].child_ids if parent_id else roots).append(page_id)
    return Workspace(id="ws:demo", name="Demo", root_page_ids=roots, pages=pages)


def test_apply_archive_state_stamps_the_archive_time_only_when_the_flag_flips_on():
    page = Page(id="p", type="test-fields", title="P", status="active")
    store.apply_archive_state(page, "2026-11-25T09:00:00+00:00", archived=True)
    assert page.archived is True and page.archived_at == "2026-11-25T09:00:00+00:00"
    store.apply_archive_state(page, "2026-11-26T09:00:00+00:00", archived=True, delete_scheduled=True)
    assert page.archived_at == "2026-11-25T09:00:00+00:00" and page.delete_scheduled is True
    store.apply_archive_state(page, "2026-11-27T09:00:00+00:00", kept=True)
    assert page.kept is True and page.delete_scheduled is True       # a flag passed as None is left alone
    store.apply_archive_state(page, "2026-11-28T09:00:00+00:00", archived=False)
    assert page.archived is False and page.archived_at is None


def test_clear_descendant_deletions_reaches_every_descendant_but_not_the_page():
    workspace = _hand_built(("simple-change:a", "simple-change", None, True),
                            ("simple-change:b", "simple-change", "simple-change:a", True),
                            ("simple-change:c", "simple-change", "simple-change:b", False))
    for page in workspace.pages.values():
        page.delete_scheduled = True
    workspace.pages["simple-change:c"].child_ids += ["simple-change:a", "simple-change:gone"]   # cycle, dangling
    store.clear_descendant_deletions(workspace, "simple-change:a")
    assert {page_id: page.delete_scheduled for page_id, page in workspace.pages.items()} == {
        "simple-change:a": True, "simple-change:b": False, "simple-change:c": False}


def test_apply_archive_state_drops_the_countdown_when_a_deletion_is_called_off():
    page = Page(id="p", type="test-fields", title="P", status="active", archived=True,
                delete_scheduled=True, expires_at="2026-08-18T12:00:00+00:00")
    store.apply_archive_state(page, "2026-11-25T09:00:00+00:00", kept=True)
    assert page.expires_at == "2026-08-18T12:00:00+00:00"             # a flag passed as None leaves it
    store.apply_archive_state(page, "2026-11-25T09:00:00+00:00", delete_scheduled=False)
    assert page.delete_scheduled is False and page.expires_at is None


def test_clear_descendant_deletions_drops_their_countdowns_but_not_the_page_s():
    workspace = _hand_built(("simple-change:a", "simple-change", None, True),
                            ("simple-change:b", "simple-change", "simple-change:a", True))
    for page in workspace.pages.values():
        page.delete_scheduled, page.expires_at = True, "2026-08-18T12:00:00+00:00"
    store.clear_descendant_deletions(workspace, "simple-change:a")
    assert workspace.pages["simple-change:a"].expires_at == "2026-08-18T12:00:00+00:00"
    assert workspace.pages["simple-change:b"].expires_at is None


def test_start_countdowns_gives_the_expiry_to_roots_only():
    workspace = _hand_built(("toc:f", "toc", None, False),
                            ("simple-change:a", "simple-change", "toc:f", True),
                            ("simple-change:a1", "simple-change", "simple-change:a", True),
                            ("simple-change:live", "simple-change", "toc:f", False))
    workspace.pages["simple-change:lost"] = Page(id="simple-change:lost", type="simple-change",
                                                 title="lost", status="active")   # filed nowhere
    store.start_countdowns(workspace, ["simple-change:a", "simple-change:a1", "simple-change:live",
                                       "simple-change:lost"], "2026-08-18T12:00:00+00:00")
    assert {page_id: page.expires_at for page_id, page in workspace.pages.items()} == {
        "toc:f": None, "simple-change:a": "2026-08-18T12:00:00+00:00", "simple-change:a1": None,
        "simple-change:live": None, "simple-change:lost": "2026-08-18T12:00:00+00:00"}


def test_refile_at_top_level_moves_a_page_last_into_the_roots_with_its_children():
    workspace = _hand_built(("toc:f", "toc", None, False),
                            ("simple-change:b", "simple-change", "toc:f", False),
                            ("simple-change:c", "simple-change", "simple-change:b", False))
    workspace.pages["simple-change:c"].child_ids.append("simple-change:b")            # a cycle lists it too
    store.refile_at_top_level(workspace, "simple-change:b")
    assert workspace.root_page_ids == ["toc:f", "simple-change:b"]
    assert workspace.pages["toc:f"].child_ids == [] and workspace.pages["simple-change:c"].child_ids == []
    assert workspace.pages["simple-change:b"].parent_id is None
    assert workspace.pages["simple-change:b"].child_ids == ["simple-change:c"]


def test_whole_archive_targets_keep_only_unkept_unscheduled_unpinned_roots(production_mode):
    workspace = _hand_built(("toc:f", "toc", None, False),
                            ("simple-change:a", "simple-change", "toc:f", True),
                            ("simple-change:a1", "simple-change", "simple-change:a", True),
                            ("simple-change:kept", "simple-change", "toc:f", True),
                            ("simple-change:set", "simple-change", "toc:f", True),
                            ("simple-change:live", "simple-change", "toc:f", False),
                            ("feature-brief:f", "feature-brief", "toc:f", False),
                            ("implementation-plan:p", "implementation-plan", "feature-brief:f", True))
    workspace.pages["simple-change:kept"].kept = True
    workspace.pages["simple-change:set"].delete_scheduled = True
    ids = ["simple-change:a1", "simple-change:live", "simple-change:kept", "simple-change:set",
           "implementation-plan:p", "simple-change:nope", "simple-change:a", "simple-change:a"]
    assert store.whole_archive_targets(workspace, ids) == ["simple-change:a"]
    assert store.whole_archive_targets(workspace, []) == []


def test_archive_tree_lists_only_archived_subtrees_under_their_tocs(production_mode):
    workspace = _hand_built(("toc:f", "toc", None, False),
                            ("simple-change:live", "simple-change", "toc:f", False),
                            ("simple-change:a", "simple-change", "toc:f", True),
                            ("simple-change:a1", "simple-change", "simple-change:a", False),
                            ("simple-change:a2", "simple-change", "simple-change:a", True),
                            ("toc:quiet", "toc", None, False),
                            ("simple-change:x", "simple-change", "toc:quiet", False))
    page = workspace.pages["simple-change:a"]
    page.archived_at, page.delete_scheduled = "2026-11-25T09:00:00+00:00", True
    page.expires_at = "2026-12-04T12:00:00+00:00"
    tree = store.archive_tree(workspace)
    assert tree["workspaceId"] == "ws:demo" and tree["name"] == "Demo"
    [toc] = tree["nodes"]                                         # a toc with nothing archived is left out
    assert toc == {"id": "toc:f", "title": "toc:f", "type": "toc", "status": "active",
                   "children": toc["children"]}                 # context: no "archive" key
    [root] = toc["children"]                                       # the live sibling is not listed
    assert root["archive"] == {"archivedAt": "2026-11-25T09:00:00+00:00", "deleteScheduled": True,
                               "expiresAt": "2026-12-04T12:00:00+00:00", "kept": False, "pinned": False}
    assert [child["id"] for child in root["children"]] == ["simple-change:a1", "simple-change:a2"]
    assert all("archive" not in child for child in root["children"])   # beneath a root, flagged or not


def test_archive_tree_lifts_a_page_past_its_live_parent_to_the_nearest_toc(production_mode):
    workspace = _hand_built(("toc:f", "toc", None, False),
                            ("simple-change:before", "simple-change", "toc:f", True),
                            ("spike:s", "spike", "toc:f", False),
                            ("simple-change:under", "simple-change", "spike:s", True),
                            ("simple-change:after", "simple-change", "toc:f", True),
                            ("spike:top", "spike", None, False),
                            ("simple-change:top-child", "simple-change", "spike:top", True))
    nodes = store.archive_tree(workspace)["nodes"]
    assert [node["id"] for node in nodes] == ["toc:f", "simple-change:top-child"]   # no toc above: top level
    assert [child["id"] for child in nodes[0]["children"]] == [
        "simple-change:before", "simple-change:under", "simple-change:after"]      # in the live parent's place


def test_archive_tree_marks_a_pinned_root_and_survives_dangling_ids_and_cycles(production_mode):
    workspace = _hand_built(("feature-brief:f", "feature-brief", None, False),
                            ("implementation-plan:p", "implementation-plan", "feature-brief:f", True),
                            ("simple-change:c", "simple-change", None, True))
    workspace.root_page_ids.append("simple-change:missing")
    workspace.pages["simple-change:c"].child_ids.append("simple-change:c")        # a corrupt cycle
    workspace.pages["simple-change:c"].kept = True
    nodes = store.archive_tree(workspace)["nodes"]
    assert [node["id"] for node in nodes] == ["implementation-plan:p", "simple-change:c"]
    assert nodes[0]["archive"]["pinned"] is True and nodes[1]["archive"]["kept"] is True
    assert nodes[1]["children"] == []
    assert store.archive_tree(_hand_built())["nodes"] == []


def test_archive_tree_lists_disconnected_roots_last_in_their_own_section(production_mode):
    workspace = _hand_built(("toc:f", "toc", None, False),
                            ("simple-change:a", "simple-change", "toc:f", True),
                            ("simple-change:loose", "simple-change", "toc:f", False),
                            ("simple-change:loose-kid", "simple-change", "simple-change:loose", True))
    workspace.pages["toc:f"].child_ids.remove("simple-change:loose")      # parent_id remains; nothing lists it
    workspace.pages["simple-change:loose"].kept = True
    nodes = store.archive_tree(workspace)["nodes"]
    assert [node["id"] for node in nodes] == ["toc:f", "disconnected"]
    section = nodes[-1]
    assert {key: section[key] for key in ("title", "type", "status", "disconnected")} == {
        "title": "Disconnected pages", "type": "toc", "status": "active", "disconnected": True}
    assert "archive" not in section
    [root] = section["children"]
    assert root["id"] == "simple-change:loose"
    assert root["archive"]["kept"] is True and root["archive"]["pinned"] is False
    assert [child["id"] for child in root["children"]] == ["simple-change:loose-kid"]
    assert "archive" not in root["children"][0]                         # beneath a root: no controls


def test_a_disconnected_pinned_type_page_is_an_unpinned_candidate(production_mode):
    workspace = _hand_built(("feature-brief:f", "feature-brief", None, False),
                            ("implementation-plan:p", "implementation-plan", "feature-brief:f", False),
                            ("simple-change:kept", "simple-change", None, False))
    workspace.pages["feature-brief:f"].child_ids.remove("implementation-plan:p")
    workspace.root_page_ids.remove("simple-change:kept")
    workspace.pages["simple-change:kept"].kept = True
    [section] = store.archive_tree(workspace)["nodes"]
    assert [root["archive"]["pinned"] for root in section["children"]] == [False, False]
    assert store.whole_archive_targets(
        workspace, ["implementation-plan:p", "simple-change:kept", "feature-brief:f"]) == ["implementation-plan:p"]


def test_tree_leaves_out_disconnected_pages_and_skips_a_dangling_child_id():
    workspace = _hand_built(("toc:f", "toc", None, False),
                            ("simple-change:live", "simple-change", "toc:f", False),
                            ("simple-change:loose", "simple-change", "toc:f", False))
    workspace.pages["toc:f"].child_ids.remove("simple-change:loose")
    workspace.pages["toc:f"].child_ids.append("simple-change:missing")
    [toc] = store.tree(workspace)["nodes"]
    assert [child["id"] for child in toc["children"]] == ["simple-change:live"]


def test_in_archive_holds_for_an_archived_page_its_subtree_and_a_page_filed_nowhere():
    workspace = _hand_built(("toc:f", "toc", None, False),
                            ("simple-change:a", "simple-change", "toc:f", True),
                            ("simple-change:a1", "simple-change", "simple-change:a", False),
                            ("simple-change:live", "simple-change", "toc:f", False),
                            ("simple-change:loose", "simple-change", "toc:f", False))
    workspace.pages["toc:f"].child_ids.remove("simple-change:loose")      # parent_id remains; nothing lists it
    assert {page_id: store.in_archive(workspace, page_id) for page_id in workspace.pages} == {
        "toc:f": False, "simple-change:a": True, "simple-change:a1": True,
        "simple-change:live": False, "simple-change:loose": True}


def test_next_actions_partitions_edges(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-lifecycle", "F").page
    # In draft: beginPlanning is blocked (needs summary); abandon is an agent/either `do`. Every `do`
    # edge (transition or field-setter) carries a `commands` array - the singular `command` is gone.
    actions = store.next_actions(STORE.load_workspace(workspace.id), parent.id)
    do_commands = {edge["command"] for edge in actions["do"]}
    assert "abandon" in do_commands
    blocked = {edge["command"]: edge for edge in actions["blocked"]}   # blocked keeps singular `command`
    assert "beginPlanning" in blocked and "summary.body" in blocked["beginPlanning"]["reason"]
    # Once the summary is set, beginPlanning becomes a `do`.
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "x"}}
    ])
    do_after = store.next_actions(STORE.load_workspace(workspace.id), parent.id)["do"]
    assert "beginPlanning" in {edge["command"] for edge in do_after}


def test_next_actions_ship_is_a_gated_human_gate(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "F")
    parent, child = result.page, _child(result, "test-child")
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "x"}},
        {"command": "beginPlanning"},                       # unlocks the child's parent-gated markReady
    ])
    step_created = _mutate(STORE, workspace.id, child.id, [
        {"command": "addStep", "args": {"text": "build"}}
    ]).created_ids
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markReady"}                            # ready so beginImplementation is unblocked
    ])
    # Address the step so the review gate opens, reach review, then reopen it: ship is now a human
    # gate that the reopened (todo) step blocks.
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markStepDone", "args": {"stepId": step_created[0]}}
    ])
    # One transition per batch: reach building, then submit for review in a second batch.
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "addPart", "args": {"name": "R"}},
        {"command": "beginImplementation"},
    ])
    _mutate(STORE, workspace.id, parent.id, [{"command": "submitForReview"}])
    _mutate(STORE, workspace.id, child.id, [
        {"command": "markStepTodo", "args": {"stepId": step_created[0]}}
    ])
    gates = {edge["command"]: edge for edge in store.next_actions(STORE.load_workspace(workspace.id), parent.id)["humanGates"]}
    assert "ship" in gates and "blockedReason" in gates["ship"]               # blocked by the reopened step


def test_next_actions_do_lists_required_field_setters_with_shape(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-lifecycle", "F").page
    do = store.next_actions(STORE.load_workspace(workspace.id), parent.id)["do"]
    # Every `do` edge carries a singular `command` string and an `edge` - the same shape `blocked`,
    # `humanGates` and `attention` use, so all four rollup lists read alike. The `commands` array is
    # gone: after the block commands collapsed, every edge names exactly one command.
    assert all(isinstance(edge.get("command"), str) and "commands" not in edge for edge in do)
    by_edge: dict[str, list] = {}
    for edge in do:
        by_edge.setdefault(edge["edge"], []).append(edge)
    # The required prose field surfaces as a self-instructing field edge (edge='field', with
    # section/field/instruction/command inline).
    field_edges = {edge["command"]: edge for edge in by_edge.get("field", [])}
    assert "setSummary" in field_edges
    set_summary = field_edges["setSummary"]
    assert set_summary["section"] == "summary" and set_summary["field"] == "body" and set_summary["instruction"]
    # A transition edge is edge='transition' command=<event> and carries no section/field.
    transitions = {edge["command"]: edge for edge in by_edge.get("transition", [])}
    assert "abandon" in transitions and "section" not in transitions["abandon"]
    # Excluded from `do`: remove/reorder, flag setters, element transitions, addLink/setTitle, and
    # setters whose field is not a requirement of a transition legal in `draft` (addPart, askQuestion).
    do_commands = {edge["command"] for edge in do}
    assert do_commands.isdisjoint({
        "removePart", "reorderPart", "escalateQuestion", "answerQuestion",
        "addLink", "setTitle", "addPart", "askQuestion",
    })


def test_field_edge_arguments_agree_with_describe_mutations(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-lifecycle", "F").page
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "S"}}, {"command": "beginPlanning"}])
    loaded = STORE.load_workspace(workspace.id)
    field_edges = [e for e in store.next_actions(loaded, parent.id)["do"] if e["edge"] == "field"]
    assert {e["command"] for e in field_edges} >= {"addPart", "addStep"}
    for edge in field_edges:
        page = store.get_page(loaded, edge["pageId"])
        schema = next(c["args"] for c in describe_mutations(page, get_page_type(page.type))
                      if c["name"] == edge["command"])
        required = [name for name in schema["required"] if name != "statusRevisionToken"]
        every = [name for name in schema["properties"] if name != "statusRevisionToken"]
        assert edge["requiredArgs"] == required
        assert edge["requiredArgs"] + edge["optionalArgs"] == [n for n in every if n in required] + \
            [n for n in every if n not in required]


def test_next_actions_moves_a_filled_required_field_to_available_on_its_own_page(STORE):
    """Each required field's setter is judged against the page it belongs to: the parent's written parts
    leave `do` for the parent's `available`, while the pinned child's empty steps stay in `do`,
    until the child is written too. A trimmed payload has no `available`, so a filled field's
    setter is in neither list there."""
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "F")
    parent, child = result.page, _child(result, "test-child")
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "S"}}, {"command": "beginPlanning"}])
    _mutate(STORE, workspace.id, parent.id, [{"command": "addPart", "args": {"name": "P"}}])

    def setters(key, **flags):
        actions = store.next_actions(STORE.load_workspace(workspace.id), parent.id, **flags)
        return {(edge["pageId"], edge["command"]): edge
                for edge in actions.get(key, []) if edge["edge"] == "field"}

    assert (parent.id, "addPart") not in setters("do")
    assert setters("available")[(parent.id, "addPart")]["instruction"]
    assert setters("do")[(child.id, "addStep")]["instruction"]
    assert (parent.id, "addPart") not in setters("do", trimmed=True)

    _mutate(STORE, workspace.id, child.id, [{"command": "addStep", "args": {"text": "build"}}])
    assert (child.id, "addStep") not in setters("do")
    assert setters("available")[(child.id, "addStep")]["instruction"]


def test_mutate_page_batch_reports_whether_the_status_moved(STORE):
    """Content alone leaves `transitioned` False; a batch ending in a transition or a compound sets it."""
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-flow", "C").page
    assert _mutate(STORE, workspace.id, page.id, [
        {"command": "setSummary", "args": {"text": "s"}}]).transitioned is False
    assert _mutate(STORE, workspace.id, page.id, [
        {"command": "setSummary", "args": {"text": "t"}}, {"command": "open"}]).transitioned is True
    assert _mutate(STORE, workspace.id, page.id, [
        {"command": "close", "args": {"sha": "abc", "message": "done"}}]).transitioned is True


def test_mutate_page_batch_does_not_count_an_element_status_change_as_a_transition(STORE):
    """A step changing status is progress inside a stage, not a new stage."""
    workspace = STORE.create_workspace("demo")
    child = _child(STORE.create_page(workspace.id, "test-lifecycle", "F"), "test-child")
    step_created = _mutate(STORE, workspace.id, child.id, [
        {"command": "addStep", "args": {"text": "build"}}]).created_ids
    assert _mutate(STORE, workspace.id, child.id, [
        {"command": "markStepDone", "args": {"stepId": step_created[0]}}]).transitioned is False


def test_next_actions_withholds_child_field_setters_until_parent_unlocks(STORE):
    """A pinned child stays silent in the subtree rollup until its parent unlocks its stage.

    The child's markReady is gated on BOTH content (a step) and a hold. While the parent
    is still `draft` no authoring on the child can fire it, so its addStep is withheld from `do` and
    the blocked reason names the parent rather than the unauthored field - the child does not
    advertise work that is not due yet.
    """
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "F")
    parent, child = result.page, _child(result, "test-child")

    actions = store.next_actions(STORE.load_workspace(workspace.id), parent.id)
    assert [e for e in actions["do"] if e["pageId"] == child.id and e["edge"] == "field"] == []
    reason = {e["command"]: e["reason"] for e in actions["blocked"] if e["pageId"] == child.id}["markReady"]
    assert "planning or later" in reason and "steps.items" not in reason
    # The PARENT's own required-field setter is untouched - only the parent-gated child went quiet.
    assert "setSummary" in {e["command"] for e in actions["do"] if e["pageId"] == parent.id}

    # Reaching `planning` satisfies the guard: the child's addStep appears, and its blocked reason
    # switches to the content that is now genuinely the next thing to author.
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "x"}},
        {"command": "beginPlanning"},
    ])
    actions = store.next_actions(STORE.load_workspace(workspace.id), parent.id)
    assert "addStep" in {e["command"] for e in actions["do"] if e["pageId"] == child.id}
    reason = {e["command"]: e["reason"] for e in actions["blocked"] if e["pageId"] == child.id}["markReady"]
    assert "steps.items" in reason


def test_next_actions_child_guard_does_not_withhold_field_setters(STORE):
    """A failing CHILD-state guard must NOT silence the page's own required-field setters.

    The mirror of the parent-guard case: `beginImplementation` requires a part AND guards on the
    pinned child being `ready`. With the child unready that transition cannot fire, but authoring
    the part is still exactly what the parent's `planning` stage calls for - 'my children are
    unfinished' does not make my own authoring premature.
    """
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "F")
    parent, child = result.page, _child(result, "test-child")
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "x"}},
        {"command": "beginPlanning"},
    ])
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).status == "draft"   # the guard's unmet condition
    actions = store.next_actions(STORE.load_workspace(workspace.id), parent.id)
    assert "addPart" in {e["command"] for e in actions["do"] if e["pageId"] == parent.id}


def test_a_held_transition_is_refused_with_the_holds_message(STORE):
    workspace = STORE.create_workspace("demo")
    child = _child(STORE.create_page(workspace.id, "test-lifecycle", "F"), "test-child")
    _mutate(STORE, workspace.id, child.id, [{"command": "addStep", "args": {"text": "s"}}])
    with pytest.raises(IllegalCommandError,
                       match="the test-lifecycle parent must be in planning or later"):
        _mutate(STORE, workspace.id, child.id, [{"command": "markReady"}])


def test_a_parent_guard_holds_only_its_transition(STORE):
    """A plain parent guard hides nothing: the fields its transition requires stay in do, and
    missing content outranks it in the blocked reason - as for a child or link guard."""
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-lifecycle", "F").page
    page = STORE.create_page(workspace.id, "test-element-blocks", "E", parent.id).page
    actions = store.next_actions(STORE.load_workspace(workspace.id), page.id)
    assert "addItem" in {e["command"] for e in actions["do"] if e["edge"] == "field"}
    reason = {e["command"]: e["reason"] for e in actions["blocked"]}["markReady"]
    assert reason == "requires: items.items (addItem)"

    flow = STORE.create_page(workspace.id, "test-flow", "Evidence").page
    _mutate(STORE, workspace.id, page.id, [
        {"command": "addItem", "args": {"text": "i"}},
        {"command": "addLink", "args": {"toId": flow.id, "role": "evidence"}}])
    actions = store.next_actions(STORE.load_workspace(workspace.id), page.id)
    reason = {e["command"]: e["reason"] for e in actions["blocked"]}["markReady"]
    assert reason.startswith("the test-lifecycle parent must be in building or later")
    with pytest.raises(IllegalCommandError, match="building or later"):
        _mutate(STORE, workspace.id, page.id, [{"command": "markReady"}])


def test_next_actions_lists_available_edges_beside_do(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "F")
    parent, child = result.page, _child(result, "test-child")
    actions = store.next_actions(STORE.load_workspace(workspace.id), parent.id)
    assert list(actions)[:5] == ["do", "available", "blocked", "humanGates", "attention"]
    assert [e["command"] for e in actions["available"] if e["pageId"] == parent.id] == [
        "removePart", "reorderPart", "askQuestion", "reorderQuestion", "answerQuestion",
        "escalateQuestion"]
    # The pinned child is on hold while its parent is in draft.
    assert [e for e in actions["available"] if e["pageId"] == child.id] == []

    _mutate(STORE, workspace.id, parent.id, [
        {"command": "setSummary", "args": {"text": "x"}}, {"command": "beginPlanning"}])
    actions = store.next_actions(STORE.load_workspace(workspace.id), parent.id)
    assert [e["command"] for e in actions["available"] if e["pageId"] == child.id] == [
        "removeStep", "reorderStep", "addStepNote", "removeStepNote", "reorderStepNote",
        "markStepDone", "markStepSkipped", "markStepTodo", "addCheck", "removeCheck",
        "reorderCheck", "markCheckPassed", "markCheckFailed", "markCheckSkipped", "addNote",
        "removeNote", "reorderNote", "addDecisions", "removeDecision", "reorderDecision"]
    # askQuestion is offered in draft only: the first status it is legal in.
    assert [e for e in actions["available"] if e["pageId"] == parent.id] == []


def test_next_actions_always_carries_the_available_list(STORE):
    workspace = STORE.create_workspace("demo")
    STORE.create_page(workspace.id, "test-flow", "C")
    assert "available" in store.next_actions(STORE.load_workspace(workspace.id))


def test_next_actions_leaves_available_out_of_a_trimmed_payload(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-lifecycle", "F").page
    _mutate(STORE, workspace.id, parent.id, [{"command": "askQuestion", "args": {"text": "?"}}])
    loaded = STORE.load_workspace(workspace.id)
    assert "available" not in store.next_actions(loaded, parent.id, trimmed=True)
    full = store.next_actions(loaded, parent.id)
    edge = next(e for e in full["available"] if e["pageId"] == parent.id and e["command"] == "askQuestion")
    assert edge["instruction"]                 # the field holds content and is still instructed


def test_a_page_on_hold_can_still_take_its_other_transitions(STORE):
    """A hold pauses its status's work: nothing in the status is offered and the held transition is
    refused, while another transition out of the status - here abandon - works as declared."""
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-lifecycle", "Parent").page
    nested = STORE.create_page(workspace.id, "test-lifecycle", "Nested", parent.id).page
    actions = store.next_actions(STORE.load_workspace(workspace.id), nested.id)
    def mine(edges):
        return [e for e in edges if e["pageId"] == nested.id]
    assert [e["command"] for e in mine(actions["do"])] == ["abandon"]
    assert mine(actions["available"]) == []
    reason = {e["command"]: e["reason"] for e in mine(actions["blocked"])}["beginPlanning"]
    assert reason.startswith("the parent test-lifecycle must be in planning or later")
    _mutate(STORE, workspace.id, nested.id, [{"command": "setSummary", "args": {"text": "x"}}])
    with pytest.raises(IllegalCommandError, match="planning or later"):
        _mutate(STORE, workspace.id, nested.id, [{"command": "beginPlanning"}])
    _mutate(STORE, workspace.id, nested.id, [{"command": "abandon"}])
    assert store.get_page(STORE.load_workspace(workspace.id), nested.id).status == "abandoned"


def test_next_actions_terminal_state_has_no_field_setters(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-flow", "C").page
    # draft -> open -> closed; `closed` is terminal (authoring is locked there).
    _mutate(STORE, workspace.id, page.id, [
        {"command": "setSummary", "args": {"text": "s"}}, {"command": "open"},
    ])
    _mutate(STORE, workspace.id, page.id, [
        {"command": "close", "args": {"sha": "abc", "message": "done"}},
    ])
    do = store.next_actions(STORE.load_workspace(workspace.id), page.id)["do"]
    assert all(edge["edge"] != "field" for edge in do)                        # no field setters when terminal
    assert "reopen" in {edge["command"] for edge in do}           # the transition still shows


def test_attention_lists_escalated_open_questions(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-lifecycle", "F").page
    created = _mutate(STORE, workspace.id, parent.id, [
        {"command": "askQuestion", "args": {"text": "?"}}
    ]).created_ids
    assert store.attention(STORE.load_workspace(workspace.id))["attention"] == []                  # not escalated yet
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "escalateQuestion", "args": {"questionId": created[0]}}
    ])
    attention = store.attention(STORE.load_workspace(workspace.id))["attention"]
    assert len(attention) == 1 and attention[0]["itemId"] == created[0] and attention[0]["status"] == "open"
    # answering it (open -> answered) clears it from attention
    _mutate(STORE, workspace.id, parent.id, [
        {"command": "answerQuestion", "args": {"questionId": created[0], "answer": "yes"}}
    ])
    assert store.attention(STORE.load_workspace(workspace.id))["attention"] == []


def test_mutate_page_batch_atomic_commit(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-lifecycle", "A").page
    # setSummary populates the field beginPlanning requires; each command is decided against the prior.
    result = _mutate(STORE, workspace.id, page.id, [
        {"command": "setSummary", "args": {"text": "S"}},
        {"command": "addPart", "args": {"name": "P"}},
        {"command": "beginPlanning"},
    ])
    assert result.page.status == "planning"
    assert result.page.sections["summary"]["body"] == "S"
    assert len(result.page.sections["parts"]["items"]) == 1
    assert result.created_ids[1] is not None                                 # addPart's id


def test_mutate_page_batch_aborts_and_writes_nothing(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-flow", "A").page
    with pytest.raises(PastaError):                                       # reopen illegal from `draft`
        _mutate(STORE, workspace.id, page.id, [
            {"command": "setSummary", "args": {"text": "S"}},
            {"command": "reopen"},
        ])
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).sections["summary"]["body"] == ""   # rolled back


@pytest.mark.parametrize("args", [["abc123"], "abc", 5])
def test_a_command_whose_args_is_not_an_object_aborts_the_batch(STORE, args):
    """A command's args are read before anything else about it is checked, so a value that is not an
    object must abort the batch with a validation error naming the command, not crash the read."""
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "A").page
    with pytest.raises(ValidationError, match=r"Batch aborted at command 0 \('setTitle'\): "
                                              r"A command's args must be an object"):
        STORE.mutate_page_batch(workspace.id, page.id, [{"command": "setTitle", "args": args}])
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).title == "A"


# --- batch opaque-id chaining (a batch's own not-yet-committed ids are opaque to the anchor guard) -
def _texts(STORE, workspace_id, page_id):
    return [it["text"] for it in store.get_page(STORE.load_workspace(workspace_id), page_id).sections["items"]["items"]]


def _seed_items(STORE, *texts):
    """A fresh test-fields page with `texts` appended; returns (workspace_id, page_id, [item ids])."""
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "P").page
    created = _mutate(STORE,
        workspace.id, page.id, [{"command": "addItem", "args": {"text": t}} for t in texts]
    ).created_ids
    return workspace.id, page.id, created


def test_batch_chained_add_reuses_committed_preceding_id(STORE):
    # The exact case that used to abort: two positioned adds anchored on the SAME committed id. The
    # second reuses id0 because the first insert's id is unknowable when the batch is composed.
    ws, page_id, (id0,) = _seed_items(STORE, "0")
    result = _mutate(STORE, ws, page_id, [
        {"command": "addItem", "args": {"text": "1", "index": 1, "precedingId": id0}},
        {"command": "addItem", "args": {"text": "2", "index": 2, "precedingId": id0}},
    ])
    assert [it["text"] for it in result.page.sections["items"]["items"]] == ["0", "1", "2"]
    assert all(cid is not None for cid in result.created_ids)            # both ids created
    assert [it["id"] for it in result.page.sections["items"]["items"]] == [
        id0, result.created_ids[0], result.created_ids[1]]


def test_batch_chained_add_longer_run(STORE):
    # The skip walks past a run of >1 batch-created ids: three adds, all anchored on id0.
    ws, page_id, (id0,) = _seed_items(STORE, "0")
    result = _mutate(STORE, ws, page_id, [
        {"command": "addItem", "args": {"text": "1", "index": 1, "precedingId": id0}},
        {"command": "addItem", "args": {"text": "2", "index": 2, "precedingId": id0}},
        {"command": "addItem", "args": {"text": "3", "index": 3, "precedingId": id0}},
    ]).page
    assert [it["text"] for it in result.sections["items"]["items"]] == ["0", "1", "2", "3"]


def test_batch_insert_between_two_just_added(STORE):
    # Q12: index stays strict, so the in-between slot is reachable with the committed anchor.
    ws, page_id, (id0,) = _seed_items(STORE, "0")
    result = _mutate(STORE, ws, page_id, [
        {"command": "addItem", "args": {"text": "1", "index": 1, "precedingId": id0}},   # [0, 1]
        {"command": "addItem", "args": {"text": "2", "index": 2, "precedingId": id0}},   # [0, 1, 2]
        {"command": "addItem", "args": {"text": "3", "index": 2, "precedingId": id0}},   # between 1 and 2
    ]).page
    assert [it["text"] for it in result.sections["items"]["items"]] == ["0", "1", "3", "2"]


def test_batch_reorder_skips_batch_created(STORE):
    # Q13: a committed entry reorders past a same-batch insert, anchored on a committed id.
    ws, page_id, (a_id, b_id) = _seed_items(STORE, "A", "B")
    result = _mutate(STORE, ws, page_id, [
        {"command": "addItem", "args": {"text": "n1", "index": 2, "precedingId": b_id}},          # [A, B, n1]
        {"command": "reorderItem", "args": {"itemId": a_id, "toIndex": 2, "precedingId": b_id}},  # skip n1 -> anchor B
    ]).page
    assert [it["text"] for it in result.sections["items"]["items"]] == ["B", "n1", "A"]


def test_batch_wrong_preceding_id_still_aborts(STORE):
    # Strict guard preserved INSIDE a batch: a precedingId that is not the committed id reached by
    # skipping batch-created ids is a genuine stale read -> the whole batch aborts, nothing written.
    ws, page_id, (a_id, b_id) = _seed_items(STORE, "A", "B")
    with pytest.raises(ConflictError) as exc:
        _mutate(STORE, ws, page_id, [
            {"command": "addItem", "args": {"text": "n1", "index": 2, "precedingId": b_id}},   # [A, B, n1]
            {"command": "addItem", "args": {"text": "x", "index": 3, "precedingId": a_id}},    # slot-3 anchor is B, not A
        ])
    assert "Batch aborted at command 1" in str(exc.value)
    assert _texts(STORE, ws, page_id) == ["A", "B"]                     # all-or-nothing intact


def test_single_positioned_add_stays_strict(STORE):
    # A one-command batch has no batch-created ids, so the guard is byte-for-byte the old strict
    # behaviour: a stale precedingId still raises.
    ws, page_id, (a_id, b_id) = _seed_items(STORE, "A", "B")
    with pytest.raises(ConflictError):
        _mutate(STORE, ws, page_id, [
            {"command": "addItem", "args": {"text": "X", "index": 2, "precedingId": a_id}},   # slot-2 predecessor is B
        ])


def test_page_reorder_stays_strict_no_batch_semantics(STORE):
    # Boundary of Q13: page reorder calls resolve_anchored_slot directly with no batch context,
    # so it never gains the skip; a stale precedingId still raises (mirrors the block/element guard).
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "P").page
    a = STORE.create_page(workspace.id, "test-flow", "A", parent_id=parent.id).page
    STORE.create_page(workspace.id, "test-flow", "B", parent_id=parent.id)
    c = STORE.create_page(workspace.id, "test-flow", "C", parent_id=parent.id).page
    with pytest.raises(ConflictError):
        STORE.reorder_page(workspace.id, c.id, 2, a.id)    # slot-2 predecessor is B, not A


def test_concurrent_writes_do_not_lose_updates(STORE):
    """N threads each append one item to the same page; the lock must serialize
    the load-modify-save so all N survive (no lost updates)."""
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page

    writer_count = 20
    barrier = threading.Barrier(writer_count)
    errors: list[Exception] = []

    def writer(index: int) -> None:
        barrier.wait()  # maximize contention: release all writers together
        try:
            _mutate(STORE, workspace.id, page.id, [
                {"command": "addItem", "args": {"text": f"item-{index}"}}
            ])
        except Exception as exc:  # noqa: BLE001 - record and assert later
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(writer_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, f"concurrent writers raised: {errors}"
    final = store.get_page(STORE.load_workspace(workspace.id), page.id)
    assert len(final.sections["items"]["items"]) == writer_count


def test_reader_waits_for_the_destination_copy(STORE, monkeypatch):
    """A read arriving mid-replace waits for it, rather than reading the old file."""
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page

    replace_started = threading.Event()
    finish_replace = threading.Event()
    real_replace = os.replace

    def slow_replace(self, target, **kwargs):
        replace_started.set()
        assert finish_replace.wait(timeout=5)
        return real_replace(self, target, **kwargs)

    monkeypatch.setattr(os, "replace", slow_replace)

    read_done = threading.Event()
    writer = threading.Thread(target=lambda: _mutate(STORE,
        workspace.id, page.id, [{"command": "addItem", "args": {"text": "one"}}]))
    reader = threading.Thread(target=lambda: (STORE.load_workspace(workspace.id), read_done.set()))

    writer.start()
    assert replace_started.wait(timeout=5)
    reader.start()
    assert not read_done.wait(timeout=0.2)   # held out while the destination is mid-replace
    finish_replace.set()
    assert read_done.wait(timeout=5)         # let through once the copy has returned
    writer.join(timeout=5)
    reader.join(timeout=5)


def test_backup_write_and_live_read_share_one_lock(STORE, monkeypatch):
    """One workspace, one lock: a backup write excludes a read of its live file."""
    workspace = STORE.create_workspace("demo")
    STORE.create_page(workspace.id, "test-fields", "Page title")
    loaded = STORE.load_workspace(workspace.id)

    replace_started = threading.Event()
    finish_replace = threading.Event()
    real_replace = os.replace

    def slow_replace(self, target, **kwargs):
        replace_started.set()
        assert finish_replace.wait(timeout=5)
        return real_replace(self, target, **kwargs)

    monkeypatch.setattr(os, "replace", slow_replace)

    read_done = threading.Event()
    backup = threading.Thread(target=lambda: STORE.write_backup(
        loaded, datetime(2026, 1, 1, tzinfo=timezone.utc)))
    reader = threading.Thread(target=lambda: (STORE.load_workspace(workspace.id), read_done.set()))

    backup.start()
    assert replace_started.wait(timeout=5)
    reader.start()
    assert not read_done.wait(timeout=0.2)   # the backup holds this workspace's lock
    finish_replace.set()
    assert read_done.wait(timeout=5)         # and releases it when the copy returns
    backup.join(timeout=5)
    reader.join(timeout=5)


def test_readers_never_see_a_partially_written_file(STORE):
    """Readers hammering a workspace while writers mutate it never see a partial file.

    The workspace is padded so the copy is slow enough for an unlocked reader to land
    inside it."""
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page
    for index in range(300):                       # pad the file so a copy is not instantaneous
        _mutate(STORE, workspace.id, page.id, [
            {"command": "addItem", "args": {"text": f"padding-{index}-" + "x" * 200}}
        ])

    errors: list[Exception] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            try:
                _ = STORE.load_workspace(workspace.id)
            except Exception as exc:               # noqa: BLE001 - recorded and asserted below
                errors.append(exc)

    def writer() -> None:
        for index in range(20):
            _mutate(STORE, workspace.id, page.id, [
                {"command": "addItem", "args": {"text": f"item-{index}"}}
            ])

    readers = [threading.Thread(target=reader) for _ in range(4)]
    writers = [threading.Thread(target=writer) for _ in range(2)]
    for thread in readers + writers:
        thread.start()
    for thread in writers:
        thread.join()
    stop.set()
    for thread in readers:
        thread.join()

    assert not errors, f"readers saw a partial file: {errors[:3]}"


# --- page-tree structure (reparent / reorder) --------------------------------
def _child_ids(STORE, workspace_id, parent_id):
    return STORE.load_workspace(workspace_id).pages[parent_id].child_ids


def test_reparent_moves_page_between_parents(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-fields", "B").page
    child = STORE.create_page(workspace.id, "test-flow", "C", parent_id=a.id).page

    moved, siblings = STORE.reparent_page(workspace.id, child.id, b.id)
    assert moved.parent_id == b.id and siblings == [child.id]
    assert _child_ids(STORE, workspace.id, a.id) == []          # gone from A
    assert _child_ids(STORE, workspace.id, b.id) == [child.id]  # present under B


def test_reparent_to_top_level(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    child = STORE.create_page(workspace.id, "test-flow", "C", parent_id=a.id).page
    moved, _ = STORE.reparent_page(workspace.id, child.id, None)
    assert moved.parent_id is None
    reloaded = STORE.load_workspace(workspace.id)
    assert child.id in reloaded.root_page_ids and reloaded.pages[a.id].child_ids == []


def test_reparent_rejects_cycle_and_missing_parent(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    child = STORE.create_page(workspace.id, "test-flow", "C", parent_id=a.id).page
    grandchild = STORE.create_page(workspace.id, "test-flow", "G", parent_id=child.id).page
    with pytest.raises(ConflictError):                          # under itself
        STORE.reparent_page(workspace.id, a.id, a.id)
    with pytest.raises(ConflictError):                          # under a descendant
        STORE.reparent_page(workspace.id, a.id, grandchild.id)
    with pytest.raises(NotFoundError):                          # unknown new parent
        STORE.reparent_page(workspace.id, child.id, "test-fields:missing")


def test_reparent_allows_duplicate_sibling_title(STORE):
    # Sibling titles are not reserved: reparenting under a parent that already has a same-titled
    # child is allowed (the two just share a display label).
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-fields", "B").page
    STORE.create_page(workspace.id, "test-flow", "Dup", parent_id=b.id)
    dup_under_a = STORE.create_page(workspace.id, "test-flow", "Dup", parent_id=a.id).page
    moved, siblings = STORE.reparent_page(workspace.id, dup_under_a.id, b.id)   # B already has a "Dup"
    assert moved.parent_id == b.id and siblings[-1] == dup_under_a.id
    assert [store.get_page(STORE.load_workspace(workspace.id), cid).title for cid in siblings] == ["Dup", "Dup"]
    # A same-parent reparent still works (moves to end).
    x = STORE.create_page(workspace.id, "test-flow", "X", parent_id=a.id).page
    moved, siblings = STORE.reparent_page(workspace.id, x.id, a.id)
    assert moved.parent_id == a.id and siblings[-1] == x.id


def test_reorder_page_moves_among_siblings(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "P").page
    a = STORE.create_page(workspace.id, "test-flow", "A", parent_id=parent.id).page
    b = STORE.create_page(workspace.id, "test-flow", "B", parent_id=parent.id).page
    c = STORE.create_page(workspace.id, "test-flow", "C", parent_id=parent.id).page
    # Move C between A and B -> after removing C the list is [A, B]; slot 1's predecessor is A.
    _, siblings = STORE.reorder_page(workspace.id, c.id, 1, a.id)
    assert siblings == [a.id, c.id, b.id]


def test_reorder_page_front_and_stale_guard(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "P").page
    a = STORE.create_page(workspace.id, "test-flow", "A", parent_id=parent.id).page
    b = STORE.create_page(workspace.id, "test-flow", "B", parent_id=parent.id).page
    c = STORE.create_page(workspace.id, "test-flow", "C", parent_id=parent.id).page
    _, siblings = STORE.reorder_page(workspace.id, c.id, 0, None)   # front
    assert siblings == [c.id, a.id, b.id]
    with pytest.raises(ConflictError):                             # slot-1 predecessor is A, not B
        STORE.reorder_page(workspace.id, c.id, 1, b.id)


def test_reorder_top_level_pages(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-fields", "B").page
    c = STORE.create_page(workspace.id, "test-fields", "C").page
    _, roots = STORE.reorder_page(workspace.id, a.id, 2, c.id)     # move A to the end -> [B, C, A]
    assert roots == [b.id, c.id, a.id]


def test_reorder_page_to_current_position_is_a_noop(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "P").page
    a = STORE.create_page(workspace.id, "test-flow", "A", parent_id=parent.id).page
    b = STORE.create_page(workspace.id, "test-flow", "B", parent_id=parent.id).page
    _, siblings = STORE.reorder_page(workspace.id, b.id, 1, a.id)   # B stays after A
    assert siblings == [a.id, b.id]


def test_rename_page_changes_title(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Old").page
    renamed = STORE.rename_page(workspace.id, page.id, "New")
    assert renamed.title == "New"
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).title == "New"   # persisted


def test_rename_allows_duplicate_sibling_title(STORE):
    # Sibling titles are not reserved, so a rename may collide a page's title with a sibling's.
    workspace = STORE.create_workspace("demo")
    STORE.create_page(workspace.id, "test-fields", "Same")
    other = STORE.create_page(workspace.id, "test-flow", "Other").page
    renamed = STORE.rename_page(workspace.id, other.id, "Same")   # no ConflictError
    assert renamed.title == "Same"
    titles = [store.get_page(STORE.load_workspace(workspace.id), pid).title
              for pid in STORE.load_workspace(workspace.id).root_page_ids]
    assert titles == ["Same", "Same"]


def test_rename_rejects_blank_title(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Old").page
    with pytest.raises(ValidationError):
        STORE.rename_page(workspace.id, page.id, "   ")


def test_rename_missing_page_rejected(STORE):
    workspace = STORE.create_workspace("demo")
    with pytest.raises(NotFoundError):
        STORE.rename_page(workspace.id, "test-fields:missing", "New")


def test_set_title_command_renames_via_batch(STORE):
    # The setTitle page command is the batch-surface alias for rename_page: it changes the title and
    # persists, and rejects a blank title (aborting the whole batch, so nothing is written).
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Old").page
    renamed = _mutate(STORE, workspace.id, page.id, [
        {"command": "setTitle", "args": {"title": "New"}}
    ]).page
    assert renamed.title == "New"
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).title == "New"   # persisted
    with pytest.raises(ValidationError):
        _mutate(STORE, workspace.id, page.id, [
            {"command": "setTitle", "args": {"title": "   "}}
        ])
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).title == "New"   # blank rejected, title unchanged


# --- page reference graph (link / unlink) ------------------------------------
def test_link_and_unlink_page(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-flow", "B").page
    _, links = STORE.link_page(workspace.id, a.id, b.id, "depends-on")
    assert links == [{"to": b.id, "role": "depends-on"}]
    assert store.get_page(STORE.load_workspace(workspace.id), a.id).links == [{"to": b.id, "role": "depends-on"}]  # persisted
    _, links = STORE.unlink_page(workspace.id, a.id, b.id, "depends-on")
    assert links == []
    assert store.get_page(STORE.load_workspace(workspace.id), a.id).links == []


def test_link_rejections(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-flow", "B").page
    with pytest.raises(NotFoundError):                       # missing target
        STORE.link_page(workspace.id, a.id, "test-fields:missing", "rel")
    with pytest.raises(NotFoundError):                       # missing source
        STORE.link_page(workspace.id, "test-fields:missing", b.id, "rel")
    with pytest.raises(ValidationError):                     # self-link
        STORE.link_page(workspace.id, a.id, a.id, "rel")
    with pytest.raises(ValidationError):                     # empty role
        STORE.link_page(workspace.id, a.id, b.id, "   ")
    STORE.link_page(workspace.id, a.id, b.id, "rel")
    with pytest.raises(ConflictError):                       # duplicate (to, role)
        STORE.link_page(workspace.id, a.id, b.id, "rel")


def test_link_rejects_archived_source_but_allows_archived_target(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-flow", "B").page
    STORE.archive_page(workspace.id, b.id)                   # target may be archived
    _, links = STORE.link_page(workspace.id, a.id, b.id, "depends-on")
    assert links == [{"to": b.id, "role": "depends-on"}]
    STORE.archive_page(workspace.id, a.id)                   # source archived -> cannot link from it
    with pytest.raises(IllegalCommandError):
        STORE.link_page(workspace.id, a.id, b.id, "another")


def test_add_link_command_matches_link_tool(STORE):
    # The addLink page command adds the same edge as the top-level link tool, via a batch.
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-flow", "B").page
    _mutate(STORE, workspace.id, a.id,
                            [{"command": "addLink", "args": {"toId": b.id, "role": "depends-on"}}])
    assert store.get_page(STORE.load_workspace(workspace.id), a.id).links == [{"to": b.id, "role": "depends-on"}]


def test_add_link_command_enforces_link_rules_and_is_atomic(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-flow", "B").page
    with pytest.raises(NotFoundError):                       # missing target
        _mutate(STORE, workspace.id, a.id,
                                [{"command": "addLink", "args": {"toId": "test-flow:missing", "role": "rel"}}])
    with pytest.raises(ValidationError):                     # self-link
        _mutate(STORE, workspace.id, a.id,
                                [{"command": "addLink", "args": {"toId": a.id, "role": "rel"}}])
    # A duplicate (to, role) WITHIN one batch is caught against the working copy, and the all-or-nothing
    # batch means nothing is persisted - proving _check_link sees links accrued earlier in the batch.
    with pytest.raises(ConflictError):
        _mutate(STORE, workspace.id, a.id, [
            {"command": "addLink", "args": {"toId": b.id, "role": "rel"}},
            {"command": "addLink", "args": {"toId": b.id, "role": "rel"}}])
    assert store.get_page(STORE.load_workspace(workspace.id), a.id).links == []   # atomic: the aborted batch wrote nothing


def test_compound_step_gets_the_link_precheck(STORE, monkeypatch):
    # A compound whose step is an addLink must reject a missing target exactly as addLink does.
    from src.pagetypes import _registry
    from src.pagetypes.core.commands import CompoundCommand, add_link_cmd, set_title_cmd
    from src.pagetypes.core.pagetype import PageType
    from src.pagetypes.core.specs import FSMSpec

    link = add_link_cmd()
    adhoc = PageType(
        tag="xtest-link-close", name="Link and close", description="ad-hoc compound with a link step",
        sections=(),
        commands=(CompoundCommand(name="linkAndClose", description="link AND close (open -> closed)",
                                  event="linkAndClose", dest="closed", legal_in=("open",),
                                  args=link.args, steps=(link,)),
                  add_link_cmd(), set_title_cmd()),
        fsm=FSMSpec(name="XTestLinkClose", initial="open", states=("open", "closed")),
    )
    registered = _registry.registered_pagetypes
    monkeypatch.setattr(_registry, "registered_pagetypes", lambda: {**registered(), adhoc.tag: adhoc})
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, adhoc.tag, "A").page
    with pytest.raises(NotFoundError):
        _mutate(STORE, workspace.id, page.id,
                [{"command": "linkAndClose", "args": {"toId": "test-flow:missing", "role": "rel"}}])
    after = store.get_page(STORE.load_workspace(workspace.id), page.id)
    assert after.links == [] and after.status == "open"


def test_unlink_missing_edge_rejected(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-flow", "B").page
    with pytest.raises(NotFoundError):
        STORE.unlink_page(workspace.id, a.id, b.id, "nope")


def test_content_mutation_preserves_links(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    b = STORE.create_page(workspace.id, "test-flow", "B").page
    STORE.link_page(workspace.id, a.id, b.id, "depends-on")
    _mutate(STORE, workspace.id, a.id, [
        {"command": "setBody", "args": {"text": "hi"}}   # a content mutation of A
    ])
    assert store.get_page(STORE.load_workspace(workspace.id), a.id).links == [{"to": b.id, "role": "depends-on"}]


def test_render_markdown_shows_references_before_child_pages(STORE):
    workspace = STORE.create_workspace("demo")
    a = STORE.create_page(workspace.id, "test-fields", "A").page
    target = STORE.create_page(workspace.id, "test-flow", "Target").page
    STORE.link_page(workspace.id, a.id, target.id, "depends-on")
    md = store.render_markdown(STORE.load_workspace(workspace.id), a.id)
    assert "## References" in md
    assert f"- [Target](/{workspace.id}/page/{target.id}) *test-flow* · `draft` - depends-on" in md
    assert md.index("## References") < md.index("## Child pages")   # References before Child pages


# --- pinned auto-created children (protected from structural ops) -------------
def test_pinned_child_cannot_be_reparented(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    child = _child(result, "test-child")
    other = STORE.create_page(workspace.id, "test-fields", "Other").page
    with pytest.raises(IllegalCommandError):
        STORE.reparent_page(workspace.id, child.id, other.id)
    with pytest.raises(IllegalCommandError):
        STORE.reparent_page(workspace.id, child.id, None)          # even to top level


def test_pinned_child_cannot_be_reordered(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    child = _child(result, "test-child")
    with pytest.raises(IllegalCommandError):
        STORE.reorder_page(workspace.id, child.id, 0, None)


def test_pinned_child_cannot_be_archived_or_unarchived_individually(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    child = _child(result, "test-child")
    with pytest.raises(IllegalCommandError):
        STORE.archive_page(workspace.id, child.id)
    with pytest.raises(IllegalCommandError):
        STORE.unarchive_page(workspace.id, child.id)


def test_archiving_parent_cascades_to_pinned_children(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    parent_id = result.page.id
    child_ids = [c.id for c in result.children]
    STORE.archive_page(workspace.id, parent_id)
    reloaded = STORE.load_workspace(workspace.id)
    assert reloaded.pages[parent_id].archived is True
    assert all(reloaded.pages[cid].archived is True for cid in child_ids)    # cascaded onto pinned children
    STORE.unarchive_page(workspace.id, parent_id)
    reloaded = STORE.load_workspace(workspace.id)
    assert reloaded.pages[parent_id].archived is False
    assert all(reloaded.pages[cid].archived is False for cid in child_ids)   # restored with the parent


def test_schedule_page_deletion_also_archives(STORE):
    # Scheduling implies archiving, so a page queued for deletion is never left in a live view.
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page
    STORE.schedule_page_deletion(workspace.id, page.id)
    stored = store.get_page(STORE.load_workspace(workspace.id), page.id)
    assert stored.delete_scheduled is True
    assert stored.archived is True


def test_unschedule_page_deletion_leaves_the_page_archived(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page
    STORE.schedule_page_deletion(workspace.id, page.id)
    STORE.unschedule_page_deletion(workspace.id, page.id)
    stored = store.get_page(STORE.load_workspace(workspace.id), page.id)
    assert stored.delete_scheduled is False
    assert stored.archived is True                                          # only the deletion is called off


def test_unarchiving_cancels_a_scheduled_deletion(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page
    STORE.schedule_page_deletion(workspace.id, page.id)
    STORE.unarchive_page(workspace.id, page.id)
    stored = store.get_page(STORE.load_workspace(workspace.id), page.id)
    assert stored.archived is False
    assert stored.delete_scheduled is False                                 # anything findable is not scheduled


def test_setting_a_page_to_delete_starts_its_countdown_on_it_alone(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    STORE.schedule_page_deletion(workspace.id, result.page.id, now=NOW)
    loaded = STORE.load_workspace(workspace.id)
    assert loaded.pages[result.page.id].expires_at == "2026-08-18T12:00:00+00:00"
    assert all(loaded.pages[child.id].expires_at is None for child in result.children)   # no roots


def test_setting_a_page_to_delete_again_keeps_its_deadline(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Bye").page
    STORE.schedule_page_deletion(workspace.id, page.id, now=NOW)
    STORE.schedule_page_deletion(workspace.id, page.id, now=AFTER_EXPIRY)
    assert STORE.load_workspace(workspace.id).pages[page.id].expires_at == "2026-08-18T12:00:00+00:00"


def test_a_page_set_to_delete_beneath_an_archived_page_gets_no_countdown(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id).page
    STORE.archive_page(workspace.id, parent.id)
    STORE.schedule_page_deletion(workspace.id, child.id, now=NOW)
    assert STORE.load_workspace(workspace.id).pages[child.id].expires_at is None


def test_keep_restore_and_cancel_delete_each_drop_the_countdown(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Bye").page
    for call_off in (STORE.keep_page, STORE.unarchive_page, STORE.unschedule_page_deletion):
        STORE.schedule_page_deletion(workspace.id, page.id, now=NOW)
        assert STORE.load_workspace(workspace.id).pages[page.id].expires_at is not None
        call_off(workspace.id, page.id)
        assert STORE.load_workspace(workspace.id).pages[page.id].expires_at is None


def test_archiving_an_ancestor_drops_the_countdown_beneath_it(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id).page
    STORE.schedule_page_deletion(workspace.id, child.id, now=NOW)
    STORE.archive_page(workspace.id, parent.id)
    stored = STORE.load_workspace(workspace.id).pages[child.id]
    assert stored.delete_scheduled is False and stored.expires_at is None


def test_archiving_a_page_does_not_schedule_it(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Page title").page
    STORE.archive_page(workspace.id, page.id)
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).delete_scheduled is False


def test_scheduling_a_parent_cascades_to_pinned_children(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    parent_id = result.page.id
    child_ids = [c.id for c in result.children]
    STORE.schedule_page_deletion(workspace.id, parent_id)
    reloaded = STORE.load_workspace(workspace.id)
    assert reloaded.pages[parent_id].delete_scheduled is True
    assert all(reloaded.pages[cid].delete_scheduled is True for cid in child_ids)
    assert all(reloaded.pages[cid].archived is True for cid in child_ids)


def test_pinned_child_cannot_be_scheduled_individually(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    child = _child(result, "test-child")
    with pytest.raises(IllegalCommandError):
        STORE.schedule_page_deletion(workspace.id, child.id)


def test_archiving_stamps_the_archive_time_and_restoring_clears_it_and_keep(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    page_id, child_id = result.page.id, result.children[0].id
    STORE.archive_page(workspace.id, page_id)
    loaded = STORE.load_workspace(workspace.id)
    stamp = loaded.pages[page_id].archived_at
    assert stamp is not None and datetime.fromisoformat(stamp).tzinfo is not None
    assert loaded.pages[child_id].archived_at == stamp                       # cascaded with the flag
    STORE.schedule_page_deletion(workspace.id, page_id)                       # already archived: kept
    assert STORE.load_workspace(workspace.id).pages[page_id].archived_at == stamp
    STORE.keep_page(workspace.id, page_id)
    STORE.unarchive_page(workspace.id, page_id)                               # Restore
    restored = STORE.load_workspace(workspace.id)
    for restored_id in (page_id, child_id):
        page = restored.pages[restored_id]
        assert page.archived is False and page.archived_at is None and page.kept is False


def test_keep_sets_keep_and_cancels_a_deletion_on_the_page_and_its_pinned_children(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    page_id, child_id = result.page.id, result.children[0].id
    STORE.schedule_page_deletion(workspace.id, page_id)
    kept = STORE.keep_page(workspace.id, page_id)
    assert kept.kept is True and kept.delete_scheduled is False and kept.archived is True
    child = STORE.load_workspace(workspace.id).pages[child_id]
    assert child.kept is True and child.delete_scheduled is False
    STORE.unkeep_page(workspace.id, page_id)
    loaded = STORE.load_workspace(workspace.id)
    assert loaded.pages[page_id].kept is False and loaded.pages[child_id].kept is False
    assert loaded.pages[page_id].archived is True and loaded.pages[page_id].delete_scheduled is False


def test_keep_refuses_a_live_page_a_pinned_child_and_an_unknown_page(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    for keep in (STORE.keep_page, STORE.unkeep_page):
        with pytest.raises(IllegalCommandError, match="is not an archive root"):
            keep(workspace.id, result.page.id)
    STORE.archive_page(workspace.id, result.page.id)
    with pytest.raises(IllegalCommandError, match="pinned auto-created child"):
        STORE.keep_page(workspace.id, result.children[0].id)
    with pytest.raises(NotFoundError):
        STORE.keep_page(workspace.id, "test-fields:missing")
    assert STORE.load_workspace(workspace.id).pages[result.page.id].kept is False


def test_restore_files_a_disconnected_page_at_the_top_level_with_its_children(STORE):
    workspace = STORE.create_workspace("demo")
    toc = STORE.create_page(workspace.id, "test-fields", "Toc").page
    lost = STORE.create_page(workspace.id, "test-fields", "Lost", parent_id=toc.id).page
    kid = STORE.create_page(workspace.id, "test-fields", "Kid", parent_id=lost.id).page
    loaded = STORE.load_workspace(workspace.id)
    loaded.pages[toc.id].child_ids.remove(lost.id)                 # parent_id still names the toc
    STORE._touch_and_save(loaded)
    STORE.keep_page(workspace.id, lost.id)                          # a disconnected root can be kept
    loaded = STORE.load_workspace(workspace.id)
    loaded.pages[kid.id].delete_scheduled = True                    # set after Keep, so only Restore clears it
    STORE._touch_and_save(loaded)
    STORE.unarchive_page(workspace.id, lost.id)
    restored = STORE.load_workspace(workspace.id)
    assert restored.root_page_ids == [toc.id, lost.id] and restored.pages[lost.id].parent_id is None
    assert restored.pages[lost.id].child_ids == [kid.id] and restored.pages[lost.id].kept is False
    assert restored.pages[kid.id].delete_scheduled is False
    assert not store.in_archive(restored, kid.id)


def test_restore_leaves_an_archived_page_under_a_live_parent_in_place(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id).page
    STORE.archive_page(workspace.id, child.id)
    STORE.unarchive_page(workspace.id, child.id)
    loaded = STORE.load_workspace(workspace.id)
    assert loaded.root_page_ids == [parent.id] and loaded.pages[parent.id].child_ids == [child.id]


@pytest.mark.parametrize("action", ["archive_page", "schedule_page_deletion", "keep_page", "unarchive_page"])
def test_every_archive_action_calls_off_the_deletions_beneath_the_page(STORE, action):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id).page
    grandchild = STORE.create_page(workspace.id, "test-fields", "Grandchild", parent_id=child.id).page
    STORE.archive_page(workspace.id, parent.id)
    loaded = STORE.load_workspace(workspace.id)
    for page_id in (child.id, grandchild.id):
        loaded.pages[page_id].delete_scheduled = True
    STORE._touch_and_save(loaded)
    getattr(STORE, action)(workspace.id, parent.id)
    after = STORE.load_workspace(workspace.id)
    assert not after.pages[child.id].delete_scheduled and not after.pages[grandchild.id].delete_scheduled


def test_setting_a_feature_to_delete_still_sets_its_pinned_children(STORE):
    workspace = STORE.create_workspace("demo")
    feature = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    STORE.schedule_page_deletion(workspace.id, feature.page.id)
    loaded = STORE.load_workspace(workspace.id)
    assert loaded.pages[feature.children[0].id].delete_scheduled is True      # mirrors its parent


def test_restore_works_on_an_archived_page_beneath_a_root(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id).page
    STORE.archive_page(workspace.id, child.id)
    STORE.archive_page(workspace.id, parent.id)
    restored = STORE.unarchive_page(workspace.id, child.id)          # not a root, yet Restore is allowed
    assert restored.archived is False
    assert STORE.load_workspace(workspace.id).pages[parent.id].child_ids == [child.id]   # stays filed in place


def test_keep_refuses_an_archived_page_beneath_a_root(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id).page
    STORE.archive_page(workspace.id, child.id)
    STORE.archive_page(workspace.id, parent.id)
    with pytest.raises(IllegalCommandError, match="is not an archive root"):
        STORE.keep_page(workspace.id, child.id)


def test_schedule_archive_deletion_sets_only_unkept_archive_roots_and_their_pinned_children(STORE):
    workspace = STORE.create_workspace("demo")
    feat = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    kept = STORE.create_page(workspace.id, "test-fields", "Kept").page
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    beneath = STORE.create_page(workspace.id, "test-flow", "Beneath", parent_id=parent.id).page
    live = STORE.create_page(workspace.id, "test-fields", "Live").page
    for page in (feat.page, kept, parent):
        STORE.archive_page(workspace.id, page.id)
    STORE.keep_page(workspace.id, kept.id)
    events = len(STORE.read_events(workspace.id))
    ids = [feat.page.id, kept.id, parent.id, beneath.id, live.id, "test-fields:missing", feat.page.id]
    assert STORE.schedule_archive_deletion(workspace.id, ids) == [feat.page.id, parent.id]
    loaded = STORE.load_workspace(workspace.id)
    assert all(loaded.pages[page_id].delete_scheduled for page_id in (feat.page.id, feat.children[0].id, parent.id))
    assert not any(loaded.pages[page_id].delete_scheduled for page_id in (kept.id, beneath.id, live.id))
    assert loaded.pages[feat.page.id].expires_at is not None and loaded.pages[feat.children[0].id].expires_at is None
    assert loaded.pages[live.id].archived is False
    assert len(STORE.read_events(workspace.id)) == events                    # no logged flag moved
    assert STORE.schedule_archive_deletion(workspace.id, ids) == []          # already set: nothing to do


def test_a_root_set_by_the_whole_archive_delete_starts_its_countdown_at_once(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Old").page
    STORE.archive_page(workspace.id, page.id)
    STORE.schedule_archive_deletion(workspace.id, [page.id],
                                    now=datetime(2026, 11, 29, 12, 5, tzinfo=timezone.utc))
    assert STORE.load_workspace(workspace.id).pages[page.id].expires_at == "2026-12-04T12:00:00+00:00"
    report = STORE.cleanup_workspace(workspace.id, datetime(2026, 11, 29, 13, 5, tzinfo=timezone.utc))
    assert report.stamped == 0 and report.pruned == []


def test_non_pinned_child_is_still_mutable(STORE):
    workspace = STORE.create_workspace("demo")
    parent_id = STORE.create_page(workspace.id, "test-lifecycle", "Feat").page.id
    # a manually-created child of the parent (NOT an auto-child type) is unprotected
    manual = STORE.create_page(workspace.id, "test-fields", "Notes", parent_id=parent_id).page
    other = STORE.create_page(workspace.id, "test-fields", "Elsewhere").page
    STORE.reparent_page(workspace.id, manual.id, other.id)          # allowed
    STORE.archive_page(workspace.id, manual.id)                     # allowed
    assert store.get_page(STORE.load_workspace(workspace.id), manual.id).archived is True


def test_lifecycle_still_auto_creates_child_from_specs(STORE):
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Feat")
    assert sorted(c.type for c in result.children) == ["test-child"]


# --- cleanup sweep: backup, stamp, prune -------------------------------------

NOW = datetime(2026, 8, 13, 9, 5, tzinfo=timezone.utc)
AFTER_EXPIRY = datetime(2026, 8, 19, 9, 5, tzinfo=timezone.utc)


def test_backup_writes_under_a_subdirectory_and_is_not_listed_as_a_workspace(STORE, tmp_path):
    workspace = STORE.create_workspace("demo")
    STORE.create_page(workspace.id, "test-fields", "Keep me")

    path = STORE.write_backup(STORE.load_workspace(workspace.id),
                              datetime(2026, 8, 13, 12, 5, 0, tzinfo=timezone.utc))

    token = workspace.id.replace(":", "_")
    assert path == tmp_path / "backups" / token / "20260813T120500Z.json"
    assert path.exists()
    assert ":" not in path.name                       # Windows-legal
    assert len(STORE.list_workspaces()) == 1          # the "*.json" glob must not see it


def test_backup_is_a_loadable_workspace_document(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Keep me").page

    path = STORE.write_backup(STORE.load_workspace(workspace.id),
                              datetime(2026, 8, 13, 12, 5, tzinfo=timezone.utc))

    restored = workspace_from_dict(json.loads(path.read_text(encoding="utf-8")))
    assert restored.id == workspace.id
    assert restored.pages[page.id].title == "Keep me"


def test_cleanup_leaves_a_page_set_to_delete_until_its_countdown_ends(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Bye").page
    STORE.schedule_page_deletion(workspace.id, page.id, now=NOW)

    report = STORE.cleanup_workspace(workspace.id, NOW)

    assert report.stamped == 0 and report.pruned == [] and report.backup is None
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).expires_at == "2026-08-18T12:00:00+00:00"


def test_cleanup_prunes_only_after_the_expiry_passes(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Bye").page
    STORE.schedule_page_deletion(workspace.id, page.id, now=NOW)
    STORE.cleanup_workspace(workspace.id, NOW)                  # nothing due yet

    STORE.cleanup_workspace(workspace.id, NOW)                  # same hour: still no-op
    assert store.get_page(STORE.load_workspace(workspace.id), page.id) is not None

    report = STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY)
    assert report.pruned == [page.id]
    with pytest.raises(NotFoundError):
        store.get_page(STORE.load_workspace(workspace.id), page.id)


def test_cleanup_writes_a_backup_before_pruning(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Bye").page
    STORE.schedule_page_deletion(workspace.id, page.id, now=NOW)
    STORE.cleanup_workspace(workspace.id, NOW)

    report = STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY)

    assert report.backup is not None
    # The backup must still hold the page that this very run deleted.
    saved = json.loads(Path(report.backup).read_text(encoding="utf-8"))
    assert page.id in saved["pages"]


def test_restoring_drops_the_countdown_before_any_sweep(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Back").page
    STORE.schedule_page_deletion(workspace.id, page.id, now=NOW)
    STORE.unarchive_page(workspace.id, page.id)
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).expires_at is None
    assert STORE.cleanup_workspace(workspace.id, NOW).cleared == 0


def test_cleanup_prunes_a_scheduled_parent_with_its_shadowed_children(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id).page
    STORE.schedule_page_deletion(workspace.id, parent.id, now=NOW)
    # The child is neither archived nor scheduled - it is hidden only because its parent is.
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).archived is False
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).delete_scheduled is False

    STORE.cleanup_workspace(workspace.id, NOW)
    report = STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY)

    assert sorted(report.pruned) == sorted([parent.id, child.id])
    assert STORE.load_workspace(workspace.id).root_page_ids == []


def test_cleanup_does_not_stamp_an_archived_page_nobody_scheduled(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Keep me").page
    STORE.archive_page(workspace.id, page.id)

    report = STORE.cleanup_workspace(workspace.id, NOW)

    assert report.stamped == 0 and report.pruned == []
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).expires_at is None


def test_cleanup_clears_a_stamp_left_on_an_archived_page_nobody_scheduled(STORE):
    # A stamp written under the old rule is dropped by the next sweep rather than acted on.
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Keep me").page
    STORE.archive_page(workspace.id, page.id)
    loaded = STORE.load_workspace(workspace.id)
    loaded.pages[page.id].expires_at = "2026-08-18T12:00:00+00:00"
    STORE._touch_and_save(loaded)

    report = STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY)

    assert report.cleared == 1 and report.pruned == []
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).expires_at is None


def test_cleanup_deletes_a_scheduled_page_once_its_expiry_passes(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Bye").page
    STORE.schedule_page_deletion(workspace.id, page.id, now=NOW)
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).expires_at == "2026-08-18T12:00:00+00:00"

    report = STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY)

    assert page.id in report.pruned
    assert report.backup is not None                    # deleted only behind a backup


def test_cleanup_reports_the_roots_it_deleted_and_the_deadlines_still_waiting(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id)
    other = STORE.create_page(workspace.id, "test-fields", "Other").page
    STORE.schedule_page_deletion(workspace.id, parent.id, now=NOW)
    STORE.schedule_page_deletion(workspace.id, other.id, now=AFTER_EXPIRY)
    report = STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY)
    assert report.pruned_roots == 1 and len(report.pruned) == 2
    assert report.waiting == ("2026-08-24T12:00:00+00:00",)


def _orphan(STORE, workspace_id, page_id):
    """File a page nowhere: nothing the tree reaches lists it any more."""
    loaded = STORE.load_workspace(workspace_id)
    loaded.root_page_ids.remove(page_id)
    STORE._touch_and_save(loaded)


def test_cleanup_leaves_an_orphan_nobody_set_to_delete(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Lost").page
    _orphan(STORE, workspace.id, page.id)
    assert STORE.cleanup_workspace(workspace.id, NOW).stamped == 0
    assert STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY).pruned == []
    assert page.id in STORE.load_workspace(workspace.id).pages


def test_cleanup_deletes_an_orphan_set_to_delete_after_its_grace_period(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Lost").page
    kid = STORE.create_page(workspace.id, "test-fields", "Kid", parent_id=page.id).page
    _orphan(STORE, workspace.id, page.id)
    loaded = STORE.load_workspace(workspace.id)
    loaded.pages[page.id].delete_scheduled = True
    STORE._touch_and_save(loaded)
    assert STORE.cleanup_workspace(workspace.id, NOW).stamped == 1
    assert sorted(STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY).pruned) == sorted([page.id, kid.id])


def test_cleanup_deletes_a_page_beneath_a_root_only_with_its_root(STORE):
    workspace = STORE.create_workspace("demo")
    parent = STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = STORE.create_page(workspace.id, "test-fields", "Child", parent_id=parent.id).page
    STORE.schedule_page_deletion(workspace.id, child.id, now=NOW)               # the child, a root, gets a countdown
    STORE.archive_page(workspace.id, parent.id)                                  # now beneath a root: called off
    assert STORE.cleanup_workspace(workspace.id, NOW).cleared == 0               # nothing left for the sweep to drop
    assert STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY).pruned == []      # and it never goes alone
    STORE.schedule_page_deletion(workspace.id, parent.id, now=NOW)
    assert sorted(STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY).pruned) == sorted([parent.id, child.id])


def test_cleanup_rejects_a_naive_datetime(STORE):
    # Comparing naive vs aware raises deep inside classify with a useless message;
    # fail fast at the boundary instead.
    workspace = STORE.create_workspace("demo")
    with pytest.raises(ValidationError):
        STORE.cleanup_workspace(workspace.id, datetime(2026, 8, 13, 9, 5))


def test_cleanup_aborts_without_deleting_when_the_backup_cannot_be_written(STORE, monkeypatch):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Bye").page
    STORE.schedule_page_deletion(workspace.id, page.id, now=NOW)
    STORE.cleanup_workspace(workspace.id, NOW)

    def boom(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(Store, "write_backup", boom)

    report = STORE.cleanup_workspace(workspace.id, AFTER_EXPIRY)

    assert report.error == "could not write the backup: disk full"
    assert report.pruned == [] and report.stamped == 0
    # Page and stamp must both be exactly as they were - no half-applied pass.
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).expires_at == "2026-08-18T12:00:00+00:00"


def test_cleanup_leaves_an_archived_workspace_alone(STORE):
    # archiveWorkspace is a listing flag, not a deletion request: its pages are
    # individually unarchived, so they stay findable and nothing is stamped.
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "Still here").page
    STORE.archive_workspace(workspace.id)

    report = STORE.cleanup_workspace(workspace.id, NOW)

    assert report.stamped == 0 and report.pruned == []
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).expires_at is None


# --- block-bearing element fields --------------------------------------------
def _page_with_one_item(STORE, workspace_id):
    """A test-element-blocks page holding one item, and that item's id."""
    page = STORE.create_page(workspace_id, "test-element-blocks", "Plan").page
    created = _mutate(STORE, workspace_id, page.id, [
        {"command": "addItem", "args": {"text": "one"}},
    ]).created_ids
    return page, created[0]


def _detail(STORE, workspace_id, page_id):
    return store.get_page(STORE.load_workspace(workspace_id), page_id).sections["items"]["items"][0]["detail"]


def test_one_batch_authors_two_complete_elements(STORE):
    """The shape the do edge advertises, run as one batch with no read-back in the middle."""
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-element-blocks", "Plan").page
    created = _mutate(STORE, workspace.id, page.id, [
        {"command": "addItem", "args": {"text": "one", "detail": [
            {"kind": "paragraph", "inlines": ["first"]},
            {"kind": "code", "language": "python", "source": "x = 1"}]}},
        {"command": "addItem", "args": {"text": "two", "detail": [
            {"kind": "paragraph", "inlines": ["second"]}]}},
    ]).created_ids
    items = store.get_page(STORE.load_workspace(workspace.id), page.id).sections["items"]["items"]
    assert created == [item["id"] for item in items]         # the two ELEMENT ids, in order
    assert [block["kind"] for block in items[0]["detail"]] == ["paragraph", "code"]
    assert [block["kind"] for block in items[1]["detail"]] == ["paragraph"]
    assert items[1]["detail"][0]["inlines"] == ["second"]


def test_a_dangling_ref_in_a_created_element_block_aborts_the_batch(STORE):
    """collect_ref_ids reaches into a block created with its element, so the store's existing
    precheck still sees it - without that branch the ref would be written dangling."""
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-element-blocks", "Plan").page
    with pytest.raises(ValidationError, match="inline reference"):
        _mutate(STORE, workspace.id, page.id, [
            {"command": "addItem", "args": {"text": "one", "detail": [
                {"kind": "paragraph", "inlines": [{"ref": "test-fields:nope"}]}]}},
        ])
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).sections["items"]["items"] == []


def test_a_dangling_ref_in_an_element_block_aborts_the_batch(STORE):
    """The store needs no change for the new commands: _check_inline_refs walks every arg by its
    declared content shape, so an element-scoped paragraph is checked like a page-level one."""
    workspace = STORE.create_workspace("demo")
    page, item_id = _page_with_one_item(STORE, workspace.id)
    with pytest.raises(ValidationError, match="inline reference"):
        _mutate(STORE, workspace.id, page.id, [
            {"command": "addItemDetail", "args": {"itemId": item_id, "blocks": [{"kind": "paragraph", "inlines": ["ok"]}]}},
            {"command": "addItemDetail",
             "args": {"itemId": item_id, "blocks": [{"kind": "paragraph", "inlines": [{"ref": "test-fields:nope"}]}]}},
        ])
    # All-or-nothing: neither paragraph was written.
    assert _detail(STORE, workspace.id, page.id) == []
    # A ref to a real page is accepted and stored verbatim.
    target = STORE.create_page(workspace.id, "test-fields", "Target").page
    _mutate(STORE, workspace.id, page.id, [
        {"command": "addItemDetail",
         "args": {"itemId": item_id, "blocks": [{"kind": "paragraph", "inlines": ["see ", {"ref": target.id}]}]}},
    ])
    assert _detail(STORE, workspace.id, page.id)[0]["inlines"] == ["see ", {"ref": target.id}]


def test_element_block_inserts_compose_within_one_batch(STORE):
    """Two positioned inserts anchored on the SAME committed id compose in command order: the
    batch guard walks left past the id the batch itself just created."""
    workspace = STORE.create_workspace("demo")
    page, item_id = _page_with_one_item(STORE, workspace.id)
    first = _mutate(STORE, workspace.id, page.id, [
        {"command": "addItemDetail", "args": {"itemId": item_id, "blocks": [{"kind": "paragraph", "inlines": ["anchor"]}]}},
    ]).created_ids
    anchor = first[0]
    created = _mutate(STORE, workspace.id, page.id, [
        {"command": "addItemDetail",
         "args": {"itemId": item_id, "blocks": [{"kind": "code", "language": "python", "source": "x = 1"}], "index": 1, "precedingId": anchor}},
        {"command": "addItemDetail",
         "args": {"itemId": item_id, "blocks": [{"kind": "paragraph", "inlines": ["second"]}], "index": 1, "precedingId": anchor}},
    ]).created_ids
    code_id, paragraph_id = created
    assert [block["id"] for block in _detail(STORE, workspace.id, page.id)] == [
        anchor, paragraph_id, code_id
    ]


def test_a_multi_block_add_composes_within_one_batch(STORE):
    """Every id a command creates enters the batch's anchored-slot context, not just the reported one.

    A block add returns the first of the run positionally, so if mutate_page_batch tracked only
    result.created_id the guard could not skip the rest - and a later positioned insert anchored
    on a committed block would be rejected as a stale read.
    """
    workspace = STORE.create_workspace("demo")
    doc = STORE.create_page(workspace.id, "test-blocks", "Doc").page
    page = _mutate(STORE, workspace.id, doc.id, [
        {"command": "addBody", "args": {"blocks": [{"kind": "paragraph", "inlines": ["anchor"]}]}}
    ]).page
    anchor = page.sections["body"]["body"][0]["id"]
    # One batch: a run of three blocks, then an insert anchored on the committed block. The three
    # ids the first command created are not nameable by the caller, so the guard must skip them.
    page = _mutate(STORE, workspace.id, doc.id, [
        {"command": "addBody", "args": {"blocks": [
            {"kind": "paragraph", "inlines": ["a"]},
            {"kind": "paragraph", "inlines": ["b"]},
            {"kind": "paragraph", "inlines": ["c"]},
        ]}},
        {"command": "addBody", "args": {
            "blocks": [{"kind": "paragraph", "inlines": ["d"]}],
            "index": 1, "precedingId": anchor}},
    ]).page
    body = page.sections["body"]["body"]
    assert [block["inlines"][0] for block in body] == ["anchor", "d", "a", "b", "c"]


def test_createdids_stays_one_id_per_command(STORE):
    """The response contract is unchanged: one id per command, positionally - a block add that
    creates a run reports the first, exactly as an element add reports the element."""
    workspace = STORE.create_workspace("demo")
    doc = STORE.create_page(workspace.id, "test-blocks", "Doc").page
    result = _mutate(STORE, workspace.id, doc.id, [
        {"command": "addBody", "args": {"blocks": [
            {"kind": "paragraph", "inlines": ["a"]},
            {"kind": "paragraph", "inlines": ["b"]},
        ]}},
        {"command": "addBody", "args": {"blocks": [{"kind": "divider"}]}},
    ])
    assert len(result.created_ids) == 2
    body = result.page.sections["body"]["body"]
    assert result.created_ids[0] == body[0]["id"]      # the first of the run
    assert result.created_ids[1] == body[2]["id"]


def test_a_ref_checked_block_is_checked_when_created_with_its_element(STORE):
    """Integrity the command-level check could never give.

    Store._check_ref reads args[ref.arg] as one scalar, so a questionId buried in an array entry
    was invisible to it. With the ref check on the kind, a block created together with its
    element is checked too - this case fails on the per-kind surface.
    """
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    parent, child = result.page, _child(result, "test-child")
    # A dangling questionId inside a block argument aborts the whole commit.
    with pytest.raises(ValidationError, match="does not reference an existing element"):
        _mutate(STORE, workspace.id, child.id, [
            {"command": "addDecisions", "args": {"blocks": [
                {"kind": "decision", "questionId": "nope", "text": "x"}]}}
        ])
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).sections["decisions"]["body"] == []
    # The same block resolves once the parent has the question.
    asked = _mutate(STORE, workspace.id, parent.id, [
        {"command": "askQuestion", "args": {"text": "contrast?"}}
    ]).created_ids
    page = _mutate(STORE, workspace.id, child.id, [
        {"command": "addDecisions", "args": {"blocks": [
            {"kind": "decision", "questionId": asked[0], "text": "WCAG AA"}]}}
    ]).page
    assert page.sections["decisions"]["body"][0]["questionId"] == asked[0]


def test_a_dangling_ref_in_a_later_add_aborts_the_whole_batch(STORE):
    """A block already written by an earlier command in the batch is rolled back with it - the
    per-block check runs before anything commits."""
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    parent, child = result.page, _child(result, "test-child")
    asked = _mutate(STORE, workspace.id, parent.id, [
        {"command": "askQuestion", "args": {"text": "contrast?"}}
    ]).created_ids
    with pytest.raises(ValidationError, match="does not reference an existing element"):
        _mutate(STORE, workspace.id, child.id, [
            {"command": "addDecisions", "args": {"blocks": [
                {"kind": "decision", "questionId": asked[0], "text": "first"}]}},
            {"command": "addDecisions", "args": {"blocks": [
                {"kind": "decision", "questionId": "nope", "text": "second"}]}},
        ])
    # Nothing was written, not even the first command's block.
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).sections["decisions"]["body"] == []


def test_a_ref_checked_block_created_with_its_element_is_checked(STORE):
    """The strictly-new integrity, and the case that fails on the per-kind surface.

    addStep(note=[...]) creates the element and its blocks in one command, so the questionId
    lives inside an array entry. Store._check_ref reads args[ref.arg] as one scalar and cannot
    see it; _check_block_refs walks the block argument and resolves the ref carried by the kind.
    """
    workspace = STORE.create_workspace("demo")
    result = STORE.create_page(workspace.id, "test-lifecycle", "Dark mode")
    parent, child = result.page, _child(result, "test-child")
    with pytest.raises(ValidationError, match="does not reference an existing element"):
        _mutate(STORE, workspace.id, child.id, [
            {"command": "addStep", "args": {"text": "one", "note": [
                {"kind": "decision", "questionId": "nope", "text": "x"}]}}
        ])
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).sections["steps"]["items"] == []
    # The same element commits once the parent carries the question.
    asked = _mutate(STORE, workspace.id, parent.id, [
        {"command": "askQuestion", "args": {"text": "contrast?"}}
    ]).created_ids
    page = _mutate(STORE, workspace.id, child.id, [
        {"command": "addStep", "args": {"text": "one", "note": [
            {"kind": "decision", "questionId": asked[0], "text": "WCAG AA"}]}}
    ]).page
    step = page.sections["steps"]["items"][0]
    assert step["note"][0]["questionId"] == asked[0]
    # And the element-scoped add gets the same check.
    with pytest.raises(ValidationError, match="does not reference an existing element"):
        _mutate(STORE, workspace.id, child.id, [
            {"command": "addStepNote", "args": {"stepId": step["id"], "blocks": [
                {"kind": "decision", "questionId": "nope", "text": "x"}]}}
        ])


@pytest.mark.parametrize("blocks", [5, True, 1.5])
def test_a_non_array_block_argument_is_left_to_validation(STORE, blocks):
    """The block-ref precheck reads arguments before they are validated, so a value of the wrong
    shape must reach the argument validation and be rejected there, not crash the precheck."""
    workspace = STORE.create_workspace("demo")
    child = _child(STORE.create_page(workspace.id, "test-lifecycle", "Dark mode"), "test-child")
    with pytest.raises(ValidationError, match="must be of type 'array'"):
        _mutate(STORE, workspace.id, child.id, [
            {"command": "addDecisions", "args": {"blocks": blocks}}
        ])
    assert store.get_page(STORE.load_workspace(workspace.id), child.id).sections["decisions"]["body"] == []


# --- status_revision_token: the per-command optimistic-concurrency stamp ---------
@pytest.fixture
def revstore(tmp_path):
    """A store whose revision factory is a deterministic 6-digit counter, so tokens are
    predictable in assertions: the first page created gets '000001', the next '000002', ..."""
    seq = iter(range(1, 100_000))
    return Store(tmp_path, revision_factory=lambda: f"{next(seq):06d}")


def test_create_assigns_a_six_digit_revision(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-fields", "P").page
    token = page.status_revision_token
    assert isinstance(token, str) and len(token) == 6 and token.isdigit()
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).status_revision_token == token   # persisted + surfaced


def test_create_and_auto_children_each_get_a_fresh_revision(revstore):
    workspace = revstore.create_workspace("demo")
    result = revstore.create_page(workspace.id, "test-lifecycle", "F")
    # parent first, then its pinned child - each drawn from the factory in creation order.
    assert result.page.status_revision_token == "000001"
    assert _child(result, "test-child").status_revision_token == "000002"


def test_wrong_revision_token_aborts_and_writes_nothing(revstore):
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-fields", "P").page      # token "000001"
    with pytest.raises(ConflictError, match="does not match"):
        revstore.mutate_page_batch(workspace.id, page.id, [
            {"command": "addItem", "args": {"statusRevisionToken": "wrong", "text": "x"}}])
    assert store.get_page(revstore.load_workspace(workspace.id), page.id).sections["items"]["items"] == []


def test_token_is_read_from_args_and_stripped_before_the_command(revstore):
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-fields", "P").page      # token "000001"
    token = page.status_revision_token
    # The token rides inside args and is consumed by the store, so the command applies cleanly
    # rather than the pure core rejecting an unknown argument.
    after = revstore.mutate_page_batch(workspace.id, page.id, [
        {"command": "addItem", "args": {"statusRevisionToken": token, "text": "x"}}]).page
    assert [item["text"] for item in after.sections["items"]["items"]] == ["x"]
    # A token left in the old sibling position is no longer read, so it reads as a missing token.
    with pytest.raises(ConflictError, match="does not match"):
        revstore.mutate_page_batch(workspace.id, page.id, [
            {"command": "addItem", "args": {"text": "y"}, "statusRevisionToken": token}])


def test_missing_token_is_rejected_when_the_page_has_one(revstore):
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-fields", "P").page
    with pytest.raises(ConflictError, match="does not match"):
        revstore.mutate_page_batch(workspace.id, page.id, [{"command": "addItem", "args": {"text": "x"}}])


def test_content_keeps_the_token_and_a_transition_regenerates_it(revstore):
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-flow", "C").page        # token "000001"
    token = page.status_revision_token
    # a content command does not move the status, so it leaves the token unchanged
    after = revstore.mutate_page_batch(workspace.id, page.id, [
        {"command": "setSummary", "args": {"statusRevisionToken": token, "text": "s"}}]).page
    assert after.status_revision_token == token
    # a status transition regenerates the token to a fresh value
    opened = revstore.mutate_page_batch(workspace.id, page.id, [
        {"command": "open", "args": {"statusRevisionToken": token}}]).page
    assert opened.status == "open"
    assert opened.status_revision_token != token and opened.status_revision_token.isdigit()


def test_a_command_after_a_transition_in_one_batch_is_rejected(revstore):
    """The whole 'single transition, at the end only' guarantee: a transition regenerates the token,
    so any command sequenced after it carries a now-stale token and the batch aborts."""
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-flow", "C").page
    token = page.status_revision_token
    with pytest.raises(ConflictError, match="command 1"):
        revstore.mutate_page_batch(workspace.id, page.id, [
            {"command": "open", "args": {"statusRevisionToken": token}},                       # transitions
            {"command": "setSummary", "args": {"statusRevisionToken": token, "text": "s"}},     # stale now
        ])
    assert store.get_page(revstore.load_workspace(workspace.id), page.id).status == "draft"       # all-or-nothing


def test_rejection_after_a_transition_names_the_revision_the_rollback_leaves(revstore):
    """The token a mid-batch transition generates is discarded with the abort and the caller never
    sees it, so the error reports the revision the page is left holding - the one to retry with."""
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-flow", "C").page        # token "000001"
    token = page.status_revision_token
    with pytest.raises(ConflictError) as exc:
        revstore.mutate_page_batch(workspace.id, page.id, [
            {"command": "open", "args": {"statusRevisionToken": token}},                       # -> "000002"
            {"command": "setSummary", "args": {"statusRevisionToken": token, "text": "s"}},     # stale now
        ])
    message = str(exc.value)
    kept = store.get_page(revstore.load_workspace(workspace.id), page.id).status_revision_token
    assert kept == token                                        # the rollback restores nothing else
    assert repr(kept) in message                                # what survives is named
    assert "000002" not in message                              # the discarded token is not


def test_rejection_before_any_transition_names_the_current_revision(revstore):
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-flow", "C").page        # token "000001"
    with pytest.raises(ConflictError) as exc:
        revstore.mutate_page_batch(workspace.id, page.id, [
            {"command": "setSummary", "args": {"statusRevisionToken": "wrong", "text": "s"}}])
    # No transition ran, so the working copy never moved: the page's own token is the one to name.
    assert repr(page.status_revision_token) in str(exc.value)


def test_set_page_status_regenerates_the_revision(revstore):
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-flow", "C").page
    token = page.status_revision_token
    updated = revstore.set_page_status(workspace.id, page.id, "open")       # admin FSM bypass
    assert updated.status == "open"
    assert updated.status_revision_token != token and updated.status_revision_token.isdigit()


def test_legacy_page_without_a_token_bootstraps_on_first_transition(STORE):
    workspace = STORE.create_workspace("demo")
    page = STORE.create_page(workspace.id, "test-flow", "C").page
    # Simulate a page stored before this feature: clear its token on disk.
    loaded = STORE.load_workspace(workspace.id)
    loaded.pages[page.id].status_revision_token = None
    STORE._touch_and_save(loaded)

    # A command presenting no token matches the null current token, and content keeps it null.
    STORE.mutate_page_batch(workspace.id, page.id, [{"command": "setSummary", "args": {"text": "s"}}])
    assert store.get_page(STORE.load_workspace(workspace.id), page.id).status_revision_token is None
    # The first status transition assigns the first real token.
    opened = STORE.mutate_page_batch(workspace.id, page.id, [{"command": "open"}]).page
    assert opened.status == "open"
    assert opened.status_revision_token is not None and opened.status_revision_token.isdigit()


def test_render_markdown_shows_the_revision(revstore):
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-fields", "P").page      # token "000001"
    assert "rev `000001`" in store.render_markdown(revstore.load_workspace(workspace.id), page.id)


def test_next_actions_edges_carry_the_revision(revstore):
    workspace = revstore.create_workspace("demo")
    page = revstore.create_page(workspace.id, "test-lifecycle", "F").page
    token = page.status_revision_token
    actions = store.next_actions(revstore.load_workspace(workspace.id), page.id)
    edges = [e for e in actions["do"] + actions["blocked"] + actions["humanGates"]
             if e["pageId"] == page.id]
    assert edges and all(edge["statusRevisionToken"] == token for edge in edges)


# --- the front page's cheap reads ----------------------------------------------------------------

def test_workspace_ids_lists_only_workspace_files_in_name_order(STORE, tmp_path):
    first, second = STORE.create_workspace("one"), STORE.create_workspace("two")
    STORE.create_page(first.id, "test-flow", "Logged")            # writes an events log beside it
    (tmp_path / "backups" / "ws_x").mkdir(parents=True)
    (tmp_path / "backups" / "ws_x" / "20260101T000000Z.json").write_text("{}", encoding="utf-8")
    assert STORE.workspace_ids() == sorted([first.id, second.id], key=lambda id: id.replace(":", "_"))


def test_disk_usage_measures_the_file_and_counts_a_missing_log_as_empty(STORE, tmp_path):
    workspace = STORE.create_workspace("demo")
    path = tmp_path / f"{workspace.id.replace(':', '_')}.json"
    usage = STORE.disk_usage(workspace.id)
    assert usage.workspace_bytes == path.stat().st_size and usage.workspace_mtime_ns == path.stat().st_mtime_ns
    assert usage.events_bytes == 0 and usage.activity_bytes == 0
    assert STORE.count_events(workspace.id) == 0


def test_disk_usage_and_count_events_see_the_events_log(STORE):
    workspace = STORE.create_workspace("demo")
    STORE.create_page(workspace.id, "test-flow", "Logged")
    assert STORE.disk_usage(workspace.id).events_bytes == STORE.events_path(workspace.id).stat().st_size > 0
    assert STORE.count_events(workspace.id) == 1


def test_disk_usage_of_an_unknown_workspace_raises(STORE):
    with pytest.raises(FileNotFoundError):
        STORE.disk_usage("ws:nope")


# --- the sanity check a workspace file passes before it is taken --------------------------------


def _sanity_warnings(caplog):
    return [record.getMessage() for record in caplog.records
            if record.levelname == "WARNING" and record.getMessage().startswith("[store]")]


@pytest.mark.parametrize(("dir_name", "hinted"), [(".pasta-data", False), ("myproject", True)])
def test_a_sanity_warning_names_the_file_and_the_data_dir(tmp_path, caplog, dir_name, hinted):
    data_dir = tmp_path / dir_name
    dir_store = Store(data_dir)
    _ = (data_dir / "ws_x.json").write_text('{"name": "x"}', encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="uvicorn.error"), pytest.raises(PastaError, match="ws_x.json"):
        dir_store.load_workspace("ws:x")
    [warning] = _sanity_warnings(caplog)
    assert "ws_x.json" in warning and str(data_dir.resolve()) in warning
    assert ("PASTA_DATA_DIR" in warning) == hinted


def test_a_file_that_fails_the_check_is_warned_about_each_time_it_is_loaded(STORE, tmp_path, caplog):
    _ = (tmp_path / "ws_stray.json").write_text('{"name": "stray"}', encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        for _ in range(2):
            with pytest.raises(PastaError):
                STORE.load_workspace("ws:stray")
    assert len(_sanity_warnings(caplog)) == 2


def test_a_file_that_is_not_json_is_refused(STORE, tmp_path):
    _ = (tmp_path / "ws_broken.json").write_text("{", encoding="utf-8")
    with pytest.raises(PastaError, match="not valid JSON"):
        STORE.load_workspace("ws:broken")


def test_a_file_whose_page_cannot_be_read_is_refused_not_crashed(STORE, tmp_path):
    workspace = STORE.create_workspace("demo")
    path = tmp_path / f"{workspace.id.replace(':', '_')}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["pages"] = {"architecture:1": {"id": "architecture:1"}}       # passes the shape check, has no "type"
    _ = path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(PastaError):
        STORE.load_workspace(workspace.id)


def test_a_workspace_with_no_file_is_not_found_and_not_warned_about(STORE, caplog):
    with caplog.at_level(logging.INFO, logger="uvicorn.error"), pytest.raises(NotFoundError):
        STORE.load_workspace("ws:nope")
    assert _sanity_warnings(caplog) == []


def test_the_listing_leaves_out_and_warns_about_each_file_that_fails_the_check(STORE, tmp_path, caplog):
    workspace = STORE.create_workspace("demo")
    _ = (tmp_path / "ws_stray.json").write_text('{"name": "stray"}', encoding="utf-8")
    _ = (tmp_path / "package.json").write_text('{"name": "pkg"}', encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        assert [entry["id"] for entry in STORE.list_workspaces()] == [workspace.id]
    warnings = _sanity_warnings(caplog)
    assert len(warnings) == 2 and "package.json" in warnings[0] and "ws_stray.json" in warnings[1]


def test_the_workspace_ids_leave_out_a_file_not_named_like_a_workspace(STORE, tmp_path):
    workspace = STORE.create_workspace("demo")
    _ = (tmp_path / "package.json").write_text('{"name": "pkg"}', encoding="utf-8")
    assert STORE.workspace_ids() == [workspace.id]
