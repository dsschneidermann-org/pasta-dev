"""Unit tests for the one live/archived rule (src.archive_state): pure, hand-built workspaces."""

from src.archive_state import archive_state
from src.model import Page, Workspace


def _ws(*pages: Page, roots: list[str]) -> Workspace:
    return Workspace(id="ws:t", name="t", root_page_ids=list(roots), pages={p.id: p for p in pages})


def _p(page_id, children=(), archived=False, parent=None) -> Page:
    return Page(id=page_id, type="test-fields", title=page_id, status="active",
                child_ids=list(children), archived=archived, parent_id=parent)


def test_live_pages_archive_roots_and_the_pages_beneath_them():
    ws = _ws(_p("root", ["live", "arch"]), _p("live"), _p("arch", ["kid", "nested"], archived=True),
             _p("kid"), _p("nested", archived=True), roots=["root"])
    state = archive_state(ws)
    assert state.live == {"root", "live"}
    assert state.archive_roots == ("arch",)                 # an archived page beneath a root is no root
    assert state.root_of == {"arch": "arch", "kid": "arch", "nested": "arch"}
    assert state.subtree("arch") == {"arch", "kid", "nested"}
    assert state.disconnected_roots == ()
    assert state.is_root("arch") and not state.is_root("nested") and not state.is_live("kid")


def test_disconnected_roots_head_what_nothing_reaches_in_stored_order():
    ws = _ws(_p("root"), _p("lost-kid"), _p("lost", ["lost-kid"]), _p("alone", archived=True), roots=["root"])
    state = archive_state(ws)
    assert state.disconnected_roots == ("lost", "alone")    # lost lists lost-kid, so lost heads it
    assert state.root_of["lost-kid"] == "lost"
    assert state.is_disconnected_root("alone") and state.is_root("alone") and not state.is_live("alone")
    assert state.archive_roots == ()                         # an unreachable archived page is disconnected


def test_a_pure_child_id_cycle_is_headed_by_its_first_page_in_stored_order():
    ws = _ws(_p("root"), _p("b", ["c"]), _p("c", ["b"]), roots=["root"])
    state = archive_state(ws)
    assert state.disconnected_roots == ("b",) and state.root_of == {"b": "b", "c": "b"}


def test_parent_id_is_never_read():
    ws = _ws(_p("root", ["good", "arch"]), _p("good", parent="arch"), _p("arch", archived=True),
             _p("loose", parent="root"), roots=["root"])      # loose names a parent that does not list it
    state = archive_state(ws)
    assert state.is_live("good") and state.disconnected_roots == ("loose",)


def test_dangling_ids_and_cycles_in_the_filed_tree_end_the_walk():
    ws = _ws(_p("a", ["b", "gone"]), _p("b", ["a"]), roots=["a", "missing"])
    state = archive_state(ws)
    assert state.live == {"a", "b"} and state.root_of == {}


def test_a_page_on_a_live_path_stays_live_when_a_root_also_lists_it():
    ws = _ws(_p("root", ["arch", "shared"]), _p("shared"), _p("arch", ["shared"], archived=True), roots=["root"])
    state = archive_state(ws)
    assert state.is_live("shared") and state.subtree("arch") == {"arch"}


def test_an_archive_root_another_root_also_lists_keeps_its_own_subtree():
    ws = _ws(_p("root", ["a", "b"]), _p("a", ["b"], archived=True), _p("b", ["kid"], archived=True), _p("kid"),
             roots=["root"])
    state = archive_state(ws)
    assert state.archive_roots == ("a", "b")
    assert state.subtree("a") == {"a"} and state.subtree("b") == {"b", "kid"}


def test_every_page_is_live_or_under_exactly_one_root():
    ws = _ws(_p("root", ["arch"]), _p("arch", ["kid"], archived=True), _p("kid"),
             _p("lost", ["lost-kid"]), _p("lost-kid"), roots=["root"])
    state = archive_state(ws)
    assert state.live.isdisjoint(state.root_of) and set(ws.pages) == state.live | set(state.root_of)


def test_subtree_is_built_once_and_is_empty_for_a_page_that_is_no_root():
    ws = _ws(_p("root", ["arch"]), _p("arch", ["kid"], archived=True), _p("kid"),
             _p("lost", ["lost-kid"]), _p("lost-kid"), roots=["root"])
    state = archive_state(ws)
    assert state.members == {"arch": {"arch", "kid"}, "lost": {"lost", "lost-kid"}}
    assert state.subtree("arch") is state.subtree("arch")         # a lookup, not a rebuild
    assert state.subtree("kid") == state.subtree("root") == state.subtree("gone") == frozenset()


def test_an_empty_workspace_has_nothing_anywhere():
    state = archive_state(_ws(roots=[]))
    assert state.live == frozenset() and state.root_of == {} and state.archive_roots == state.disconnected_roots == ()
