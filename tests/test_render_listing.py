"""Unit tests for the web UI's workspace listings (src.render_listing): the rows, the nav and the board."""

import copy
import re

from src.render_listing import (
    board_counts,
    render_archive_banner_html,
    render_board_html,
    render_nav_html,
    render_rows_html,
)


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


def test_archive_mode_links_are_plain_page_links_and_carry_no_marker():
    out = render_rows_html(_tree(_node("test-flow:z", "test-flow", "closed", "Gone")), archive=True)
    assert 'href="/ws:demo/page/test-flow:z"' in out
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
    assert ('<span class="board-summary"><span class="board-count" data-category="todo">2 to do</span>   '
            '<span class="board-count" data-category="progress">1 in progress</span>   '
            '<span class="board-count" data-category="ended">1 ended</span></span>') in out
    columns = [out.index(f'<section class="board-col" data-category="{category}">')
               for category in ("todo", "progress", "ended")]
    assert columns == sorted(columns)
    assert ('<h3 class="board-col-title"><span class="dot" data-category="todo" aria-hidden="true"></span>'
            'To do <span class="count">2</span></h3>') in out
    assert out.index("Draft one") < out.index("Draft two")


def test_the_board_draws_every_category_column_an_empty_one_with_count_0():
    out = render_board_html(_tree(_node("toc:f", "toc", "active", "F", [_node("test-flow:o", "test-flow", "open", "Open one")])))
    columns = [out.index(f'<section class="board-col" data-category="{category}"') for category in ("todo", "progress", "ended")]
    assert columns == sorted(columns)
    assert ('<section class="board-col" data-category="todo" data-empty="true"><h3 class="board-col-title">'
            '<span class="dot" data-category="todo" aria-hidden="true"></span>To do <span class="count">0</span></h3>'
            '<ul class="cards"></ul></section>') in out
    assert '<section class="board-col" data-category="ended" data-empty="true">' in out
    assert '<section class="board-col" data-category="progress"><h3' in out          # not empty: no marker
    assert ('<span class="board-summary"><span class="board-count" data-category="progress">1 in progress</span>'
            '</span>') in out                                                       # the summary lists only what is there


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


def test_the_board_escapes_titles_in_archive_mode():
    out = render_board_html(_tree(_node("toc:f", "toc", "active", "F", [
        _node("test-flow:z", "test-flow", "closed", "<i>x</i>")])), archive=True)
    assert ('<h4 class="card-title" title="&lt;i&gt;x&lt;/i&gt;">'
            '<a href="/ws:demo/page/test-flow:z">&lt;i&gt;x&lt;/i&gt;</a></h4>') in out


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


def _root(id, title=None, children=(), *, archived_at="2026-11-25T09:14:03.120000+00:00", scheduled=False,
          expires=None, kept=False, pinned=False):
    node = _node(id, "test-flow", "closed", title, children)
    node["archive"] = {"archivedAt": archived_at, "deleteScheduled": scheduled, "expiresAt": expires,
                       "kept": kept, "pinned": pinned}
    return node


ARCHIVE = _tree(_node("toc:f", "toc", "active", "Features", [
    _root("test-flow:set", "Set one", [_node("test-flow:beneath", "test-flow", "closed", "Beneath")],
          scheduled=True, expires="2026-12-04T12:00:00+00:00"),
    _root("test-flow:due", "Due one", scheduled=True),
    _root("test-flow:kept", "Kept one", kept=True),
    _root("test-flow:plain", "Plain one", archived_at=None),
]))


def test_archive_rows_carry_one_line_under_the_title_saying_when_and_what_is_set():
    out = render_rows_html(ARCHIVE, archive=True)
    assert ('</div><p class="row-meta">archived 2026-11-25 · <span class="meta-delete">set to delete, '
            'goes after 2026-12-04 12:00 UTC</span></p><ul class="rows">') in out
    assert ('<p class="row-meta">archived 2026-11-25 · <span class="meta-delete">set to delete, goes about '
            'five days after the next hourly sweep</span></p>') in out
    assert '<p class="row-meta">archived 2026-11-25 · <span class="meta-keep">set to keep in archive</span></p>' in out
    assert '<p class="row-meta">archived</p>' in out
    assert out.count('class="row-meta"') == 4                       # roots only, not the page beneath


