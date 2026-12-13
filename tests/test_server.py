"""Integration tests for the FastMCP server, driven end-to-end via the in-memory client.

Exercises the full path: MCP tool call -> store transaction -> pure core -> disk,
and back. The module-global STORE is repointed at a per-test temp directory.

The behavioural flows use the hand-authored fixtures (src.testtypes); only the
`listPageTypes` production-set assertion (via the `production_mode` fixture) pins to the
advertised surface a real client sees, since the fixtures are hidden from discovery.
"""

import asyncio
import json
import logging
import time

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

import src.server as server
from src.activity_log import sent_bytes
from src.activity_timeline import build_activity_timeline
from src.agent_session import AGENT_ARG, AGENT_PREFIX, UNCHECKED_TOOLS, refusal
from src.hmr_server import _build_proxy, _mount
from src.ids import new_id
from src.instructions import render_extras
from src.pagetypes._stage_guidance import PAGE_STATUS_GUIDANCE
from src.store import Store

_AGENT: dict[str, str] = {}      # the agentId the current test's mcp fixture created


@pytest.fixture
def mcp(tmp_path):
    server.STORE = Store(tmp_path)   # tools resolve STORE from the module at call time
    _AGENT["id"] = new_id(AGENT_PREFIX)
    return server.mcp


def _as_agent(name, args):
    """The arguments as an agent sends them: with its agentId, unless the tool is unchecked or the
    caller named one."""
    args = dict(args or {})
    if name not in UNCHECKED_TOOLS:
        args.setdefault(AGENT_ARG, _AGENT["id"])
    return args


def call(mcp, name, args=None):
    async def _run():
        async with Client(mcp) as client:
            result = await client.call_tool(name, _as_agent(name, args))
            return result.data

    return asyncio.run(_run())


def _raw_call(mcp, name, args):
    """A call with exactly these arguments - no agentId added."""
    async def _run():
        async with Client(mcp) as client:
            result = await client.call_tool(name, args)
            return result.data

    return asyncio.run(_run())


async def _tools(mcp):
    async with Client(mcp) as client:
        return await client.list_tools()


def _mutate(mcp, args):
    """Call mutatePageBatch presenting the page's current status_revision_token on each command - the
    ordinary caller pattern (read the token, then write against it). getPage returns the raw
    serialized page, so the token is under its snake_case key."""
    page = call(mcp, "getPage", {"workspaceId": args["workspaceId"], "pageId": args["pageId"]})
    token = page["status_revision_token"]
    stamped = {**args, "commands": [
        {**command, "args": {"statusRevisionToken": token, **(command.get("args") or {})}}
        for command in args["commands"]]}
    return call(mcp, "mutatePageBatch", stamped)


def test_end_to_end_authoring_flow(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "demo"})
    workspace_id = workspace["id"]

    page = call(mcp, "createPage",
                {"workspaceId": workspace_id, "type": "test-flow", "title": "A change"})
    page_id = page["id"]
    assert page["status"] == "draft"

    fetched = call(mcp, "getPage", {"workspaceId": workspace_id, "pageId": page_id})
    assert fetched["type"] == "test-flow"
    assert fetched["status"] == "draft"

    # Content mutation round-trips.
    _mutate(mcp, {"workspaceId": workspace_id, "pageId": page_id,
                            "commands": [{"command": "setSummary", "args": {"text": "The body."}}]})
    fetched = call(mcp, "getPage", {"workspaceId": workspace_id, "pageId": page_id})
    assert fetched["sections"]["summary"]["body"] == "The body."

    # Transition advances status and the echoed legal set updates.
    result = _mutate(mcp,
                  {"workspaceId": workspace_id, "pageId": page_id, "commands": [{"command": "open"}]})
    assert result["status"] == "open"
    # The sole `do` edge from `open` is the `close` transition, shaped edge='transition'.
    close_edge = result["next"]["do"][0]
    assert close_edge["edge"] == "transition" and close_edge["command"] == "close"

    # tree and listWorkspaces reflect reality.
    tree = call(mcp, "tree", {"workspaceId": workspace_id})
    assert tree["nodes"][0]["id"] == page_id
    assert any(w["id"] == workspace_id for w in call(mcp, "listWorkspaces"))


def test_describe_mutations_marks_availability(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "demo"})
    page = call(mcp, "createPage",
                {"workspaceId": workspace["id"], "type": "test-flow", "title": "A change"})
    mutations = call(mcp, "describeMutations", {"workspaceId": workspace["id"], "pageId": page["id"]})
    availability = {entry["name"]: entry["available"] for entry in mutations["commands"]}
    assert availability["open"] is True        # legal from draft
    assert availability["close"] is False      # not legal until open


def test_illegal_mutation_surfaces_as_tool_error(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "demo"})
    page = call(mcp, "createPage",
                {"workspaceId": workspace["id"], "type": "test-flow", "title": "A change"})
    with pytest.raises(ToolError):
        _mutate(mcp,
             {"workspaceId": workspace["id"], "pageId": page["id"], "commands": [{"command": "reopen"}]})  # illegal from draft


