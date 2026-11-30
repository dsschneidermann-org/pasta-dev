"""Run the frame checks of the Timeline and the activity timeline in a headless browser. See README.md here.

    uv run python scripts/tests/timeline/run_frames.py [--data-dir DIR] [--workspace WS_ID] [--browser EXE]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
_REPO_ROOT = HERE.parents[2]
sys.path.insert(0, str(_REPO_ROOT))   # make `src` importable when run as a bare script

from fastapi.testclient import TestClient

from src import server
from src.activity_log import entry_seconds
from src.activity_timeline import build_activity_timeline
from src.store import Store

DEFAULT_WORKSPACE = "ws:mrteq0c5-238cf6"
LIVE_CALLS = 40
BROWSERS = (
    "msedge", "chrome", "google-chrome", "chromium",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)

# Stands in for the pages' live sockets, so the check decides what reaches them and when.
FAKE_SOCKETS = """<script>
(function () {
  const sockets = [];
  window.WebSocket = class { constructor(url) { this.url = url; sockets.push(this); } send() {} close() {} };
  window.__pushLive = (path, message) => {
    for (const socket of sockets) if (socket.url.includes(path) && socket.onmessage) socket.onmessage({ data: JSON.stringify(message) });
  };
})();
</script>"""


def find_browser(given: str | None) -> str | None:
    for candidate in ([given] if given else BROWSERS):
        found = shutil.which(candidate) or (candidate if Path(candidate).is_file() else None)
        if found:
            return found
    return None


def render_pages(data_dir: Path, workspace_id: str, out: Path) -> None:
    """The workspace page and the Timeline as the web UI serves them now, and the activity payload as
    each of the workspace's last calls arrived, read from a copy of the data dir."""
    token = workspace_id.removeprefix("ws:")
    copy = out / "data"
    copy.mkdir()
    sources = list(data_dir.glob(f"ws_{token}.*"))
    if not sources:
        raise SystemExit(f"Workspace {workspace_id} is not in {data_dir}.")
    for source in sources:
        _ = shutil.copy2(source, copy / source.name)
    server.STORE = Store(copy)
    client = TestClient(server.app)
    for path, name in ((f"/{workspace_id}", "index.html"), (f"/{workspace_id}/timeline", "timeline.html")):
        response = client.get(path)
        if response.status_code != 200:
            raise SystemExit(f"GET {path} answered {response.status_code}.")
        _ = (out / name).write_text(response.text.replace("<head>", "<head>" + FAKE_SOCKETS, 1), encoding="utf-8")
    _ = shutil.copytree(_REPO_ROOT / "src" / "static", out / "static")

    workspace = server.STORE.load_workspace(workspace_id)
    entries, events = server.STORE.read_activity(workspace_id), server.STORE.read_events(workspace_id)
    if len(entries) < LIVE_CALLS:
        raise SystemExit(f"Workspace {workspace_id} has fewer than {LIVE_CALLS} logged calls to stream.")
    live = [build_activity_timeline(entries[:count], events, workspace, None, entry_seconds(entries[count - 1]) + 1)
            for count in range(len(entries) - LIVE_CALLS, len(entries) + 1)]
    _ = (out / "live_activity.json").write_text(json.dumps(live), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    _ = parser.add_argument("--data-dir", default=os.environ.get("PASTA_DATA_DIR", ".pasta-data"),
                            help="the data dir holding the workspace and its logs")
    _ = parser.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="the workspace to draw")
    _ = parser.add_argument("--browser", help="the Edge or Chrome executable (found on PATH or in its usual place)")
    args = parser.parse_args()

    node = shutil.which("node")
    if node is None:
        print("Node.js is not on PATH; the checks run under node.", file=sys.stderr)
        return 1
    browser = find_browser(args.browser)
    if browser is None:
        print("No Edge or Chrome found; pass one with --browser.", file=sys.stderr)
        return 1
    data_dir = Path(args.data_dir)
    if not data_dir.is_dir():
        raise SystemExit(f"Data dir {data_dir} does not exist.")
    with tempfile.TemporaryDirectory() as scratch:
        render_pages(data_dir, args.workspace, Path(scratch))
        return subprocess.run([node, str(HERE / "check_frames.mjs"), scratch, browser]).returncode


if __name__ == "__main__":
    sys.exit(main())
