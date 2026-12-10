from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from . import __version__
from .agent_tools import AgentToolset, ToolOutput, create_tool_packs
from .clock import Clock, SYSTEM_CLOCK
from .config import GuardConfig
from .approval_api import mount_approval_routes
from .approval_wait import command_wait_deadline, wait_for_decision
from .console_api import mount_console_routes
from .console_ui import render_console_html
from .desktop_bridge import DesktopApprovalBridge
from .oauth import OAuthServer
from .policy import PolicyDecision
from .runtime import GuardRuntime
from .tunnel import TunnelManager

MCP_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_MCP_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_BODY_BYTES = 16 * 1024 * 1024
# 仅 named 隧道使用：Quick Tunnel 官方不支持 SSE，不能靠流式响应续命。
_SSE_KEEPALIVE_INTERVAL_S = 12.0


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _rpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _tool_result_text(text: str, *, is_error: bool = False, images: list[tuple[bytes, str]] | None = None) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for data, mime in images or []:
        content.append({"type": "image", "data": base64.b64encode(data).decode("ascii"), "mimeType": mime})
    return {"content": content, "isError": is_error}


class RateLimiter:
    def __init__(self, per_minute: int, per_hour: int, per_day: int, *, clock: Clock = SYSTEM_CLOCK):
        self.limits = ((60, per_minute), (3600, per_hour), (86400, per_day))
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.RLock()
        self.clock = clock

    def check(self, key: str) -> int:
        now = self.clock.monotonic()
        with self._lock:
            queue = self._hits.setdefault(key, deque())
            cutoff = now - 86400
            while queue and queue[0] < cutoff:
                queue.popleft()
            for window, limit in self.limits:
                count = sum(1 for item in queue if item >= now - window)
                if count >= limit:
                    oldest = min((item for item in queue if item >= now - window), default=now)
                    return max(1, int(oldest + window - now))
            queue.append(now)
        return 0


def _session_id(request: Request) -> str | None:
    raw = request.headers.get("mcp-session-id")
    return raw.strip() if raw and raw.strip() else None


def _auth_key(request: Request) -> str:
    token = request.headers.get("authorization") or ""
    if token:
        return hashlib.sha256(token.encode("utf-8", errors="replace")).hexdigest()[:24]
    return _session_id(request) or "anonymous"


def _loopback_host(host: str) -> bool:
    host = host.strip().lower()
    if host.startswith("["):
        host = host[1 : host.find("]")] if "]" in host else host
    host = host.split(":", 1)[0]
    return host in {"127.0.0.1", "::1", "localhost"}


def _request_host(request: Request) -> str:
    host = request.headers.get("host") or request.url.netloc or ""
    return host.rsplit(":", 1)[0].strip("[]").lower()


def _allowed_host(config: GuardConfig, request: Request) -> bool:
    host = _request_host(request)
    if _loopback_host(host):
        return True
    allowed = {urlsplit(item).hostname for item in config.server.allowed_origins if urlsplit(item).hostname}
    if config.server.public_base_url:
        allowed.add(urlsplit(config.server.public_base_url).hostname)
    return bool(host and host in allowed)


