from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

import uvicorn
from pystray import Icon, Menu, MenuItem

from . import __version__
from .brand_icon import render_tray_star_icon
from .config import GuardConfig
from .mcp_server import create_guard_app
from .runtime import GuardRuntime

_CREATE_NO_WINDOW = 0x08000000
_CONSOLE_READY_TIMEOUT_S = 8.0
_SHUTDOWN_JOIN_TIMEOUT_S = 6.0
_MODE_ORDER = ("turbo", "guarded_workspace", "strict_readonly", "approval_all")
_MODE_LABELS = {
    "turbo": "极速 Turbo",
    "guarded_workspace": "默认护栏",
    "strict_readonly": "严格只读",
    "approval_all": "全审批",
}


class GuardTrayApplication:
    def __init__(self, config: GuardConfig):
        self.config = config
        self.runtime = GuardRuntime(config)
        self.app = create_guard_app(self.runtime, pick_directory=self._pick_directory)
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._icon: Icon | None = None
        self._log_window: subprocess.Popen[Any] | None = None
        self._shutdown_thread: threading.Thread | None = None
        self._stopping = False
        self._state = ""
        self._hard_exit = os._exit
        self.runtime.event_bus.subscribe(self._on_event)

    # -- display helpers ---------------------------------------------------

    def _local_host(self) -> str:
        host = self.config.server.listen_host
        return "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host

    def _base_url(self) -> str:
        return f"http://{self._local_host()}:{self.config.server.listen_port}"

    def _url(self) -> str:
        return f"{self._base_url()}/ui#token={self.runtime.local_ui_token}"

    def _mcp_url(self) -> str:
        public = self.config.server.public_base_url or ""
        if not public and self.runtime.oauth is not None:
            try:
                public = self.runtime.oauth.public_base_url() or ""
            except Exception:
                public = ""
        return (public or self._base_url()).rstrip("/") + "/mcp"

    def _visual_state(self) -> str:
        if self.runtime.is_killed:
            return "killed"
        if self.runtime.approvals.pending():
            return "pending"
        if self.runtime.mode == "strict_readonly":
            return "readonly"
        return "ok"

    def _refresh_indicators(self) -> None:
        state = self._visual_state()
        if state == self._state:
            return
        self._state = state
        icon = self._icon
        if icon is None:
            return
        labels = {
            "ok": f"WinMCP Guard v{__version__} · {_MODE_LABELS.get(self.runtime.mode, self.runtime.mode)}",
            "readonly": "WinMCP Guard · 严格只读",
            "pending": f"WinMCP Guard · 等待审批 ({len(self.runtime.approvals.pending())})",
            "killed": "WinMCP Guard · 已熔断",
        }
        try:
            icon.icon = render_tray_star_icon(state)
            icon.title = labels[state]
            icon.update_menu()
        except Exception:
            pass

    def _on_event(self, _event: Any) -> None:
        self._refresh_indicators()

    # -- native console window --------------------------------------------

    def _browser_executable(self) -> str | None:
        candidates = [
            shutil.which("msedge"),
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            shutil.which("chrome"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        for raw in candidates:
            if raw and Path(raw).is_file():
                return str(raw)
        return None

    def _console_profile_dir(self) -> Path:
        profile = self.config.resolve_local_path("state/console_profile")
        profile.mkdir(parents=True, exist_ok=True)
        return profile

    @staticmethod
    def _console_command(executable: str, url: str, profile_dir: Path) -> list[str]:
        return [
            executable,
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            "--window-size=1180,780",
            "--no-first-run",
            "--no-default-browser-check",
        ]

    def _launch_console(self, url: str) -> bool:
        executable = self._browser_executable()
        if executable:
            try:
                subprocess.Popen(
                    self._console_command(executable, url, self._console_profile_dir()),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except OSError:
                pass
        webbrowser.open(url)
        return False

    def _wait_for_server(self, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                with socket.create_connection((self._local_host(), self.config.server.listen_port), timeout=0.25):
                    return True
            except OSError:
                time.sleep(0.1)
        return False

    def _open_console(self, _icon: Any = None, _item: Any = None) -> None:
        if not self.config.server.console_enabled:
            return
        if not self.runtime.console_token_valid():
            self.runtime.rotate_console_token()
        url = self._url()

        def worker() -> None:
            # 服务可能还在启动；先把窗口推迟到监听就绪，避免独立窗停在错误页。
            self._wait_for_server(_CONSOLE_READY_TIMEOUT_S)
            self._launch_console(url)

        threading.Thread(target=worker, name="winmcp-console-launch", daemon=True).start()

    def _open_log_window(self, _icon: Any = None, _item: Any = None) -> None:
        if not self.config.server.console_enabled:
            return
        existing = self._log_window
        if existing is not None and existing.poll() is None:
            return
        env = os.environ.copy()
        env["WIN_MCP_GUARD_LOCAL_TOKEN"] = self.runtime.local_ui_token
        try:
            self._log_window = subprocess.Popen(
                [sys.executable, "-m", "win_mcp_guard.log_viewer", "--url", self._base_url()],
                env=env,
                cwd=str(self.config.base_dir),
                creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except OSError as exc:
            self.runtime.event_bus.emit(
                kind="system", tool="tray", outcome="error", risk="low",
                summary=f"无法打开实时日志窗: {exc}",
            )

    def _close_log_window(self) -> None:
        process = self._log_window
        self._log_window = None
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def _pick_directory(self) -> str | None:
        try:
            result = subprocess.run(
                [sys.executable, "-m", "win_mcp_guard.directory_picker"],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        path = result.stdout.strip()
        return path or None

    # -- runtime actions ---------------------------------------------------

    def _copy_text(self, text: str, label: str) -> None:
        try:
            subprocess.run(
                ["clip"],
                input=text.encode("utf-16le"),
                check=True,
                timeout=5,
                creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except (OSError, subprocess.SubprocessError):
            self.runtime.event_bus.emit(
                kind="system", tool="tray", outcome="error", risk="low", summary=f"复制{label}失败",
            )
            return
        self.runtime.event_bus.emit(
            kind="system", tool="tray", outcome="info", risk="low", summary=f"已复制{label}",
        )

    def _set_mode(self, mode: str) -> None:
        threading.Thread(target=self._apply_mode, args=(mode,), name="winmcp-mode-switch", daemon=True).start()

    def _apply_mode(self, mode: str) -> None:
        try:
            loop = getattr(self.runtime, "loop", None)
            if loop is not None and loop.is_running():
                future = asyncio.run_coroutine_threadsafe(self.runtime.set_mode(mode), loop)
                future.result(timeout=15)
            else:
                asyncio.run(self.runtime.set_mode(mode))
        except Exception as exc:
            self.runtime.event_bus.emit(
                kind="system", tool="tray", outcome="error", risk="low",
                summary=f"切换模式失败: {type(exc).__name__}: {exc}",
            )

    def _toggle_pause(self, _icon: Any = None, _item: Any = None) -> None:
        sessions = sorted(self.runtime.sessions(), key=lambda session: session.last_seen, reverse=True)
        if not sessions:
            return
        session = sessions[0]
        if session.paused:
            self.runtime.resume(session.session_id)
        else:
            self.runtime.pause(session.session_id, "paused from tray")

    def _toggle_kill(self, _icon: Any = None, _item: Any = None) -> None:
        if self.runtime.is_killed:
            self.runtime.reset_kill_switch()
        else:
            self.runtime.engage_kill_switch("kill switch from tray")

    def _restart_tunnel(self, _icon: Any = None, _item: Any = None) -> None:
        threading.Thread(target=self._restart_tunnel_once, name="winmcp-tunnel-restart", daemon=True).start()

    def _restart_tunnel_once(self) -> None:
        tunnel = self.runtime.tunnel
        if tunnel is None:
            return
        try:
            tunnel.stop()
            url = tunnel.start(self.runtime.oauth)
        except Exception as exc:
            self.runtime.event_bus.emit(
                kind="system", tool="tray", outcome="error", risk="medium",
                summary=f"隧道重启失败: {type(exc).__name__}: {exc}",
            )
            return
        if url:
            self.runtime.event_bus.emit(
                kind="system", tool="tray", outcome="info", risk="low", summary=f"隧道已重启: {url}",
            )
        else:
            self.runtime.event_bus.emit(
                kind="system", tool="tray", outcome="error", risk="medium",
                summary=f"隧道未就绪: {getattr(tunnel, 'last_error', '') or 'unknown error'}",
            )

    # -- shutdown ----------------------------------------------------------

    def _quit(self, _icon: Any = None, _item: Any = None) -> None:
        if self._stopping:
            # 第二次点击退出：不再等待，直接结束，保证托盘不会卡死。
            self._hard_exit(0)
            return
        self._stopping = True
        self._shutdown_thread = threading.Thread(
            target=self._shutdown_sequence, name="winmcp-tray-shutdown", daemon=True,
        )
        self._shutdown_thread.start()

    def _shutdown_sequence(self) -> None:
        try:
            icon = self._icon
            if icon is not None:
                try:
                    icon.visible = False
                except Exception:
                    pass
                try:
                    icon.stop()
                except Exception:
                    pass
            server = self._server
            if server is not None:
                server.should_exit = True
            if self._thread is not None:
                self._thread.join(timeout=_SHUTDOWN_JOIN_TIMEOUT_S)
        finally:
            # Uvicorn 的 force_exit 会跳过 lifespan；这里自己兜底清理托管进程。
            try:
                if self.runtime.tunnel is not None:
                    self.runtime.tunnel.stop()
            finally:
                try:
                    self.runtime.jobs.shutdown()
                finally:
                    self._close_log_window()
                    self._hard_exit(0)

    # -- server and menu ---------------------------------------------------

    def _start_server(self) -> None:
        config = uvicorn.Config(
            self.app,
            host=self.config.server.listen_host,
            port=self.config.server.listen_port,
            log_level="warning",
            log_config=None,
            access_log=False,
            timeout_graceful_shutdown=3,
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, name="winmcp-http", daemon=True)
        self._thread.start()
        deadline = time.time() + 10
        while time.time() < deadline and not getattr(self._server, "started", False):
            time.sleep(0.05)

    def _mode_menu(self) -> Menu:
        items = [
            MenuItem(
                _MODE_LABELS[mode],
                (lambda value: lambda _icon, _item: self._set_mode(value))(mode),
                checked=(lambda value: lambda _item: self.runtime.mode == value)(mode),
                radio=True,
            )
            for mode in _MODE_ORDER
        ]
        return Menu(*items)

    def _build_menu(self) -> Menu:
        oauth = self.runtime.oauth
        tunnel_enabled = self.config.tunnel.mode != "none"
        return Menu(
            MenuItem(
                (lambda _item: f"WinMCP Guard v{__version__} [{_MODE_LABELS.get(self.runtime.mode, self.runtime.mode)}]"
                 + (" [已熔断]" if self.runtime.is_killed else "")),
                None,
                enabled=False,
            ),
            Menu.SEPARATOR,
            MenuItem("打开桌面控制台", self._open_console, default=True, visible=self.config.server.console_enabled),
            MenuItem("打开实时日志窗", self._open_log_window, visible=self.config.server.console_enabled),
            Menu.SEPARATOR,
            MenuItem("复制 MCP 接入地址", lambda _i, _it: self._copy_text(self._mcp_url(), "MCP 地址")),
            MenuItem(
                "复制 OAuth 管理员 PIN",
                lambda _i, _it: oauth and self._copy_text(oauth.admin_pin, "OAuth PIN"),
                visible=oauth is not None,
            ),
            MenuItem("切换安全模式", self._mode_menu()),
            Menu.SEPARATOR,
            MenuItem("暂停 / 恢复 AI", self._toggle_pause),
            MenuItem(
                (lambda _item: "恢复守护 (解除熔断)" if self.runtime.is_killed else "一键紧急熔断"),
                self._toggle_kill,
            ),
            MenuItem("重启 Cloudflare 隧道", self._restart_tunnel, visible=tunnel_enabled),
            Menu.SEPARATOR,
            MenuItem("退出 WinMCP Guard", self._quit),
        )

    def run(self, show_monitor_on_start: bool = True) -> None:
        self._start_server()
        self._icon = Icon("win-mcp-guard", render_tray_star_icon("ok"), "WinMCP Guard", self._build_menu())
        self._refresh_indicators()
        if show_monitor_on_start:
            self._open_console()
        try:
            self._icon.run()
        finally:
            if not self._stopping:
                self._stopping = True
                self._shutdown_sequence()
            else:
                if self._shutdown_thread is not None:
                    self._shutdown_thread.join(timeout=_SHUTDOWN_JOIN_TIMEOUT_S + 2)
                self._hard_exit(0)
