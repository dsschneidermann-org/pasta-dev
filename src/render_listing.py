"""The web UI's listings of a workspace tree: the workspace page's rows and board views and the page
view's nav. Pure: a Store.tree() result in, an HTML string out.

Grouping by status category is display only. The stored child order holds inside every group, and the
tree payload is read, never changed.
"""

from __future__ import annotations

import html
from typing import Any

from .pagetypes._registry import get_page_type
from .render_html import status_chip_html, type_tag_html
from .status_category import CATEGORY_LABELS, CATEGORY_ORDER, ENDED, category_of, has_lifecycle

_NO_PAGES = '<p class="empty">No pages.</p>'


def _escape(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _href(workspace_id: str, node: dict[str, Any], show_archived: bool) -> str:
    query = "?archived=true" if show_archived else ""
    return f"/{_escape(workspace_id)}/page/{_escape(node['id'])}{query}"


def _category(node: dict[str, Any]) -> str:
    return category_of(get_page_type(node["type"]), node["status"])


def _is_toc(node: dict[str, Any]) -> bool:
    return node["type"] == "toc"


def _is_reference_toc(toc: dict[str, Any]) -> bool:
    """A toc none of whose children has a lifecycle - documents, architecture, ADRs - lists them in
    their stored order rather than grouped by status."""
    return not any(has_lifecycle(get_page_type(child["type"])) for child in toc["children"])


def _groups(children: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The children split by category in display order, leaving out empty categories and keeping the
    stored order inside each."""
    by_category: dict[str, list[dict[str, Any]]] = {}
    for child in children:
        by_category.setdefault(_category(child), []).append(child)
    return [(category, by_category[category]) for category in CATEGORY_ORDER if category in by_category]


def _flag(node: dict[str, Any]) -> str:
    return '<strong class="archived-flag">(A)</strong> ' if node.get("archived") else ""


def _tree_html(tree: dict[str, Any], show_archived: bool, compact: bool) -> str:
    """The rows walk, in full for the workspace page or compact for the nav."""
    workspace_id = str(tree.get("workspaceId"))

    def link(node: dict[str, Any]) -> str:
        href = _href(workspace_id, node, show_archived)
        title = f'<span class="row-title">{_flag(node)}{_escape(node["title"])}</span>'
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
        opened = "" if category == ENDED else " open"
        return (f'<details class="group" id="{prefix}-{_escape(toc["id"])}-{category}" '
                f'data-category="{category}" data-morph-keep="open"{opened}><summary>'
                f'<span class="dot" data-category="{category}" aria-hidden="true"></span>'
                f'{CATEGORY_LABELS[category]} <span class="count">{len(members)}</span></summary>'
                f"{rows(members)}</details>")

    def row(node: dict[str, Any]) -> str:
        children = node["children"]
        if not children:
            below = ""
        elif _is_toc(node) and not _is_reference_toc(node):
            below = "".join(group(node, category, members) for category, members in _groups(children))
        else:
            below = rows(children)
        if _is_toc(node):
            return f'<li class="row row-toc">{link(node)}{below}</li>'
        return f'<li class="row" data-category="{_category(node)}">{link(node)}{below}</li>'

    def rows(nodes: list[dict[str, Any]]) -> str:
        return f'<ul class="rows">{"".join(row(node) for node in nodes)}</ul>'

    wrapper = "row-tree compact" if compact else "row-tree"
    return f'<div class="{wrapper}">{rows(tree.get("nodes", []))}</div>'


def render_rows_html(tree: dict[str, Any], show_archived: bool = False) -> str:
    """The workspace page's rows view: each page a row of its status chip, type tag and title, the
    whole row its link, with a work toc's children grouped under To do, In progress and Ended, Ended
    collapsed."""
    if not tree.get("nodes"):
        return _NO_PAGES
    return _tree_html(tree, show_archived, compact=False)


def render_nav_html(tree: dict[str, Any], show_archived: bool = False) -> str:
    """The page view's nav: the rows in compact form, a category dot and the title, with the page's
    type and status in its tooltip."""
    if not tree.get("nodes"):
        return ""
    return _tree_html(tree, show_archived, compact=True)


def render_board_html(tree: dict[str, Any], show_archived: bool = False) -> str:
    raise NotImplementedError
