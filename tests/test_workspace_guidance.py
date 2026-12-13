"""Tests for mutable per-workspace guidance texts.

The behavioural tests use the hand-authored fixtures, which declare a few guidance fields on
test-lifecycle; the cross-type validation tests build throwaway page types. The suite runs in test
mode, so the configurable-field set is the fixtures', not production's.
"""

import asyncio
import time

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

import src.server as server
from src.agent_session import AGENT_ARG, AGENT_PREFIX, UNCHECKED_TOOLS
from src.errors import NotFoundError, ValidationError
from src.ids import new_id
from src.model import Workspace
from src.pagetypes._stage_guidance import PAGE_STATUS_GUIDANCE
from src.pagetypes._workspace_guidance import (
    GROUNDING_TOOL_LABEL,
    MERGE_PROCESS_LABEL,
    TESTING_TOOL_LABEL,
)
from src.pagetypes.core.specs import FSMSpec, WorkspaceGuidanceSpec, status_guidance
from src.pagetypes.core.fields import SectionSpec
from src.pagetypes.core.pagetype import PageType
from src.pagetypes.core.validation import validate_page_types, validate_workspace_guidance
from src.pagetypes._registry import get_page_type, workspace_guidance_fields
from src.serialize import workspace_from_dict, workspace_to_dict
from src.store import Store, workspace_guidance, workspace_guidance_overview
from src import store
from src.describe import describe_page_type

LIFECYCLE = get_page_type("test-lifecycle")


# --- helpers -----------------------------------------------------------------
def _wg_type(tag, states, *specs):
    """A throwaway page type with only workspace-guidance declarations, for the validation tests."""
    return PageType(
        tag=tag, name=tag, description="x",
        sections=(SectionSpec("s", "S", ()),),
        commands=(),
        fsm=FSMSpec(name=tag, initial=states[0], states=tuple(states), terminal_states=tuple(states)),
        workspace_guidance=specs,
    )


@pytest.fixture
def STORE(tmp_path):
    return Store(tmp_path)


_AGENT: dict[str, str] = {}      # the agentId the current test's mcp fixture created


@pytest.fixture
def mcp(tmp_path):
    server.STORE = Store(tmp_path)   # tools resolve STORE from the module at call time
    _AGENT["id"] = new_id(AGENT_PREFIX)
    return server.mcp


def call(mcp, name, args=None):
    """A call as an agent makes it: with the fixture's agentId, unless the tool is unchecked."""
    args = dict(args or {})
    if name not in UNCHECKED_TOOLS:
        args.setdefault(AGENT_ARG, _AGENT["id"])

    async def _run():
        async with Client(mcp) as client:
            result = await client.call_tool(name, args)
            return result.data

    return asyncio.run(_run())


def _mutate_store(STORE, workspace_id, page_id, commands):
    token = store.get_page(STORE.load_workspace(workspace_id), page_id).status_revision_token
    stamped = [{**command, "args": {"statusRevisionToken": token, **(command.get("args") or {})}}
               for command in commands]
    return STORE.mutate_page_batch(workspace_id, page_id, stamped)


def _mutate_server(mcp, args):
    page = call(mcp, "getPage", {"workspaceId": args["workspaceId"], "pageId": args["pageId"]})
    token = page["status_revision_token"]
    stamped = {**args, "commands": [
        {**command, "args": {"statusRevisionToken": token, **(command.get("args") or {})}}
        for command in args["commands"]]}
    return call(mcp, "mutatePageBatch", stamped)


def _building_lifecycle(mcp):
    """Drive a fresh test-lifecycle page to `building` and return (workspaceId, pageId)."""
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    page = call(mcp, "createPage", {"workspaceId": wid, "type": "test-lifecycle", "title": "F"})
    pid, child_id = page["id"], page["children"][0]["id"]
    _mutate_server(mcp, {"workspaceId": wid, "pageId": pid, "commands": [
        {"command": "setSummary", "args": {"text": "S"}},
        {"command": "addPart", "args": {"name": "P"}},
        {"command": "beginPlanning"}]})
    _mutate_server(mcp, {"workspaceId": wid, "pageId": child_id, "commands": [
        {"command": "addStep", "args": {"text": "build"}}, {"command": "markReady"}]})
    result = _mutate_server(mcp, {"workspaceId": wid, "pageId": pid,
                                  "commands": [{"command": "beginImplementation"}]})
    assert result["status"] == "building"
    return wid, pid


