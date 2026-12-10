from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any


_TIMEOUT_S = 5.0
PENDING = "pending"
GONE = "gone"
OFFLINE = "offline"


def _opener() -> urllib.request.OpenerDirector:
    # 本机审批接口只走回环。默认 opener 会读 Windows 代理设置，把 127.0.0.1 也交给代理。
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _request(url: str, token: str, *, method: str = "GET", payload: dict[str, Any] | None = None, session: str = "") -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "x-guard-local-token": token,
            "content-type": "application/json",
            **({"x-guard-session": session} if session else {}),
        },
    )
    with _opener().open(request, timeout=_TIMEOUT_S) as response:
        return json.loads(response.read().decode("utf-8"))


def _probe(base_url: str, token: str, approval_id: str, session: str = "") -> tuple[str, dict[str, Any] | None]:
    """Distinguish a resolved ticket from a local connection failure."""
    try:
        data = _request(base_url.rstrip("/") + "/api/local/approvals", token, session=session)
    except (OSError, ValueError, urllib.error.URLError):
        return OFFLINE, None
    for ticket in data.get("pending", []):
        if ticket.get("approval_id") == approval_id:
            return PENDING, ticket
    return GONE, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--approval-id", required=True)
    parser.add_argument("--session", default="")
    args = parser.parse_args(argv)
    token = os.getenv("WIN_MCP_GUARD_LOCAL_TOKEN", "")
    ticket = None
    for _attempt in range(6):
        state, ticket = _probe(args.url, token, args.approval_id, args.session)
        if state != OFFLINE:
            break
        time.sleep(0.5)
    if state != PENDING or ticket is None:
        # 服务暂时不可达时由控制台审批兜底；票据已处理则无需再开窗。
        return 0

    try:
        import tkinter as tk
        from tkinter import ttk
    except Exception as exc:  # pragma: no cover - depends on the Windows Tk install
        print(f"desktop approval unavailable: {exc}", file=sys.stderr)
        return 1

    root = tk.Tk()
    root.title("WinMCP Guard · 审批")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    root.configure(bg="#15171c")
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("Guard.TButton", padding=(14, 6))

    frame = tk.Frame(root, bg="#15171c", padx=18, pady=16)
    frame.pack(fill="both", expand=True)
    tk.Label(
        frame,
        text=f"{ticket.get('tool', '')} · {ticket.get('risk', '')}",
        bg="#15171c",
        fg="#f4f4f5",
        font=("Segoe UI", 11, "bold"),
        anchor="w",
    ).pack(fill="x")
    tk.Label(
        frame,
        text=str(ticket.get("reason", "")),
        bg="#15171c",
        fg="#fbbf24",
        wraplength=520,
        justify="left",
        anchor="w",
    ).pack(fill="x", pady=(6, 8))
    preview = tk.Text(frame, width=72, height=12, bg="#0f1115", fg="#d4d4d8", insertbackground="#d4d4d8", relief="flat")
    preview.insert("1.0", str(ticket.get("preview", "")))
    preview.configure(state="disabled")
    preview.pack(fill="both", expand=True)
    status = tk.Label(frame, text="等待决定；关闭窗口等同于拒绝。", bg="#15171c", fg="#a1a1aa", anchor="w")
    status.pack(fill="x", pady=(8, 4))

    buttons = tk.Frame(frame, bg="#15171c")
    buttons.pack(fill="x", pady=(8, 0))
    decided = False

    def decide(outcome: str) -> None:
        nonlocal decided
        if decided:
            return
        try:
            _request(
                args.url.rstrip("/") + f"/api/local/approvals/{args.approval_id}",
                token,
                method="POST",
                payload={"outcome": outcome, "confirm": "CONFIRM", "comment": "desktop approval"},
            )
        except (OSError, ValueError, urllib.error.URLError) as exc:
            status.configure(text=f"提交失败，窗口继续等待：{type(exc).__name__}", fg="#f87171")
            return
        decided = True
        root.destroy()

    def close_denied() -> None:
        if not decided:
            decide("deny")
        else:
            root.destroy()

    ttk.Button(buttons, text="拒绝", command=close_denied).pack(side="right", padx=(8, 0))
    ttk.Button(buttons, text="允许本次", command=lambda: decide("allow_once")).pack(side="right")
    root.protocol("WM_DELETE_WINDOW", close_denied)

    def poll() -> None:
        if decided:
            return
        state, _ticket = _probe(args.url, token, args.approval_id, args.session)
        if state == GONE:
            root.destroy()
            return
        if state == OFFLINE:
            status.configure(text="本地连接中断，正在重试……", fg="#f87171")
        else:
            status.configure(text="等待决定；关闭窗口等同于拒绝。", fg="#a1a1aa")
        root.after(800, poll)

    root.after(800, poll)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
