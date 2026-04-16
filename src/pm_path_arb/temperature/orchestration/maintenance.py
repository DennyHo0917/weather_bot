from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import Field

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.config import TemperatureExecutionConfig
from pm_path_arb.temperature.entry_sources import entry_source_from_order
from pm_path_arb.temperature.execution import PaperExecutionLedger, TemperatureExecutionPlanner
from pm_path_arb.temperature.market_semantics import (
    observed_high_bucket_for_unit,
    round_temperature_bucket_for_unit,
)
from pm_path_arb.temperature.models import ForecastSnapshot
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent, build_tradable_bucket_map
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.models.pricing import BucketFairValue, PricingExplanation
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    TemperatureBucketShape,
    TemperatureEntrySource,
    TemperatureMetric,
)

_BUY_NO_EXIT_PRICE = Decimal("0.99")
_OBSERVED_BUCKET_ADJACENT_STOP_LOSS_REASON = "observed_bucket_adjacent_stop_loss"
_OFFICIAL_OBSERVATION_MARKET_PAUSE_REASON = "official_observation_market_paused"
_OFFICIAL_OBSERVATION_STALE_REASON = "official_observation_stale_after_first_point"
_OBSERVED_BUCKET_STOP_LOSS_START_LOCAL_TIME = time(hour=13)


class TemperatureMaintenanceCycleResult(TemperatureBaseModel):
    execution_intents: list[ExecutionIntent] = Field(default_factory=list)
    supplemental_fair_values: list[BucketFairValue] = Field(default_factory=list)


def _to_fahrenheit(value_c: Decimal) -> Decimal:
    return (value_c * Decimal("9") / Decimal("5")) + Decimal("32")


def _to_celsius(value_f: Decimal) -> Decimal:
    return (value_f - Decimal("32")) * Decimal("5") / Decimal("9")


def _risk_observed_bucket_for_market(
    *,
    forecast_snapshot: ForecastSnapshot | None,
    market_unit: str,
) -> int | None:
    observation = None if forecast_snapshot is None else forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return None

    target_unit = str(market_unit or "C").upper()
    observed_high_bucket = observed_high_bucket_for_unit(observation, unit=target_unit)
    if observed_high_bucket is not None:
        return observed_high_bucket

    source_unit = str(observation.reference_unit or "C").upper()
    if target_unit == "C":
        return observation.latest_observed_bucket_c

    observed_temp = observation.latest_observed_temp_ref
    if observed_temp is None:
        observed_temp_c = observation.latest_observed_temp_c
        if observed_temp_c is None:
            return None
        observed_temp = _to_fahrenheit(observed_temp_c)
        source_unit = "F"

    if source_unit != target_unit:
        if source_unit == "C" and target_unit == "F":
            observed_temp = _to_fahrenheit(observed_temp)
        elif source_unit == "F" and target_unit == "C":
            observed_temp = _to_celsius(observed_temp)
        else:
            return None
    return round_temperature_bucket_for_unit(observed_temp, unit=target_unit)


def _bucket_index_for_token(
    *,
    event: TemperatureMarketEvent,
    token_id: str,
) -> int | None:
    for index, bucket in enumerate(event.buckets):
        if token_id in {bucket.token_id, bucket.primary_yes_token_id, bucket.no_token_id}:
            return index
    return None


def _bucket_index_for_observed_value(
    *,
    event: TemperatureMarketEvent,
    observed_bucket: int,
    unit: str,
) -> int | None:
    candidates: list[tuple[tuple[int, int, int, int], int]] = []
    for index, bucket in enumerate(event.buckets):
        if not bucket.contains_integer_value(observed_bucket, unit=unit):
            continue
        lower, upper = bucket.integer_bounds(unit=unit)
        finite = lower is not None and upper is not None
        span = (upper - lower + 1) if finite else 1_000_000
        lower_sort = lower if lower is not None else -1_000_000
        shape_priority = (
            0
            if bucket.bucket_shape in {TemperatureBucketShape.EXACT, TemperatureBucketShape.BOUNDED}
            else 1
        )
        candidates.append(((shape_priority, span, lower_sort, index), index))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _pure_ordinary_buy_no_position(position: PositionThesis) -> bool:
    return (
        position.source_open_size(
            TemperatureEntrySource.ORDINARY,
            include_unclassified_in_ordinary=True,
        )
        > 0
        and position.source_open_size(TemperatureEntrySource.BREAKOUT) <= 0
        and position.source_open_size(TemperatureEntrySource.PULLBACK) <= 0
    )


def _observed_bucket_stop_loss_window_open(
    *,
    event: TemperatureMarketEvent,
    now: datetime,
) -> bool:
    if event.metric is not TemperatureMetric.DAILY_HIGH:
        return True
    local_now = now.astimezone(ZoneInfo(event.timezone))
    return local_now.time() >= _OBSERVED_BUCKET_STOP_LOSS_START_LOCAL_TIME


