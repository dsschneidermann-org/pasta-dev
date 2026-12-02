"""Unit tests for the structured HTML renderer (src.render_html)."""

import html
import re

from src.commands import apply_command, create_page
from src.model import Page
from src.pagetypes.core.specs import BLOCKS, LIST, PROSE, SCALAR, FSMSpec
from src.pagetypes.core.fields import FieldSpec, SectionSpec, _prose
from src.pagetypes.core.pagetype import PageType, get_pagetype_field
from src.pagetypes._registry import get_page_type
from src.render import RefContext, render_page, render_page_parts, section_specs_from_stored_shape
from src.render_html import (UNREGISTERED_TYPE_NOTE, WEB_ONLY_NOTE, _children_html, _field_html, _list_html,
                             _references_html, _text_html, element_view, render_markdown_source_html,
                             render_page_html, type_status_html)

CHILD = get_page_type("test-child")
FIELDS = get_page_type("test-fields")
LIFECYCLE = get_page_type("test-lifecycle")
BLOCKS_TYPE = get_page_type("test-blocks")


def _spec(page_type, section, field):
    return get_pagetype_field(page_type, section, field)


def _counter():
    state = {"n": 0}

    def factory(prefix: str) -> str:
        state["n"] += 1
        return f"{prefix}:{state['n']}" if prefix else f"el{state['n']}"

    return factory


def _context(archived=()):
    return RefContext(
        workspace_id="ws:demo",
        titles={"a:1": "Alpha", "b:2": "Beta"},
        types={"a:1": "test-fields", "b:2": "test-fields"},
        statuses={"a:1": "active", "b:2": "active"},
        archived_ids=frozenset(archived),
        escape_plain_text=True,
    )


def _page(**kwargs):
    base = dict(id="p:1", type="test-fields", title="P", status="active")
    base.update(kwargs)
    return Page(**base)


def test_element_view_heads_on_the_declared_name_field():
    spec = _spec(LIFECYCLE, "parts", "items")      # element_fields ('name',)
    view = element_view({"id": "c1", "name": "src/render_html.py"}, 1, spec)
    assert view.title == "src/render_html.py"
    assert view.index == 1 and view.element_id == "c1"
    assert view.rows == ()                          # the heading field is never also a row


def test_element_view_gives_no_heading_when_the_type_declares_none():
    spec = _spec(FIELDS, "items", "items")          # element_fields ('text', 'note', 'flagged')
    view = element_view({"id": "el1", "text": "Short enough to look like a title",
                         "note": "a note"}, 1, spec)
    assert view.title is None
    assert view.rows == (("text", "Short enough to look like a title"),
                         ("note", "a note"), ("flagged", None))


def test_element_view_shape_does_not_move_with_the_length_of_a_value():
    # The defect this rule replaced: a short value was promoted to a heading and disappeared from
    # the rows, so two elements of ONE list rendered with different structure.
    spec = _spec(FIELDS, "items", "items")
    short = element_view({"id": "el2", "text": "short"}, 1, spec)
    sprawling = element_view({"id": "el3", "text": "x" * 400}, 2, spec)
    assert short.title is sprawling.title is None
    assert [key for key, _ in short.rows] == [key for key, _ in sprawling.rows]


def test_element_view_heads_on_a_value_no_length_rule_would_accept():
    # 400 characters and a newline: neither length nor shape is consulted, only the declaration.
    spec = _spec(LIFECYCLE, "parts", "items")
    value = "line one" + chr(10) + "y" * 400
    view = element_view({"id": "c2", "name": value}, 1, spec)
    assert view.title == value
    assert view.rows == ()


def test_element_view_empty_heading_value_leaves_the_ordinal_and_no_row():
    spec = _spec(LIFECYCLE, "parts", "items")
    view = element_view({"id": "c3", "name": "   "}, 1, spec)
    assert view.title is None
    assert view.rows == ()


def test_element_view_never_heads_on_an_undeclared_field():
    # (text, answer, needsHuman, status): no declared heading field, so nothing is promoted - in
    # particular not `needsHuman`, which a scan for the first short value would title "True".
    spec = _spec(LIFECYCLE, "questions", "items")
    view = element_view({"id": "q1", "text": "y" * 400, "answer": "",
                         "needsHuman": True, "status": "open"}, 1, spec)
    assert view.title is None
    assert view.rows[0] == ("text", "y" * 400)
    assert ("needsHuman", "True") in view.rows


def test_element_view_reads_status_and_checkbox_from_the_element_fsm():
    spec = _spec(CHILD, "steps", "items")           # element_fields ('text', 'status'), todo/done
    done = element_view({"id": "s1", "text": "Write it", "status": "done"}, 1, spec)
    todo = element_view({"id": "s2", "text": "Ship it", "status": "todo"}, 2, spec)
    assert (done.check, done.status) == ("done", "done")
    assert (todo.check, todo.status) == ("todo", "todo")
    # status is a chip, never a row; `text` is a row because the type declares no heading
    assert done.rows == (("text", "Write it"),) and todo.rows == (("text", "Ship it"),)


