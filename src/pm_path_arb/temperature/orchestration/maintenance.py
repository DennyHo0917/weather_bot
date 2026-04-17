from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import Field

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.config import TemperatureExecutionConfig
from pm_path_arb.temperature.entry_sources import entry_source_from_order
from pm_path_arb.temperature.execution import PaperExecutionLedger, TemperatureExecutionPlanner
from pm_path_arb.temperature.forecast.observations import (
    _official_observed_bucket_stop_loss_start_local_time,
)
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
    ProviderKind,
    ProviderStatus,
    TemperatureBucketShape,
    TemperatureEntrySource,
    TemperatureMetric,
)

_BUY_NO_EXIT_PRICE = Decimal("0.99")
_OBSERVED_BUCKET_STOP_LOSS_PEAK_TIME_LEAD_HOURS = 3
_OBSERVED_BUCKET_STOP_LOSS_PROXIMITY_BUCKETS = 1
_OBSERVED_BUCKET_ADJACENT_STOP_LOSS_REASON = "observed_bucket_adjacent_stop_loss"
_OFFICIAL_OBSERVATION_MARKET_PAUSE_REASON = "official_observation_market_paused"
_OFFICIAL_OBSERVATION_STALE_REASON = "official_observation_stale_after_first_point"


class TemperatureMaintenanceCycleResult(TemperatureBaseModel):
    execution_intents: list[ExecutionIntent] = Field(default_factory=list)
    supplemental_fair_values: list[BucketFairValue] = Field(default_factory=list)


def _to_fahrenheit(value_c: Decimal) -> Decimal:
    return (value_c * Decimal("9") / Decimal("5")) + Decimal("32")


def _to_celsius(value_f: Decimal) -> Decimal:
    return (value_f - Decimal("32")) * Decimal("5") / Decimal("9")


def _local_time_minutes(value: time) -> int:
    return (value.hour * 60) + value.minute


def _local_time_from_minutes(total_minutes: int) -> time:
    bounded_minutes = max(0, min((23 * 60) + 59, total_minutes))
    return time(hour=bounded_minutes // 60, minute=bounded_minutes % 60)


def _subtract_hours_from_local_time(value: time, *, hours: int) -> time:
    return _local_time_from_minutes(_local_time_minutes(value) - (hours * 60))


def _later_local_time(first: time, second: time) -> time:
    if _local_time_minutes(first) >= _local_time_minutes(second):
        return first
    return second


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


def _risk_predicted_high_bucket_for_market(
    *,
    forecast_snapshot: ForecastSnapshot | None,
    market_unit: str,
) -> int | None:
    official_forecast = None if forecast_snapshot is None else forecast_snapshot.official_forecast
    if official_forecast is None or official_forecast.status != "success":
        return None

    target_unit = str(market_unit or "C").upper()
    if target_unit == "C":
        if official_forecast.predicted_high_c is None:
            return None
        return round_temperature_bucket_for_unit(official_forecast.predicted_high_c, unit="C")

    predicted_high = official_forecast.predicted_high_ref
    source_unit = str(official_forecast.reference_unit or "C").upper()
    if predicted_high is None:
        predicted_high_c = official_forecast.predicted_high_c
        if predicted_high_c is None:
            return None
        predicted_high = _to_fahrenheit(predicted_high_c)
        source_unit = "F"

    if source_unit != target_unit:
        if source_unit == "C" and target_unit == "F":
            predicted_high = _to_fahrenheit(predicted_high)
        elif source_unit == "F" and target_unit == "C":
            predicted_high = _to_celsius(predicted_high)
        else:
            return None
    return round_temperature_bucket_for_unit(predicted_high, unit=target_unit)


def _provider_peak_local_minutes(
    provider,
    *,
    timezone_name: str,
    target_date,
) -> int | None:
    timezone = ZoneInfo(timezone_name)
    peak_point = None
    for point in provider.hourly_points:
        local_point_time = point.ts_utc.astimezone(timezone)
        if local_point_time.date() != target_date:
            continue
        if peak_point is None or point.temp_c > peak_point.temp_c or (
            point.temp_c == peak_point.temp_c and point.ts_utc < peak_point.ts_utc
        ):
            peak_point = point
    if peak_point is None:
        return None
    local_peak_time = peak_point.ts_utc.astimezone(timezone)
    return (local_peak_time.hour * 60) + local_peak_time.minute


def _predicted_peak_window_start_local_time(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot | None,
) -> time | None:
    if forecast_snapshot is None:
        return None

    peak_minutes_by_provider: list[int] = []
    for provider in forecast_snapshot.providers:
        if provider.provider_kind is not ProviderKind.PRIMARY:
            continue
        # Only trust fresh-success providers for a hard exit gate.
        if provider.status is not ProviderStatus.SUCCESS:
            continue
        peak_minutes = _provider_peak_local_minutes(
            provider,
            timezone_name=event.timezone,
            target_date=event.target_date,
        )
        if peak_minutes is not None:
            peak_minutes_by_provider.append(peak_minutes)

    if not peak_minutes_by_provider:
        return None

    peak_minutes_by_provider.sort()
    midpoint = len(peak_minutes_by_provider) // 2
    median_peak_minutes = peak_minutes_by_provider[midpoint]
    if len(peak_minutes_by_provider) % 2 == 0:
        median_peak_minutes = (
            peak_minutes_by_provider[midpoint - 1] + peak_minutes_by_provider[midpoint]
        ) // 2
    return _subtract_hours_from_local_time(
        _local_time_from_minutes(median_peak_minutes),
        hours=_OBSERVED_BUCKET_STOP_LOSS_PEAK_TIME_LEAD_HOURS,
    )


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
    start_local_time: time,
) -> bool:
    if event.metric is not TemperatureMetric.DAILY_HIGH:
        return True
    local_now = now.astimezone(ZoneInfo(event.timezone))
    return local_now.time() >= start_local_time