# --- WorkspaceGuidanceSpec construction --------------------------------------
def test_workspace_guidance_spec_holds_its_fields():
    spec = WorkspaceGuidanceSpec("mergeProcess", ("review",), "a desc", "A LABEL: ")
    assert (spec.field, spec.guidance_for, spec.description, spec.label) == (
        "mergeProcess", ("review",), "a desc", "A LABEL: ")


def test_workspace_guidance_spec_does_not_validate_at_construction():
    # A malformed one (empty field, no statuses) constructs without raising - validation is deferred.
    spec = WorkspaceGuidanceSpec("", (), "", "")
    assert spec.field == "" and spec.guidance_for == ()


# --- PageType.workspace_guidance ---------------------------------------------
def test_workspace_guidance_declared_on_the_page_type():
    fields = [spec.field for spec in LIFECYCLE.workspace_guidance]
    assert fields == ["buildTool", "reviewHint", "draftHint"]


def test_workspace_guidance_empty_when_none_declared():
    assert get_page_type("test-fields").workspace_guidance == ()


# --- validate_workspace_guidance ---------------------------------------------
def test_validate_workspace_guidance_flags_each_problem():
    unknown_status = _wg_type("wg-a", ("draft",),
                              WorkspaceGuidanceSpec("f", ("nope",), "d", "L: "))
    empty_for = _wg_type("wg-b", ("draft",), WorkspaceGuidanceSpec("g", (), "d", "L: "))
    empty_field = _wg_type("wg-c", ("draft",), WorkspaceGuidanceSpec("", ("draft",), "d", "L: "))
    empty_desc = _wg_type("wg-d", ("draft",), WorkspaceGuidanceSpec("h", ("draft",), "", "L: "))
    empty_label = _wg_type("wg-e", ("draft",), WorkspaceGuidanceSpec("i", ("draft",), "d", ""))
    errors = validate_workspace_guidance({t.tag: t for t in
                                          (unknown_status, empty_for, empty_field, empty_desc,
                                           empty_label)})
    joined = "\n".join(errors)
    assert "wg-a" in joined and "unknown status 'nope'" in joined
    assert "wg-b" in joined and "no guidance_for" in joined
    assert "wg-c" in joined and "empty field name" in joined
    assert "wg-d" in joined and "empty description" in joined
    assert "wg-e" in joined and "empty label" in joined


def test_validate_workspace_guidance_flags_disagreeing_descriptions():
    a = _wg_type("wg-a", ("draft",), WorkspaceGuidanceSpec("shared", ("draft",), "one", "L: "))
    b = _wg_type("wg-b", ("draft",), WorkspaceGuidanceSpec("shared", ("draft",), "two", "L: "))
    errors = validate_workspace_guidance({a.tag: a, b.tag: b})
    assert any("description disagrees" in e for e in errors)


def test_validate_workspace_guidance_flags_disagreeing_labels():
    # A shared field read behind different wording per page type is the drift this rule stops.
    a = _wg_type("wg-a", ("draft",), WorkspaceGuidanceSpec("shared", ("draft",), "same", "ONE: "))
    b = _wg_type("wg-b", ("draft",), WorkspaceGuidanceSpec("shared", ("draft",), "same", "TWO: "))
    errors = validate_workspace_guidance({a.tag: a, b.tag: b})
    assert any("label disagrees" in e for e in errors)


def test_validate_workspace_guidance_clean_when_descriptions_agree():
    a = _wg_type("wg-a", ("draft",), WorkspaceGuidanceSpec("shared", ("draft",), "same", "L: "))
    b = _wg_type("wg-b", ("open", "draft"), WorkspaceGuidanceSpec("shared", ("open",), "same", "L: "))
    assert validate_workspace_guidance({a.tag: a, b.tag: b}) == []


