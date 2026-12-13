"""Pure serialization: Workspace/Page <-> plain JSON-able dict.

Field values are already JSON-able, so this is a near-identity mapping; it exists
to keep an explicit, stable on-disk shape independent of the dataclass internals.
"""

from __future__ import annotations

import json
from typing import Any, cast

from .model import Deleted, Page, Workspace


def page_to_dict(page: Page) -> dict[str, Any]:
    return {
        "id": page.id,
        "type": page.type,
        "title": page.title,
        "status": page.status,
        "parent_id": page.parent_id,
        "child_ids": list(page.child_ids),
        "sections": page.sections,
        "archived": page.archived,
        "links": [dict(link) for link in page.links],
        "expires_at": page.expires_at,
        "delete_scheduled": page.delete_scheduled,
        "archived_at": page.archived_at,
        "kept": page.kept,
        "status_revision_token": page.status_revision_token,
    }


# What json.dumps puts around one page entry when it sits where the workspace file holds it.
_PAGES_OPEN = '{\n  "pages": {\n'
_PAGES_CLOSE = '\n  }\n}'


def page_file_bytes(page: Page, newline: str) -> int:
    """The bytes `page` takes in its workspace file: its entry under "pages" as the store writes it
    (indent 2, two levels deep, UTF-8), the ",\\n" joining it to its neighbour, and every line break
    written as `newline` - the line ending the store's text-mode write puts on disk."""
    text = json.dumps({"pages": {page.id: page_to_dict(page)}}, indent=2, ensure_ascii=False)
    entry = text[len(_PAGES_OPEN):len(text) - len(_PAGES_CLOSE)] + ",\n"
    return len(entry.encode("utf-8")) + (len(newline) - 1) * entry.count("\n")


def page_from_dict(data: dict[str, Any]) -> Page:
    return Page(
        id=data["id"],
        type=data["type"],
        title=data["title"],
        status=data["status"],
        parent_id=data.get("parent_id"),
        child_ids=list(data.get("child_ids", [])),
        sections=data.get("sections", {}),
        archived=data.get("archived", False),
        links=[dict(link) for link in data.get("links", [])],
        expires_at=data.get("expires_at"),
        delete_scheduled=data.get("delete_scheduled", False),
        archived_at=data.get("archived_at"),
        kept=data.get("kept", False),
        status_revision_token=data.get("status_revision_token"),
    )


def workspace_to_dict(workspace: Workspace) -> dict[str, Any]:
    return {
        "id": workspace.id,
        "name": workspace.name,
        "status": workspace.status,
        "root_page_ids": list(workspace.root_page_ids),
        "created_at": workspace.created_at,
        "updated_at": workspace.updated_at,
        "deleted": {
            "pages": workspace.deleted.pages,
            "bytes": workspace.deleted.bytes,
            "ended": workspace.deleted.ended,
        },
        "guidance_config": dict(workspace.guidance_config),
        "pages": {page_id: page_to_dict(page) for page_id, page in workspace.pages.items()},
    }


def _deleted_from(value: Any) -> Deleted:
    """A file from before the tallies existed has deleted nothing so far."""
    if not isinstance(value, dict):
        return Deleted()
    counts = cast(dict[str, Any], value)
    return Deleted(int(counts.get("pages", 0)), int(counts.get("bytes", 0)), int(counts.get("ended", 0)))


# The JSON name of each type json.loads returns, for saying what a file holds instead of an object.
_JSON_TYPE_NAMES: dict[type, str] = {
    list: "array", str: "string", int: "number", float: "number", bool: "boolean", type(None): "null"}


def workspace_data_problem(data: object, workspace_id: str) -> str | None:
    """Why `data`, parsed from the file named for `workspace_id`, cannot be taken for that workspace,
    or None when it can. A check of the top-level shape workspace_from_dict reads, not of every page."""
    if not isinstance(data, dict):
        return f"it holds a JSON {_JSON_TYPE_NAMES.get(type(data), type(data).__name__)}, not an object"
    fields = cast(dict[str, Any], data)
    if "id" not in fields:
        return 'it has no "id"'
    if not isinstance(fields["id"], str):
        return 'its "id" is not a string'
    if fields["id"] != workspace_id:      # a copy of a workspace file would otherwise list it twice
        return f"it holds the workspace '{fields['id']}', not '{workspace_id}' its name stands for"
    if not isinstance(fields.get("name"), str):
        return 'it has no string "name"'
    pages: object = fields.get("pages", {})
    if not isinstance(pages, dict):
        return 'its "pages" is not an object'
    for page_id, page in cast(dict[str, object], pages).items():
        if not isinstance(page, dict):
            return f"its page '{page_id}' is not an object"
    if not isinstance(fields.get("root_page_ids", []), list):
        return 'its "root_page_ids" is not a list'
    return None


def workspace_from_dict(data: dict[str, Any]) -> Workspace:
    return Workspace(
        id=data["id"],
        name=data["name"],
        status=data.get("status", "active"),
        root_page_ids=list(data.get("root_page_ids", [])),
        pages={page_id: page_from_dict(page_data) for page_id, page_data in data.get("pages", {}).items()},
        created_at=data.get("created_at", ""),
        updated_at=data.get("updated_at", ""),
        guidance_config=dict(data.get("guidance_config", {})),
        deleted=_deleted_from(data.get("deleted")),
    )
