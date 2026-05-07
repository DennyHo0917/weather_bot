from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.config import TemperatureExecutionConfig
from pm_path_arb.temperature.entry_sources import entry_source_from_candidate, entry_source_from_order
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.risk.limits import RiskApprovedCandidate
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    PositionState,
    TemperatureEntrySource,
    TemperatureOrderState,
)

_BUY_NO_SAME_DAY_BAND_REASON = "buy_no_same_day_band_entry"
_BUY_NO_SAME_DAY_NEW_HIGH_BREAKOUT_REASON = "buy_no_same_day_new_high_breakout_entry"
_BUY_NO_SAME_DAY_PRE_BREAKOUT_REASON = "buy_no_same_day_pre_breakout_entry"
_REQUIRED_EXIT_REASON = "required_exit"
_PASSIVE_EXIT_THRESHOLD_QUOTE = Decimal("0.99")
_ORDINARY_BUY_NO_MAX_QUOTE_AGE_SECONDS = 180
_ORDINARY_BUY_NO_WIDE_SPREAD_THRESHOLD_TICKS = Decimal("5")
_SAME_DAY_ORDINARY_BUY_NO_DECISION_REASONS = {"same_day_prediction_outside_range_no"}
_BREAKOUT_BUY_NO_DECISION_REASONS = {
    "official_new_high_invalidated_lower_exact_bucket",
}
_PRE_BREAKOUT_BUY_NO_DECISION_REASONS = {
    "official_pre_breakout_current_bucket",
}


def _floor_to_tick(value: Decimal, tick_size: Decimal) -> Decimal:
    ticks = (value / tick_size).quantize(Decimal("1"), rounding=ROUND_FLOOR)
    return ticks * tick_size


def _ceil_to_tick(value: Decimal, tick_size: Decimal) -> Decimal:
    ticks = (value / tick_size).quantize(Decimal("1"), rounding=ROUND_CEILING)
    return ticks * tick_size


def _book_is_invalid(bucket: TemperatureBucketMarket) -> bool:
    if bucket.best_ask is None:
        return True
    if bucket.best_bid is not None and bucket.best_bid >= bucket.best_ask:
        return True
    if bucket.tick_size <= 0 or bucket.min_order_size <= 0:
        return True
    return False


def _is_ordinary_buy_no_order(order: TemperatureOrder) -> bool:
    return (
        order.side is Side.BUY
        and order.position_id is None
        and entry_source_from_order(order) is TemperatureEntrySource.ORDINARY
    )


def _is_buy_no_entry_order(order: TemperatureOrder) -> bool:
    return order.side is Side.BUY and order.position_id is None and entry_source_from_order(order) is not None


def _buy_no_book_below_floor(
    *,
    bucket: TemperatureBucketMarket,
    execution: TemperatureExecutionConfig,
    entry_source: TemperatureEntrySource | None,
) -> bool:
    return (
        entry_source is TemperatureEntrySource.ORDINARY
        and (bucket.best_ask is None or bucket.best_ask < execution.buy_no_min_entry_price)
    )


def _meets_passive_exit_inventory_threshold(
    *,
    position: PositionThesis,
    configured_order_shares: Decimal | None,
) -> bool:
    ordinary_open_size = _ordinary_open_size(position)
    if ordinary_open_size <= 0:
        return False
    position_specific_threshold = position.ordinary_passive_exit_threshold_size
    if position_specific_threshold is not None:
        effective_threshold = min(position_specific_threshold, ordinary_open_size)
    else:
        effective_threshold = configured_order_shares
    if effective_threshold is None or effective_threshold <= 0:
        return False
    return ordinary_open_size >= effective_threshold


def _ordinary_open_size(position: PositionThesis) -> Decimal:
    return position.source_open_size(
        TemperatureEntrySource.ORDINARY,
        include_unclassified_in_ordinary=True,
    )


def _is_passive_exit_order(order: TemperatureOrder) -> bool:
    return (
        order.side is Side.SELL
        and order.position_id is not None
        and order.rationale != _REQUIRED_EXIT_REASON
    )