def test_lifecycle_transition_blocked_until_required_fields(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "demo"})
    wid = workspace["id"]
    page = call(mcp, "createPage", {"workspaceId": wid, "type": "test-lifecycle", "title": "Dark mode"})
    pid = page["id"]
    assert page["status"] == "draft"

    child_id = page["children"][0]["id"]

    # beginPlanning requires a summary - describeMutations advertises it as unavailable,
    # and the tool call is rejected.
    mutations = call(mcp, "describeMutations", {"workspaceId": wid, "pageId": pid})
    availability = {entry["name"]: entry["available"] for entry in mutations["commands"]}
    assert availability["beginPlanning"] is False
    with pytest.raises(ToolError):
        _mutate(mcp, {"workspaceId": wid, "pageId": pid, "commands": [{"command": "beginPlanning"}]})

    # Once the summary is set, the transition is legal and advances the status.
    _mutate(mcp, {"workspaceId": wid, "pageId": pid,
                            "commands": [{"command": "setSummary", "args": {"text": "A dark theme."}}]})
    result = _mutate(mcp, {"workspaceId": wid, "pageId": pid, "commands": [{"command": "beginPlanning"}]})
    assert result["status"] == "planning"
    # The next transition is itself gated: beginImplementation needs a part first, so it is not yet a
    # `do` edge (each `do` edge carries a `commands` array).
    assert "beginImplementation" not in {edge["command"] for edge in result["next"]["do"]}
    # beginImplementation also carries a page-status guard on the pinned child (it must be `ready`).
    # The child's own markReady is parent-gated, so it only becomes possible now that we are in
    # `planning`; ready it here so the rest of this test isolates the required-content gates.
    _mutate(mcp, {"workspaceId": wid, "pageId": child_id, "commands": [
        {"command": "addStep", "args": {"text": "build"}}, {"command": "markReady"}]})
    _mutate(mcp, {"workspaceId": wid, "pageId": pid,
                            "commands": [{"command": "addPart", "args": {"name": "Renderer"}}]})
    result = _mutate(mcp, {"workspaceId": wid, "pageId": pid, "commands": [{"command": "beginImplementation"}]})
    assert result["status"] == "building"


def test_batch_and_next_actions_via_server(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "demo"})
    wid = workspace["id"]
    page = call(mcp, "createPage", {"workspaceId": wid, "type": "test-lifecycle", "title": "F"})
    result = _mutate(mcp, {"workspaceId": wid, "pageId": page["id"], "commands": [
        {"command": "setSummary", "args": {"text": "S"}},
        {"command": "addPart", "args": {"name": "P"}},
        {"command": "beginPlanning"},
    ]})
    assert result["status"] == "planning" and result["count"] == 3
    # Ready the pinned child so beginImplementation clears its page-status guard and stays a `do` edge.
    # The parent is in `planning`, which is what unlocks the child's parent-gated markReady.
    child_id = page["children"][0]["id"]
    _mutate(mcp, {"workspaceId": wid, "pageId": child_id, "commands": [
        {"command": "addStep", "args": {"text": "build"}}, {"command": "markReady"}]})
    actions = call(mcp, "nextActions", {"workspaceId": wid})
    # agent edge from `planning`; every `do` edge carries a `commands` array (singular `command` is gone)
    assert "beginImplementation" in {edge["command"] for edge in actions["do"]}


def test_echoed_next_carries_the_required_fields_setters(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    # createPage echoes `next`: a fresh draft feature surfaces its required field's setter
    # (setSummary).
    created = call(mcp, "createPage", {"workspaceId": wid, "type": "test-lifecycle", "title": "F"})
    assert "setSummary" in {edge["command"] for edge in created["next"]["do"]}
    # mutatePageBatch echoes the same rollup: after advancing to `planning`, the setter of the
    # field planning requires (addPart) shows and draft's setSummary drops out.
    result = _mutate(mcp, {"workspaceId": wid, "pageId": created["id"], "commands": [
        {"command": "setSummary", "args": {"text": "S"}},
        {"command": "beginPlanning"},
    ]})
    planning_do = {edge["command"] for edge in result["next"]["do"]}
    assert "addPart" in planning_do and "setSummary" not in planning_do


def test_a_written_field_leaves_do_and_next_actions_offers_it_under_available(mcp):
    """Once a required field is written its setter leaves `do`: mutatePageBatch's trimmed echo
    carries it in neither list, and nextActions - used to resume work - offers it under
    `available` with its instruction."""
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    created = call(mcp, "createPage", {"workspaceId": wid, "type": "test-lifecycle", "title": "F"})
    assert next(e for e in created["next"]["do"] if e["command"] == "setSummary")["instruction"]
    result = _mutate(mcp, {"workspaceId": wid, "pageId": created["id"], "commands": [
        {"command": "setSummary", "args": {"text": "S"}}]})
    assert "setSummary" not in {e["command"] for e in result["next"]["do"]}
    assert "available" not in result["next"]
    actions = call(mcp, "nextActions", {"workspaceId": wid, "pageId": created["id"]})
    assert "setSummary" not in {e["command"] for e in actions["do"]}
    offered = next(e for e in actions["available"] if e["command"] == "setSummary")
    assert offered["edge"] == "field" and offered["instruction"]


def test_archive_page_via_server(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "demo"})
    wid = workspace["id"]
    page = call(mcp, "createPage", {"workspaceId": wid, "type": "test-fields", "title": "A"})
    call(mcp, "archivePage", {"workspaceId": wid, "pageId": page["id"]})
    assert call(mcp, "tree", {"workspaceId": wid})["nodes"] == []
    # The tool has no archived escape hatch: `includeArchived` is not a parameter, so FastMCP
    # rejects it on argument validation rather than quietly ignoring it. An archived page is
    # still reachable by id through `getPage`, and through the web UI's ?archived=true view, which
    # lists store.archive_tree.
    with pytest.raises(ToolError):
        call(mcp, "tree", {"workspaceId": wid, "includeArchived": True})
    assert call(mcp, "getPage", {"workspaceId": wid, "pageId": page["id"]})["archived"] is True
    with pytest.raises(ToolError):
        _mutate(mcp, {"workspaceId": wid, "pageId": page["id"],
                                "commands": [{"command": "setBody", "args": {"text": "x"}}]})
    call(mcp, "unarchivePage", {"workspaceId": wid, "pageId": page["id"]})
    assert len(call(mcp, "tree", {"workspaceId": wid})["nodes"]) == 1


