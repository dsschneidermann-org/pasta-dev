"""Agent sessions' pure half: the agentId argument every checked tool takes, why a call is refused,
and the registry's line format.

An agent creates a session with createSession and passes the agentId it gets back on every other
call, so each call can be told apart by its caller even when several agents share one MCP client
connection. The store owns the registry file and the server's middleware applies these rules.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

AGENT_ARG = "agentId"
AGENT_PREFIX = "agent"                       # ids look like agent:mxbr1a2b-3c4d5e (ids.new_id)
REGISTRY_NAME = "agents.jsonl"               # in the data dir; .jsonl so the *.json workspace glob skips it
UNCHECKED_TOOLS = frozenset({"instructions", "createSession"})   # the bootstrap read, and the id's source
_AGENT_SCHEMA = {"type": "string", "description": "Your agentId from createSession."}

MISSING = ("This call needs your agentId. Call createSession once when you start or pick up a "
           "workflow, then pass the agentId it returns as the agentId argument on every pasta call.")


def unknown(agent_id: str) -> str:
    return (f"agentId '{agent_id}' has no session on this server. Call createSession to get a new "
            "agentId, then pass it as the agentId argument on every pasta call.")


def with_agent_arg(schema: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of a tool's input schema that also takes the required string agentId, last."""
    properties = {**schema.get("properties", {}), AGENT_ARG: dict(_AGENT_SCHEMA)}
    required = [name for name in schema.get("required", []) if name != AGENT_ARG] + [AGENT_ARG]
    return {**schema, "properties": properties, "required": required}


def take_agent_arg(arguments: Mapping[str, Any]) -> tuple[object, dict[str, Any]]:
    """The agentId a call carries (None when absent) and a new dict of its other arguments."""
    return arguments.get(AGENT_ARG), {name: value for name, value in arguments.items() if name != AGENT_ARG}


def refusal(agent_id: object, known: bool) -> str | None:
    """Why a call carrying `agent_id` is refused - `known` says whether the registry holds it - or
    None when it may run."""
    if not isinstance(agent_id, str) or not agent_id:
        return MISSING
    return None if known else unknown(agent_id)


def session_line(agent_id: str, at: str) -> str:
    return json.dumps({AGENT_ARG: agent_id, "createdAt": at}) + "\n"


def parse_agent_ids(text: str) -> set[str]:
    """Every agentId the registry holds; a blank, torn or non-object line is skipped."""
    found: set[str] = set()
    for line in text.splitlines():
        try:
            value: object = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            agent = value.get(AGENT_ARG)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(agent, str) and agent:
                found.add(agent)
    return found