def _entry_quote_from_live_book(
    *,
    bucket: TemperatureBucketMarket,
    fair_value: BucketFairValue,
    execution: TemperatureExecutionConfig,
) -> Decimal:
    economic_ceiling = _floor_to_tick(
        fair_value.entry_price_target
        - (Decimal(execution.entry_buffer_ticks) * bucket.tick_size),
        bucket.tick_size,
    )
    passive_improvement = (
        bucket.tick_size
        if bucket.best_bid is None
        else bucket.best_bid + (Decimal(execution.maker_tick_improvement) * bucket.tick_size)
    )
    return min(economic_ceiling, passive_improvement)


def _spread_ticks(bucket: TemperatureBucketMarket) -> Decimal | None:
    if (
        bucket.best_bid is None
        or bucket.best_ask is None
        or bucket.tick_size <= 0
        or bucket.best_bid >= bucket.best_ask
    ):
        return None
    return (bucket.best_ask - bucket.best_bid) / bucket.tick_size


def _ordinary_buy_no_entry_quote(
    *,
    bucket: TemperatureBucketMarket,
) -> tuple[Decimal | None, bool]:
    if bucket.best_ask is None:
        return None, False
    spread_ticks = _spread_ticks(bucket)
    if (
        spread_ticks is not None
        and spread_ticks > _ORDINARY_BUY_NO_WIDE_SPREAD_THRESHOLD_TICKS
        and bucket.best_bid is not None
    ):
        return bucket.best_bid, True
    return bucket.best_ask, False


def _breakout_buy_no_entry_quote(
    *,
    bucket: TemperatureBucketMarket,
) -> Decimal | None:
    if bucket.best_ask is None or bucket.best_ask <= 0:
        return None
    if bucket.second_best_ask is not None:
        return min(bucket.second_best_ask, Decimal("0.99"))
    return min(bucket.best_ask + bucket.tick_size, Decimal("0.99"))


def _exit_quote_from_live_book(
    *,
    bucket: TemperatureBucketMarket,
    fair_value: BucketFairValue,
    execution: TemperatureExecutionConfig,
    threshold_reached: bool,
) -> Decimal:
    if threshold_reached:
        return _PASSIVE_EXIT_THRESHOLD_QUOTE
    economic_floor = _ceil_to_tick(
        fair_value.exit_price_target
        + (Decimal(execution.exit_buffer_ticks) * bucket.tick_size),
        bucket.tick_size,
    )
    passive_ask_improvement = bucket.best_ask - (
        Decimal(execution.maker_tick_improvement) * bucket.tick_size
    )
    return max(economic_floor, passive_ask_improvement)


def _required_exit_quote_from_live_book(
    *,
    bucket: TemperatureBucketMarket,
    fair_value: BucketFairValue,
    execution: TemperatureExecutionConfig,
) -> Decimal:
    if bucket.best_bid is not None:
        return bucket.best_bid
    return _exit_quote_from_live_book(
        bucket=bucket,
        fair_value=fair_value,
        execution=execution,
        threshold_reached=False,
    )


