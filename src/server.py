from __future__ import annotations

import os
import asyncio
import logging
from contextlib import contextmanager, asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated, Any, override
from collections.abc import Generator, Sequence
from pathlib import Path
import time
import traceback
from urllib.parse import unquote, urlsplit

from fastapi import FastAPI, Form, Request, WebSocket, WebSocketDisconnect
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, RedirectResponse

from fastmcp import Context, FastMCP
from fastmcp.utilities.lifespan import combine_lifespans
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool, ToolResult
import mcp.types as mt
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from . import cleanup, store
from .activity_log import ActivityEntry, call_entry
from .activity_timeline import build_activity_timeline
from .agent_session import UNCHECKED_TOOLS, refusal, take_agent_arg, with_agent_arg
from .describe import describe_mutations, describe_page_type
from .errors import NotFoundError, PastaError
from .event_cache import page_events
from .event_log import Event
from .event_timeline import build_event_timeline
from .live_digest import items_digest
from .live_publish import LivePublisher
from .live_sockets import LiveConnectionManager, Scope, reload_failure, ws_activity, ws_events, ws_reloader
from .instructions import render_extras, render_instructions
from .pagetypes._registry import (
    declaration_errors,
    get_page_type,
    registered_pagetypes,
    validate_registry,
    workspace_guidance_fields,
)
from .render import build_ref_context
from .render_html import render_markdown_source_html, render_page_html
from .render_listing import render_archive_banner_html, render_board_html, render_nav_html, render_rows_html
from .render_overview import render_overview_html
from .serialize import page_to_dict
from .source_link import read_remote_url, to_source_link
from .store import Store
from .workspace_stats import WorkspaceFigures, WorkspaceStats, workspace_figures

logger = logging.getLogger("uvicorn.error")

# Fail fast: validate every page type once at load. This runs on a cold start and re-runs on
# every HMR reload (this module re-executes then), so a misconfigured type surfaces every error
# at once instead of piecemeal during a later request.
validate_registry()

DATA_DIR = os.environ.get("PASTA_DATA_DIR", ".pasta-data")
STORE = Store(DATA_DIR)

# The event recorded when a full `next` is delivered, and how long its record is kept.
GUIDANCE_EMITTED = "guidanceEmitted"
GUIDANCE_TTL_SECONDS = 300.0


def _record_guidance_emitted(workspace_id: str, page_id: str) -> None:
    page_events.record(workspace_id, page_id, GUIDANCE_EMITTED, time.monotonic(),
                       GUIDANCE_TTL_SECONDS)


@asynccontextmanager
async def app_lifespan(_app: FastAPI):
    # Covers plain ASGI hosting; under the HMR dev server this never fires.
    cleanup.start_scheduler(STORE)
    yield
    await cleanup.stop_scheduler()

mcp: FastMCP = FastMCP("pasta")
mcp_app = mcp.http_app(path="/mcp")

app = FastAPI(
    title="Pasta Wiki with MCP",
    lifespan=combine_lifespans(app_lifespan, mcp_app.lifespan))

app.mount("/static", StaticFiles(directory="src/static"), name="static")
app.mount("/sphinx", StaticFiles(directory="docsite/_build/html"), name="sphinx")

templates = Jinja2Templates(directory="src/templates")
# Read once per execution of this module, so a reload picks up a changed remote. git runs in the
# directory of the code being served, not the process cwd.
source_link = to_source_link(read_remote_url(Path(__file__).resolve().parent))
templates.env.globals["source_link"] = source_link  # pyright: ignore[reportArgumentType]


# --- Declaration quarantine --------------------------------------------------
# Validating in this module's body guards the moment it executes, not the surface it goes on to
# serve. So both surfaces ask again per request, at the two points every caller passes through:
# whether the live registry validates, and whether the last hot reload failed. A failed reload rolls
# back to the last good build, whose registry validates, so it is the second question that keeps the
# surfaces refusing until a reload succeeds. Neither needs a reset: a later good reload clears the
# failure, a registry that validates answers None, and a cold start still fails outright above.
#
# Registered ahead of `add_no_cache_headers` so that one stays the outer middleware and stamps this
# response too, since a cached refusal would outlive the fix.
@app.middleware("http")
async def refuse_invalid_declarations(request: Request, call_next: RequestResponseEndpoint) -> Response:
    failure = reload_failure()
    errors = declaration_errors()
    # The refusal page renders with the stylesheet and theme assets served from /static.
    if (failure is None and errors is None) or request.url.path.startswith("/static"):
        return await call_next(request)
    if failure is not None:
        message = "The last hot reload failed; the wiki is not being served."
        trace = ("The last hot reload failed, so this server is refusing to serve out of the build "
                 "loaded before it:\n\n"
                 f"{failure}\n\n"
                 "Fix the error and save - the next reload that succeeds will bring this page back.")
    else:
        message = "The page-type declarations are invalid; the wiki is not being served."
        trace = ("The page-type declarations are invalid, so this server is refusing to serve "
                 "rather than answer out of them:\n\n"
                 f"{errors}\n\n"
                 "Fix the declaration and save - the reload will bring this page back.")
    return templates.TemplateResponse(
        request=request,
        name="error.html",
        context={"message": message, "trace": trace},
        status_code=503,
    )


