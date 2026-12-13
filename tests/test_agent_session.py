"""Unit tests for agent sessions' pure half (src.agent_session): the agentId argument a checked tool
takes, and why a call is refused."""

import copy

import pytest

from src.agent_session import (AGENT_PREFIX, MISSING, UNCHECKED_TOOLS, malformed, refusal, take_agent_arg,
                               with_agent_arg)
from src.ids import new_id

SCHEMA = {"type": "object", "properties": {"workspaceId": {"type": "string"}},
          "required": ["workspaceId"], "additionalProperties": False}


def test_with_agent_arg_adds_a_required_string_agent_id_and_leaves_the_input_alone():
    before = copy.deepcopy(SCHEMA)
    out = with_agent_arg(SCHEMA)
    assert SCHEMA == before
    assert out["properties"]["agentId"]["type"] == "string"
    assert out["required"] == ["workspaceId", "agentId"]
    assert out["additionalProperties"] is False
    assert with_agent_arg(out) == out


def test_with_agent_arg_on_a_tool_that_takes_nothing():
    out = with_agent_arg({"type": "object", "properties": {}})
    assert list(out["properties"]) == ["agentId"] and out["required"] == ["agentId"]


def test_take_agent_arg_splits_it_from_the_other_arguments_without_mutating_them():
    args = {"workspaceId": "ws:a", "agentId": "agent:x"}
    assert take_agent_arg(args) == ("agent:x", {"workspaceId": "ws:a"})
    assert args == {"workspaceId": "ws:a", "agentId": "agent:x"}
    assert take_agent_arg({"workspaceId": "ws:a"}) == (None, {"workspaceId": "ws:a"})


@pytest.mark.parametrize("value", [None, "", 7, ["agent:x"]])
def test_a_missing_or_non_string_agent_id_is_refused_with_how_to_get_one(value):
    assert refusal(value) == MISSING
    assert "createSession" in MISSING


@pytest.mark.parametrize("value", ["claude", "agent:x", "agent:mxbr1a2b-3c4d5", "agent:mxbr1a2b-3c4d5eX",
                                   "agent:MXBR1A2B-3C4D5E", " agent:mxbr1a2b-3c4d5e", "page:mxbr1a2b-3c4d5e"])
def test_an_agent_id_not_in_the_shape_create_session_hands_out_is_refused_by_name(value):
    assert refusal(value) == malformed(value)
    assert f"agentId '{value}' is not one createSession hands out. Call createSession" in malformed(value)


def test_an_agent_id_in_the_shape_new_id_creates_may_run():
    assert refusal(new_id(AGENT_PREFIX)) is None
    assert refusal("agent:mxbr1a2b-3c4d5e") is None


def test_only_instructions_and_create_session_go_unchecked():
    assert UNCHECKED_TOOLS == {"instructions", "createSession"}
