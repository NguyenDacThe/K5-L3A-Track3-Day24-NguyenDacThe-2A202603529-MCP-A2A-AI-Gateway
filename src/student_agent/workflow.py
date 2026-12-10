from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .case_review import ZERO, CaseEvidence, RefundLine, Resolution, money, verify_output
from .fulfillment import review_refund, review_shipment
from .resilience import ResilientGateway
from .trace import TraceWriter

_PAYMENT_CLAIM = re.compile(
    r"\b(?:charge[ds]?|payments?|paid|statement|money|amount taken)\b", re.IGNORECASE
)
_LATE_DELIVERY_CLAIM = re.compile(r"\b(?:late|after the promised date)\b", re.IGNORECASE)
_NONRECEIPT_CLAIM = re.compile(
    r"\b(?:never received|didn't receive|did not receive)\s+(?:(?:the|my)\s+)?(?:order|package)\b",
    re.IGNORECASE,
)
_REFUND_STATUS_CLAIM = re.compile(
    r"\b(?:where is|status of|waiting for|haven't received|when will)\b.{0,60}\brefund\b",
    re.IGNORECASE,
)


async def inspect_order_evidence(
    case: dict[str, Any], gateway: ResilientGateway
) -> dict[str, dict[str, Any]]:
    """Run the CP1 order, payment and shipment lookups for one case."""
    order_id, = case["referenced_order_ids"]
    return {
        tool: await gateway.call(tool, case_id=case["case_id"], order_id=order_id)
        for tool in ("get_order", "get_payments", "get_shipment")
    }


@dataclass(frozen=True)
class Capture:
    reference: str
    authorization: str | None
    amount: Decimal


@dataclass(frozen=True)
class PaymentDecision:
    issue: str
    policy_topic: str
    policy_rule: str
    action: str | None = None
    refunds: tuple[tuple[str, Decimal], ...] = ()


def _captured_payments(rows: list[dict[str, Any]]) -> list[Capture]:
    """Keep distinct captures in chronological order so the first capture is retained."""
    ordered = sorted(
        (row for row in rows if row["status"] == "captured"),
        key=lambda row: (row.get("captured_at") or "", row.get("payment_sequential") or 0),
    )
    captures: dict[str, Capture] = {}
    for row in ordered:
        amount = money(row["payment_value"])
        if amount > ZERO:
            reference = row["payment_reference"]
            captures.setdefault(reference, Capture(reference, row.get("authorization_id"), amount))
    return list(captures.values())


def _assess_payment(
    order_id: str, order_status: str, items: list[dict[str, Any]], captures: list[Capture]
) -> PaymentDecision | None:
    captured_total = sum((capture.amount for capture in captures), ZERO)
    if order_status in {"canceled", "unavailable"}:
        return PaymentDecision(
            f"{order_status}_order_paid", "refund", "canceled_or_unavailable_after_payment",
            action="REFUND_FULL_CAPTURE", refunds=((order_id, captured_total),),
        )

    seen: set[tuple[str, Decimal]] = set()
    duplicates: list[tuple[str, Decimal]] = []
    for capture in captures:
        if capture.authorization:
            key = (capture.authorization, capture.amount)
            if key in seen:
                duplicates.append((capture.reference, capture.amount))
            seen.add(key)
    if duplicates:
        return PaymentDecision(
            "duplicate_charge", "payments", "duplicate_capture",
            action="REFUND_DUPLICATE_CAPTURE", refunds=tuple(duplicates),
        )

    if not items:
        return None
    expected_total = sum(
        (money(item["price"]) + money(item["freight_value"]) for item in items), ZERO
    )
    if captured_total > expected_total:
        return PaymentDecision(
            "payment_mismatch", "payments", "overcharge",
            action="REFUND_OVERCHARGE", refunds=((order_id, captured_total - expected_total),),
        )
    if len(captures) > 1 and captured_total == expected_total:
        return PaymentDecision("valid_split_payment", "payments", "split_payment")
    return None


