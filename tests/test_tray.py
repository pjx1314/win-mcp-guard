from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from tests.platform.fs import make_config
from win_mcp_guard.tray import GuardTrayApplication

pytestmark = pytest.mark.core


@pytest.fixture
def tray(tmp_path):
    application = GuardTrayApplication(make_config(tmp_path))
    exits: list[int] = []
    application._hard_exit = exits.append
    application.exits = exits
    try:
        yield application
    finally:
        application.runtime.jobs.shutdown()


def test_console_launch_prefers_isolated_app_window(tray, tmp_path, monkeypatch):
    executable = tmp_path / "msedge.exe"
    executable.write_bytes(b"")
    calls: dict[str, object] = {}

    def fake_popen(args, **_kwargs):
        calls["args"] = args
        return SimpleNamespace(pid=1)

    monkeypatch.setattr("win_mcp_guard.tray.subprocess.Popen", fake_popen)
    monkeypatch.setattr("win_mcp_guard.tray.webbrowser.open", lambda url: calls.setdefault("browser", url))
    tray._browser_executable = lambda: str(executable)

    assert tray._launch_console("http://127.0.0.1:8765/ui#token=t")
    args = calls["args"]
    assert args[0] == str(executable)
    assert args[1] == "--app=http://127.0.0.1:8765/ui#token=t"
    assert any(arg.startswith("--user-data-dir=") and "console_profile" in arg for arg in args)
    assert "browser" not in calls


def test_console_launch_falls_back_to_default_browser(tray, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr("win_mcp_guard.tray.webbrowser.open", calls.append)
    tray._browser_executable = lambda: None

    assert not tray._launch_console("http://127.0.0.1:8765/ui#token=t")
    assert calls == ["http://127.0.0.1:8765/ui#token=t"]


def test_visual_state_tracks_pending_readonly_and_kill(tray, monkeypatch):
    assert tray._visual_state() == "ok"

    tray.runtime.config.policy.mode = "strict_readonly"
    tray.runtime.policy.set_mode("strict_readonly")
    assert tray._visual_state() == "readonly"

    monkeypatch.setattr(tray.runtime.approvals, "pending", lambda *_a, **_k: [{"approval_id": "a1"}])
    assert tray._visual_state() == "pending"

    tray.runtime._killed = True
    assert tray._visual_state() == "killed"


def test_shutdown_stops_tunnel_and_forces_exit(tray, monkeypatch):
    events: list[str] = []
    tray._icon = SimpleNamespace(visible=True, stop=lambda: events.append("icon"))
    tray._server = SimpleNamespace(should_exit=False)
    tray._thread = None
    tray.runtime.tunnel = SimpleNamespace(stop=lambda: events.append("tunnel"))
    monkeypatch.setattr(tray.runtime.jobs, "shutdown", lambda: events.append("jobs"))

    tray._shutdown_sequence()

    assert events == ["icon", "tunnel", "jobs"]
    assert tray._server.should_exit is True
    assert tray.exits == [0]


def test_second_quit_click_exits_immediately(tray):
    tray._stopping = True
    tray._quit()
    assert tray.exits == [0]


def test_tray_menu_restores_console_entries(tray):
    tray.config.tunnel.mode = "named"
    texts = [item.text for item in tray._build_menu() if isinstance(item.text, str)]
    assert {
        "打开桌面控制台",
        "打开实时日志窗",
        "复制 MCP 接入地址",
        "切换安全模式",
        "重启 Cloudflare 隧道",
        "退出 WinMCP Guard",
    } <= set(texts)


def test_mode_switch_applies_without_server_loop(tray):
    tray._apply_mode("strict_readonly")
    assert tray.runtime.mode == "strict_readonly"


def test_tunnel_restart_stops_then_starts(tray):
    events: list[str] = []
    tray.runtime.tunnel = SimpleNamespace(
        stop=lambda: events.append("stop"),
        start=lambda _oauth: events.append("start") or "https://guard.example",
        last_error="",
    )
    tray._restart_tunnel_once()
    assert events == ["stop", "start"]


def test_pythonw_server_config_disables_default_logging(tray):
    captured = {}

    class FakeServer:
        started = True

        def __init__(self, config):
            captured["config"] = config

        def run(self):  # pragma: no cover - thread target
            return None

    import win_mcp_guard.tray as tray_module

    original = tray_module.uvicorn.Server
    tray_module.uvicorn.Server = FakeServer
    try:
        tray._start_server()
    finally:
        tray_module.uvicorn.Server = original
    config = captured["config"]
    assert config.log_config is None
    assert config.access_log is False
    if tray._thread is not None:
        tray._thread.join(timeout=2)


def test_pick_directory_uses_hidden_subprocess(tray, monkeypatch):
    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return SimpleNamespace(stdout="C:\\work\n")

    monkeypatch.setattr("win_mcp_guard.tray.subprocess.run", fake_run)
    assert tray._pick_directory() == "C:\\work"
    assert captured["args"][1:3] == ["-m", "win_mcp_guard.directory_picker"]
    if "creationflags" in captured["kwargs"]:
        assert captured["kwargs"]["creationflags"] == subprocess.CREATE_NO_WINDOW