def test_element_view_keeps_an_undeclared_key_after_the_declared_ones():
    spec = _spec(FIELDS, "items", "items")
    view = element_view({"id": "el4", "text": "t", "note": "n", "extra": "kept"}, 1, spec)
    assert view.rows == (("text", "t"), ("note", "n"), ("flagged", None), ("extra", "kept"))


def test_text_html_escapes_and_splits_on_blank_lines():
    out = _text_html("first <b> line\nstill first\n\nsecond & last")
    assert out == "<p>first &lt;b&gt; line still first</p><p>second &amp; last</p>"


def test_text_html_of_blank_input_is_empty():
    assert _text_html("   \n\n ") == ""


def test_scalar_field_keeps_its_label_when_empty():
    spec = _spec(FIELDS, "basics", "label")
    filled = _field_html(spec, "alpha", None)
    empty = _field_html(spec, None, None)
    assert "<dt>label</dt><dd>alpha</dd>" in filled
    assert "<dt>label</dt>" in empty and 'class="empty"' in empty and "None." in empty


def test_scalar_url_field_renders_a_clickable_link():
    spec = FieldSpec(key="url", kind=SCALAR)
    out = _field_html(spec, "https://example.com/pr/1", None)
    assert ('<dt>url</dt><dd><a href="https://example.com/pr/1" target="_blank" '
            'rel="noopener noreferrer">https://example.com/pr/1</a></dd>') in out


def test_empty_scalar_url_field_keeps_the_none_fallback():
    spec = FieldSpec(key="url", kind=SCALAR)
    out = _field_html(spec, "", None)
    assert "<dt>url</dt>" in out and 'class="empty"' in out and "None." in out
    assert "<a " not in out


def test_scalar_url_value_is_escaped_in_both_the_href_and_the_text():
    spec = FieldSpec(key="url", kind=SCALAR)
    out = _field_html(spec, 'https://x/?a=1&b=2"><script>', None)
    assert "&amp;" in out and "&quot;" in out and "&lt;script&gt;" in out
    assert "<script>" not in out


def test_a_scalar_field_not_named_url_stays_plain_text():
    spec = FieldSpec(key="label", kind=SCALAR)
    out = _field_html(spec, "https://example.com", None)
    assert "<dt>label</dt><dd>https://example.com</dd>" in out
    assert "<a " not in out


def test_element_row_named_url_renders_a_clickable_link():
    spec = FieldSpec(key="commits", kind=LIST, element_fields=("sha", "url"))
    out = _list_html(spec, [{"id": "e1", "sha": "abc123", "url": "https://example.com/c/abc"}], None)
    assert ('<dt>url</dt><dd><p><a href="https://example.com/c/abc" target="_blank" '
            'rel="noopener noreferrer">https://example.com/c/abc</a></p></dd>') in out
    assert "<dt>sha</dt><dd><p>abc123</p></dd>" in out       # a non-url row stays plain text


def test_element_row_named_url_still_resolves_a_page_id_to_a_titled_link():
    spec = FieldSpec(key="commits", kind=LIST, element_fields=("sha", "url"))
    out = _list_html(spec, [{"id": "e1", "sha": "abc", "url": "a:1"}], _context())
    assert '<a href="/ws:demo/page/a:1">Alpha</a>' in out       # page-id resolution preserved


def test_prose_field_renders_paragraphs_and_an_empty_fallback():
    spec = _spec(FIELDS, "basics", "body")
    assert "<p>The body.</p>" in _field_html(spec, "The body.", None)
    assert '<p class="empty">None.</p>' in _field_html(spec, "", None)


def test_plain_text_leaves_are_html_escaped_not_markdown_rendered():
    spec = _spec(FIELDS, "basics", "body")
    out = _field_html(spec, "- not a list <script>x</script>", None)
    assert "&lt;script&gt;" in out and "<script>" not in out
    assert "<ul>" not in out and "<li>" not in out


def test_list_html_gives_each_element_an_ordinal_title_and_rows():
    spec = _spec(FIELDS, "items", "items")
    out = _list_html(spec, [
        {"id": "el1", "text": "First item", "note": "a note"},
        {"id": "el2", "text": "Second item"},
    ], None)
    assert out.count('<li class="element"') == 2
    assert 'id="element-el1"' in out and 'id="element-el2"' in out
    # test-fields declares no heading field, so `text` is a labelled row on every element
    assert '<h3 class="element-title">' not in out
    assert "<dt>text</dt><dd><p>First item</p></dd>" in out
    assert "<dt>note</dt><dd><p>a note</p></dd>" in out
    assert '<dd class="empty">&mdash;</dd>' in out       # flagged: declared, empty


