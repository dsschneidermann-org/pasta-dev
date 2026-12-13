"""Unit tests for pure serialization round-tripping."""

import pytest

from src.model import Deleted, Page, Workspace
from src.serialize import (
    page_from_dict,
    page_to_dict,
    workspace_data_problem,
    workspace_from_dict,
    workspace_to_dict,
)


def _sample_page():
    return Page(
        id="architecture:1",
        type="architecture",
        title="Page title",
        status="stale",
        parent_id=None,
        child_ids=["bug-report:9"],
        sections={
            "summary": {"kind": "module", "body": "core"},
            "invariants": {"items": [{"id": "el1", "statement": "ordered"}]},
        },
    )


def test_page_roundtrip():
    page = _sample_page()
    assert page_from_dict(page_to_dict(page)) == page


def test_workspace_roundtrip():
    workspace = Workspace(
        id="ws:1",
        name="demo",
        status="active",
        root_page_ids=["architecture:1"],
        pages={"architecture:1": _sample_page()},
        created_at="2026-07-20T00:00:00+00:00",
        updated_at="2026-07-20T00:00:00+00:00",
    )
    restored = workspace_from_dict(workspace_to_dict(workspace))
    assert restored == workspace
    assert restored.pages["architecture:1"].sections["summary"]["kind"] == "module"


def test_page_links_roundtrip():
    page = _sample_page()
    page.links = [{"to": "bug-report:9", "role": "depends-on"},
                  {"to": "architecture:2", "role": "supersedes"}]
    assert page_from_dict(page_to_dict(page)) == page


def test_page_from_dict_defaults_missing_links():
    # a legacy page dict (written before links existed) loads with links == []
    data = page_to_dict(_sample_page())
    del data["links"]
    assert page_from_dict(data).links == []


def test_page_expires_at_round_trips():
    page = _sample_page()
    page.expires_at = "2026-08-18T12:00:00+00:00"
    assert page_from_dict(page_to_dict(page)).expires_at == "2026-08-18T12:00:00+00:00"


def test_page_expires_at_defaults_to_none_for_legacy_files():
    # a legacy page dict (written before the cleanup sweep existed) loads with None
    data = page_to_dict(_sample_page())
    del data["expires_at"]
    assert page_from_dict(data).expires_at is None


def test_page_delete_scheduled_round_trips():
    page = _sample_page()
    page.delete_scheduled = True
    assert page_to_dict(page)["delete_scheduled"] is True
    assert page_from_dict(page_to_dict(page)).delete_scheduled is True


def test_page_delete_scheduled_defaults_to_false_for_legacy_files():
    # a legacy page dict (written before deletion was scheduled explicitly) loads with False
    data = page_to_dict(_sample_page())
    del data["delete_scheduled"]
    assert page_from_dict(data).delete_scheduled is False


def test_page_status_revision_token_round_trips():
    page = _sample_page()
    page.status_revision_token = "042917"
    assert page_from_dict(page_to_dict(page)).status_revision_token == "042917"


def test_page_status_revision_token_defaults_to_none_for_legacy_files():
    # a legacy page dict (written before the status-revision stamp existed) loads with None
    data = page_to_dict(_sample_page())
    del data["status_revision_token"]
    assert page_from_dict(data).status_revision_token is None


def test_page_archived_at_and_kept_round_trip():
    page = _sample_page()
    page.archived_at = "2026-11-25T09:14:03.120000+00:00"
    page.kept = True
    data = page_to_dict(page)
    assert data["archived_at"] == "2026-11-25T09:14:03.120000+00:00" and data["kept"] is True
    assert page_from_dict(data) == page


def test_page_archived_at_and_kept_default_for_legacy_files():
    data = page_to_dict(_sample_page())
    data.pop("archived_at", None)
    data.pop("kept", None)
    page = page_from_dict(data)
    assert page.archived_at is None and page.kept is False


def test_page_copy_carries_archived_at_and_kept():
    page = Page(id="p", type="test-fields", title="P", status="active",
                archived_at="2026-11-25T09:14:03+00:00", kept=True)
    copied = page.copy()
    assert copied is not page and copied.archived_at == "2026-11-25T09:14:03+00:00" and copied.kept is True


def _sample_workspace(deleted=None):
    workspace = Workspace(id="ws:1", name="demo", root_page_ids=["architecture:1"],
                          pages={"architecture:1": _sample_page()},
                          created_at="2026-07-20T00:00:00+00:00", updated_at="2026-07-21T00:00:00+00:00")
    if deleted is not None:
        workspace.deleted = deleted
    return workspace


def test_workspace_deleted_tallies_round_trip():
    workspace = _sample_workspace(Deleted(3, 1200, 1))
    assert workspace_from_dict(workspace_to_dict(workspace)) == workspace


def test_a_new_workspace_writes_zero_tallies_after_updated_at():
    data = workspace_to_dict(_sample_workspace())
    assert data["deleted"] == {"pages": 0, "bytes": 0, "ended": 0}
    assert list(data) == ["id", "name", "status", "root_page_ids", "created_at", "updated_at",
                          "deleted", "guidance_config", "pages"]


def test_workspace_deleted_defaults_to_nothing_deleted_for_legacy_files():
    # a workspace written before the deleted tallies existed counts from its next cleanup
    data = workspace_to_dict(_sample_workspace(Deleted(1, 2, 3)))
    del data["deleted"]
    assert workspace_from_dict(data).deleted == Deleted()


def test_deleted_tallies_add_field_by_field():
    assert Deleted(1, 2, 3).plus(Deleted(10, 20, 30)) == Deleted(11, 22, 33)


def test_a_written_workspace_passes_the_sanity_check():
    workspace = _sample_workspace()
    assert workspace_data_problem(workspace_to_dict(workspace), workspace.id) is None


@pytest.mark.parametrize(("change", "problem"), [
    (lambda data: [data], "it holds a JSON array, not an object"),
    (lambda data: None, "it holds a JSON null, not an object"),
    (lambda data: {key: value for key, value in data.items() if key != "id"}, 'it has no "id"'),
    (lambda data: {**data, "id": 1}, 'its "id" is not a string'),
    (lambda data: {**data, "id": "ws:2"}, "it holds the workspace 'ws:2', not 'ws:1' its name stands for"),
    (lambda data: {key: value for key, value in data.items() if key != "name"}, 'it has no string "name"'),
    (lambda data: {**data, "name": ["demo"]}, 'it has no string "name"'),
    (lambda data: {**data, "pages": []}, 'its "pages" is not an object'),
    (lambda data: {**data, "pages": {"architecture:1": "page"}}, "its page 'architecture:1' is not an object"),
    (lambda data: {**data, "root_page_ids": "architecture:1"}, 'its "root_page_ids" is not a list'),
])
def test_the_sanity_check_names_what_keeps_a_file_from_holding_its_workspace(change, problem):
    assert workspace_data_problem(change(workspace_to_dict(_sample_workspace())), "ws:1") == problem