# --- aggregated load raise ---------------------------------------------------
def test_validate_page_types_raises_on_bad_workspace_guidance():
    bad = _wg_type("wg-bad", ("draft",), WorkspaceGuidanceSpec("f", ("missing",), "d", "L: "))
    with pytest.raises(ValueError, match="unknown status 'missing'"):
        validate_page_types({bad.tag: bad})


def test_validate_page_types_raises_on_a_missing_label():
    bad = _wg_type("wg-nolabel", ("draft",), WorkspaceGuidanceSpec("f", ("draft",), "d", ""))
    with pytest.raises(ValueError, match="empty label"):
        validate_page_types({bad.tag: bad})


def test_validate_page_types_clean_for_good_workspace_guidance():
    good = _wg_type("wg-ok", ("draft",), WorkspaceGuidanceSpec("f", ("draft",), "d", "L: "))
    assert validate_page_types({good.tag: good}) is None


# --- workspace_guidance (pure emission) ----------------------------------
def test_workspace_guidance_emits_only_in_set_with_text():
    config = {"buildTool": "use pytest", "reviewHint": "look hard"}
    assert workspace_guidance(LIFECYCLE, "building", config) == {
        "guidance_buildTool": "BUILD TOOL GUIDANCE: use pytest"}
    # review is in both buildTool and reviewHint sets.
    assert workspace_guidance(LIFECYCLE, "review", config) == {
        "guidance_buildTool": "BUILD TOOL GUIDANCE: use pytest",
        "guidance_reviewHint": "REVIEW HINT GUIDANCE: look hard"}


def test_workspace_guidance_prefixes_with_the_declared_label():
    # The wording comes off the spec, so emission reads it rather than deriving one from the field.
    labelled = _wg_type("wg-l", ("draft",),
                        WorkspaceGuidanceSpec("f", ("draft",), "d", "SOME LABEL: "))
    assert workspace_guidance(labelled, "draft", {"f": "x"}) == {"guidance_f": "SOME LABEL: x"}


def test_production_guidance_fields_declare_their_labels():
    # The three shared fields carry fixed labels rather than ones derived from the field name.
    assert MERGE_PROCESS_LABEL == "MERGE PROCESS GUIDANCE: "
    assert TESTING_TOOL_LABEL == "TESTING TOOL GUIDANCE: "
    assert GROUNDING_TOOL_LABEL == "GROUNDING TOOL GUIDANCE: "


def test_workspace_guidance_skips_out_of_set_absent_and_empty():
    assert workspace_guidance(LIFECYCLE, "planning", {"buildTool": "x"}) == {}   # out of set
    assert workspace_guidance(LIFECYCLE, "building", {}) == {}                    # absent
    assert workspace_guidance(LIFECYCLE, "building", {"buildTool": ""}) == {}     # empty clears


# --- workspace_guidance_overview (pure projection) ------------------------------
def test_workspace_guidance_overview_lists_declared_fields_sorted_with_text():
    declared = {"b": WorkspaceGuidanceSpec("b", ("draft",), "bee", "B: "),
                "a": WorkspaceGuidanceSpec("a", ("draft",), "ay", "A: ")}
    assert workspace_guidance_overview(declared, {"a": "x"}) == {
        "fields": [{"field": "a", "description": "ay", "text": "x"},
                   {"field": "b", "description": "bee", "text": None}],
        "undeclared": {}}


def test_workspace_guidance_overview_reads_a_cleared_field_as_unset():
    declared = {"a": WorkspaceGuidanceSpec("a", ("draft",), "ay", "A: ")}
    assert workspace_guidance_overview(declared, {"a": ""})["fields"] == [
        {"field": "a", "description": "ay", "text": None}]


def test_workspace_guidance_overview_splits_out_undeclared_stored_text():
    declared = {"a": WorkspaceGuidanceSpec("a", ("draft",), "ay", "A: ")}
    overview = workspace_guidance_overview(declared, {"z": "old", "y": "", "a": "x", "m": "mid"})
    assert [entry["field"] for entry in overview["fields"]] == ["a"]
    assert overview["undeclared"] == {"m": "mid", "z": "old"}
    assert list(overview["undeclared"]) == ["m", "z"]


