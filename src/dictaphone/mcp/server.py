"""stdio MCP server. Tools call the Dictaphone REST API with the bearer token.

Requires the ``mcp`` extra (``pip install 'dictaphone[mcp]'``). The server
speaks to whatever ``--server`` points at, so it can sit next to a local
``dictaphone up`` or a remote GPU box.
"""

from __future__ import annotations

import httpx
from mcp.server import MCPServer


def build_server(
    base_url: str,
    token: str,
    *,
    http: httpx.Client | None = None,
) -> tuple[MCPServer, httpx.Client]:
    """Register the tools. Pass ``http`` in tests to avoid a real socket."""
    client = http if http is not None else _client(base_url, token)
    server: MCPServer = MCPServer(
        "dictaphone",
        instructions=(
            "Search and read Dictaphone recordings, and ask questions answered from "
            "a knowledge graph of the calls. "
            "Sessions have a microphone track (Me) and a system track (Them)."
        ),
    )

    @server.tool()
    def list_sessions(limit: int = 20) -> str:
        """List recording sessions, newest first."""
        bounded = max(1, min(int(limit), 200))
        return _text(client.get("/api/v1/sessions", params={"limit": bounded}))

    @server.tool()
    def search_transcripts(query: str) -> str:
        """Full-text search over transcripts. Each hit has a session, a time, and a snippet."""
        return _text(client.get("/api/v1/search", params={"q": query, "limit": 50}))

    @server.tool()
    def get_transcript(session_id: str, format: str = "json") -> str:
        """Fetch one transcript. format is json, txt, md, srt, or vtt."""
        chosen = (format or "json").strip().lower()
        if chosen == "json":
            response = client.get(f"/api/v1/sessions/{session_id}/transcript")
        elif chosen in {"txt", "md", "srt", "vtt"}:
            response = client.get(
                f"/api/v1/sessions/{session_id}/export",
                params={"format": chosen},
            )
        else:
            return "format must be json, txt, md, srt, or vtt"
        return _text(response)

    @server.tool()
    def get_summary(session_id: str) -> str:
        """Return the stored markdown summary for a session."""
        return _text(client.get(f"/api/v1/sessions/{session_id}/summary"))

    @server.tool()
    def ask_calls(question: str) -> str:
        """Answer a question from the knowledge graph and transcripts of past calls.

        The reply has an answer with [n] citations and the numbered context:
        each item names the session id and the second in the call.
        """
        return _text(client.post("/api/v1/ask", json={"question": question}, timeout=600.0))

    @server.tool()
    def find_entities(query: str = "", kind: str = "") -> str:
        """People, organisations, projects, and topics from the calls. kind filters, e.g. person."""
        params: dict[str, str | int] = {"q": query, "kind": kind, "limit": 50}
        return _text(client.get("/api/v1/graph/entities", params=params))

    @server.tool()
    def get_entity(entity_id: int) -> str:
        """One entity: description, aliases, every fact about it with session and time."""
        return _text(client.get(f"/api/v1/graph/entities/{int(entity_id)}"))

    @server.tool()
    def list_tasks(limit: int = 50) -> str:
        """Promises and to-dos extracted from calls, newest first."""
        bounded = max(1, min(int(limit), 500))
        return _text(client.get("/api/v1/graph/tasks", params={"limit": bounded}))

    return server, client


def run(base_url: str, token: str) -> int:
    """Serve tools on stdin/stdout until the client disconnects."""
    server, client = build_server(base_url, token)
    try:
        server.run("stdio")
    finally:
        client.close()
    return 0


def _client(base_url: str, token: str) -> httpx.Client:
    headers = {"Accept": "application/json"}
    cleaned = token.strip()
    if cleaned:
        headers["Authorization"] = f"Bearer {cleaned}"
    return httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=30.0)


def _text(response: httpx.Response) -> str:
    if response.status_code >= 400:
        detail = response.text.strip().replace("\n", " ")
        raise RuntimeError(f"HTTP {response.status_code}: {detail[:500]}")
    return response.text
