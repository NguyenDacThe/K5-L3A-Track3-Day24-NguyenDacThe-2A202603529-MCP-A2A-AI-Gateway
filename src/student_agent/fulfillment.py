from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from .case_review import ZERO, CaseEvidence, RefundLine, Resolution, money


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=UTC)


async def review_shipment(
    evidence: CaseEvidence, order: dict[str, Any], *, nonreceipt_claim: bool
) -> dict[str, Any]:
    order_id = order["order_id"]
    evidence.assign("shipment-agent", "CHECK_DELIVERY")
    shipment = await evidence.lookup("shipment-agent", "get_shipment", order_id=order_id)
    delivered = _timestamp(shipment.get("delivered_at"))
    if shipment.get("found") is False or delivered is None:
        evidence.handoff("shipment-agent", "DELIVERY_UNCONFIRMED")
        return evidence.unresolved("DELIVERY_UNCONFIRMED")
    evidence.handoff("shipment-agent", "CARRIER_DELIVERY_RECORDED")

    conflicts: tuple[dict[str, Any], ...] = ()
    order_delivered = _timestamp(order.get("order_delivered_customer_date"))
    if order_delivered is not None and delivered != order_delivered:
        source_policy = await evidence.policy("data_sources")
        if not source_policy.get("delivery_date"):
            return evidence.unresolved("DELIVERY_SOURCE_UNCONFIRMED")
        conflicts = ({
            "field": "delivered_at",
            "sources": ["order", "shipment"],
            "selected_source": "shipment",
            "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
        },)

    policy = await evidence.policy("late_delivery")
    promised = _timestamp(order.get("order_estimated_delivery_date"))
    if promised is None:
        promised = _timestamp(shipment.get("estimated_delivery_date"))
    if not policy.get("definition") or (promised is None and not nonreceipt_claim):
        return evidence.unresolved("DELIVERY_DEADLINE_UNCONFIRMED")
    # The delivery SLA compares calendar dates. The carrier handoff compares full timestamps.
    if nonreceipt_claim or (promised is not None and delivered.date() <= promised.date()):
        return evidence.output(Resolution("unsupported_claim", conflicts=conflicts))

    evidence.assign("order-agent", "LOOKUP_SHIPPING_LIMITS_AND_FREIGHT")
    item_data = await evidence.lookup("order-agent", "get_order_items", order_id=order_id)
    items = item_data.get("items", [])
    evidence.handoff("order-agent", "ITEMS_RECEIVED")
    deadlines = [_timestamp(item.get("shipping_limit_date")) for item in items]
    valid_deadlines = [deadline for deadline in deadlines if deadline is not None]
    handed_to_carrier = _timestamp(shipment.get("handed_to_carrier_at"))
    if (not items or len(valid_deadlines) != len(items) or handed_to_carrier is None
            or not policy.get("responsibility") or not policy.get("compensation")
            or any(item.get("freight_value") is None for item in items)):
        return evidence.unresolved("LATE_DELIVERY_CAUSE_OR_FREIGHT_UNCONFIRMED")

    if handed_to_carrier > max(valid_deadlines):
        issue = "late_delivery_seller"
        seller_ids = sorted({item["seller_id"] for item in items})
        parties = tuple(("seller", seller_id) for seller_id in seller_ids[:5])
    else:
        issue = "late_delivery_logistics"
        parties = (("logistics_provider", shipment.get("carrier_id")),)

    freight = sum((money(item["freight_value"]) for item in items), ZERO)
    if freight <= ZERO:
        return evidence.output(Resolution(issue, parties=parties, conflicts=conflicts))
    return evidence.output(Resolution(
        issue,
        status="action_required",
        actions=("REFUND_FREIGHT",),
        parties=parties,
        refunds=(RefundLine("LATE_DELIVERY_FREIGHT", order_id, freight),),
        conflicts=conflicts,
    ))


def _within_refund_sla(refund: dict[str, Any], received_at: datetime, days: int) -> bool:
    requested = _timestamp(refund.get("requested_at"))
    return requested is not None and requested <= received_at <= requested + timedelta(days=days)


async def review_refund(
    evidence: CaseEvidence, order_id: str, received_at: str
) -> dict[str, Any]:
    evidence.assign("refund-agent", "CHECK_REFUND_STATUS")
    data = await evidence.lookup("refund-agent", "get_refunds", order_id=order_id)
    refunds = data.get("refunds", [])
    if data.get("found") is False or not refunds:
        evidence.handoff("refund-agent", "REFUND_NOT_FOUND")
        return evidence.unresolved("REFUND_NOT_FOUND")
    evidence.handoff("refund-agent", "REFUND_RECORDS_RECEIVED")

    policy = await evidence.policy("refund_sla")
    statuses = {refund["status"] for refund in refunds}
    if statuses == {"pending"}:
        days = policy.get("processing_days")
        received = _timestamp(received_at)
        if (isinstance(days, int) and days > 0 and received is not None
                and policy.get("pending_within_sla")
                and all(_within_refund_sla(refund, received, days) for refund in refunds)):
            return evidence.output(Resolution(
                "refund_pending", actions=("INFORM_REFUND_EXPECTED_DATE",)
            ))
        return evidence.unresolved("REFUND_SLA_UNCONFIRMED")

    if statuses == {"failed"} and policy.get("failed_refund"):
        lines = tuple(
            RefundLine("FAILED_REFUND", refund["refund_id"], money(refund["amount"]))
            for refund in refunds
        )
        if len({line.entity_id for line in lines}) != len(lines) or any(
            line.amount <= ZERO for line in lines
        ):
            return evidence.unresolved("FAILED_REFUND_AMOUNT_UNCONFIRMED")
        return evidence.output(Resolution(
            "refund_failed",
            status="action_required",
            actions=("REISSUE_REFUND",),
            parties=(("payment_provider", None),),
            refunds=lines,
        ))
    return evidence.unresolved("REFUND_STATUS_UNCONFIRMED")
