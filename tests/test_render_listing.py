"""Unit tests for the web UI's workspace listings (src.render_listing): the rows, the nav and the board."""

import copy

from src.render_listing import render_board_html, render_nav_html, render_rows_html


def _node(id, type, status, title=None, children=(), archived=False):
    node = {"id": id, "title": title or id, "type": type, "status": status, "children": list(children)}
    if archived:
        node["archived"] = True
    return node


def _tree(*nodes):
    return {"workspaceId": "ws:demo", "name": "Demo", "nodes": list(nodes)}


# A work toc whose children are stored: ended, to do, in progress, to do.
WORK = _tree(_node("toc:f", "toc", "active", "Features", [
    _node("test-flow:c", "test-flow", "closed", "Closed one"),
    _node("test-flow:d1", "test-flow", "draft", "Draft one"),
    _node("test-flow:o", "test-flow", "open", "Open one"),
    _node("test-flow:d2", "test-flow", "draft", "Draft two"),
]))

REFERENCE = _tree(_node("toc:d", "toc", "active", "Documentation", [
    _node("test-child:r", "test-child", "ready", "Ready doc"),
    _node("test-fields:a", "test-fields", "active", "Active doc"),
]))


def test_rows_group_a_work_toc_s_children_to_do_in_progress_ended_with_ended_collapsed():
    out = render_rows_html(WORK)
    todo = '<details class="group" id="rows-group-toc:f-todo" data-category="todo" data-morph-keep="open" open>'
    progress = ('<details class="group" id="rows-group-toc:f-progress" data-category="progress" '
                'data-morph-keep="open" open>')
    ended = '<details class="group" id="rows-group-toc:f-ended" data-category="ended" data-morph-keep="open">'
    assert out.index(todo) < out.index(progress) < out.index(ended)
    assert ('<summary><span class="dot" data-category="todo" aria-hidden="true"></span>'
            'To do <span class="count">2</span></summary>') in out


def test_rows_keep_the_stored_order_inside_a_group_and_leave_the_tree_unchanged():
    tree = copy.deepcopy(WORK)
    out = render_rows_html(tree)
    assert out.index("Draft one") < out.index("Draft two") < out.index("Open one") < out.index("Closed one")
    assert tree == WORK


def test_an_empty_category_has_no_group():
    out = render_rows_html(_tree(_node("toc:f", "toc", "active", "F", [_node("test-flow:o", "test-flow", "open")])))
    assert out.count("<details") == 1 and 'id="rows-group-toc:f-progress"' in out


def test_a_row_is_one_link_of_status_chip_type_tag_and_title():
    assert ('<li class="row" data-category="progress"><a class="row-link" href="/ws:demo/page/test-flow:o">'
            '<span class="tag-status" data-category="progress">open</span><span class="tag-type">test-flow</span>'
            '<span class="row-title">Open one</span></a></li>') in render_rows_html(WORK)


def test_a_toc_row_has_a_blank_status_slot_and_no_category():
    assert ('<li class="row row-toc"><a class="row-link" href="/ws:demo/page/toc:f">'
            '<span class="tag-status tag-blank" aria-hidden="true"></span><span class="tag-type">toc</span>'
            '<span class="row-title">Features</span></a>') in render_rows_html(WORK)


def test_rows_list_a_reference_toc_s_children_in_stored_order_ungrouped():
    out = render_rows_html(REFERENCE)
    assert "<details" not in out
    assert out.index("Ready doc") < out.index("Active doc")
    assert '<span class="tag-status" data-category="ended">ready</span>' in out


def test_children_of_a_page_that_is_not_a_toc_are_never_grouped():
    out = render_rows_html(_tree(_node("test-flow:p", "test-flow", "open", "Parent", [
        _node("test-flow:c", "test-flow", "closed", "Closed child"),
        _node("test-flow:d", "test-flow", "draft", "Draft child")])))
    assert "<details" not in out
    assert out.index("Closed child") < out.index("Draft child")
    assert '<span class="row-title">Parent</span></a><ul class="rows">' in out


def test_rows_flag_an_archived_page_and_keep_the_archived_view():
    out = render_rows_html(_tree(_node("test-flow:z", "test-flow", "closed", "Gone", archived=True)),
                           show_archived=True)
    assert 'href="/ws:demo/page/test-flow:z?archived=true"' in out
    assert '<span class="row-title"><strong class="archived-flag">(A)</strong> Gone</span>' in out


def test_rows_escape_titles_and_ids():
    out = render_rows_html(_tree(_node('toc:"x"', "toc", "active", "Docs", [
        _node("test-flow:a", "test-flow", "open", "<b>Bold</b> & co")])))
    assert "&lt;b&gt;Bold&lt;/b&gt; &amp; co" in out and "<b>Bold</b>" not in out
    assert 'id="rows-group-toc:&quot;x&quot;-progress"' in out


def test_an_unregistered_child_type_makes_a_work_toc_and_is_in_progress():
    out = render_rows_html(_tree(_node("toc:x", "toc", "active", "Mixed", [_node("gone:1", "gone", "whatever")])))
    assert 'id="rows-group-toc:x-progress"' in out
    assert '<span class="tag-status" data-category="progress">whatever</span>' in out


def test_an_empty_workspace_has_no_rows_and_no_nav():
    assert render_rows_html(_tree()) == '<p class="empty">No pages.</p>'
    assert render_nav_html(_tree()) == ""


def test_the_nav_rows_are_a_dot_and_the_title_with_type_and_status_in_the_tooltip():
    out = render_nav_html(WORK)
    assert out.startswith('<div class="row-tree compact">')
    assert ('<a class="row-link" href="/ws:demo/page/test-flow:o" title="test-flow · open">'
            '<span class="dot" data-category="progress" aria-hidden="true"></span>'
            '<span class="row-title">Open one</span></a>') in out
    assert ('<a class="row-link" href="/ws:demo/page/toc:f" title="toc · active">'
            '<span class="dot dot-blank" aria-hidden="true"></span>') in out
    assert "tag-status" not in out


def test_the_nav_groups_a_work_toc_with_ended_collapsed():
    out = render_nav_html(WORK)
    assert 'id="nav-group-toc:f-todo" data-category="todo" data-morph-keep="open" open>' in out
    assert 'id="nav-group-toc:f-ended" data-category="ended" data-morph-keep="open">' in out
    assert "rows-group" not in out
