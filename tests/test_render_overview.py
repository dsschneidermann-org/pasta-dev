"""Unit tests for the front page's markup (src.render_overview): pure, figures in, an HTML string out."""

import html
import re
from datetime import datetime, timedelta, timezone

from src.render_overview import PROMPT, format_bytes, relative_time, render_overview_html, utc_stamp
from src.store import DiskUsage
from src.workspace_stats import WorkspaceFigures, WorkspaceStats

NOW = datetime(2026, 11, 30, 14, 22, tzinfo=timezone.utc)


def _stats(*, id="ws:x", name="Pasta", workspace_bytes=100_000, deleted_bytes=0, archive_bytes=0,
           events=3, updated_at="2026-11-30T14:19:18.491641+00:00", todo=0, in_progress=5,
           lifetime_ended=139, lifetime_pages=734):
    figures = WorkspaceFigures(id=id, name=name, updated_at=updated_at, lifetime_pages=lifetime_pages, deleted_bytes=deleted_bytes,
                               archive_bytes=archive_bytes, todo=todo, in_progress=in_progress,
                               lifetime_ended=lifetime_ended)
    usage = DiskUsage(workspace_bytes=workspace_bytes, workspace_mtime_ns=1, events_bytes=400, activity_bytes=100)
    return WorkspaceStats(figures, usage, events)


def _panel(out):
    return out[out.index('<a class="st-panel"'):out.index("</a>")]


# --- formatting -------------------------------------------------------------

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


# --- one panel --------------------------------------------------------------

def test_a_panel_is_one_link_to_its_workspace_with_the_name_escaped():
    out = render_overview_html([_stats(id="ws:x", name='<b>&"')], NOW)
    panel = _panel(out)
    assert panel.startswith('<a class="st-panel" href="/ws:x">')
    assert '<span class="st-name" title="&lt;b&gt;&amp;&quot;">&lt;b&gt;&amp;&quot;</span>' in panel
    assert '<span class="st-open" aria-hidden="true">Open &rarr;</span>' in panel
    assert '<span class="st-id">ws:x</span>' in panel
    assert "<b>" not in out


def test_the_headline_is_an_approximate_lifetime_word_count():
    panel = _panel(render_overview_html([_stats(workspace_bytes=6_469_721, deleted_bytes=3_248_279)], NOW))
    assert '<span class="st-big">~970,000</span><span class="st-sub">words over its lifetime</span>' in panel


def test_too_little_written_reads_just_getting_started():
    panel = _panel(render_overview_html([_stats(workspace_bytes=9_999)], NOW))
    assert '<span class="st-big st-soft">Just getting started</span>' in panel
    assert "too little written yet to estimate" in panel and "~" not in panel


def test_the_tiles_show_total_size_lifetime_pages_and_the_archive():
    panel = _panel(render_overview_html([_stats(workspace_bytes=100_000, archive_bytes=82_000)], NOW))
    assert ('<span class="st-tile"><span class="st-v">100 KB</span><span class="st-k">Total size</span>'
            '<span class="st-s">incl. timeline and activity</span></span>') in panel
    assert ('<span class="st-v">734</span><span class="st-k">Lifetime Pages</span>'
            '<span class="st-s">3 timeline events</span>') in panel
    assert " now<" not in panel
    assert ('<span class="st-tile st-archive"><span class="st-v">82 KB</span><span class="st-k">Archive</span>'
            '<span class="st-s">82% of the workspace</span><span class="st-bar"><i style="width:82%"></i></span>') in panel


def test_an_empty_archive_has_no_bar():
    panel = _panel(render_overview_html([_stats(archive_bytes=0)], NOW))
    assert '<span class="st-s">nothing archived</span>' in panel and "st-bar" not in panel


def test_a_tiny_archive_still_shows_one_percent():
    panel = _panel(render_overview_html([_stats(workspace_bytes=1_000_000, archive_bytes=10)], NOW))
    assert "1% of the workspace" in panel and "width:1%" in panel


def test_the_fourth_tile_turns_between_last_activity_and_in_progress():
    panel = _panel(render_overview_html([_stats(todo=2, in_progress=5, lifetime_ended=1139, events=1531)], NOW))
    rotating = panel[panel.index('<span class="st-rot" aria-hidden="true">'):]
    faces = re.findall(r'<span class="st-face st-face-(\d)"', rotating)
    assert faces == ["0", "1"]
    assert ('<span class="st-face st-face-0" title="2026-11-30T14:19:18.491641+00:00"><span class="st-v">3 min ago'
            '</span><span class="st-k">Last activity</span><span class="st-s">2026-11-30 14:19 UTC</span></span>') in rotating
    assert ('<span class="st-v">5</span><span class="st-k">In progress</span>'
            '<span class="st-s">2 to do · 1,139 ended</span>') in rotating
    assert "Timeline events" not in rotating
    assert '<span class="st-dots" aria-hidden="true"><i></i><i></i></span>' in rotating