def test_reparent_and_reorder_via_server(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    a = call(mcp, "createPage", {"workspaceId": wid, "type": "test-fields", "title": "A"})["id"]
    b = call(mcp, "createPage", {"workspaceId": wid, "type": "test-fields", "title": "B"})["id"]
    child = call(mcp, "createPage",
                 {"workspaceId": wid, "type": "test-flow", "title": "C", "parentId": a})["id"]

    # reparent C from A to B
    res = call(mcp, "reparentPage", {"workspaceId": wid, "pageId": child, "newParentId": b})
    assert res["parentId"] == b and res["siblingIds"] == [child]
    nodes = {n["id"]: n for n in call(mcp, "tree", {"workspaceId": wid})["nodes"]}
    assert nodes[a]["children"] == [] and nodes[b]["children"][0]["id"] == child

    # reorder top-level: move A to after B -> [B, A]
    res = call(mcp, "reorderPage", {"workspaceId": wid, "pageId": a, "toIndex": 1, "precedingId": b})
    assert res["siblingIds"] == [b, a]
    assert [n["id"] for n in call(mcp, "tree", {"workspaceId": wid})["nodes"]] == [b, a]

    # a cycle and a stale reorder both surface as ToolErrors
    with pytest.raises(ToolError):
        call(mcp, "reparentPage", {"workspaceId": wid, "pageId": a, "newParentId": a})
    with pytest.raises(ToolError):
        call(mcp, "reorderPage", {"workspaceId": wid, "pageId": a, "toIndex": 0, "precedingId": b})


def test_rename_page_via_server(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    a = call(mcp, "createPage", {"workspaceId": wid, "type": "test-fields", "title": "A"})["id"]
    b = call(mcp, "createPage", {"workspaceId": wid, "type": "test-fields", "title": "B"})["id"]

    res = call(mcp, "renamePage", {"workspaceId": wid, "pageId": a, "title": "Renamed"})
    assert res == {"id": a, "title": "Renamed"}
    assert call(mcp, "getPage", {"workspaceId": wid, "pageId": a})["title"] == "Renamed"

    # Sibling titles are NOT reserved: renaming B to A's title succeeds (no ToolError).
    call(mcp, "renamePage", {"workspaceId": wid, "pageId": b, "title": "Renamed"})
    titles = [n["title"] for n in call(mcp, "tree", {"workspaceId": wid})["nodes"]]
    assert titles == ["Renamed", "Renamed"]


def test_add_link_via_server(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    a = call(mcp, "createPage", {"workspaceId": wid, "type": "test-fields", "title": "A"})["id"]
    b = call(mcp, "createPage", {"workspaceId": wid, "type": "test-flow", "title": "B"})["id"]

    # addLink is offered on the page's OWN command surface - not only via the separate `link` tool.
    mutations = call(mcp, "describeMutations", {"workspaceId": wid, "pageId": a})
    assert "addLink" in {entry["name"] for entry in mutations["commands"]}

    _mutate(mcp, {"workspaceId": wid, "pageId": a,
                                  "commands": [{"command": "addLink",
                                                "args": {"toId": b, "role": "depends-on"}}]})
    assert call(mcp, "getPage", {"workspaceId": wid, "pageId": a})["links"] == [{"to": b, "role": "depends-on"}]
    # It obeys the same rules as the link tool: a duplicate edge is rejected.
    with pytest.raises(ToolError):
        _mutate(mcp, {"workspaceId": wid, "pageId": a,
                                      "commands": [{"command": "addLink",
                                                    "args": {"toId": b, "role": "depends-on"}}]})


def test_lifecycle_auto_children_via_server(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "demo"})
    page = call(mcp, "createPage",
                {"workspaceId": workspace["id"], "type": "test-lifecycle", "title": "Dark mode"})
    assert {child["type"] for child in page["children"]} == {"test-child"}
    tree = call(mcp, "tree", {"workspaceId": workspace["id"]})
    assert len(tree["nodes"][0]["children"]) == 1


def test_flow_close_flow(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "demo"})
    page = call(mcp, "createPage",
                {"workspaceId": workspace["id"], "type": "test-flow", "title": "Crash"})
    pid = page["id"]
    _mutate(mcp, {"workspaceId": workspace["id"], "pageId": pid, "commands": [{"command": "open"}]})
    result = _mutate(mcp, {"workspaceId": workspace["id"], "pageId": pid,
                                     "commands": [{"command": "close", "args": {"sha": "abc", "message": "fixed"}}]})
    assert result["status"] == "closed"
    assert result["createdIds"][0] is not None
    fetched = call(mcp, "getPage", {"workspaceId": workspace["id"], "pageId": pid})
    assert fetched["sections"]["resolution"]["commits"][0]["sha"] == "abc"


# --- stage guidance carried inside `next` ------------------------------------
# test-flow guides `open` only; test-lifecycle guides its initial `draft`; its pinned test-child
# guides only `ready`.
FLOW_OPEN_GUIDANCE = ("open - the work is under way.\n"
                      "Record a commit with close when it is finished.")
LIFECYCLE_DRAFT_GUIDANCE = "draft - write the summary and the parts, then begin planning."
CHILD_READY_GUIDANCE = ("ready - the steps and checks are set. Mark each step done and "
                        "each check passed as the build makes it true.")


def _flow_page(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "guidance"})
    page = call(mcp, "createPage",
                {"workspaceId": workspace["id"], "type": "test-flow", "title": "A change"})
    return workspace["id"], page["id"]


def test_mutate_page_batch_carries_guidance_inside_next_on_a_transition(mcp):
    workspace_id, page_id = _flow_page(mcp)
    result = _mutate(mcp,
                  {"workspaceId": workspace_id, "pageId": page_id,
                   "commands": [{"command": "open"}]})
    assert result["status"] == "open"
    assert result["next"]["guidance"] == PAGE_STATUS_GUIDANCE + FLOW_OPEN_GUIDANCE


def test_mutate_page_batch_omits_guidance_on_a_content_only_write(mcp):
    """A write carries the stage text only when it moved the page to a new status, and nextActions
    always does, for an agent resuming work."""
    workspace_id, page_id = _flow_page(mcp)
    _mutate(mcp, {"workspaceId": workspace_id, "pageId": page_id,
                  "commands": [{"command": "open"}]})
    result = _mutate(mcp,
                  {"workspaceId": workspace_id, "pageId": page_id,
                   "commands": [{"command": "setSummary", "args": {"text": "x"}}]})
    assert "guidance" not in result["next"]
    actions = call(mcp, "nextActions", {"workspaceId": workspace_id, "pageId": page_id})
    assert actions["guidance"] == PAGE_STATUS_GUIDANCE + FLOW_OPEN_GUIDANCE


