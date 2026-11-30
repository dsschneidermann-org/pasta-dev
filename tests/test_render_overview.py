"""Unit tests for the front page (src.render_overview): the formatting and figures it derives, and the
few rendering rules that matter - escaping and one panel per workspace - rather than its markup."""

from datetime import datetime, timedelta, timezone

from src.render_overview import archive_percent, format_bytes, relative_time, render_overview_html, utc_stamp
from src.store import DiskUsage
from src.workspace_stats import WorkspaceFigures, WorkspaceStats

NOW = datetime(2026, 11, 30, 14, 22, tzinfo=timezone.utc)


def _stats(*, id="ws:x", name="Pasta"):
    figures = WorkspaceFigures(id=id, name=name, updated_at="2026-11-30T14:19:18+00:00", lifetime_pages=734,
                               deleted_bytes=0, archive_bytes=0, todo=0, in_progress=5, lifetime_ended=139)
    usage = DiskUsage(workspace_bytes=100_000, workspace_mtime_ns=1, events_bytes=400, activity_bytes=100)
    return WorkspaceStats(figures, usage, 3)


def test_format_bytes_uses_decimal_units_with_one_decimal_under_ten():
    assert [format_bytes(count) for count in (0, 999, 1000, 9_949, 9_950, 197_926, 999_600, 6_941_096)] == [
        "0 B", "999 B", "1.0 KB", "9.9 KB", "10 KB", "198 KB", "1.0 MB", "6.9 MB"]


def test_relative_time_reads_like_a_person_would_say_it():
    def ago(**delta):
        return (NOW - timedelta(**delta)).isoformat()
    assert relative_time(ago(seconds=20), NOW) == "just now"
    assert relative_time(ago(minutes=3), NOW) == "3 min ago"
    assert relative_time(ago(hours=5), NOW) == "5 h ago"
    assert relative_time(ago(days=1), NOW) == "1 day ago"
    assert relative_time(ago(days=12), NOW) == "12 days ago"
    assert relative_time(ago(days=64), NOW) == "2 months ago"
    assert relative_time(ago(days=30 * 13), NOW) == "13 months ago"
    assert relative_time("2026-11-30T14:12:00", NOW) == "10 min ago"        # naive is UTC
    assert relative_time("nope", NOW) == "unknown"


def test_utc_stamp_is_minutes_in_utc():
    assert utc_stamp("2026-11-30T14:19:18.491641+00:00") == "2026-11-30 14:19 UTC"
    assert utc_stamp("2026-11-30T15:19:18+01:00") == "2026-11-30 14:19 UTC"
    assert utc_stamp("") == ""


def test_the_archive_share_is_of_the_workspace_file_and_never_rounds_an_archive_away():
    assert archive_percent(0, 100_000) is None
    assert archive_percent(82_000, 100_000) == 82
    assert archive_percent(10, 1_000_000) == 1                              # some archive shows at least 1%
    assert archive_percent(5, 0) == 100


def test_a_workspace_name_is_escaped():
    out = render_overview_html([_stats(name='<b>&"')], NOW)
    assert "<b>" not in out and "&lt;b&gt;&amp;&quot;" in out


def test_every_workspace_gets_one_panel_and_none_without_workspaces():
    out = render_overview_html([_stats(id="ws:a"), _stats(id="ws:b")], NOW)
    assert out.count('href="/ws:a"') == 1 and out.count('href="/ws:b"') == 1
    assert 'href="/ws:' not in render_overview_html([], NOW)