def test_workspace_guidance_overview_of_nothing_is_empty():
    assert workspace_guidance_overview({}, {}) == {"fields": [], "undeclared": {}}
    assert workspace_guidance_overview({}, {"a": "x"}) == {"fields": [], "undeclared": {"a": "x"}}


# --- serialization round-trip ------------------------------------------------
def test_guidance_config_round_trips():
    workspace = Workspace(id="ws:1", name="n", guidance_config={"mergeProcess": "rebase"})
    restored = workspace_from_dict(workspace_to_dict(workspace))
    assert restored.guidance_config == {"mergeProcess": "rebase"}


def test_missing_guidance_config_loads_empty():
    restored = workspace_from_dict({"id": "ws:1", "name": "n"})   # a pre-feature file
    assert restored.guidance_config == {}


# --- describe surface --------------------------------------------------------
def test_describe_page_type_surfaces_workspace_guidance():
    described = describe_page_type(LIFECYCLE)
    entries = {wg["field"]: wg for wg in described["workspaceGuidance"]}
    assert entries["buildTool"]["guidanceFor"] == ["building", "review"]
    assert entries["reviewHint"]["description"] == "a hint shown while reviewing"
    # A type with none carries an empty list, not a missing key.
    assert describe_page_type(get_page_type("test-fields"))["workspaceGuidance"] == []


# --- configurable-field set --------------------------------------------------
def test_configurable_fields_are_the_fixtures_in_test_mode():
    fields = workspace_guidance_fields()
    assert set(fields) == {"buildTool", "reviewHint", "draftHint"}
    # The production fields are not offered while in test mode.
    assert "mergeProcess" not in fields and "testingTool" not in fields
    assert fields["buildTool"].guidance_for == ("building", "review")


# --- STORE.set_workspace_guidance --------------------------------------------
def test_set_workspace_guidance_persists_and_validates(STORE):
    workspace = STORE.create_workspace("demo")
    wid = workspace.id
    STORE.set_workspace_guidance(wid, "buildTool", "use pytest")
    assert STORE.load_workspace(wid).guidance_config == {"buildTool": "use pytest"}
    # Empty string is accepted (a clear).
    STORE.set_workspace_guidance(wid, "buildTool", "")
    assert STORE.load_workspace(wid).guidance_config == {"buildTool": ""}
    # An undeclared field is rejected, naming the declared ones.
    with pytest.raises(ValidationError, match="not a workspace guidance field"):
        STORE.set_workspace_guidance(wid, "nope", "x")


# --- store.get_workspace_guidance --------------------------------------------
def test_get_workspace_guidance_reads_every_declared_field(STORE):
    wid = STORE.create_workspace("demo").id
    STORE.set_workspace_guidance(wid, "buildTool", "use pytest")
    STORE.set_workspace_guidance(wid, "reviewHint", "")
    assert store.get_workspace_guidance(STORE.load_workspace(wid)) == {
        "workspaceId": wid,
        "fields": [
            {"field": "buildTool", "description": "the build tool this workspace uses",
             "text": "use pytest"},
            {"field": "draftHint", "description": "a hint shown while drafting", "text": None},
            {"field": "reviewHint", "description": "a hint shown while reviewing", "text": None},
        ],
        "undeclared": {},
    }


def test_get_workspace_guidance_surfaces_stored_text_for_an_undeclared_field(STORE):
    wid = STORE.create_workspace("demo").id
    workspace = STORE.load_workspace(wid)
    workspace.guidance_config["retiredField"] = "old rule"   # left by a server declaring more fields
    STORE._touch_and_save(workspace)
    assert store.get_workspace_guidance(STORE.load_workspace(wid))["undeclared"] == {"retiredField": "old rule"}


def test_get_workspace_guidance_does_not_write(STORE):
    wid = STORE.create_workspace("demo").id
    STORE.set_workspace_guidance(wid, "buildTool", "use pytest")
    before = workspace_to_dict(STORE.load_workspace(wid))
    _ = store.get_workspace_guidance(STORE.load_workspace(wid))
    assert workspace_to_dict(STORE.load_workspace(wid)) == before   # updated_at included


