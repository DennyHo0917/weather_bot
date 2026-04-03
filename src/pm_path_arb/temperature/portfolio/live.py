from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pm_path_arb.common.types import Side
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioSnapshot
from pm_path_arb.state_machines.temperature_sm import TemperatureOrderStateMachine
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import (
    ObservedOpenOrder,
    ObservedPortfolioState,
    PositionThesis,
    TemperatureOrder,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.portfolio.reconciliation import (
    PortfolioReconciliationResult,
    TemperaturePortfolioReconciliationService,
)
from pm_path_arb.temperature.types import PositionState, TemperatureOrderState


def _string_or_none(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    return text or None


def _decimal_or_none(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _parse_side_or_none(value: Any) -> Side | None:
    text = _string_or_none(value)
    if text is None:
        return None
    normalized = text.strip().lower()
    if normalized == "buy":
        return Side.BUY
    if normalized == "sell":
        return Side.SELL
    return None


class TemperatureLivePortfolioObserver:
    def observe(
        self,
        *,
        snapshot: LivePortfolioSnapshot,
        tracked_token_ids: set[str] | None = None,
    ) -> ObservedPortfolioState:
        tracked = tracked_token_ids or None
        open_order_ids: list[str] = []
        open_orders: list[ObservedOpenOrder] = []
        position_sizes_by_token: dict[str, Decimal] = {}

        for order in snapshot.open_orders:
            token_id = (
                _string_or_none(order.get("asset_id"))
                or _string_or_none(order.get("assetId"))
                or _string_or_none(order.get("asset"))
            )
            if tracked is not None and (token_id is None or token_id not in tracked):
                continue
            order_id = _string_or_none(order.get("id")) or _string_or_none(order.get("orderID"))
            if order_id is not None:
                open_order_ids.append(order_id)
            if order_id is None or token_id is None:
                continue
            open_size = (
                _decimal_or_none(order.get("size_open"))
                or _decimal_or_none(order.get("open_size"))
                or _decimal_or_none(order.get("remaining_size"))
                or _decimal_or_none(order.get("remainingSize"))
                or _decimal_or_none(order.get("size"))
                or _decimal_or_none(order.get("original_size"))
            )
            if open_size is None or open_size <= 0:
                continue
            open_orders.append(
                ObservedOpenOrder(
                    order_id=order_id,
                    token_id=token_id,
                    side=(
                        _parse_side_or_none(order.get("side"))
                        or _parse_side_or_none(order.get("order_side"))
                    ),
                    price=_decimal_or_none(order.get("price")),
                    open_size=open_size,
                )
            )

        for position in snapshot.current_positions:
            token_id = _string_or_none(position.asset)
            if token_id is None:
                continue
            if tracked is not None and token_id not in tracked:
                continue
            position_sizes_by_token[token_id] = position_sizes_by_token.get(token_id, Decimal("0")) + abs(
                position.size
            )

        return ObservedPortfolioState(
            open_order_ids=sorted(set(open_order_ids)),
            open_orders=open_orders,
            position_sizes_by_token=position_sizes_by_token,
            generated_at=snapshot.generated_at,
        )


class TemperatureLivePortfolioReconciliationResult(TemperatureBaseModel):
    observed: ObservedPortfolioState
    reconciliation: PortfolioReconciliationResult
    ledger: PaperExecutionLedger


class TemperatureLivePortfolioReconciliationService:
    def __init__(
        self,
        *,
        portfolio_service,
        observer: TemperatureLivePortfolioObserver | None = None,
        reconciliation_service: TemperaturePortfolioReconciliationService | None = None,
        execution_journal_store: FileExecutionJournalStore | None = None,
    ) -> None:
        self._portfolio_service = portfolio_service
        self._observer = observer or TemperatureLivePortfolioObserver()
        self._reconciliation_service = reconciliation_service or TemperaturePortfolioReconciliationService()
        self._execution_journal_store = execution_journal_store
        self._order_sm = TemperatureOrderStateMachine()

    def reconcile(
        self,
        *,
        ledger: PaperExecutionLedger,
        now: datetime,
        tracked_token_ids: set[str] | None = None,
    ) -> TemperatureLivePortfolioReconciliationResult:
        snapshot = self._portfolio_service.snapshot(include_closed_positions=False, include_activity=False)
        effective_tracked_token_ids = tracked_token_ids or {
            order.token_id for order in ledger.open_orders.values()
        } | set(ledger.positions)
        observed = self._observer.observe(
            snapshot=snapshot,
            tracked_token_ids=effective_tracked_token_ids or None,
        )

        updated_orders = self._reconcile_ambiguous_orders(
            orders=list(ledger.open_orders.values()),
            observed=observed,
            now=now,
        )
        updated_orders = self._merge_observed_open_orders(
            orders=updated_orders,
            observed=observed,
            now=now,
        )
        reconciliation = self._reconciliation_service.reconcile(
            internal_orders=updated_orders,
            internal_positions=list(ledger.positions.values()),
            observed=observed,
            now=now,
        )
        if self._execution_journal_store is not None:
            self._execution_journal_store.append_reconciliation_snapshot(reconciliation.snapshot)

        updated_ledger = ledger.model_copy(deep=True)
        updated_ledger.open_orders = {order.order_id: order for order in updated_orders}
        updated_ledger.positions = self._sync_positions_from_observed(
            positions=reconciliation.positions,
            observed=observed,
            now=now,
        )
        return TemperatureLivePortfolioReconciliationResult(
            observed=observed,
            reconciliation=reconciliation,
            ledger=updated_ledger,
        )

    @staticmethod
    def _merge_observed_open_orders(
        *,
        orders: list[TemperatureOrder],
        observed: ObservedPortfolioState,
        now: datetime,
    ) -> list[TemperatureOrder]:
        merged_orders = {order.order_id: order for order in orders}
        for observed_order in observed.open_orders:
            existing = merged_orders.get(observed_order.order_id)
            if existing is None:
                merged_orders[observed_order.order_id] = TemperatureOrder(
                    order_id=observed_order.order_id,
                    token_id=observed_order.token_id,
                    side=observed_order.side or Side.BUY,
                    status=TemperatureOrderState.RESTING,
                    candidate_id=f"observed:{observed_order.token_id}",
                    rationale="live_observed_reconcile",
                    price=observed_order.price or Decimal("0"),
                    original_size=observed_order.open_size,
                    open_size=observed_order.open_size,
                    created_at=now,
                    updated_at=now,
                )
                continue

            updated_order = existing.model_copy(
                update={
                    "token_id": observed_order.token_id,
                    "side": observed_order.side or existing.side,
                    "status": TemperatureOrderState.RESTING,
                    "price": observed_order.price if observed_order.price is not None else existing.price,
                    "original_size": max(existing.original_size, observed_order.open_size),
                    "open_size": observed_order.open_size,
                    "updated_at": now,
                }
            )
            merged_orders[observed_order.order_id] = updated_order
        return list(merged_orders.values())

    def _reconcile_ambiguous_orders(
        self,
        *,
        orders: list[TemperatureOrder],
        observed: ObservedPortfolioState,
        now: datetime,
    ) -> list[TemperatureOrder]:
        observed_order_ids = set(observed.open_order_ids)
        updated_orders: list[TemperatureOrder] = []
        for order in orders:
            if (
                order.status is TemperatureOrderState.ERROR_PENDING_RECONCILE
                and order.order_id in observed_order_ids
            ):
                transitioned, record = self._order_sm.transition(
                    order,
                    TemperatureOrderState.RESTING,
                    "reconciled_live_order",
                )
                reconciled_order = transitioned.model_copy(update={"updated_at": now})
                if self._execution_journal_store is not None:
                    self._execution_journal_store.append_order_transition(
                        order=reconciled_order,
                        transition=record,
                        recorded_at=now,
                    )
                updated_orders.append(reconciled_order)
                continue
            updated_orders.append(order.model_copy(update={"updated_at": now}))
        return updated_orders

    @staticmethod
    def _sync_positions_from_observed(
        *,
        positions: list[PositionThesis],
        observed: ObservedPortfolioState,
        now: datetime,
    ) -> dict[str, PositionThesis]:
        positions_by_token = {position.token_id: position for position in positions if position.open_size > 0}

        for token_id, observed_size in observed.position_sizes_by_token.items():
            if observed_size <= 0:
                positions_by_token.pop(token_id, None)
                continue

            existing = positions_by_token.get(token_id)
            if existing is None:
                positions_by_token[token_id] = PositionThesis(
                    position_id=f"pos:{token_id}",
                    token_id=token_id,
                    status=PositionState.ORPHANED_NEEDS_RECONCILE,
                    entry_fair_value=Decimal("0"),
                    latest_fair_value=Decimal("0"),
                    entry_distribution_id="live_observed_reconcile",
                    latest_distribution_id="live_observed_reconcile",
                    entry_price=Decimal("0"),
                    current_price=None,
                    open_size=observed_size,
                    created_at=now,
                    updated_at=now,
                )
                continue

            if existing.open_size != observed_size or existing.updated_at != now:
                positions_by_token[token_id] = existing.model_copy(
                    update={
                        "open_size": observed_size,
                        "updated_at": now,
                    }
                )

        return positions_by_token
