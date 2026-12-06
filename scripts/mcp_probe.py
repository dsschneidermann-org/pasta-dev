"""Manual MCP streamable-HTTP probe for the pasta server.

Runs the full client handshake against a pasta MCP endpoint and prints the
status line, the interesting headers, and the decoded body of every exchange
verbatim. It is meant to be rerun at will while investigating server bugs (e.g.
the "StreamableHTTPSessionManager task group was not initialized" error) - a
failing step and *where* it fails are made obvious rather than swallowed.

Steps: initialize -> notifications/initialized -> tools/list -> tools/call(createSession) ->
tools/call(listWorkspaces) -> tools/call(tree) -> tools/call(describeMutations, nextActions) on the
first live page ->
tools/call(renderPage) on the first live toc, then a one-line summary of any failed step. The page
ids come from the workspace's tree, so the probe never names a page that has since gone.

Usage (server must already be running on the target host/port):
    uv run python scripts/mcp_probe.py                                 # default URL below
    uv run python scripts/mcp_probe.py http://localhost:8000/pasta/mcp
    uv run python scripts/mcp_probe.py http://localhost:8000/pasta/mcp/pasta

The URL is a positional arg so you can point it at candidate paths (the HMR
proxy and the real server can end up at different mount points).
"""

from __future__ import annotations

import itertools
import json
import sys

import httpx

DEFAULT_URL = "http://localhost:8000/pasta/mcp"

# The workspace whose pages the probe reads.
WORKSPACE_ID = "ws:mrteq0c5-238cf6"

# Any recent protocol version works - FastMCP negotiates down in the initialize
# result if it prefers another. This is just what the probe offers.
PROTOCOL_VERSION = "2025-06-18"

# Streamable HTTP responses may come back as JSON or as an SSE stream, so we must
# accept both on every request.
BASE_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


def parse_body(response: httpx.Response):
    """Decode the JSON-RPC payload from a JSON or text/event-stream response.

    Returns a dict/list for JSON, a list of frames for SSE, the raw text if it
    is non-empty but not decodable, or None for an empty body.
    """
    content_type = response.headers.get("content-type", "")
    text = response.text

    if "text/event-stream" in content_type:
        frames = []
        for line in text.splitlines():
            if line.startswith("data:"):
                raw = line[len("data:") :].strip()
                if raw:
                    try:
                        frames.append(json.loads(raw))
                    except json.JSONDecodeError:
                        frames.append(raw)
        return frames

    if text.strip():
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
    return None


def show(label: str, response: httpx.Response):
    """Print one exchange (status, key headers, decoded body) and return the body."""
    print(f"\n=== {label} ===")
    print(f"HTTP {response.status_code} {response.reason_phrase}")
    for key in ("content-type", "mcp-session-id", "mcp-protocol-version"):
        if key in response.headers:
            print(f"  {key}: {response.headers[key]}")
    body = parse_body(response)
    print(json.dumps(body, indent=2, ensure_ascii=False) if body is not None else "(empty body)")
    return body


def rpc(request_id, method: str, params=None) -> dict:
    """Build a JSON-RPC message. Pass request_id=None for a notification (no id)."""
    message = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return message


def frames_of(body) -> list:
    """The JSON-RPC messages in a decoded body: an SSE body is already a list of frames."""
    return body if isinstance(body, list) else [body]


def is_error(body) -> bool:
    """Whether a decoded body carries a JSON-RPC error or a tool result flagged isError."""
    return any(isinstance(frame, dict) and ("error" in frame or frame.get("result", {}).get("isError"))
               for frame in frames_of(body))


def tool_payload(body):
    """The value a tools/call returned: its structured content, else the JSON in its text."""
    for frame in frames_of(body):
        if isinstance(frame, dict) and "result" in frame:
            result = frame["result"]
            if "structuredContent" in result:
                return result["structuredContent"]
            text = "".join(part.get("text", "") for part in result.get("content", []))
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return None
    return None


