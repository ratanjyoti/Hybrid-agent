"""Reduce a session's events to transcript items (`GET /sessions/{id}/transcript`, plan 4.5).

The web app has the same reducer for live events (M6); this one serves page loads and history. Items keep the order
of their first event; later events update them in place (deltas append to a message, tool output to a tool call).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TOOL_OUTPUT_CHARS = 50_000


@dataclass
class Transcript:
    items: list[dict[str, Any]] = field(default_factory=list)
    status: str | None = None
    status_reason: str | None = None
    cost: dict[str, Any] | None = None
    last_seq: int = 0
    _index: dict[str, dict[str, Any]] = field(default_factory=dict)

    def _item(self, key: str, kind: str, seq: int, **init: Any) -> dict[str, Any]:
        item = self._index.get(key)
        if item is None:
            item = {"kind": kind, "seq": seq, **init}
            self._index[key] = item
            self.items.append(item)
        return item

    def add(self, seq: int, type_: str, p: dict[str, Any]) -> None:
        self.last_seq = max(self.last_seq, seq)
        handler = getattr(self, "_on_" + type_.replace(".", "_"), None)
        if handler is not None:
            handler(seq, p)

    # -------------------------------------------------------------- messages
    def _on_message_created(self, seq: int, p: dict[str, Any]) -> None:
        content = p.get("content") or {}
        item = self._item(f"msg:{p['message_id']}", "message", seq, id=p["message_id"], role=p.get("role"))
        item.update(text=content.get("text", ""), mode=content.get("mode"), streaming=False)

    def _on_message_delta(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(
            f"msg:{p['message_id']}",
            "message",
            seq,
            id=p["message_id"],
            role="assistant",
            text="",
            streaming=True,
        )
        item["text"] = item.get("text", "") + p.get("text", "")
        item["run_id"] = p.get("run_id")

    def _on_message_completed(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"msg:{p['message_id']}", "message", seq, id=p["message_id"], role="assistant")
        item.update(
            text=p.get("text", ""), streaming=False, run_id=p.get("run_id"), model_id=p.get("model_id")
        )

    # -------------------------------------------------------------- runs and tools
    def _on_run_started(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"run:{p['run_id']}", "run", seq, id=p["run_id"])
        item.update({k: p.get(k) for k in ("role", "tier", "model_id", "display_name", "task_id", "warning")})
        item.update(run_kind=p.get("kind"), status="running")

    def _on_run_completed(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"run:{p['run_id']}", "run", seq, id=p["run_id"])
        item.update({k: p.get(k) for k in ("outcome", "reason", "summary", "steps", "cost_usd", "model_id")})
        item["status"] = "done"
        for other in self.items:  # tool calls a run left open (stopped or interrupted) end with it
            if (
                other["kind"] == "tool"
                and other.get("run_id") == p["run_id"]
                and other.get("status") == "running"
            ):
                other["status"] = "interrupted" if p.get("outcome") == "interrupted" else "cancelled"

    def _on_tool_started(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"tool:{p['call_id']}", "tool", seq, id=p["call_id"], output="", truncated=False)
        item.update(
            run_id=p.get("run_id"),
            tool=p.get("tool"),
            args_summary=p.get("args_summary"),
            source=p.get("source", "agent"),
            status="running",
        )

    def _on_tool_output(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"tool:{p['call_id']}", "tool", seq, id=p["call_id"], output="", truncated=False)
        if len(item["output"]) < TOOL_OUTPUT_CHARS:
            item["output"] = (item["output"] + p.get("chunk", ""))[:TOOL_OUTPUT_CHARS]
        else:
            item["truncated"] = True

    def _on_tool_completed(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"tool:{p['call_id']}", "tool", seq, id=p["call_id"], output="", truncated=False)
        item.update({k: p.get(k) for k in ("status", "exit_code", "summary", "duration_ms")})

    def _on_file_changed(self, seq: int, p: dict[str, Any]) -> None:
        key = f"file:{p.get('call_id') or seq}:{p['path']}"
        self._item(
            key,
            "file",
            seq,
            **{k: p.get(k) for k in ("path", "change", "additions", "deletions", "call_id", "diff")},
        )

    def _on_todo_updated(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"todo:{p['run_id']}", "todo", seq, run_id=p["run_id"])
        item["items"] = p.get("items") or []

    # -------------------------------------------------------------- routing, plans, tasks
    def _on_routing_decision(self, seq: int, p: dict[str, Any]) -> None:
        self._item(f"routing:{seq}", "routing", seq, **p)

    def _on_escalation(self, seq: int, p: dict[str, Any]) -> None:
        self._item(f"escalation:{seq}", "escalation", seq, **p)

    def _on_session_project(self, seq: int, p: dict[str, Any]) -> None:
        self._item(f"project:{seq}", "project", seq, **p)

    def _on_plan_proposed(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"plan:{p['plan_id']}", "plan", seq, id=p["plan_id"])
        item.update(p, status="draft")

    def _on_plan_decided(self, seq: int, p: dict[str, Any]) -> None:
        self._item(f"plan:{p['plan_id']}", "plan", seq, id=p["plan_id"])["status"] = p.get("status")

    def _on_approval_requested(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"approval:{p['approval_id']}", "approval", seq, id=p["approval_id"])
        item.update(approval_kind=p.get("kind"), payload=p.get("payload"), status=p.get("status"))

    def _on_approval_decided(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"approval:{p['approval_id']}", "approval", seq, id=p["approval_id"])
        item["status"] = p.get("status")
        if p.get("payload"):  # ADR 0053: the user's answer to the agent's question
            item["payload"] = {**(item.get("payload") or {}), **p["payload"]}

    def _on_task_status(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"task:{p['task_id']}", "task", seq, id=p["task_id"])
        item.update(p)

    def _on_verification_started(self, seq: int, p: dict[str, Any]) -> None:
        item = self._item(f"verify:{p['task_id']}:{p['stage']}:{seq}", "verification", seq)
        item.update(p)
        self._index[f"verify:{p['task_id']}:{p['stage']}"] = item

    def _on_verification_completed(self, seq: int, p: dict[str, Any]) -> None:
        item = self._index.get(f"verify:{p['task_id']}:{p['stage']}") or self._item(
            f"verify:{p['task_id']}:{p['stage']}:{seq}", "verification", seq
        )
        item.update(p)

    # -------------------------------------------------------------- session state
    def _on_cost_updated(self, seq: int, p: dict[str, Any]) -> None:
        self.cost = dict(p)

    def _on_session_status(self, seq: int, p: dict[str, Any]) -> None:
        self.status, self.status_reason = p.get("status"), p.get("reason")

    def _on_session_summary(self, seq: int, p: dict[str, Any]) -> None:
        self._item(f"summary:{seq}", "summary", seq, **p)

    def _on_error(self, seq: int, p: dict[str, Any]) -> None:
        self._item(f"error:{seq}", "error", seq, **p)

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": self.items,
            "last_seq": self.last_seq,
            "status": self.status,
            "status_reason": self.status_reason,
            "cost": self.cost,
        }


def reduce_events(events: list[tuple[int, str, dict[str, Any]]]) -> Transcript:
    t = Transcript()
    for seq, type_, payload in events:
        t.add(seq, type_, payload)
    return t
