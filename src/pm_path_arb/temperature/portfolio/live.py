from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pm_path_arb.common.types import Side
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioSnapshot
from pm_path_arb.state_machines.temperature_sm import TemperatureOrderStateMachine
from pm_path_arb.temperature.execution.lifecycle import (
    _apply_entry_source_fill,
    _effective_order_source,
    _reduce_position_sources,
    _scale_position_sources,
)
from pm_path_arb.temperature.execution import (
    PaperExecutionLedger,
    TemperatureOrderLifecycleService,
    TemperaturePositionLifecycleService,
)
from pm_path_arb.temperature.models import (
    FillJournalRecord,
    ObservedOpenOrder,
    ObservedPortfolioState,
    OrderJournalRecord,
    PortfolioPerformanceSnapshot,
    PortfolioPositionPerformanceRecord,
    PositionThesis,
    TemperatureOrder,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.portfolio.reconciliation import (
    PortfolioReconciliationResult,
    TemperaturePortfolioReconciliationService,
)
from pm_path_arb.temperature.types import PositionState, TemperatureEntrySource, TemperatureOrderState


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


def _first_decimal_or_none(*values: Any) -> Decimal | None:
    for value in values:
        parsed = _decimal_or_none(value)
        if parsed is not None:
            return parsed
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


def _sum_optional_decimals(values: list[Decimal | None]) -> Decimal:
    return sum((value for value in values if value is not None), start=Decimal("0"))


class _PersistedPositionSourceSnapshot(TemperatureBaseModel):
    open_size: Decimal = Decimal("0")
    ordinary_open_size: Decimal = Decimal("0")
    breakout_open_size: Decimal = Decimal("0")
    pullback_open_size: Decimal = Decimal("0")
    pre_breakout_open_size: Decimal = Decimal("0")


def _scale_persisted_position_source_snapshot(
    snapshot: _PersistedPositionSourceSnapshot,
    *,
    new_open_size: Decimal,
) -> _PersistedPositionSourceSnapshot:
    if snapshot.open_size <= 0 or new_open_size <= 0:
        return _PersistedPositionSourceSnapshot(open_size=max(new_open_size, Decimal("0")))
    ratio = new_open_size / snapshot.open_size
    return _PersistedPositionSourceSnapshot(
        open_size=new_open_size,
        ordinary_open_size=snapshot.ordinary_open_size * ratio,
        breakout_open_size=snapshot.breakout_open_size * ratio,
        pullback_open_size=snapshot.pullback_open_size * ratio,
        pre_breakout_open_size=snapshot.pre_breakout_open_size * ratio,
    )


def _build_persisted_position_source_snapshots(
    *,
    order_records_by_id: dict[str, OrderJournalRecord],
    fill_records: list[FillJournalRecord],
) -> dict[str, _PersistedPositionSourceSnapshot]:
    snapshots: dict[str, _PersistedPositionSourceSnapshot] = {}
    for fill in sorted(fill_records, key=lambda item: (item.created_at, item.fill_id)):
        snapshot = snapshots.get(fill.token_id, _PersistedPositionSourceSnapshot())
        if fill.side is Side.BUY:
            snapshot.open_size += fill.size
            order_record = order_records_by_id.get(fill.order_id)
            if (
                order_record is not None
                and order_record.side is Side.BUY
                and order_record.position_id is None
            ):
                if order_record.entry_source is TemperatureEntrySource.ORDINARY:
                    snapshot.ordinary_open_size += fill.size
                elif order_record.entry_source is TemperatureEntrySource.BREAKOUT:
                    snapshot.breakout_open_size += fill.size
                elif order_record.entry_source is TemperatureEntrySource.PULLBACK:
                    snapshot.pullback_open_size += fill.size
                elif order_record.entry_source is TemperatureEntrySource.PRE_BREAKOUT:
                    snapshot.pre_breakout_open_size += fill.size
            snapshots[fill.token_id] = snapshot
            continue

        resulting_open_size = fill.resulting_position_size
        if resulting_open_size is None:
            resulting_open_size = max(snapshot.open_size - fill.size, Decimal("0"))
        snapshots[fill.token_id] = _scale_persisted_position_source_snapshot(
            snapshot,
            new_open_size=resulting_open_size,
        )
    return snapshots


def _apply_persisted_position_source_snapshot(
    *,
    position: PositionThesis,
    persisted_snapshot: _PersistedPositionSourceSnapshot | None,
) -> PositionThesis:
    if persisted_snapshot is None or position.open_size <= 0 or persisted_snapshot.open_size <= 0:
        return position
    scaled = _scale_persisted_position_source_snapshot(
        persisted_snapshot,
        new_open_size=position.open_size,
    )
    return position.model_copy(
        update={
            "ordinary_open_size": scaled.ordinary_open_size,
            "breakout_open_size": scaled.breakout_open_size,
            "pullback_open_size": scaled.pullback_open_size,
            "pre_breakout_open_size": scaled.pre_breakout_open_size,
            "ordinary_passive_exit_threshold_size": (
                scaled.ordinary_open_size if scaled.ordinary_open_size > 0 else None
            ),
        }
    )


def _build_position_performance_record(
    *,
    bucket: str,
    position,
) -> PortfolioPositionPerformanceRecord:
    return PortfolioPositionPerformanceRecord(
        portfolio_bucket=bucket,
        proxy_wallet=position.proxy_wallet,
        token_id=position.asset,
        event_id=position.event_id,
        condition_id=position.condition_id,
        event_slug=position.event_slug or position.slug,
        title=position.title,
        outcome=position.outcome,
        outcome_index=position.outcome_index,
        size=position.size,
        avg_price=position.avg_price,
        initial_value=position.initial_value,
        current_value=position.current_value,
        cash_pnl=position.cash_pnl,
        percent_pnl=position.percent_pnl,
        total_bought=position.total_bought,
        realized_pnl=position.realized_pnl,
        percent_realized_pnl=position.percent_realized_pnl,
        cur_price=position.cur_price,
        redeemable=position.redeemable,
        mergeable=position.mergeable,
        negative_risk=position.negative_risk,
        end_time=position.end_time,
    )


def _build_portfolio_performance_snapshot(
    *,
    snapshot: LivePortfolioSnapshot,
    observed: ObservedPortfolioState,
    reconciliation: PortfolioReconciliationResult,
) -> PortfolioPerformanceSnapshot:
    current_positions = [
        _build_position_performance_record(bucket="current", position=position)
        for position in snapshot.current_positions
    ]
    closed_positions = [
        _build_position_performance_record(bucket="closed", position=position)
        for position in snapshot.closed_positions
    ]
    return PortfolioPerformanceSnapshot(
        snapshot_id=f"portfolio:{snapshot.generated_at.isoformat()}",
        funder_address=snapshot.funder_address,
        api_credentials_loaded=snapshot.api_credentials_loaded,
        total_value_usd=snapshot.total_value_usd,
        current_position_count=len(snapshot.current_positions),
        closed_position_count=len(snapshot.closed_positions),
        open_order_count=len(snapshot.open_orders),
        observed_open_order_count=len(observed.open_orders),
        reconciliation_healthy=reconciliation.snapshot.healthy,
        reconciliation_actions=list(reconciliation.snapshot.actions),
        current_market_value_usd=_sum_optional_decimals(
            [position.current_value for position in snapshot.current_positions]
        ),
        closed_market_value_usd=_sum_optional_decimals(
            [position.current_value for position in snapshot.closed_positions]
        ),
        current_cash_pnl_usd=_sum_optional_decimals(
            [position.cash_pnl for position in snapshot.current_positions]
        ),
        current_realized_pnl_usd=_sum_optional_decimals(
            [position.realized_pnl for position in snapshot.current_positions]
        ),
        closed_realized_pnl_usd=_sum_optional_decimals(
            [position.realized_pnl for position in snapshot.closed_positions]
        ),
        current_positions=current_positions,
        closed_positions=closed_positions,
        generated_at=snapshot.generated_at,
    )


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
            open_size = _first_decimal_or_none(
                order.get("size_open"),
                order.get("open_size"),
                order.get("remaining_size"),
                order.get("remainingSize"),
            )
            if open_size is None:
                original_size = _first_decimal_or_none(
                    order.get("original_size"),
                    order.get("size"),
                )
                matched_size = _first_decimal_or_none(
                    order.get("size_matched"),
                    order.get("sizeMatched"),
                    order.get("matched_size"),
                    order.get("matchedSize"),
                    order.get("filled_size"),
                    order.get("filledSize"),
                )
                if original_size is not None and matched_size is not None:
                    open_size = max(original_size - matched_size, Decimal("0"))
                else:
                    open_size = original_size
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
        self._order_lifecycle = TemperatureOrderLifecycleService()
        self._position_lifecycle = TemperaturePositionLifecycleService()

    def reconcile(
        self,
        *,
        ledger: PaperExecutionLedger,
        now: datetime,
        tracked_token_ids: set[str] | None = None,
    ) -> TemperatureLivePortfolioReconciliationResult:
        snapshot = self._portfolio_service.snapshot(include_closed_positions=True, include_activity=False)
        effective_tracked_token_ids = tracked_token_ids or {
            order.token_id for order in ledger.open_orders.values()
        } | set(ledger.positions)
        observed = self._observer.observe(
            snapshot=snapshot,
            tracked_token_ids=effective_tracked_token_ids or None,
        )
        persisted_orders_by_id = self._load_persisted_order_records()

        updated_orders, updated_positions = self._repair_ambiguous_orders(
            orders=list(ledger.open_orders.values()),
            positions=list(ledger.positions.values()),
            observed=observed,
            persisted_orders_by_id=persisted_orders_by_id,
            now=now,
        )
        updated_orders = self._merge_observed_open_orders(
            orders=updated_orders,
            observed=observed,
            persisted_orders_by_id=persisted_orders_by_id,
            now=now,
        )
        reconciliation = self._reconciliation_service.reconcile(
            internal_orders=updated_orders,
            internal_positions=updated_positions,
            observed=observed,
            now=now,
        )
        if self._execution_journal_store is not None:
            self._execution_journal_store.append_reconciliation_snapshot(reconciliation.snapshot)
            self._execution_journal_store.append_performance_snapshot(
                _build_portfolio_performance_snapshot(
                    snapshot=snapshot,
                    observed=observed,
                    reconciliation=reconciliation,
                )
            )

        persisted_position_sources = self._load_persisted_position_source_snapshots()
        updated_ledger = ledger.model_copy(deep=True)
        updated_ledger.open_orders = {order.order_id: order for order in updated_orders}
        updated_ledger.positions = self._sync_positions_from_observed(
            positions=reconciliation.positions,
            observed=observed,
            now=now,
            persisted_position_sources=persisted_position_sources,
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
        persisted_orders_by_id: dict[str, OrderJournalRecord],
        now: datetime,
    ) -> list[TemperatureOrder]:
        merged_orders = {order.order_id: order for order in orders}
        for observed_order in observed.open_orders:
            persisted_order = persisted_orders_by_id.get(observed_order.order_id)
            existing = merged_orders.get(observed_order.order_id)
            if existing is None:
                merged_orders[observed_order.order_id] = (
                    TemperatureLivePortfolioReconciliationService._restore_order_from_persisted_record(
                        observed_order=observed_order,
                        persisted_order=persisted_order,
                        now=now,
                    )
                    if persisted_order is not None
                    else TemperatureOrder(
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
                )
                continue

            existing = TemperatureLivePortfolioReconciliationService._apply_persisted_order_identity(
                order=existing,
                persisted_order=persisted_order,
            )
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

    def _repair_ambiguous_orders(
        self,
        *,
        orders: list[TemperatureOrder],
        positions: list[PositionThesis],
        observed: ObservedPortfolioState,
        persisted_orders_by_id: dict[str, OrderJournalRecord],
        now: datetime,
    ) -> tuple[list[TemperatureOrder], list[PositionThesis]]:
        unmatched_observed_orders = list(observed.open_orders)
        observed_order_ids = set(observed.open_order_ids)
        positions_by_token = {position.token_id: position for position in positions if position.open_size > 0}
        updated_orders: list[TemperatureOrder] = []

        for order in orders:
            updated_order = self._apply_persisted_order_identity(
                order=order.model_copy(update={"updated_at": now}),
                persisted_order=persisted_orders_by_id.get(order.order_id),
            )
            observed_order: ObservedOpenOrder | None = None
            original_open_size = order.open_size
            existing_position = positions_by_token.get(order.token_id)
            observed_position_size = observed.position_sizes_by_token.get(order.token_id, Decimal("0"))

            if (
                order.side is Side.BUY
                and order.status
                in {
                    TemperatureOrderState.RESTING,
                    TemperatureOrderState.PARTIAL_FILL,
                    TemperatureOrderState.CANCEL_PENDING,
                    TemperatureOrderState.ERROR_PENDING_RECONCILE,
                }
            ):
                observed_order = self._claim_observed_order_by_id(
                    order_id=order.order_id,
                    unmatched_observed_orders=unmatched_observed_orders,
                )
                if order.status is TemperatureOrderState.ERROR_PENDING_RECONCILE:
                    if observed_order is not None:
                        updated_order = self._restore_order_by_existing_id(
                            order=updated_order,
                            observed_order=observed_order,
                            now=now,
                        )
                    elif order.order_id in observed_order_ids:
                        updated_order = self._restore_order_by_existing_id(
                            order=updated_order,
                            observed_order=None,
                            now=now,
                        )
                    else:
                        observed_order = self._claim_matching_observed_open_order(
                            order=updated_order,
                            unmatched_observed_orders=unmatched_observed_orders,
                        )
                        if observed_order is not None:
                            updated_order = self._restore_claimed_order(
                                order=updated_order,
                                observed_order=observed_order,
                                now=now,
                            )
                elif order.status is TemperatureOrderState.CANCEL_PENDING:
                    if observed_order is not None or order.order_id in observed_order_ids:
                        updated_order = self._restore_cancel_pending_order(
                            order=updated_order,
                            observed_order=observed_order,
                            now=now,
                        )
                    elif observed_position_size <= self._position_size(existing_position):
                        updated_order = self._confirm_canceled_order(
                            order=updated_order,
                            now=now,
                            reason="cancel_confirmed_by_reconciliation",
                        )
                        updated_orders.append(updated_order)
                        continue
                elif observed_order is not None:
                    updated_order = self._refresh_order_from_observed_open_order(
                        order=updated_order,
                        observed_order=observed_order,
                        now=now,
                    )

                updated_order, updated_position = self._backfill_ambiguous_entry_fill(
                    order=updated_order,
                    existing_position=existing_position,
                    observed_position_size=observed_position_size,
                    matched_open_order=observed_order,
                    original_open_size=original_open_size,
                    now=now,
                )
                if updated_position is None or updated_position.open_size <= 0:
                    positions_by_token.pop(order.token_id, None)
                else:
                    positions_by_token[order.token_id] = updated_position

            elif (
                order.side is Side.SELL
                and order.position_id is not None
                and order.status
                in {
                    TemperatureOrderState.RESTING,
                    TemperatureOrderState.PARTIAL_FILL,
                    TemperatureOrderState.CANCEL_PENDING,
                    TemperatureOrderState.ERROR_PENDING_RECONCILE,
                }
            ):
                observed_order = self._claim_observed_order_by_id(
                    order_id=order.order_id,
                    unmatched_observed_orders=unmatched_observed_orders,
                )
                if order.status is TemperatureOrderState.ERROR_PENDING_RECONCILE:
                    if observed_order is not None:
                        updated_order = self._restore_order_by_existing_id(
                            order=updated_order,
                            observed_order=observed_order,
                            now=now,
                        )
                    elif order.order_id in observed_order_ids:
                        updated_order = self._restore_order_by_existing_id(
                            order=updated_order,
                            observed_order=None,
                            now=now,
                        )
                    else:
                        observed_order = self._claim_matching_observed_open_order(
                            order=updated_order,
                            unmatched_observed_orders=unmatched_observed_orders,
                        )
                        if observed_order is not None:
                            updated_order = self._restore_claimed_order(
                                order=updated_order,
                                observed_order=observed_order,
                                now=now,
                            )
                elif order.status is TemperatureOrderState.CANCEL_PENDING:
                    if observed_order is not None or order.order_id in observed_order_ids:
                        updated_order = self._restore_cancel_pending_order(
                            order=updated_order,
                            observed_order=observed_order,
                            now=now,
                        )
                    elif observed_position_size >= self._position_size(existing_position):
                        updated_order = self._confirm_canceled_order(
                            order=updated_order,
                            now=now,
                            reason="cancel_confirmed_by_reconciliation",
                        )
                        if existing_position is not None:
                            positions_by_token[order.token_id] = self._reopen_canceled_exit_position(
                                position=existing_position,
                                now=now,
                            )
                        updated_orders.append(updated_order)
                        continue
                elif observed_order is not None:
                    updated_order = self._refresh_order_from_observed_open_order(
                        order=updated_order,
                        observed_order=observed_order,
                        now=now,
                    )

                updated_order, updated_position = self._backfill_ambiguous_exit_fill(
                    order=updated_order,
                    existing_position=existing_position,
                    observed_position_size=observed_position_size,
                    matched_open_order=observed_order,
                    original_open_size=original_open_size,
                    now=now,
                )
                if updated_position is None or updated_position.open_size <= 0:
                    positions_by_token.pop(order.token_id, None)
                else:
                    positions_by_token[order.token_id] = updated_position

            elif order.status is TemperatureOrderState.ERROR_PENDING_RECONCILE:
                observed_order = self._claim_observed_order_by_id(
                    order_id=order.order_id,
                    unmatched_observed_orders=unmatched_observed_orders,
                )
                if observed_order is not None:
                    updated_order = self._restore_order_by_existing_id(
                        order=updated_order,
                        observed_order=observed_order,
                        now=now,
                    )
                elif order.order_id in observed_order_ids:
                    updated_order = self._restore_order_by_existing_id(
                        order=updated_order,
                        observed_order=None,
                        now=now,
                    )
                else:
                    observed_order = self._claim_matching_observed_open_order(
                        order=updated_order,
                        unmatched_observed_orders=unmatched_observed_orders,
                    )
                    if observed_order is not None:
                        updated_order = self._restore_claimed_order(
                            order=updated_order,
                            observed_order=observed_order,
                            now=now,
                        )

            updated_orders.append(updated_order)

        return updated_orders, list(positions_by_token.values())

    @staticmethod
    def _position_size(position: PositionThesis | None) -> Decimal:
        if position is None:
            return Decimal("0")
        return position.open_size

    @staticmethod
    def _apply_persisted_order_identity(
        *,
        order: TemperatureOrder,
        persisted_order: OrderJournalRecord | None,
    ) -> TemperatureOrder:
        if persisted_order is None:
            return order
        placeholder_candidate = (
            order.candidate_id is not None and order.candidate_id.startswith("observed:")
        )
        placeholder_rationale = order.rationale == "live_observed_reconcile"
        restore_placeholder_identity = placeholder_candidate or placeholder_rationale
        return order.model_copy(
            update={
                "intent_id": order.intent_id or persisted_order.intent_id,
                "candidate_id": (
                    persisted_order.candidate_id
                    if order.candidate_id is None or placeholder_candidate
                    else order.candidate_id
                ),
                "position_id": order.position_id or persisted_order.position_id,
                "pricing_id": order.pricing_id or persisted_order.pricing_id,
                "rationale": (
                    persisted_order.rationale
                    if order.rationale is None or placeholder_rationale
                    else order.rationale
                ),
                "entry_source": order.entry_source or persisted_order.entry_source,
                "price": persisted_order.price if order.price <= 0 else order.price,
                "original_size": max(order.original_size, persisted_order.original_size),
                "repricing_count": max(order.repricing_count, persisted_order.repricing_count),
                "created_at": (
                    persisted_order.created_at if restore_placeholder_identity else order.created_at
                ),
            }
        )

    @staticmethod
    def _restore_order_from_persisted_record(
        *,
        observed_order: ObservedOpenOrder,
        persisted_order: OrderJournalRecord,
        now: datetime,
    ) -> TemperatureOrder:
        return TemperatureOrder(
            order_id=observed_order.order_id,
            token_id=observed_order.token_id,
            side=observed_order.side or persisted_order.side,
            status=TemperatureOrderState.RESTING,
            intent_id=persisted_order.intent_id,
            candidate_id=(
                persisted_order.candidate_id
                or (None if persisted_order.position_id is not None else f"observed:{observed_order.token_id}")
            ),
            position_id=persisted_order.position_id,
            pricing_id=persisted_order.pricing_id,
            rationale=persisted_order.rationale or "live_observed_reconcile",
            entry_source=persisted_order.entry_source,
            price=observed_order.price if observed_order.price is not None else persisted_order.price,
            original_size=max(persisted_order.original_size, observed_order.open_size),
            open_size=observed_order.open_size,
            repricing_count=persisted_order.repricing_count,
            created_at=persisted_order.created_at,
            updated_at=now,
        )

    def _load_persisted_order_records(self) -> dict[str, OrderJournalRecord]:
        if self._execution_journal_store is None:
            return {}
        try:
            return self._execution_journal_store.load_latest_order_records()
        except Exception:
            return {}

    def _load_persisted_position_source_snapshots(self) -> dict[str, _PersistedPositionSourceSnapshot]:
        if self._execution_journal_store is None:
            return {}
        try:
            return _build_persisted_position_source_snapshots(
                order_records_by_id=self._execution_journal_store.load_latest_order_records(),
                fill_records=self._execution_journal_store.load_fill_records(),
            )
        except Exception:
            return {}

    def _restore_order_by_existing_id(
        self,
        *,
        order: TemperatureOrder,
        observed_order: ObservedOpenOrder | None,
        now: datetime,
    ) -> TemperatureOrder:
        transitioned, record = self._order_sm.transition(
            order,
            TemperatureOrderState.RESTING,
            "reconciled_live_order",
        )
        reconciled_order = transitioned.model_copy(
            update={
                "token_id": observed_order.token_id if observed_order is not None else transitioned.token_id,
                "side": (
                    observed_order.side
                    if observed_order is not None and observed_order.side is not None
                    else transitioned.side
                ),
                "price": (
                    observed_order.price
                    if observed_order is not None and observed_order.price is not None
                    else transitioned.price
                ),
                "original_size": (
                    max(transitioned.original_size, observed_order.open_size)
                    if observed_order is not None
                    else transitioned.original_size
                ),
                "open_size": observed_order.open_size if observed_order is not None else transitioned.open_size,
                "updated_at": now,
            }
        )
        if self._execution_journal_store is not None:
            self._execution_journal_store.append_order_transition(
                order=reconciled_order,
                transition=record,
                recorded_at=now,
            )
        return reconciled_order

    def _restore_cancel_pending_order(
        self,
        *,
        order: TemperatureOrder,
        observed_order: ObservedOpenOrder | None,
        now: datetime,
    ) -> TemperatureOrder:
        transitioned, record = self._order_sm.transition(
            order,
            TemperatureOrderState.RESTING,
            "reconciled_live_order",
            reason="cancel_not_confirmed",
        )
        restored_order = transitioned.model_copy(
            update={
                "token_id": observed_order.token_id if observed_order is not None else transitioned.token_id,
                "side": (
                    observed_order.side
                    if observed_order is not None and observed_order.side is not None
                    else transitioned.side
                ),
                "price": (
                    observed_order.price
                    if observed_order is not None and observed_order.price is not None
                    else transitioned.price
                ),
                "original_size": (
                    max(transitioned.original_size, observed_order.open_size)
                    if observed_order is not None
                    else transitioned.original_size
                ),
                "open_size": observed_order.open_size if observed_order is not None else transitioned.open_size,
                "updated_at": now,
            }
        )
        if self._execution_journal_store is not None:
            self._execution_journal_store.append_order_transition(
                order=restored_order,
                transition=record,
                recorded_at=now,
            )
        return restored_order

    @staticmethod
    def _claim_observed_order_by_id(
        *,
        order_id: str,
        unmatched_observed_orders: list[ObservedOpenOrder],
    ) -> ObservedOpenOrder | None:
        for index, observed_order in enumerate(unmatched_observed_orders):
            if observed_order.order_id != order_id:
                continue
            unmatched_observed_orders.pop(index)
            return observed_order
        return None

    def _claim_matching_observed_open_order(
        self,
        *,
        order: TemperatureOrder,
        unmatched_observed_orders: list[ObservedOpenOrder],
    ) -> ObservedOpenOrder | None:
        matches: list[tuple[tuple[Decimal, Decimal, str], int, ObservedOpenOrder]] = []
        for index, observed_order in enumerate(unmatched_observed_orders):
            if observed_order.token_id != order.token_id:
                continue
            if observed_order.side is not None and observed_order.side is not order.side:
                continue
            if observed_order.price is not None and observed_order.price != order.price:
                continue
            if observed_order.open_size > order.open_size:
                continue

            price_delta = abs((observed_order.price or order.price) - order.price)
            size_delta = abs(order.open_size - observed_order.open_size)
            matches.append(((price_delta, size_delta, observed_order.order_id), index, observed_order))

        if not matches:
            return None

        _, match_index, matched_order = min(matches, key=lambda item: item[0])
        unmatched_observed_orders.pop(match_index)
        return matched_order

    def _restore_claimed_order(
        self,
        *,
        order: TemperatureOrder,
        observed_order: ObservedOpenOrder,
        now: datetime,
    ) -> TemperatureOrder:
        transitioned, record = self._order_sm.transition(
            order,
            TemperatureOrderState.RESTING,
            "reconciled_live_order",
            reason="matched_observed_open_order",
            payload={"observed_order_id": observed_order.order_id},
        )
        reconciled_order = transitioned.model_copy(
            update={
                "order_id": observed_order.order_id,
                "token_id": observed_order.token_id,
                "side": observed_order.side or transitioned.side,
                "price": observed_order.price if observed_order.price is not None else transitioned.price,
                "open_size": observed_order.open_size,
                "updated_at": now,
            }
        )
        if self._execution_journal_store is not None:
            self._execution_journal_store.append_order_transition(
                order=reconciled_order,
                transition=record,
                recorded_at=now,
            )
        return reconciled_order

    def _confirm_canceled_order(
        self,
        *,
        order: TemperatureOrder,
        now: datetime,
        reason: str,
    ) -> TemperatureOrder:
        canceled = self._order_lifecycle.confirm_canceled(order, reason=reason)
        updated_order = canceled.order.model_copy(update={"updated_at": now})
        if self._execution_journal_store is not None:
            for transition in canceled.transitions:
                self._execution_journal_store.append_order_transition(
                    order=updated_order,
                    transition=transition,
                    recorded_at=now,
                )
        return updated_order

    def _reopen_canceled_exit_position(
        self,
        *,
        position: PositionThesis,
        now: datetime,
    ) -> PositionThesis:
        if position.status is not PositionState.REDUCING:
            return position.model_copy(update={"updated_at": now})
        reopened = self._position_lifecycle.cancel_exit(position=position, now=now)
        return reopened.position

    @staticmethod
    def _refresh_order_from_observed_open_order(
        *,
        order: TemperatureOrder,
        observed_order: ObservedOpenOrder,
        now: datetime,
    ) -> TemperatureOrder:
        return order.model_copy(
            update={
                "token_id": observed_order.token_id,
                "side": observed_order.side or order.side,
                "price": observed_order.price if observed_order.price is not None else order.price,
                "original_size": max(order.original_size, observed_order.open_size),
                "open_size": observed_order.open_size,
                "updated_at": now,
            }
        )

    def _backfill_ambiguous_entry_fill(
        self,
        *,
        order: TemperatureOrder,
        existing_position: PositionThesis | None,
        observed_position_size: Decimal,
        matched_open_order: ObservedOpenOrder | None,
        original_open_size: Decimal,
        now: datetime,
    ) -> tuple[TemperatureOrder, PositionThesis | None]:
        internal_position_size = existing_position.open_size if existing_position is not None else Decimal("0")
        position_delta = observed_position_size - internal_position_size
        if position_delta <= 0:
            return order, existing_position

        if matched_open_order is not None:
            max_fill_size = max(original_open_size - matched_open_order.open_size, Decimal("0"))
            fill_size = min(position_delta, max_fill_size)
            if fill_size <= 0:
                return order, existing_position

            updated_position = self._apply_entry_fill_to_position(
                order=order,
                existing_position=existing_position,
                fill_size=fill_size,
                now=now,
            )
            self._append_fill_event(
                order=order,
                position=updated_position,
                fill_size=fill_size,
                now=now,
            )
            return order, updated_position

        fill_size = min(position_delta, order.open_size)
        if fill_size <= 0:
            return order, existing_position

        working_order = order
        if working_order.status in {
            TemperatureOrderState.ERROR_PENDING_RECONCILE,
            TemperatureOrderState.CANCEL_PENDING,
        }:
            transitioned, record = self._order_sm.transition(
                working_order,
                TemperatureOrderState.RESTING,
                "reconciled_live_order",
                reason="matched_observed_position",
            )
            working_order = transitioned.model_copy(update={"updated_at": now})
            if self._execution_journal_store is not None:
                self._execution_journal_store.append_order_transition(
                    order=working_order,
                    transition=record,
                    recorded_at=now,
                )

        fill_update = self._order_lifecycle.apply_fill(
            order=working_order,
            fill_size=fill_size,
            filled_at=now,
        )
        working_order = fill_update.order
        if self._execution_journal_store is not None:
            for transition in fill_update.transitions:
                self._execution_journal_store.append_order_transition(
                    order=working_order,
                    transition=transition,
                    recorded_at=now,
                )

        updated_position = self._apply_entry_fill_to_position(
            order=working_order,
            existing_position=existing_position,
            fill_size=fill_size,
            now=now,
        )
        self._append_fill_event(
            order=working_order,
            position=updated_position,
            fill_size=fill_size,
            now=now,
        )

        if working_order.open_size > 0:
            cancel_pending = self._order_lifecycle.request_cancel(
                working_order,
                reason="reconcile_unobserved_residual",
            )
            canceled = self._order_lifecycle.confirm_canceled(
                cancel_pending.order,
                reason="reconcile_unobserved_residual",
            )
            working_order = canceled.order.model_copy(update={"updated_at": now})
            if self._execution_journal_store is not None:
                for transition in [*cancel_pending.transitions, *canceled.transitions]:
                    self._execution_journal_store.append_order_transition(
                        order=working_order,
                        transition=transition,
                        recorded_at=now,
                    )

        return working_order, updated_position

    def _backfill_ambiguous_exit_fill(
        self,
        *,
        order: TemperatureOrder,
        existing_position: PositionThesis | None,
        observed_position_size: Decimal,
        matched_open_order: ObservedOpenOrder | None,
        original_open_size: Decimal,
        now: datetime,
    ) -> tuple[TemperatureOrder, PositionThesis | None]:
        if existing_position is None:
            return order, None
        if observed_position_size >= existing_position.open_size:
            return order, existing_position

        position_delta = existing_position.open_size - observed_position_size
        if matched_open_order is not None:
            max_fill_size = max(original_open_size - matched_open_order.open_size, Decimal("0"))
            fill_size = min(position_delta, max_fill_size)
            if fill_size <= 0:
                return order, existing_position

            updated_position = self._apply_exit_fill_to_position(
                position=existing_position,
                fill_price=order.price,
                remaining_size=observed_position_size,
                exit_order_visible=True,
                exit_source=_effective_order_source(order),
                now=now,
            )
            self._append_fill_event(
                order=order,
                position=updated_position,
                fill_size=fill_size,
                fill_role="exit",
                now=now,
            )
            return order, updated_position

        fill_size = min(position_delta, order.open_size)
        if fill_size <= 0:
            return order, existing_position

        working_order = order
        if working_order.status in {
            TemperatureOrderState.ERROR_PENDING_RECONCILE,
            TemperatureOrderState.CANCEL_PENDING,
        }:
            transitioned, record = self._order_sm.transition(
                working_order,
                TemperatureOrderState.RESTING,
                "reconciled_live_order",
                reason="matched_observed_position",
            )
            working_order = transitioned.model_copy(update={"updated_at": now})
            if self._execution_journal_store is not None:
                self._execution_journal_store.append_order_transition(
                    order=working_order,
                    transition=record,
                    recorded_at=now,
                )

        fill_update = self._order_lifecycle.apply_fill(
            order=working_order,
            fill_size=fill_size,
            filled_at=now,
        )
        working_order = fill_update.order
        if self._execution_journal_store is not None:
            for transition in fill_update.transitions:
                self._execution_journal_store.append_order_transition(
                    order=working_order,
                    transition=transition,
                    recorded_at=now,
                )

        updated_position = self._apply_exit_fill_to_position(
            position=existing_position,
            fill_price=working_order.price,
            remaining_size=observed_position_size,
            exit_order_visible=matched_open_order is not None,
            exit_source=_effective_order_source(working_order),
            now=now,
        )
        self._append_fill_event(
            order=working_order,
            position=updated_position,
            fill_size=fill_size,
            fill_role="exit",
            now=now,
        )

        if matched_open_order is None and working_order.open_size > 0:
            cancel_pending = self._order_lifecycle.request_cancel(
                working_order,
                reason="reconcile_unobserved_residual",
            )
            canceled = self._order_lifecycle.confirm_canceled(
                cancel_pending.order,
                reason="reconcile_unobserved_residual",
            )
            working_order = canceled.order.model_copy(update={"updated_at": now})
            if self._execution_journal_store is not None:
                for transition in [*cancel_pending.transitions, *canceled.transitions]:
                    self._execution_journal_store.append_order_transition(
                        order=working_order,
                        transition=transition,
                        recorded_at=now,
                    )
            if updated_position is not None and updated_position.open_size > 0:
                updated_position = self._reopen_canceled_exit_position(
                    position=updated_position,
                    now=now,
                )

        return working_order, updated_position

    @staticmethod
    def _apply_entry_fill_to_position(
        *,
        order: TemperatureOrder,
        existing_position: PositionThesis | None,
        fill_size: Decimal,
        now: datetime,
    ) -> PositionThesis:
        if existing_position is None:
            return PositionThesis(
                position_id=order.position_id or f"pos:{order.token_id}",
                token_id=order.token_id,
                status=PositionState.OPEN,
                entry_fair_value=order.price,
                latest_fair_value=order.price,
                entry_distribution_id="live_observed_reconcile",
                latest_distribution_id="live_observed_reconcile",
                entry_price=order.price,
                current_price=order.price,
                open_size=fill_size,
                **_apply_entry_source_fill(
                    PositionThesis(
                        position_id=order.position_id or f"pos:{order.token_id}",
                        token_id=order.token_id,
                        status=PositionState.OPEN,
                        entry_fair_value=order.price,
                        latest_fair_value=order.price,
                        entry_distribution_id="live_observed_reconcile",
                        latest_distribution_id="live_observed_reconcile",
                        entry_price=order.price,
                        current_price=order.price,
                        open_size=fill_size,
                        created_at=now,
                        updated_at=now,
                    ),
                    order=order,
                    source=order.entry_source,
                    fill_size=fill_size,
                ),
                created_at=now,
                updated_at=now,
            )

        new_open_size = existing_position.open_size + fill_size
        weighted_entry_price = (
            (existing_position.entry_price * existing_position.open_size) + (order.price * fill_size)
        ) / new_open_size
        return existing_position.model_copy(
            update={
                "status": PositionState.OPEN,
                "entry_price": weighted_entry_price,
                "current_price": order.price,
                "latest_fair_value": order.price,
                "latest_distribution_id": "live_observed_reconcile",
                "open_size": new_open_size,
                **_apply_entry_source_fill(
                    existing_position,
                    order=order,
                    source=order.entry_source,
                    fill_size=fill_size,
                ),
                "updated_at": now,
            }
        )

    @staticmethod
    def _apply_exit_fill_to_position(
        *,
        position: PositionThesis,
        fill_price: Decimal,
        remaining_size: Decimal,
        exit_order_visible: bool,
        exit_source: TemperatureEntrySource | None,
        now: datetime,
    ) -> PositionThesis:
        fill_size = max(position.open_size - remaining_size, Decimal("0"))
        if remaining_size <= 0:
            return position.model_copy(
                update={
                    "status": PositionState.CLOSED,
                    "current_price": fill_price,
                    "latest_fair_value": fill_price,
                    "latest_distribution_id": "live_observed_reconcile",
                    "open_size": Decimal("0"),
                    **_reduce_position_sources(
                        position,
                        fill_size=position.open_size,
                        source=exit_source,
                    ),
                    "updated_at": now,
                }
            )
        return position.model_copy(
            update={
                "status": PositionState.REDUCING if exit_order_visible else PositionState.OPEN,
                "current_price": fill_price,
                "latest_fair_value": fill_price,
                "latest_distribution_id": "live_observed_reconcile",
                "open_size": remaining_size,
                **_reduce_position_sources(
                    position,
                    fill_size=fill_size,
                    source=exit_source,
                ),
                "updated_at": now,
            }
        )

    def _append_fill_event(
        self,
        *,
        order: TemperatureOrder,
        position: PositionThesis,
        fill_size: Decimal,
        fill_role: str = "entry",
        now: datetime,
    ) -> None:
        if self._execution_journal_store is None:
            return
        self._execution_journal_store.append_fill_event(
            fill_id=f"fill:reconcile:{order.order_id}:{now.isoformat()}:{fill_size}",
            order=order,
            position=position,
            fill_role=fill_role,
            fill_price=order.price,
            fill_size=fill_size,
            recorded_at=now,
        )

    @staticmethod
    def _sync_positions_from_observed(
        *,
        positions: list[PositionThesis],
        observed: ObservedPortfolioState,
        now: datetime,
        persisted_position_sources: dict[str, _PersistedPositionSourceSnapshot] | None = None,
    ) -> dict[str, PositionThesis]:
        restored_sources = persisted_position_sources or {}
        positions_by_token = {position.token_id: position for position in positions if position.open_size > 0}

        for token_id, observed_size in observed.position_sizes_by_token.items():
            if observed_size <= 0:
                positions_by_token.pop(token_id, None)
                continue

            existing = positions_by_token.get(token_id)
            if existing is None:
                positions_by_token[token_id] = _apply_persisted_position_source_snapshot(
                    position=PositionThesis(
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
                    ),
                    persisted_snapshot=restored_sources.get(token_id),
                )
                continue

            refreshed = existing
            if existing.open_size != observed_size or existing.updated_at != now:
                refreshed = existing.model_copy(
                    update={
                        "open_size": observed_size,
                        **_scale_position_sources(existing, new_open_size=observed_size),
                        "updated_at": now,
                    }
                )
            positions_by_token[token_id] = _apply_persisted_position_source_snapshot(
                position=refreshed,
                persisted_snapshot=restored_sources.get(token_id),
            )

        return positions_by_token