def test_get_workspace_guidance_unknown_workspace_is_not_found(STORE):
    with pytest.raises(NotFoundError, match="not found"):
        _ = store.get_workspace_guidance(STORE.load_workspace("ws:missing"))


# --- store.next_actions guidance injection -----------------------------------
def test_next_actions_injects_guidance_for_focused_page(STORE):
    workspace = STORE.create_workspace("demo")
    wid = workspace.id
    page = STORE.create_page(wid, "test-lifecycle", "F").page
    pid = page.id
    STORE.set_workspace_guidance(wid, "buildTool", "use pytest")
    STORE.set_workspace_guidance(wid, "reviewHint", "look hard")

    STORE.set_page_status(wid, pid, "review")
    actions = store.next_actions(STORE.load_workspace(wid), pid)
    assert actions["guidance_buildTool"] == "BUILD TOOL GUIDANCE: use pytest"
    assert actions["guidance_reviewHint"] == "REVIEW HINT GUIDANCE: look hard"
    # Stage guidance for the focused page is included too, behind its own label.
    assert actions["guidance"] == PAGE_STATUS_GUIDANCE + status_guidance(LIFECYCLE.fsm, "review")

    STORE.set_page_status(wid, pid, "building")
    actions = store.next_actions(STORE.load_workspace(wid), pid)
    assert actions["guidance_buildTool"] == "BUILD TOOL GUIDANCE: use pytest"
    assert "guidance_reviewHint" not in actions                   # building not in reviewHint's set


def test_next_actions_whole_workspace_has_no_guidance(STORE):
    workspace = STORE.create_workspace("demo")
    wid = workspace.id
    pid = STORE.create_page(wid, "test-lifecycle", "F").page.id
    STORE.set_workspace_guidance(wid, "draftHint", "drafting")
    actions = store.next_actions(STORE.load_workspace(wid), None)                       # no focused page
    assert not any(key.startswith("guidance") for key in actions)


def test_next_actions_trimmed_leaves_out_available_and_every_guidance_key(STORE):
    """A trimmed payload is the full one without available and the guidance keys; with no field
    holding content, do is the same in both."""
    workspace = STORE.create_workspace("demo")
    wid = workspace.id
    pid = STORE.create_page(wid, "test-lifecycle", "F").page.id
    STORE.set_workspace_guidance(wid, "buildTool", "use pytest")
    STORE.set_page_status(wid, pid, "review")
    full = store.next_actions(STORE.load_workspace(wid), pid)
    assert "guidance" in full and "guidance_buildTool" in full and "available" in full
    trimmed = store.next_actions(STORE.load_workspace(wid), pid, trimmed=True)
    assert trimmed == {key: value for key, value in full.items()
                       if key != "available" and not key.startswith("guidance")}


# --- server tool + response keys ---------------------------------------------
def test_set_workspace_guidance_tool_and_response_keys(mcp):
    wid, pid = _building_lifecycle(mcp)
    result = call(mcp, "setWorkspaceGuidance",
                  {"workspaceId": wid, "field": "buildTool", "text": "use pytest"})
    assert result == {"workspaceId": wid, "field": "buildTool",
                      "guidanceConfig": {"buildTool": "use pytest"}}
    # A content-only write leaves it out, while nextActions for the page carries it.
    written = _mutate_server(mcp, {"workspaceId": wid, "pageId": pid,
                                   "commands": [{"command": "setSummary", "args": {"text": "S2"}}]})
    assert "guidance_buildTool" not in written["next"]
    actions = call(mcp, "nextActions", {"workspaceId": wid, "pageId": pid})
    assert actions["guidance_buildTool"] == "BUILD TOOL GUIDANCE: use pytest"
    # Entering `building` again carries it, inside `next`.
    _mutate_server(mcp, {"workspaceId": wid, "pageId": pid, "commands": [{"command": "reopenPlanning"}]})
    entered = _mutate_server(mcp, {"workspaceId": wid, "pageId": pid,
                                   "commands": [{"command": "beginImplementation"}]})
    assert entered["next"]["guidance_buildTool"] == "BUILD TOOL GUIDANCE: use pytest"