def test_mutate_page_batch_carries_available_on_a_transition_only(mcp):
    workspace_id, page_id = _flow_page(mcp)
    opened = _mutate(mcp, {"workspaceId": workspace_id, "pageId": page_id,
                           "commands": [{"command": "open"}]})
    assert "available" in opened["next"]
    written = _mutate(mcp, {"workspaceId": workspace_id, "pageId": page_id,
                            "commands": [{"command": "setSummary", "args": {"text": "x"}}]})
    assert "available" not in written["next"]
    assert "available" in call(mcp, "nextActions", {"workspaceId": workspace_id, "pageId": page_id})


def test_create_page_carries_available(mcp):
    workspace = call(mcp, "createWorkspace", {"name": "available"})
    page = call(mcp, "createPage", {"workspaceId": workspace["id"], "type": "test-flow", "title": "A"})
    assert "available" in page["next"]


def test_mutate_page_batch_carries_guidance_when_content_precedes_the_transition(mcp):
    workspace_id, page_id = _flow_page(mcp)
    result = _mutate(mcp, {"workspaceId": workspace_id, "pageId": page_id, "commands": [
        {"command": "setSummary", "args": {"text": "x"}}, {"command": "open"}]})
    assert result["next"]["guidance"] == PAGE_STATUS_GUIDANCE + FLOW_OPEN_GUIDANCE


def test_mutate_page_batch_transition_into_an_unguided_status_has_no_guidance(mcp):
    workspace_id, page_id = _flow_page(mcp)
    _mutate(mcp, {"workspaceId": workspace_id, "pageId": page_id,
                  "commands": [{"command": "open"}]})
    result = _mutate(mcp, {"workspaceId": workspace_id, "pageId": page_id, "commands": [
        {"command": "close", "args": {"sha": "abc", "message": "done"}}]})
    assert result["status"] == "closed" and "guidance" not in result["next"]


def test_two_transitions_in_one_batch_are_rejected(mcp):
    # A transition regenerates the status revision, so a second transition in the same batch carries
    # a now-stale token and the whole batch aborts - at most one transition per batch, at its end.
    workspace_id, page_id = _flow_page(mcp)
    with pytest.raises(ToolError, match="command 1"):
        _mutate(mcp,
               {"workspaceId": workspace_id, "pageId": page_id,
                "commands": [{"command": "open"},
                             {"command": "close", "args": {"sha": "abc", "message": "done"}}]})
    # All-or-nothing: nothing committed, so the page is still in draft.
    assert call(mcp, "getPage", {"workspaceId": workspace_id, "pageId": page_id})["status"] == "draft"


def test_a_parent_create_carries_its_own_initial_guidance_and_none_of_its_pinned_childs(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "guidance"})["id"]
    parent = call(mcp, "createPage",
                  {"workspaceId": workspace_id, "type": "test-lifecycle", "title": "Parent"})
    assert parent["children"]                                   # the pinned child was created
    # `next` guides the focused page only: the parent's initial status, never the child's.
    assert parent["next"]["guidance"] == PAGE_STATUS_GUIDANCE + LIFECYCLE_DRAFT_GUIDANCE
    assert all("guidance" not in entry for entry in parent["children"])
    assert CHILD_READY_GUIDANCE not in json.dumps(parent)


def test_a_parent_waiting_on_its_child_never_carries_the_childs_guidance(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "guidance"})["id"]
    parent = call(mcp, "createPage",
                  {"workspaceId": workspace_id, "type": "test-lifecycle", "title": "Parent"})
    parent_id, child_id = parent["id"], parent["children"][0]["id"]
    _mutate(mcp, {"workspaceId": workspace_id, "pageId": parent_id, "commands": [
        {"command": "setSummary", "args": {"text": "S"}},
        {"command": "addPart", "args": {"name": "P"}},
        {"command": "beginPlanning"}]})

    # In planning the parent waits on its child: beginImplementation needs test-child ready.
    waiting = call(mcp, "nextActions", {"workspaceId": workspace_id, "pageId": parent_id})
    assert any(edge["command"] == "beginImplementation" for edge in waiting["blocked"])
    assert "guidance" not in waiting                             # planning is unguided
    assert CHILD_READY_GUIDANCE not in json.dumps(waiting)

    # The child's guidance arrives on the child's own transition.
    ready = _mutate(mcp, {"workspaceId": workspace_id, "pageId": child_id, "commands": [
        {"command": "addStep", "args": {"text": "build"}}, {"command": "markReady"}]})
    assert ready["status"] == "ready"
    assert ready["next"]["guidance"] == PAGE_STATUS_GUIDANCE + CHILD_READY_GUIDANCE

    # And the parent still does not borrow it.
    after = call(mcp, "nextActions", {"workspaceId": workspace_id, "pageId": parent_id})
    assert "guidance" not in after
    assert CHILD_READY_GUIDANCE not in json.dumps(after)


def test_status_revision_surfaced_and_echoed_via_server(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    created = call(mcp, "createPage", {"workspaceId": wid, "type": "test-flow", "title": "A"})
    token = created["statusRevisionToken"]                         # createPage echoes the new token
    assert isinstance(token, str) and len(token) == 6 and token.isdigit()
    # getPage surfaces it under the raw serialized (snake_case) key.
    assert call(mcp, "getPage", {"workspaceId": wid, "pageId": created["id"]})["status_revision_token"] == token
    # A content write echoes the (unchanged) token; a transition echoes a fresh one.
    result = _mutate(mcp, {"workspaceId": wid, "pageId": created["id"],
                          "commands": [{"command": "setSummary", "args": {"text": "s"}}]})
    assert result["statusRevisionToken"] == token
    opened = _mutate(mcp, {"workspaceId": wid, "pageId": created["id"], "commands": [{"command": "open"}]})
    assert opened["status"] == "open" and opened["statusRevisionToken"] != token
    # A wrong token surfaces as a ToolError rather than mutating.
    with pytest.raises(ToolError, match="does not match"):
        call(mcp, "mutatePageBatch", {"workspaceId": wid, "pageId": created["id"],
                                      "commands": [{"command": "close",
                                                    "args": {"statusRevisionToken": "nope", "sha": "a", "message": "m"}}]})


# --- Failed tool calls on the console ----------------------------------------
# A failed call is told to its caller and logged once with the same reason. The dev server serves
# this server behind a proxy.

def _console_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == "uvicorn.error"]


