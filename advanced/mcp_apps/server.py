"""Read-only case reviews and a separate store for human flags."""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any

from mcp.server import MCPServer
from mcp.server.apps import Apps
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
REASON_CODE = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")


class ReviewStore:
    def __init__(self, root: Path, flags_path: Path | None = None) -> None:
        self.outputs = (root / "outputs").resolve()
        self.trace = root / "traces" / "trace.jsonl"
        self.flags = flags_path if flags_path is not None else root / "review" / "flags.jsonl"
        self._flag_lock = Lock()

    def _case_path(self, case_id: str) -> Path:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ValueError("Invalid case_id")
        path = (self.outputs / f"{case_id}.json").resolve()
        if not path.is_relative_to(self.outputs) or not path.is_file():
            raise ValueError("Case output not found")
        return path

    def case_ids(self) -> list[str]:
        return sorted(
            path.stem for path in self.outputs.glob("*.json")
            if CASE_ID_PATTERN.fullmatch(path.stem) and path.is_file()
            and path.resolve().is_relative_to(self.outputs)
        )

    def review(self, case_id: str) -> dict[str, Any]:
        output = json.loads(self._case_path(case_id).read_text(encoding="utf-8"))
        if output["case_id"] != case_id:
            raise ValueError("Case output has a different case_id")
        timeline = []
        agents: dict[str, set[str]] = defaultdict(set)
        with self.trace.open(encoding="utf-8") as trace:
            for line in trace:
                event = json.loads(line)
                if event["case_id"] != case_id:
                    continue
                timeline.append({
                    key: event[key]
                    for key in ("actor", "event_type", "decision_code", "occurred_at", "tool_name")
                    if key in event
                })
                if event["event_type"] == "tool_result_consumed":
                    for ref in event.get("evidence_refs", []):
                        agents[ref].add(event["actor"])
        return {
            "case_id": case_id,
            "assessment": output["assessment"],
            "financial_resolution": output["financial_resolution"],
            "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
            "data_conflicts": output["data_conflicts"],
            "timeline": timeline,
            "evidence_refs": [
                {"evidence_ref": ref, "agents": sorted(agents[ref]), "linked": bool(agents[ref])}
                for ref in output["evidence_refs"]
            ],
        }

    def list_flags(self) -> list[dict[str, str]]:
        if not self.flags.exists():
            return []
        with self.flags.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle]

    def flag(self, case_id: str, reason_code: str) -> dict[str, Any]:
        self._case_path(case_id)
        if not REASON_CODE.fullmatch(reason_code):
            raise ValueError("Invalid reason_code")
        with self._flag_lock:
            rows = self.list_flags()
            for row in rows:
                if (row["case_id"], row["reason_code"]) == (case_id, reason_code):
                    return {**row, "created": False}
            flag = {
                "case_id": case_id,
                "reason_code": reason_code,
                "flagged_at": datetime.now(UTC).isoformat(),
            }
            self.flags.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.flags.parent, delete=False
            ) as handle:
                staged = Path(handle.name)
                try:
                    for row in [*rows, flag]:
                        handle.write(json.dumps(row) + "\n")
                except Exception:
                    handle.close()
                    staged.unlink()
                    raise
            try:
                staged.replace(self.flags)
            finally:
                staged.unlink(missing_ok=True)
            return {**flag, "created": True}


def _result(text: str, data: dict[str, Any]) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=data)


def build_server(root: Path, flags_path: Path | None = None) -> MCPServer:
    store = ReviewStore(root, flags_path)
    apps = Apps()
    apps.add_html_resource(
        UI_URI, Path(__file__).with_name("review.html").read_text(encoding="utf-8"),
        name="case-review", title="Duyệt hồ sơ khiếu nại",
    )

    @apps.tool(resource_uri=UI_URI)
    def review_case(case_id: str) -> CallToolResult:
        """Read a case assessment, timeline, and evidence links."""
        review = store.review(case_id)
        issue = review["assessment"]["primary_issue"]
        refund = review["financial_resolution"]["recommended_refund_brl"]
        unlinked = sum(not ref["linked"] for ref in review["evidence_refs"])
        return _result(
            f"{case_id}: {issue}. Recommended refund: {refund:.2f} BRL. "
            f"{unlinked} unlinked evidence reference(s).",
            review,
        )

    @apps.tool(resource_uri=UI_URI, visibility=["app"])
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        """Record a human review flag for a case."""
        flag = store.flag(case_id, reason_code)
        return _result(f"Review flag for {case_id}: {reason_code}.", flag)

    server = MCPServer("case-review", extensions=[apps])

    @server.tool()
    def list_cases() -> CallToolResult:
        """List cases with saved outputs."""
        case_ids = store.case_ids()
        return _result(f"{len(case_ids)} saved cases.", {"case_ids": case_ids})

    @server.tool()
    def list_flagged() -> CallToolResult:
        """List flags recorded by human reviewers."""
        flags = store.list_flags()
        return _result(f"{len(flags)} saved review flags.", {"flags": flags})

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Day 24 MCP Apps case review over stdio")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--flags-path", type=Path)
    args = parser.parse_args()
    build_server(args.root, args.flags_path).run()
