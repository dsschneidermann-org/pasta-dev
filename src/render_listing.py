"""The web UI's listings of a workspace tree: the workspace page's rows and board views, the page
view's nav, and the archive banner. Pure: a store.tree() or store.archive_tree() result in, an HTML string out.

Grouping by status category is display only. The stored child order holds inside every group, and the
tree payload is read, never changed.
"""

from __future__ import annotations

import html
from typing import Any

from .pagetypes._registry import get_page_type, is_auto_child_type
from .render_html import status_chip_html, type_status_html, type_tag_html
from .status_category import CATEGORY_LABELS, CATEGORY_ORDER, ENDED, category_of, has_lifecycle

_NO_PAGES = '<p class="empty">No pages.</p>'


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _href(workspace_id: str, node: dict[str, Any]) -> str:
    return f"/{_escape(workspace_id)}/page/{_escape(node['id'])}"


def _category(node: dict[str, Any]) -> str:
    return category_of(get_page_type(node["type"]), node["status"])


def _is_toc(node: dict[str, Any]) -> bool:
    return node["type"] == "toc"


def _is_reference_toc(toc: dict[str, Any]) -> bool:
    """A toc none of whose children has a lifecycle - documents, architecture, ADRs - lists them in
    their stored order rather than grouped by status."""
    child_types = {child["type"] for child in toc["children"]}
    return not any(has_lifecycle(get_page_type(page_type)) for page_type in child_types)