def test_the_lifetime_pages_tile_counts_one_timeline_event_and_none():
    assert "<span class=\"st-s\">1 timeline event</span>" in _panel(render_overview_html([_stats(events=1)], NOW))
    assert "<span class=\"st-s\">0 timeline events</span>" in _panel(render_overview_html([_stats(events=0)], NOW))


def test_a_screen_reader_gets_the_rotating_figures_once():
    panel = _panel(render_overview_html([_stats(todo=0, in_progress=5, lifetime_ended=139, events=1531)], NOW))
    assert '<span class="st-sr-only">Last activity 3 min ago. In progress 5, to do 0, ended 139.</span>' in panel


def test_no_number_states_the_bytes_per_word_ratio():
    out = render_overview_html([_stats(workspace_bytes=6_469_721)], NOW)
    assert "per word" not in out and "bytes/word" not in out


# --- the page ---------------------------------------------------------------

def test_the_totals_sum_every_workspace():
    out = render_overview_html([_stats(id="ws:a", workspace_bytes=6_000_000, deleted_bytes=3_000_000,
                                       archive_bytes=5_000_000, in_progress=5, events=1000),
                                _stats(id="ws:b", workspace_bytes=200_000, archive_bytes=0, in_progress=1,
                                       events=0, lifetime_pages=17,
                                       updated_at="2026-09-27T12:05:20+00:00")], NOW)
    totals = out[out.index('<div class="st-totals">'):out.index('<div class="st-grid">')]
    assert '<span class="st-n">2</span><span class="st-l">Workspaces</span>' in totals
    assert '<span class="st-n">6.2 MB</span><span class="st-l">On disk</span>' in totals
    assert '<span class="st-n">751</span><span class="st-l">Pages (lifetime)</span>' in totals
    assert '<span class="st-n">~920,000</span><span class="st-l">Words (est.)</span>' in totals
    assert '<span class="st-n">5.0 MB</span><span class="st-l">Archived</span>' in totals
    rotating = totals[totals.index('<span class="st-rot"'):]
    assert '<span class="st-n">3 min ago</span><span class="st-l">Last activity (any)</span>' in rotating
    assert '<span class="st-n">6</span><span class="st-l">In progress</span>' in rotating
    assert re.findall(r'st-face st-face-(\d)', rotating) == ["0", "1"]
    assert ('<div class="st-total"><span class="st-n">1,000</span><span class="st-l">Timeline events</span></div>'
            in totals[:totals.index('<span class="st-rot"')])


def test_one_small_workspace_leaves_out_words_and_archive_from_the_totals():
    out = render_overview_html([_stats(workspace_bytes=3_400, archive_bytes=0)], NOW)
    totals = out[out.index('<div class="st-totals">'):out.index('<div class="st-grid">')]
    assert '<span class="st-l">Workspace</span>' in totals
    assert "Words (est.)" not in totals and "Archived" not in totals


def test_the_prompt_is_the_template_the_page_fills_with_the_project_name():
    assert PROMPT == "\n".join([
        'Set up a new pasta workspace for my project, "<project name>".',
        "1. Call instructions, then createWorkspace with that name, then tree on it.",
        '2. If it is empty, create the four toc pages and a document page titled "Project Overview" under '
        "Documentation and fill it from the repository's README.",
        "3. Report to the user and ask if the workspace id and name should be stored in memory.",
    ])


def test_the_create_your_own_section_asks_for_the_name_then_shows_the_prompt_then_copy():
    out = render_overview_html([_stats()], NOW)
    section = out[out.index('<section class="st-howto"'):]
    assert out.index('<div class="st-grid">') < out.index('<section class="st-howto"')
    assert '<h2 id="st-howto-title">Create your own workspace with an agent</h2>' in section
    assert ('<p><label for="st-project">Your agent creates the workspace over MCP: paste this into it, with your '
            'project&#x27;s name:</label> <input type="text" id="st-project" class="st-project" '
            'placeholder="project name" autocomplete="off" data-morph-keep="value"></p>') in section
    textarea = (f'<textarea class="st-prompt" id="st-prompt" rows="6" readonly data-morph-keep="value">'
                f'{html.escape(PROMPT)}</textarea>')
    button = '<button type="button" class="st-copy" data-copy="st-prompt">Copy prompt</button>'
    assert section.index("st-project") < section.index(textarea) < section.index(button)
    assert "&lt;project name&gt;" in section and "This page only reads" not in section


def test_with_no_workspaces_only_the_create_your_own_section_shows():
    out = render_overview_html([], NOW)
    assert "st-totals" not in out and "st-grid" not in out and "st-panel" not in out
    assert out.startswith('<section class="st-howto"')
