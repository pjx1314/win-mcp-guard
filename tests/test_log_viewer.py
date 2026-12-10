from __future__ import annotations

from win_mcp_guard.log_viewer import new_event_lines


def _event(timestamp: float, summary: str) -> dict:
    return {
        "timestamp": timestamp,
        "time_str": "10:00:00",
        "kind": "tool_call",
        "tool": "echo",
        "outcome": "allow",
        "summary": summary,
    }


def test_event_lines_are_deduplicated_across_polls():
    events = [_event(1.0, "a")]
    lines, seen = new_event_lines(set(), events)
    assert lines == ["[10:00:00] [ALLOW   ] echo: a"]

    again, seen = new_event_lines(seen, events)
    assert again == []

    lines, _ = new_event_lines(seen, [*events, _event(2.0, "b")])
    assert lines == ["[10:00:00] [ALLOW   ] echo: b"]


def test_event_lines_follow_ring_buffer_rotation():
    _, seen = new_event_lines(set(), [_event(1.0, "old")])
    lines, _ = new_event_lines(seen, [_event(2.0, "new")])
    assert lines == ["[10:00:00] [ALLOW   ] echo: new"]
