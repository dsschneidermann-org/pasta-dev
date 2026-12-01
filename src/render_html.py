"""Structured HTML rendering of one page for the web view. Pure: model objects and page types
in, an HTML string out.

A second render path, deliberately: the Markdown renderer is a returned contract and stays as it
is. This one exists because a list element carrying several fields reads badly as one flattened
bullet - here each element gets its own titled block with labelled rows.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from wenmode import Wenmode
from wenmode.presets import github

from .model import JSONValue, Page
from .pagetypes.core.specs import BLOCKS, LIST, PROSE, SCALAR
from .pagetypes.core.fields import FieldSpec, SectionSpec, block_element_fields, title_element_field
from .pagetypes.core.pagetype import PageType
from .pagetypes._registry import get_page_type, is_auto_child_type
from .render import WEB_ONLY_NOTE, MarkdownPart, RefContext, checkbox_state, render_blocks
from .status_category import category_of

# The one Markdown-to-HTML engine, defined here because this is where HTML is produced.
md2html = Wenmode(github())


# Shown for an empty field, so a page's shape is visible before it is filled.
_NONE_HTML = '<p class="empty">None.</p>'

# Follows the label of a strip entry that opens another page, setting it apart from the
# anchors that only scroll this one.
_PAGE_LINK_MARK = "&nbsp;\N{LINK SYMBOL}"

_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


def _escape(value: Any) -> str:
    """An author-provided leaf, safe to place directly into the emitted HTML."""
    return html.escape(str(value), quote=True)


def _text_html(text: str) -> str:
    """Author plain text as escaped paragraphs: blank lines separate paragraphs, and a single
    newline inside one becomes a space, the way a Markdown reflow reads it today."""
    paragraphs: list[str] = []
    for block in _PARAGRAPH_BREAK.split(text.strip()):
        joined = " ".join(line.strip() for line in block.splitlines() if line.strip())
        if joined:
            paragraphs.append(f"<p>{_escape(joined)}</p>")
    return "".join(paragraphs)


def _url_link(value: str) -> str:
    """A field named `url` as a clickable link that opens in a new tab. The value is escaped for
    both the href and the visible text, so an author-provided leaf stays safe to place directly in
    the emitted HTML; the new tab carries no opener reference back to this page."""
    escaped = _escape(value)
    return f'<a href="{escaped}" target="_blank" rel="noopener noreferrer">{escaped}</a>'


def type_tag_html(page_type: str) -> str:
    """A page's type, as the muted tag that leads its chip."""
    return f'<span class="tag-type">{_escape(page_type)}</span>'


def status_chip_html(status: str, category: str) -> str:
    """A page's status, as a chip coloured by its status category."""
    return f'<span class="tag-status" data-category="{_escape(category)}">{_escape(status)}</span>'


def type_status_html(page_type: str, status: str, category: str) -> str:
    """The one styling of a page's type and status on every web view: its type tag, then its status
    chip."""
    return f"{type_tag_html(page_type)} {status_chip_html(status, category)}"


@dataclass(frozen=True)
class ElementView:
    """One list element decomposed for display, before any HTML exists.

    A row value of None means the field is declared but empty.
    """
    element_id: str
    index: int
    title: str | None
    check: str | None
    status: str | None
    rows: tuple[tuple[str, str | None], ...]
    # declared block fields, in declared order, rendered after the plain rows
    block_rows: tuple[tuple[str, tuple[dict[str, Any], ...]], ...] = ()


