"""Project workflow activity into AG-UI events."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    StateDeltaEvent,
    StepFinishedEvent,
    StepStartedEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

from student_agent.contracts import Contracts
from student_agent.resilience import EvidenceSource, ResilientGateway, RetryPolicy
from student_agent.trace import TraceWriter

EventSink = Callable[[BaseEvent], None]


@dataclass
class _ToolCall:
    id: str
    name: str
    attempt: int = 1


class ObservingGateway(ResilientGateway):
    def __init__(
        self, source: EvidenceSource, emit: EventSink, policy: RetryPolicy | None = None
    ) -> None:
        self.emit = emit
        self._active: ContextVar[_ToolCall | None] = ContextVar("agui_tool_call", default=None)
        super().__init__(source, policy, sleep=self._retry_sleep)

    async def _retry_sleep(self, delay: float) -> None:
        active = self._active.get()
        if active is not None:
            active.attempt += 1
            self.emit(CustomEvent(name="MCP_RETRY", value={
                "toolCallId": active.id, "tool": active.name, "attempt": active.attempt,
                "delayMs": round(delay * 1000),
            }))
        await asyncio.sleep(delay)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = uuid4().hex
        self.emit(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        safe_args = {"case_id": case_id}
        if tool_name == "get_policy" and "topic" in arguments:
            safe_args["topic"] = arguments["topic"]
        self.emit(ToolCallArgsEvent(tool_call_id=call_id, delta=json.dumps(safe_args)))
        token = self._active.set(_ToolCall(call_id, tool_name))
        summary: dict[str, Any] = {"evidence_ref": None, "domain": None, "found": False}
        try:
            evidence = await super().call(tool_name, case_id=case_id, **arguments)
            data = evidence["data"]
            summary = {
                "evidence_ref": evidence["evidence_ref"],
                "domain": evidence["domain"],
                "found": data.get("found", True) if isinstance(data, dict) else True,
            }
            return evidence
        finally:
            self._active.reset(token)
            self.emit(ToolCallEndEvent(tool_call_id=call_id))
            self.emit(ToolCallResultEvent(
                tool_call_id=call_id, message_id=uuid4().hex, role="tool",
                content=json.dumps(summary),
            ))


class ObservingTrace(TraceWriter):
    def __init__(self, path: Path, contracts: Contracts, emit: EventSink) -> None:
        super().__init__(path, contracts)
        self.send = emit
        self._steps: dict[str, list[str]] = {}
        self._sequence = 0

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = super().emit(**kwargs)
        kind = event["event_type"]
        if kind == "task_assigned":
            actor = event["target"]
            self._sequence += 1
            step = f"{actor}:{self._sequence}"
            self._steps.setdefault(actor, []).append(step)
            self.send(StepStartedEvent(step_name=step))
        elif kind == "handoff" and self._steps.get(event["actor"]):
            step = self._steps[event["actor"]].pop()
            self.send(StepFinishedEvent(step_name=step))
        safe_event = {
            field: event[field]
            for field in ("event_type", "actor", "target", "decision_code", "occurred_at",
                          "tool_name", "evidence_refs")
            if field in event
        }
        patch = {"op": "add", "path": "/timeline/-", "value": safe_event}
        self.send(StateDeltaEvent(delta=[patch]))
        return event

    def finish_steps(self) -> None:
        for steps in self._steps.values():
            for step in reversed(steps):
                self.send(StepFinishedEvent(step_name=step))
        self._steps.clear()
