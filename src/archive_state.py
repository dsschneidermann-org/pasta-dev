"""Which pages of a workspace are live, and which root each other page belongs to.

The one rule every surface reads: the cleanup sweep, the archive listing, search, the tree, the
timeline and the link markers. It follows root_page_ids and child_ids only - the structure the tree
renders from - and never parent_id, so a stale parent pointer can neither hide a page nor condemn one.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import Workspace


@dataclass(frozen=True)
class ArchiveState:
    live: frozenset[str]                 # reached from root_page_ids with no archived page on the path
    archive_roots: tuple[str, ...]       # archived pages a live path reaches, depth-first in stored order
    disconnected_roots: tuple[str, ...]  # heads of the subtrees nothing reaches, in stored order
    root_of: dict[str, str]              # every page that is not live -> its root; a root maps to itself
    members: dict[str, frozenset[str]]   # every root -> the root and every page beneath it

    def is_live(self, page_id: str) -> bool:
        return page_id in self.live

    def is_root(self, page_id: str) -> bool:
        return self.root_of.get(page_id) == page_id

    def is_disconnected_root(self, page_id: str) -> bool:
        return page_id in self.disconnected_roots

    def subtree(self, root_id: str) -> frozenset[str]:
        """The root and every page listed beneath it; empty for a page that is no root."""
        return self.members.get(root_id, frozenset())


def archive_state(workspace: Workspace) -> ArchiveState:
    """Walk the live tree, then each archive root, then whatever is left: an unassigned page no other
    unassigned page lists heads a disconnected subtree, and a pure child_ids cycle is headed by its
    first page in stored order. Each page is visited once and a dangling id is skipped."""
    pages = workspace.pages
    live: set[str] = set()
    archive_roots: list[str] = []
    root_of: dict[str, str] = {}
    reached: set[str] = set()            # every page the live walk reached: the live pages and the archive roots

    stack = list(reversed(workspace.root_page_ids))
    while stack:
        page_id = stack.pop()
        page = pages.get(page_id)
        if page is None or page_id in reached:
            continue
        reached.add(page_id)
        if page.archived:
            archive_roots.append(page_id)
        else:
            live.add(page_id)
            stack.extend(reversed(page.child_ids))

    def claim_subtree_for_root(root: str) -> None:
        root_of[root] = root
        stack = list(reversed(pages[root].child_ids))
        while stack:
            page_id = stack.pop()
            page = pages.get(page_id)
            # A live page (or an archive root) found here is double parented: the live walk already
            # reached it through another parent, so it keeps that place.
            if page is None or page_id in reached or page_id in root_of:
                continue
            root_of[page_id] = root
            stack.extend(reversed(page.child_ids))

    for root in archive_roots:
        claim_subtree_for_root(root)

    remaining = [page_id for page_id in pages if page_id not in reached and page_id not in root_of]
    children_of_remaining = {child for page_id in remaining for child in pages[page_id].child_ids}
    disconnected_roots: list[str] = []
    for page_id in [*(p for p in remaining if p not in children_of_remaining), *remaining]:
        if page_id not in root_of:
            disconnected_roots.append(page_id)
            claim_subtree_for_root(page_id)

    members: dict[str, set[str]] = {}
    for page_id, root in root_of.items():
        members.setdefault(root, set()).add(page_id)
    return ArchiveState(frozenset(live), tuple(archive_roots), tuple(disconnected_roots), root_of,
                        {root: frozenset(page_ids) for root, page_ids in members.items()})