def element_view(element: dict[str, Any], index: int, field_spec: FieldSpec) -> ElementView:
    """Decompose one stored element for display. The single home of the title, row and checkbox
    rules: an element is headed by the field its type declares as the heading (`title` or `name`)
    and by no other, so every element of one field renders with the same shape whatever its
    values are - a list whose type declares neither is headed by its ordinal alone."""
    declared = field_spec.element_fields or ()
    # A block-bearing field is neither a heading nor a plain row - it has its own tuple.
    block_fields = block_element_fields(field_spec)
    # The declared heading field, consumed by the heading and never repeated as a row - so a
    # field's row set is fixed by its declaration and does not move with an author's edits.
    title_key = title_element_field(field_spec)
    # Declared order first, then any stored key the type does not declare, so nothing on the
    # element is hidden. `id` is structural and `status` has its own chip.
    extra = [key for key in element if key not in ("id", "status") and key not in declared]
    keys = [key for key in declared
            if key not in ("status", title_key) and key not in block_fields] + extra

    raw_status = element.get("status")
    status = raw_status if isinstance(raw_status, str) else None

    # An empty heading value leaves the element with its ordinal alone; the field stays the
    # heading either way, so it never reappears as a row.
    head = element.get(title_key) if title_key is not None else None
    title = (str(head).strip() or None) if head is not None else None

    def row_value(key: str) -> str | None:
        value = element.get(key)
        if value is None:
            return None
        text = str(value)
        return text if text.strip() else None

    return ElementView(
        element_id=str(element.get("id") or ""),
        index=index,
        title=title,
        check=checkbox_state(status, field_spec.element_fsm),
        status=status,
        rows=tuple((key, row_value(key)) for key in keys),
        block_rows=tuple((key, tuple(element.get(key) or ()))
                         for key in declared if key in block_fields),
    )


# The checkbox glyphs: a ballot box with a check, and an empty ballot box.
_CHECK_GLYPH = {"done": "&#9745;", "todo": "&#9744;"}


def _element_html(view: ElementView, ref_context: RefContext | None) -> str:
    """One decomposed element: an ordinal, an optional checkbox and title, an optional status
    chip, and a labelled row per remaining field. The ordinal links to the element's own anchor,
    so one item of a long list can be pointed at, and any value naming a page becomes a link to
    it rather than a bare id."""
    anchor = f' id="element-{_escape(view.element_id)}"' if view.element_id else ""
    if view.element_id:
        index = (f'<a class="element-index" href="#element-{_escape(view.element_id)}">'
                 f"{view.index}</a>")
    else:
        index = f'<span class="element-index">{view.index}</span>'
    head = [index]
    if view.check is not None:
        head.append(f'<span class="element-check" data-check="{view.check}">' +
                    f'{_CHECK_GLYPH[view.check]}</span>')
    if view.title is not None:
        titled = _page_link(view.title, ref_context)
        head.append(f'<h3 class="element-title">{titled or _escape(view.title)}</h3>')
    if view.status is not None:
        head.append(f'<span class="element-status">{_escape(view.status)}</span>')
    cells: list[str] = []
    for label, value in view.rows:
        if value is None:
            cell = '<dd class="empty">&mdash;</dd>'
        else:
            linked = _page_link(value, ref_context) or (_url_link(value) if label == "url" else None)
            cell = f"<dd><p>{linked}</p></dd>" if linked else f"<dd>{_text_html(value)}</dd>"
        cells.append(f"<dt>{_escape(label)}</dt>" + cell)
    for label, blocks in view.block_rows:
        # Rich content takes the same Markdown route a page-level blocks field takes, so a code
        # block, a nested list and an inline page ref all read the same wherever they are written.
        markdown = render_blocks(list(blocks), ref_context) if blocks else None
        cell = (f'<dd class="element-blocks">{md2html.render(markdown)}</dd>' if markdown
                else '<dd class="empty">&mdash;</dd>')
        cells.append(f"<dt>{_escape(label)}</dt>" + cell)
    rows = "".join(cells)
    body = f'<dl class="field-rows">{rows}</dl>' if rows else ""
    return (f'<li class="element"{anchor}>'
            f'<div class="element-head">{"".join(head)}</div>{body}</li>')


def _list_html(field_spec: FieldSpec, elements: list[dict[str, Any]],
               ref_context: RefContext | None) -> str:
    """A list field as an ordered stack of element blocks."""
    items = "".join(_element_html(element_view(element, index, field_spec), ref_context)
                    for index, element in enumerate(elements, start=1))
    return f'<ol class="element-list">{items}</ol>'


