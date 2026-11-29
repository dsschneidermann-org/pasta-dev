"""Unit tests for the web UI's workspace listings (src.render_listing): the rows, the nav and the board."""

import copy
import re

from src.render_listing import render_board_html, render_nav_html, render_rows_html


def _node(id, type, status, title=None, children=()):
    return {"id": id, "title": title or id, "type": type, "status": status, "children": list(children)}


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


_ARCHIVE_O = ('<div class="row-actions"><form class="row-action" method="post" action="/ws:demo/page/test-flow:o/archive">'
              '<button type="submit" class="row-button row-button-archive">Archive</button></form></div>')


def test_a_row_is_a_line_of_its_link_then_its_archive_button():
    assert ('<li class="row" data-category="progress"><div class="row-line">'
            '<a class="row-link" href="/ws:demo/page/test-flow:o">'
            '<span class="tag-status" data-category="progress">open</span><span class="tag-type">test-flow</span>'
            f'<span class="row-title">Open one</span></a>{_ARCHIVE_O}</div></li>') in render_rows_html(WORK)


def test_a_toc_row_has_a_blank_status_slot_no_category_and_no_button():
    assert ('<li class="row row-toc"><div class="row-line"><a class="row-link" href="/ws:demo/page/toc:f">'
            '<span class="tag-status tag-blank" aria-hidden="true"></span><span class="tag-type">toc</span>'
            '<span class="row-title">Features</span></a></div>') in render_rows_html(WORK)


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
    assert re.search(r'<span class="row-title">Parent</span></a><div class="row-actions">.*?</div></div><ul class="rows">', out)


def test_archive_mode_links_keep_the_archive_view_and_carry_no_marker():
    out = render_rows_html(_tree(_node("test-flow:z", "test-flow", "closed", "Gone")), archive=True)
    assert 'href="/ws:demo/page/test-flow:z?archived=true"' in out
    assert "(A)" not in out and "archived-flag" not in out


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


def test_the_board_has_a_column_per_category_in_order_with_counts():
    out = render_board_html(WORK)
    assert out.startswith('<section class="toc-board"><h2 class="toc-board-title"><a href="/ws:demo/page/toc:f">'
                          'Features</a>')
    assert ('<span class="board-summary"><span class="board-count" data-category="todo">2 to do</span> · '
            '<span class="board-count" data-category="progress">1 in progress</span> · '
            '<span class="board-count" data-category="ended">1 ended</span></span>') in out
    columns = [out.index(f'<section class="board-col" data-category="{category}">')
               for category in ("todo", "progress", "ended")]
    assert columns == sorted(columns)
    assert ('<h3 class="board-col-title"><span class="dot" data-category="todo" aria-hidden="true"></span>'
            'To do <span class="count">2</span></h3>') in out
    assert out.index("Draft one") < out.index("Draft two")


def test_a_card_carries_the_chip_the_full_title_and_its_descendant_count():
    out = render_board_html(_tree(_node("toc:f", "toc", "active", "Features", [
        _node("test-flow:p", "test-flow", "open", "Parent", [
            _node("test-child:a", "test-child", "draft", "A", [_node("test-child:b", "test-child", "ready", "B")])]),
        _node("test-flow:q", "test-flow", "open", "Single", [_node("test-child:c", "test-child", "draft", "C")]),
        _node("test-flow:r", "test-flow", "open", "Leaf")])))
    assert ('<li class="card" data-category="progress"><p class="card-meta"><span class="tag-type">test-flow</span> '
            '<span class="tag-status" data-category="progress">open</span></p>'
            '<h4 class="card-title" title="Parent"><a href="/ws:demo/page/test-flow:p">Parent</a></h4>'
            '<span class="card-below">2 pages beneath</span><div class="card-actions"><form class="row-action" '
            'method="post" action="/ws:demo/page/test-flow:p/archive"><button type="submit" '
            'class="row-button row-button-archive">Archive</button></form></div></li>') in out
    assert '<span class="card-below">1 page beneath</span>' in out
    assert '<a href="/ws:demo/page/test-flow:r">Leaf</a></h4><div class="card-actions">' in out
    assert 'title="A"' not in out                          # nested pages are counted, not carded


def test_a_reference_toc_board_is_one_grid_of_cards():
    out = render_board_html(REFERENCE)
    assert '<span class="board-summary"><span class="board-count">2 pages</span></span>' in out
    assert '<div class="board board-reference"><ul class="cards">' in out
    assert "board-col" not in out
    assert out.index("Ready doc") < out.index("Active doc")


def test_an_empty_toc_board_says_no_pages():
    out = render_board_html(_tree(_node("toc:e", "toc", "active", "Empty")))
    assert ('<span class="board-summary"></span></h2>'
            '<div class="board"><p class="empty">No pages.</p></div>') in out


def test_a_top_level_page_that_is_no_toc_gets_a_board_of_its_own():
    out = render_board_html(_tree(_node("test-flow:p", "test-flow", "draft", "Loose page")))
    assert '<h2 class="toc-board-title"><a href="/ws:demo/page/test-flow:p">Loose page</a>' in out
    assert '<span class="board-count" data-category="todo">1 to do</span>' in out
    assert out.count('<li class="card"') == 1


def test_the_board_escapes_titles_and_keeps_the_archive_view():
    out = render_board_html(_tree(_node("toc:f", "toc", "active", "F", [
        _node("test-flow:z", "test-flow", "closed", "<i>x</i>")])), archive=True)
    assert ('<h4 class="card-title" title="&lt;i&gt;x&lt;/i&gt;">'
            '<a href="/ws:demo/page/test-flow:z?archived=true">&lt;i&gt;x&lt;/i&gt;</a></h4>') in out


def test_live_rows_and_cards_offer_archive_except_on_tocs_and_pinned_children():
    tree = _tree(_node("toc:f", "toc", "active", "Features", [
        _node("test-lifecycle:l", "test-lifecycle", "draft", "Feat", [
            _node("test-child:c", "test-child", "draft", "Pinned"),
            _node("test-flow:n", "test-flow", "draft", "Not pinned")]),
        _node("test-flow:o", "test-flow", "open", "Open one")]))
    rows, board = render_rows_html(tree), render_board_html(tree)
    for out in (rows, board):
        assert 'action="/ws:demo/page/test-lifecycle:l/archive"' in out
        assert 'action="/ws:demo/page/test-flow:o/archive"' in out
        assert 'action="/ws:demo/page/toc:f/archive"' not in out
        assert 'action="/ws:demo/page/test-child:c/archive"' not in out
        assert "Restore" not in out and "Keep" not in out
    assert 'action="/ws:demo/page/test-flow:n/archive"' in rows       # nested rows get one too
    assert '<div class="card-actions"><form class="row-action" method="post" action="/ws:demo/page/test-flow:o/archive">' in board
    assert "row-button" not in render_nav_html(tree) and "row-line" not in render_nav_html(tree)


def test_an_empty_workspace_has_no_board():
    assert render_board_html(_tree()) == '<p class="empty">No pages.</p>'
