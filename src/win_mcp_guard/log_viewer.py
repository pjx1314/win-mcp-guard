from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from typing import Any

_POLL_INTERVAL_MS = 1000
_RETRY_INTERVAL_MS = 1500
_TIMEOUT_S = 5.0


def _opener() -> urllib.request.OpenerDirector:
    # 只访问回环地址，不能经过系统代理。
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch_state(base_url: str, token: str, session: str = "") -> dict[str, Any]:
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/local/state",
        headers={
            "x-guard-local-token": token,
            **({"x-guard-session": session} if session else {}),
        },
    )
    with _opener().open(request, timeout=_TIMEOUT_S) as response:
        return json.loads(response.read().decode("utf-8"))


def event_key(event: dict[str, Any]) -> tuple[Any, ...]:
    return (
        round(float(event.get("timestamp") or 0), 3),
        str(event.get("kind") or ""),
        str(event.get("tool") or ""),
        str(event.get("outcome") or ""),
        str(event.get("summary") or ""),
    )


def format_event(event: dict[str, Any]) -> str:
    badge = str(event.get("outcome") or "info").upper().ljust(8)
    line = f"[{event.get('time_str') or '--:--:--'}] [{badge}] {event.get('tool') or ''}: {event.get('summary') or ''}"
    if event.get("detail"):
        line += f" — {event['detail']}"
    return line


def new_event_lines(
    seen: set[tuple[Any, ...]], events: list[dict[str, Any]],
) -> tuple[list[str], set[tuple[Any, ...]]]:
    """Return unprinted event lines and the current window of keys.

    ``/api/local/state`` 只回传最近一段事件，用事件键去重即可覆盖重连和轮询重叠。
    """
    lines: list[str] = []
    current: set[tuple[Any, ...]] = set()
    for event in events:
        key = event_key(event)
        current.add(key)
        if key not in seen:
            lines.append(format_event(event))
    return lines, current


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--session", default="")
    args = parser.parse_args(argv)
    token = os.getenv("WIN_MCP_GUARD_LOCAL_TOKEN", "")

    try:
        import tkinter as tk
        from tkinter import scrolledtext
    except Exception as exc:  # pragma: no cover - depends on the Windows Tk install
        print(f"log window unavailable: {exc}", file=sys.stderr)
        return 1

    root = tk.Tk()
    root.title("WinMCP Guard · 实时日志")
    root.geometry("980x560")
    root.configure(bg="#15171c")
    text = scrolledtext.ScrolledText(
        root, bg="#0f1115", fg="#d4d4d8", insertbackground="#d4d4d8", relief="flat", wrap="none",
    )
    text.pack(fill="both", expand=True, padx=12, pady=(12, 4))
    text.configure(state="disabled")
    status = tk.Label(
        root, text="连接中……", bg="#15171c", fg="#a1a1aa", anchor="w",
    )
    status.pack(fill="x", padx=14, pady=(0, 10))

    seen: set[tuple[Any, ...]] = set()

    def poll() -> None:
        nonlocal seen
        try:
            state = fetch_state(args.url, token, args.session)
        except Exception as exc:
            status.configure(text=f"本地连接中断，正在重试：{type(exc).__name__}", fg="#f87171")
            root.after(_RETRY_INTERVAL_MS, poll)
            return
        lines, seen = new_event_lines(seen, list(state.get("events") or []))
        if lines:
            text.configure(state="normal")
            text.insert("end", "\n".join(lines) + "\n")
            text.see("end")
            text.configure(state="disabled")
        guard = state.get("guard") or {}
        control = state.get("control") or {}
        mode = guard.get("policy_mode") or "-"
        paused = "已暂停" if control.get("ai_paused") else "运行中"
        status.configure(text=f"{mode} · {paused} · 最近 {len(seen)} 条事件", fg="#a1a1aa")
        root.after(_POLL_INTERVAL_MS, poll)

    root.after(200, poll)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