def test_archive_cards_carry_the_short_line():
    out = render_board_html(ARCHIVE, archive=True)
    assert '<p class="row-meta">archived 2026-11-25 · <span class="meta-delete">set to delete</span></p>' in out
    assert '<p class="row-meta">archived 2026-11-25 · <span class="meta-keep">set to keep</span></p>' in out
    assert "goes after" not in out and "in archive" not in out


def test_archive_roots_get_restore_then_keep_in_rows_and_keep_then_restore_on_cards():
    rows, board = render_rows_html(ARCHIVE, archive=True), render_board_html(ARCHIVE, archive=True)
    restore = ('<form class="row-action" method="post" action="/ws:demo/page/test-flow:kept/unarchive">'
               '<button type="submit" class="row-button row-button-restore">Restore</button></form>')
    keep_on = ('<form class="row-action" method="post" action="/ws:demo/page/test-flow:kept/unkeep">'
               '<button type="submit" class="row-button row-button-keep" aria-pressed="true">Keep</button></form>')
    assert f'<div class="row-actions">{restore}{keep_on}</div>' in rows
    assert f'<div class="card-actions">{keep_on}{restore}</div>' in board
    assert ('action="/ws:demo/page/test-flow:plain/keep"><button type="submit" class="row-button row-button-keep" '
            'aria-pressed="false">Keep</button>') in rows
    for out in (rows, board):
        assert "test-flow:beneath/unarchive" not in out and "toc:f/unarchive" not in out
        assert '/archive"' not in out                                  # no Archive button in the archive


def test_a_root_both_kept_and_set_to_delete_reads_set_to_delete_and_offers_keep():
    out = render_rows_html(_tree(_root("test-flow:both", scheduled=True, kept=True)), archive=True)
    assert "set to delete" in out and "set to keep" not in out
    assert ('action="/ws:demo/page/test-flow:both/keep"><button type="submit" class="row-button row-button-keep" '
            'aria-pressed="false">Keep</button>') in out


def test_a_pinned_root_gets_no_buttons_and_archive_mode_opens_every_group():
    out = render_rows_html(_tree(_node("toc:f", "toc", "active", "F", [_root("test-flow:p", pinned=True)])),
                           archive=True)
    assert "row-button" not in out and '<p class="row-meta">archived 2026-11-25</p>' in out
    assert 'id="rows-group-toc:f-ended" data-category="ended" data-morph-keep="open" open>' in out


def test_the_archive_line_and_buttons_escape_ids_and_the_nav_has_neither():
    out = render_rows_html(_tree(_root('test-flow:"q"', "<b>T</b>")), archive=True)
    assert 'action="/ws:demo/page/test-flow:&quot;q&quot;/unarchive"' in out and "<b>T</b>" not in out
    nav = render_nav_html(ARCHIVE, archive=True)
    assert "row-meta" not in nav and "row-button" not in nav
    assert 'href="/ws:demo/page/test-flow:kept"' in nav


_BANNER = '<section id="archive-banner" class="archive-banner" aria-label="Archive"><h2>Archive</h2>'


def test_the_archive_banner_counts_the_archive_and_names_the_candidates():
    out = render_archive_banner_html(ARCHIVE)
    assert out.startswith(_BANNER)
    assert "<p>4 archived pages with 1 beneath. 1 set to keep, 2 set to delete.</p>" in out
    assert ('<form id="delete-all-form" method="post" action="/ws:demo/archive/schedule-delete">'
            '<input type="hidden" name="ids" value="test-flow:plain">'
            '<button type="submit">Set whole archive to delete</button></form></section>') in out