def _observed_bucket_adjacent_stop_loss_active(
    *,
    event: TemperatureMarketEvent,
    position: PositionThesis,
    forecast_snapshot: ForecastSnapshot | None,
    now: datetime,
    start_local_time: time,
) -> bool:
    if not _observed_bucket_stop_loss_window_open(
        event=event,
        now=now,
        start_local_time=start_local_time,
    ):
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
    predicted_high_bucket = _risk_predicted_high_bucket_for_market(
        forecast_snapshot=forecast_snapshot,
        market_unit=market_unit,
    )
    if (
        predicted_high_bucket is not None
        and observed_bucket < predicted_high_bucket - _OBSERVED_BUCKET_STOP_LOSS_PROXIMITY_BUCKETS
    ):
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
        observed_bucket_stop_loss_start_local_time = _official_observed_bucket_stop_loss_start_local_time(
            city_key=event.city_key,
            source_name=event.resolution_source.source_name,
            default_start_local_time=execution.observed_bucket_stop_loss_start_local_time,
        )
        enforce_peak_window_gate = True
        if event.buckets:
            market_unit = str(event.buckets[0].reference_unit or "C").upper()
            observed_bucket = _risk_observed_bucket_for_market(
                forecast_snapshot=forecast_snapshot,
                market_unit=market_unit,
            )
            predicted_high_bucket = _risk_predicted_high_bucket_for_market(
                forecast_snapshot=forecast_snapshot,
                market_unit=market_unit,
            )
            if (
                observed_bucket is not None
                and predicted_high_bucket is not None
                and observed_bucket >= predicted_high_bucket
            ):
                enforce_peak_window_gate = False
        predicted_peak_window_start_local_time = _predicted_peak_window_start_local_time(
            event=event,
            forecast_snapshot=forecast_snapshot,
        )
        if enforce_peak_window_gate and predicted_peak_window_start_local_time is not None:
            observed_bucket_stop_loss_start_local_time = _later_local_time(
                observed_bucket_stop_loss_start_local_time,
                predicted_peak_window_start_local_time,
            )
        observed_stop_loss_tokens = {
            token_id
            for token_id, position in positions_by_token.items()
            if token_id in no_token_ids
            and _observed_bucket_adjacent_stop_loss_active(
                event=event,
                position=position,
                forecast_snapshot=forecast_snapshot,
                now=now,
                start_local_time=observed_bucket_stop_loss_start_local_time,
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
