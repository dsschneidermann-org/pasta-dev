"""Agent sessions' pure half: the agentId argument every checked tool takes and why a call is refused.

An agent creates a session with createSession and passes the agentId it gets back on every other
call, so each call can be told apart by its caller even when several agents share one MCP client
connection. The server keeps no record of the ids it hands out: an agentId is accepted when it has
their shape. The server's middleware applies these rules.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

AGENT_ARG = "agentId"
AGENT_PREFIX = "agent"                       # ids look like agent:mxbr1a2b-3c4d5e (ids.new_id)
UNCHECKED_TOOLS = frozenset({"instructions", "createSession"})   # the bootstrap read, and the id's source
_AGENT_ID_SHAPE = re.compile(rf"{AGENT_PREFIX}:[0-9a-z]+-[0-9a-f]{{6}}")   # what ids.new_id(AGENT_PREFIX) creates
_AGENT_SCHEMA = {"type": "string", "description": "Your agentId from createSession."}

MISSING = ("This call needs your agentId. Call createSession once when you start or pick up a "
           "workflow, then pass the agentId it returns as the agentId argument on every pasta call.")


def malformed(agent_id: str) -> str:
    return (f"agentId '{agent_id}' is not one createSession hands out. Call createSession to get "
            "your agentId, then pass it as the agentId argument on every pasta call.")


def with_agent_arg(schema: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of a tool's input schema that also takes the required string agentId, last."""
    properties = {**schema.get("properties", {}), AGENT_ARG: dict(_AGENT_SCHEMA)}
    required = [name for name in schema.get("required", []) if name != AGENT_ARG] + [AGENT_ARG]
    return {**schema, "properties": properties, "required": required}


def take_agent_arg(arguments: Mapping[str, Any]) -> tuple[object, dict[str, Any]]:
    """The agentId a call carries (None when absent) and a new dict of its other arguments."""
    return arguments.get(AGENT_ARG), {name: value for name, value in arguments.items() if name != AGENT_ARG}


def refusal(agent_id: object) -> str | None:
    """Why a call carrying `agent_id` is refused, or None when it may run."""
    if not isinstance(agent_id, str) or not agent_id:
        return MISSING
    return None if _AGENT_ID_SHAPE.fullmatch(agent_id) else malformed(agent_id)