def test_the_banner_disables_the_button_without_candidates_and_says_when_nothing_is_archived():
    tree = _tree(_node("toc:f", "toc", "active", "F", [_root("test-flow:k", kept=True),
                                                       _root("test-flow:p", pinned=True)]))
    out = render_archive_banner_html(tree)
    assert "<p>2 archived pages with 0 beneath. 1 set to keep, 0 set to delete.</p>" in out
    assert '<button type="submit" disabled>Set whole archive to delete</button>' in out and 'name="ids"' not in out
    one = render_archive_banner_html(_tree(_root("test-flow:x")))
    assert "<p>1 archived page with 0 beneath. 0 set to keep, 0 set to delete.</p>" in one
    assert render_archive_banner_html(_tree()) == f"{_BANNER}<p>Nothing is archived.</p></section>"


DISCONNECTED = _tree(
    _node("toc:f", "toc", "active", "Features", [_root("test-flow:a", "Archived one")]),
    {**_node("disconnected", "toc", "active", "Disconnected pages", [
        _root("test-flow:lost", "Lost one", [_node("test-flow:lost-kid", "test-flow", "closed", "Lost kid")])]),
     "disconnected": True},
)


def test_the_disconnected_section_is_a_heading_without_a_link_and_its_roots_get_restore_and_keep():
    rows, nav, board = (render_rows_html(DISCONNECTED, archive=True), render_nav_html(DISCONNECTED, archive=True),
                        render_board_html(DISCONNECTED, archive=True))
    for out in (rows, nav, board):
        assert "Disconnected pages" in out and "/page/disconnected" not in out
    assert ('<span class="row-link"><span class="tag-status tag-blank" aria-hidden="true"></span>'
            '<span class="row-title">Disconnected pages</span></span>') in rows
    assert '<h2 class="toc-board-title">Disconnected pages<span class="board-summary">' in board
    for out in (rows, board):
        assert 'action="/ws:demo/page/test-flow:lost/unarchive"' in out and 'action="/ws:demo/page/test-flow:lost/keep"' in out
        assert "test-flow:lost-kid/unarchive" not in out and "test-flow:lost-kid/keep" not in out


def test_the_banner_counts_disconnected_roots_and_offers_them_to_the_whole_archive_delete():
    out = render_archive_banner_html(DISCONNECTED)
    assert "<p>2 archived pages with 1 beneath. 0 set to keep, 0 set to delete.</p>" in out
    assert '<input type="hidden" name="ids" value="test-flow:lost">' in out


# --- board_counts: the board's own count, for the front page ---------------------

_NONE = {"todo": 0, "progress": 0, "ended": 0}


def test_board_counts_a_work_toc_s_direct_children_by_category():
    assert board_counts(WORK) == {"todo": 2, "progress": 1, "ended": 1}


def test_board_counts_nothing_in_a_reference_toc_or_an_empty_tree():
    assert board_counts(REFERENCE) == _NONE
    assert board_counts(_tree()) == _NONE
    assert board_counts(_tree(_node("toc:e", "toc", "active", "Empty"))) == _NONE


def test_board_counts_a_top_level_page_as_a_board_of_one_and_never_a_grandchild():
    tree = _tree(
        _node("test-flow:top", "test-flow", "closed"),
        _node("toc:f", "toc", "active", "Features", [
            _node("test-flow:item", "test-flow", "open", children=[_node("test-flow:kid", "test-flow", "closed")]),
        ]))
    assert board_counts(tree) == {"todo": 0, "progress": 1, "ended": 1}


def test_board_counts_equal_the_counts_the_board_prints():
    tree = _tree(*WORK["nodes"], *REFERENCE["nodes"], _node("test-flow:top", "test-flow", "draft"),
                 _node("toc:b", "toc", "active", "Bugs", [_node("test-flow:b1", "test-flow", "closed"),
                                                          _node("test-flow:b2", "test-flow", "closed")]))
    printed = dict.fromkeys(("todo", "progress", "ended"), 0)
    for category, count in re.findall(r'<span class="board-count" data-category="(\w+)">(\d+) ',
                                      render_board_html(tree)):
        printed[category] += int(count)
    assert board_counts(tree) == printed == {"todo": 3, "progress": 1, "ended": 3}