def test_create_page_response_carries_workspace_guidance(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    call(mcp, "setWorkspaceGuidance", {"workspaceId": wid, "field": "draftHint", "text": "drafting"})
    created = call(mcp, "createPage", {"workspaceId": wid, "type": "test-lifecycle", "title": "F"})
    assert created["status"] == "draft"
    assert created["next"]["guidance_draftHint"] == "DRAFT HINT GUIDANCE: drafting"


def test_set_workspace_guidance_updates_open_browser_tabs(mcp, monkeypatch):
    updates = []

    async def record_update():
        updates.append(True)

    monkeypatch.setattr(server.ws_reloader, "update", record_update)
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    updates.clear()
    call(mcp, "setWorkspaceGuidance", {"workspaceId": wid, "field": "draftHint", "text": "drafting"})
    assert updates == [True]


def test_set_workspace_guidance_unknown_field_is_tool_error(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    with pytest.raises(ToolError, match="not a workspace guidance field"):
        call(mcp, "setWorkspaceGuidance", {"workspaceId": wid, "field": "nope", "text": "x"})


def test_get_workspace_guidance_tool_reads_back_what_was_set(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    call(mcp, "setWorkspaceGuidance", {"workspaceId": wid, "field": "draftHint", "text": "drafting"})
    assert call(mcp, "getWorkspaceGuidance", {"workspaceId": wid}) == {
        "workspaceId": wid,
        "fields": [
            {"field": "buildTool", "description": "the build tool this workspace uses", "text": None},
            {"field": "draftHint", "description": "a hint shown while drafting", "text": "drafting"},
            {"field": "reviewHint", "description": "a hint shown while reviewing", "text": None},
        ],
        "undeclared": {},
    }


def test_get_workspace_guidance_unknown_workspace_is_tool_error(mcp):
    with pytest.raises(ToolError, match="not found"):
        call(mcp, "getWorkspaceGuidance", {"workspaceId": "ws:missing"})


# --- the event cache behind a write's full next -------------------------------
def _guidance_is_due(cache, wid, pid):
    return cache.is_due(wid, pid, server.GUIDANCE_EMITTED, time.monotonic())


def _lapse_guidance(cache, wid, pid):
    """Backdate a page's last full delivery to just past its window."""
    ttl = server.GUIDANCE_TTL_SECONDS
    cache.record(wid, pid, server.GUIDANCE_EMITTED, time.monotonic() - ttl - 1, ttl)


def _flow_page(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    return wid, call(mcp, "createPage", {"workspaceId": wid, "type": "test-flow", "title": "F"})["id"]


def test_create_page_counts_as_a_delivery(mcp, event_cache):
    wid, pid = _flow_page(mcp)
    assert not _guidance_is_due(event_cache, wid, pid)


def test_a_focused_next_actions_counts_as_a_delivery(mcp, event_cache):
    wid, pid = _flow_page(mcp)
    _lapse_guidance(event_cache, wid, pid)
    call(mcp, "nextActions", {"workspaceId": wid, "pageId": pid})
    assert not _guidance_is_due(event_cache, wid, pid)


def test_a_whole_workspace_next_actions_records_nothing(mcp, event_cache):
    wid, pid = _flow_page(mcp)
    _lapse_guidance(event_cache, wid, pid)
    call(mcp, "nextActions", {"workspaceId": wid})
    assert _guidance_is_due(event_cache, wid, pid)


def _open_flow_page(mcp):
    wid, pid = _flow_page(mcp)
    _mutate_server(mcp, {"workspaceId": wid, "pageId": pid, "commands": [{"command": "open"}]})
    return wid, pid


def _write_summary(mcp, wid, pid):
    return _mutate_server(mcp, {"workspaceId": wid, "pageId": pid, "commands": [
        {"command": "setSummary", "args": {"text": "S"}}]})


def _lifecycle_page(mcp):
    wid = call(mcp, "createWorkspace", {"name": "demo"})["id"]
    return wid, call(mcp, "createPage", {"workspaceId": wid, "type": "test-lifecycle", "title": "F"})


def _offered(result, command):
    return next(edge for edge in result["next"]["available"] if edge["command"] == command)


def _reopen_planning(mcp, wid, pid):
    """A transition back to planning, where the populated parts field's setter is under
    `available` again."""
    return _mutate_server(mcp, {"workspaceId": wid, "pageId": pid,
                                "commands": [{"command": "reopenPlanning"}]})


def test_a_write_inside_the_window_stays_trimmed(mcp, event_cache):
    wid, pid = _open_flow_page(mcp)
    assert not any(key.startswith("guidance") for key in _write_summary(mcp, wid, pid)["next"])


def test_a_lapsed_write_carries_no_stage_guidance(mcp, event_cache):
    wid, pid = _open_flow_page(mcp)
    _lapse_guidance(event_cache, wid, pid)
    assert not any(key.startswith("guidance") for key in _write_summary(mcp, wid, pid)["next"])


def test_a_lapsed_write_leaves_a_written_fields_setter_out_of_do(mcp, event_cache):
    wid, page = _lifecycle_page(mcp)
    pid = page["id"]
    _write_summary(mcp, wid, pid)
    _lapse_guidance(event_cache, wid, pid)
    result = _write_summary(mcp, wid, pid)
    assert "setSummary" not in {edge["command"] for edge in result["next"]["do"]}


def test_a_lapsed_write_carries_no_workspace_guidance_keys(mcp, event_cache):
    wid, pid = _building_lifecycle(mcp)
    call(mcp, "setWorkspaceGuidance", {"workspaceId": wid, "field": "buildTool", "text": "use pytest"})
    _lapse_guidance(event_cache, wid, pid)
    assert "guidance_buildTool" not in _write_summary(mcp, wid, pid)["next"]


def test_a_transition_inside_the_window_carries_populated_instructions(mcp, event_cache):
    wid, pid = _building_lifecycle(mcp)
    result = _reopen_planning(mcp, wid, pid)
    assert _offered(result, "addPart")["instruction"]
    assert "addPart" not in {edge["command"] for edge in result["next"]["do"]}


def test_the_first_write_on_a_pinned_child_is_trimmed(mcp, event_cache):
    wid, page = _lifecycle_page(mcp)
    child_id = page["children"][0]["id"]
    result = _mutate_server(mcp, {"workspaceId": wid, "pageId": child_id, "commands": [
        {"command": "addStep", "args": {"text": "build"}}]})
    assert "guidance" not in result["next"] and "available" not in result["next"]


def test_a_rejected_batch_records_nothing(mcp, event_cache):
    wid, pid = _open_flow_page(mcp)
    _lapse_guidance(event_cache, wid, pid)
    with pytest.raises(ToolError):
        _mutate_server(mcp, {"workspaceId": wid, "pageId": pid,
                             "commands": [{"command": "noSuchCommand"}]})
    assert _guidance_is_due(event_cache, wid, pid)


def test_a_lapsed_write_records_nothing(mcp, event_cache):
    wid, pid = _open_flow_page(mcp)
    _lapse_guidance(event_cache, wid, pid)
    _write_summary(mcp, wid, pid)
    assert _guidance_is_due(event_cache, wid, pid)


def test_a_transition_counts_as_a_delivery(mcp, event_cache):
    wid, pid = _flow_page(mcp)
    _lapse_guidance(event_cache, wid, pid)
    _mutate_server(mcp, {"workspaceId": wid, "pageId": pid, "commands": [{"command": "open"}]})
    assert not _guidance_is_due(event_cache, wid, pid)


def test_a_transition_with_the_cache_off_carries_populated_instructions(mcp):
    wid, pid = _building_lifecycle(mcp)
    result = _reopen_planning(mcp, wid, pid)
    assert _offered(result, "addPart")["instruction"]
    assert "addPart" not in {edge["command"] for edge in result["next"]["do"]}


def test_the_cache_stays_empty_in_test_mode(mcp):
    wid, pid = _open_flow_page(mcp)
    _write_summary(mcp, wid, pid)
    call(mcp, "nextActions", {"workspaceId": wid, "pageId": pid})
    assert server.page_events._entries == {}