def test_list_html_ordinal_links_to_the_element_anchor():
    spec = _spec(FIELDS, "items", "items")
    out = _list_html(spec, [{"id": "el1", "text": "First"}, {"id": "el2", "text": "Second"}], None)
    assert '<a class="element-index" href="#element-el1">1</a>' in out
    assert '<a class="element-index" href="#element-el2">2</a>' in out


def test_list_html_shows_a_checkbox_and_status_chip_when_the_field_has_an_element_fsm():
    spec = _spec(CHILD, "steps", "items")
    out = _list_html(spec, [{"id": "s1", "text": "Write it", "status": "done"}], None)
    assert 'data-check="done"' in out
    assert '<span class="element-status">done</span>' in out


def test_list_html_omits_the_checkbox_for_a_field_with_no_element_fsm():
    spec = _spec(FIELDS, "items", "items")
    out = _list_html(spec, [{"id": "el1", "text": "Plain"}], None)
    assert "element-check" not in out and "element-status" not in out


def test_list_html_escapes_element_text():
    spec = _spec(FIELDS, "items", "items")
    out = _list_html(spec, [{"id": "el1", "text": "a <b> & c"}], None)
    assert "a &lt;b&gt; &amp; c" in out and "<b>" not in out


def test_list_html_omits_the_anchor_when_an_element_has_no_id():
    spec = _spec(FIELDS, "items", "items")
    out = _list_html(spec, [{"text": "No id"}], None)
    assert 'id="element-"' not in out and '<li class="element">' in out
    assert '<span class="element-index">1</span>' in out      # a plain ordinal, not a link


def test_blocks_field_keeps_the_markdown_to_html_pipeline():
    factory = _counter()
    page = create_page(BLOCKS_TYPE, "Doc", None, factory)
    page = apply_command(page, BLOCKS_TYPE, "addBody",
                         {"blocks": [{"kind": "heading", "level": 2, "inlines": ["Overview"]}]}, factory).page
    page = apply_command(page, BLOCKS_TYPE, "addBody",
                         {"blocks": [{"kind": "code", "language": "py", "source": "x = 1"}]}, factory).page
    spec = _spec(BLOCKS_TYPE, "body", "body")
    out = _field_html(spec, page.sections["body"]["body"], None)
    assert "<h2>Overview</h2>" in out
    assert "<code" in out and "x = 1" in out


def test_backticks_in_a_text_run_show_verbatim_in_the_page_html():
    factory = _counter()
    page = create_page(BLOCKS_TYPE, "Doc", None, factory)
    page = apply_command(page, BLOCKS_TYPE, "addBody", {"blocks": [
        {"kind": "paragraph", "inlines": ["say `now` please"]}]}, factory).page
    assert "<p>say `now` please</p>" in render_page_html(page, BLOCKS_TYPE, _context())


def test_empty_blocks_field_renders_the_none_fallback():
    spec = _spec(BLOCKS_TYPE, "body", "body")
    assert '<p class="empty">None.</p>' in _field_html(spec, [], None)


def test_children_html_links_each_child_with_its_type_and_status():
    out = _children_html(_page(child_ids=["a:1"]), _context())
    assert '<a href="/ws:demo/page/a:1">Alpha</a>' in out
    assert ('<span class="tag-type">test-fields</span> '
            '<span class="tag-status" data-category="ended">active</span>') in out


def test_type_status_html_is_a_type_tag_then_a_category_coloured_status_chip():
    assert (type_status_html("feature-brief", "building", "progress")
            == '<span class="tag-type">feature-brief</span> '
               '<span class="tag-status" data-category="progress">building</span>')


def test_type_status_html_escapes_its_type_and_status():
    out = type_status_html("<t>", '"s"', "todo")
    assert "&lt;t&gt;" in out and "&quot;s&quot;" in out and "<t>" not in out


def test_a_page_link_colours_its_chip_by_the_target_s_category():
    context = RefContext(workspace_id="ws:demo", titles={"f:1": "Flow"}, types={"f:1": "test-flow"},
                         statuses={"f:1": "open"}, archived_ids=frozenset(),
                         escape_plain_text=True)
    out = _children_html(_page(child_ids=["f:1"]), context)
    assert ('<a href="/ws:demo/page/f:1">Flow</a> <span class="tag-type">test-flow</span> '
            '<span class="tag-status" data-category="progress">open</span>') in out


_FLAGGED_BETA = '<strong class="archived-flag">(A)</strong> <a href="/ws:demo/page/b:2">Beta</a>'


def test_children_html_flags_an_archived_child_below_the_live_ones():
    page = _page(child_ids=["b:2", "a:1"])
    out = _children_html(page, _context(archived=["b:2"]))
    assert _FLAGGED_BETA in out
    assert out.index("Alpha") < out.index("Beta")
    assert out.count("archived-flag") == 1        # a:1 is not archived