def _field_html(field_spec: FieldSpec, value: Any, ref_context: RefContext | None) -> str:
    """One field as HTML, or the empty fallback when it holds no content. A scalar keeps its
    label either way, so the field stays named even when unset."""
    if field_spec.kind == SCALAR:
        if value in (None, ""):
            shown = '<dd class="empty">None.</dd>'
        elif field_spec.key == "url":
            shown = f"<dd>{_url_link(str(value))}</dd>"
        else:
            shown = f"<dd>{_escape(value)}</dd>"
        return f'<dl class="field-rows"><dt>{_escape(field_spec.key)}</dt>{shown}</dl>'
    if field_spec.kind == PROSE:
        return _text_html(str(value)) if value else _NONE_HTML
    if field_spec.kind == LIST:
        return _list_html(field_spec, value, ref_context) if value else _NONE_HTML
    if field_spec.kind == BLOCKS:
        # Rich content - headings, code, tables, quotes, inline page refs - keeps the Markdown
        # pipeline, applied to a fragment for this one field rather than the whole document.
        markdown = render_blocks(value, ref_context) if value else None
        return md2html.render(markdown) if markdown else _NONE_HTML
    return _NONE_HTML


def _web_only_html(field_spec: FieldSpec) -> str:
    """A web-only fixed field: the not-visible-to-agents note, then its declared text."""
    return (f'<p class="web-only-note">{WEB_ONLY_NOTE}</p>'
            f"{_text_html(field_spec.fixed or '')}")


def _page_href(page_id: str, ref_context: RefContext) -> str:
    """The escaped web route of a page."""
    return f"/{_escape(ref_context.workspace_id)}/page/{_escape(page_id)}"


def _page_link(page_id: str, ref_context: RefContext | None) -> str | None:
    """The titled `type · status` link for a page id, or None when it resolves to no page.

    A page id reaches the reader in more places than a child or a reference edge: a list element
    field can hold one too, and there it is stored as ordinary text. Resolving on the value rather
    than on a declared field kind means any such field reads as its target rather than as an id.

    An archived target is marked before the link, so wherever a page is named the reader can see
    that it has been archived without following it.
    """
    if ref_context is None or page_id not in ref_context.titles:
        return None
    flag = ('<strong class="archived-flag">(A)</strong> '
            if page_id in ref_context.archived_ids else "")
    type_tag, status = ref_context.types[page_id], ref_context.statuses[page_id]
    return (f"{flag}" +
            f'<a href="{_page_href(page_id, ref_context)}">' +
            f"{_escape(ref_context.titles[page_id])}</a> " +
            type_status_html(type_tag, status, category_of(get_page_type(type_tag), status)))


def _link_html(page_id: str, ref_context: RefContext | None,
               role: str | None = None) -> str:
    """One link row: the target page as a titled link, with an optional edge role after it. A target
    that is gone is marked (D) before its id; without a context the id stands alone."""
    suffix = f' <span class="link-role">{_escape(role)}</span>' if role is not None else ""
    link = _page_link(page_id, ref_context)
    if link is None:
        link = (f'<strong class="deleted-flag">(D)</strong> {_escape(page_id)}' if ref_context is not None
                else _escape(page_id))
    return f"<li>{link}{suffix}</li>"


def _children_html(page: Page, ref_context: RefContext | None, toc_listing: bool = False) -> str:
    """The page's direct children as links, the live ones first. A live toc's listing leaves out the
    children that are not live; an archived toc lists them all."""
    def not_live(child_id: str) -> bool:
        return ref_context is not None and (child_id in ref_context.archived_ids
                                            or child_id not in ref_context.titles)

    hide = toc_listing and ref_context is not None and page.id not in ref_context.archived_ids
    rows = [_link_html(child_id, ref_context)
            for child_id in sorted(page.child_ids, key=not_live)
            if not (hide and not_live(child_id))]
    return f'<ul class="link-list">{"".join(rows)}</ul>' if rows else _NONE_HTML


def _references_html(page: Page, ref_context: RefContext | None) -> str:
    """The page's outgoing reference edges, each the target link plus its role."""
    rows = [_link_html(link["to"], ref_context, link["role"]) for link in page.links]
    return f'<ul class="link-list">{"".join(rows)}</ul>' if rows else _NONE_HTML


def _section_count(section: SectionSpec, page: Page) -> int:
    """How many list elements the section holds, across all its list fields."""
    total = 0
    for field_spec in section.fields:
        if field_spec.kind == LIST:
            value = page.sections.get(section.key, {}).get(field_spec.key)
            total += len(value) if value else 0
    return total


