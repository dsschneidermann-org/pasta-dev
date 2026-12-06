"""Unit tests for agent sessions' pure half (src.agent_session): the agentId argument a checked tool
takes, why a call is refused, and the registry's line format."""

import copy
import json

import pytest

from src.agent_session import (MISSING, UNCHECKED_TOOLS, parse_agent_ids, refusal, session_line,
                               take_agent_arg, unknown, with_agent_arg)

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
    assert refusal(value, False) == MISSING
    assert "createSession" in MISSING


def test_an_unknown_agent_id_is_refused_by_name():
    assert refusal("agent:x", False) == unknown("agent:x")
    assert "'agent:x' has no session" in unknown("agent:x") and "createSession" in unknown("agent:x")


def test_a_known_agent_id_may_run():
    assert refusal("agent:x", True) is None


def test_the_registry_line_round_trips_and_unusable_lines_are_skipped():
    assert json.loads(session_line("agent:a", "T")) == {"agentId": "agent:a", "createdAt": "T"}
    text = (session_line("agent:a", "T") + "\n{torn\n" + '{"agentId": ""}\n[1]\n'
            + session_line("agent:b", "T"))
    assert parse_agent_ids(text) == {"agent:a", "agent:b"}
    assert parse_agent_ids("") == set()


def test_only_instructions_and_create_session_go_unchecked():
    assert UNCHECKED_TOOLS == {"instructions", "createSession"}
