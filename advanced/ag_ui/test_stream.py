import json
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.testclient import TestClient

from student_agent.cases import CaseSet
from student_agent.resilience import RetryPolicy

from .app import create_app

ROOT = Path(__file__).resolve().parents[2]
CASE = "CASE_001"


class MockSource:
    calls = 0

    async def call(self, tool_name, *, case_id, **arguments):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("503 service unavailable")
        data = {
            "get_order": ("order", {"order_id": "order-1", "order_status": "canceled"}),
            "get_payments": ("payment", {"payments": [{
                "status": "captured", "payment_reference": "payment-1", "payment_value": 12.5,
            }]}),
            "get_policy": ("policy", {"canceled_or_unavailable_after_payment": "Full refund",
                                      "refund_line_entity": "order_id"}),
        }
        domain, payload = data[tool_name]
        return {"evidence_ref": f"ev_SIM_{self.calls:024d}", "domain": domain,
                "data": {**payload, "customer_name": "PRIVATE_CUSTOMER"}}


def _app(path, **kwargs):
    fake = MockSource()

    @asynccontextmanager
    async def source():
        yield fake

    cases = CaseSet("test", "l3a", (CASE,), {CASE: {
        "case_id": CASE, "referenced_order_ids": ["order-1"],
        "customer_message": "My order was canceled but I was charged.",
    }})
    app = create_app(ROOT, case_set=cases, source=source, trace_path=path,
                     retry_policy=RetryPolicy(base_delay=0, jitter=0), **kwargs)
    return TestClient(app), fake


def _events(client, run_id, props, messages=()):
    response = client.post("/run", json={
        "threadId": "thread-1", "runId": run_id, "forwardedProps": props,
        "messages": list(messages),
    })
    assert response.is_success and "text/event-stream" in response.headers["content-type"]
    assert "PRIVATE_CUSTOMER" not in response.text
    return [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]


def test_investigation_order_state_and_followup(tmp_path):
    trace = tmp_path / "agui-trace.jsonl"
    client, source = _app(trace)
    with client:
        events = _events(client, "run-1", {"caseId": CASE})
        assert events[0]["type"] == "RUN_STARTED" and events[-1]["type"] == "RUN_FINISHED"
        assert sum(e["type"] in {"RUN_FINISHED", "RUN_ERROR"} for e in events) == 1
        tools, steps, messages = defaultdict(list), defaultdict(list), defaultdict(list)
        state = {}
        for event in events:
            kind = event["type"]
            if kind.startswith("TOOL_CALL_"):
                tools[event["toolCallId"]].append(kind)
                if kind == "TOOL_CALL_RESULT":
                    assert set(json.loads(event["content"])) == {"evidence_ref", "domain", "found"}
            if kind.startswith("TEXT_MESSAGE_"):
                messages[event["messageId"]].append(kind)
            if kind.startswith("STEP_"):
                steps[event["stepName"]].append(kind)
            if kind == "STATE_SNAPSHOT":
                state = event["snapshot"]
            if kind == "STATE_DELTA":
                for patch in event["delta"]:
                    if patch["path"] == "/timeline/-":
                        assert patch["op"] == "add"
                        state["timeline"].append(patch["value"])
                    else:
                        assert patch["op"] == "replace"
                        state[patch["path"][1:]] = patch["value"]
        assert len(tools) == 3 and all(chain == [
            "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT",
        ] for chain in tools.values())
        assert steps and all(chain == ["STEP_STARTED", "STEP_FINISHED"] for chain in steps.values())
        assert list(messages.values()) == [[
            "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END",
        ]]
        assert any(event.get("name") == "MCP_RETRY" for event in events)
        assert state["status"] == "done" and state["output"]["case_id"] == CASE
        assert {row["event_type"] for row in state["timeline"]} >= {
            "case_received", "task_assigned", "handoff", "verification_completed", "case_finalized",
        }
        assert "case_finalized" in trace.read_text(encoding="utf-8")
        calls = source.calls
        chat = _events(client, "run-2", {}, [{"id": "question", "role": "user",
                                              "content": "Hoàn bao nhiêu?"}])
        assert [e["type"] for e in chat] == [
            "RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END",
            "RUN_FINISHED",
        ]
        assert "12.50 BRL" in chat[2]["delta"] and source.calls == calls


def test_solver_exception_ends_stream(tmp_path):
    async def broken(case, gateway, trace):
        trace.emit(case_id=CASE, event_type="task_assigned", actor="coordinator", target="order")
        raise NotImplementedError

    client, _ = _app(tmp_path / "trace.jsonl", solver=broken)
    with client:
        events = _events(client, "failure", {"caseId": CASE})
    assert events[0]["type"] == "RUN_STARTED" and events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "NotImplementedError"
    assert "RUN_FINISHED" not in {event["type"] for event in events}
    steps = [event for event in events if event["type"].startswith("STEP_")]
    assert [event["type"] for event in steps] == ["STEP_STARTED", "STEP_FINISHED"]
    assert steps[0]["stepName"] == steps[1]["stepName"]