def test_references_html_flags_an_archived_target():
    page = _page(links=[{"to": "b:2", "role": "depends-on"}])
    out = _references_html(page, _context(archived=["b:2"]))
    assert _FLAGGED_BETA in out
    assert '<span class="link-role">depends-on</span>' in out


def test_children_html_is_the_none_fallback_when_there_are_none():
    assert '<p class="empty">None.</p>' in _children_html(_page(), _context())


def test_children_html_falls_back_to_a_bare_id_without_a_context():
    out = _children_html(_page(child_ids=["a:1"]), None)
    assert "a:1" in out and "<a " not in out


def test_references_html_carries_the_edge_role():
    page = _page(links=[{"to": "a:1", "role": "depends-on"}])
    out = _references_html(page, _context())
    assert '<a href="/ws:demo/page/a:1">Alpha</a>' in out
    assert '<span class="link-role">depends-on</span>' in out


def test_render_page_html_emits_header_sections_and_both_link_lists():
    factory = _counter()
    page = create_page(FIELDS, "Page title", None, factory)
    page = apply_command(page, FIELDS, "setBody", {"text": "The body."}, factory).page
    page = apply_command(page, FIELDS, "addItem", {"text": "Item text."}, factory).page
    out = render_page_html(page, FIELDS)
    assert '<h1 class="page-title">Page title</h1>' in out
    assert ('<p class="page-meta"><span class="tag-type">test-fields</span>&nbsp;&nbsp;'
            '<span class="tag-status" data-category="ended">active</span>') in out
    assert 'id="section-basics"' in out and 'id="section-items"' in out
    assert 'id="section-references"' in out and 'id="section-children"' in out
    assert "Item text." in out and "<p>The body.</p>" in out


def test_render_page_html_shows_every_declared_section_even_when_empty():
    factory = _counter()
    page = create_page(FIELDS, "Empty", None, factory)
    out = render_page_html(page, FIELDS)
    assert "Basics" in out and "Items" in out
    assert out.count('<p class="empty">None.</p>') >= 2


def test_render_page_html_contents_strip_counts_list_elements():
    factory = _counter()
    page = create_page(FIELDS, "Counted", None, factory)
    page = apply_command(page, FIELDS, "addItem", {"text": "one"}, factory).page
    page = apply_command(page, FIELDS, "addItem", {"text": "two"}, factory).page
    out = render_page_html(page, FIELDS)
    assert '<nav class="page-contents"' in out
    assert '<a href="#section-items">Items<span class="count">2</span></a>' in out
    assert '<a href="#section-basics">Basics</a>' in out          # no badge, no list elements


# Follows the label of every strip entry that opens another page.
_LINK_MARK = "&nbsp;\N{LINK SYMBOL}"
_STRIP_OPEN = '<nav class="page-contents" aria-label="Sections">'


def _tree_context():
    """A small tree: p:1 (test-lifecycle) over pinned c:1 and c:2 (test-child) and unpinned f:1."""
    return RefContext(
        workspace_id="ws:demo",
        titles={"p:1": "Brief", "c:1": "Plan <one>", "c:2": "Spec", "f:1": "Loose"},
        types={"p:1": "test-lifecycle", "c:1": "test-child", "c:2": "test-child",
               "f:1": "test-fields"},
        statuses={"p:1": "draft", "c:1": "draft", "c:2": "draft", "f:1": "active"},
    )


def _nav(out: str) -> str:
    """The page-top links strip alone, so an assertion cannot match the bottom Child pages list."""
    start = out.index('<nav class="page-contents"')
    return out[start:out.index("</nav>", start) + len("</nav>")]


def test_contents_strip_links_pinned_children_after_the_child_pages_anchor():
    page = Page(id="p:1", type="test-lifecycle", title="Brief", status="draft",
                child_ids=["c:1", "c:2"])
    nav = _nav(render_page_html(page, LIFECYCLE, _tree_context()))
    assert nav.endswith('<a href="#section-references">References</a>' +
                        '<a href="#section-children">Child pages</a>' +
                        '<a href="#footer">Bottom</a>' +
                        f'<a href="/ws:demo/page/c:1">Plan &lt;one&gt;{_LINK_MARK}</a>' +
                        f'<a href="/ws:demo/page/c:2">Spec{_LINK_MARK}</a></nav>')


def test_contents_strip_names_only_the_pinned_children():
    page = Page(id="p:1", type="test-lifecycle", title="Brief", status="draft",
                child_ids=["c:1", "f:1"])
    nav = _nav(render_page_html(page, LIFECYCLE, _tree_context()))
    assert nav.endswith('<a href="#section-children">Child pages</a>' +
                        '<a href="#footer">Bottom</a>' +
                        f'<a href="/ws:demo/page/c:1">Plan &lt;one&gt;{_LINK_MARK}</a></nav>')
    assert "page/f:1" not in nav                                       # unpinned: not named


