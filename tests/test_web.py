"""Integration tests for the FastAPI HTML routes (src.server web layer).

The routes resolve the module-global STORE at call time, so the fixture repoints it at a
per-test temp store (same pattern as the MCP tests).

The generic web-render tests use the test-fields fixture. The model-toggle tests keep a production
type (architecture): the toggle points at that page type's generated Sphinx doc, and only
production types are documentable - a fixture has no doc to link to.
"""

import html
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.server as server
from src.errors import PastaError, ValidationError
from src.event_log import to_jsonl
from src.live_digest import items_digest
from src.render_html import WEB_ONLY_NOTE
from src.serialize import workspace_to_dict
from src.source_link import SourceLink, read_remote_url, to_source_link
from src.store import Store
from src import store


@pytest.fixture
def client(tmp_path):
    server.STORE = Store(tmp_path)
    return TestClient(server.app)


def test_index_lists_workspaces(client):
    workspace = server.STORE.create_workspace("demo")
    response = client.get("/")
    assert response.status_code == 200
    assert "demo" in response.text
    assert f"/{workspace.id}" in response.text            # link to the workspace tree page


def test_the_front_page_leaves_out_a_file_that_is_no_workspace(client, tmp_path):
    workspace = server.STORE.create_workspace("demo")
    (tmp_path / "ws_broken.json").write_text("{", encoding="utf-8")
    response = client.get("/")
    assert response.status_code == 200 and f'href="/{workspace.id}"' in response.text


@pytest.mark.parametrize("name", ["ws_stray.json", "package.json"])
def test_the_front_page_leaves_out_a_json_file_without_an_id(client, tmp_path, name):
    # Was a 500: the front page took the file for a workspace and its load failed on data["id"].
    workspace = server.STORE.create_workspace("demo")
    _ = (tmp_path / name).write_text('{"name": "stray", "pages": {}}', encoding="utf-8")
    response = client.get("/")
    assert response.status_code == 200 and f'href="/{workspace.id}"' in response.text


def test_the_front_page_answers_with_no_workspaces(client):
    response = client.get("/")
    assert response.status_code == 200 and 'href="/ws:' not in response.text


def test_the_front_page_reads_a_workspace_again_once_it_changed(client):
    workspace = server.STORE.create_workspace("demo")
    server.STORE.create_page(workspace.id, "test-flow", "One")
    assert server._workspace_stats(workspace.id).figures.lifetime_pages == 1
    server.STORE.create_page(workspace.id, "test-flow", "Two")
    assert server._workspace_stats(workspace.id).figures.lifetime_pages == 2


def test_the_workspace_view_links_back_to_the_front_page_before_its_rule(client):
    workspace = server.STORE.create_workspace("demo")
    for path in (f"/{workspace.id}", f"/{workspace.id}?archived=true"):
        text = client.get(path).text
        assert text.index('class="back-link" href="/"') < text.index("<hr />")


