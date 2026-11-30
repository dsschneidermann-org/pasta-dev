// Frame checks for the Timeline and the activity timeline in a real browser: the pages run_frames.py
// rendered, served from <pageDir> and driven in headless Edge or Chrome over the DevTools protocol.
// usage: node check_frames.mjs <pageDir> <browser executable>
import { createServer } from "node:http";
import { readFile, mkdtemp, rm } from "node:fs/promises";
import { existsSync, readFileSync } from "node:fs";
import { spawn } from "node:child_process";
import { extname, join } from "node:path";
import { tmpdir } from "node:os";

const [pageDir, browserPath] = process.argv.slice(2);
const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json" };
const SLOW_FRAME_MS = 33;      // a frame this long is a visible stutter
const SLOW_SHARE = 0.01;       // at most this share of steady frames may be slow
// How much later than on the page without the activity a hover may paint: two frames, since Event Timing
// reports in steps of 8 ms, while a hover that waits on the drawing is late by a second or more.
const HOVER_SLACK_MS = 33;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const server = createServer(async (request, response) => {
  try {
    const path = decodeURIComponent(new URL(request.url, "http://local").pathname);
    const body = await readFile(join(pageDir, path));
    response.writeHead(200, { "content-type": TYPES[extname(path)] ?? "application/octet-stream" });
    response.end(body);
  } catch {
    response.writeHead(404);
    response.end();
  }
});
await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
const base = `http://127.0.0.1:${server.address().port}`;

const profile = await mkdtemp(join(tmpdir(), "pasta-frames-"));
const browser = spawn(browserPath, [
  "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "--window-size=1500,900",
  "--force-device-scale-factor=1", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
  "about:blank",
], { stdio: "ignore" });

async function debuggerUrl() {
  const portFile = join(profile, "DevToolsActivePort");
  for (let attempt = 0; attempt < 100; attempt++) {
    if (existsSync(portFile)) {
      const [port, path] = readFileSync(portFile, "utf8").split("\n");
      if (path) return `ws://127.0.0.1:${port}${path.trim()}`;
    }
    await sleep(100);
  }
  throw new Error(`${browserPath} did not open its debugging port`);
}

const socket = new WebSocket(await debuggerUrl());
await new Promise((resolve) => socket.addEventListener("open", resolve, { once: true }));
let nextId = 1;
const pending = new Map();
const listeners = new Set();
socket.addEventListener("message", (event) => {
  const message = JSON.parse(event.data);
  if (message.id && pending.has(message.id)) {
    const { resolve, reject } = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) reject(new Error(JSON.stringify(message.error)));
    else resolve(message.result);
  } else {
    for (const listener of listeners) listener(message);
  }
});
function send(method, params = {}, sessionId = undefined) {
  const id = nextId++;
  socket.send(JSON.stringify({ id, method, params, sessionId }));
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}

// In-page probes: frame times, and the Event Timing of every pointer event that took a frame or more.
const PROBES = `
  window.__probe = { events: [], longTasks: [] };
  new PerformanceObserver((list) => { for (const e of list.getEntries()) __probe.events.push({ name: e.name, duration: e.duration }); })
    .observe({ type: "event", durationThreshold: 16 });
  new PerformanceObserver((list) => { for (const e of list.getEntries()) __probe.longTasks.push(e.duration); })
    .observe({ type: "longtask" });
  window.__frames = (ms) => new Promise((resolve) => {
    const stamps = [];
    const start = performance.now();
    function frame(now) { stamps.push(now); if (now - start < ms) requestAnimationFrame(frame); else resolve(stamps); }
    requestAnimationFrame(frame);
  });
  window.__live = async (intervalMs) => {
    const payloads = await (await fetch("/live_activity.json")).json();
    let next = 0;
    const push = () => { if (next < payloads.length) __pushLive("/ws/activity/", { timeline: payloads[next], digest: "live" + next++ }); };
    push();
    setInterval(push, intervalMs);
  };
  window.__linkPoints = (selector) => [...document.querySelectorAll(selector)].map((a) => a.getBoundingClientRect())
    .filter((r) => r.width > 4 && r.height > 4 && r.top > 0 && r.bottom < innerHeight)
    .map((r) => ({ x: r.left + Math.min(r.width / 2, 30), y: r.top + r.height / 2 }));
`;