def test_contents_strip_keeps_the_child_pages_anchor_without_pinned_children():
    page = Page(id="x:1", type="test-fields", title="Plain", status="active", child_ids=["f:1"])
    nav = _nav(render_page_html(page, FIELDS, _tree_context()))
    assert '<a href="#section-children">Child pages</a>' in nav
    assert "page/f:1" not in nav
    childless = Page(id="p:2", type="test-lifecycle", title="Empty", status="draft")
    assert '<a href="#section-children">Child pages</a>' in _nav(
        render_page_html(childless, LIFECYCLE, _tree_context()))


def test_contents_strip_ends_its_anchors_with_bottom_when_nothing_is_pinned():
    page = Page(id="x:1", type="test-fields", title="Plain", status="active", child_ids=["f:1"])
    nav = _nav(render_page_html(page, FIELDS, _tree_context()))
    assert nav.endswith('<a href="#section-children">Child pages</a>' +
                        '<a href="#footer">Bottom</a></nav>')


def test_contents_strip_leads_with_the_parent_link_on_a_pinned_child():
    page = Page(id="c:1", type="test-child", title="Plan", status="draft", parent_id="p:1")
    nav = _nav(render_page_html(page, CHILD, _tree_context()))
    assert nav.startswith(_STRIP_OPEN + f'<a href="/ws:demo/page/p:1">Parent{_LINK_MARK}</a>' +
                          '<a href="#section-')


def test_contents_strip_leads_with_the_parent_link_on_an_unpinned_child():
    page = Page(id="f:1", type="test-fields", title="Loose", status="active", parent_id="p:1")
    nav = _nav(render_page_html(page, FIELDS, _tree_context()))
    assert nav.startswith(_STRIP_OPEN + f'<a href="/ws:demo/page/p:1">Parent{_LINK_MARK}</a>' +
                          '<a href="#section-basics">Basics</a>')


def test_contents_strip_has_no_parent_link_on_a_root_page():
    page = Page(id="p:1", type="test-lifecycle", title="Brief", status="draft", child_ids=["c:1"])
    assert f"Parent{_LINK_MARK}" not in _nav(render_page_html(page, LIFECYCLE, _tree_context()))


def test_contents_strip_has_no_parent_link_when_the_parent_does_not_resolve():
    page = Page(id="c:9", type="test-child", title="Orphan", status="draft", parent_id="gone:1")
    assert f"Parent{_LINK_MARK}" not in _nav(render_page_html(page, CHILD, _tree_context()))


def test_contents_strip_without_a_context_keeps_todays_links():
    page = Page(id="p:1", type="test-lifecycle", title="Brief", status="draft",
                parent_id="t:1", child_ids=["c:1"])
    nav = _nav(render_page_html(page, LIFECYCLE, None))
    assert f"Parent{_LINK_MARK}" not in nav
    assert nav.endswith('<a href="#section-references">References</a>' +
                        '<a href="#section-children">Child pages</a>' +
                        '<a href="#footer">Bottom</a></nav>')


def test_render_page_html_escapes_the_page_title():
    factory = _counter()
    page = create_page(FIELDS, "a <b> & c", None, factory)
    out = render_page_html(page, FIELDS)
    assert "a &lt;b&gt; &amp; c" in out and "<b>" not in out


def test_list_element_page_id_heading_becomes_a_titled_link():
    spec = _spec(LIFECYCLE, "parts", "items")                   # declares a `name` heading
    out = _list_html(spec, [{"id": "el1", "name": "a:1"}], _context())
    assert '<a href="/ws:demo/page/a:1">Alpha</a>' in out       # the title, not the raw id
    assert "a:1</h3>" not in out                                # the raw id is not the heading


def test_list_element_page_id_row_value_becomes_a_titled_link():
    spec = _spec(FIELDS, "items", "items")
    out = _list_html(spec, [{"id": "el1", "text": "Depends", "note": "b:2"}], _context())
    assert '<a href="/ws:demo/page/b:2">Beta</a>' in out


def test_list_element_value_that_is_not_a_page_id_stays_text():
    spec = _spec(FIELDS, "items", "items")
    out = _list_html(spec, [{"id": "el1", "text": "z:9", "note": "plain"}], _context())
    assert 'href="/ws:demo' not in out          # no page link; the ordinal self-link remains
    assert "z:9" in out and "plain" in out


def test_list_element_link_to_an_archived_page_is_flagged_before_the_link():
    spec = _spec(FIELDS, "items", "items")
    out = _list_html(spec, [{"id": "el1", "text": "b:2", "note": "a:1"}],
                     _context(archived=["b:2"]))
    assert "<strong class=\"archived-flag\">(A)</strong>" in out
    assert out.index("archived-flag") < out.index('<a href="/ws:demo/page/b:2"')
    # An element field is this page's own content, so it is flagged, never hidden.
    assert '<a href="/ws:demo/page/b:2">Beta</a>' in out
    assert out.count("archived-flag") == 1        # a:1 is not archived