def test_no_other_view_has_the_back_link(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page").page
    for path in ("/", f"/{workspace.id}/page/{page.id}", f"/{workspace.id}/timeline", f"/{workspace.id}/guidance"):
        assert "back-link" not in client.get(path).text, path


def test_tree_route_links_pages_workspace_scoped(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")
    response = client.get(f"/ws:{part}")
    assert response.status_code == 200
    assert "Page title" in response.text
    assert f"/{workspace.id}/page/{page.id}" in response.text   # workspace-scoped /page link


def _topline(page_html: str) -> str:
    start = page_html.index('<nav id="topline"')
    return page_html[start:page_html.index("</nav>", start)]


def _in_order(text: str, *marks: str) -> bool:
    positions = [text.index(mark) for mark in marks]
    return positions == sorted(positions)


def _rows_view(page_html: str) -> str:
    return page_html[page_html.index('<div id="workspace-rows" class="workspace-view">'):
                     page_html.index('<div id="workspace-board"')]


def test_the_workspace_page_opens_with_the_one_top_line_and_its_view_switch_first(client):
    workspace = server.STORE.create_workspace("demo")
    text = client.get(f"/{workspace.id}").text
    line = _topline(text)
    assert _in_order(line, 'id="view-switch"', ">Live</a>", ">Archive</a>", ">Timeline</a>", ">Guidance</a>",
                     'id="ac-open"')
    assert ">Show board</span>" in line and ">Show rows</span>" in line
    assert 'id="markdown-switch"' not in line
    assert text.index("<hr />") < text.index('<nav id="topline"') < text.index('<section id="activity"')


def test_the_workspace_page_sends_both_views_and_the_view_script(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Flow page").page
    text = client.get(f"/{workspace.id}").text
    board = text[text.index('<div id="workspace-board" class="workspace-view">'):]
    assert '<div class="row-tree">' in _rows_view(text)
    assert f'href="/{workspace.id}/page/{page.id}"' in _rows_view(text)
    assert '<section class="toc-board">' in board and '<li class="card" data-category="todo">' in board
    assert "function initWorkspaceView()" in text


def test_the_workspace_rows_group_a_toc_and_leave_the_stored_order_alone(client, production_mode):
    workspace = server.STORE.create_workspace("demo")
    toc = server.STORE.create_page(workspace.id, "toc", "Features").page
    closed = server.STORE.create_page(workspace.id, "simple-change", "Closed one", toc.id).page
    server.STORE.set_page_status(workspace.id, closed.id, "closed")
    draft = server.STORE.create_page(workspace.id, "simple-change", "Draft one", toc.id).page
    before = store.tree(server.STORE.load_workspace(workspace.id))
    # The activity above the views names the same pages, so the order is read inside the rows view.
    rows = _rows_view(client.get(f"/{workspace.id}").text)
    assert f'id="rows-group-{toc.id}-todo" data-category="todo" data-morph-keep="open" open>' in rows
    assert f'id="rows-group-{toc.id}-ended" data-category="ended" data-morph-keep="open">' in rows
    assert rows.index("Draft one") < rows.index("Closed one")
    assert store.tree(server.STORE.load_workspace(workspace.id)) == before
    assert [child["id"] for child in before["nodes"][0]["children"]] == [closed.id, draft.id]


def test_the_page_view_opens_with_the_same_top_line_without_a_view_switch(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "P").page
    text = client.get(f"/{workspace.id}/page/{page.id}").text
    assert _in_order(_topline(text), ">Live</a>", ">Timeline</a>", ">Guidance</a>",
                     'id="markdown-switch"', 'id="ac-open"')
    assert 'id="view-switch"' not in text
    assert text.index('<nav id="topline"') < text.index('<div id="layout">')
    sidebar = text[text.index('<nav id="sidebar">'):text.index('<main id="main">')]
    assert "mode-switch" not in sidebar


def test_the_page_view_nav_shows_a_dot_and_the_title_with_type_and_status_in_its_tooltip(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Flow page").page
    text = client.get(f"/{workspace.id}/page/{page.id}").text
    sidebar = text[text.index('<nav id="sidebar">'):text.index('<main id="main">')]
    assert '<div class="row-tree compact">' in sidebar
    assert f'href="/{workspace.id}/page/{page.id}" title="test-flow · draft"' in sidebar
    assert '<span class="dot" data-category="todo" aria-hidden="true"></span>' in sidebar


def test_page_view_renders_body_and_sidebar(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    server.STORE.mutate_page_batch(workspace.id, page.id, [
        {"command": "setBody", "args": {"statusRevisionToken": page.status_revision_token, "text": "The body."}}
    ])
    part = workspace.id.removeprefix("ws:")
    response = client.get(f"/ws:{part}/page/{page.id}")
    assert response.status_code == 200
    assert "The body." in response.text             # the rendered page body
    assert 'id="sidebar"' in response.text               # the nav sidebar layout


def _sidebar(page_html: str) -> str:
    return page_html[page_html.index('<nav id="sidebar">'):page_html.index('<main id="main">')]


def test_the_sidebar_workspace_link_goes_to_the_view_the_page_is_in(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    gone = server.STORE.create_page(workspace.id, "test-fields", "Gone").page
    server.STORE.archive_page(workspace.id, gone.id)
    workspace_link = '<a href="/{}"><strong>Workspace</strong></a>'
    assert workspace_link.format(f"{workspace.id}?archived=true") in client.get(f"/{workspace.id}/page/{gone.id}").text
    for query in ("", "?archived=true"):                        # an old link's ?archived=true changes nothing
        assert workspace_link.format(workspace.id) in client.get(f"/{workspace.id}/page/{page.id}{query}").text


def test_page_view_has_model_toggle_to_page_type_doc(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")
    response = client.get(f"/ws:{part}/page/{page.id}")
    assert response.status_code == 200
    assert 'id="show-model"' in response.text                            # the Model toggle button
    # The iframe points at THIS page's type-AND-state doc (a new test-fields page is `current`),
    # and defers loading via data-src (not src).
    assert 'data-src="/sphinx/page-types/test-fields-active.html"' in response.text
    assert 'id="model-view"' in response.text and "<iframe" in response.text


def test_model_toggle_absent_on_index_and_tree(client):
    # The toggle lives in _nav.html (page view only), never in _base.html-derived views.
    workspace = server.STORE.create_workspace("demo")
    server.STORE.create_page(workspace.id, "test-fields", "Page title")
    part = workspace.id.removeprefix("ws:")
    assert 'id="show-model"' not in client.get("/").text                 # workspace index
    assert 'id="show-model"' not in client.get(f"/ws:{part}").text       # workspace tree


def test_page_view_shows_archive_button(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")
    response = client.get(f"/ws:{part}/page/{page.id}")
    assert response.status_code == 200
    assert "Archive page" in response.text                              # not-yet-archived label
    assert f'action="/{workspace.id}/page/{page.id}/archive"' in response.text


def test_archive_route_archives_and_flips_button(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")

    # POST the Archive button -> 303 back to the page, so the browser loads it again with a GET.
    response = client.post(f"/ws:{part}/page/{page.id}/archive", follow_redirects=False)
    assert response.status_code == 303
    assert store.get_page(server.STORE.load_workspace(workspace.id), page.id).archived is True


def test_a_page_action_post_redirects_back_to_the_page_and_updates_open_tabs(client, monkeypatch):
    sent = []

    async def record_update():
        sent.append("update")

    async def record_reload():
        sent.append("reload")

    monkeypatch.setattr(server.ws_reloader, "update", record_update)
    monkeypatch.setattr(server.ws_reloader, "reload", record_reload)
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")
    view = f"http://testserver/ws:{part}/page/{page.id}?archived=true"
    response = client.post(f"/ws:{part}/page/{page.id}/archive", headers={"referer": view},
                           follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/ws:{part}/page/{page.id}?archived=true"
    assert sent == ["update"]


def test_a_page_action_returns_to_the_page_view_it_was_posted_from():
    page = "/ws:demo/page/test-fields:p1"
    assert server.page_view_after_action("demo", "test-fields:p1", f"http://host{page}?archived=true") == \
        f"{page}?archived=true"
    assert server.page_view_after_action("demo", "test-fields:p1", f"http://host{page}?markdown=true&archived=true") == \
        f"{page}?markdown=true&archived=true"
    assert server.page_view_after_action("demo", "test-fields:p1", f"http://host{page}") == page


def test_a_page_action_never_returns_anywhere_but_its_own_page():
    page = "/ws:demo/page/test-fields:p1"
    assert server.page_view_after_action("demo", "test-fields:p1", None) == page
    assert server.page_view_after_action("demo", "test-fields:p1", "http://host/ws:demo/page/test-fields:p2") == page
    assert server.page_view_after_action("demo", "test-fields:p1", "https://elsewhere.example/?next=/") == page


def test_a_listing_action_returns_to_the_listing_it_was_posted_from():
    page = "/ws:demo/page/test-fields:p1"
    assert server.page_view_after_action("demo", "test-fields:p1", "http://host/ws:demo?archived=true") == \
        "/ws:demo?archived=true"
    assert server.page_view_after_action("demo", "test-fields:p1", "http://host/ws:demo") == "/ws:demo"
    assert server.page_view_after_action("demo", "test-fields:p1", "http://host/ws:other?archived=true") == page


def test_keep_and_unkeep_routes_set_keep_and_return_to_the_listing(client, monkeypatch):
    sent = []

    async def record_update():
        sent.append("update")

    monkeypatch.setattr(server.ws_reloader, "update", record_update)
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    server.STORE.schedule_page_deletion(workspace.id, page.id)
    part = workspace.id.removeprefix("ws:")
    listing = f"http://testserver/ws:{part}?archived=true"
    response = client.post(f"/ws:{part}/page/{page.id}/keep", headers={"referer": listing}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == f"/ws:{part}?archived=true"
    stored = store.get_page(server.STORE.load_workspace(workspace.id), page.id)
    assert stored.kept is True and stored.delete_scheduled is False
    client.post(f"/ws:{part}/page/{page.id}/unkeep", headers={"referer": listing}, follow_redirects=False)
    assert store.get_page(server.STORE.load_workspace(workspace.id), page.id).kept is False
    assert sent == ["update", "update"]


def test_keep_on_a_live_page_answers_the_error_page(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    response = client.post(f"/{workspace.id}/page/{page.id}/keep", follow_redirects=False)
    assert response.status_code == 500 and "is not an archive root" in response.text


def test_the_whole_archive_delete_route_sets_the_named_unkept_roots_and_returns_to_the_archive(client):
    workspace = server.STORE.create_workspace("demo")
    old, kept, live = (server.STORE.create_page(workspace.id, "test-fields", title).page
                       for title in ("Old", "Kept", "Live"))
    for page in (old, kept):
        server.STORE.archive_page(workspace.id, page.id)
    server.STORE.keep_page(workspace.id, kept.id)
    part = workspace.id.removeprefix("ws:")
    response = client.post(f"/ws:{part}/archive/schedule-delete", data={"ids": [old.id, kept.id, live.id]},
                           follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == f"/ws:{part}?archived=true"
    loaded = server.STORE.load_workspace(workspace.id)
    assert loaded.pages[old.id].delete_scheduled is True
    assert loaded.pages[kept.id].delete_scheduled is False
    assert loaded.pages[live.id].delete_scheduled is False and loaded.pages[live.id].archived is False
    assert client.post(f"/ws:{part}/archive/schedule-delete", follow_redirects=False).status_code == 303


_SCRIPT_POST = {"X-Pasta-Fetch": "1"}


@pytest.mark.parametrize("action, data", [
    pytest.param("archive", None, id="archive"),
    pytest.param("unarchive", None, id="unarchive"),
    pytest.param("keep", None, id="keep"),
    pytest.param("unkeep", None, id="unkeep"),
    pytest.param("schedule-delete", None, id="schedule-delete"),
    pytest.param("unschedule-delete", None, id="unschedule-delete"),
    pytest.param("status", {"status": "open"}, id="status"),
])
def test_a_page_action_answers_a_script_post_204_and_a_form_post_303(client, action, data):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page title").page
    server.STORE.archive_page(workspace.id, page.id)                 # Keep and un-Keep need an archived page
    path = f"/{workspace.id}/page/{page.id}/{action}"
    script = client.post(path, data=data, headers=_SCRIPT_POST, follow_redirects=False)
    assert script.status_code == 204 and script.content == b"" and "location" not in script.headers
    form = client.post(path, data=data, follow_redirects=False)
    assert form.status_code == 303 and form.headers["location"] == f"/{workspace.id}/page/{page.id}"


def test_the_whole_archive_delete_answers_a_script_post_204_and_a_form_post_303(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Old").page
    server.STORE.archive_page(workspace.id, page.id)
    path = f"/{workspace.id}/archive/schedule-delete"
    script = client.post(path, data={"ids": [page.id]}, headers=_SCRIPT_POST, follow_redirects=False)
    assert script.status_code == 204 and script.content == b""
    assert server.STORE.load_workspace(workspace.id).pages[page.id].delete_scheduled is True
    form = client.post(path, data={"ids": [page.id]}, follow_redirects=False)
    assert form.status_code == 303 and form.headers["location"] == f"/{workspace.id}?archived=true"


def test_a_failed_script_post_answers_the_error_page_not_204(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    response = client.post(f"/{workspace.id}/page/{page.id}/keep", headers=_SCRIPT_POST, follow_redirects=False)
    assert response.status_code == 500 and "is not an archive root" in response.text


def test_the_archive_view_lists_only_archived_pages_under_the_banner(client):
    workspace = server.STORE.create_workspace("demo")
    live = server.STORE.create_page(workspace.id, "test-fields", "Live page").page
    gone = server.STORE.create_page(workspace.id, "test-fields", "Gone page").page
    server.STORE.archive_page(workspace.id, gone.id)
    archive_text = client.get(f"/{workspace.id}?archived=true").text
    rows = _rows_view(archive_text)
    assert "Gone page" in rows and "Live page" not in rows and "(A)" not in archive_text
    assert '<section id="archive-banner"' in archive_text and f'name="ids" value="{gone.id}"' in archive_text
    assert f'action="/{workspace.id}/page/{gone.id}/unarchive"' in rows
    live_text = client.get(f"/{workspace.id}").text
    assert "Gone page" not in _rows_view(live_text) and "Live page" in _rows_view(live_text)
    assert 'id="archive-banner"' not in live_text
    assert f'action="/{workspace.id}/page/{live.id}/archive"' in _rows_view(live_text)


def test_the_page_view_nav_lists_the_archive_when_the_page_is_in_it(client):
    workspace = server.STORE.create_workspace("demo")
    live = server.STORE.create_page(workspace.id, "test-fields", "Live page").page
    gone = server.STORE.create_page(workspace.id, "test-fields", "Gone page").page
    server.STORE.archive_page(workspace.id, gone.id)
    archived = _sidebar(client.get(f"/{workspace.id}/page/{gone.id}").text)
    assert f'href="/{workspace.id}/page/{gone.id}"' in archived and f"/page/{live.id}" not in archived
    assert "row-button" not in archived
    shown = _sidebar(client.get(f"/{workspace.id}/page/{live.id}?archived=true").text)
    assert f'href="/{workspace.id}/page/{live.id}"' in shown and f"/page/{gone.id}" not in shown


def test_page_actions_post_with_fetch_and_post_the_form_on_anything_but_204(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page title").page
    text = client.get(f"/ws:{workspace.id.removeprefix('ws:')}/page/{page.id}").text
    listener = 'document.getElementById("page-actions").addEventListener("submit"'
    assert text.index('id="status-form"') < text.index(listener)   # the forms exist when the script runs
    script = text[text.index(listener):]
    # Every click is taken over; the socket only decides between fetch and the form's own post.
    assert script.index("event.preventDefault()") < script.index("if (window.__ws_reloader_open)")
    assert script.index("if (window.__ws_reloader_open)") < script.index("form.submit()")
    assert 'method: "POST"' in script
    assert 'redirect: "manual"' in script
    assert '"X-Pasta-Fetch": "1"' in script
    assert "accepted = response.status === 204" in script


def test_unarchive_route_restores_page(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    server.STORE.archive_page(workspace.id, page.id)
    part = workspace.id.removeprefix("ws:")

    response = client.post(f"/ws:{part}/page/{page.id}/unarchive", follow_redirects=False)
    assert response.status_code == 303
    assert store.get_page(server.STORE.load_workspace(workspace.id), page.id).archived is False


def test_page_view_shows_set_to_delete_button(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")

    response = client.get(f"/ws:{part}/page/{page.id}")
    assert response.status_code == 200
    assert "Set to delete" in response.text                             # not-yet-scheduled label
    assert f'action="/{workspace.id}/page/{page.id}/schedule-delete"' in response.text


def test_page_view_button_flips_to_cancel_delete_when_scheduled(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")
    server.STORE.schedule_page_deletion(workspace.id, page.id)

    # No archived=true needed: the page route resolves through get_page, which does not
    # filter on archived - only the tree and search views apply the subtree rule.
    response = client.get(f"/ws:{part}/page/{page.id}")
    assert response.status_code == 200
    assert "Cancel delete" in response.text
    assert f'action="/{workspace.id}/page/{page.id}/unschedule-delete"' in response.text


def test_schedule_delete_route_schedules_and_archives(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")

    response = client.post(f"/ws:{part}/page/{page.id}/schedule-delete", follow_redirects=False)
    assert response.status_code == 303
    stored = store.get_page(server.STORE.load_workspace(workspace.id), page.id)
    assert stored.delete_scheduled is True
    assert stored.archived is True


def test_unschedule_delete_route_cancels_but_keeps_the_page_archived(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")
    server.STORE.schedule_page_deletion(workspace.id, page.id)

    response = client.post(f"/ws:{part}/page/{page.id}/unschedule-delete", follow_redirects=False)
    assert response.status_code == 303
    stored = store.get_page(server.STORE.load_workspace(workspace.id), page.id)
    assert stored.delete_scheduled is False
    assert stored.archived is True


def test_page_view_shows_state_dropdown_next_to_archive(client):
    # test-flow's FSM is draft -> open -> closed; a fresh page is `draft`.
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page title").page
    part = workspace.id.removeprefix("ws:")
    response = client.get(f"/ws:{part}/page/{page.id}")
    assert response.status_code == 200
    # The dropdown posts to the new /status route and offers every FSM state, current one selected.
    assert f'action="/{workspace.id}/page/{page.id}/status"' in response.text
    assert 'id="status-select"' in response.text and 'name="status"' in response.text
    assert 'value="draft" selected' in response.text          # current state preselected
    assert 'value="open"' in response.text and 'value="closed"' in response.text


def test_state_dropdown_absent_on_index_and_tree(client):
    # Like the Archive/Model controls, the dropdown lives only in the single-page view.
    workspace = server.STORE.create_workspace("demo")
    server.STORE.create_page(workspace.id, "test-flow", "Page title")
    part = workspace.id.removeprefix("ws:")
    assert 'id="status-select"' not in client.get("/").text
    assert 'id="status-select"' not in client.get(f"/ws:{part}").text


def test_status_route_sets_state_bypassing_fsm(client):
    # draft -> closed is NOT a single legal FSM transition (draft -> open -> closed); the direct
    # override sets it anyway, proving it bypasses the modelled transition guards.
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page title").page
    assert page.status == "draft"
    part = workspace.id.removeprefix("ws:")

    response = client.post(f"/ws:{part}/page/{page.id}/status", data={"status": "closed"}, follow_redirects=False)
    assert response.status_code == 303
    assert store.get_page(server.STORE.load_workspace(workspace.id), page.id).status == "closed"


def test_set_page_status_rejects_unknown_state(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page title").page
    with pytest.raises(ValidationError):
        server.STORE.set_page_status(workspace.id, page.id, "not-a-state")


def test_reloader_websocket_sends_a_heartbeat(client):
    with client.websocket_connect("/ws/reloader") as websocket:
        assert websocket.receive_json() == {"heartbeat": 1}   # on connect, then every 5 s


def test_the_vendored_morph_library_is_served_locally(client):
    response = client.get("/static/idiomorph/idiomorph.min.js")
    assert response.status_code == 200
    assert "Idiomorph" in response.text


def test_the_reloader_updates_in_place_on_a_data_change(client):
    text = client.get("/").text
    assert "data.reload === 1" in text
    assert "data.update === 1" in text
    assert "fetch(location.href" in text
    assert "Idiomorph.morph(document.body, fetched.body.childNodes" in text
    assert 'morphStyle: "innerHTML"' in text
    assert "beforeAttributeUpdated" in text


def test_the_reloader_publishes_whether_its_socket_is_open(client):
    text = client.get("/").text
    assert "window.__ws_reloader_open = true" in text
    assert "window.__ws_reloader_open = false" in text


def test_a_live_view_loads_the_morph_library_before_the_reloader(client):
    text = client.get("/").text
    assert '<script src="/static/idiomorph/idiomorph.min.js"></script>' in text
    assert text.index("/static/idiomorph/idiomorph.min.js") < text.index("/ws/reloader")


def test_the_theme_choice_is_kept_out_of_the_morph(client):
    text = client.get("/").text
    assert 'id="theme-light" data-morph-keep="checked"' in text
    assert 'id="theme-dark" data-morph-keep="checked"' in text


def test_the_view_toggle_state_is_kept_out_of_the_morph(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    text = client.get(f"/ws:{workspace.id.removeprefix('ws:')}/page/{page.id}").text
    assert 'id="show-page" data-morph-keep="aria-pressed"' in text
    assert 'id="show-model" data-morph-keep="aria-pressed"' in text
    assert 'id="view-body" data-morph-keep="class"' in text
    assert 'id="model-view" data-morph-keep="src hidden"' in text
    assert 'modelView.getAttribute("src") !== modelView.dataset.src' in text


_NODE = shutil.which("node")


def _run_workspace_view(stored=None, storage_throws=False, clicks=0):
    """Run _workspace_view.js under node against a stub root element and localStorage, click its switch
    `clicks` times, and return the root's classes and the stored view."""
    script = (Path(server.__file__).parent / "templates" / "_workspace_view.js").read_text(encoding="utf-8")
    harness = f"""
const classes = new Set();
const root = {{classList: {{add: c => classes.add(c), contains: c => classes.has(c),
                            toggle: (c, on) => on ? classes.add(c) : classes.delete(c)}}}};
const listeners = [];
const store = {{}};
const stored = {json.dumps(stored)};
if (stored !== null) store["workspace-view"] = stored;
const storage = {json.dumps(storage_throws)}
  ? {{getItem() {{ throw new Error("blocked"); }}, setItem() {{ throw new Error("blocked"); }}}}
  : {{getItem: key => (key in store ? store[key] : null), setItem: (key, value) => {{ store[key] = String(value); }}}};
// Defined rather than assigned, since a node with web storage enabled has a localStorage of its own.
for (const [name, value] of Object.entries({{window: {{}}, Element: class {{}}, localStorage: storage,
    document: {{documentElement: root, addEventListener: (type, listener) => listeners.push(listener)}}}})) {{
  Object.defineProperty(globalThis, name, {{value, configurable: true, writable: true}});
}}
{script}
const link = new Element();
link.closest = selector => (selector === "#view-switch" ? link : null);
for (let i = 0; i < {clicks}; i++) listeners.forEach(listener => listener({{target: link, preventDefault() {{}}}}));
console.log(JSON.stringify({{classes: [...classes].sort(), stored: store["workspace-view"] ?? null}}));
"""
    # Fed on stdin rather than as an -e argument, which would depend on the command line's quoting.
    result = subprocess.run([_NODE, "-"], input=harness, capture_output=True, text=True, encoding="utf-8",
                            check=True)
    return json.loads(result.stdout)


needs_node = pytest.mark.skipif(_NODE is None, reason="node is not installed")


@needs_node
def test_the_workspace_view_shows_rows_with_no_stored_choice():
    assert _run_workspace_view() == {"classes": ["workspace-views"], "stored": None}


@needs_node
def test_the_workspace_view_restores_a_stored_board():
    assert _run_workspace_view("board")["classes"] == ["workspace-view-board", "workspace-views"]


@needs_node
def test_the_workspace_view_shows_rows_for_any_other_stored_value():
    assert _run_workspace_view("cards")["classes"] == ["workspace-views"]


@needs_node
def test_the_workspace_view_switch_flips_the_view_and_remembers_it():
    assert _run_workspace_view(clicks=1) == {"classes": ["workspace-view-board", "workspace-views"],
                                             "stored": "board"}
    assert _run_workspace_view(clicks=2) == {"classes": ["workspace-views"], "stored": "rows"}


@needs_node
def test_the_workspace_view_works_without_storage():
    assert _run_workspace_view(storage_throws=True) == {"classes": ["workspace-views"], "stored": None}
    assert _run_workspace_view(storage_throws=True, clicks=1)["classes"] == ["workspace-view-board",
                                                                             "workspace-views"]


def _shipped_feature_log(workspace_id: str) -> None:
    page_id = "feature-brief:mrw7chrt-def44a"
    server.STORE.events_path(workspace_id).write_text(to_jsonl([
        {"at": "2026-07-22T14:53:00+00:00", "event": "created", "pageId": page_id,
         "type": "feature-brief", "title": "Anchored insert", "status": "draft"},
        {"at": "2026-07-22T16:20:00+00:00", "event": "status", "pageId": page_id,
         "type": "feature-brief", "title": "Anchored insert", "status": "shipped", "from": "draft"},
    ]), encoding="utf-8")


def _next_live(websocket):
    # The heartbeat and a round's payload are sent independently, so either may come first.
    for _ in range(3):
        message = websocket.receive_json()
        if "timeline" in message:
            return message
    raise AssertionError("no timeline arrived")


def test_an_events_tab_behind_the_log_is_sent_the_rebuilt_timeline_on_connect(client, monkeypatch):
    monkeypatch.setenv("PASTA_CLEANUP", "0")     # entering the client runs the app's lifespan
    workspace = server.STORE.create_workspace("demo")
    _shipped_feature_log(workspace.id)
    # Entered, the client shares one event loop between its requests and its sockets, so the round a
    # connect starts runs on the loop the socket lives on.
    with TestClient(server.app) as live, \
            live.websocket_connect(f"/ws/events/{workspace.id}?digest=stale") as websocket:
        message = _next_live(websocket)
    assert message["digest"] == items_digest(server.STORE.read_events(workspace.id))
    assert len(message["timeline"]["lines"]) == 1
    assert server.ws_events.active == []                     # a closed tab stops watching


def test_an_events_tab_drawn_from_the_current_log_is_sent_nothing_until_a_write_changes_it(client, monkeypatch):
    monkeypatch.setenv("PASTA_CLEANUP", "0")
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page title").page
    rendered = items_digest(server.STORE.read_events(workspace.id))
    part = workspace.id.removeprefix("ws:")
    with TestClient(server.app) as live, \
            live.websocket_connect(f"/ws/events/{workspace.id}?digest={rendered}") as websocket:
        assert websocket.receive_json() == {"heartbeat": 1}
        posted = live.post(f"/ws:{part}/page/{page.id}/status", data={"status": "open"}, follow_redirects=False)
        assert posted.status_code == 303
        message = _next_live(websocket)
    # Had the connect re-sent what the tab was drawn from, this would carry the rendered digest.
    assert message["digest"] == items_digest(server.STORE.read_events(workspace.id)) != rendered
    assert message["timeline"]["lines"] == []          # a fixture type is logged but draws no line


def test_events_socket_of_an_unknown_workspace_stays_open_on_heartbeats(client):
    with client.websocket_connect("/ws/events/ws:nope-000000") as websocket:
        assert websocket.receive_json() == {"heartbeat": 1}


def _recent_call(page_id, tool="getPage"):
    return {"at": datetime.now(timezone.utc).isoformat(), "kind": "call", "pageId": page_id, "tool": tool,
            "write": False, "bytes": 10}


def _next_timeline(websocket):
    return _next_live(websocket)["timeline"]


def test_the_activity_socket_sends_its_page_s_timeline_on_connect(client, monkeypatch):
    monkeypatch.setenv("PASTA_CLEANUP", "0")     # entering the client runs the app's lifespan
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page").page
    server.STORE.create_page(workspace.id, "test-flow", "Other")
    server.STORE.append_activity(workspace.id, [_recent_call(page.id)])
    with TestClient(server.app) as live, \
            live.websocket_connect(f"/ws/activity/{workspace.id}?page={page.id}") as websocket:
        timeline = _next_timeline(websocket)
    assert [line["id"] for line in timeline["lines"]] == [page.id]
    assert [mark["kind"] for mark in timeline["lines"][0]["marks"]] == ["status", "call"]
    assert server.ws_activity.active == []                  # a closed tab stops watching


def test_a_status_change_in_the_browser_streams_to_a_watching_activity_tab(client, monkeypatch):
    monkeypatch.setenv("PASTA_CLEANUP", "0")
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page title").page
    part = workspace.id.removeprefix("ws:")
    with TestClient(server.app) as live, live.websocket_connect(f"/ws/activity/{workspace.id}") as websocket:
        _next_timeline(websocket)                              # the catch-up on connect
        posted = live.post(f"/ws:{part}/page/{page.id}/status", data={"status": "open"}, follow_redirects=False)
        assert posted.status_code == 303
        timeline = _next_timeline(websocket)
    [line] = timeline["lines"]
    assert [(mark["kind"], mark["status"]) for mark in line["marks"]] == [("status", "draft"), ("status", "open")]


def test_an_activity_socket_of_an_unknown_workspace_stays_open_on_heartbeats(client):
    with client.websocket_connect("/ws/activity/ws:nope-000000") as websocket:
        assert websocket.receive_json() == {"heartbeat": 1}


def test_an_activity_tab_drawn_from_the_current_items_is_sent_nothing_until_they_change(client, monkeypatch):
    monkeypatch.setenv("PASTA_CLEANUP", "0")
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page title").page
    server.STORE.append_activity(workspace.id, [_recent_call(page.id)])  # pyright: ignore[reportArgumentType]
    rendered = items_digest([server.STORE.read_activity(workspace.id), server.STORE.read_events(workspace.id)])
    part = workspace.id.removeprefix("ws:")
    with TestClient(server.app) as live, \
            live.websocket_connect(f"/ws/activity/{workspace.id}?page={page.id}&digest={rendered}") as websocket:
        assert websocket.receive_json() == {"heartbeat": 1}
        posted = live.post(f"/ws:{part}/page/{page.id}/status", data={"status": "open"}, follow_redirects=False)
        assert posted.status_code == 303
        message = _next_live(websocket)
    now = items_digest([server.STORE.read_activity(workspace.id), server.STORE.read_events(workspace.id)])
    # Had the connect re-sent what the tab was drawn from, this would carry the rendered digest.
    assert message["digest"] == now != rendered
    [line] = message["timeline"]["lines"]
    assert [mark["kind"] for mark in line["marks"]] == ["status", "call", "status"]


def _activity(html: str) -> tuple[dict, str]:
    match = re.search(r'<script type="application/json" id="activity-data" data-workspace="[^"]*" '
                      r'data-page="([^"]*)" data-digest="[0-9a-f]{16}">(.*?)</script>', html, re.S)
    assert match is not None
    return json.loads(match.group(2)), match.group(1)


def test_a_page_view_shows_the_activity_of_the_page_and_every_page_beneath_it(client):
    workspace = server.STORE.create_workspace("demo")
    parent = server.STORE.create_page(workspace.id, "test-flow", "Parent").page
    child = server.STORE.create_page(workspace.id, "test-flow", "Child", parent.id).page
    sibling = server.STORE.create_page(workspace.id, "test-flow", "Sibling").page
    server.STORE.append_activity(workspace.id, [_recent_call(child.id), _recent_call(sibling.id),
                                                _recent_call(None, "tree")])
    data, scope = _activity(client.get(f"/{workspace.id}/page/{parent.id}").text)
    assert scope == parent.id
    assert [line["id"] for line in data["lines"]] == [parent.id, child.id, workspace.id]


def test_the_workspace_index_shows_every_page_and_the_calls_that_name_none(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page").page
    server.STORE.append_activity(workspace.id, [_recent_call(None, "search")])
    data, scope = _activity(client.get(f"/{workspace.id}").text)
    assert scope == ""
    assert {line["id"]: line["colour"] for line in data["lines"]} == {page.id: "page", workspace.id: "workspace"}


def test_a_page_view_shows_a_line_for_each_agent_that_worked_on_the_page_and_no_other(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page").page
    other = server.STORE.create_page(workspace.id, "test-flow", "Other").page
    server.STORE.append_activity(workspace.id, [
        {**_recent_call(page.id), "agentId": "agent:a"}, {**_recent_call(None, "tree"), "agentId": "agent:a"},
        {**_recent_call(other.id), "agentId": "agent:b"}, {**_recent_call(None, "search"), "agentId": "agent:b"}])
    data, _ = _activity(client.get(f"/{workspace.id}/page/{page.id}").text)
    assert {line["id"]: line["colour"] for line in data["lines"]} == {page.id: "page", "agent:a": "agent"}
    data, _ = _activity(client.get(f"/{workspace.id}").text)
    assert {"agent:a", "agent:b"} <= {line["id"] for line in data["lines"]}


def test_the_page_view_and_the_index_carry_the_digest_of_their_activity_items(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page").page
    server.STORE.append_activity(workspace.id, [_recent_call(page.id)])  # pyright: ignore[reportArgumentType]
    digest = items_digest([server.STORE.read_activity(workspace.id), server.STORE.read_events(workspace.id)])
    for path in (f"/{workspace.id}", f"/{workspace.id}/page/{page.id}"):
        html = client.get(path).text
        assert re.search(rf'id="activity-data"[^>]*data-digest="{digest}"', html), path


def test_the_activity_sits_at_the_top_and_out_of_the_in_place_update(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page").page
    page_html = client.get(f"/{workspace.id}/page/{page.id}").text
    tree_html = client.get(f"/{workspace.id}").text
    for html in (page_html, tree_html):
        assert '<section id="activity" class="activity" data-morph-skip' in html
    assert page_html.index('id="page-view"') < page_html.index('id="activity"') < page_html.index('id="page-actions"')
    assert tree_html.index(">Guidance</a>") < tree_html.index('id="activity"')


def test_a_section_a_script_owns_is_left_out_of_the_in_place_update(client):
    workspace = server.STORE.create_workspace("demo")
    text = client.get(f"/{workspace.id}").text
    assert ('beforeNodeMorphed: (oldNode) => !(oldNode instanceof Element && oldNode.hasAttribute("data-morph-skip"))'
            in text)


def test_a_scope_with_nothing_in_the_last_day_says_so(client):
    workspace = server.STORE.create_workspace("demo")          # no pages, so nothing was logged
    html = client.get(f"/{workspace.id}").text
    assert '<p class="ac-empty" id="ac-empty">No activity in the last 24 hours.</p>' in html
    assert '<div id="ac-live" hidden>' in html


def test_activity_colours_are_theme_tokens_defined_for_both_themes():
    css = (Path(server.__file__).parent / "static" / "styles.css").read_text(encoding="utf-8")
    for theme in ("body.light {", "body.dark {"):
        block = css[css.index(theme):]
        block = block[:block.index("}")]
        assert "--line-page:" in block and "--line-workspace:" in block and "--line-agent:" in block
    section = css[css.index("/* Activity timeline"):]
    assert not re.search(r"#[0-9a-fA-F]{3,6}\b", section)


def _styles() -> str:
    return (Path(server.__file__).parent / "static" / "styles.css").read_text(encoding="utf-8")


def _theme_block(css: str, theme: str) -> str:
    block = css[css.index(f"body.{theme} {{"):]
    return block[:block.index("}")]


def test_the_status_tokens_are_defined_for_both_themes():
    css = _styles()
    for theme in ("light", "dark"):
        block = _theme_block(css, theme)
        assert all(f"--status-{category}:" in block for category in ("todo", "progress", "ended"))


def test_the_archive_tokens_are_defined_for_both_themes():
    css = _styles()
    for theme in ("light", "dark"):
        block = _theme_block(css, theme)
        assert all(f"{token}:" in block for token in ("--archive-tint", "--archive-accent", "--text-on-archive-accent"))


def test_the_archive_styles_mark_the_place_fill_a_pressed_keep_and_never_hide_the_buttons():
    css = re.sub(r"/\*.*?\*/", "", _styles(), flags=re.S)
    for selector in ('.row-button-keep[aria-pressed="true"]', ".topline.in-archive",
                     "#workspace-listing.in-archive .workspace-view", ".archive-banner {", ".row-meta {",
                     ".row-tree .row-line {", ".card-actions {", ".mode-switch [aria-current] {"):
        assert selector in css, selector
    hidden = r"\.row-(?:actions|action|button)[^{]*\{[^}]*(?:display:\s*none|visibility:\s*hidden|opacity:\s*0[;}\s])"
    assert not re.search(hidden, css)
    assert '.row-tree .row[data-category="ended"] > .row-line > a .row-title' in css
    assert ".row-tree .row-toc > .row-line > a .row-title" in css


def _media(css: str, query: str) -> list[str]:
    """The body of every `@media (<query>)` block in `css`."""
    return re.findall(r"@media \(" + re.escape(query) + r"\) \{(.*?)\n\}", css, flags=re.S)


def _narrow_board(css: str) -> str:
    """The one narrow-screen block that holds the board's rules - at 620px, the front page's width too."""
    blocks = [block for block in _media(css, "max-width: 620px") if ".board {" in block]
    assert len(blocks) == 1
    return blocks[0]


def test_the_board_is_three_columns_one_on_a_narrow_screen_and_no_chip_has_a_fill_of_its_own():
    css = re.sub(r"/\*.*?\*/", "", _styles(), flags=re.S)
    three = "grid-template-columns: repeat(3, minmax(0, 1fr))"
    assert re.search(r"(?:^|\n)\.board \{[^}]*" + re.escape(three), css)
    assert re.search(r"\.board-reference \.cards \{[^}]*" + re.escape(three), css)
    narrow = _narrow_board(css)
    assert ".board { grid-template-columns: 1fr; }" in narrow
    assert ".board-reference .cards { grid-template-columns: 1fr; }" in narrow


def test_an_empty_board_column_is_hidden_on_a_narrow_screen():
    css = re.sub(r"/\*.*?\*/", "", _styles(), flags=re.S)
    assert ".board-col[data-empty] { display: none; }" in _narrow_board(css)


def test_the_card_button_line_clicks_through_and_a_hovered_button_shows_the_link_style():
    css = re.sub(r"/\*.*?\*/", "", _styles(), flags=re.S)
    assert re.search(r"\.card-actions \{[^}]*pointer-events: none;", css)
    assert ".card-actions .row-button { pointer-events: auto; }" in css
    assert ".card:has(.card-actions .row-button:hover) .card-title a { text-decoration: underline; }" in css
    assert '.tag-status[data-category="progress"]' not in css


def test_the_listing_styles_take_every_colour_from_a_theme_token(client):
    css = _styles()
    section = re.sub(r"/\*.*?\*/", "", css[css.index("/* Status categories"):], flags=re.S)
    values = re.findall(r"(?:^|[;{\s])(?:color|background|border(?:-left)?|outline)\s*:\s*([^;}]+)", section)
    assert values and all("var(--" in value or value.strip() in ("none", "transparent", "inherit", "0")
                          for value in values)
    names = {name for value in values for name in re.findall(r"var\((--[a-z-]+)", value)}
    declared = {"--category"} | {name for theme in ("light", "dark")
                                 for name in re.findall(r"(--[a-z-]+):", _theme_block(css, theme))}
    for theme in ("light", "dark"):
        sheet = client.get(f"/static/water.css/{theme}.min.css").text
        assert all(name in declared or f"{name}:" in sheet for name in names)


def test_without_the_script_the_rows_show_and_the_view_switch_hides():
    css = _styles()
    assert "#workspace-board { display: none; }" in css
    assert ".view-switch, .view-switch + .ac-sep { display: none; }" in css
    assert ":root.workspace-view-board #workspace-board { display: block; }" in css
    assert ":root.workspace-view-board #workspace-rows { display: none; }" in css


def _activity_section(html: str) -> str:
    return html[html.index('<section id="activity"'):html.index("</section>")]


def _scrubber_end(html: str, scrubber_id: str) -> float:
    """The furthest a scrubber drags: a browser keeps a range input's value on its step grid."""
    match = re.search(rf'<input type="range" id="{scrubber_id}" min="0" max="([^"]+)" step="([^"]+)"', html)
    assert match is not None
    end, step = match.groups()
    return float(end if step == "any" else Decimal(end) // Decimal(step) * Decimal(step))


def test_the_activity_scrubber_reaches_the_last_mark(client):
    workspace = server.STORE.create_workspace("demo")
    first = datetime.now(timezone.utc) - timedelta(minutes=1)
    server.STORE.append_activity(workspace.id, [
        {**_recent_call(None, "search"), "at": at.isoformat()} for at in (first, first + timedelta(seconds=10.1))])
    html = client.get(f"/{workspace.id}").text
    data, _scope = _activity(html)
    assert data["duration"] == data["feed"][-1]["p"] == 0.505
    assert _scrubber_end(html, "ac-scrub") == 0.505


def test_the_latest_changes_start_hidden_behind_a_symbol_in_the_legend(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page").page
    section = _activity_section(client.get(f"/{workspace.id}/page/{page.id}").text)
    legend = section[section.index('<ul class="ac-legend">'):]
    legend = legend[:legend.index("</ul>")]
    assert ('<button type="button" class="ac-symbol" id="ac-feed-toggle" aria-expanded="false" '
            'aria-controls="ac-feed" aria-label="Show the latest changes" title="Latest changes">▸</button>') in legend
    assert '<ol class="ac-feed" id="ac-feed" hidden></ol>' in section and "<details" not in section
    assert '<ol class="tl-feed" id="tl-feed"></ol>' in client.get(f"/{workspace.id}/timeline").text


OPEN_LINK = ('<button type="button" class="ac-open" id="ac-open" aria-expanded="false" '
             'aria-controls="ac-body" data-morph-keep="hidden aria-expanded">Activity ▸</button>')


def test_the_index_puts_the_activity_link_in_its_top_line_after_guidance(client):
    workspace = server.STORE.create_workspace("demo")
    html = client.get(f"/{workspace.id}").text
    assert re.search(r'>Guidance</a>\s*<span class="ac-sep">·</span>\s*' + re.escape(OPEN_LINK), html)
    assert html.index(OPEN_LINK) < html.index('<section id="activity"')
    assert 'id="ac-open"' not in _activity_section(html)
    css = (Path(server.__file__).parent / "static" / "styles.css").read_text(encoding="utf-8")
    assert ".ac-sep:has(+ #ac-open[hidden]) { display: none; }" in css


def test_the_activity_starts_collapsed_to_a_link_and_closes_from_a_symbol_after_the_caption(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page").page
    html = client.get(f"/{workspace.id}/page/{page.id}").text
    section = _activity_section(html)
    assert html.index(OPEN_LINK) < html.index('<section id="activity"')
    assert '<div id="ac-body" hidden>' in section
    assert re.search(r'<span class="ac-caption">Activity, last 24 hours</span>\s*'
                     r'<button type="button" class="ac-symbol" id="ac-close"', section)
    assert section.index('class="ac-controls"') < section.index('id="ac-empty"') < section.index('id="ac-live"')


def test_every_call_takes_one_symbol_and_one_legend_entry(client):
    workspace = server.STORE.create_workspace("demo")
    html = client.get(f"/{workspace.id}").text
    legend = html[html.index('<ul class="ac-legend">'):]
    legend = legend[:legend.index("</ul>")]
    assert legend.count('class="ac-call"') == 1 and ">Call</li>" in legend
    css = (Path(server.__file__).parent / "static" / "styles.css").read_text(encoding="utf-8")
    assert "ac-write" not in html and "ac-write" not in css
    assert ".ac-call { stroke: var(--c); stroke-width: 3; }" in css


def test_links_and_refs_take_one_hollow_diamond_and_one_legend_entry(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page").page
    for path in (f"/{workspace.id}", f"/{workspace.id}/page/{page.id}"):
        html = client.get(path).text
        legend = html[html.index('<ul class="ac-legend">'):]
        legend = legend[:legend.index("</ul>")]
        assert re.search(r'<path class="ac-link" [^>]*/></svg>Link / ref added</li>', legend), path
        assert legend.count("<li>") == 4, path      # status change, archived or unarchived, call, link / ref
    css = (Path(server.__file__).parent / "static" / "styles.css").read_text(encoding="utf-8")
    assert ".ac-link { fill: var(--background-body); stroke: var(--c); stroke-width: 1.5; }" in css


def test_the_activity_legend_keeps_the_open_circle_for_archived_or_unarchived(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-flow", "Page").page
    for path in (f"/{workspace.id}", f"/{workspace.id}/page/{page.id}"):
        html = client.get(path).text
        legend = html[html.index('<ul class="ac-legend">'):]
        legend = legend[:legend.index("</ul>")]
        assert re.search(r'<circle class="ac-stop" [^>]*/></svg>Archived or unarchived</li>', legend), path
        assert re.search(r'<circle class="ac-stop ac-transition" [^>]*/></svg>Status change</li>', legend), path


def test_every_time_both_timelines_show_is_24_hour():
    templates = Path(server.__file__).parent / "templates"
    for name in ("_activity.js", "_timeline.js"):
        source = (templates / name).read_text(encoding="utf-8")
        formats = re.findall(r"toLocale\w*String\(undefined, \{([^}]*)\}", source)
        with_hours = [options for options in formats if "hour" in options]
        assert with_hours and all('hourCycle: "h23"' in options for options in with_hours), name


def test_the_activity_play_button_matches_the_timeline_s_and_the_section_keeps_half_a_rem_below(client):
    css = (Path(server.__file__).parent / "static" / "styles.css").read_text(encoding="utf-8")
    assert "#ac-play { min-width: 6.5rem; margin: 0; }" in css
    assert ".activity { margin: 0.5rem 0; }" in css
    workspace = server.STORE.create_workspace("demo")
    assert "#tl-play { min-width: 6.5rem; margin: 0; }" in client.get(f"/{workspace.id}/timeline").text


def test_responses_disable_caching(client):
    # No-cache is stamped by middleware, so it covers both HTML routes and - the real target -
    # the /static mount where image/asset files are served.
    assert client.get("/").headers["cache-control"] == "no-cache, no-store, must-revalidate"


def test_page_view_renders_the_structured_body(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    server.STORE.mutate_page_batch(workspace.id, page.id, [
        {"command": "setBody", "args": {"statusRevisionToken": page.status_revision_token, "text": "The body."}},
        {"command": "addItem", "args": {"statusRevisionToken": page.status_revision_token, "text": "Item one", "note": "a note"}},
    ])
    part = workspace.id.removeprefix("ws:")
    response = client.get(f"/ws:{part}/page/{page.id}")
    assert response.status_code == 200
    assert '<article class="pasta-page">' in response.text
    assert "<dt>text</dt><dd><p>Item one</p></dd>" in response.text
    assert "<dt>note</dt><dd><p>a note</p></dd>" in response.text
    assert '<nav class="page-contents"' in response.text
    assert "The body." in response.text                 # the prose field still reaches the page
    assert 'id="sidebar"' in response.text              # the nav sidebar layout


def _retype(workspace_id, page_id, type_tag, sections):
    """Leave a page stored under a page type the registry does not know, holding `sections`."""
    loaded = server.STORE.load_workspace(workspace_id)
    loaded.pages[page_id].type, loaded.pages[page_id].sections = type_tag, sections
    server.STORE._write_file(server.STORE._path_for(workspace_id), loaded)


def test_a_page_of_an_unregistered_type_shows_its_stored_fields_under_the_error(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Research notes").page
    _retype(workspace.id, page.id, "solution-research", {
        "understanding": {"body": "What we learned.\n\nAnd what it means."},
        "review": {"verdict": "approve", "findings": [{"id": "f1", "text": "One finding"}]},
    })
    error = f"Page '{page.id}' has unregistered type 'solution-research'."
    for query in ("", "?archived=true"):
        response = client.get(f"{_page_path(workspace, page)}{query}")
        assert response.status_code == 200, query
        text = response.text
        assert _in_order(text, "Research notes", html.escape(error), "What we learned.",
                         "<dt>verdict</dt><dd>approve</dd>", "<dt>text</dt><dd><p>One finding</p></dd>"), query
        assert "MCP" in text[text.index(html.escape(error)):text.index("What we learned.")], query
        assert 'id="sidebar"' in text and 'id="archive-form"' in text, query
        assert 'id="status-form"' not in text, query          # no FSM to pick a state from
    for refused in (store.render_markdown, store.outline):    # the MCP keeps refusing the page
        with pytest.raises(PastaError, match=re.escape(error)):
            refused(server.STORE.load_workspace(workspace.id), page.id)


def test_the_markdown_view_of_an_unregistered_page_is_its_stored_fields_under_the_error(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Research notes").page
    _retype(workspace.id, page.id, "solution-research", {
        "understanding": {"body": "What we learned.\n\nAnd what it means."},
        "review": {"verdict": "approve", "findings": [{"id": "f1", "text": "One finding"}]},
    })
    error = f"Page '{page.id}' has unregistered type 'solution-research'."
    response = client.get(f"{_page_path(workspace, page)}?markdown=true")
    assert response.status_code == 200
    source = _source_text(response.text)
    assert source.startswith("# Research notes\n\n*solution-research* · `")
    assert "## understanding\n\nWhat we learned.\n\nAnd what it means.\n\n## review\n\n" in source
    assert "- **verdict:** approve" in source and "One finding" in source
    assert source.endswith("## Child pages\n\n*None.*\n")
    assert error not in source                                # a copy of the source is the Markdown alone
    assert _in_order(response.text, '<article class="pasta-page raw-markdown">', html.escape(error),
                     '<pre class="markdown-source">')         # the error is inside the raw view's article
    with pytest.raises(PastaError, match=re.escape(error)):   # renderPage still refuses it
        store.render_markdown(server.STORE.load_workspace(workspace.id), page.id)


def test_the_model_toggle_is_disabled_on_a_page_whose_type_is_not_registered(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Research notes").page
    _retype(workspace.id, page.id, "solution-research", {"understanding": {"body": "x"}})
    text = client.get(_page_path(workspace, page)).text
    assert re.search(r'<button[^>]*id="show-model"[^>]*\bdisabled\b', text)
    assert 'data-src="/sphinx/' not in text
    fine = server.STORE.create_page(workspace.id, "test-fields", "Fine").page
    fine_text = client.get(_page_path(workspace, fine)).text
    assert not re.search(r'<button[^>]*id="show-model"[^>]*\bdisabled\b', fine_text)
    assert 'data-src="/sphinx/page-types/test-fields-active.html"' in fine_text


# --- Raw Markdown view (?markdown=true) ------------------------------------------
# The agent Markdown, exactly as renderPage returns it, shown as escaped source text.

def _page_path(workspace, page):
    return f"/{workspace.id}/page/{page.id}"


def _source_text(page_html):
    """The raw view's Markdown as a reader would copy it: the pre's text, tags dropped."""
    match = re.search(r'<pre class="markdown-source">(.*?)</pre>', page_html, re.S)
    assert match is not None
    return html.unescape(re.sub(r"<[^>]+>", "", match.group(1)))


def test_the_markdown_view_shows_the_render_page_text_as_source(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page <b>title</b>").page
    response = client.get(f"{_page_path(workspace, page)}?markdown=true")
    assert response.status_code == 200
    assert _source_text(response.text) == store.render_markdown(server.STORE.load_workspace(workspace.id), page.id)
    assert "# Page &lt;b&gt;title&lt;/b&gt;" in response.text
    assert '<span class="section-title">## Basics</span>' in response.text
    assert '<strong class="field-name">**label:**</strong>' in response.text


def test_the_markdown_view_leaves_out_web_only_text(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    text = client.get(f"{_page_path(workspace, page)}?markdown=true").text
    assert "Fixture presentation" not in text and WEB_ONLY_NOTE not in text


def test_the_markdown_view_ignores_archived_true(client):
    workspace = server.STORE.create_workspace("demo")
    parent = server.STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = server.STORE.create_page(workspace.id, "test-flow", "Child", parent_id=parent.id).page
    gone = server.STORE.create_page(workspace.id, "test-fields", "Gone").page
    server.STORE.archive_page(workspace.id, gone.id)
    text = client.get(f"{_page_path(workspace, parent)}?markdown=true&archived=true").text
    source = _source_text(text)
    assert source == store.render_markdown(server.STORE.load_workspace(workspace.id), parent.id)
    assert f"/{workspace.id}/page/{child.id})" in source and "?archived=true" not in source
    sidebar = _sidebar(text)                                       # the live nav: the parent is live
    assert f'href="/{workspace.id}/page/{child.id}"' in sidebar and f"/page/{gone.id}" not in sidebar


def test_a_markdown_value_other_than_true_shows_the_structured_page(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    text = client.get(f"{_page_path(workspace, page)}?markdown=yes").text
    assert 'class="markdown-source"' not in text and '<article class="pasta-page">' in text


def test_a_page_view_of_an_unknown_page_is_an_error_page(client):
    workspace = server.STORE.create_workspace("demo")
    for query in ("", "?markdown=true"):
        response = client.get(f"/{workspace.id}/page/test-fields:nope{query}")
        assert response.status_code == 500 and "not found in workspace" in response.text


def test_the_page_view_links_to_its_raw_markdown_before_the_activity(client):
    workspace = server.STORE.create_workspace("demo")
    path = _page_path(workspace, server.STORE.create_page(workspace.id, "test-fields", "P").page)
    text = client.get(path).text
    assert f'<a id="markdown-switch" href="{path}?markdown=true">Raw markdown</a>' in text
    line = _topline(text)
    switch = line.index('id="markdown-switch"')
    assert switch < line.index('class="ac-sep"', switch) < line.index('id="ac-open"')


def test_the_raw_markdown_link_never_carries_archived_true(client):
    workspace = server.STORE.create_workspace("demo")
    path = _page_path(workspace, server.STORE.create_page(workspace.id, "test-fields", "P").page)
    text = client.get(f"{path}?archived=true").text
    assert f'<a id="markdown-switch" href="{path}?markdown=true">Raw markdown</a>' in text


def test_the_markdown_view_links_back_to_the_rendered_page(client):
    workspace = server.STORE.create_workspace("demo")
    path = _page_path(workspace, server.STORE.create_page(workspace.id, "test-fields", "P").page)
    assert (f'<a id="markdown-switch" href="{path}">Rendered page</a>'
            in client.get(f"{path}?markdown=true").text)
    assert (f'<a id="markdown-switch" href="{path}">Rendered page</a>'
            in client.get(f"{path}?markdown=true&archived=true").text)


def _unfile(workspace_id, page_id):
    """Leave a page filed under nothing the tree reaches: its parent no longer lists it."""
    loaded = server.STORE.load_workspace(workspace_id)
    loaded.pages[loaded.pages[page_id].parent_id].child_ids.remove(page_id)
    server.STORE._write_file(server.STORE._path_for(workspace_id), loaded)


def test_a_disconnected_page_is_listed_with_restore_and_keep_and_restore_files_it_at_the_top(client):
    workspace = server.STORE.create_workspace("demo")
    parent = server.STORE.create_page(workspace.id, "test-fields", "Parent").page
    lost = server.STORE.create_page(workspace.id, "test-fields", "Lost", parent_id=parent.id).page
    _unfile(workspace.id, lost.id)
    archive = client.get(f"/{workspace.id}?archived=true").text
    assert "Disconnected pages" in archive
    assert f'action="/{workspace.id}/page/{lost.id}/unarchive"' in archive
    assert f'action="/{workspace.id}/page/{lost.id}/keep"' in archive
    assert f'value="{lost.id}"' in archive                          # a Set whole archive to delete candidate
    assert lost.id not in _rows_view(client.get(f"/{workspace.id}").text)   # not in the live listing
    response = client.post(f"/{workspace.id}/page/{lost.id}/unarchive", follow_redirects=False)
    assert response.status_code == 303
    assert server.STORE.load_workspace(workspace.id).root_page_ids == [parent.id, lost.id]
    assert "Disconnected pages" not in client.get(f"/{workspace.id}?archived=true").text


@pytest.mark.parametrize("state, in_archive", [
    pytest.param("live", False, id="live"),
    pytest.param("archived", True, id="archived"),
    pytest.param("beneath", True, id="beneath-an-archived-parent"),
    pytest.param("unfiled", True, id="filed-nowhere"),
])
def test_the_page_view_top_line_marks_where_the_page_is_and_links_the_workspace_views(client, state, in_archive):
    workspace = server.STORE.create_workspace("demo")
    parent = server.STORE.create_page(workspace.id, "test-fields", "Parent").page
    child = server.STORE.create_page(workspace.id, "test-flow", "Child", parent_id=parent.id).page
    if state == "archived":
        server.STORE.archive_page(workspace.id, child.id)
    elif state == "beneath":
        server.STORE.archive_page(workspace.id, parent.id)
    elif state == "unfiled":
        _unfile(workspace.id, child.id)
    marked = ' aria-current="true"'
    switch = (f'<a class="mode-live" href="/{workspace.id}"{"" if in_archive else marked}>Live</a> / '
              f'<a class="mode-archive" href="/{workspace.id}?archived=true"{marked if in_archive else ""}>Archive</a>')
    tag = f'<nav id="topline" class="topline{" in-archive" if in_archive else ""}" aria-label="Views">'
    for query in ("", "?archived=true", "?markdown=true"):       # the view's mode never moves the mark
        text = client.get(f"/{workspace.id}/page/{child.id}{query}").text
        assert tag in text and switch in _topline(text), query


def test_the_top_line_switches_between_live_and_archive_and_marks_the_place(client):
    workspace = server.STORE.create_workspace("demo")
    path = f"/{workspace.id}"
    live = client.get(path).text
    assert (f'<a class="mode-live" href="{path}" aria-current="page">Live</a> / '
            f'<a class="mode-archive" href="{path}?archived=true">Archive</a>') in _topline(live)
    assert '<nav id="topline" class="topline" aria-label="Views">' in live and '<div id="workspace-listing">' in live
    assert "<title>demo - Pasta</title>" in live
    archive = client.get(f"{path}?archived=true").text
    assert '<nav id="topline" class="topline in-archive" aria-label="Views">' in archive
    assert (f'<a class="mode-live" href="{path}">Live</a> / '
            f'<a class="mode-archive" href="{path}?archived=true" aria-current="page">Archive</a>') in _topline(archive)
    assert '<div id="workspace-listing" class="in-archive">' in archive
    assert "<title>demo - Pasta</title>" in archive and "<h1>demo</h1>" in archive
    assert archive.index('<section id="activity"') < archive.index('id="archive-banner"') < archive.index('id="workspace-rows"')


def test_the_listing_buttons_post_with_fetch_and_the_whole_archive_delete_confirms_first(client):
    workspace = server.STORE.create_workspace("demo")
    text = client.get(f"/{workspace.id}?archived=true").text
    script = text[text.index("function initListingActions()"):]
    assert 'closest(".row-action, #delete-all-form")' in script
    assert script.index("window.confirm(") < script.index("if (window.__ws_reloader_open)") < script.index("form.submit()")
    assert 'redirect: "manual"' in script
    assert '"X-Pasta-Fetch": "1"' in script
    assert "accepted = response.status === 204" in script
    assert "window.__listing_actions_loaded" in script and "scrollTo" not in script
    assert "function initListingActions()" in client.get(f"/{workspace.id}").text   # live mode too


def test_the_raw_markdown_styles_are_scoped_and_take_colours_from_both_themes(client):
    # Comments go first, or the one above a rule is read as part of its selector.
    css = re.sub(r"/\*.*?\*/", "", client.get("/static/styles.css").text, flags=re.S)
    rules = re.findall(r"([^{}]*markdown-source[^{}]*)\{([^}]*)\}", css)
    assert rules and all(selector.strip().startswith(".pasta-page") for selector, _ in rules)
    colours = [value for _, body in rules
               for value in re.findall(r"(?:^|[;\s])(?:color|background|border)\s*:\s*([^;]+);", body)]
    assert all("var(--" in value for value in colours)
    names = {name for value in colours for name in re.findall(r"var\((--[a-z-]+)\)", value)}
    for theme in ("light", "dark"):
        sheet = client.get(f"/static/water.css/{theme}.min.css").text
        assert all(f"{name}:" in sheet for name in names)


def test_the_type_error_styles_are_scoped_to_the_pasta_page():
    css = _styles()
    for selector in (".type-error {", ".type-error p {", ".type-error-message {", ".type-error-message + p {"):
        assert f".pasta-page {selector}" in css, selector
        assert f"\n{selector}" not in css, selector


def test_page_view_links_pinned_children_and_the_parent_from_the_top(client):
    workspace = server.STORE.create_workspace("demo")
    created = server.STORE.create_page(workspace.id, "test-lifecycle", "Brief")
    parent, child = created.page, created.children[0]
    part = workspace.id.removeprefix("ws:")
    link_mark = "&nbsp;\N{LINK SYMBOL}"

    def strip(page_id: str) -> str:
        text = client.get(f"/ws:{part}/page/{page_id}").text
        start = text.index('<nav class="page-contents"')
        return text[start:text.index("</nav>", start)]

    parent_strip, child_strip = strip(parent.id), strip(child.id)
    assert parent_strip.endswith('<a href="#section-children">Child pages</a>' +
                                 '<a href="#footer">Bottom</a>' +
                                 f'<a href="/{workspace.id}/page/{child.id}">Child fixture{link_mark}</a>')
    assert f"Parent{link_mark}" not in parent_strip
    assert child_strip.startswith('<nav class="page-contents" aria-label="Sections">' +
                                  f'<a href="/{workspace.id}/page/{parent.id}">Parent{link_mark}</a>')


_TOP_LINK = '<a id="to-top" href="#top">'


def test_every_view_carries_the_floating_top_link(client):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    for path in ("/", f"/{workspace.id}", f"/{workspace.id}/page/{page.id}"):
        response = client.get(path)
        assert response.status_code == 200
        assert _TOP_LINK in response.text


def test_the_refusal_page_carries_the_floating_top_link(client, invalid_declarations):
    response = client.get("/")
    assert response.status_code == 503
    assert _TOP_LINK in response.text


def test_top_link_style_takes_every_colour_from_both_water_css_sheets(client):
    # Literal colours read correctly in one theme only; both sheets must define each variable.
    rules = "".join(re.findall(r"#to-top(?::hover)?\s*\{([^}]*)\}", client.get("/static/styles.css").text))
    assert "position: fixed" in rules
    colours = re.findall(r"(?:^|[;\s])(?:color|background|border)\s*:\s*([^;]+);", rules)
    assert colours and all("var(--" in value for value in colours)
    names = {name for value in colours for name in re.findall(r"var\((--[a-z-]+)\)", value)}
    for theme in ("light", "dark"):
        sheet = client.get(f"/static/water.css/{theme}.min.css").text
        assert all(f"{name}:" in sheet for name in names)


# --- Declaration quarantine --------------------------------------------------
# The renderer iterates the spec, so an invalid declaration still renders a plausible page - one
# quietly missing the deleted field, on a tab the reloader has just called current. These pin the
# refusal that replaces it.

def test_a_page_is_refused_while_a_page_type_declaration_is_invalid(client, invalid_declarations):
    workspace = server.STORE.create_workspace("demo")
    response = client.get(f"/{workspace.id}")
    assert response.status_code == 503
    # The reason, not just a failure code. Asserted on the quoted names rather than the whole
    # message because the template escapes the quotes around them.
    assert "setPlatform" in response.text
    assert "report.platform" in response.text


def test_the_refusal_keeps_the_live_reload_socket_so_the_fix_lands_on_its_own(client, invalid_declarations):
    # The quarantine page is served through the ordinary error template, which carries the reloader
    # script. That is the whole recovery path: fix the file, the reload fires a refresh, and the
    # browser leaves the 503 by itself. A bare PlainTextResponse would strand it.
    response = client.get("/")
    assert response.status_code == 503
    assert "/ws/reloader" in response.text


def test_the_refusal_is_not_cached(client, invalid_declarations):
    # A cached 503 would outlive the fix and make the surface look permanently down.
    response = client.get("/")
    assert response.status_code == 503
    assert "no-store" in response.headers["cache-control"]


def test_pages_serve_normally_once_the_declarations_validate(client):
    # No lingering quarantine on the HTTP side either.
    server.STORE.create_workspace("demo")
    assert client.get("/").status_code == 200


def test_a_page_is_refused_after_a_failed_reload(client, failed_reload):
    response = client.get("/")
    assert response.status_code == 503
    assert "DECOMPOSITION" in response.text


def test_the_reload_refusal_keeps_the_live_reload_socket_and_is_not_cached(client, failed_reload):
    response = client.get("/")
    assert response.status_code == 503
    assert "/ws/reloader" in response.text
    assert "no-store" in response.headers["cache-control"]


def test_static_assets_are_served_after_a_failed_reload(client, failed_reload):
    assert client.get("/static/styles.css").status_code == 200


def test_footer_links_the_source_and_carries_the_agpl_note(client, monkeypatch):
    monkeypatch.setitem(server.templates.env.globals, "source_link",
                        SourceLink(href="https://example.com/o/r", text="example.com/o/r"))
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    part = workspace.id.removeprefix("ws:")
    for path in ("/", f"/ws:{part}", f"/ws:{part}/page/{page.id}"):
        response = client.get(path)
        assert 'href="https://example.com/o/r"' in response.text
        assert "AGPL" in response.text


def test_footer_without_a_source_link_shows_only_the_note(client, monkeypatch):
    monkeypatch.setitem(server.templates.env.globals, "source_link", None)
    response = client.get("/")
    assert "AGPL" in response.text
    assert "Source:" not in response.text


def test_server_publishes_the_checkouts_source_link():
    src_dir = Path(server.__file__).resolve().parent
    assert server.templates.env.globals["source_link"] == to_source_link(read_remote_url(src_dir))


# --- timeline view -----------------------------------------------------------------------------

def _timeline_data(html: str) -> dict:
    match = re.search(r'<script type="application/json" id="timeline-data"[^>]*>(.*?)</script>', html, re.S)
    assert match is not None
    return json.loads(match.group(1))


def test_timeline_replays_the_workspace_log_without_the_live_reload_socket(client):
    workspace = server.STORE.create_workspace("demo")
    page_id = "feature-brief:mrw7chrt-def44a"
    server.STORE.events_path(workspace.id).write_text(to_jsonl([
        {"at": "2026-07-22T14:53:00+00:00", "event": "created", "pageId": page_id,
         "type": "feature-brief", "title": "Anchored insert", "status": "draft"},
        {"at": "2026-07-22T16:20:00+00:00", "event": "status", "pageId": page_id,
         "type": "feature-brief", "title": "Anchored insert", "status": "shipped", "from": "draft"},
    ]), encoding="utf-8")
    part = workspace.id.removeprefix("ws:")
    response = client.get(f"/ws:{part}/timeline")
    assert response.status_code == 200
    [line] = _timeline_data(response.text)["lines"]
    assert (line["id"], line["end"], line["title"]) == (page_id, "delivered", "Anchored insert")
    assert "/ws/reloader" not in response.text
    assert "idiomorph" not in response.text
    assert '<p class="tl-empty" id="tl-empty" hidden>' in response.text
    assert '<div id="tl-live">' in response.text


def test_the_timeline_scrubber_reaches_the_last_station(client):
    workspace = server.STORE.create_workspace("demo")
    page_id = "feature-brief:mrw7chrt-def44a"
    server.STORE.events_path(workspace.id).write_text(to_jsonl([
        {"at": "2026-07-22T14:53:00+00:00", "event": "created", "pageId": page_id,
         "type": "feature-brief", "title": "Anchored insert", "status": "draft"},
        {"at": "2026-07-22T16:20:00+00:00", "event": "status", "pageId": page_id,
         "type": "feature-brief", "title": "Anchored insert", "status": "shipped", "from": "draft"},
    ]), encoding="utf-8")
    html = client.get(f"/{workspace.id}/timeline").text
    data = _timeline_data(html)
    assert data["duration"] == data["feed"][-1]["p"] == 0.242
    assert _scrubber_end(html, "tl-scrub") == 0.242


def test_timeline_page_carries_the_digest_of_its_log_for_the_live_socket(client):
    workspace = server.STORE.create_workspace("demo")
    _shipped_feature_log(workspace.id)
    html = client.get(f"/ws:{workspace.id.removeprefix('ws:')}/timeline").text
    digest = items_digest(server.STORE.read_events(workspace.id))
    assert re.search(rf'<script type="application/json" id="timeline-data"[^>]*data-digest="{digest}"', html)


def test_timeline_times_sit_on_the_page_background_and_the_legend_checks_delivered(client):
    workspace = server.STORE.create_workspace("demo")
    page_id = "bug-report:mrw7chrt-def44a"
    server.STORE.events_path(workspace.id).write_text(to_jsonl([
        {"at": "2026-07-22T14:53:00+00:00", "event": "created", "pageId": page_id,
         "type": "bug-report", "title": "A bug", "status": "draft"},
    ]), encoding="utf-8")
    html = client.get(f"/ws:{workspace.id.removeprefix('ws:')}/timeline").text
    assert ".timeline time { background: var(--background-body); }" in html
    assert re.search(r'<li><svg[^>]*><circle class="tl-delivered"[^>]*/><path class="tl-check"', html)


def test_the_timeline_legend_draws_dropped_as_the_open_circle(client):
    workspace = server.STORE.create_workspace("demo")
    page_id = "bug-report:mrw7chrt-def44a"
    server.STORE.events_path(workspace.id).write_text(to_jsonl([
        {"at": "2026-07-22T14:53:00+00:00", "event": "created", "pageId": page_id,
         "type": "bug-report", "title": "A bug", "status": "draft"},
    ]), encoding="utf-8")
    html = client.get(f"/ws:{workspace.id.removeprefix('ws:')}/timeline").text
    legend = html[html.index('<ul class="tl-legend">'):]
    legend = legend[:legend.index("</ul>")]
    assert re.search(r'<circle class="tl-stop" [^>]*/></svg>Dropped: abandoned or shelved</li>', legend)


def test_timeline_play_button_is_plain_text_and_feed_rows_are_bordered_only_between(client):
    workspace = server.STORE.create_workspace("demo")
    page_id = "bug-report:mrw7chrt-def44a"
    server.STORE.events_path(workspace.id).write_text(to_jsonl([
        {"at": "2026-07-22T14:53:00+00:00", "event": "created", "pageId": page_id,
         "type": "bug-report", "title": "A bug", "status": "draft"},
    ]), encoding="utf-8")
    html = client.get(f"/ws:{workspace.id.removeprefix('ws:')}/timeline").text
    assert '<button type="button" id="tl-play">Play</button>' in html
    assert ".tl-feed li + li { border-top: 1px solid var(--border); }" in html


def test_timeline_of_a_workspace_with_no_log_says_so_and_waits_for_its_first_event(client):
    workspace = server.STORE.create_workspace("demo")
    part = workspace.id.removeprefix("ws:")
    response = client.get(f"/ws:{part}/timeline")
    assert response.status_code == 200
    assert '<p class="tl-empty" id="tl-empty">No page events are recorded yet' in response.text
    assert '<div id="tl-live" hidden>' in response.text
    assert _timeline_data(response.text)["lines"] == []     # drawn by the script once events stream in
    assert f'data-digest="{items_digest([])}"' in response.text


def test_workspace_tree_links_to_its_timeline(client):
    workspace = server.STORE.create_workspace("demo")
    response = client.get(f"/{workspace.id}")
    assert f'href="/{workspace.id}/timeline"' in response.text
    assert "/ws/reloader" in response.text                     # the other views keep live reload


def test_timeline_of_an_unknown_workspace_is_an_error_page(client):
    response = client.get("/ws:nope-000000/timeline")
    assert response.status_code == 500


# --- guidance view -----------------------------------------------------------------------------

def test_workspace_tree_links_to_its_guidance_next_to_the_timeline(client):
    workspace = server.STORE.create_workspace("demo")
    response = client.get(f"/{workspace.id}")
    assert re.search(rf'href="/{workspace.id}/timeline">Timeline</a>\s*<span class="ac-sep">·</span>\s*'
                     rf'<a href="/{workspace.id}/guidance">Guidance</a>', response.text)


def test_guidance_lists_every_declared_field_with_its_description_and_text(client):
    workspace = server.STORE.create_workspace("demo")
    server.STORE.set_workspace_guidance(workspace.id, "buildTool", "use pytest")
    response = client.get(f"/{workspace.id}/guidance")
    assert response.status_code == 200
    for field in store.get_workspace_guidance(server.STORE.load_workspace(workspace.id))["fields"]:
        assert field["field"] in response.text
        assert field["description"] in response.text
    assert "use pytest" in response.text
    assert response.text.count("Not set") == 2                # draftHint and reviewHint are unset


def test_guidance_names_are_bold_descriptions_italic_and_values_spaced(client):
    workspace = server.STORE.create_workspace("demo")
    html = client.get(f"/{workspace.id}/guidance").text
    assert "<strong>buildTool</strong> - <em>the build tool this workspace uses</em>" in html
    assert "<code>" not in html
    assert ".guidance dd { margin-top: 0.5rem; margin-bottom: 1.75rem; }" in html


def test_guidance_shows_stored_text_of_an_undeclared_field(client):
    workspace = server.STORE.create_workspace("demo")
    stored = server.STORE.load_workspace(workspace.id)
    stored.guidance_config["retiredField"] = "old rule"
    server.STORE._touch_and_save(stored)
    response = client.get(f"/{workspace.id}/guidance")
    assert "retiredField" in response.text
    assert "old rule" in response.text


def test_guidance_text_is_escaped(client):
    workspace = server.STORE.create_workspace("demo")
    server.STORE.set_workspace_guidance(workspace.id, "buildTool", "<script>alert(1)</script>")
    response = client.get(f"/{workspace.id}/guidance")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
    assert "<script>alert(1)</script>" not in response.text


def test_guidance_keeps_the_live_reload_socket(client):
    workspace = server.STORE.create_workspace("demo")
    response = client.get(f"/{workspace.id}/guidance")
    assert "/ws/reloader" in response.text


def test_guidance_view_does_not_write(client):
    workspace = server.STORE.create_workspace("demo")
    server.STORE.set_workspace_guidance(workspace.id, "buildTool", "use pytest")
    before = workspace_to_dict(server.STORE.load_workspace(workspace.id))
    _ = client.get(f"/{workspace.id}/guidance")
    assert workspace_to_dict(server.STORE.load_workspace(workspace.id)) == before


def test_guidance_of_an_unknown_workspace_is_an_error_page(client):
    response = client.get("/ws:nope-000000/guidance")
    assert response.status_code == 500


@pytest.mark.parametrize("view", [
    pytest.param("", id="tree"),
    pytest.param("?archived=true", id="tree-archived"),
    pytest.param("/page/{page_id}", id="page"),
    pytest.param("/page/{page_id}?markdown=true", id="page-markdown"),
    pytest.param("/guidance", id="guidance"),
    pytest.param("/timeline", id="timeline"),
])
def test_a_view_reads_the_workspace_file_once(client, monkeypatch, view):
    workspace = server.STORE.create_workspace("demo")
    page = server.STORE.create_page(workspace.id, "test-fields", "Page title").page
    loads = []
    load = server.STORE.load_workspace

    def counted(workspace_id):
        loads.append(workspace_id)
        return load(workspace_id)

    monkeypatch.setattr(server.STORE, "load_workspace", counted)
    response = client.get(f"/{workspace.id}" + view.format(page_id=page.id))
    assert response.status_code == 200
    assert loads == [workspace.id]
