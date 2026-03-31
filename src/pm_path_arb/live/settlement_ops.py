from __future__ import annotations

from typing import Any


def _normalize_open_orders(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    return []


def _string_or_none(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    return text or None


def _neg_risk_redeem_amounts(*, outcome: str, amount_raw: int) -> list[int]:
    if amount_raw < 0:
        raise ValueError("amount_raw must be non-negative")
    normalized = outcome.strip().casefold()
    if normalized == "yes":
        return [amount_raw, 0]
    if normalized == "no":
        return [0, amount_raw]
    raise ValueError("outcome must be either 'Yes' or 'No'")


class SettlementOperationsService:
    def __init__(self, *, trading_client, relayer_client) -> None:
        self._trading_client = trading_client
        self._relayer_client = relayer_client

    def redeem_positions(
        self,
        *,
        condition_id: str,
        index_sets: list[int],
        cancel_open_orders: bool = True,
        metadata: str | None = None,
    ) -> dict[str, object]:
        canceled = self._cancel_open_orders(condition_id) if cancel_open_orders else 0
        submission = self._relayer_client.execute_redeem_positions(
            condition_id=condition_id,
            index_sets=index_sets,
            metadata=metadata,
        )
        return {
            "action": "redeem_positions",
            "condition_id": condition_id,
            "index_sets": index_sets,
            "canceled_open_orders": canceled,
            **submission,
        }

    def close_negative_risk_position(
        self,
        *,
        condition_id: str,
        outcome: str,
        amount_raw: int,
        cancel_open_orders: bool = True,
        metadata: str | None = None,
    ) -> dict[str, object]:
        canceled = self._cancel_open_orders(condition_id) if cancel_open_orders else 0
        submission = self._relayer_client.execute_neg_risk_redeem_positions(
            condition_id=condition_id,
            amounts=_neg_risk_redeem_amounts(outcome=outcome, amount_raw=amount_raw),
            metadata=metadata,
        )
        return {
            "action": "close_negative_risk_position",
            "condition_id": condition_id,
            "outcome": outcome,
            "amount_raw": amount_raw,
            "canceled_open_orders": canceled,
            **submission,
        }

    def merge_positions(
        self,
        *,
        condition_id: str,
        partition: list[int],
        amount_raw: int,
        cancel_open_orders: bool = True,
        metadata: str | None = None,
    ) -> dict[str, object]:
        canceled = self._cancel_open_orders(condition_id) if cancel_open_orders else 0
        submission = self._relayer_client.execute_merge_positions(
            condition_id=condition_id,
            partition=partition,
            amount_raw=amount_raw,
            metadata=metadata,
        )
        return {
            "action": "merge_positions",
            "condition_id": condition_id,
            "partition": partition,
            "amount_raw": amount_raw,
            "canceled_open_orders": canceled,
            **submission,
        }

    def _cancel_open_orders(self, condition_id: str) -> int:
        canceled = 0
        open_orders = _normalize_open_orders(
            self._trading_client.get_open_orders(market_id=condition_id)
        )
        for order in open_orders:
            order_id = _string_or_none(order.get("id")) or _string_or_none(order.get("orderID"))
            if order_id is None:
                continue
            payload = self._trading_client.cancel_order(order_id)
            items = payload.get("canceled") if isinstance(payload, dict) else None
            if isinstance(items, list) and order_id in {str(item) for item in items}:
                canceled += 1
        return canceled
