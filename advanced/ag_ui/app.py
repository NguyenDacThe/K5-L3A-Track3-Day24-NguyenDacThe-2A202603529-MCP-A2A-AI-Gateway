"""AG-UI transport and same-thread answers based on the last validated output."""

from __future__ import annotations

import argparse
import asyncio
import logging
import unicodedata
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any
from uuid import uuid4

import uvicorn
from ag_ui.core import (
    BaseEvent,
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from student_agent.cases import CaseSet, load_case_set
from student_agent.cli import Solver
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import EvidenceSource, GatewayError, RetryPolicy
from student_agent.workflow import solve_case

from .observing import EventSink, ObservingGateway, ObservingTrace

_WEB_DIR = Path(__file__).with_name("web")
_LOG = logging.getLogger(__name__)
GatewayFactory = Callable[[], AbstractAsyncContextManager[EvidenceSource]]


def _send_text(emit: EventSink, text: str) -> None:
    message_id = uuid4().hex
    emit(TextMessageStartEvent(message_id=message_id, role="assistant"))
    emit(TextMessageContentEvent(message_id=message_id, delta=text))
    emit(TextMessageEndEvent(message_id=message_id))


def _answer(output: dict[str, Any], query: str) -> str:
    normalized = unicodedata.normalize("NFKD", query.casefold().replace("đ", "d"))
    question = "".join(char for char in normalized if not unicodedata.combining(char))
    amount = output["financial_resolution"]["recommended_refund_brl"]
    if any(term in question for term in ("hoan", "bao nhieu", "refund")):
        return f"Khoản hoàn đề xuất cho {output['case_id']} là {amount:.2f} BRL."
    if any(term in question for term in ("trach nhiem", "ai chiu", "responsib")):
        parties = output["root_cause_analysis"]["responsible_parties"]
        labels = {
            "seller": "người bán", "logistics_provider": "hãng vận chuyển",
            "payment_provider": "đơn vị thanh toán", "platform": "nền tảng",
            "customer": "khách hàng", "unknown": "chưa xác định",
        }
        values = [labels[p["party_type"]] + (f" ({p['party_id']})" if p["party_id"] else "")
                  for p in parties]
        return "Bên chịu trách nhiệm theo kết quả: " + (", ".join(values) or "chưa xác định") + "."
    if any(term in question for term in ("bang chung", "evidence", "ref nao")):
        refs = output["evidence_refs"]
        return "Các evidence được trích dẫn: " + (", ".join(refs) if refs else "chưa có") + "."
    assessment = output["assessment"]
    return (
        f"Hồ sơ {output['case_id']} có kết luận {assessment['primary_issue']}, "
        f"độ tin cậy {assessment['confidence']:.0%} và khoản hoàn đề xuất {amount:.2f} BRL."
    )


class InvestigationAgent:
    def __init__(
        self, case_set: CaseSet, contracts: Contracts, source: GatewayFactory, trace_path: Path,
        solver: Solver, retry_policy: RetryPolicy | None,
    ) -> None:
        self.case_set = case_set
        self.contracts = contracts
        self.source = source
        self.trace_path = trace_path
        self.solver = solver
        self.retry_policy = retry_policy
        self._outputs: dict[str, dict[str, Any]] = {}
        self._active: set[str] = set()

    async def stream(self, request: RunAgentInput, encoder: EventEncoder) -> AsyncIterator[str]:
        queue: asyncio.Queue[BaseEvent] = asyncio.Queue()
        yield encoder.encode(RunStartedEvent(thread_id=request.thread_id, run_id=request.run_id))
        worker = asyncio.create_task(self._run(request, queue.put_nowait))
        try:
            while True:
                event = await queue.get()
                yield encoder.encode(event)
                if event.type in {EventType.RUN_FINISHED, EventType.RUN_ERROR}:
                    break
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    async def _run(self, request: RunAgentInput, emit: EventSink) -> None:
        thread_id = request.thread_id
        if thread_id in self._active:
            emit(RunErrorEvent(message="Hãy đợi lượt điều tra hiện tại.", code="THREAD_BUSY"))
            return
        self._active.add(thread_id)
        trace: ObservingTrace | None = None
        try:
            props = request.forwarded_props
            case_id = props.get("caseId") if isinstance(props, dict) else None
            if case_id is None:
                output = self._outputs.get(thread_id)
                question = next(
                    (message.content for message in reversed(request.messages)
                     if message.role == "user" and isinstance(message.content, str)), ""
                )
                if output is None or not question.strip():
                    emit(RunErrorEvent(
                        message="Hãy điều tra một hồ sơ rồi nhập câu hỏi.", code="CHAT_NO_CONTEXT",
                    ))
                    return
                _send_text(emit, _answer(output, question))
            else:
                if not isinstance(case_id, str) or case_id not in self.case_set.cases:
                    emit(RunErrorEvent(message="Mã hồ sơ không tồn tại.", code="UNKNOWN_CASE"))
                    return
                self._outputs.pop(thread_id, None)
                emit(StateSnapshotEvent(snapshot={
                    "caseId": case_id, "status": "running", "timeline": [], "output": None,
                }))
                trace = ObservingTrace(self.trace_path, self.contracts, emit)
                trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                async with self.source() as source:
                    gateway = ObservingGateway(source, emit, self.retry_policy)
                    output = await self.solver(self.case_set.cases[case_id], gateway, trace)
                self.contracts.validate_output(output, "AG-UI output")
                if output["case_id"] != case_id:
                    raise ValueError("Mismatched output case_id")
                trace.finish_steps()
                trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
                self._outputs[thread_id] = output
                emit(StateDeltaEvent(delta=[
                    {"op": "replace", "path": "/output", "value": output},
                    {"op": "replace", "path": "/status", "value": "done"},
                ]))
                _send_text(emit, _answer(output, ""))
            emit(RunFinishedEvent(thread_id=thread_id, run_id=request.run_id))
        except Exception as exc:
            if trace is not None:
                trace.finish_steps()
                emit(StateDeltaEvent(delta=[
                    {"op": "replace", "path": "/status", "value": "error"},
                ]))
            if isinstance(exc, NotImplementedError):
                message = "solve_case chưa được triển khai."
            elif isinstance(exc, GatewayError):
                message = f"Tool MCP {exc.tool_name} dừng sau {exc.attempts} lần thử ({exc.kind})."
            else:
                _LOG.exception("AG-UI investigation failed")
                message = "Lượt điều tra thất bại. Kiểm tra log của server."
            emit(RunErrorEvent(message=message, code=type(exc).__name__))
        finally:
            self._active.discard(thread_id)


def create_app(
    root: Path, *, case_set: CaseSet | None = None, source: GatewayFactory | None = None,
    trace_path: Path | None = None, solver: Solver = solve_case,
    retry_policy: RetryPolicy | None = None,
) -> Starlette:
    contracts = Contracts(root / "contracts" / "schemas")

    def live_source() -> AbstractAsyncContextManager[EvidenceSource]:
        settings = Settings.load(root)
        return connect_gateway(settings.mcp_endpoint, settings.team_api_key, contracts)

    cases = case_set or load_case_set(root)
    agent = InvestigationAgent(
        cases, contracts, source or live_source,
        trace_path or root / "traces" / "agui-trace.jsonl", solver, retry_policy,
    )

    async def index(request: Request) -> FileResponse:
        return FileResponse(_WEB_DIR / "index.html")

    async def list_cases(request: Request) -> JSONResponse:
        return JSONResponse({"case_ids": list(cases.case_ids)})

    async def run(request: Request) -> Response:
        try:
            data = RunAgentInput.model_validate(await request.json())
        except (ValueError, ValidationError):
            return JSONResponse({"error": "Invalid RunAgentInput"}, status_code=422)
        encoder = EventEncoder()
        return StreamingResponse(
            agent.stream(data, encoder), media_type=encoder.get_content_type(),
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return Starlette(routes=[
        Route("/", index),
        Route("/cases", list_cases),
        Route("/run", run, methods=["POST"]),
        Mount("/assets", StaticFiles(directory=_WEB_DIR)),
    ])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Day 24 AG-UI investigation")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--port", type=int, default=8102)
    args = parser.parse_args()
    uvicorn.run(create_app(args.root), host="127.0.0.1", port=args.port)
