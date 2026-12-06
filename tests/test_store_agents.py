"""Integration tests for agent sessions in the store: the registry of agentIds createSession hands
out, and the calling agent stamped on the activity entries and lifecycle events a write leaves."""

import pytest

from src.agent_session import parse_agent_ids
from src.store import Store


def test_a_created_session_is_known_and_survives_a_new_store(tmp_path):
    store = Store(tmp_path)
    agent_id = store.create_agent_session()
    assert agent_id.startswith("agent:") and store.has_agent_session(agent_id)
    assert not store.has_agent_session("agent:nope")
    assert Store(tmp_path).has_agent_session(agent_id)        # a hot reload builds a new Store


def test_each_session_is_new_and_takes_one_registry_line(tmp_path):
    store = Store(tmp_path)
    first, second = store.create_agent_session(), store.create_agent_session()
    assert first != second
    text = (tmp_path / "agents.jsonl").read_text(encoding="utf-8")
    assert len(text.splitlines()) == 2 and parse_agent_ids(text) == {first, second}


def test_no_registry_file_means_no_sessions(tmp_path):
    assert not Store(tmp_path).has_agent_session("agent:x")


def test_the_registry_is_never_listed_as_a_workspace(tmp_path):
    store = Store(tmp_path)
    _ = store.create_agent_session()
    _ = store.create_workspace("demo")
    assert [workspace["name"] for workspace in store.list_workspaces()] == ["demo"]


def test_a_registry_that_cannot_be_written_fails_the_session(tmp_path):
    (tmp_path / "agents.jsonl").mkdir()
    store = Store(tmp_path, id_factory=lambda prefix: f"{prefix}:fixed")
    with pytest.raises(OSError):
        _ = store.create_agent_session()
    (tmp_path / "agents.jsonl").rmdir()
    assert not Store(tmp_path).has_agent_session("agent:fixed")


def test_writes_made_for_an_agent_stamp_it_on_events_and_links(tmp_path):
    store = Store(tmp_path)
    workspace = store.create_workspace("demo")
    a = store.create_page(workspace.id, "test-flow", "A", agent_id="agent:x").page
    b = store.create_page(workspace.id, "test-flow", "B", agent_id="agent:x").page
    _ = store.link_page(workspace.id, a.id, b.id, "relates-to", agent_id="agent:x")
    _ = store.archive_page(workspace.id, b.id, agent_id="agent:x")
    _ = store.unarchive_page(workspace.id, b.id, agent_id="agent:x")
    events = store.read_events(workspace.id)
    assert [event["event"] for event in events] == ["created", "created", "archived", "unarchived"]
    assert all(event["agentId"] == "agent:x" for event in events)
    [link] = store.read_activity(workspace.id)
    assert (link["kind"], link["agentId"]) == ("link", "agent:x")


def test_writes_made_for_no_agent_name_none(tmp_path):
    store = Store(tmp_path)
    workspace = store.create_workspace("demo")
    a = store.create_page(workspace.id, "test-flow", "A").page
    b = store.create_page(workspace.id, "test-flow", "B").page
    _ = store.link_page(workspace.id, a.id, b.id, "relates-to")
    assert all("agentId" not in event for event in store.read_events(workspace.id))
    assert all("agentId" not in entry for entry in store.read_activity(workspace.id))
