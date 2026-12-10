import asyncio
import json
from pathlib import Path

from mcp import Client

from .server import UI_URI, build_server


def test_review_tools_and_idempotent_flag(tmp_path: Path) -> None:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    output = tmp_path / "outputs" / "CASE_001.json"
    output.write_text(json.dumps({
        "case_id": "CASE_001", "assessment": {"primary_issue": "payment_mismatch"},
        "financial_resolution": {"recommended_refund_brl": 5, "refund_lines": []},
        "root_cause_analysis": {"responsible_parties": []}, "data_conflicts": [],
        "evidence_refs": ["ev_linked", "ev_unlinked"],
    }), encoding="utf-8")
    original = output.read_bytes()
    (tmp_path / "traces" / "trace.jsonl").write_text(json.dumps({
        "case_id": "CASE_001", "event_type": "tool_result_consumed", "actor": "payment-agent",
        "evidence_refs": ["ev_linked"], "occurred_at": "2026-12-10T04:00:00Z",
    }) + "\n", encoding="utf-8")

    async def run() -> None:
        async with Client(build_server(tmp_path)) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert tools["review_case"].meta["ui"]["resourceUri"] == UI_URI
            assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
            resource = (await client.read_resource(UI_URI)).contents[0]
            assert resource.mime_type == "text/html;profile=mcp-app"
            assert "ui/initialize" in resource.text
            bad = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert bad.is_error
            review = await client.call_tool("review_case", {"case_id": "CASE_001"})
            assert review.content[0].text
            refs = review.structured_content["evidence_refs"]
            assert refs[0]["agents"] == ["payment-agent"] and refs[0]["linked"]
            assert refs[1]["agents"] == [] and not refs[1]["linked"]
            assert (await client.call_tool("list_cases")).structured_content == {
                "case_ids": ["CASE_001"]
            }
            args = {"case_id": "CASE_001", "reason_code": "VERIFY_SOURCE"}
            first = await client.call_tool("flag_case", args)
            second = await client.call_tool("flag_case", args)
            assert first.structured_content["created"] and not second.structured_content["created"]
            flags = (await client.call_tool("list_flagged")).structured_content["flags"]
            assert len(flags) == 1 and flags[0]["reason_code"] == "VERIFY_SOURCE"
            assert (await client.call_tool("flag_case", {**args, "reason_code": "../bad"})).is_error

    asyncio.run(run())
    assert output.read_bytes() == original
    assert len((tmp_path / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()) == 1