EMPTY_BATCH = {"workspaceId": "ws:none", "pageId": "p", "commands": []}
EMPTY_BATCH_LINE = "[MCP] mutatePageBatch failed: mutatePageBatch requires at least one command."


def test_a_failed_tool_call_is_logged_once_with_its_reason(mcp, caplog, fastmcp_lines):
    with caplog.at_level(logging.INFO, logger="uvicorn.error"), pytest.raises(ToolError):
        call(mcp, "mutatePageBatch", EMPTY_BATCH)
    assert _console_lines(caplog) == [EMPTY_BATCH_LINE]
    assert fastmcp_lines == []


def test_a_failed_tool_call_through_the_dev_proxy_is_logged_once_with_its_reason(
        mcp, caplog, fastmcp_lines):
    proxy = _build_proxy(lambda: mcp, mcp)
    _ = _mount(proxy, mcp)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"), pytest.raises(ToolError):
        call(proxy, "mutatePageBatch", EMPTY_BATCH)
    assert _console_lines(caplog) == [EMPTY_BATCH_LINE]
    assert fastmcp_lines == []


def test_a_refused_call_through_the_dev_proxy_is_logged_once_with_its_reason(
        mcp, caplog, fastmcp_lines, failed_reload):
    proxy = _build_proxy(lambda: mcp, mcp)
    _ = _mount(proxy, mcp)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"), pytest.raises(ToolError):
        call(proxy, "listWorkspaces")
    lines = _console_lines(caplog)
    assert len(lines) == 1 and lines[0].startswith("[MCP] listWorkspaces failed: The last hot reload failed")
    assert fastmcp_lines == []


def test_the_dev_proxy_lists_the_agent_id_and_checks_it(mcp):
    proxy = _build_proxy(lambda: mcp, mcp)
    _ = _mount(proxy, mcp)
    tools = {tool.name: tool for tool in asyncio.run(_tools(proxy))}
    assert "agentId" in tools["tree"].input_schema["required"]
    assert "agentId" not in tools["createSession"].input_schema.get("properties", {})
    workspace_id = call(proxy, "createWorkspace", {"name": "demo"})["id"]
    call(proxy, "tree", {"workspaceId": workspace_id})
    assert [entry["agentId"] for entry in server.STORE.read_activity(workspace_id)] == [_AGENT["id"]]
    with pytest.raises(ToolError, match="This call needs your agentId"):
        _raw_call(proxy, "tree", {"workspaceId": workspace_id})


def test_a_write_on_a_full_disk_is_told_to_the_caller_and_logged_once_without_a_traceback(
        mcp, caplog, fastmcp_lines, disk_full):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    pid = call(mcp, "createPage", {"workspaceId": wid, "type": "test-fields", "title": "P"})["id"]
    disk_full()
    with caplog.at_level(logging.INFO, logger="uvicorn.error"), pytest.raises(ToolError) as raised:
        _mutate(mcp, {"workspaceId": wid, "pageId": pid, "commands": [{"command": "setBody", "args": {"text": "x"}}]})
    reason = str(raised.value)
    assert reason.startswith(f"Could not save workspace '{wid}' to ")
    assert reason.endswith(": No space left on device. Nothing was saved. Free some disk space and retry.")
    assert _console_lines(caplog) == [f"[MCP] mutatePageBatch failed: {reason}"]
    assert fastmcp_lines == []


# --- Declaration quarantine --------------------------------------------------
# The gate is asked per call rather than at load. These drive it through the real tool path.

def test_tool_calls_are_refused_while_a_page_type_declaration_is_invalid(mcp, invalid_declarations):
    # A describe answered from an invalid declaration contradicts itself, listing the fields that
    # survived while the command list still advertises a setter for the deleted one.
    with pytest.raises(ToolError, match="page-type declarations"):
        call(mcp, "describePageType", {"type": "xtest-orphan-setter"})


def test_a_write_cannot_reach_disk_while_a_page_type_declaration_is_invalid(mcp, invalid_declarations):
    # An orphaned setter's write is durable and readable back, yet never rendered, since the
    # renderer iterates the spec. Refusing the call is what stops it, so writes are gated too.
    with pytest.raises(ToolError, match="page-type declarations"):
        call(mcp, "createWorkspace", {"name": "demo"})


def test_the_refusal_names_the_declaration_error(mcp, invalid_declarations):
    # The caller here is an agent, which never sees the dev console, so the refusal has to carry
    # the reason itself.
    with pytest.raises(ToolError, match="setPlatform"):
        call(mcp, "listWorkspaces")


def test_the_refusal_points_at_the_running_servers_reload_log(mcp, invalid_declarations):
    # The message names the errors but carries no traceback, so it has to say where one is. The
    # caller is usually in a different checkout than the server, hence absolute and server-resolved.
    from src._hmr_debug import LOG_PATH
    with pytest.raises(ToolError, match="hmr_debug.log"):
        call(mcp, "listWorkspaces")
    try:
        call(mcp, "listWorkspaces")
    except ToolError as exc:
        assert str(LOG_PATH) in str(exc)
        assert LOG_PATH.is_absolute()


def test_tool_calls_run_normally_once_the_declarations_validate(mcp):
    # No lingering quarantine: the gate is a live question, so a valid registry answers as usual.
    assert call(mcp, "listWorkspaces") == []