def test_list_element_links_are_absent_without_a_context():
    spec = _spec(FIELDS, "items", "items")
    out = _list_html(spec, [{"id": "el1", "text": "a:1"}], None)
    assert "a:1" in out and '<a href="/ws:demo' not in out


# A locally constructed page type, not a registered one: conftest puts the run in test mode,
# which blocks resolving the production toc type but does not stop a test building its own.
TOC = PageType(tag="toc", name="Toc fixture", description="local toc for the render test",
               sections=(), commands=(),
               fsm=FSMSpec(name="LocalToc", initial="active", states=("active",)))


def test_children_and_references_html_mark_a_missing_target_deleted():
    page = _page(child_ids=["gone:9", "a:1"], links=[{"to": "gone:9", "role": "depends-on"}])
    children = _children_html(page, _context())
    assert '<li><strong class="deleted-flag">(D)</strong> gone:9</li>' in children
    assert children.index("Alpha") < children.index("gone:9")
    assert ('<li><strong class="deleted-flag">(D)</strong> gone:9 <span class="link-role">depends-on</span></li>'
            in _references_html(page, _context()))


def test_render_page_html_archived_toc_lists_every_child_flagged():
    page = Page(id="toc:1", type="toc", title="Contents", status="active", child_ids=["a:1", "b:2"])
    out = render_page_html(page, TOC, _context(archived=["toc:1", "a:1", "b:2"]))
    assert "Alpha" in out and "Beta" in out and out.count("archived-flag") == 2


def test_render_page_html_toc_leaves_its_archived_children_out():
    page = Page(id="toc:1", type="toc", title="Contents", status="active", child_ids=["a:1", "b:2"])
    out = render_page_html(page, TOC, _context(archived=["b:2"]))
    assert "Alpha" in out and "Beta" not in out


def test_render_page_html_toc_is_its_child_list_alone():
    page = Page(id="toc:1", type="toc", title="Contents", status="active", child_ids=["a:1"])
    out = render_page_html(page, TOC, _context())
    assert '<h1 class="page-title">Contents</h1>' in out
    assert '<a href="/ws:demo/page/a:1">Alpha</a>' in out
    assert "section-references" not in out
    assert "section-children" not in out
    assert "page-contents" not in out
    assert 'href="#footer"' not in out


# --- block-bearing element fields --------------------------------------------
ELEMENT_BLOCKS = get_page_type("test-element-blocks")

CODE_BLOCK = {"id": "b1", "kind": "code", "language": "python", "source": "x = 1"}


def test_element_view_keeps_block_fields_out_of_the_rows():
    element = {"id": "e1", "text": "one", "snippet": [], "detail": [CODE_BLOCK], "status": "todo"}
    view = element_view(element, 1, _spec(ELEMENT_BLOCKS, "items", "items"))
    assert view.title is None                        # the type declares no heading field
    assert view.check == "todo"
    assert [label for label, _ in view.rows] == ["text"]   # blocks are never plain rows
    assert view.block_rows == (("snippet", ()), ("detail", (CODE_BLOCK,)))


def test_element_block_field_renders_through_the_markdown_pipeline():
    factory = _counter()
    page = create_page(ELEMENT_BLOCKS, "Plan", None, factory)
    added = apply_command(page, ELEMENT_BLOCKS, "addItem", {"text": "one"}, factory)
    page = apply_command(added.page, ELEMENT_BLOCKS, "addItemDetail",
                         {"itemId": added.created_id, "blocks": [{"kind": "code", "language": "python", "source": "x = 1"}]}, factory).page
    out = render_page_html(page, ELEMENT_BLOCKS, _context())
    assert '<dt>detail</dt><dd class="element-blocks">' in out
    assert "<code" in out and "x = 1" in out          # went through render_blocks + md2html
    # An empty declared block field keeps the same em-dash cell an empty plain row uses.
    assert '<dt>snippet</dt><dd class="empty">&mdash;</dd>' in out


def test_an_element_block_ref_resolves_to_a_titled_link():
    factory = _counter()
    page = create_page(ELEMENT_BLOCKS, "Plan", None, factory)
    added = apply_command(page, ELEMENT_BLOCKS, "addItem", {"text": "one"}, factory)
    page = apply_command(added.page, ELEMENT_BLOCKS, "addItemDetail",
                         {"itemId": added.created_id, "blocks": [{"kind": "paragraph", "inlines": ["see ", {"ref": "a:1"}]}]}, factory).page
    out = render_page_html(page, ELEMENT_BLOCKS, _context())
    assert '<a href="/ws:demo/page/a:1">Alpha</a>' in out