def _pinned_child_ids(page_type: PageType, page: Page, ref_context: RefContext) -> list[str]:
    """The page's direct children its type auto-creates, in stored child order."""
    return [child_id for child_id in page.child_ids
            if child_id in ref_context.types
            and is_auto_child_type(page_type, ref_context.types[child_id])]


def _contents_html(page_type: PageType | None, sections: Iterable[SectionSpec], page: Page,
                   ref_context: RefContext | None) -> str:
    """A strip of links to every section, each carrying its element count when it has one, so a
    page of long lists can be navigated without scrolling it. The strip opens with the page's
    parent, ends its in-page anchors with one to the bottom of the page, and closes with the
    children its type pins, linked by title."""
    links: list[str] = []
    if ref_context is not None and page.parent_id is not None and page.parent_id in ref_context.titles:
        links.append(f'<a href="{_page_href(page.parent_id, ref_context)}">Parent{_PAGE_LINK_MARK}</a>')
    for section in sections:
        count = _section_count(section, page)
        badge = f'<span class="count">{count}</span>' if count else ""
        links.append(f'<a href="#section-{_escape(section.key)}">' +
                     f"{_escape(section.name)}{badge}</a>")
    links.append('<a href="#section-references">References</a>')
    links.append('<a href="#section-children">Child pages</a>')
    links.append('<a href="#footer">Bottom</a>')
    if ref_context is not None and page_type is not None:
        links += [f'<a href="{_page_href(child_id, ref_context)}">' +
                  f"{_escape(ref_context.titles[child_id])}{_PAGE_LINK_MARK}</a>"
                  for child_id in _pinned_child_ids(page_type, page, ref_context)]
    return f'<nav class="page-contents" aria-label="Sections">{"".join(links)}</nav>'


def _section_html(section: SectionSpec, page: Page, ref_context: RefContext | None) -> str:
    count = _section_count(section, page)
    badge = f' <span class="count">{count}</span>' if count else ""
    fields = "".join(
        f'<div class="field field-{field_spec.kind} field-web-only">{_web_only_html(field_spec)}</div>'
        if field_spec.web_only else
        f'<div class="field field-{field_spec.kind}">' +
        f"{_field_html(field_spec, page.sections.get(section.key, {}).get(field_spec.key), ref_context)}" +
        "</div>"
        for field_spec in section.fields
    )
    return (f'<section class="page-section" id="section-{_escape(section.key)}">'
            f'<h2 class="section-title">{_escape(section.name)}{badge}</h2>{fields}</section>')


def _page_head_html(page: Page, page_type: PageType | None) -> str:
    """The page's title over its type, status chip and revision."""
    revision = ""
    if page.status_revision_token is not None:
        revision = (f'<span class="page-meta-sep">&nbsp;·&nbsp;rev&nbsp;</span>'
                    f'<span class="page-revision">{_escape(page.status_revision_token)}</span>')
    # Two non-breaking spaces balance the separator before the revision on the chip's other side.
    chip = status_chip_html(page.status, category_of(page_type, page.status))
    return (f'<header class="page-head"><h1 class="page-title">{_escape(page.title)}</h1>'
            f'<p class="page-meta">{type_tag_html(page.type)}&nbsp;&nbsp;{chip}{revision}</p></header>')


def _tail_html(page: Page, ref_context: RefContext | None) -> str:
    """The `References` and `Child pages` sections that close a page."""
    return ('<section class="page-section" id="section-references">'
            '<h2 class="section-title">References</h2>'
            f"{_references_html(page, ref_context)}</section>"
            '<section class="page-section" id="section-children">'
            '<h2 class="section-title">Child pages</h2>'
            f"{_children_html(page, ref_context)}</section>")


def render_page_html(page: Page, page_type: PageType,
                     ref_context: RefContext | None = None) -> str:
    """One page as structured HTML: a header, a contents strip, every declared section and field,
    then `References` and `Child pages` - so a page's shape is visible before it is filled.

    A toc carries no subject matter and can hold no outgoing link, so it renders as its header and
    its child list alone: that list IS the table of contents.
    """
    head = _page_head_html(page, page_type)
    if page_type.tag == "toc":
        return (f'<article class="pasta-page">{head}'
                f"{_children_html(page, ref_context, toc_listing=True)}</article>")
    sections = "".join(_section_html(section, page, ref_context)
                       for section in page_type.sections)
    return (f'<article class="pasta-page">{head}'
            f"{_contents_html(page_type, page_type.sections, page, ref_context)}{sections}"
            f"{_tail_html(page, ref_context)}</article>")