# A failed hot reload rolls back to the last good build, whose registry validates, so the same gate
# also asks whether the last reload failed.
def test_tool_calls_are_refused_after_a_failed_reload(mcp, failed_reload):
    with pytest.raises(ToolError, match="last hot reload failed"):
        call(mcp, "listWorkspaces")


def test_the_reload_refusal_names_the_error_and_the_reload_log(mcp, failed_reload):
    from src._hmr_debug import LOG_PATH
    with pytest.raises(ToolError) as refused:
        call(mcp, "createWorkspace", {"name": "demo"})
    assert "DECOMPOSITION" in str(refused.value)
    assert str(LOG_PATH) in str(refused.value)


def test_tool_calls_run_again_once_a_reload_succeeds(mcp, failed_reload):
    from src.live_sockets import set_reload_failure
    set_reload_failure(None)
    assert call(mcp, "listWorkspaces") == []


# --- describePageType requires a type ----------------------------------------
def _demo_workspace(mcp) -> str:
    return call(mcp, "createWorkspace", {"name": "demo"})["id"]


def test_describe_page_type_requires_a_type(mcp):
    # The type argument is required; a call without it is rejected rather than treated as a listing.
    with pytest.raises(ToolError):
        call(mcp, "describePageType", {"workspaceId": _demo_workspace(mcp)})


def test_describe_page_type_unknown_type_lists_registered(mcp):
    with pytest.raises(ToolError, match="Unknown page type"):
        call(mcp, "describePageType", {"workspaceId": _demo_workspace(mcp), "type": "nope"})


def test_describe_page_type_valid_type_returns_schema(mcp):
    described = call(mcp, "describePageType", {"workspaceId": _demo_workspace(mcp), "type": "test-flow"})
    assert described["tag"] == "test-flow"
    assert "fsm" in described and "sections" in described and "commands" in described


# --- listPageTypes -----------------------------------------------------------
def test_list_page_types_returns_registered_fixtures(mcp):
    result = call(mcp, "listPageTypes", {"workspaceId": _demo_workspace(mcp)})
    assert "test-flow" in result["types"]


def test_list_page_types_returns_production_types_in_production_mode(mcp, production_mode):
    result = call(mcp, "listPageTypes", {"workspaceId": _demo_workspace(mcp)})
    assert "feature-brief" in result["types"]


# --- the page-type reads are workspace calls ----------------------------------
def test_page_type_reads_are_recorded_in_the_workspace_they_name(mcp):
    workspace_id = _demo_workspace(mcp)
    call(mcp, "listPageTypes", {"workspaceId": workspace_id})
    call(mcp, "describePageType", {"workspaceId": workspace_id, "type": "test-flow"})
    entries = server.STORE.read_activity(workspace_id)
    assert [(entry["tool"], entry["pageId"], entry["write"], entry["agentId"]) for entry in entries] == [
        ("listPageTypes", None, False, _AGENT["id"]), ("describePageType", None, False, _AGENT["id"])]


@pytest.mark.parametrize("name, args", [("listPageTypes", {}), ("describePageType", {"type": "test-flow"})])
def test_page_type_reads_refuse_an_unknown_workspace_and_leave_no_log(mcp, name, args):
    with pytest.raises(ToolError, match="Workspace 'ws:nope' not found"):
        call(mcp, name, {"workspaceId": "ws:nope", **args})
    assert not server.STORE.activity_path("ws:nope").exists()


# --- instructions projects the request schemas and guidance setup ------------
def test_instructions_say_to_create_a_session_and_list_its_schema(mcp):
    text = call(mcp, "instructions")
    assert "**Create a session first:** call `createSession`" in text
    assert text.index("Create a session first") < text.index("**Find**")
    assert '"name": "createSession"' in text


def test_the_listed_schemas_carry_the_agent_id_but_create_sessions_does_not(mcp):
    text = call(mcp, "instructions")
    schemas = json.loads(text.split("```json\n", 1)[1].split("\n```", 1)[0])
    by_name = {entry["name"]: entry["input_schema"] for entry in schemas}
    assert "agentId" in by_name["mutatePageBatch"]["required"]
    assert "agentId" not in by_name["createSession"].get("properties", {})


def test_instructions_lists_named_request_tool_schemas(mcp):
    text = call(mcp, "instructions")
    assert "## Request tool schemas" in text
    # Tools the prose names carry a schema entry...
    assert '"name": "mutatePageBatch"' in text
    assert '"name": "createPage"' in text
    assert '"name": "extras"' in text
    # ...while unnamed tools and the two non-advertised tools do not.
    assert '"name": "getPage"' not in text
    assert '"name": "listPageTypes"' not in text
    assert '"name": "instructions"' not in text


def test_extras_serves_the_extra_page_types_text(mcp):
    assert call(mcp, "extras") == render_extras()


def test_instructions_lists_workspace_guidance_setup(mcp):
    text = call(mcp, "instructions")
    assert "## Workspace guidance setup" in text
    assert "setWorkspaceGuidance" in text
    assert "buildTool" in text          # a fixture guidance field, in test mode
    assert '"name": "getWorkspaceGuidance"' in text   # named in the guidance section, so its schema is listed


# --- writes that log lifecycle events ask for a Timeline page publish --------
def test_mcp_writes_that_log_events_ask_for_a_timeline_publish_of_their_workspace(mcp, monkeypatch):
    asked = []
    monkeypatch.setattr(server.events_publisher, "schedule", asked.append)
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    page_id = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-flow", "title": "A change"})["id"]
    _mutate(mcp, {"workspaceId": workspace_id, "pageId": page_id, "commands": [{"command": "open"}]})
    call(mcp, "archivePage", {"workspaceId": workspace_id, "pageId": page_id})
    call(mcp, "unarchivePage", {"workspaceId": workspace_id, "pageId": page_id})
    assert asked == [workspace_id] * 4