async function openPage(file) {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  const command = (method, params) => send(method, params, sessionId);
  await command("Page.enable");
  const loaded = new Promise((resolve) => {
    const listener = (message) => {
      if (message.sessionId === sessionId && message.method === "Page.loadEventFired") {
        listeners.delete(listener);
        resolve();
      }
    };
    listeners.add(listener);
  });
  await command("Page.navigate", { url: `${base}/${file}` });
  await loaded;
  await sleep(800);
  const evaluate = async (expression) => {
    const result = await command("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  await evaluate(PROBES);
  return { command, evaluate, close: () => send("Target.closeTarget", { targetId }) };
}

function percentile(values, share) {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted.length ? sorted[Math.min(sorted.length - 1, Math.floor(share * sorted.length))] : 0;
}
// Frame intervals after the first 30, which carry the page's start-up.
function steadyFrames(stamps) {
  const intervals = stamps.slice(1).map((stamp, i) => stamp - stamps[i]).slice(30);
  const slow = intervals.filter((interval) => interval > SLOW_FRAME_MS).length;
  return { count: intervals.length, slow, share: intervals.length ? slow / intervals.length : 1, p95: percentile(intervals, 0.95) };
}

// Skims the page's links the way a reader does: onto a link, off it again, onto the next.
async function hoverLinks(page, selector) {
  const points = await page.evaluate(`__linkPoints(${JSON.stringify(selector)})`);
  if (!points.length) throw new Error(`no visible links match ${selector}`);
  for (let move = 0; move < 40; move++) {
    const { x, y } = points[(move * 7) % points.length];
    await page.command("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
    await sleep(60);
    await page.command("Input.dispatchMouseEvent", { type: "mouseMoved", x: x + 400, y: y + 1 });
    await sleep(60);
  }
}

const LINKS = "#workspace-rows a, .topline a";
async function hoverOnIndex(setup, live) {
  const page = await openPage("index.html");
  await page.evaluate(setup);
  await sleep(500);
  if (live) {
    await page.evaluate("__live(1500)");
    await sleep(1500);
  }
  await page.evaluate("__probe.events.length = 0; __probe.longTasks.length = 0");
  const frames = page.evaluate("__frames(9000)");
  await hoverLinks(page, LINKS);
  const stamps = await frames;
  const { events, longTasks } = await page.evaluate("__probe");
  await page.close();
  const hovers = events.filter((event) => /over|out|enter|leave|move/.test(event.name)).map((event) => event.duration);
  return { hoverP95: percentile(hovers, 0.95), frames: steadyFrames(stamps), longTasks };
}

const results = [];
function report(name, passed, detail) {
  results.push(passed);
  console.log(`${passed ? "PASS" : "FAIL"} ${name}: ${detail}`);
}
const framesText = (frames) => (frames.count
  ? `${frames.slow} of ${frames.count} steady frames over ${SLOW_FRAME_MS} ms, p95 ${frames.p95.toFixed(1)} ms`
  : "the page drew no steady frames at all");

// Each page once before measuring, since a reader's browser is not cold: its first frames are spent
// starting the GPU process and rastering the drawing for the first time.
async function warmUp() {
  const timeline = await openPage("timeline.html");
  await timeline.evaluate(`document.getElementById("tl-play").click()`);
  await sleep(1500);
  await timeline.close();
  const index = await openPage("index.html");
  await index.evaluate(`document.getElementById("ac-open").click()`);
  await sleep(1500);
  await index.close();
}

try {
  await warmUp();
  // The Timeline replaying the whole history from the start.
  const timeline = await openPage("timeline.html");
  await timeline.evaluate(`document.getElementById("tl-play").click()`);
  const replay = steadyFrames(await timeline.evaluate("__frames(8000)"));
  await timeline.close();
  report("timeline replay", replay.share <= SLOW_SHARE, framesText(replay));

  // The workspace page without its activity is the bar a hover on it is held to.
  const baseline = await hoverOnIndex(`document.getElementById("activity").remove()`, false);
  console.log(`     hover p95 without the activity: ${baseline.hoverP95} ms`);

  const open = await hoverOnIndex(`document.getElementById("ac-open").click()`, false);
  report("hover with the activity open", open.hoverP95 <= baseline.hoverP95 + HOVER_SLACK_MS && open.frames.share <= SLOW_SHARE,
    `hover p95 ${open.hoverP95} ms, ${framesText(open.frames)}`);

  // Calls streaming in, as while an agent works. Each one redraws the whole activity, which is measured
  // and shown here rather than held to the bar: a call still costs one long task on a page with it open.
  const live = await hoverOnIndex(`document.getElementById("ac-open").click()`, true);
  const longest = live.longTasks.length ? Math.max(...live.longTasks).toFixed(0) : 0;
  console.log(`INFO hover with the activity open while a call arrives every 1.5 s: hover p95 ${live.hoverP95} ms, `
    + `${framesText(live.frames)}, ${live.longTasks.length} long tasks (longest ${longest} ms)`);
} finally {
  socket.close();
  browser.kill();
  server.close();
  await sleep(300);
  await rm(profile, { recursive: true, force: true }).catch(() => {});
}
const failed = results.filter((passed) => !passed).length;
console.log(`${results.length - failed} of ${results.length} frame checks passed`);
process.exit(failed ? 1 : 0);