# --- No HTTP caching ---------------------------------------------------------
# The server is only ever hosted locally, so browser caching buys nothing and has
# been serving stale images. Stamp a no-cache header on most responses. This wraps
# the /static and /sphinx StaticFiles mounts too (where image files live) - the
# per-route responses alone wouldn't cover those. CSS stylesheet is excepted.
# BaseHTTPMiddleware only sees HTTP scopes, the /ws/reloader websocket passes through.
@app.middleware("http")
async def add_no_cache_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
    response = await call_next(request)
    if not request.url.path.endswith(".css"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


# --- Websocket reloader ------------------------------------------------------
# The browser-facing connection manager (`ws_reloader`) lives in src.live_sockets so its
# live connections survive hot reloads. Under hot-module-reload (src.hmr_server) a file change
# makes every tab reload itself; the mutation tools below make every tab update in place instead.

@app.websocket("/ws/reloader")
async def fastapi_reloader(websocket: WebSocket):
    await ws_reloader.connect(websocket)

    async def send_updates():
        while True:
            await websocket.send_text('{"heartbeat": 1}')
            await asyncio.sleep(5)

    task = asyncio.create_task(send_updates())
    try:
        while True:
            _ = await websocket.receive_text()  # receive and do nothing
    except WebSocketDisconnect:
        _ = task.cancel()


# --- Live views ---------------------------------------------------------------
# The Timeline page and the activity timeline each keep their tabs current over a socket of their own.
# A page embeds the digest of the items it was drawn from and its tab hands it back on connect; the
# view's publisher sends a rebuilt payload only to the tabs not drawn from the current items, from a
# background round that never holds up the call that asked for it.

async def _serve_live_tab(websocket: WebSocket, manager: LiveConnectionManager, publisher: LivePublisher[Any],
                          workspace_id: str, scope: Scope, digest: str) -> None:
    await manager.connect(websocket, workspace_id, scope, digest)
    publisher.schedule(workspace_id)   # catch up, if anything changed since the page was drawn

    async def send_heartbeats():
        while True:
            await websocket.send_text('{"heartbeat": 1}')
            await asyncio.sleep(5)

    task = asyncio.create_task(send_heartbeats())
    try:
        while True:
            _ = await websocket.receive_text()  # receive and do nothing
    except WebSocketDisconnect:
        _ = task.cancel()
        manager.disconnect(websocket)


def _timeline_items(workspace_id: str) -> tuple[str, list[Event]]:
    events = STORE.read_events(workspace_id)
    return items_digest(events), events


def _timeline_payloads(workspace_id: str, events: list[Event], scopes: list[Scope]) -> dict[Scope, dict[str, Any]]:
    workspace = STORE.load_workspace(workspace_id)
    now = time.time()
    return {scope: build_event_timeline(events, workspace, now) for scope in scopes}


events_publisher = LivePublisher("events", ws_events, _timeline_items, _timeline_payloads)


@app.websocket("/ws/events/{workspace_id}")
async def fastapi_events(websocket: WebSocket, workspace_id: str, digest: str = ""):
    await _serve_live_tab(websocket, ws_events, events_publisher, workspace_id, None, digest)


def _activity_items(workspace_id: str) -> tuple[str, tuple[list[ActivityEntry], list[Event]]]:
    entries, events = STORE.read_activity(workspace_id), STORE.read_events(workspace_id)
    return items_digest([entries, events]), (entries, events)


def _activity_payloads(workspace_id: str, items: tuple[list[ActivityEntry], list[Event]],
                       scopes: list[Scope]) -> dict[Scope, dict[str, Any]]:
    entries, events = items
    workspace = STORE.load_workspace(workspace_id)
    now = time.time()
    return {scope: build_activity_timeline(entries, events, workspace, scope, now) for scope in scopes}


activity_publisher = LivePublisher("activity", ws_activity, _activity_items, _activity_payloads)


@app.websocket("/ws/activity/{workspace_id}")
async def fastapi_activity(websocket: WebSocket, workspace_id: str, page: str | None = None, digest: str = ""):
    await _serve_live_tab(websocket, ws_activity, activity_publisher, workspace_id, page or None, digest)


# --- FastAPI routes ----------------------------------------------------------
@contextmanager
def _guard_http() -> Generator[None]:
    """Translate unexpected errors into internal errors with refresh support."""
    try:
        yield
    except Exception as exc:
        tb = traceback.TracebackException(type(exc), exc, exc.__traceback__)
        raise InternalError(tb)


# The front page's figures per workspace, kept while its file's (mtime_ns, size) stays the same, so a
# load parses only the workspaces written since the last one. A hot reload starts it empty.
_FIGURES: dict[str, tuple[tuple[int, int], WorkspaceFigures]] = {}


def _workspace_stats(workspace_id: str) -> WorkspaceStats | None:
    """One workspace's front-page numbers, or None for a file that cannot be read as a workspace, which
    the page leaves out."""
    try:
        usage = STORE.disk_usage(workspace_id)
        key = (usage.workspace_mtime_ns, usage.workspace_bytes)
        cached = _FIGURES.get(workspace_id)
        if cached is not None and cached[0] == key:
            figures = cached[1]
        else:
            figures = workspace_figures(STORE.load_workspace(workspace_id), os.linesep)
            _FIGURES[workspace_id] = (key, figures)
        return WorkspaceStats(figures, usage, STORE.count_events(workspace_id))
    except (PastaError, OSError):
        return None


@app.get("/", response_class=HTMLResponse)
async def route_index(request: Request):
    with _guard_http():
        stats = [entry for entry in map(_workspace_stats, STORE.workspace_ids()) if entry is not None]
        body = render_overview_html(stats, datetime.now(timezone.utc))
        return templates.TemplateResponse(request=request, name="index.html", context={"body": body})


@app.get("/ws:{workspaceIdPart}", response_class=HTMLResponse)
async def route_tree(request: Request, workspaceIdPart: str, archived: str | None = None):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        workspace = STORE.load_workspace(workspace_id)
        show_archived = archived == "true"
        # ?archived=true is archive mode: the archived subtrees only, never mixed into the live listing.
        pages_tree = store.archive_tree(workspace) if show_archived else store.tree(workspace)
        rows = render_rows_html(pages_tree, archive=show_archived)
        board = render_board_html(pages_tree, archive=show_archived)
        banner = render_archive_banner_html(pages_tree) if show_archived else ""
        activity_digest, (entries, events) = _activity_items(workspace_id)
        activity = build_activity_timeline(entries, events, workspace, None, time.time())
        return templates.TemplateResponse(
            request=request,
            name="tree.html",
            context={
                "workspace_id": workspace_id,
                "workspace_name": workspace.name,
                "show_archived": show_archived,
                "in_archive": show_archived,
                "rows": rows,
                "board": board,
                # The archive banner and its Set whole archive to delete, in archive mode only.
                "banner": banner,
                # Offers the switch between the two views on the top line.
                "workspace_views": True,
                # The whole workspace's last day of activity, drawn at the top of the index.
                "activity": activity,
                "activity_scope": "",
                "activity_digest": activity_digest,
            }
        )


# The workspace's event log replayed as a metro map. Read-only like every other view, and it leaves
# out the live-reload socket, so an agent's write never restarts a replay someone is watching.
@app.get("/ws:{workspaceIdPart}/timeline", response_class=HTMLResponse)
async def route_timeline(request: Request, workspaceIdPart: str):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        workspace = STORE.load_workspace(workspace_id)
        digest, events = _timeline_items(workspace_id)
        payload = build_event_timeline(events, workspace, time.time())
        return templates.TemplateResponse(
            request=request,
            name="timeline.html",
            context={
                "workspace_id": workspace_id,
                "workspace_name": workspace.name,
                "payload": payload,
                # What the page was drawn from; its events socket hands it back on connect.
                "digest": digest,
            },
        )


# The workspace's guidance fields, read-only. It keeps the live-reload socket, so a guidance change
# made over MCP lands in an open tab on its own.
@app.get("/ws:{workspaceIdPart}/guidance", response_class=HTMLResponse)
async def route_guidance(request: Request, workspaceIdPart: str):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        workspace = STORE.load_workspace(workspace_id)
        guidance = store.get_workspace_guidance(workspace)
        return templates.TemplateResponse(
            request=request,
            name="guidance.html",
            context={
                "workspace_id": workspace_id,
                "workspace_name": workspace.name,
                "fields": guidance["fields"],
                "undeclared": guidance["undeclared"],
            },
        )


@app.get("/ws:{workspaceIdPart}/page/{pageId}", response_class=HTMLResponse)
async def route_page(request: Request, workspaceIdPart: str, pageId: str, markdown: str | None = None):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        workspace = STORE.load_workspace(workspace_id)
        page = workspace.get_page(pageId)
        if page is None:
            raise NotFoundError(f"Page '{pageId}' not found in workspace '{workspace_id}'.")
        page_type = get_page_type(page.type)
        # A page view's archive mode is where the page is, whatever its query says.
        page_in_archive = store.in_archive(workspace, page.id)
        nav_tree = store.archive_tree(workspace) if page_in_archive else store.tree(workspace)
        nav = render_nav_html(nav_tree, archive=page_in_archive)
        # ?markdown=true shows the page's Markdown exactly as renderPage returns it, as source text.
        markdown_view = markdown == "true"
        if markdown_view:
            body = render_markdown_source_html(page, page_type, build_ref_context(workspace))
        else:
            body = render_page_html(
                page, page_type, build_ref_context(workspace, escape_plain_text=True))
        activity_digest, (entries, events) = _activity_items(workspace_id)
        activity = build_activity_timeline(entries, events, workspace, page.id, time.time())
        return templates.TemplateResponse(
            request=request,
            name="page.html",
            context={
                "workspace_id": workspace_id,
                "workspace_name": workspace.name,
                # Where the page is: in the archive when the live tree does not reach it.
                "in_archive": page_in_archive,
                "markdown_view": markdown_view,
                "nav": nav,
                "body": body,
                # Drives the Archive/Unarchive button at the bottom of the page (see page.html).
                "page_id": page.id,
                "archived": page.archived,
                # Drives the Set to delete / Cancel delete button beside it.
                "delete_scheduled": page.delete_scheduled,
                # Drives the status dropdown next to the Archive button: every status of this
                # page's type, with the current one preselected.
                "statuses": page_type.fsm.states if page_type is not None else [],
                "status": page.status,
                # The Model overlay loads the docsite page for the page's type and current status;
                # a page whose type is not registered has none.
                "page_type_doc": f"{page.type}-{page.status}" if page_type is not None else None,
                # The last day of activity of this page and every page beneath it, drawn above the body.
                "activity": activity,
                "activity_scope": page.id,
                "activity_digest": activity_digest,
            },
        )


def page_view_after_action(workspace_id_part: str, page_id: str, referer: str | None) -> str:
    """Where a page action sends the browser: the view it was posted from, query kept, when the
    Referer is the workspace listing or that page's own view; otherwise the page's plain view."""
    page_path = f"/ws:{workspace_id_part}/page/{page_id}"
    if referer:
        sent_from = urlsplit(referer)
        for allowed in (f"/ws:{workspace_id_part}", page_path):
            if unquote(sent_from.path) == allowed:
                return f"{allowed}?{sent_from.query}" if sent_from.query else allowed
    return page_path


# The page scripts mark the page actions they post with this header (any capitalisation).
SCRIPT_POST_HEADER = "x-pasta-fetch"


def action_answer(request: Request, location: str) -> Response:
    """A page action's answer once it has been applied: 204 No Content to a post from the page's
    script, which takes the change from the in-place update, and 303 to `location` to a plain form
    post (post/redirect/get)."""
    if request.headers.get(SCRIPT_POST_HEADER) == "1":
        return Response(status_code=204)
    return RedirectResponse(location, status_code=303)


# Archive/unarchive a page from its web view or the workspace listing. These mirror the archivePage /
# unarchivePage MCP tools (a browser can't call MCP), so the wiki's Archive/Unarchive and the listing's
# Archive/Restore buttons POST here. Each sends the in-place update and streams its events to timeline
# and activity tabs like the MCP tools do. A plain form post is answered 303 back to the view it was
# posted from, so that tab loads the page with a GET and a reload or back button never re-POSTs the
# change. The page's script posts with fetch instead, is answered 204 and takes the in-place update.
@app.post("/ws:{workspaceIdPart}/page/{pageId}/archive", response_class=Response)
async def route_archive_page(request: Request, workspaceIdPart: str, pageId: str):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        _ = STORE.archive_page(workspace_id, pageId)
        await ws_reloader.update()
        events_publisher.schedule(workspace_id)
        activity_publisher.schedule(workspace_id)
        return action_answer(request, page_view_after_action(workspaceIdPart, pageId, request.headers.get("referer")))


@app.post("/ws:{workspaceIdPart}/page/{pageId}/unarchive", response_class=Response)
async def route_unarchive_page(request: Request, workspaceIdPart: str, pageId: str):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        _ = STORE.unarchive_page(workspace_id, pageId)
        await ws_reloader.update()
        events_publisher.schedule(workspace_id)
        activity_publisher.schedule(workspace_id)
        return action_answer(request, page_view_after_action(workspaceIdPart, pageId, request.headers.get("referer")))


# Keep an archived page in the archive, or stop keeping it, from the workspace listing's Keep
# toggle. Keeping also calls off a scheduled deletion; Set whole archive to delete skips a kept page.
# Like the archive routes they send the update and answer a script post 204, a form post 303.
@app.post("/ws:{workspaceIdPart}/page/{pageId}/keep", response_class=Response)
async def route_keep_page(request: Request, workspaceIdPart: str, pageId: str):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        _ = STORE.keep_page(workspace_id, pageId)
        await ws_reloader.update()
        events_publisher.schedule(workspace_id)
        activity_publisher.schedule(workspace_id)
        return action_answer(request, page_view_after_action(workspaceIdPart, pageId, request.headers.get("referer")))


@app.post("/ws:{workspaceIdPart}/page/{pageId}/unkeep", response_class=Response)
async def route_unkeep_page(request: Request, workspaceIdPart: str, pageId: str):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        _ = STORE.unkeep_page(workspace_id, pageId)
        await ws_reloader.update()
        events_publisher.schedule(workspace_id)
        activity_publisher.schedule(workspace_id)
        return action_answer(request, page_view_after_action(workspaceIdPart, pageId, request.headers.get("referer")))


# The archive banner's Set whole archive to delete: the archive roots it names set to delete in one
# commit. Only roots still archived and not kept are set, so a live page or one kept since the listing
# was drawn is never touched. It sets the same flag as the page view's Set to delete, so the sweep
# still waits out the grace period.
@app.post("/ws:{workspaceIdPart}/archive/schedule-delete", response_class=Response)
async def route_schedule_archive_deletion(request: Request, workspaceIdPart: str,
                                          ids: Annotated[list[str] | None, Form()] = None):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        _ = STORE.schedule_archive_deletion(workspace_id, ids or [])
        await ws_reloader.update()
        events_publisher.schedule(workspace_id)
        activity_publisher.schedule(workspace_id)
        return action_answer(request, f"/ws:{workspaceIdPart}?archived=true")


# Schedule or cancel a page's deletion from its web view, behind the button beside the archive
# control. Scheduling also archives, so a page queued for deletion is never left in a live view,
# and the sweep destroys it only once its grace period has passed. Deciding this is a human act in
# the browser, so there is no MCP counterpart.
@app.post("/ws:{workspaceIdPart}/page/{pageId}/schedule-delete", response_class=Response)
async def route_schedule_page_deletion(request: Request, workspaceIdPart: str, pageId: str):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        _ = STORE.schedule_page_deletion(workspace_id, pageId)
        await ws_reloader.update()
        events_publisher.schedule(workspace_id)
        activity_publisher.schedule(workspace_id)
        return action_answer(request, page_view_after_action(workspaceIdPart, pageId, request.headers.get("referer")))


@app.post("/ws:{workspaceIdPart}/page/{pageId}/unschedule-delete", response_class=Response)
async def route_unschedule_page_deletion(request: Request, workspaceIdPart: str, pageId: str):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        _ = STORE.unschedule_page_deletion(workspace_id, pageId)
        await ws_reloader.update()
        events_publisher.schedule(workspace_id)
        activity_publisher.schedule(workspace_id)
        return action_answer(request, page_view_after_action(workspaceIdPart, pageId, request.headers.get("referer")))


# Directly set a page's lifecycle status from its web view. Backs the status dropdown + Apply button
# next to the Archive control (see page.html): a deliberate FSM-bypassing admin override, so a human
# can force any of the type's declared statuses. `status` arrives as a form field. Like the archive
# routes it sends the in-place update and answers a script post 204, a form post 303 back to the page
# (no MCP equivalent - a browser can't call MCP).
@app.post("/ws:{workspaceIdPart}/page/{pageId}/status", response_class=Response)
async def route_set_page_status(request: Request, workspaceIdPart: str, pageId: str,
                                status: Annotated[str, Form()]):
    with _guard_http():
        workspace_id = f"ws:{workspaceIdPart}"
        _ = STORE.set_page_status(workspace_id, pageId, status)
        await ws_reloader.update()
        events_publisher.schedule(workspace_id)
        activity_publisher.schedule(workspace_id)
        return action_answer(request, page_view_after_action(workspaceIdPart, pageId, request.headers.get("referer")))


# --- FastAPI exception handlers ----------------------------------------------
class InternalError(Exception):
    tb: traceback.TracebackException

    def __init__(self, tb: traceback.TracebackException):
        super().__init__()
        self.tb = tb


@app.exception_handler(InternalError)
async def http_exception_handler(request: Request, exc: InternalError):
    return templates.TemplateResponse(
        request=request,
        name="error.html",
        context={
            "message": "".join(exc.tb.format_exception_only()).strip(),
            "trace": "".join(exc.tb.format(chain=True)).strip(),
        },
        status_code=500
    )


# --- MCP -------------------------------------------------------------------
app.mount("/pasta", mcp_app)  # MCP endpoint at /pasta/mcp


class _PastaToolError(ToolError):
    """An expected failure: told to the caller, and logged once with its reason by middleware.

    FastMCP logs a raised tool error by the tool's name alone, at the error's own level, once for
    every server the call passes through, so this one is raised below the level FastMCP prints.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, log_level=logging.DEBUG)


class _LogToolFailures(Middleware):
    """Put each expected tool failure on the console once, naming the tool and the reason the caller
    was given. Added first, so failures raised by the other middleware reach it too."""

    @override
    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        try:
            return await call_next(context)
        except _PastaToolError as exc:
            logger.warning("[MCP] %s failed: %s", context.message.name, exc)
            raise


class _RefuseInvalidDeclarations(Middleware):
    """The tool-call half of the declaration quarantine above.

    Hung on the call rather than on each tool, so it covers any tool added later, and not on the
    handshake, so a client can still connect while the surface is down. The refusal carries the
    errors themselves: this surface is driven by an agent, which never sees the dev console and has
    nowhere else to learn why the server stopped answering.
    """

    @override
    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        failure = reload_failure()
        errors = declaration_errors()
        if failure is None and errors is None:
            return await call_next(context)
        # Resolved from the running server's package rather than the caller's cwd: a caller is
        # often working in a different checkout than the server it is talking to. The log holds the
        # traceback behind these errors, which the aggregated message deliberately does not carry.
        from ._hmr_debug import LOG_PATH
        if failure is not None:
            raise _PastaToolError(
                "The last hot reload failed, so this server is refusing to serve out of the build " +
                f"loaded before it:\n{failure}\n" +
                f"The full reload traceback is at {LOG_PATH}.\n" +
                "Fix the error and save; the next reload that succeeds restores the tools.")
        raise _PastaToolError(
            "The page-type declarations are invalid, so this server is refusing to serve rather " +
            f"than answer out of them:\n{errors}\n" +
            f"The full reload traceback is at {LOG_PATH}.\n" +
            "Fix the declaration and save; the reload restores the tools.")


_AGENT_STATE = "agentId"   # the key the calling agent is kept under in fastmcp's request state


async def _calling_agent(ctx: Context | None) -> str | None:
    """The agent the current call was made by, or None outside an agent call."""
    agent_id: object = await ctx.get_state(_AGENT_STATE) if ctx is not None else None
    return agent_id if isinstance(agent_id, str) else None


class _IdentifyAgent(Middleware):
    """Who is calling. Every tool but UNCHECKED_TOOLS lists a required agentId, and a call is refused
    unless it carries one createSession handed out. The argument is taken off every call before the
    tool sees it, and the agent is kept in the call's request state, so everything the call leaves in
    the logs can name it.

    Hung on the server rather than on each tool, so a tool added later is covered and the dev proxy,
    which lists and calls through this server, gets the same schemas and the same check. It runs
    after the refusal of a server that cannot serve, so that refusal comes first.
    """

    @override
    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        return [tool if tool.name in UNCHECKED_TOOLS
                else tool.model_copy(update={"parameters": with_agent_arg(tool.parameters)})
                for tool in tools]

    @override
    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        # Taken off every call, so an agent that passes its agentId to an unchecked tool out of habit
        # is not refused for an argument the tool does not take.
        agent_id, arguments = take_agent_arg(context.message.arguments or {})
        stripped = context.copy(message=context.message.model_copy(update={"arguments": arguments}))
        if context.message.name in UNCHECKED_TOOLS:
            return await call_next(stripped)
        known = isinstance(agent_id, str) and bool(agent_id) and STORE.has_agent_session(agent_id)
        reason = refusal(agent_id, known)
        if reason is not None:
            raise _PastaToolError(reason)
        if context.fastmcp_context is not None:
            # Request-scoped: it lives for this call only, so agents sharing a connection never see
            # each other's id.
            await context.fastmcp_context.set_state(_AGENT_STATE, agent_id, serializable=False)
        return await call_next(stripped)


class _RecordActivity(Middleware):
    """Record each tool call for the activity timeline once it has returned, so a call that is refused
    or fails records nothing. It is placed at the instant it was received, ahead of what it wrote, and
    names the agent that made it."""

    @override
    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        result = await call_next(context)
        agent_id = await _calling_agent(context.fastmcp_context)
        _record_call(context.message.name, context.message.arguments or {}, result, context.timestamp, agent_id)
        return result


def _record_call(tool: str, arguments: dict[str, Any], result: ToolResult, received: datetime,
                 agent_id: str | None) -> None:
    """The call has already run, so a recording that fails is logged, never raised."""
    try:
        returned = sum(len(block.text.encode("utf-8")) for block in result.content
                       if isinstance(block, mt.TextContent))
        recorded = call_entry(tool, arguments, returned, received.isoformat(), agent_id)
        if recorded is None:
            return
        workspace_id, entry = recorded
        STORE.append_activity(workspace_id, [entry])
        activity_publisher.schedule(workspace_id)
    except Exception:
        logger.warning("[activity] could not record the %s call", tool, exc_info=True)


mcp.add_middleware(_LogToolFailures())
mcp.add_middleware(_RefuseInvalidDeclarations())
mcp.add_middleware(_IdentifyAgent())
mcp.add_middleware(_RecordActivity())


@contextmanager
def _guard_tool() -> Generator[None]:
    """Translate expected domain errors into client-visible tool errors."""
    try:
        yield
    except PastaError as exc:
        raise _PastaToolError(str(exc)) from exc


# --- Reads -------------------------------------------------------------------
@mcp.tool
async def instructions() -> str:
    """Retrieve instructions for pasta MCP."""
    tools = [(tool.name, tool.to_mcp_tool().input_schema) for tool in await mcp.list_tools()]
    return render_instructions(tools, sorted(workspace_guidance_fields()))


@mcp.tool
async def extras() -> str:
    """Retrieve the extra page types, which are used only when the user names one."""
    return render_extras()


@mcp.tool
async def listWorkspaces() -> list[dict[str, str]]:
    """List all workspaces (id, name, status)."""
    with _guard_tool():
        return STORE.list_workspaces()


@mcp.tool
async def tree(workspaceId: str) -> dict[str, Any]:
    """The ordered page tree (title, type, status, id) of LIVE work. Archived pages, their
    subtrees and pages filed nowhere are always hidden - there is no flag to include them,
    because the archived tail is history and returning it inline buries the active pages. To
    reach an archived page, use `getPage` with its id (which does not filter on archived), or
    the web UI's ?archived=true view."""
    with _guard_tool():
        return store.tree(STORE.load_workspace(workspaceId))


@mcp.tool
async def getPage(workspaceId: str, pageId: str) -> dict[str, Any]:
    """Fetch one page's projected state (type, title, status, sections). Large pages exceed
    the tool response limit and are **persisted to a temp JSON file on disk** instead of being
    inlined."""
    with _guard_tool():
        return page_to_dict(store.get_page(STORE.load_workspace(workspaceId), pageId))


@mcp.tool
async def describePageType(workspaceId: str, type: str) -> dict[str, Any]:
    """Describe a page type's sections, fields, commands, and FSM."""
    with _guard_tool():
        _ = STORE.load_workspace(workspaceId)   # an unknown workspace is refused, so nothing is recorded for it
        page_type = get_page_type(type)
        if page_type is None:
            raise _PastaToolError(
                f"Unknown page type '{type}'. Registered: {', '.join(registered_pagetypes())}.")
        return describe_page_type(page_type)


@mcp.tool
async def listPageTypes(workspaceId: str) -> dict[str, list[str]]:
    """List the tags of every registered page type."""
    with _guard_tool():
        _ = STORE.load_workspace(workspaceId)   # an unknown workspace is refused, so nothing is recorded for it
        return {"types": list(registered_pagetypes())}


@mcp.tool
async def describeMutations(workspaceId: str, pageId: str) -> dict[str, Any]:
    """List every command of a page's type - each with its arg schema and whether it is legal now."""
    with _guard_tool():
        page = store.get_page(STORE.load_workspace(workspaceId), pageId)
        page_type = get_page_type(page.type)
        if page_type is None:
            raise _PastaToolError(f"Page '{pageId}' has unregistered type '{page.type}'.")
        return {
            "pageId": page.id,
            "type": page.type,
            "status": page.status,
            "commands": describe_mutations(page, page_type),
        }


@mcp.tool
async def outline(workspaceId: str, pageId: str) -> dict[str, Any]:
    """A page's current status and section tree (key, name, order, field kinds). Structure only,
    no body content - the cheap way to read one page's status."""
    with _guard_tool():
        return store.outline(STORE.load_workspace(workspaceId), pageId)


@mcp.tool
async def renderPage(workspaceId: str, pageId: str | None = None) -> dict[str, str]:
    """Render a page to Markdown; omit `pageId` to render the whole (non-archived) workspace tree.
    Large pages exceed the tool response limit and are **persisted to a temp JSON file on disk**
    instead of being inlined."""
    with _guard_tool():
        return {"markdown": store.render_markdown(STORE.load_workspace(workspaceId), pageId)}


@mcp.tool
async def search(workspaceId: str, query: str, limit: int = 20) -> dict[str, Any]:
    """Full-text search over page content in a workspace: ranked hits with a snippet each.
    Case-insensitive, matches by word prefix, and excludes archived pages, their descendants and
    pages filed nowhere - the same rule `tree` applies, so the two agree on what is live. Prefix
    the query with `id:` to resolve a full or partial page id instead (e.g. `id:msakene4`); id
    search spans archived pages too, and every hit carries an `archived` flag."""
    with _guard_tool():
        return store.search(STORE.load_workspace(workspaceId), query, limit)


@mcp.tool
async def nextActions(workspaceId: str, pageId: str | None = None) -> dict[str, Any]:
    """Roll up FSM edges over a page's subtree (or the whole workspace) into `do` (agent edges
    legal now, with the setter of each still-empty field a transition out of the status requires),
    `available` (each command on a field, listed in the first status it is legal in - setters for
    fields no transition requires, and the field's other commands - plus the setter of each field
    this status requires once it holds content; use one when the work calls for it), `blocked`
    (agent edges with the unmet precondition to fix), `humanGates` (sign-off edges - stop), and
    `attention` (items awaiting a human). Always the full payload: every field instruction, the
    `available` list and, for a focused page, its stage guidance."""
    with _guard_tool():
        result = store.next_actions(STORE.load_workspace(workspaceId), pageId)
        if pageId is not None:
            _record_guidance_emitted(workspaceId, pageId)
        return result


@mcp.tool
async def attention(workspaceId: str) -> dict[str, Any]:
    """Scan a workspace for element instances awaiting a human (e.g. an escalated open question)."""
    with _guard_tool():
        return store.attention(STORE.load_workspace(workspaceId))


# --- Writes ------------------------------------------------------------------
@mcp.tool
async def createSession() -> dict[str, str]:
    """Create your agent session and return your agentId. Call it once when you start or pick up a
    workflow - a subagent creates its own - and pass the agentId on every other pasta call."""
    with _guard_tool():
        return {"agentId": STORE.create_agent_session()}


@mcp.tool
async def createWorkspace(name: str) -> dict[str, str]:
    """Create a new workspace and return its id."""
    with _guard_tool():
        workspace = STORE.create_workspace(name)
        await ws_reloader.update()
        return {"id": workspace.id, "name": workspace.name, "status": workspace.status}


@mcp.tool
async def createPage(workspaceId: str, type: str, title: str, parentId: str | None = None, *,
                     ctx: Context) -> dict[str, Any]:
    """Create a new page of a registered type, optionally under a parent.
    If the type declares pinned children, they are auto-created in the same commit and returned
    under `children` - author into those, do not create your own. Returns the page id, status
    and next actions.
    """
    with _guard_tool():
        result = STORE.create_page(workspaceId, type, title, parentId, agent_id=await _calling_agent(ctx))
        page = result.page
        next_actions = store.next_actions(result.workspace, page.id)
        _record_guidance_emitted(workspaceId, page.id)
        await ws_reloader.update()
        events_publisher.schedule(workspaceId)
        return {
            "id": page.id,
            "type": page.type,
            "title": page.title,
            "status": page.status,
            "parentId": page.parent_id,
            "statusRevisionToken": page.status_revision_token,
            # Guidance is not shown for auto-pinned child pages.
            "children": [
                {"id": child.id, "type": child.type, "title": child.title, "status": child.status}
                for child in result.children
            ],
            "next": next_actions,
        }


@mcp.tool
async def mutatePageBatch(
    workspaceId: str, pageId: str, commands: list[dict[str, Any]], ctx: Context
) -> dict[str, Any]:
    """Run an ordered batch of commands on a page as a single atomic commit (each `{command, args}`
    decided against the state left by the previous). Every command must carry the page's current
    `statusRevisionToken` as the first entry in its `args` - a short token read from getPage, the
    render* meta line, or a prior write/nextActions echo. A status transition regenerates it, so at
    most one transition is legal per batch and only as the final command: a command after a transition
    carries a now-stale token. All-or-nothing: any rejection aborts the whole batch and nothing commits
    - the error names the failing index and command. Echoes the new status, the current
    `statusRevisionToken`, and next actions. A write that moves the page to a new status carries
    stage guidance, every field instruction and the `available` list; any other write leaves out
    stage guidance, `available`, and the instruction of a field already populated on its page."""
    with _guard_tool():
        result = STORE.mutate_page_batch(workspaceId, pageId, commands, agent_id=await _calling_agent(ctx))
        page = result.page
        next_actions = store.next_actions(result.workspace, pageId,
                                          trimmed=not result.transitioned)
        if result.transitioned:
            _record_guidance_emitted(workspaceId, pageId)
        await ws_reloader.update()
        events_publisher.schedule(workspaceId)
        return {
            "pageId": page.id,
            "status": page.status,
            "statusRevisionToken": page.status_revision_token,
            "count": len(result.created_ids),
            "createdIds": result.created_ids,
            "next": next_actions,
        }


# --- Workspace guidance configuration ----------------------------------------
@mcp.tool
async def getWorkspaceGuidance(workspaceId: str) -> dict[str, Any]:
    """Read every workspace guidance field: each declared field with its description and stored
    text (null when unset or cleared), sorted by field, plus under `undeclared` the stored text of
    any field no page type declares any longer."""
    with _guard_tool():
        return store.get_workspace_guidance(STORE.load_workspace(workspaceId))


@mcp.tool
async def setWorkspaceGuidance(workspaceId: str, field: str, text: str) -> dict[str, Any]:
    """Set the workspace's stored guidance text for a configurable guidance field.

    An unknown field is rejected, listing the ones that are declared. `text` is a single string,
    and an empty string clears the field. Once set, the text is surfaced to pages that declare the
    field while they sit at one of its statuses. Returns the workspace id, the field, and the config.
    """
    with _guard_tool():
        workspace = STORE.set_workspace_guidance(workspaceId, field, text)
        await ws_reloader.update()
        return {"workspaceId": workspace.id, "field": field,
                "guidanceConfig": dict(workspace.guidance_config)}


# --- Archiving ---------------------------------------------------------------
@mcp.tool
async def archiveWorkspace(workspaceId: str) -> dict[str, str]:
    """Archive a whole workspace - mark it archived in listings. Reversible; pages preserved."""
    with _guard_tool():
        workspace = STORE.archive_workspace(workspaceId)
        await ws_reloader.update()
        return {"id": workspace.id, "name": workspace.name, "status": workspace.status}


@mcp.tool
async def unarchiveWorkspace(workspaceId: str) -> dict[str, str]:
    """Unarchive a previously archived workspace - restore it to active. Runnable while archived."""
    with _guard_tool():
        workspace = STORE.unarchive_workspace(workspaceId)
        await ws_reloader.update()
        return {"id": workspace.id, "name": workspace.name, "status": workspace.status}


@mcp.tool
async def archivePage(workspaceId: str, pageId: str, ctx: Context) -> dict[str, Any]:
    """Archive a page - hide it (and its subtree) from default tree views. It cannot be mutated
    while archived (unarchive first). Reversible."""
    with _guard_tool():
        page = STORE.archive_page(workspaceId, pageId, agent_id=await _calling_agent(ctx))
        await ws_reloader.update()
        events_publisher.schedule(workspaceId)
        return {"id": page.id, "archived": page.archived}


@mcp.tool
async def unarchivePage(workspaceId: str, pageId: str, ctx: Context) -> dict[str, Any]:
    """Unarchive a page - restore it to default tree views. Lifecycle status is unchanged."""
    with _guard_tool():
        page = STORE.unarchive_page(workspaceId, pageId, agent_id=await _calling_agent(ctx))
        await ws_reloader.update()
        events_publisher.schedule(workspaceId)
        return {"id": page.id, "archived": page.archived}


# --- Page-tree structure -----------------------------------------------------
@mcp.tool
async def reparentPage(
    workspaceId: str, pageId: str, newParentId: str | None = None
) -> dict[str, Any]:
    """Move a page under a new parent (or to top level when newParentId is null), appended to the
    new parent's children - use reorderPage to position it. Rejects a cycle (the new parent being
    the page or one of its descendants). Sibling titles are not reserved."""
    with _guard_tool():
        page, sibling_ids = STORE.reparent_page(workspaceId, pageId, newParentId)
        await ws_reloader.update()
        return {"id": page.id, "parentId": page.parent_id, "siblingIds": sibling_ids}


@mcp.tool
async def reorderPage(
    workspaceId: str, pageId: str, toIndex: int, precedingId: str | None = None
) -> dict[str, Any]:
    """Move a page to an anchored position among its siblings, mirroring block/element reorder:
    toIndex is the resting index and precedingId is the sibling expected just before it (null for
    the front). A drifted index or a mismatched precedingId is rejected as a stale read."""
    with _guard_tool():
        page, sibling_ids = STORE.reorder_page(workspaceId, pageId, toIndex, precedingId)
        await ws_reloader.update()
        return {"id": page.id, "parentId": page.parent_id, "siblingIds": sibling_ids}


@mcp.tool
async def renamePage(workspaceId: str, pageId: str, title: str) -> dict[str, Any]:
    """Change a page's title. Sibling titles are not reserved - renaming to a title already used by
    a sibling is allowed (titles are display labels, not identifiers). Works on archived and pinned
    pages. Rejects a blank title."""
    with _guard_tool():
        page = STORE.rename_page(workspaceId, pageId, title)
        await ws_reloader.update()
        return {"id": page.id, "title": page.title}


# --- Page reference graph ----------------------------------------------------
@mcp.tool
async def link(workspaceId: str, fromId: str, toId: str, role: str, ctx: Context) -> dict[str, Any]:
    """Create a typed reference link `fromId --role--> toId`: a directed edge between two pages beyond
    the parent/child tree, listed in the source page's 'References' section. The source must be
    non-archived; the target may be archived. Rejects a self-link, an empty role, and a duplicate
    (toId, role) edge."""
    with _guard_tool():
        page, links = STORE.link_page(workspaceId, fromId, toId, role, agent_id=await _calling_agent(ctx))
        await ws_reloader.update()
        return {"id": page.id, "links": links}


@mcp.tool
async def unlink(workspaceId: str, fromId: str, toId: str, role: str) -> dict[str, Any]:
    """Remove the typed reference link `fromId --role--> toId`. Rejects a missing endpoint, an
    archived source, or an edge that isn't present."""
    with _guard_tool():
        page, links = STORE.unlink_page(workspaceId, fromId, toId, role)
        await ws_reloader.update()
        return {"id": page.id, "links": links}


# --- capture HMR reload errors to hmr_debug.log (see src/_hmr_debug.py) -------
from . import _hmr_debug  # pyright: ignore[reportUnusedImport]
