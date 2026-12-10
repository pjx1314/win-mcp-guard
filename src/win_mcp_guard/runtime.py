from __future__ import annotations

import os
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .approval import ApprovalStore
from .clock import Clock, SYSTEM_CLOCK
from .config import GuardConfig
from .event_bus import EventBus
from .history import HistoryStore
from .path_utils import final_path, has_bad_windows_syntax, is_under, path_has_forbidden
from .policy import PolicyEngine
from .process_utils import JobManager
from .redactor import SecretRedactor
from .spill import SpillStore
from .task_store import TaskStore

if TYPE_CHECKING:
    from .oauth import OAuthServer


EXECUTION_TOOLS = {"write_file", "edit_file", "run_command", "gui_action", "run_python", "browser_open", "browser_act"}


@dataclass
class ConsoleMessage:
    message_id: int
    role: str
    text: str
    kind: str
    created_at: float = field(default_factory=time.time)
    delivered: bool = False
    replied: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "role": self.role,
            "text": self.text,
            "kind": self.kind,
            "created_at": self.created_at,
            "delivered": self.delivered,
            "replied": self.replied,
        }


@dataclass
class RuntimeSession:
    session_id: str
    created_at: float
    last_seen: float
    closed: bool = False
    paused: bool = False
    pause_reason: str = ""
    execution_streak: int = 0
    messages: list[ConsoleMessage] = field(default_factory=list)
    recent_files: list[str] = field(default_factory=list)
    _next_message_id: int = 1

    def add_message(self, role: str, text: str, *, kind: str = "chat") -> ConsoleMessage:
        message = ConsoleMessage(self._next_message_id, role, text, kind)
        self._next_message_id += 1
        self.messages.append(message)
        if len(self.messages) > 500:
            del self.messages[: len(self.messages) - 500]
        return message

    def pending_reply(self) -> ConsoleMessage | None:
        for message in reversed(self.messages):
            if message.kind == "reply" and not message.replied:
                return message
        return None

    def pending_whispers(self) -> list[ConsoleMessage]:
        return [m for m in self.messages if m.kind in {"whisper", "steering"} and not m.delivered]

    def mark_whispers_delivered(self) -> list[dict[str, Any]]:
        notes: list[dict[str, Any]] = []
        for message in self.pending_whispers():
            message.delivered = True
            notes.append({"message_id": message.message_id, "text": message.text, "kind": message.kind})
        return notes

    def release_replies(self) -> int:
        count = 0
        for message in self.messages:
            if message.kind == "reply" and not message.replied and message.delivered:
                message.replied = True
                count += 1
        return count