class TemperatureExecutionPlanner:
    def build_entry_intent(
        self,
        *,
        approved: RiskApprovedCandidate,
        execution: TemperatureExecutionConfig,
        now: datetime,
        remaining_t1_cycles: int | None = None,
    ) -> ExecutionIntent:
        envelope = approved.envelope
        candidate = envelope.candidate
        bucket = envelope.bucket
        fair_value = envelope.fair_value

        if remaining_t1_cycles is not None and remaining_t1_cycles < execution.min_lifecycle_t1_cycles:
            return ExecutionIntent(
                intent_id=f"{candidate.candidate_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=candidate.token_id,
                candidate_id=candidate.candidate_id,
                reason="event_locked",
                created_at=now,
            )
        if _book_is_invalid(bucket):
            return ExecutionIntent(
                intent_id=f"{candidate.candidate_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=candidate.token_id,
                candidate_id=candidate.candidate_id,
                reason="invalid_book",
                created_at=now,
            )

        if candidate.side == "buy_no":
            if _buy_no_book_below_floor(
                bucket=bucket,
                execution=execution,
                entry_source=entry_source_from_candidate(candidate),
            ):
                return ExecutionIntent(
                    intent_id=f"{candidate.candidate_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=candidate.token_id,
                    candidate_id=candidate.candidate_id,
                    reason="buy_no_entry_price_below_floor",
                    created_at=now,
                )
            is_breakout_buy_no = candidate.decision_reason in _BREAKOUT_BUY_NO_DECISION_REASONS
            entry_source = entry_source_from_candidate(candidate)
            entry_quote, maker_only = (
                _ordinary_buy_no_entry_quote(bucket=bucket)
                if entry_source is TemperatureEntrySource.ORDINARY
                else (
                    (
                        _breakout_buy_no_entry_quote(bucket=bucket)
                        if is_breakout_buy_no
                        else fair_value.entry_price_target
                    ),
                    False,
                )
            )
            size = approved.decision.proposed_size or Decimal("0")
            if candidate.decision_reason in _SAME_DAY_ORDINARY_BUY_NO_DECISION_REASONS:
                intent_reason = _BUY_NO_SAME_DAY_BAND_REASON
            elif candidate.decision_reason == "official_first_pullback_invalidated_higher_bucket":
                return ExecutionIntent(
                    intent_id=f"{candidate.candidate_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=candidate.token_id,
                    candidate_id=candidate.candidate_id,
                    reason="pullback_breakout_retired",
                    created_at=now,
                )
            elif candidate.decision_reason in _PRE_BREAKOUT_BUY_NO_DECISION_REASONS:
                intent_reason = _BUY_NO_SAME_DAY_PRE_BREAKOUT_REASON
            else:
                intent_reason = _BUY_NO_SAME_DAY_NEW_HIGH_BREAKOUT_REASON
            if entry_quote is None or entry_quote <= 0 or entry_quote >= 1:
                return ExecutionIntent(
                    intent_id=f"{candidate.candidate_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=candidate.token_id,
                    candidate_id=candidate.candidate_id,
                    reason="non_tradable_no_entry_price",
                    created_at=now,
                )
            if size < bucket.min_order_size:
                return ExecutionIntent(
                    intent_id=f"{candidate.candidate_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=candidate.token_id,
                    candidate_id=candidate.candidate_id,
                    reason="below_min_order_size",
                    created_at=now,
                )
            return ExecutionIntent(
                intent_id=f"{candidate.candidate_id}:create",
                action=ExecutionIntentAction.CREATE,
                token_id=candidate.token_id,
                side=Side.BUY,
                candidate_id=candidate.candidate_id,
                price=entry_quote,
                size=size,
                maker_only=maker_only,
                reason=intent_reason,
                created_at=now,
            )

        entry_quote = _entry_quote_from_live_book(
            bucket=bucket,
            fair_value=fair_value,
            execution=execution,
        )
        size = approved.decision.proposed_size or Decimal("0")

        if entry_quote <= 0:
            return ExecutionIntent(
                intent_id=f"{candidate.candidate_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=candidate.token_id,
                candidate_id=candidate.candidate_id,
                reason="non_tradable_entry_price",
                created_at=now,
            )
        if entry_quote >= bucket.best_ask:
            return ExecutionIntent(
                intent_id=f"{candidate.candidate_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=candidate.token_id,
                candidate_id=candidate.candidate_id,
                reason="entry_would_cross_spread",
                created_at=now,
            )
        if size < bucket.min_order_size:
            return ExecutionIntent(
                intent_id=f"{candidate.candidate_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=candidate.token_id,
                candidate_id=candidate.candidate_id,
                reason="below_min_order_size",
                created_at=now,
            )

        return ExecutionIntent(
            intent_id=f"{candidate.candidate_id}:create",
            action=ExecutionIntentAction.CREATE,
            token_id=candidate.token_id,
            side=Side.BUY,
            candidate_id=candidate.candidate_id,
            price=entry_quote,
            size=size,
            reason="risk_approved_entry",
            created_at=now,
        )

    def build_exit_intent(
        self,
        *,
        position: PositionThesis,
        bucket: TemperatureBucketMarket,
        fair_value: BucketFairValue,
        execution: TemperatureExecutionConfig,
        now: datetime,
        has_pending_exit_order: bool = False,
        configured_order_shares: Decimal | None = None,
    ) -> ExecutionIntent:
        if position.status in {PositionState.CLOSED, PositionState.SETTLED}:
            return ExecutionIntent(
                intent_id=f"{position.position_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=position.token_id,
                position_id=position.position_id,
                reason="position_not_exitable",
                created_at=now,
            )
        if has_pending_exit_order or position.status is PositionState.REDUCING:
            return ExecutionIntent(
                intent_id=f"{position.position_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=position.token_id,
                position_id=position.position_id,
                reason="unresolved_exit_order",
                created_at=now,
            )
        if position.exit_required:
            if bucket.best_bid is None and _book_is_invalid(bucket):
                return ExecutionIntent(
                    intent_id=f"{position.position_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=position.token_id,
                    position_id=position.position_id,
                    reason="invalid_book",
                    created_at=now,
                )
            exit_quote = _required_exit_quote_from_live_book(
                bucket=bucket,
                fair_value=fair_value,
                execution=execution,
            )
            if exit_quote <= 0 or exit_quote >= 1:
                return ExecutionIntent(
                    intent_id=f"{position.position_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=position.token_id,
                    position_id=position.position_id,
                    reason="non_tradable_exit_price",
                    created_at=now,
                )
            return ExecutionIntent(
                intent_id=f"{position.position_id}:exit",
                action=ExecutionIntentAction.EXIT,
                token_id=position.token_id,
                side=Side.SELL,
                position_id=position.position_id,
                price=exit_quote,
                size=position.open_size,
                reason=_REQUIRED_EXIT_REASON,
                created_at=now,
            )
        if _book_is_invalid(bucket):
            return ExecutionIntent(
                intent_id=f"{position.position_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=position.token_id,
                position_id=position.position_id,
                reason="invalid_book",
                created_at=now,
            )
        passive_exit_size = _ordinary_open_size(position)
        if passive_exit_size <= 0:
            return ExecutionIntent(
                intent_id=f"{position.position_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=position.token_id,
                position_id=position.position_id,
                reason="no_ordinary_inventory_to_exit",
                created_at=now,
            )
        threshold_reached = _meets_passive_exit_inventory_threshold(
            position=position,
            configured_order_shares=configured_order_shares,
        )
        if not threshold_reached:
            return ExecutionIntent(
                intent_id=f"{position.position_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=position.token_id,
                position_id=position.position_id,
                reason="ordinary_inventory_below_exit_threshold",
                created_at=now,
            )

        exit_quote = _exit_quote_from_live_book(
            bucket=bucket,
            fair_value=fair_value,
            execution=execution,
            threshold_reached=threshold_reached,
        )

        if exit_quote <= 0 or exit_quote >= 1:
            return ExecutionIntent(
                intent_id=f"{position.position_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=position.token_id,
                position_id=position.position_id,
                reason="non_tradable_exit_price",
                created_at=now,
            )
        if bucket.best_bid is not None and exit_quote <= bucket.best_bid:
            return ExecutionIntent(
                intent_id=f"{position.position_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=position.token_id,
                position_id=position.position_id,
                reason="exit_would_cross_spread",
                created_at=now,
            )

        return ExecutionIntent(
            intent_id=f"{position.position_id}:exit",
            action=ExecutionIntentAction.EXIT,
            token_id=position.token_id,
            side=Side.SELL,
            position_id=position.position_id,
            price=exit_quote,
            size=passive_exit_size,
            reason="passive_exit",
            created_at=now,
        )

    def review_resting_entry(
        self,
        *,
        order: TemperatureOrder,
        bucket: TemperatureBucketMarket,
        fair_value: BucketFairValue,
        execution: TemperatureExecutionConfig,
        now: datetime,
        remaining_t1_cycles: int | None = None,
    ) -> ExecutionIntent:
        if order.status not in {TemperatureOrderState.RESTING, TemperatureOrderState.PARTIAL_FILL}:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="order_not_repriceable",
                created_at=now,
            )

        if remaining_t1_cycles is not None and remaining_t1_cycles < execution.min_lifecycle_t1_cycles:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="event_locked",
                created_at=now,
            )
        if _book_is_invalid(bucket):
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="invalid_book",
                created_at=now,
            )
        if _is_buy_no_entry_order(order) and _buy_no_book_below_floor(
            bucket=bucket,
            execution=execution,
            entry_source=entry_source_from_order(order),
        ):
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="buy_no_entry_price_below_floor",
                created_at=now,
            )

        order_age = now - order.created_at
        if _is_ordinary_buy_no_order(order):
            if order.open_size < bucket.min_order_size:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    candidate_id=order.candidate_id,
                    position_id=order.position_id,
                    reason="residual_below_min_order_size",
                    created_at=now,
                )
            if order_age <= timedelta(seconds=_ORDINARY_BUY_NO_MAX_QUOTE_AGE_SECONDS):
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    candidate_id=order.candidate_id,
                    position_id=order.position_id,
                    reason="ordinary_buy_no_recheck_pending",
                    created_at=now,
                )

            refresh_quote, maker_only = _ordinary_buy_no_entry_quote(bucket=bucket)
            if refresh_quote is None or refresh_quote <= 0 or refresh_quote >= 1:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    candidate_id=order.candidate_id,
                    position_id=order.position_id,
                    reason="non_tradable_no_entry_price",
                    created_at=now,
                )
            if bucket.best_ask is not None and bucket.best_ask < execution.buy_no_min_entry_price:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    candidate_id=order.candidate_id,
                    position_id=order.position_id,
                    reason="buy_no_entry_price_below_floor",
                    created_at=now,
                )
            if bucket.best_ask is not None and bucket.best_ask > execution.buy_no_max_entry_price:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    candidate_id=order.candidate_id,
                    position_id=order.position_id,
                    reason="buy_no_entry_price_exceeded",
                    created_at=now,
                )

            return ExecutionIntent(
                intent_id=f"{order.order_id}:replace",
                action=ExecutionIntentAction.REPLACE,
                token_id=order.token_id,
                side=order.side,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                price=refresh_quote,
                size=order.open_size,
                maker_only=maker_only,
                reason="quote_age_exceeded",
                created_at=now,
            )

        if order_age > timedelta(seconds=execution.max_quote_age_seconds):
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="quote_age_exceeded",
                created_at=now,
            )

        economic_ceiling_now = _floor_to_tick(
            fair_value.entry_price_target
            - (Decimal(execution.entry_buffer_ticks) * bucket.tick_size),
            bucket.tick_size,
        )
        if fair_value.ev_net_entry <= 0 or economic_ceiling_now <= 0 or order.price > economic_ceiling_now:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="thesis_broken",
                created_at=now,
            )

        if order.open_size < bucket.min_order_size:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="residual_below_min_order_size",
                created_at=now,
            )

        if order.repricing_count >= execution.max_reprices_per_order:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="max_reprices_reached",
                created_at=now,
            )

        if order_age < timedelta(seconds=execution.min_quote_lifetime_seconds):
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="min_quote_lifetime_not_reached",
                created_at=now,
            )
        next_quote = _entry_quote_from_live_book(
            bucket=bucket,
            fair_value=fair_value,
            execution=execution,
        )

        if next_quote == order.price:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="quote_aligned_with_book",
                created_at=now,
            )
        if bucket.best_ask is not None and next_quote >= bucket.best_ask:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                candidate_id=order.candidate_id,
                position_id=order.position_id,
                reason="replacement_would_cross_spread",
                created_at=now,
            )
        return ExecutionIntent(
            intent_id=f"{order.order_id}:replace",
            action=ExecutionIntentAction.REPLACE,
            token_id=order.token_id,
            side=order.side,
            order_id=order.order_id,
            candidate_id=order.candidate_id,
            position_id=order.position_id,
            price=next_quote,
            size=order.open_size,
            reason="t1_reprice",
            created_at=now,
        )

    def review_resting_exit(
        self,
        *,
        position: PositionThesis,
        order: TemperatureOrder,
        bucket: TemperatureBucketMarket,
        fair_value: BucketFairValue,
        execution: TemperatureExecutionConfig,
        now: datetime,
        configured_order_shares: Decimal | None = None,
    ) -> ExecutionIntent:
        if order.status not in {TemperatureOrderState.RESTING, TemperatureOrderState.PARTIAL_FILL}:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="order_not_repriceable",
                created_at=now,
            )
        if position.status not in {PositionState.OPEN, PositionState.REDUCING}:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="position_not_exitable",
                created_at=now,
            )
        if position.exit_required:
            if order.open_size < bucket.min_order_size:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    position_id=order.position_id,
                    reason="residual_below_min_order_size",
                    created_at=now,
                )
            if bucket.best_bid is None and _book_is_invalid(bucket):
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    position_id=order.position_id,
                    reason="invalid_book",
                    created_at=now,
                )
            next_quote = _required_exit_quote_from_live_book(
                bucket=bucket,
                fair_value=fair_value,
                execution=execution,
            )
            # Once forced-exit is active, never drift to a less aggressive quote.
            if next_quote > order.price:
                next_quote = order.price
            if next_quote <= 0 or next_quote >= 1:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    position_id=order.position_id,
                    reason="non_tradable_exit_price",
                    created_at=now,
                )
            if next_quote == order.price:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    position_id=order.position_id,
                    reason="quote_aligned_with_book",
                    created_at=now,
                )
            return ExecutionIntent(
                intent_id=f"{order.order_id}:replace",
                action=ExecutionIntentAction.REPLACE,
                token_id=order.token_id,
                side=order.side,
                order_id=order.order_id,
                position_id=order.position_id,
                price=next_quote,
                size=order.open_size,
                reason=_REQUIRED_EXIT_REASON,
                created_at=now,
            )
        if _book_is_invalid(bucket):
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="invalid_book",
                created_at=now,
            )

        order_age = now - order.created_at
        if order_age > timedelta(seconds=execution.max_quote_age_seconds):
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="quote_age_exceeded",
                created_at=now,
            )
        if order.open_size < bucket.min_order_size:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="residual_below_min_order_size",
                created_at=now,
            )
        passive_exit_order = _is_passive_exit_order(order)
        desired_size = _ordinary_open_size(position) if passive_exit_order else position.open_size
        if passive_exit_order:
            if desired_size <= 0:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    position_id=order.position_id,
                    reason="no_ordinary_inventory_to_exit",
                    created_at=now,
                )
            threshold_reached = _meets_passive_exit_inventory_threshold(
                position=position,
                configured_order_shares=configured_order_shares,
            )
            if not threshold_reached and order.open_size == order.original_size:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    position_id=order.position_id,
                    reason="ordinary_inventory_below_exit_threshold",
                    created_at=now,
                )
        if order.repricing_count >= execution.max_reprices_per_order:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="max_reprices_reached",
                created_at=now,
            )
        if order_age < timedelta(seconds=execution.min_quote_lifetime_seconds):
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="min_quote_lifetime_not_reached",
                created_at=now,
            )

        next_quote = _exit_quote_from_live_book(
            bucket=bucket,
            fair_value=fair_value,
            execution=execution,
            threshold_reached=False,
        )

        if desired_size < bucket.min_order_size:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:cancel",
                action=ExecutionIntentAction.CANCEL,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="residual_below_min_order_size",
                created_at=now,
            )
        if desired_size != order.open_size:
            if bucket.best_bid is not None and order.price <= bucket.best_bid:
                return ExecutionIntent(
                    intent_id=f"{order.order_id}:hold",
                    action=ExecutionIntentAction.HOLD,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    position_id=order.position_id,
                    reason="replacement_would_cross_spread",
                    created_at=now,
                )
            return ExecutionIntent(
                intent_id=f"{order.order_id}:replace",
                action=ExecutionIntentAction.REPLACE,
                token_id=order.token_id,
                side=order.side,
                order_id=order.order_id,
                position_id=order.position_id,
                price=order.price,
                size=desired_size,
                reason="t1_exit_reprice",
                created_at=now,
            )
        if next_quote == order.price:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="quote_aligned_with_book",
                created_at=now,
            )
        if bucket.best_bid is not None and next_quote <= bucket.best_bid:
            return ExecutionIntent(
                intent_id=f"{order.order_id}:hold",
                action=ExecutionIntentAction.HOLD,
                token_id=order.token_id,
                order_id=order.order_id,
                position_id=order.position_id,
                reason="replacement_would_cross_spread",
                created_at=now,
            )

        return ExecutionIntent(
            intent_id=f"{order.order_id}:replace",
            action=ExecutionIntentAction.REPLACE,
            token_id=order.token_id,
            side=order.side,
            order_id=order.order_id,
            position_id=order.position_id,
            price=next_quote,
            size=desired_size,
            reason="t1_exit_reprice",
            created_at=now,
        )