def _validate_origin(config: GuardConfig, request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True
    if origin == "*":
        return False
    parsed = urlsplit(origin)
    if not parsed.netloc:
        return False
    host = parsed.hostname or ""
    if _loopback_host(host):
        return True
    allowed = {urlsplit(item).hostname for item in config.server.allowed_origins if urlsplit(item).hostname}
    if config.server.public_base_url:
        allowed.add(urlsplit(config.server.public_base_url).hostname)
    return host in allowed


def _approval_text(ticket: Any) -> str:
    return json.dumps(
        {
            "ok": False,
            "code": "APPROVAL_REQUIRED",
            "approval_id": ticket.approval_id,
            "risk": ticket.risk,
            "reason": ticket.reason,
            "expires_in_s": max(0, int(ticket.expires_at - time.monotonic())),
            "preview": ticket.preview,
            "instruction": "Ask the local user to approve in the WinMCP Guard console, then retry the same tool call.",
        },
        ensure_ascii=False,
    )


def create_standalone_app(
    runtime: GuardRuntime,
    *,
    oauth_server: OAuthServer | None = None,
    toolset: AgentToolset | None = None,
    get_public_mcp_url: Any = None,
    on_kill_switch_toggle: Any = None,
    pick_directory: Any = None,
) -> FastAPI:
    config = runtime.config
    if config.server.mode != "standalone":
        raise RuntimeError("only standalone server mode is supported")
    if config.tunnel.mode != "none" and not config.oauth.enabled:
        raise RuntimeError("OAuth must be enabled when a tunnel is configured")
    if not _loopback_host(config.server.listen_host) and not config.oauth.enabled:
        raise RuntimeError("non-loopback listen host requires OAuth")

    oauth = oauth_server or OAuthServer(config, event_bus=runtime.event_bus, redactor=runtime.redactor)
    if toolset is None:
        windows_pack, browser_pack = create_tool_packs(config, runtime)
        tools = AgentToolset(config, runtime, windows_toolset=windows_pack, browser_toolset=browser_pack)
    else:
        tools = toolset
    runtime.oauth = oauth
    runtime.toolset = tools
    runtime.tool_count = len(tools.tool_schemas())
    runtime.instructions_provider = tools.instructions
    tunnel = TunnelManager(config)
    runtime.tunnel = tunnel
    limiter = RateLimiter(
        config.server.rate_limit.per_minute,
        config.server.rate_limit.per_hour,
        config.server.rate_limit.per_day,
        clock=runtime.clock,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        runtime.loop = asyncio.get_running_loop()
        tunnel.start(oauth)
        bridge = None
        if config.server.desktop_approval:
            bridge = DesktopApprovalBridge(
                runtime,
                base_url=f"http://127.0.0.1:{config.server.listen_port}",
            )
            bridge.start()
        try:
            yield
        finally:
            runtime.loop = None
            if bridge is not None:
                bridge.stop()
            tunnel.stop()
            runtime.jobs.shutdown()
            if tools.browser is not None:
                await tools.browser.close()

    app = FastAPI(title="WinMCP Guard", version=__version__, lifespan=lifespan)
    app.state.runtime = runtime
    app.state.oauth = oauth
    app.state.toolset = tools
    oauth.mount_routes(app)
    if config.server.console_enabled:
        mount_console_routes(
            app,
            runtime,
            render_ui_html=render_console_html,
            get_public_mcp_url=get_public_mcp_url,
            on_kill_switch_toggle=on_kill_switch_toggle,
            pick_directory=pick_directory,
        )
    else:
        mount_approval_routes(app, runtime)

    @app.get("/healthz")
    async def healthz():
        return {
            "ok": not runtime.is_killed,
            "guard": "win-mcp-guard",
            "version": __version__,
            "server_mode": "standalone",
            "policy_mode": runtime.mode,
            "kill_switch": runtime.is_killed,
            "tool_count": len(tools.tool_schemas()),
            "public_base_url": oauth.public_base_url(),
        }

    @app.get("/readyz")
    async def readyz():
        if runtime.is_killed:
            return JSONResponse(status_code=503, content={"ok": False, "kill_switch": True})
        return {"ok": True, "mode": runtime.mode}

    @app.get("/", response_class=HTMLResponse)
    async def landing():
        return HTMLResponse(
            f"<!doctype html><html><head><meta charset='utf-8'><title>WinMCP Guard</title></head>"
            f"<body style='font-family:Segoe UI,sans-serif;padding:24px'><h1>WinMCP Guard v{__version__}</h1>"
            f"<p>MCP endpoint: <code>/mcp</code></p><p>Console: <a href='/ui'>/ui</a></p></body></html>"
        )

    def _auth(request: Request) -> None:
        oauth.verify_request(request)

    def _preflight(request: Request) -> Response | None:
        if not _allowed_host(config, request):
            return JSONResponse(status_code=403, content={"detail": "host is not allowed"})
        if not _validate_origin(config, request):
            return JSONResponse(status_code=403, content={"detail": "origin is not allowed"})
        return None

    async def _read_json(request: Request) -> Any:
        content_type = (request.headers.get("content-type") or "").lower()
        if "application/json" not in content_type:
            raise HTTPException(status_code=415, detail="Content-Type must be application/json")
        accept = (request.headers.get("accept") or "").lower()
        if "application/json" not in accept and "*/*" not in accept:
            raise HTTPException(status_code=406, detail="Accept must include application/json")
        length = request.headers.get("content-length")
        if length and str(length).isdigit() and int(length) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="request body too large")
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_BODY_BYTES:
                raise HTTPException(status_code=413, detail="request body too large")
            chunks.append(chunk)
        raw = b"".join(chunks)
        try:
            return json.loads(raw)
        except Exception as exc:
            raise HTTPException(status_code=400, detail={"code": -32700, "message": "Parse error"}) from exc

    def _instructions() -> str:
        return runtime.instructions()

    async def _handle_one(message: Any, session_id: str | None) -> tuple[dict[str, Any] | None, str | None]:
        if not isinstance(message, dict):
            return _rpc_error(None, -32600, "Invalid Request"), session_id
        req_id = message.get("id")
        method_raw = message.get("method")
        if message.get("jsonrpc") != "2.0" or not isinstance(method_raw, str) or not method_raw:
            return _rpc_error(req_id, -32600, "Invalid Request"), session_id
        method = method_raw
        if session_id and runtime.get_existing_session(session_id) is None:
            session_id = None
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if method.startswith("notifications/"):
            return None, session_id
        if method == "initialize":
            requested = str(params.get("protocolVersion") or "")
            negotiated = requested if requested in SUPPORTED_MCP_VERSIONS else MCP_PROTOCOL_VERSION
            session = runtime.get_session(session_id)
            return (
                _rpc_result(
                    req_id,
                    {
                        "protocolVersion": negotiated,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "win-mcp-guard", "version": __version__},
                        "instructions": _instructions(),
                    },
                ),
                session.session_id,
            )
        if method == "ping":
            return _rpc_result(req_id, {}), session_id
        if method == "tools/list":
            return _rpc_result(req_id, {"tools": tools.tool_schemas()}), session_id
        if method != "tools/call":
            return _rpc_error(req_id, -32601, f"Method not found: {method}"), session_id
        if not isinstance(message.get("params"), dict):
            return _rpc_error(req_id, -32602, "params must be an object"), session_id
        name = str(params.get("name") or "")
        arguments = params.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        session = runtime.get_session(session_id)
        if runtime.is_killed:
            return _rpc_result(req_id, _tool_result_text(json.dumps({"ok": False, "code": "KILL_SWITCH", "error": "guard is stopped"}), is_error=True)), session.session_id
        if not tools.has_tool(name):
            return _rpc_result(req_id, _tool_result_text(json.dumps({"ok": False, "code": "UNKNOWN_TOOL", "error": name}), is_error=True)), session.session_id
        spec = tools.spec_for(name)
        if spec is None:
            return _rpc_result(req_id, _tool_result_text(json.dumps({"ok": False, "code": "UNKNOWN_TOOL", "error": name}), is_error=True)), session.session_id
        gate = runtime.check_execution_gate(session.session_id, name, arguments)
        if gate is not None:
            runtime.event_bus.emit(
                kind="task",
                tool=name,
                outcome="pending",
                risk="low",
                summary=gate["code"],
                detail=str(gate.get("user_message") or "")[:200],
                session=session.session_id,
            )
            return _rpc_result(req_id, _tool_result_text(json.dumps(gate, ensure_ascii=False), is_error=True)), session.session_id
        decision: PolicyDecision = runtime.policy.evaluate(
            name, arguments, spec, session_roots=runtime.allowed_roots(session.session_id)
        )
        if decision.effect == "deny":
            runtime.event_bus.emit(kind="decision", tool=name, outcome="denied", risk=decision.risk, summary=decision.reason, detail=decision.rule_id, session=session.session_id)
            return _rpc_result(req_id, _tool_result_text(json.dumps({"ok": False, "code": "DENIED", "error": decision.reason, "rule": decision.rule_id}, ensure_ascii=False), is_error=True)), session.session_id
        approved = False
        command_deadline = None
        if decision.effect == "ask":
            approved = runtime.approvals.consume_match(
                session_id=session.session_id,
                workspace=str(runtime.workspace),
                tool=name,
                arguments=arguments,
            )
            if not approved:
                ticket = runtime.approvals.request(
                    session_id=session.session_id,
                    workspace=str(runtime.workspace),
                    tool=name,
                    arguments=arguments,
                    risk=decision.risk,
                    reason=decision.reason,
                    preview=arguments,
                )
                runtime.event_bus.emit(kind="approval", tool=name, outcome="pending", risk=decision.risk, summary=decision.reason, detail=ticket.approval_id, session=session.session_id)
                command_deadline = command_wait_deadline(runtime, name)
                outcome = await wait_for_decision(
                    runtime, ticket.approval_id, config.agent.approval_wait_s, command_deadline=command_deadline,
                )
                if outcome == "approved":
                    approved = True
                elif outcome in {"denied", "expired", "missing"}:
                    runtime.event_bus.emit(kind="approval", tool=name, outcome=outcome, risk=decision.risk, summary=decision.reason, detail=ticket.approval_id, session=session.session_id)
                    return _rpc_result(req_id, _tool_result_text(json.dumps({"ok": False, "code": "APPROVAL_DENIED", "approval_id": ticket.approval_id, "outcome": outcome}, ensure_ascii=False), is_error=True)), session.session_id
                else:
                    return _rpc_result(req_id, _tool_result_text(_approval_text(ticket), is_error=True)), session.session_id
        try:
            output: ToolOutput = await tools.call(
                session, name, arguments, approved=approved,
                **({"command_deadline": command_deadline} if command_deadline is not None else {}),
            )
            scrubbed, report = runtime.redactor.scrub_json(output.data)
            compact = json.dumps(scrubbed, ensure_ascii=False, separators=(",", ":"))
            text = json.dumps(scrubbed, ensure_ascii=False, indent=2) if len(compact) <= 2400 else compact
            notes = [] if name == "console_say" else runtime.take_whispers(session)
            if notes and isinstance(scrubbed, dict):
                scrubbed = {**scrubbed, "_console_user_notes": notes}
                text = json.dumps(scrubbed, ensure_ascii=False, separators=(",", ":"))
            nudge = runtime.record_tool_activity(session, name)
            if nudge and isinstance(scrubbed, dict):
                scrubbed = {**scrubbed, "_live_console_nudge": nudge}
                text = json.dumps(scrubbed, ensure_ascii=False, separators=(",", ":"))
            if len(text) > config.redactor.inline_spillover_chars and not tools.spec_for(name).spill_exempt:
                limit = config.redactor.inline_spillover_chars
                head = limit * 3 // 4
                tail = limit - head
                preview = text[:head] + "\n...<truncated>...\n" + text[-tail:] if len(text) > limit else text
                path = runtime.spill.write_text(name, text, ".json")
                scrubbed = {"ok": True, "truncated": True, "preview": preview, "_spillover": {"path": str(path)}}
                text = json.dumps(scrubbed, ensure_ascii=False)
            if output.is_error:
                runtime.event_bus.emit(kind="tool_call", tool=name, outcome="error", risk="low", summary=text[:180], session=session.session_id)
            return _rpc_result(req_id, _tool_result_text(text, is_error=output.is_error, images=output.images)), session.session_id
        except Exception as exc:
            runtime.event_bus.emit(
                kind="tool_call",
                tool=name,
                outcome="error",
                risk="medium",
                summary=f"{type(exc).__name__}: {exc}"[:180],
                session=session.session_id,
            )
            return _rpc_error(req_id, -32603, "Internal error"), session.session_id

    async def _stream_tool_call(message: dict[str, Any], session_id: str):
        task = asyncio.create_task(_handle_one(message, session_id))
        try:
            while True:
                done, _pending = await asyncio.wait({task}, timeout=_SSE_KEEPALIVE_INTERVAL_S)
                if done:
                    break
                yield ": keepalive\n\n"
            response, _sid = task.result()
        finally:
            if not task.done():
                task.cancel()
        if response is not None:
            yield "event: message\ndata: " + json.dumps(response, ensure_ascii=False) + "\n\n"

    @app.post("/mcp")
    async def mcp_post(request: Request):
        preflight = _preflight(request)
        if preflight is not None:
            return preflight
        if runtime.is_killed:
            return JSONResponse(status_code=503, content={"detail": "guard is stopped"})
        try:
            _auth(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers or {})
        retry = limiter.check(_auth_key(request))
        if retry:
            return JSONResponse(status_code=429, content={"detail": "rate limit exceeded"}, headers={"Retry-After": str(retry)})
        try:
            body = await _read_json(request)
        except HTTPException as exc:
            if isinstance(exc.detail, dict):
                return JSONResponse(status_code=exc.status_code, content=_rpc_error(None, int(exc.detail.get("code") or -32700), str(exc.detail.get("message") or "error")))
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        sid = _session_id(request)
        accepts_sse = "text/event-stream" in (request.headers.get("accept") or "").lower()
        if (
            isinstance(body, dict)
            and body.get("method") == "tools/call"
            and "id" in body
            and accepts_sse
            and config.tunnel.mode == "named"
            and sid
            and runtime.get_existing_session(sid) is not None
        ):
            # Cloudflare named 隧道下，长审批或慢工具需要持续字节流，避免代理读超时返回 524。
            return StreamingResponse(
                _stream_tool_call(body, sid),
                media_type="text/event-stream",
                headers={
                    "Mcp-Session-Id": sid,
                    "Cache-Control": "no-cache",
                    "X-Accel-Buffering": "no",
                },
            )
        if isinstance(body, list):
            responses: list[dict[str, Any]] = []
            for item in body:
                response, sid = await _handle_one(item, sid)
                if response is not None:
                    responses.append(response)
            headers = {"Mcp-Session-Id": sid} if sid else {}
            return JSONResponse(content=responses if responses else None, status_code=200 if responses else 202, headers=headers)
        response, sid = await _handle_one(body, sid)
        headers = {"Mcp-Session-Id": sid} if sid else {}
        if response is None:
            return Response(status_code=202, headers=headers)
        status = 200
        error = response.get("error") if isinstance(response, dict) else None
        if isinstance(error, dict):
            code = error.get("code")
            status = 400 if code in {-32700, -32600, -32601, -32602} else 500
        return JSONResponse(content=response, status_code=status, headers=headers)

    @app.get("/mcp")
    async def mcp_get(_request: Request):
        return Response(status_code=405, headers={"Allow": "POST, DELETE, HEAD"})

    @app.delete("/mcp")
    async def mcp_delete(request: Request):
        preflight = _preflight(request)
        if preflight is not None:
            return preflight
        try:
            _auth(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers or {})
        sid = _session_id(request)
        if sid:
            runtime.delete_session(sid)
        return JSONResponse({"ok": True, "closed_session": sid})

    @app.head("/mcp")
    async def mcp_head(request: Request):
        try:
            _auth(request)
        except HTTPException as exc:
            return Response(status_code=exc.status_code, headers=exc.headers or {})
        return Response(status_code=200)

    @app.api_route("/mcp", methods=["PUT", "PATCH", "OPTIONS"])
    async def mcp_other(_request: Request):
        return Response(status_code=405, headers={"Allow": "POST, GET, DELETE, HEAD"})

    return app


def create_guard_app(runtime: GuardRuntime, **kwargs: Any) -> FastAPI:
    if runtime.config.server.mode == "proxy":
        from .proxy_gateway import create_proxy_app

        return create_proxy_app(runtime, **kwargs)
    return create_standalone_app(runtime, **kwargs)
