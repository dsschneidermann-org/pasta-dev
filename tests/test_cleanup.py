"""Unit tests for the recurring cleanup sweep (src.cleanup).

Classification is pure, so these build workspaces straight from src.model rather
than going through the store or the page-type registry. The store-backed transaction
is covered in test_store.py.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import pytest

from src import cleanup
from src.activity_log import to_jsonl
from src.model import Page, Workspace
from src.store import Store


@pytest.fixture(autouse=True)
def _reset_scheduler_state():
    """cleanup._task is module-global; without a reset the scheduler assertions pass
    or fail depending on which tests ran first."""
    cleanup._task = None
    yield
    cleanup._task = None


def _ws(*pages: Page, roots: list[str]) -> Workspace:
    return Workspace(id="ws:t", name="t", root_page_ids=roots, pages={p.id: p for p in pages})


def _p(page_id, children=(), archived=False, expires_at=None, delete_scheduled=False) -> Page:
    return Page(id=page_id, type="test-fields", title=page_id, status="active",
                child_ids=list(children), archived=archived, expires_at=expires_at,
                delete_scheduled=delete_scheduled)


def test_expiry_is_noon_utc_five_days_out():
    now = datetime(2026, 8, 13, 9, 30, tzinfo=timezone.utc)
    assert cleanup.expiry_for(now) == "2026-08-18T12:00:00+00:00"


def test_expiry_is_uniform_across_the_same_day():
    early = cleanup.expiry_for(datetime(2026, 8, 13, 0, 5, tzinfo=timezone.utc))
    late = cleanup.expiry_for(datetime(2026, 8, 13, 23, 5, tzinfo=timezone.utc))
    assert early == late == "2026-08-18T12:00:00+00:00"


def test_seconds_until_next_run_targets_five_past():
    assert cleanup.seconds_until_next_run(
        datetime(2026, 8, 13, 9, 0, 0, tzinfo=timezone.utc)) == 300.0


def test_seconds_until_next_run_never_returns_zero():
    # Exactly on the boundary must schedule the next hour, not spin.
    assert cleanup.seconds_until_next_run(
        datetime(2026, 8, 13, 9, 5, 0, tzinfo=timezone.utc)) == 3600.0


def test_the_tick_counts_as_just_passed_for_one_sleep():
    def elapsed_since_tick(moment):
        return cleanup.SWEEP_PERIOD_SECONDS - cleanup.seconds_until_next_run(moment)

    assert elapsed_since_tick(datetime(2026, 8, 13, 9, 5, 0, tzinfo=timezone.utc)) == 0
    assert elapsed_since_tick(datetime(2026, 8, 13, 9, 5, 29, tzinfo=timezone.utc)) == 29
    # 30s on, the window has closed and the next wake sweeps nothing.
    assert elapsed_since_tick(datetime(2026, 8, 13, 9, 5, 30, tzinfo=timezone.utc)) == 30


NOW = datetime(2026, 8, 13, 9, 5, tzinfo=timezone.utc)
SOON = "2026-08-18T12:00:00+00:00"      # what expiry_for(NOW) returns
PAST = "2026-08-01T12:00:00+00:00"      # already elapsed


def test_classify_stamps_only_roots_set_to_delete():
    ws = _ws(_p("root", ["live", "arch"]), _p("live"),
             _p("arch", archived=True, delete_scheduled=True),
             _p("lost"), _p("lost-set", delete_scheduled=True), roots=["root"])
    assert cleanup.classify(ws, NOW).stamp == {"arch": SOON, "lost-set": SOON}   # an unscheduled orphan is left alone


def test_classify_never_restamps_an_existing_expiry():
    ws = _ws(_p("root", ["arch"]),
             _p("arch", archived=True, delete_scheduled=True, expires_at=PAST), roots=["root"])
    assert cleanup.classify(ws, NOW).stamp == {}


def test_classify_clears_a_stamp_when_the_page_is_findable_again():
    ws = _ws(_p("root", ["back"]), _p("back", expires_at=SOON), roots=["root"])
    assert cleanup.classify(ws, NOW).clear == ["back"]


def test_classify_clears_and_never_prunes_a_delete_flag_beneath_a_root():
    ws = _ws(_p("root", ["arch"]), _p("arch", ["kid"], archived=True),
             _p("kid", archived=True, delete_scheduled=True, expires_at=PAST), roots=["root"])
    sweep = cleanup.classify(ws, NOW)
    assert sweep.stamp == {} and sweep.clear == ["kid"] and sweep.prune == {}


def test_classify_prunes_a_root_with_every_page_beneath_it_in_one_entry():
    ws = _ws(_p("root", ["arch"]),
             _p("arch", ["kid"], archived=True, delete_scheduled=True, expires_at=PAST),
             _p("kid", ["nested"]), _p("nested", archived=True, delete_scheduled=True, expires_at=PAST),
             roots=["root"])
    assert cleanup.classify(ws, NOW).prune == {"arch": ["arch", "kid", "nested"]}


def test_classify_never_prunes_a_live_page_a_condemned_root_also_lists():
    ws = _ws(_p("root", ["shared", "arch"]), _p("shared"),
             _p("arch", ["shared"], archived=True, delete_scheduled=True, expires_at=PAST), roots=["root"])
    assert cleanup.classify(ws, NOW).prune == {"arch": ["arch"]}


def test_classify_prunes_an_orphan_only_once_it_is_set_to_delete_and_expired():
    unset = _ws(_p("root"), _p("lost", expires_at=PAST), roots=["root"])
    sweep = cleanup.classify(unset, NOW)
    assert sweep.prune == {} and sweep.clear == ["lost"]          # a stamp from the old rule is dropped
    early = _ws(_p("root"), _p("lost", delete_scheduled=True, expires_at=SOON), roots=["root"])
    assert cleanup.classify(early, NOW).prune == {}
    due = _ws(_p("root"), _p("lost", ["lost-kid"], delete_scheduled=True, expires_at=PAST), _p("lost-kid"),
              roots=["root"])
    assert cleanup.classify(due, NOW).prune == {"lost": ["lost", "lost-kid"]}


def test_classify_does_not_stamp_an_archived_page_nobody_scheduled():
    ws = _ws(_p("root", ["arch"]), _p("arch", archived=True), roots=["root"])
    assert cleanup.classify(ws, NOW).stamp == {}


def test_classify_clears_the_stamp_of_an_archived_page_nobody_scheduled():
    # A stamp written under the old rule is dropped by the next sweep, not acted on.
    ws = _ws(_p("root", ["arch"]), _p("arch", archived=True, expires_at=PAST), roots=["root"])
    sweep = cleanup.classify(ws, NOW)
    assert sweep.clear == ["arch"]
    assert sweep.prune == {}


def test_classify_does_not_stamp_a_hidden_descendant_of_a_scheduled_page():
    # The decision is recorded on one page; the subtree goes with it when that page prunes.
    ws = _ws(_p("root", ["arch"]),
             _p("arch", ["kid"], archived=True, delete_scheduled=True), _p("kid"), roots=["root"])
    assert cleanup.classify(ws, NOW).stamp == {"arch": SOON}


def test_classify_ignores_a_scheduled_page_that_is_still_findable():
    # Only reachable by hand-editing the file; a page a user can see must never be deleted.
    ws = _ws(_p("root", ["odd"]), _p("odd", delete_scheduled=True, expires_at=PAST), roots=["root"])
    sweep = cleanup.classify(ws, NOW)
    assert sweep.stamp == {}
    assert sweep.clear == ["odd"]
    assert sweep.prune == {}


def test_classify_lists_the_deadline_of_every_root_still_set_to_delete():
    later = "2026-08-20T12:00:00+00:00"
    ws = _ws(_p("root", ["due", "later", "fresh", "kept"]),
             _p("due", archived=True, delete_scheduled=True, expires_at=PAST),
             _p("later", archived=True, delete_scheduled=True, expires_at=later),
             _p("fresh", archived=True, delete_scheduled=True),
             _p("kept", archived=True), roots=["root"])
    sweep = cleanup.classify(ws, NOW)
    assert sweep.waiting == (SOON, later)   # the due root is pruned; the fresh one waits on the fallback start


def _report(**fields) -> cleanup.SweepReport:
    base = dict(workspace_id="ws:t", stamped=0, cleared=0, pruned=[], backup=None, error=None)
    return cleanup.SweepReport(**(base | fields))


def test_describe_says_nothing_for_a_pass_that_deleted_nothing_dropped_nothing_and_did_not_fail():
    assert cleanup.describe(_report()) is None
    assert cleanup.describe(_report(stamped=2, waiting=(SOON, SOON))) is None   # a fallback start is no news


def test_describe_a_deletion_with_the_pages_beneath_and_the_backup():
    assert cleanup.describe(_report(pruned=["a", "a1", "b", "b1"], pruned_roots=2, backup="b.json")) == (
        "[cleanup] ws:t: deleted 2 with the 2 pages beneath them, backup b.json")
    assert cleanup.describe(_report(pruned=["a", "a1"], pruned_roots=1, backup="b.json")) == (
        "[cleanup] ws:t: deleted 1 with the 1 page beneath it, backup b.json")
    assert cleanup.describe(_report(pruned=["a"], pruned_roots=1, backup="b.json")) == (
        "[cleanup] ws:t: deleted 1, backup b.json")


def test_describe_dropped_countdowns_and_what_goes_next():
    later = "2026-08-20T12:00:00+00:00"
    assert cleanup.describe(_report(cleared=1, waiting=(SOON,))) == (
        "[cleanup] ws:t: 1 no longer set to delete; next 1 goes after 2026-08-18 12:00 UTC")
    assert cleanup.describe(_report(cleared=3, waiting=(SOON, SOON, later))) == (
        "[cleanup] ws:t: 3 no longer set to delete; next 2 go after 2026-08-18 12:00 UTC, "
        "then 1 set to delete later")


def test_describe_joins_every_clause_in_order():
    assert cleanup.describe(_report(pruned=["a", "a1"], pruned_roots=1, backup="b.json", cleared=1,
                                    waiting=(SOON,))) == (
        "[cleanup] ws:t: deleted 1 with the 1 page beneath it, backup b.json; 1 no longer set to delete; "
        "next 1 goes after 2026-08-18 12:00 UTC")


def test_describe_a_failed_pass_says_only_that_nothing_changed_and_why():
    assert cleanup.describe(_report(error="could not write the backup: disk full", cleared=1)) == (
        "[cleanup] ws:t: nothing changed, could not write the backup: disk full")


def test_delete_subtree_removes_the_pages_and_unlinks_them_everywhere():
    ws = _ws(_p("root", ["arch", "keep"]), _p("arch", ["kid"], archived=True), _p("kid"), _p("keep"),
             _p("top"), roots=["root", "top"])
    ws.pages["keep"].links = [{"to": "kid", "role": "r"}, {"to": "top", "role": "r"}]
    cleanup.delete_subtree(ws, ["arch", "kid"])
    assert set(ws.pages) == {"root", "keep", "top"}
    assert ws.pages["root"].child_ids == ["keep"]
    assert ws.pages["keep"].links == [{"to": "top", "role": "r"}]
    cleanup.delete_subtree(ws, ["top"])
    assert ws.root_page_ids == ["root"]


def test_run_once_sweeps_every_workspace(tmp_path):
    store = Store(tmp_path)
    for name in ("one", "two"):
        workspace = store.create_workspace(name)
        page = store.create_page(workspace.id, "test-fields", "Bye").page
        store.schedule_page_deletion(workspace.id, page.id, now=NOW)

    reports = cleanup.run_once(store, now=NOW)

    assert len(reports) == 2
    assert all(report.stamped == 0 and report.pruned == [] for report in reports)


def test_run_once_drops_day_old_activity_from_every_workspace(tmp_path):
    store = Store(tmp_path)
    workspace = store.create_workspace("one")

    def entry(hours_ago):
        return {"at": (NOW - timedelta(hours=hours_ago)).isoformat(), "kind": "call", "pageId": None,
                "tool": "tree", "write": False, "bytes": 1}
    old, fresh = entry(30), entry(1)
    store.activity_path(workspace.id).write_text(to_jsonl([old, fresh]), encoding="utf-8")

    cleanup.run_once(store, now=NOW)

    assert store.read_activity(workspace.id) == [fresh]


def test_run_once_survives_one_bad_workspace(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.create_workspace("good")
    bad = store.create_workspace("bad")
    real = Store.cleanup_workspace

    def selective(self, workspace_id, *args, **kwargs):
        if workspace_id == bad.id:
            raise RuntimeError("corrupt")
        return real(self, workspace_id, *args, **kwargs)
    monkeypatch.setattr(Store, "cleanup_workspace", selective)

    reports = cleanup.run_once(store, now=NOW)

    assert len(reports) == 2                                    # both reported
    failed = [report for report in reports if report.error is not None]
    assert len(failed) == 1 and "corrupt" in failed[0].error    # the good one still ran


def _cleanup_lines(caplog):
    return [(record.levelname, record.getMessage()) for record in caplog.records
            if record.name == "uvicorn.error" and record.getMessage().startswith("[cleanup]")]


def _set_to_delete(store, name):
    workspace = store.create_workspace(name)
    page = store.create_page(workspace.id, "test-fields", "Bye").page
    store.schedule_page_deletion(workspace.id, page.id, now=NOW)
    return workspace


def test_run_once_logs_one_line_for_a_pass_that_deleted(tmp_path, caplog):
    store = Store(tmp_path)
    workspace = _set_to_delete(store, "one")
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        [report] = cleanup.run_once(store, now=NOW + timedelta(days=6))
    assert _cleanup_lines(caplog) == [("INFO", f"[cleanup] {workspace.id}: deleted 1, backup {report.backup}")]


def test_run_once_logs_nothing_for_a_pass_with_nothing_due(tmp_path, caplog):
    store = Store(tmp_path)
    _set_to_delete(store, "one")
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        cleanup.run_once(store, now=NOW)
    assert _cleanup_lines(caplog) == []


def test_run_once_logs_a_failed_backup_as_one_warning(tmp_path, caplog, monkeypatch):
    store = Store(tmp_path)
    workspace = _set_to_delete(store, "one")

    def boom(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(Store, "write_backup", boom)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        cleanup.run_once(store, now=NOW + timedelta(days=6))
    assert _cleanup_lines(caplog) == [
        ("WARNING", f"[cleanup] {workspace.id}: nothing changed, could not write the backup: disk full")]


def test_run_once_logs_a_failed_workspace_once_with_no_summary_line(tmp_path, caplog, monkeypatch):
    store = Store(tmp_path)
    bad = store.create_workspace("bad")

    def corrupt(self, workspace_id, *args, **kwargs):
        raise RuntimeError("corrupt")
    monkeypatch.setattr(Store, "cleanup_workspace", corrupt)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        cleanup.run_once(store, now=NOW)
    assert _cleanup_lines(caplog) == [("ERROR", f"[cleanup] {bad.id} failed")]


def test_run_once_sweeps_past_a_stray_json_file_without_an_id(tmp_path, caplog):
    # A stray JSON in the data dir used to fail the whole pass on the listing's data["id"].
    store = Store(tmp_path)
    workspace = _set_to_delete(store, "one")
    _ = (tmp_path / "ws_stray.json").write_text('{"name": "stray"}', encoding="utf-8")
    _ = (tmp_path / "settings.json").write_text('{"theme": "dark"}', encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        [report] = cleanup.run_once(store, now=NOW + timedelta(days=6))
    assert report.workspace_id == workspace.id and report.error is None
    warned = [record.getMessage().split(" in the data dir ")[0] for record in caplog.records
              if record.getMessage().startswith("[store]")]
    assert warned == ["[store] settings.json", "[store] ws_stray.json"]


def test_start_scheduler_is_idempotent(tmp_path):
    store = Store(tmp_path)

    async def scenario():
        cleanup.start_scheduler(store)
        first = cleanup._task
        assert first is not None
        cleanup.start_scheduler(store)          # second call must not replace the task
        assert cleanup._task is first
        await cleanup.stop_scheduler()
        assert cleanup._task is None

    asyncio.run(scenario())


def test_stop_scheduler_is_safe_when_nothing_is_running():
    asyncio.run(cleanup.stop_scheduler())       # must not raise


def test_scheduler_disabled_by_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PASTA_CLEANUP", "0")
    store = Store(tmp_path)

    async def scenario():
        cleanup.start_scheduler(store)
        assert cleanup._task is None

    asyncio.run(scenario())