class GuardRuntime:
    def __init__(self, config: GuardConfig, *, clock: Clock = SYSTEM_CLOCK):
        self.config = config
        self.clock = clock
        self.started_at = clock.time()
        self.workspace = config.workspace
        self.policy = PolicyEngine(config.policy_config(), self.workspace, mode=config.policy.mode)
        self.redactor = SecretRedactor(config.redactor, config.base_dir)
        self.event_bus = EventBus(config.resolve_local_path(config.audit.log_path), config.audit.ring_buffer_size)
        state_dir = config.resolve_local_path(config.oauth.state_dir)
        state_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir = state_dir
        self._protected_roots = [
            state_dir,
            config.resolve_local_path(config.audit.log_path).parent,
            config.resolve_local_path(config.browser.profiles_dir),
        ]
        self.policy.set_protected_roots(self._protected_roots)
        self.history = HistoryStore(state_dir, self.workspace, max_snapshots=config.agent.history_max_snapshots)
        self.tasks = TaskStore(state_dir)
        self.approvals = ApprovalStore(config.agent.approval_ttl_s, clock=clock)
        self.spill = SpillStore(
            self.workspace,
            ttl_s=config.agent.spill_ttl_s,
            max_files=max(100, config.agent.history_max_snapshots * 40),
        )
        self.policy.set_spill_root(self.spill.root)
        self._killed = False
        self._kill_reason = ""
        self.jobs = JobManager(
            config.agent,
            spill_dir=self.spill.root,
            state_dir=state_dir,
            is_stopped=lambda: self.is_killed,
        )
        self._lock = threading.RLock()
        self._sessions: dict[str, RuntimeSession] = {}
        self._session_roots: dict[str, list[Path]] = {}
        self.configured_roots = []
        for raw in config.policy.writable_roots:
            if not str(raw).strip():
                continue
            root = Path(os.path.expandvars(os.path.expanduser(str(raw))))
            if not root.is_absolute():
                root = config.base_dir / root
            self.configured_roots.append(root.resolve(strict=False))
        self.toolset: Any = None
        self.tunnel: Any = None
        # 供托盘等外部线程把协程投递到 Uvicorn 的事件循环；lifespan 启动后才有值。
        self.loop: Any = None
        self.local_ui_token = secrets.token_urlsafe(32)
        self.console_token_expires_at = clock.monotonic() + config.server.console_session_minutes * 60
        self.redactor.add_exact_secret(self.local_ui_token)
        self.oauth: OAuthServer | None = None
        self.tool_count = 0
        self.instructions_provider: Callable[[], str] | None = None

    def console_token_valid(self) -> bool:
        return self.clock.monotonic() < self.console_token_expires_at

    def rotate_console_token(self) -> str:
        self.local_ui_token = secrets.token_urlsafe(32)
        self.console_token_expires_at = self.clock.monotonic() + self.config.server.console_session_minutes * 60
        self.redactor.add_exact_secret(self.local_ui_token)
        return self.local_ui_token

    @property
    def mode(self) -> str:
        return self.config.policy.mode

    async def set_mode(self, mode: str) -> None:
        if mode not in {"turbo", "guarded_workspace", "strict_readonly", "approval_all"}:
            raise ValueError(f"unknown mode: {mode}")
        with self._lock:
            self.config.policy.mode = mode
            self.policy.set_mode(mode)  # type: ignore[arg-type]
            self._session_roots.clear()
            self.approvals.clear_all()
        if self.toolset is not None:
            await self.toolset.refresh()
        self.event_bus.emit(kind="system", tool="guard", outcome="info", risk="low", summary=f"Mode switched to {mode}")

    def session_roots(self, session_id: str | None) -> list[Path]:
        if not session_id:
            return []
        with self._lock:
            return list(self._session_roots.get(session_id, []))

    def allowed_roots(self, session_id: str | None) -> list[Path]:
        return [*self.configured_roots, *self.session_roots(session_id)]

    def grant_session_root(self, session_id: str, raw: str) -> Path:
        syntax = has_bad_windows_syntax(raw)
        if syntax:
            raise ValueError(syntax)
        target = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not target.is_absolute():
            target = self.config.base_dir / target
        lexical = target
        target = target.resolve(strict=False)
        if not target.is_dir():
            raise ValueError(f"not a directory: {target}")
        try:
            target = final_path(target)
        except OSError as exc:
            raise ValueError(f"cannot resolve directory: {exc}") from exc
        if self.policy.is_system_write_protected(lexical, target):
            raise ValueError(f"cannot hot-grant Windows system/program directory: {target}")
        reason = path_has_forbidden(target, self.workspace, self.config.policy.forbidden_segments, self.config.policy.forbidden_filenames)
        if reason:
            raise ValueError(reason)
        with self._lock:
            roots = self._session_roots.setdefault(session_id, [])
            if not any(os.path.normcase(str(p)) == os.path.normcase(str(target)) for p in roots):
                roots.append(target)
        self.event_bus.emit(kind="system", tool="console", outcome="info", risk="medium", summary=f"Session root granted: {target}", session=session_id)
        return target

    def revoke_session_root(self, session_id: str, raw: str) -> bool:
        target = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not target.is_absolute():
            target = self.config.base_dir / target
        target = target.resolve(strict=False)
        with self._lock:
            roots = self._session_roots.get(session_id, [])
            kept = [p for p in roots if os.path.normcase(str(p)) != os.path.normcase(str(target))]
            self._session_roots[session_id] = kept
            changed = len(kept) != len(roots)
        if changed:
            self.event_bus.emit(kind="system", tool="console", outcome="info", risk="low", summary=f"Session root revoked: {target}", session=session_id)
        return changed

    def clear_session_roots(self, session_id: str | None = None) -> None:
        with self._lock:
            if session_id is None:
                self._session_roots.clear()
            else:
                self._session_roots.pop(session_id, None)

    @property
    def is_killed(self) -> bool:
        return self._killed

    @property
    def kill_reason(self) -> str:
        return self._kill_reason

    def engage_kill_switch(self, reason: str = "Manual kill switch") -> None:
        with self._lock:
            self._killed = True
            self._kill_reason = reason
        self.clear_session_roots()
        self.approvals.clear_all()
        if self.tunnel is not None:
            self.tunnel.stop()
        self.jobs.shutdown()
        self.event_bus.emit(kind="kill_switch", tool="guard", outcome="denied", risk="high", summary=reason)

    def reset_kill_switch(self) -> None:
        with self._lock:
            self._killed = False
            self._kill_reason = ""
        self.event_bus.emit(kind="kill_switch", tool="guard", outcome="info", risk="low", summary="Kill switch reset")

    def get_session(self, session_id: str | None) -> RuntimeSession:
        now = self.clock.monotonic()
        with self._lock:
            if not session_id:
                session_id = uuid.uuid4().hex
            session = self._sessions.get(session_id)
            if session is None:
                session = RuntimeSession(session_id=session_id, created_at=now, last_seen=now)
                self._sessions[session_id] = session
            session.last_seen = now
            self._cleanup_locked(now)
            return session

    def get_existing_session(self, session_id: str | None) -> RuntimeSession | None:
        if not session_id:
            return None
        with self._lock:
            return self._sessions.get(session_id)

    def sessions(self) -> list[RuntimeSession]:
        with self._lock:
            return list(self._sessions.values())

    def instructions(self) -> str:
        if self.instructions_provider is not None:
            return self.instructions_provider()
        return "You are operating a local Windows workspace through WinMCP Guard."

    def _cleanup_locked(self, now: float) -> None:
        cutoff = now - self.config.agent.session_idle_timeout_s
        for sid, session in list(self._sessions.items()):
            if session.last_seen < cutoff:
                self._delete_session_locked(sid)

    def _delete_session_locked(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session is not None:
            session.closed = True
        self._session_roots.pop(session_id, None)
        self.approvals.clear_session(session_id)
        self.jobs.clear_session(session_id)
        self.tasks.detach_session(session_id)

    def delete_session(self, session_id: str) -> None:
        with self._lock:
            self._delete_session_locked(session_id)

    def add_user_message(self, session_id: str, text: str, *, kind: str = "reply") -> ConsoleMessage:
        session = self.get_session(session_id)
        text = text.strip()
        if not text:
            raise ValueError("message is empty")
        message = session.add_message("user", text, kind=kind)
        self.event_bus.emit(
            kind="message",
            tool="console",
            outcome="info",
            risk="low",
            summary=f"User {kind}: {text[:120]}",
            session=session_id,
        )
        return message

    def add_ai_message(self, session_id: str, text: str, *, reply_to: int | None = None) -> ConsoleMessage:
        session = self.get_session(session_id)
        message = session.add_message("assistant", text.strip(), kind="chat")
        if reply_to is not None:
            for item in session.messages:
                if item.message_id == reply_to:
                    item.replied = True
        session.release_replies()
        session.execution_streak = 0
        self.event_bus.emit(
            kind="message",
            tool="console",
            outcome="info",
            risk="low",
            summary=f"AI: {text[:120]}",
            session=session_id,
        )
        return message

    def pause(self, session_id: str, reason: str = "") -> None:
        session = self.get_session(session_id)
        session.paused = True
        session.pause_reason = reason
        self.event_bus.emit(kind="state", tool="console", outcome="info", risk="low", summary="AI paused", session=session_id)

    def resume(self, session_id: str) -> None:
        session = self.get_session(session_id)
        session.paused = False
        session.pause_reason = ""
        # Replies that were never seen by the model become whispers, not silent drops.
        for message in session.messages:
            if message.kind == "reply" and not message.delivered and not message.replied:
                message.kind = "whisper"
        self.event_bus.emit(kind="state", tool="console", outcome="info", risk="low", summary="AI resumed", session=session_id)

    def check_execution_gate(self, session_id: str, tool: str, arguments: dict[str, Any] | None) -> dict[str, Any] | None:
        if tool not in EXECUTION_TOOLS:
            return None
        session = self.get_session(session_id)
        if session.paused:
            return {
                "gate": "paused",
                "code": "USER_PAUSED_TASK",
                "message": f"USER_PAUSED_TASK: {session.pause_reason or 'The local user paused the AI.'} Wait for resume.",
            }
        pending = session.pending_reply()
        if pending is None:
            return None
        pending.delivered = True
        return {
            "gate": "reply",
            "code": "LIVE_CONSOLE_REPLY_REQUIRED",
            "message": "LIVE_CONSOLE_REPLY_REQUIRED: answer the local user with console_say before executing more tools.",
            "user_message": pending.text,
            "message_id": pending.message_id,
        }

    def record_tool_activity(self, session: RuntimeSession, tool: str) -> str | None:
        if session.closed:
            return None
        if tool in {"task_report", "console_say"}:
            session.execution_streak = 0
            return None
        if tool in EXECUTION_TOOLS:
            session.execution_streak += 1
            if session.execution_streak >= 4:
                session.execution_streak = 0
                return "You have made four execution calls without reporting. Call task_report or console_say to keep the user informed."
        return None

    def take_whispers(self, session: RuntimeSession) -> list[dict[str, Any]]:
        return [] if session.closed else session.mark_whispers_delivered()

    def status(self, session_id: str | None = None) -> dict[str, Any]:
        session = self.get_existing_session(session_id)
        active = self.tasks.active(session.session_id) if session else None
        return {
            "ok": True,
            "version": self._version(),
            "workspace": str(self.workspace),
            "mode": self.mode,
            "killed": self.is_killed,
            "kill_reason": self.kill_reason,
            "ai_paused": bool(session.paused) if session else False,
            "pause_reason": session.pause_reason if session else "",
            "gates_enabled": self.config.agent.task_tools_enabled,
            "task": active.to_dict() if active else None,
            "sessions": [
                {"session_id": s.session_id, "last_seen": s.last_seen, "paused": s.paused}
                for s in sorted(self.sessions(), key=lambda x: x.last_seen, reverse=True)
            ],
            "pending_approvals": self.approvals.pending(session.session_id if session else None),
            "recent_files": list(session.recent_files[-20:]) if session else [],
        }

    @staticmethod
    def _version() -> str:
        try:
            from . import __version__

            return __version__
        except Exception:
            return "0.0.0"

    def note_recent_file(self, session_id: str, raw_path: str) -> None:
        session = self.get_session(session_id)
        if raw_path in session.recent_files:
            session.recent_files.remove(raw_path)
        session.recent_files.append(raw_path)
        if len(session.recent_files) > 50:
            del session.recent_files[: len(session.recent_files) - 50]

    def note_touched_file(self, session_id: str, raw_path: str) -> None:
        self.note_recent_file(session_id, raw_path)
        self.tasks.record_file(session_id, raw_path)

    def is_forbidden_path(self, path: Path) -> str | None:
        resolved = path.resolve(strict=False)
        for root in self._protected_roots:
            if resolved == root or is_under(resolved, root):
                return f"guard state/log path: {root}"
        return path_has_forbidden(path, self.workspace, self.config.policy.forbidden_segments, self.config.policy.forbidden_filenames)