def first_pages(tree) -> tuple[str | None, str | None]:
    """The ids of the first toc and the first other page in a tree() result, depth first."""
    def walk(nodes):
        for node in nodes:
            yield node
            yield from walk(node.get("children", []))

    pages = list(walk((tree or {}).get("nodes", [])))
    toc_id = next((page["id"] for page in pages if page["type"] == "toc"), None)
    page_id = next((page["id"] for page in pages if page["type"] != "toc"), None)
    return toc_id, page_id


def run(url: str) -> list[str]:
    """Run every step against `url` and return the labels of the steps that failed."""
    headers = dict(BASE_HEADERS)
    failures: list[str] = []
    print(f"MCP endpoint: {url}")

    with httpx.Client(timeout=15.0) as client:
        # 1. initialize - this is where a missing/unrun MCP lifespan surfaces.
        init = client.post(
            url,
            headers=headers,
            json=rpc(
                1,
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "mcp-probe", "version": "0.0.0"},
                },
            ),
        )
        show("initialize", init)

        if init.status_code >= 400:
            print("\ninitialize failed - stopping here (the rest of the handshake needs a session).")
            return ["initialize"]

        # FastMCP hands back the session id in a response header; echo it on every
        # subsequent request.
        session_id = init.headers.get("mcp-session-id")
        if session_id:
            headers["mcp-session-id"] = session_id

        # 2. notifications/initialized - a notification (no id); server returns 202/empty.
        note = client.post(url, headers=headers, json=rpc(None, "notifications/initialized"))
        show("notifications/initialized", note)

        request_ids = itertools.count(2)

        def call(label: str, method: str, params=None):
            response = client.post(url, headers=headers, json=rpc(next(request_ids), method, params))
            body = show(label, response)
            if response.status_code >= 400 or is_error(body):
                failures.append(label)
            return body

        # 3. tools/list - confirms the mounted tool set is reachable through this endpoint.
        call("tools/list", "tools/list")

        # 4. createSession - every later call carries the agentId it returns, or is refused.
        agent = tool_payload(call("tools/call createSession", "tools/call", {"name": "createSession", "arguments": {}}))
        agent_id = agent.get("agentId") if isinstance(agent, dict) else None

        def call_tool(name: str, arguments: dict):
            return call(f"tools/call {name}", "tools/call", {"name": name, "arguments": {**arguments, "agentId": agent_id}})

        # 5. listWorkspaces - a real, side-effect-free tool round-trip.
        call_tool("listWorkspaces", {})

        # 6. tree - the live pages the remaining steps read.
        toc_id, page_id = first_pages(tool_payload(call_tool("tree", {"workspaceId": WORKSPACE_ID})))

        # 7. describeMutations and nextActions - a page's commands and its FSM state.
        if page_id is None:
            print(f"\nno live page in {WORKSPACE_ID} - skipping describeMutations and nextActions")
        else:
            call_tool("describeMutations", {"workspaceId": WORKSPACE_ID, "pageId": page_id})
            call_tool("nextActions", {"workspaceId": WORKSPACE_ID, "pageId": page_id})

        # 8. renderPage on a toc - its child list, with archived children left out.
        if toc_id is None:
            print(f"\nno live toc in {WORKSPACE_ID} - skipping renderPage")
        else:
            call_tool("renderPage", {"workspaceId": WORKSPACE_ID, "pageId": toc_id})

    return failures


def main() -> None:
    # Bodies print verbatim, and a pipe on Windows defaults to a code page that cannot encode them.
    sys.stdout.reconfigure(encoding="utf-8")
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    try:
        failures = run(url)
    except httpx.ConnectError:
        print(f"\nCould not connect to {url} - is the server running on that host/port?")
        sys.exit(1)
    except httpx.RequestError as exc:
        print(f"\nRequest to {url} failed: {type(exc).__name__}: {exc}")
        sys.exit(1)
    print("\n=== summary ===")
    print("every step succeeded" if not failures else f"failed: {', '.join(failures)}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