def test_html_shows_web_only_text_under_its_note():
    out = render_page_html(create_page(FIELDS, "Blank", None, _counter()), FIELDS)
    assert ('<div class="field field-prose field-web-only">'
            f'<p class="web-only-note">{WEB_ONLY_NOTE}</p>'
            '<p>Fixture presentation: shown to people on the web UI only.</p></div>') in out
    assert '<a href="#section-presentation">Presentation</a>' in out


def test_html_escapes_web_only_text():
    page_type = PageType(
        tag="xtest-web-html", name="Esc", description="ad-hoc",
        sections=(SectionSpec("p", "P", (
            _prose("body", fixed="a <b> c", web_only=True, description="d"),)),),
        commands=(),
        fsm=FSMSpec(name="XTestWebHtml", initial="active", states=("active",)))
    out = render_page_html(create_page(page_type, "P", None, _counter()), page_type)
    assert "<p>a &lt;b&gt; c</p>" in out and "<b>" not in out


# --- Raw Markdown view (?markdown=true) ------------------------------------------

def _raw_pre(out):
    """The raw view's pre content as emitted, its wrapping tags included."""
    match = re.search(r'<pre class="markdown-source">(.*)</pre>', out, re.S)
    assert match is not None
    return match.group(1)


def test_raw_markdown_wraps_only_section_titles_and_field_names():
    page = create_page(FIELDS, "T", None, _counter())
    out = render_markdown_source_html(page, FIELDS)
    assert _tight(out).startswith('<article class="pasta-page raw-markdown"><pre class="markdown-source">'
                                  '<span class="page-title"># T</span>')
    pre = _raw_pre(out)
    assert '<span class="section-title">## Basics</span>' in pre
    assert '<strong class="field-name">**label:**</strong>' in pre
    assert '<strong class="field-name">**kind:**</strong>' in pre
    wrapped = sum(1 for role, _ in render_page_parts(page, FIELDS) if role != "text")
    assert len(re.findall(r'<(?:span|strong) class="', pre)) == wrapped


def test_raw_markdown_escapes_every_part_as_html():
    factory = _counter()
    page = create_page(FIELDS, "<b>T</b> & co", None, factory)
    page = apply_command(page, FIELDS, "setBody", {"text": "A<i> & \"q\""}, factory).page
    out = render_markdown_source_html(page, FIELDS)
    assert "<b>" not in out and "<i>" not in out
    assert '<span class="page-title"># &lt;b&gt;T&lt;/b&gt; &amp; co</span>' in out
    assert "A&lt;i&gt; &amp; &quot;q&quot;" in out


def test_raw_markdown_text_content_is_the_joined_markdown():
    factory = _counter()
    page = create_page(FIELDS, "T", None, factory)
    page = apply_command(page, FIELDS, "setBody", {"text": "```\n<x> & \"q\" 'a'\n```"}, factory).page
    out = render_markdown_source_html(page, FIELDS)
    assert html.unescape(re.sub(r"<[^>]+>", "", _raw_pre(out))) == render_page(page, FIELDS)


def test_raw_markdown_wraps_the_title_line_like_a_heading():
    page = create_page(FIELDS, "A <b>", None, _counter())
    assert _raw_pre(render_markdown_source_html(page, FIELDS)).startswith(
        '<span class="page-title"># A &lt;b&gt;</span>\n\n*test-fields* · `active`')


# --- A page whose type is not registered: specified from its stored values ---------

STORED = {
    "understanding": {"body": "What we <b>learned</b>.\n\nAnd what it means.", "short": "One line."},
    "review": {"verdict": "approve",
               "findings": [{"id": "f1", "title": "First", "status": "open"}, {"id": "f2", "note": "n"}],
               "notes": [{"id": "b1", "kind": "code", "language": "python", "source": "x = 1"}]},
    "refs": {"items": [{"id": "c1", "file": "a.py", "kind": "function"}], "empty": [],
             "tags": ["a", "b"], "odd": [{"id": "o1", "kind": ["x"]}]},
}


def test_stored_sections_read_each_field_kind_off_its_value():
    sections = section_specs_from_stored_shape(_page(type="gone", sections=STORED))
    assert [(section.key, section.name) for section in sections] == [
        ("understanding", "understanding"), ("review", "review"), ("refs", "refs")]
    kinds = {(section.key, spec.key): (spec.kind, spec.element_fields)
             for section in sections for spec in section.fields}
    assert kinds == {
        ("understanding", "body"): (PROSE, None),
        ("understanding", "short"): (SCALAR, None),
        ("review", "verdict"): (SCALAR, None),
        ("review", "findings"): (LIST, ("title", "note")),       # every element key but id and status
        ("review", "notes"): (BLOCKS, None),                     # a list of block kinds
        ("refs", "items"): (LIST, ("file", "kind")),             # a kind that names no block is a field
        ("refs", "empty"): (LIST, ()),
        ("refs", "tags"): (SCALAR, None),                        # not a list of elements
        ("refs", "odd"): (LIST, ("kind",)),
    }