def _groups(children: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The children split by category in display order, leaving out empty categories and keeping the
    stored order inside each."""
    by_category: dict[str, list[dict[str, Any]]] = {}
    for child in children:
        by_category.setdefault(_category(child), []).append(child)
    return [(category, by_category[category]) for category in CATEGORY_ORDER if category in by_category]


def _is_pinned(parent: dict[str, Any] | None, node: dict[str, Any]) -> bool:
    """Whether `node` is a pinned auto-child of `parent`, the node it is listed under. A pinned page
    is archived with its parent, never on its own. A toc declares no auto-children, so it is not asked."""
    return (parent is not None and not _is_toc(parent)
            and is_auto_child_type(get_page_type(parent["type"]), node["type"]))


def _post(workspace_id: str, node: dict[str, Any], verb: str, button: str) -> str:
    return (f'<form class="row-action" method="post" action="/{_escape(workspace_id)}/page/{_escape(node["id"])}/{verb}">'
            f"{button}</form>")


def _actions(workspace_id: str, node: dict[str, Any], parent: dict[str, Any] | None, archive: bool,
             card: bool) -> str:
    """A row's or card's buttons, always shown. Live: Archive, on a page that is no toc and no pinned
    child. Archive: Restore and Keep, on an archive root that is not pinned, Keep pressed while it is
    kept and not set to delete; a row stacks Restore over Keep, a card puts Keep left of Restore.
    Anything else - a toc, a page beneath a root - has none."""
    if not archive:
        if _is_toc(node) or _is_pinned(parent, node):
            return ""
        buttons = [_post(workspace_id, node, "archive",
                         '<button type="submit" class="row-button row-button-archive">Archive</button>')]
    else:
        state = node.get("archive")
        if state is None or state["pinned"]:
            return ""
        pressed = state["kept"] and not state["deleteScheduled"]
        restore = _post(workspace_id, node, "unarchive",
                        '<button type="submit" class="row-button row-button-restore">Restore</button>')
        aria_pressed = "true" if pressed else "false"
        keep = _post(workspace_id, node, "unkeep" if pressed else "keep",
                     f'<button type="submit" class="row-button row-button-keep" aria-pressed="{aria_pressed}">Keep</button>')
        buttons = [keep, restore] if card else [restore, keep]
    return f'<div class="{"card-actions" if card else "row-actions"}">{"".join(buttons)}</div>'


def _line(node: dict[str, Any], card: bool) -> str:
    """The one line under an archive root's title: "archived" and its date, then what is set for it.
    A deletion wins over Keep, since it is what the sweep will do; a card says it short. Nothing for
    any node that is not an archive root."""
    state = node.get("archive")
    if state is None:
        return ""
    when = f"archived {_escape(state['archivedAt'][:10])}" if state["archivedAt"] else "archived"
    if state["deleteScheduled"]:
        if card:
            text = "set to delete"
        elif state["expiresAt"]:
            text = f"set to delete, goes after {_escape(state['expiresAt'][:16].replace('T', ' '))} UTC"
        else:
            text = "set to delete, goes about five days after the next hourly sweep"
        what = f' · <span class="meta-delete">{text}</span>'
    elif state["kept"]:
        what = f' · <span class="meta-keep">{"set to keep" if card else "set to keep in archive"}</span>'
    else:
        what = ""
    return f'<p class="row-meta">{when}{what}</p>'


def _tree_html(tree: dict[str, Any], archive: bool, compact: bool) -> str:
    """The rows walk, in full for the workspace page or compact for the nav."""
    workspace_id = str(tree.get("workspaceId"))

    def link(node: dict[str, Any]) -> str:
        title = f'<span class="row-title">{_escape(node["title"])}</span>'
        if node.get("disconnected"):
            # The Disconnected pages section is no page, so its heading links nowhere.
            blank = ('<span class="dot dot-blank" aria-hidden="true"></span>' if compact
                     else '<span class="tag-status tag-blank" aria-hidden="true"></span>')
            return f'<span class="row-link">{blank}{title}</span>'
        href = _href(workspace_id, node)
        if compact:
            tooltip = _escape(f"{node['type']} · {node['status']}")
            dot = ('<span class="dot dot-blank" aria-hidden="true"></span>' if _is_toc(node) else
                   f'<span class="dot" data-category="{_category(node)}" aria-hidden="true"></span>')
            return f'<a class="row-link" href="{href}" title="{tooltip}">{dot}{title}</a>'
        status = ('<span class="tag-status tag-blank" aria-hidden="true"></span>' if _is_toc(node) else
                  status_chip_html(node["status"], _category(node)))
        return f'<a class="row-link" href="{href}">{status}{type_tag_html(node["type"])}{title}</a>'

    def group(toc: dict[str, Any], category: str, members: list[dict[str, Any]]) -> str:
        prefix = "nav-group" if compact else "rows-group"
        opened = "" if category == ENDED and not archive else " open"
        return (f'<details class="group" id="{prefix}-{_escape(toc["id"])}-{category}" '
                f'data-category="{category}" data-morph-keep="open"{opened}><summary>'
                f'<span class="dot" data-category="{category}" aria-hidden="true"></span>'
                f'{CATEGORY_LABELS[category]} <span class="count">{len(members)}</span></summary>'
                f"{rows(members, toc)}</details>")

    def row(node: dict[str, Any], parent: dict[str, Any] | None) -> str:
        children = node["children"]
        if not children:
            below = ""
        elif _is_toc(node) and not _is_reference_toc(node):
            below = "".join(group(node, category, members) for category, members in _groups(children))
        else:
            below = rows(children, node)
        if compact:
            head = link(node)
        else:
            head = (f'<div class="row-line">{link(node)}{_actions(workspace_id, node, parent, archive, card=False)}'
                    f"</div>{_line(node, card=False)}")
        if _is_toc(node):
            return f'<li class="row row-toc">{head}{below}</li>'
        return f'<li class="row" data-category="{_category(node)}">{head}{below}</li>'

    def rows(nodes: list[dict[str, Any]], parent: dict[str, Any] | None) -> str:
        return f'<ul class="rows">{"".join(row(node, parent) for node in nodes)}</ul>'

    wrapper = "row-tree compact" if compact else "row-tree"
    return f'<div class="{wrapper}">{rows(tree.get("nodes", []), None)}</div>'


def render_rows_html(tree: dict[str, Any], archive: bool = False) -> str:
    """The workspace page's rows view: each page a row of its status chip, type tag and title as one
    link, then its buttons, with a work toc's children grouped under To do, In progress and Ended,
    Ended collapsed. In the archive every group is open and each archive root has its line under
    the title."""
    if not tree.get("nodes"):
        return _NO_PAGES
    return _tree_html(tree, archive, compact=False)


def render_nav_html(tree: dict[str, Any], archive: bool = False) -> str:
    """The page view's nav: the rows in compact form, a category dot and the title, with the page's
    type and status in its tooltip."""
    if not tree.get("nodes"):
        return ""
    return _tree_html(tree, archive, compact=True)


def _count(count: int, noun: str) -> str:
    return f"{count} {noun if count == 1 else noun + 's'}"


def _descendants(node: dict[str, Any]) -> int:
    return sum(1 + _descendants(child) for child in node["children"])


def _card(workspace_id: str, node: dict[str, Any], parent: dict[str, Any] | None, archive: bool) -> str:
    category = _category(node)
    beneath = _descendants(node)
    below = f'<span class="card-below">{_count(beneath, "page")} beneath</span>' if beneath else ""
    title = _escape(node["title"])
    return (f'<li class="card" data-category="{category}">'
            f'<p class="card-meta">{type_status_html(node["type"], node["status"], category)}</p>'
            f'<h4 class="card-title" title="{title}">'
            f'<a href="{_href(workspace_id, node)}">{title}</a></h4>{below}'
            f'{_line(node, card=True)}{_actions(workspace_id, node, parent, archive, card=True)}</li>')


def _board(workspace_id: str, heading: dict[str, Any], pages: list[dict[str, Any]],
           parent: dict[str, Any] | None, archive: bool, reference: bool) -> str:
    """One board: `heading` titles it, and `pages` are its cards - a column per category, or one grid
    for a reference toc."""
    def cards(members: list[dict[str, Any]]) -> str:
        return f'<ul class="cards">{"".join(_card(workspace_id, page, parent, archive) for page in members)}</ul>'

    if not pages:
        summary, body = "", f'<div class="board">{_NO_PAGES}</div>'
    elif reference:
        summary = f'<span class="board-count">{_count(len(pages), "page")}</span>'
        body = f'<div class="board board-reference">{cards(pages)}</div>'
    else:
        groups = _groups(pages)
        summary = "   ".join((f'<span class="board-count" data-category="{category}">'
                               f'{len(members)} {CATEGORY_LABELS[category].lower()}</span>')
                              for category, members in groups)
        # Every category gets its column, an empty one included, so the board keeps its shape.
        members_by_category = dict(groups)
        columns = "".join((f'<section class="board-col" data-category="{category}"'
                           f'{"" if members else " data-empty=\"true\""}><h3 class="board-col-title">'
                           f'<span class="dot" data-category="{category}" aria-hidden="true"></span>'
                           f'{CATEGORY_LABELS[category]} <span class="count">{len(members)}</span></h3>'
                           f"{cards(members)}</section>")
                          for category, members in ((category, members_by_category.get(category, []))
                                                    for category in CATEGORY_ORDER))
        body = f'<div class="board">{columns}</div>'
    heading_title = (_escape(heading["title"]) if heading.get("disconnected")
                     else f'<a href="{_href(workspace_id, heading)}">{_escape(heading["title"])}</a>')
    return (f'<section class="toc-board"><h2 class="toc-board-title">{heading_title}'
            f'<span class="board-summary">{summary}</span></h2>{body}</section>')


def _boards(tree: dict[str, Any]) -> list[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None, bool]]:
    """The board view's boards in order: each one's heading, its pages, the parent its cards are listed
    under, and whether it is a reference toc's single grid. A toc's board holds its direct children; a
    top-level page that is no toc is a board of one."""
    return [(node, node["children"], node, _is_reference_toc(node)) if _is_toc(node)
            else (node, [node], None, False)
            for node in tree.get("nodes", [])]


def board_counts(tree: dict[str, Any]) -> dict[str, int]:
    """How many pages the board view puts in To do, In progress and Ended, over every board that is not
    a reference toc's grid. Every category is a key, 0 when empty."""
    counts = dict.fromkeys(CATEGORY_ORDER, 0)
    for _heading, pages, _parent, reference in _boards(tree):
        if not reference:
            for category, members in _groups(pages):
                counts[category] += len(members)
    return counts


def render_board_html(tree: dict[str, Any], archive: bool = False) -> str:
    """The workspace page's board view: a board per top-level toc, with a column per category of its
    pages, or one grid for a reference toc. A top-level page that is no toc gets a board of its own."""
    if not tree.get("nodes"):
        return _NO_PAGES
    workspace_id = str(tree.get("workspaceId"))
    return "".join(_board(workspace_id, heading, pages, parent, archive, reference)
                   for heading, pages, parent, reference in _boards(tree))


def render_archive_banner_html(tree: dict[str, Any]) -> str:
    """The archive banner over a store.archive_tree() result: how many archive roots, how many pages
    beneath them, how many kept and how many set to delete, and the Set whole archive to delete form.
    The form names its candidates - the roots not kept, not already set to delete and not pinned - and
    each is checked again when the form lands. With nothing archived it says so and has no form."""
    roots: list[dict[str, Any]] = []

    def collect(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            if "archive" in node:
                roots.append(node)
            else:
                collect(node["children"])

    collect(tree.get("nodes", []))
    head = '<section id="archive-banner" class="archive-banner" aria-label="Archive"><h2>Archive</h2>'
    if not roots:
        return f"{head}<p>Nothing is archived.</p></section>"
    states = [root["archive"] for root in roots]
    beneath = sum(_descendants(root) for root in roots)
    kept = sum(1 for state in states if state["kept"] and not state["deleteScheduled"])
    scheduled = sum(1 for state in states if state["deleteScheduled"])
    candidates = [root["id"] for root, state in zip(roots, states)
                  if not state["kept"] and not state["deleteScheduled"] and not state["pinned"]]
    inputs = "".join(f'<input type="hidden" name="ids" value="{_escape(page_id)}">' for page_id in candidates)
    disabled = "" if candidates else " disabled"
    workspace_id = str(tree.get("workspaceId"))
    return (f"{head}<p>{_count(len(roots), 'archived page')} with {beneath} beneath. "
            f"{kept} set to keep, {scheduled} set to delete.</p>"
            f'<form id="delete-all-form" method="post" action="/{_escape(workspace_id)}/archive/schedule-delete">'
            f'{inputs}<button type="submit"{disabled}>Set whole archive to delete</button></form></section>')
