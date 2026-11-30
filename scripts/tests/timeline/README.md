# Timeline renderer checks

Checks for `src/templates/_timeline.js`, the script that draws and plays the workspace timeline
(`/ws:<id>/timeline`). They run the real renderer under Node against a stub DOM and a real replay,
so its drawing and playback can be verified without a browser.

They sit beside the Python tests rather than inside them: the timeline's layout - the playback
clock, lines, lanes and feed order - is tested in `tests/test_event_timeline.py`, and the served page in
`tests/test_web.py`. These cover what only the browser script does.

## What you need

- `uv`, as for the rest of the project.
- Node.js on `PATH` (checked with Node 24).
- A data dir holding a workspace whose event log (`ws_<id>.events.jsonl`) has timeline events.

## Running them

From the repository root:

```bash
uv run python scripts/tests/timeline/run_checks.py
```

This builds the timeline payload for pasta's workspace from `./.pasta-data` - exactly what the
timeline view would serve now - runs each check against it, prints `PASS` or `FAIL` per check
(with the check's output, and the assertion that broke on a failure), and exits 1 if any check
failed.

| Option | Default | Use |
|---|---|---|
| `--data-dir DIR` | `$PASTA_DATA_DIR`, else `.pasta-data` | Where the workspace and its event log live. Must exist. |
| `--workspace WS_ID` | `ws:mrteq0c5-238cf6` | Which workspace to replay. |
| `--payload FILE` | built from the data dir | Check against a saved payload instead. |
| `--script FILE` | `src/templates/_timeline.js` | Check another copy of the renderer, e.g. an older version. |

To see a check catch a regression, run it against an older renderer - any commit from before the
behaviour you want to see caught:

```bash
git show <older commit>:src/templates/_timeline.js > /tmp/old_timeline.js
uv run python scripts/tests/timeline/run_checks.py --script /tmp/old_timeline.js
# e.g. a renderer that kept playing while dragged fails check_drag.js and the runner exits 1
```

A single check can also be run directly, given a payload file:

```bash
node scripts/tests/timeline/check_drag.js payload.json src/templates/_timeline.js
```

## What each check covers

| Check | Covers |
|---|---|
| `check_replay.js` | The page opens at rest at the end of the history in the Replay state with nothing playing, Replay plays it from the start to its end, the final counters (in flight / delivered / dropped) match the payload's line ends, the feed shows the latest six stations, and the clock reads the payload's start and end when scrubbed there. |
| `check_marks.js` | Every line is drawn as a grey copy and a clipped coloured copy, both copies of each delivered end carry a checkmark, status changes are filled while (un)archivings and a dropped line's last station - its end mark - are the open circle, each line links to its page with no query, its hover title and its feed link's title name its page-hierarchy path while the feed link reads its title, every station has a label naming its status, which its feed row reads too, and during playback and scrubbing a line announces only its latest station, for 1.5 playback seconds, whatever its kind - a status change by its status, an archiving or unarchiving by its kind - while every station passed is highlighted. |
| `check_drag.js` | Dragging the chart moves time like a map (left is forward, 120 px per playback second), stops at both ends, counts as a drag only past 4 px, and swallows exactly the click that ends it; a plain press still clicks through; a drag on the chart or the minimap scrubber pauses the player, and Play resumes from there. |
| `check_live.js` | The events socket opens with the digest of the items the page was drawn from and reconnects with the digest of the last payload it drew; a heartbeat changes nothing; a live payload (the real one grown by a line) is drawn and, from rest at the end in the Replay state, played into from the old end - or, with reduced motion, jumped to at rest - while a viewer paused mid-history or holding a drag keeps their place, paused; a payload ending earlier than the playhead brings it back to the new end, at rest; a frame arriving 500 ms late advances the playhead at most 0.1 s; an empty page brings up the map on its first payload and plays it from the start. |

`stub_dom.js` holds the stub DOM, a fake `WebSocket` and the loader the checks share.

## What they do not cover

The stub DOM records what the renderer asks for; it does not lay out, paint or hit-test. Styling,
theme colours, overlapping labels and how a real browser routes pointer events are not checked here -
look at the page in a browser for those.

## Frame checks in a browser

`run_frames.py` checks what the stub DOM cannot: how smoothly a real browser plays the Timeline, and
whether the activity timeline slows the page it sits on. It renders the workspace page and the
Timeline the way the web UI serves them, from a copy of the data dir, serves them from a local
server with the live sockets stubbed out, and drives them in headless Edge or Chrome over the
DevTools protocol (`check_frames.mjs`). It needs Node.js and Edge or Chrome, and runs in about a
minute:

```bash
uv run python scripts/tests/timeline/run_frames.py
```

| Option | Default | Use |
|---|---|---|
| `--data-dir DIR` | `$PASTA_DATA_DIR`, else `.pasta-data` | Where the workspace and its logs live. It is copied, never written. |
| `--workspace WS_ID` | `ws:mrteq0c5-238cf6` | Which workspace to draw. It needs at least 40 logged calls. |
| `--browser EXE` | Edge or Chrome, on `PATH` or in its usual place | The browser to drive. |

Each page is opened once to warm the browser up before anything is measured. Then:

| Check | Passes when |
|---|---|
| timeline replay | Replaying the whole history from the start, at most 1 percent of steady frames (after the first 30) take over 33 ms - the smoothness the Timeline was built to. |
| hover with the activity open | Moving the pointer on and off the workspace page's links with the activity open and at rest, the 95th percentile of the hover events' Event Timing duration is within two frames (33 ms) of the same page with the activity removed, and at most 1 percent of steady frames are slow. |

A third line, `INFO`, measures the activity open while a call arrives every 1.5 s, the pushes being
the workspace's last 40 calls as each landed. It is reported, not held to a bar: every call redraws
the whole activity, which still costs one long task of around 100 ms.

The numbers depend on the machine and on whether the browser got the GPU. To see the checks catch a
regression, copy `run_frames.py` and `check_frames.mjs` into this folder of a checkout of an older
commit and run the same command there: at 6807ef5, before the drawing got a layer of its own, the
timeline replay and the hover check both fail, a hover taking seconds.