def _in_order(text, *marks):
    positions = [text.index(mark) for mark in marks]
    return positions == sorted(positions)


def _tight(out):
    """The page HTML with the template's whitespace between tags removed, for exact-string checks."""
    return re.sub(r">\s+<", "><", out).strip()


def test_an_unregistered_page_shows_the_error_then_its_stored_fields():
    page = _page(type="gone", title="R & D", status="reported", parent_id="a:1",
                 child_ids=["b:2"], links=[{"to": "a:1", "role": "relates-to"}], sections=STORED)
    out = _tight(render_page_html(page, None, _context()))
    assert out.startswith('<article class="pasta-page"><header class="page-head">')
    assert '<h1 class="page-title">R &amp; D</h1>' in out
    assert '<span class="tag-status" data-category="progress">reported</span>' in out
    assert ('<div class="type-error" role="alert"><p class="type-error-message">'
            "Page &#x27;p:1&#x27; has unregistered type &#x27;gone&#x27;.</p>"
            f"<p>{html.escape(UNREGISTERED_TYPE_NOTE)}</p></div>") in out
    assert _in_order(out, "</header>", 'class="type-error"', '<nav class="page-contents"',
                     'id="section-understanding"', 'id="section-review"', 'id="section-refs"',
                     'id="section-references"', 'id="section-children"')
    assert f'href="/ws:demo/page/a:1">Parent{_LINK_MARK}</a>' in out
    assert "<p>What we &lt;b&gt;learned&lt;/b&gt;.</p><p>And what it means.</p>" in out
    assert "<dt>short</dt><dd>One line.</dd>" in out and "<dt>verdict</dt><dd>approve</dd>" in out
    assert '<h3 class="element-title">First</h3><span class="element-status">open</span>' in out
    assert "<dt>note</dt><dd><p>n</p></dd>" in out
    assert '<code class="language-python">x = 1' in out
    assert "<dt>kind</dt><dd><p>function</p></dd>" in out
    assert "Alpha</a>" in out and "relates-to" in out and "Beta</a>" in out


def test_render_page_html_lays_out_the_article_from_the_page_template():
    page = create_page(FIELDS, "Page title", None, _counter())
    out = render_page_html(page, FIELDS, _context())
    assert "\n" in out                                          # laid out by the template
    tight = _tight(out)
    assert tight.startswith('<article class="pasta-page"><header class="page-head">'
                            '<h1 class="page-title">Page title</h1>')
    assert tight.endswith('</section></article>')
    assert _in_order(tight, "</header>", '<nav class="page-contents"', 'id="section-basics"',
                     'id="section-references"', 'id="section-children"')
    assert 'class="type-error"' not in tight


def test_render_page_html_escapes_quotes_in_the_title_like_every_value():
    page = create_page(FIELDS, "It's \"x\" <y>", None, _counter())
    out = render_page_html(page, FIELDS)
    assert '<h1 class="page-title">It&#x27;s &quot;x&quot; &lt;y&gt;</h1>' in out
    assert "&#39;" not in out and "&#34;" not in out


def test_an_edited_page_template_lands_on_the_next_render(tmp_path, monkeypatch):
    import os
    from jinja2 import FileSystemLoader
    import src.render_html as render_html
    template = tmp_path / "_pasta_page.html"
    template.write_text("<article>first</article>", encoding="utf-8")
    monkeypatch.setattr(render_html._templates, "loader", FileSystemLoader(tmp_path))
    page = create_page(FIELDS, "P", None, _counter())
    assert render_page_html(page, FIELDS) == "<article>first</article>"
    template.write_text("<article>second</article>", encoding="utf-8")
    stamp = template.stat().st_mtime + 5
    os.utime(template, (stamp, stamp))
    assert render_page_html(page, FIELDS) == "<article>second</article>"


def test_raw_markdown_of_an_unregistered_page_has_the_error_inside_its_article():
    page = _page(type="gone", status="reported", sections={"notes": {"body": "One.\n\nTwo."}})
    out = render_markdown_source_html(page, None)
    assert _in_order(out, '<article class="pasta-page raw-markdown">', '<div class="type-error" role="alert">',
                     "Page &#x27;p:1&#x27; has unregistered type &#x27;gone&#x27;.", html.escape(UNREGISTERED_TYPE_NOTE),
                     '<pre class="markdown-source">', "</article>")
    assert (html.unescape(re.sub(r"<[^>]+>", "", _raw_pre(out)))
            == "".join(text for _, text in render_page_parts(page, None)))
    assert 'class="type-error"' not in render_markdown_source_html(create_page(FIELDS, "T", None, _counter()), FIELDS)