def test_an_mcp_write_updates_open_tabs_in_place_and_never_reloads_them(mcp, monkeypatch):
    sent = []

    async def record_update():
        sent.append("update")

    async def record_reload():
        sent.append("reload")

    monkeypatch.setattr(server.ws_reloader, "update", record_update)
    monkeypatch.setattr(server.ws_reloader, "reload", record_reload)
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-fields", "title": "A page"})
    assert sent == ["update", "update"]


def _call_result(mcp, name, args):
    async def _run():
        async with Client(mcp) as client:
            return await client.call_tool(name, _as_agent(name, args))
    return asyncio.run(_run())


def test_every_call_naming_a_workspace_is_recorded_with_its_bytes_but_create_page(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]        # names no workspace
    page_id = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-flow", "title": "A change"})["id"]
    result = _call_result(mcp, "getPage", {"workspaceId": workspace_id, "pageId": page_id})
    call(mcp, "tree", {"workspaceId": workspace_id})
    rename_args = {"workspaceId": workspace_id, "pageId": page_id, "title": "Renamed"}
    call(mcp, "renamePage", rename_args)
    entries = server.STORE.read_activity(workspace_id)
    assert [(entry["tool"], entry["pageId"], entry["write"]) for entry in entries] == [
        ("getPage", page_id, False), ("tree", None, False), ("renamePage", page_id, True)]
    assert entries[0]["bytes"] == sum(len(block.text.encode("utf-8")) for block in result.content)
    assert entries[2]["bytes"] == sent_bytes(rename_args)        # the agentId sent with it is not counted
    assert all(entry["agentId"] == _AGENT["id"] for entry in entries)


# --- Agent sessions ------------------------------------------------------------
def test_create_session_hands_out_a_new_well_formed_agent_id(mcp):
    first = call(mcp, "createSession")["agentId"]
    second = call(mcp, "createSession")["agentId"]
    assert first != second and refusal(first) is None and refusal(second) is None


def test_every_tool_but_instructions_and_create_session_lists_a_required_agent_id(mcp):
    for tool in asyncio.run(_tools(mcp)):
        takes = "agentId" in tool.input_schema.get("properties", {})
        assert takes == (tool.name not in UNCHECKED_TOOLS), tool.name
        if takes:
            assert "agentId" in tool.input_schema["required"], tool.name


