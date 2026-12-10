from __future__ import annotations

import asyncio
import json

import pytest

from tests.platform.app import GuardHarness
from tests.platform.fs import make_config

pytestmark = pytest.mark.core


async def test_mcp_methods_and_protocol(tmp_path):
    async with GuardHarness(tmp_path) as h:
        assert (await h.client.get("/mcp")).status_code == 405
        assert (await h.client.put("/mcp")).status_code == 405
        deleted = await h.client.delete("/mcp", headers=h.headers(session=True))
        assert deleted.status_code == 200
        legacy = await h.client.post(
            "/mcp",
            headers={**h.headers(), "mcp-protocol-version": "2024-11-05"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        )
        assert legacy.status_code == 200
        assert legacy.json()["result"]["protocolVersion"] == "2024-11-05"
        current = await h.client.post(
            "/mcp",
            headers={**h.headers(), "mcp-protocol-version": "2025-06-18"},
            json={"jsonrpc": "2.0", "id": 3, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        )
        assert current.status_code == 200
        assert current.json()["result"]["protocolVersion"] == "2025-06-18"
        unknown = await h.client.post(
            "/mcp",
            headers={**h.headers(session=True)},
            json={"jsonrpc": "2.0", "id": 2, "method": "unknown/method", "params": {}},
        )
        assert unknown.status_code == 400
        assert unknown.json()["error"]["code"] == -32601


async def test_tools_list_and_call_shape(tmp_path):
    async with GuardHarness(tmp_path) as h:
        listed = await h.rpc("tools/list")
        assert listed["status"] == 200
        tools = listed["body"]["result"]["tools"]
        assert len(tools) == 12
        assert all("inputSchema" in tool for tool in tools)
        called = await h.call("context", {})
        assert called["result"]["content"][0]["type"] == "text"
        assert "outputSchema" not in called["result"]
        assert "structuredContent" not in called["result"]


async def test_internal_error_becomes_jsonrpc_error(tmp_path):
    async with GuardHarness(tmp_path) as h:
        async def boom(*_args, **_kwargs):
            raise RuntimeError("serialization failed")
        h.toolset.call = boom  # type: ignore[method-assign]
        response = await h.rpc("tools/call", {"name": "context", "arguments": {}})
        assert response["status"] == 500
        assert response["body"]["error"]["code"] == -32603


async def test_rate_limit_bucket(tmp_path):
    cfg = make_config(tmp_path)
    cfg.server.rate_limit.per_minute = 1
    cfg.server.rate_limit.per_hour = 100
    cfg.server.rate_limit.per_day = 1000
    async with GuardHarness(tmp_path, config=cfg) as h:
        first = await h.rpc("tools/list")
        assert first["status"] == 200
        second = await h.rpc("tools/list")
        assert second["status"] == 429
        assert second["headers"].get("retry-after")


async def test_named_tunnel_streams_keepalive_for_sse_clients(tmp_path, monkeypatch):
    cfg = make_config(tmp_path, oauth=True)
    cfg.oauth.allow_localhost_no_auth = True
    cfg.tunnel.mode = "named"
    async with GuardHarness(tmp_path, config=cfg) as h:
        original = h.toolset.call

        async def slow(*args, **kwargs):
            await asyncio.sleep(0.25)
            return await original(*args, **kwargs)

        h.toolset.call = slow
        monkeypatch.setattr("win_mcp_guard.mcp_server._SSE_KEEPALIVE_INTERVAL_S", 0.05)
        response = await h.client.post(
            "/mcp",
            headers={**h.headers(session=True), "accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "context", "arguments": {}}},
        )
        assert response.headers["content-type"].startswith("text/event-stream")
        assert ": keepalive" in response.text
        data = [line[len("data: "):] for line in response.text.splitlines() if line.startswith("data: ")]
        assert json.loads(data[-1])["id"] == 7


@pytest.mark.parametrize(
    ("mode", "accept"),
    [("quick", "application/json, text/event-stream"), ("named", "application/json")],
    ids=["quick-tunnel", "json-only-client"],
)
async def test_other_tunnel_paths_keep_json_responses(tmp_path, mode, accept):
    cfg = make_config(tmp_path, oauth=True)
    cfg.oauth.allow_localhost_no_auth = True
    cfg.tunnel.mode = mode
    async with GuardHarness(tmp_path, config=cfg) as h:
        response = await h.client.post(
            "/mcp",
            headers={**h.headers(session=True), "accept": accept},
            json={"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "context", "arguments": {}}},
        )
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["result"]["content"][0]["type"] == "text"