# The block kinds the Markdown block renderer spells out: a stored list made only of them is
# rich content rather than a list of elements.
_RENDERED_BLOCK_KINDS = frozenset(
    {"heading", "paragraph", "code", "list", "quote", "table", "divider", "decision"})

# Shown under the error on a page whose type is not registered.
UNREGISTERED_TYPE_NOTE = (
    "This error stops the MCP from returning this page: renderPage, outline, describeMutations "
    "and mutatePageBatch refuse it, and getPage hands back only its raw stored state. The web "
    "wiki alone shows its stored fields, below.")


def _is_block(element: dict[str, JSONValue]) -> bool:
    kind = element.get("kind")
    return isinstance(kind, str) and kind in _RENDERED_BLOCK_KINDS


def _stored_field_spec(key: str, value: JSONValue) -> FieldSpec:
    """A field's declaration read off its stored value alone."""
    if isinstance(value, list):
        elements = [item for item in value if isinstance(item, dict)]
        if len(elements) == len(value):
            if elements and all(_is_block(element) for element in elements):
                return FieldSpec(key=key, kind=BLOCKS)
            element_fields = dict.fromkeys(field for element in elements for field in element
                                           if field not in ("id", "status"))
            return FieldSpec(key=key, kind=LIST, element_fields=tuple(element_fields))
    if isinstance(value, str) and "\n" in value.strip():
        return FieldSpec(key=key, kind=PROSE)
    return FieldSpec(key=key, kind=SCALAR)


def stored_section_specs(page: Page) -> tuple[SectionSpec, ...]:
    """The sections a page stored, declared from their values alone, for a page whose type is not
    registered to declare them. Sections and fields keep their stored order and are named by their
    keys: a list of block kinds is a blocks field, any other list of elements a list field naming
    every key its elements carry, a string of several lines prose, and anything else a scalar."""
    return tuple(SectionSpec(section_key, section_key,
                             tuple(_stored_field_spec(key, value) for key, value in fields.items()))
                 for section_key, fields in page.sections.items())


def render_unregistered_page_html(page: Page, error: str,
                                  ref_context: RefContext | None = None) -> str:
    """A page whose type is not registered, as only the web view shows it: its header, then the
    error that keeps it from the MCP with what that means, then every section it stored, declared
    from the stored values, and `References` and `Child pages`."""
    sections = stored_section_specs(page)
    alert = ('<div class="type-error" role="alert">'
             f'<p class="type-error-message">{_escape(error)}</p>'
             f"<p>{_escape(UNREGISTERED_TYPE_NOTE)}</p></div>")
    body = "".join(_section_html(section, page, ref_context) for section in sections)
    return (f'<article class="pasta-page">{_page_head_html(page, None)}{alert}'
            f"{_contents_html(None, sections, page, ref_context)}{body}"
            f"{_tail_html(page, ref_context)}</article>")


# The Markdown part roles the raw view styles, and the tags each is wrapped in.
_SOURCE_TAGS = {"page-title": ('<span class="page-title">', "</span>"),
                "section-title": ('<span class="section-title">', "</span>"),
                "field-name": ('<strong class="field-name">', "</strong>")}


def render_markdown_source_html(parts: Iterable[MarkdownPart]) -> str:
    """A page's agent Markdown as source text for the web's ?markdown=true view: every part
    HTML-escaped into one pre, with only the title line, section headings and scalar field names
    wrapped for styling. Nothing else is added, so the pre's text is the Markdown exactly and a
    copy of it pastes as real Markdown. The text starts with '# ', so the parser's drop of a
    newline right after <pre> never removes a character. A heading is an inline span, not an h2:
    an h2 is not allowed in a pre, and a block there would add line breaks to a copy.
    """
    body = "".join(f"{_SOURCE_TAGS[role][0]}{_escape(text)}{_SOURCE_TAGS[role][1]}"
                   if role in _SOURCE_TAGS else _escape(text)
                   for role, text in parts)
    return f'<article class="pasta-page raw-markdown"><pre class="markdown-source">{body}</pre></article>'