async def _review_payment(
    evidence: CaseEvidence,
    order_id: str,
    order_status: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    evidence.assign("payment-agent", "RECONCILE_CAPTURES")
    payment_data = await evidence.lookup("payment-agent", "get_payments", order_id=order_id)
    captures = _captured_payments(payment_data.get("payments", []))
    if not captures:
        evidence.handoff("payment-agent", "NO_CAPTURED_PAYMENT")
        return evidence.unresolved("NO_CAPTURED_PAYMENT")
    decision = _assess_payment(order_id, order_status, items, captures)
    if decision is None:
        evidence.handoff("payment-agent", "PAYMENT_ISSUE_UNCONFIRMED")
        return evidence.unresolved("PAYMENT_ISSUE_UNCONFIRMED")
    evidence.handoff("payment-agent", decision.issue.upper())

    policy = await evidence.policy(decision.policy_topic)
    if not policy.get(decision.policy_rule) or (
        decision.policy_topic == "refund" and policy.get("refund_line_entity") != "order_id"
    ):
        return evidence.unresolved("POLICY_UNCONFIRMED")
    return evidence.output(Resolution(
        decision.issue,
        status="action_required" if decision.action else "no_action",
        actions=(decision.action,) if decision.action else (),
        parties=(("unknown", None),) if decision.action else (),
        refunds=tuple(
            RefundLine(decision.policy_rule.upper(), entity_id, amount)
            for entity_id, amount in decision.refunds
        ),
    ))


async def _coordinate(case: dict[str, Any], evidence: CaseEvidence) -> dict[str, Any]:
    order_ids = case.get("referenced_order_ids", [])
    evidence.assign("order-agent", "LOOKUP_ORDER")
    if len(order_ids) != 1:
        evidence.handoff("order-agent", "NO_SINGLE_REFERENCED_ORDER")
        return evidence.unresolved("NO_SINGLE_REFERENCED_ORDER")
    order_id = order_ids[0]
    order = await evidence.lookup("order-agent", "get_order", order_id=order_id)
    if order.get("found") is False:
        evidence.handoff("order-agent", "ORDER_NOT_FOUND")
        return evidence.unresolved("ORDER_NOT_FOUND")

    message = case.get("customer_message", "")
    nonreceipt = bool(_NONRECEIPT_CLAIM.search(message))
    if nonreceipt or _LATE_DELIVERY_CLAIM.search(message):
        evidence.handoff("order-agent", "ORDER_FOUND")
        return await review_shipment(evidence, order, nonreceipt_claim=nonreceipt)
    if _REFUND_STATUS_CLAIM.search(message):
        evidence.handoff("order-agent", "ORDER_FOUND")
        return await review_refund(evidence, order_id, case.get("received_at", ""))
    if _PAYMENT_CLAIM.search(message):
        items = []
        order_status = order["order_status"]
        if order_status != "canceled":
            item_data = await evidence.lookup("order-agent", "get_order_items", order_id=order_id)
            items = item_data.get("items", [])
        if order_status == "unavailable":
            seller_ids = sorted({item["seller_id"] for item in items if item.get("seller_id")})
            for seller_id in seller_ids:
                await evidence.lookup("order-agent", "get_seller", seller_id=seller_id)
        evidence.handoff("order-agent", "ORDER_FOUND")
        return await _review_payment(evidence, order_id, order_status, items)
    if re.search(r"\brefund\b", message, re.IGNORECASE):
        evidence.handoff("order-agent", "ORDER_FOUND")
        return await review_refund(evidence, order_id, case.get("received_at", ""))
    evidence.handoff("order-agent", "ORDER_FOUND")
    return evidence.unresolved("CLAIM_TYPE_UNCONFIRMED")


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinate specialists and verify the result using only evidence for this case."""
    evidence = CaseEvidence(case["case_id"], gateway, trace)
    output = await _coordinate(case, evidence)
    return verify_output(output, evidence)
