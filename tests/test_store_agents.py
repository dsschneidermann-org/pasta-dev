"""Integration tests for the calling agent the store stamps on the activity entries and lifecycle
events a write leaves."""

from src.store import Store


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
