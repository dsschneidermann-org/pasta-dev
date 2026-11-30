"""Unit tests for the front page's figures (src.workspace_stats): pure, a Workspace in, numbers out.

A toc holding archived pages needs the archive listing to resolve the toc's type, so the workspaces
here are built from production simple-change pages (draft To do, open In progress, closed Ended) and
run in production_mode.
"""

from src.model import Deleted, Page, Workspace
from src.serialize import page_file_bytes, workspace_from_dict, workspace_to_dict
from src.store import DiskUsage
from src.workspace_stats import WorkspaceStats, estimated_words, workspace_figures


def _change(page_id, status, *, archived=False):
    return Page(id=page_id, type="simple-change", title=page_id, status=status, archived=archived)


def _workspace(deleted, *, done_status="closed"):
    """Features toc with a draft, an open, a live closed (or `done_status`) and an archived closed item."""
    children = [_change("simple-change:todo", "draft"), _change("simple-change:busy", "open"),
                _change("simple-change:done", done_status), _change("simple-change:old", "closed", archived=True)]
    toc = Page(id="toc:f", type="toc", title="Features", status="active",
               child_ids=[child.id for child in children])
    pages = {toc.id: toc}
    for child in children:
        child.parent_id = toc.id
        pages[child.id] = child
    return Workspace(id="ws:s", name="Stats", root_page_ids=[toc.id], pages=pages,
                     updated_at="2026-11-30T14:19:18+00:00", deleted=deleted)


def test_figures_add_what_was_deleted_to_what_the_file_holds(production_mode):
    workspace = _workspace(Deleted(5, 4000, 2))
    figures = workspace_figures(workspace, "\n")
    assert (figures.id, figures.name, figures.updated_at) == ("ws:s", "Stats", "2026-11-30T14:19:18+00:00")
    assert figures.pages_now == 5 and figures.lifetime_pages == 10
    assert figures.todo == 1 and figures.in_progress == 1
    assert figures.lifetime_ended == 4                       # 1 live + 1 archived + 2 deleted
    assert figures.deleted_bytes == 4000
    assert figures.archive_bytes == page_file_bytes(workspace.pages["simple-change:old"], "\n")


def test_figures_of_a_file_without_tallies_count_only_the_file(production_mode):
    data = workspace_to_dict(_workspace(Deleted(5, 4000, 2)))
    del data["deleted"]
    figures = workspace_figures(workspace_from_dict(data), "\n")
    assert figures.lifetime_pages == 5 and figures.lifetime_ended == 2 and figures.deleted_bytes == 0


def test_a_page_that_leaves_ended_stops_counting(production_mode):
    ended = workspace_figures(_workspace(Deleted(0, 0, 0)), "\n")
    reopened = workspace_figures(_workspace(Deleted(0, 0, 0), done_status="open"), "\n")
    assert reopened.lifetime_ended == ended.lifetime_ended - 1
    assert reopened.in_progress == ended.in_progress + 1


def test_a_workspace_with_nothing_archived_has_no_archive_bytes():
    figures = workspace_figures(Workspace(id="ws:e", name="Empty", deleted=Deleted()), "\n")
    assert figures.archive_bytes == 0 and figures.pages_now == 0 and figures.lifetime_ended == 0


def test_the_stats_total_the_files_and_add_the_deleted_bytes_to_the_lifetime(production_mode):
    stats = WorkspaceStats(workspace_figures(_workspace(Deleted(5, 4000, 2)), "\n"),
                           DiskUsage(workspace_bytes=100_000, workspace_mtime_ns=1, events_bytes=300,
                                     activity_bytes=20),
                           events=3)
    assert stats.total_bytes == 100_320
    assert stats.lifetime_bytes == 104_000


def test_estimated_words_round_to_two_significant_figures():
    assert estimated_words(9_718_000) == 970_000
    assert estimated_words(250_840) == 25_000
    assert estimated_words(9_999_990) == 1_000_000
    assert estimated_words(10_000) == 1_000


def test_too_little_written_has_no_estimate():
    assert estimated_words(9_999) is None
    assert estimated_words(0) is None