def test_a_call_without_an_agent_id_is_refused_runs_nothing_and_records_nothing(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    with pytest.raises(ToolError, match="This call needs your agentId"):
        _raw_call(mcp, "renamePage", {"workspaceId": workspace_id, "pageId": "x", "title": "T"})
    with pytest.raises(ToolError, match="This call needs your agentId"):
        _raw_call(mcp, "listWorkspaces", {})
    assert server.STORE.read_activity(workspace_id) == []


def test_a_malformed_agent_id_is_refused_by_name(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    with pytest.raises(ToolError, match="agentId 'agent:nope' is not one createSession hands out"):
        _raw_call(mcp, "tree", {"workspaceId": workspace_id, "agentId": "agent:nope"})
    assert server.STORE.read_activity(workspace_id) == []


def test_a_well_formed_agent_id_is_accepted_without_a_record_of_it(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    _ = _raw_call(mcp, "tree", {"workspaceId": workspace_id, "agentId": "agent:mxbr1a2b-3c4d5e"})
    assert [entry["agentId"] for entry in server.STORE.read_activity(workspace_id)] == ["agent:mxbr1a2b-3c4d5e"]


def test_instructions_and_create_session_need_no_agent_id_and_ignore_one(mcp):
    assert "## Request tool schemas" in _raw_call(mcp, "instructions", {})
    assert "## Request tool schemas" in _raw_call(mcp, "instructions", {"agentId": _AGENT["id"]})
    assert _raw_call(mcp, "createSession", {"agentId": "agent:whatever"})["agentId"].startswith("agent:")


def test_a_refused_call_is_logged_once_with_its_reason(mcp, caplog, fastmcp_lines):
    with caplog.at_level(logging.INFO, logger="uvicorn.error"), pytest.raises(ToolError):
        _raw_call(mcp, "listWorkspaces", {})
    lines = _console_lines(caplog)
    assert len(lines) == 1 and lines[0].startswith("[MCP] listWorkspaces failed: This call needs your agentId")
    assert fastmcp_lines == []


def test_each_call_is_recorded_with_its_caller_and_two_agents_are_told_apart(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    other = call(mcp, "createSession")["agentId"]
    call(mcp, "tree", {"workspaceId": workspace_id})
    call(mcp, "tree", {"workspaceId": workspace_id, "agentId": other})
    assert [entry["agentId"] for entry in server.STORE.read_activity(workspace_id)] == [_AGENT["id"], other]


def test_a_write_stamps_its_caller_on_its_link_and_lifecycle_events(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    a = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-flow", "title": "A"})["id"]
    b = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-flow", "title": "B"})["id"]
    call(mcp, "link", {"workspaceId": workspace_id, "fromId": a, "toId": b, "role": "relates-to"})
    assert {event["agentId"] for event in server.STORE.read_events(workspace_id)} == {_AGENT["id"]}
    assert {entry["agentId"] for entry in server.STORE.read_activity(workspace_id)} == {_AGENT["id"]}


def test_archiving_and_a_batch_through_mcp_stamp_the_caller(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    a = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-flow", "title": "A"})["id"]
    b = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-flow", "title": "B"})["id"]
    _mutate(mcp, {"workspaceId": workspace_id, "pageId": a,
                  "commands": [{"command": "addLink", "args": {"toId": b, "role": "relates-to"}}]})
    call(mcp, "archivePage", {"workspaceId": workspace_id, "pageId": b})
    call(mcp, "unarchivePage", {"workspaceId": workspace_id, "pageId": b})
    events = server.STORE.read_events(workspace_id)
    assert [event["event"] for event in events] == ["created", "created", "archived", "unarchived"]
    assert {event["agentId"] for event in events} == {_AGENT["id"]}
    [link] = [entry for entry in server.STORE.read_activity(workspace_id) if entry["kind"] == "link"]
    assert link["agentId"] == _AGENT["id"]


def test_a_call_comes_before_what_it_wrote_and_the_status_it_moved_comes_last(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    target = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-fields", "title": "Target"})
    page = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-flow", "title": "A change"})
    token = page["statusRevisionToken"]
    call(mcp, "mutatePageBatch", {"workspaceId": workspace_id, "pageId": page["id"], "commands": [
        {"command": "addLink", "args": {"statusRevisionToken": token, "toId": target["id"], "role": "relates-to"}},
        {"command": "open", "args": {"statusRevisionToken": token}}]})
    call(mcp, "archivePage", {"workspaceId": workspace_id, "pageId": page["id"]})
    store = server.STORE
    [line] = build_activity_timeline(store.read_activity(workspace_id), store.read_events(workspace_id),
                                     store.load_workspace(workspace_id), page["id"], time.time())["lines"]
    assert [(mark["kind"], mark.get("tool") or mark.get("role") or mark["status"]) for mark in line["marks"]] == [
        ("status", "draft"),
        ("call", "mutatePageBatch"), ("link", "relates-to"), ("status", "open"),
        ("call", "archivePage"), ("archived", "open")]


def test_a_failed_call_records_nothing(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    with pytest.raises(ToolError):
        call(mcp, "getPage", {"workspaceId": workspace_id, "pageId": "test-flow:nope"})
    assert server.STORE.read_activity(workspace_id) == []


def test_a_rejected_batch_records_neither_the_call_nor_anything_it_would_have_written(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    target = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-fields", "title": "Target"})
    page = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-flow", "title": "A change"})
    stamp = {"statusRevisionToken": page["statusRevisionToken"]}
    link = {"command": "addLink", "args": stamp | {"toId": target["id"], "role": "relates-to"}}
    created = server.STORE.read_events(workspace_id)
    for commands in ([link, {"command": "reopen", "args": stamp}],       # an illegal transition after a legal link
                     [{"command": "open", "args": stamp}, link],         # a command on the token the transition made stale
                     "not a list"):                                      # refused before the tool runs
        with pytest.raises(ToolError):
            call(mcp, "mutatePageBatch", {"workspaceId": workspace_id, "pageId": page["id"], "commands": commands})
    assert server.STORE.read_activity(workspace_id) == []
    assert server.STORE.read_events(workspace_id) == created


def test_a_call_refused_by_the_quarantine_records_nothing(mcp, invalid_declarations):
    workspace = server.STORE.create_workspace("demo")
    with pytest.raises(ToolError):
        call(mcp, "tree", {"workspaceId": workspace.id})
    assert server.STORE.read_activity(workspace.id) == []


def test_a_recording_that_fails_never_fails_the_call(mcp, monkeypatch, caplog):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]

    def broken(*args, **kwargs):
        raise RuntimeError("disk gone")
    monkeypatch.setattr(server.STORE, "append_activity", broken)
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        assert call(mcp, "tree", {"workspaceId": workspace_id})["workspaceId"] == workspace_id
    assert "[activity] could not record the tree call" in caplog.text


def test_a_recorded_call_asks_for_a_live_publish_of_its_workspace(mcp, monkeypatch):
    asked = []
    monkeypatch.setattr(server.activity_publisher, "schedule", asked.append)
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    call(mcp, "tree", {"workspaceId": workspace_id})
    assert asked == [workspace_id]


def _count_loads(monkeypatch):
    """The workspace ids server.STORE reads a workspace file for from here on, in order."""
    loads = []
    load = server.STORE.load_workspace

    def counted(workspace_id):
        loads.append(workspace_id)
        return load(workspace_id)

    monkeypatch.setattr(server.STORE, "load_workspace", counted)
    return loads


def _workspace_with_page(mcp):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    page = call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-fields", "title": "Page"})
    return workspace_id, page


@pytest.mark.parametrize("tool, page_args", [
    pytest.param("tree", lambda page_id: {}, id="tree"),
    pytest.param("getPage", lambda page_id: {"pageId": page_id}, id="getPage"),
    pytest.param("describeMutations", lambda page_id: {"pageId": page_id}, id="describeMutations"),
    pytest.param("outline", lambda page_id: {"pageId": page_id}, id="outline"),
    pytest.param("renderPage", lambda page_id: {"pageId": page_id}, id="renderPage-page"),
    pytest.param("renderPage", lambda page_id: {}, id="renderPage-workspace"),
    pytest.param("search", lambda page_id: {"query": "page"}, id="search"),
    pytest.param("nextActions", lambda page_id: {"pageId": page_id}, id="nextActions-page"),
    pytest.param("nextActions", lambda page_id: {}, id="nextActions-workspace"),
    pytest.param("attention", lambda page_id: {}, id="attention"),
    pytest.param("getWorkspaceGuidance", lambda page_id: {}, id="getWorkspaceGuidance"),
])
def test_a_read_tool_reads_the_workspace_file_once(mcp, monkeypatch, tool, page_args):
    workspace_id, page = _workspace_with_page(mcp)
    loads = _count_loads(monkeypatch)
    call(mcp, tool, {"workspaceId": workspace_id, **page_args(page["id"])})
    assert loads == [workspace_id]


def test_create_page_reads_the_workspace_file_once(mcp, monkeypatch):
    workspace_id = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    loads = _count_loads(monkeypatch)
    call(mcp, "createPage", {"workspaceId": workspace_id, "type": "test-fields", "title": "Page"})
    assert loads == [workspace_id]


def test_mutate_page_batch_reads_the_workspace_file_once(mcp, monkeypatch):
    workspace_id, page = _workspace_with_page(mcp)
    loads = _count_loads(monkeypatch)
    call(mcp, "mutatePageBatch", {"workspaceId": workspace_id, "pageId": page["id"], "commands": [
        {"command": "setBody", "args": {"statusRevisionToken": page["statusRevisionToken"], "text": "The body."}}]})
    assert loads == [workspace_id]
