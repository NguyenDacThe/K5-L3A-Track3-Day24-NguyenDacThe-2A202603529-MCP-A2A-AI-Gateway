from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .contracts import ContractError
from .fallback import insufficient_evidence_output
from .resilience import ResilientGateway
from .trace import TraceWriter

ZERO = Decimal("0.00")
_CENT = Decimal("0.01")
_ENTITY_GROUPS = ("order_ids", "item_ids", "seller_ids", "payment_references", "shipment_ids")


def money(value: object) -> Decimal:
    return Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class RefundLine:
    reason: str
    entity_id: str
    amount: Decimal


@dataclass(frozen=True)
class Resolution:
    issue: str
    status: str = "no_action"
    actions: tuple[str, ...] = ()
    parties: tuple[tuple[str, str | None], ...] = ()
    refunds: tuple[RefundLine, ...] = ()
    conflicts: tuple[dict[str, Any], ...] = ()


@dataclass
class CaseEvidence:
    case_id: str
    gateway: ResilientGateway
    trace: TraceWriter
    results: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict, init=False)

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.case_id, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.case_id, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code)

    async def lookup(self, agent: str, tool: str, **args: str) -> dict[str, Any]:
        evidence = await self.gateway.call(tool, case_id=self.case_id, **args)
        ref = evidence["evidence_ref"]
        data = evidence["data"]
        self.results[ref] = (tool, data)
        self.trace.emit(case_id=self.case_id, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[ref])
        return data

    async def policy(self, topic: str) -> dict[str, Any]:
        self.assign("policy-agent", f"LOOKUP_{topic.upper()}_POLICY")
        result = await self.lookup("policy-agent", "get_policy", topic=topic)
        self.handoff("policy-agent", f"{topic.upper()}_POLICY_RECEIVED")
        return result

    def unresolved(self, reason: str) -> dict[str, Any]:
        return insufficient_evidence_output(self.case_id, reason=reason, evidence_refs=self.results)

    def entities(self, refs: Iterable[str]) -> dict[str, set[str]]:
        entities: dict[str, set[str]] = {
            group: set() for group in (*_ENTITY_GROUPS, "refund_ids", "carrier_ids")
        }
        for ref in refs:
            tool, data = self.results[ref]
            if data.get("found") is False:
                continue
            if tool == "get_order":
                entities["order_ids"].add(data["order_id"])
            elif tool == "get_order_items":
                entities["item_ids"].update(item["item_id"] for item in data["items"])
                entities["seller_ids"].update(item["seller_id"] for item in data["items"])
            elif tool == "get_payments":
                entities["payment_references"].update(
                    payment["payment_reference"] for payment in data["payments"]
                    if payment["status"] == "captured"
                )
            elif tool == "get_shipment":
                if data.get("shipment_id"):
                    entities["shipment_ids"].add(data["shipment_id"])
                if data.get("carrier_id"):
                    entities["carrier_ids"].add(data["carrier_id"])
            elif tool == "get_refunds":
                entities["refund_ids"].update(refund["refund_id"] for refund in data["refunds"])
                entities["payment_references"].update(
                    refund["payment_reference"] for refund in data["refunds"]
                    if refund.get("payment_reference")
                )
        return entities

    def output(self, resolution: Resolution) -> dict[str, Any]:
        if len(resolution.refunds) > 10:
            return self.unresolved("REFUND_LINE_LIMIT_EXCEEDED")
        entities = self.entities(self.results)
        refund_total = sum((line.amount for line in resolution.refunds), ZERO)
        return {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": self.case_id,
            "assessment": {
                "primary_issue": resolution.issue,
                "case_status": resolution.status,
                "confidence": 0.95,
            },
            "affected_entities": {
                group: sorted(entities[group])[:20] for group in _ENTITY_GROUPS
            },
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": resolution.issue.upper(), "rank": 1}],
                "responsible_parties": [
                    {"party_type": party, "party_id": entity_id}
                    for party, entity_id in resolution.parties
                ],
            },
            "evidence_refs": list(self.results),
            "data_conflicts": list(resolution.conflicts),
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": float(refund_total),
                "refund_lines": [
                    {"reason_code": line.reason, "amount_brl": float(line.amount),
                     "entity_id": line.entity_id}
                    for line in resolution.refunds
                ],
            },
            "resolution_actions": list(resolution.actions),
        }


def _verification_failure(output: dict[str, Any], evidence: CaseEvidence) -> str | None:
    try:
        evidence.trace.contracts.validate_output(output, "draft output")
    except ContractError:
        return "INVALID_OUTPUT_SCHEMA"

    refs = set(output["evidence_refs"])
    assessment = output["assessment"]
    no_evidence = assessment["primary_issue"] == "insufficient_evidence"
    if output["case_id"] != evidence.case_id or not refs <= evidence.results.keys():
        return "EVIDENCE_SCOPE_MISMATCH"
    if not refs and not no_evidence:
        return "MISSING_SUPPORTING_EVIDENCE"
    if any(
        not set(claim["evidence_refs"]) <= refs for claim in output.get("claim_assessments", [])
    ):
        return "CLAIM_EVIDENCE_MISMATCH"

    entities = evidence.entities(refs)
    if any(not set(ids) <= entities[group] for group, ids in output["affected_entities"].items()):
        return "ENTITY_SCOPE_MISMATCH"
    parties = output["root_cause_analysis"]["responsible_parties"]
    if any(
        party["party_type"] == "seller" and party["party_id"] not in entities["seller_ids"]
        for party in parties
    ):
        return "SELLER_SCOPE_MISMATCH"
    if any(
        party["party_type"] == "logistics_provider" and party["party_id"] is not None
        and party["party_id"] not in entities["carrier_ids"]
        for party in parties
    ):
        return "CARRIER_SCOPE_MISMATCH"
    if any(
        conflict["selected_source"] is not None
        and conflict["selected_source"] not in conflict["sources"]
        for conflict in output["data_conflicts"]
    ):
        return "CONFLICT_SOURCE_MISMATCH"

    finance = output["financial_resolution"]
    total = money(finance["recommended_refund_brl"])
    lines = finance["refund_lines"]
    if total != sum((money(line["amount_brl"]) for line in lines), ZERO):
        return "REFUND_TOTAL_MISMATCH"
    refund_targets = entities["order_ids"] | entities["payment_references"] | entities["refund_ids"]
    if any(line["entity_id"] not in refund_targets for line in lines):
        return "REFUND_ENTITY_SCOPE_MISMATCH"

    status = assessment["case_status"]
    if ((status != "action_required" and total > ZERO)
            or (status == "action_required" and not output["resolution_actions"])):
        return "ACTION_STATUS_MISMATCH"
    if no_evidence and (status != "needs_investigation" or assessment["confidence"] > 0.4):
        return "INSUFFICIENT_EVIDENCE_CONFIDENCE_MISMATCH"
    return None


def verify_output(output: dict[str, Any], evidence: CaseEvidence) -> dict[str, Any]:
    """Validate a draft within its case and emit one verifier result before finalization."""
    failure = _verification_failure(output, evidence)
    if failure:
        output = evidence.unresolved(failure)
    evidence.trace.emit(
        case_id=evidence.case_id, event_type="verification_completed", actor="verifier",
        decision_code=f"FALLBACK_{failure}" if failure else "PASS",
        evidence_refs=output["evidence_refs"][:20],
    )
    return output