def _observed_bucket_adjacent_stop_loss_active(
    *,
    event: TemperatureMarketEvent,
    position: PositionThesis,
    forecast_snapshot: ForecastSnapshot | None,
    now: datetime,
) -> bool:
    if not _observed_bucket_stop_loss_window_open(event=event, now=now):
        return False
    if not event.buckets or not _pure_ordinary_buy_no_position(position):
        return False

    market_unit = str(event.buckets[0].reference_unit or "C").upper()
    observed_bucket = _risk_observed_bucket_for_market(
        forecast_snapshot=forecast_snapshot,
        market_unit=market_unit,
    )
    if observed_bucket is None:
        return False

    observed_index = _bucket_index_for_observed_value(
        event=event,
        observed_bucket=observed_bucket,
        unit=market_unit,
    )
    position_index = _bucket_index_for_token(
        event=event,
        token_id=position.token_id,
    )
    if observed_index is None or position_index is None:
        return False
    return observed_index in {position_index - 1, position_index}


def _synthetic_buy_no_exit_fair_value(
    *,
    token_id: str,
    current_ask: Decimal,
    tick_size: Decimal,
    execution: TemperatureExecutionConfig,
) -> BucketFairValue:
    target_exit = max(
        Decimal("0"),
        _BUY_NO_EXIT_PRICE - (Decimal(execution.exit_buffer_ticks) * tick_size),
    )
    return BucketFairValue(
        pricing_id=f"synthetic-exit:{token_id}",
        token_id=token_id,
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=current_ask,
        exit_price_target=target_exit,
        ev_net_entry=Decimal("0"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            formula_version="buy_no_position_maintenance_v1",
            entry_price_assumption=current_ask,
            exit_price_assumption=_BUY_NO_EXIT_PRICE,
        ),
    )


class TemperatureInventoryMaintenanceService:
    def __init__(self, *, execution_planner: TemperatureExecutionPlanner | None = None) -> None:
        self._execution_planner = execution_planner or TemperatureExecutionPlanner()

    def review_event(
        self,
        *,
        event: TemperatureMarketEvent,
        fair_values: list[BucketFairValue],
        forecast_snapshot: ForecastSnapshot | None = None,
        ledger: PaperExecutionLedger,
        execution: TemperatureExecutionConfig,
        now: datetime,
        configured_order_shares: Decimal | None = None,
        remaining_t1_cycles: int | None = None,
    ) -> TemperatureMaintenanceCycleResult:
        fair_values_by_token = {fair_value.token_id: fair_value for fair_value in fair_values}
        buckets_by_token = build_tradable_bucket_map(event.buckets)
        no_token_ids = {
            bucket.no_token_id
            for bucket in event.buckets
            if bucket.no_token_id is not None
        }
        event_token_ids = set(buckets_by_token)

        open_orders = [
            order
            for order in ledger.open_orders.values()
            if order.token_id in event_token_ids
        ]
        positions_by_token = {
            token_id: position
            for token_id, position in ledger.positions.items()
            if token_id in event_token_ids
        }
        intents: list[ExecutionIntent] = []
        market_paused_by_observation = (
            forecast_snapshot is not None
            and not forecast_snapshot.official_observation_trading_ok
        )
        if market_paused_by_observation:
            pause_reason = (
                forecast_snapshot.official_observation_trading_reason
                or _OFFICIAL_OBSERVATION_MARKET_PAUSE_REASON
            )
            stale_observation_pause = pause_reason == _OFFICIAL_OBSERVATION_STALE_REASON
            intents.extend(
                ExecutionIntent(
                    intent_id=f"{order.order_id}:cancel",
                    action=ExecutionIntentAction.CANCEL,
                    token_id=order.token_id,
                    order_id=order.order_id,
                    candidate_id=order.candidate_id,
                    position_id=order.position_id,
                    reason=pause_reason,
                    created_at=now,
                )
                for order in sorted(open_orders, key=lambda item: (item.token_id, item.order_id))
                if order.position_id is None
            )
            open_orders = [order for order in open_orders if order.position_id is not None]
            for token_id, position in positions_by_token.items():
                if (
                    not stale_observation_pause
                    or token_id not in no_token_ids
                    or position.exit_required
                ):
                    continue
                updated_position = position.model_copy(update={"exit_required": True})
                positions_by_token[token_id] = updated_position
                ledger.positions[token_id] = updated_position
        observed_stop_loss_tokens = {
            token_id
            for token_id, position in positions_by_token.items()
            if token_id in no_token_ids
            and _observed_bucket_adjacent_stop_loss_active(
                event=event,
                position=position,
                forecast_snapshot=forecast_snapshot,
                now=now,
            )
        }
        for token_id in observed_stop_loss_tokens:
            position = positions_by_token.get(token_id)
            if position is None or position.exit_required:
                continue
            updated_position = position.model_copy(update={"exit_required": True})
            positions_by_token[token_id] = updated_position
            ledger.positions[token_id] = updated_position

        supplemental_fair_values: dict[str, BucketFairValue] = {}
        open_exit_tokens: set[str] = set()
        open_entry_tokens: set[str] = set()

        for order in sorted(open_orders, key=lambda item: (item.token_id, item.order_id)):
            fair_value = fair_values_by_token.get(order.token_id)
            bucket = buckets_by_token.get(order.token_id)
            if order.position_id is None:
                if (
                    order.token_id in observed_stop_loss_tokens
                    and order.side is Side.BUY
                    and entry_source_from_order(order) is TemperatureEntrySource.ORDINARY
                ):
                    intents.append(
                        ExecutionIntent(
                            intent_id=f"{order.order_id}:cancel",
                            action=ExecutionIntentAction.CANCEL,
                            token_id=order.token_id,
                            order_id=order.order_id,
                            candidate_id=order.candidate_id,
                            position_id=order.position_id,
                            reason=_OBSERVED_BUCKET_ADJACENT_STOP_LOSS_REASON,
                            created_at=now,
                        )
                    )
                    continue
                open_entry_tokens.add(order.token_id)
                if order.token_id in no_token_ids and (
                    bucket is None or bucket.best_ask is None
                ):
                    intents.append(
                        ExecutionIntent(
                            intent_id=f"{order.order_id}:cancel",
                            action=ExecutionIntentAction.CANCEL,
                            token_id=order.token_id,
                            order_id=order.order_id,
                            candidate_id=order.candidate_id,
                            position_id=order.position_id,
                            reason="invalid_book",
                            created_at=now,
                        )
                    )
                    continue
                if fair_value is None:
                    intents.append(
                        ExecutionIntent(
                            intent_id=f"{order.order_id}:cancel",
                            action=ExecutionIntentAction.CANCEL,
                            token_id=order.token_id,
                            order_id=order.order_id,
                            candidate_id=order.candidate_id,
                            position_id=order.position_id,
                            reason="thesis_broken",
                            created_at=now,
                        )
                    )
                    continue
            if (
                fair_value is None
                and bucket is not None
                and order.position_id is not None
                and order.token_id in no_token_ids
                and bucket.best_ask is not None
            ):
                fair_value = _synthetic_buy_no_exit_fair_value(
                    token_id=order.token_id,
                    current_ask=bucket.best_ask,
                    tick_size=bucket.tick_size,
                    execution=execution,
                )
                supplemental_fair_values[order.token_id] = fair_value
            if fair_value is None or bucket is None:
                continue
            if order.position_id is not None:
                open_exit_tokens.add(order.token_id)
                position = positions_by_token.get(order.token_id)
                if position is None:
                    intents.append(
                        ExecutionIntent(
                            intent_id=f"{order.order_id}:cancel",
                            action=ExecutionIntentAction.CANCEL,
                            token_id=order.token_id,
                            order_id=order.order_id,
                            position_id=order.position_id,
                            reason="missing_position",
                            created_at=now,
                        )
                    )
                    continue
                position_for_review = (
                    position.model_copy(update={"exit_required": True})
                    if order.token_id in observed_stop_loss_tokens
                    else position
                )
                intents.append(
                    self._execution_planner.review_resting_exit(
                        position=position_for_review,
                        order=order,
                        bucket=bucket,
                        fair_value=fair_value,
                        execution=execution,
                        now=now,
                        configured_order_shares=configured_order_shares,
                    )
                )
                continue

            intents.append(
                self._execution_planner.review_resting_entry(
                    order=order,
                    bucket=bucket,
                    fair_value=fair_value,
                    execution=execution,
                    now=now,
                    remaining_t1_cycles=remaining_t1_cycles,
                )
            )

        for token_id, position in sorted(positions_by_token.items(), key=lambda item: item[0]):
            stop_loss_active = token_id in observed_stop_loss_tokens
            required_exit_active = stop_loss_active or position.exit_required
            if token_id in open_exit_tokens or (
                token_id in open_entry_tokens and not required_exit_active
            ):
                continue
            fair_value = fair_values_by_token.get(token_id)
            bucket = buckets_by_token.get(token_id)
            if (
                fair_value is None
                and bucket is not None
                and token_id in no_token_ids
                and bucket.best_ask is not None
            ):
                fair_value = _synthetic_buy_no_exit_fair_value(
                    token_id=token_id,
                    current_ask=bucket.best_ask,
                    tick_size=bucket.tick_size,
                    execution=execution,
                )
                supplemental_fair_values[token_id] = fair_value
            if fair_value is None or bucket is None:
                continue
            position_for_exit = (
                position.model_copy(update={"exit_required": True})
                if required_exit_active and not position.exit_required
                else position
            )
            intents.append(
                self._execution_planner.build_exit_intent(
                    position=position_for_exit,
                    bucket=bucket,
                    fair_value=fair_value,
                    execution=execution,
                    now=now,
                    has_pending_exit_order=False,
                    configured_order_shares=configured_order_shares,
                )
            )

        return TemperatureMaintenanceCycleResult(
            execution_intents=intents,
            supplemental_fair_values=list(supplemental_fair_values.values()),
        )
