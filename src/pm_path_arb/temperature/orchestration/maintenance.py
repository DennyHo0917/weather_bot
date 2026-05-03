from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import Field

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.config import TemperatureExecutionConfig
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
_OBSERVED_BUCKET_STOP_LOSS_CLEAR_SKY_EXTRA_MINUTES = 30
_OBSERVED_BUCKET_STOP_LOSS_BLOCKED_SKY_REDUCTION_MINUTES = 15
_OBSERVED_BUCKET_STOP_LOSS_PREDICTED_PEAK_WINDOW_MINUTES = 90
_OBSERVED_BUCKET_EXACT_STOP_LOSS_REASON = "observed_bucket_exact_stop_loss"
_OFFICIAL_OBSERVATION_MARKET_PAUSE_REASON = "official_observation_market_paused"
_OFFICIAL_OBSERVATION_STALE_REASON = "official_observation_stale_after_first_point"
_REQUIRED_EXIT_REASON = "required_exit"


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


def _risk_latest_observed_bucket_for_market(
    *,
    forecast_snapshot: ForecastSnapshot | None,
    market_unit: str,
) -> int | None:
    observation = None if forecast_snapshot is None else forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return None

    target_unit = str(market_unit or "C").upper()
    if target_unit == "C":
        if observation.latest_observed_bucket_c is not None:
            return observation.latest_observed_bucket_c
        if observation.latest_observed_temp_c is None:
            return None
        return round_temperature_bucket_for_unit(
            observation.latest_observed_temp_c,
            unit="C",
        )

    observed_temp = observation.latest_observed_temp_ref
    source_unit = str(observation.reference_unit or "C").upper()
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


def _official_predicted_peak_local_time(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot | None,
) -> time | None:
    official_forecast = None if forecast_snapshot is None else forecast_snapshot.official_forecast
    if official_forecast is None or official_forecast.status != "success":
        return None
    for key in ("predicted_peak_local_time", "hourly_peak_local_time"):
        raw_peak_time = official_forecast.metadata.get(key)
        if raw_peak_time is None:
            continue
        try:
            return time.fromisoformat(str(raw_peak_time))
        except ValueError:
            continue
    for key in ("predicted_peak_at", "hourly_peak_at"):
        raw_peak_at = official_forecast.metadata.get(key)
        if raw_peak_at is None:
            continue
        try:
            peak_at = datetime.fromisoformat(str(raw_peak_at).replace("Z", "+00:00"))
        except ValueError:
            continue
        if peak_at.tzinfo is not None:
            peak_at = peak_at.astimezone(ZoneInfo(event.timezone))
        return peak_at.time()
    return None


def _official_predicted_peak_local_at(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot | None,
) -> datetime | None:
    predicted_peak_local_time = _official_predicted_peak_local_time(
        event=event,
        forecast_snapshot=forecast_snapshot,
    )
    if predicted_peak_local_time is None:
        return None
    timezone = ZoneInfo(event.timezone)
    return datetime.combine(
        event.target_date,
        predicted_peak_local_time,
        tzinfo=timezone,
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


def _coerce_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _latest_cloud_fields_from_observation(
    observation,
) -> tuple[str | None, int | None, str | None, str | None]:
    latest_point = None
    for point in observation.hourly_points:
        if latest_point is None or point.ts_utc > latest_point.ts_utc:
            latest_point = point
    if latest_point is not None and (
        latest_point.cloud_cover_text
        or latest_point.cloud_base_ft is not None
        or latest_point.condition
        or latest_point.raw_report
    ):
        return (
            latest_point.cloud_cover_text,
            latest_point.cloud_base_ft,
            latest_point.condition,
            latest_point.raw_report,
        )

    supplementary = observation.metadata.get("supplementary_observations")
    if not isinstance(supplementary, list):
        return None, None, None, None

    latest_supplementary: Mapping[str, object] | None = None
    for item in supplementary:
        if not isinstance(item, Mapping):
            continue
        latest_supplementary = item
    if latest_supplementary is None:
        return None, None, None, None

    return (
        str(latest_supplementary.get("latest_cloud_cover_text") or "") or None,
        _coerce_int(latest_supplementary.get("latest_cloud_base_ft")),
        None,
        str(latest_supplementary.get("latest_raw_report") or "") or None,
    )


def _cloud_context_text(observation) -> tuple[str, int | None]:
    cloud_cover, cloud_base_ft, condition, raw_report = _latest_cloud_fields_from_observation(
        observation
    )
    text = " ".join(
        value
        for value in (cloud_cover, condition, raw_report)
        if value
    ).upper()
    return text, cloud_base_ft


def _weather_tokens(text: str) -> set[str]:
    return {
        token.strip()
        for token in text.replace("/", " ").replace("=", " ").split()
        if token.strip()
    }


def _cloud_suggests_blocked_warming(observation) -> bool:
    text, cloud_base_ft = _cloud_context_text(observation)
    tokens = _weather_tokens(text)
    if any(token.startswith(("OVC", "BKN", "VV", "DZ", "FG", "TS")) for token in tokens):
        return True
    if any(token.startswith(("-RA", "+RA", "RA", "SHRA", "TSRA")) for token in tokens):
        return True
    if cloud_base_ft is not None and cloud_base_ft <= 1500 and "FEW" not in text:
        return True
    return False


def _cloud_suggests_continued_warming(observation) -> bool:
    text, cloud_base_ft = _cloud_context_text(observation)
    if not text or _cloud_suggests_blocked_warming(observation):
        return False
    tokens = _weather_tokens(text)
    if any(token.startswith(("CAVOK", "CLR", "SKC", "NSC", "NCD", "FAIR")) for token in tokens):
        return True
    if any(token.startswith(("FEW", "SCT")) for token in tokens):
        return cloud_base_ft is None or cloud_base_ft >= 1500
    return False


def _warming_failure_confirmation_minutes(
    *,
    observation,
    execution: TemperatureExecutionConfig,
) -> int:
    minutes = execution.observed_bucket_stop_loss_confirmation_minutes
    if _cloud_suggests_continued_warming(observation):
        minutes += _OBSERVED_BUCKET_STOP_LOSS_CLEAR_SKY_EXTRA_MINUTES
    elif _cloud_suggests_blocked_warming(observation):
        minutes -= _OBSERVED_BUCKET_STOP_LOSS_BLOCKED_SKY_REDUCTION_MINUTES
    return max(0, minutes)


def _aware_datetime(value: datetime, *, default_tz=UTC) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=default_tz)
    return value


def _hourly_point_bucket_for_market(point, *, market_unit: str) -> int | None:
    target_unit = str(market_unit or "C").upper()
    if target_unit == "C":
        return round_temperature_bucket_for_unit(point.temp_c, unit="C")

    observed_temp = point.temp_ref
    source_unit = str(point.reference_unit or "C").upper()
    if observed_temp is None:
        observed_temp = _to_fahrenheit(point.temp_c)
        source_unit = "F"

    if source_unit != target_unit:
        if source_unit == "C" and target_unit == "F":
            observed_temp = _to_fahrenheit(observed_temp)
        elif source_unit == "F" and target_unit == "C":
            observed_temp = _to_celsius(observed_temp)
        else:
            return None
    return round_temperature_bucket_for_unit(observed_temp, unit=target_unit)


def _datetime_in_window(
    value: datetime,
    *,
    window_start: datetime,
    window_end: datetime,
    now: datetime,
) -> bool:
    local_value = _aware_datetime(value).astimezone(window_start.tzinfo)
    local_now = now.astimezone(window_start.tzinfo)
    return window_start <= local_value <= window_end and local_value <= local_now


def _minutes_since_predicted_peak_window_observed_touch(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot | None,
    observed_bucket: int,
    market_unit: str,
    now: datetime,
) -> int | None:
    observation = None if forecast_snapshot is None else forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return None

    predicted_peak_local_at = _official_predicted_peak_local_at(
        event=event,
        forecast_snapshot=forecast_snapshot,
    )
    if predicted_peak_local_at is None:
        return None

    window_delta = timedelta(
        minutes=_OBSERVED_BUCKET_STOP_LOSS_PREDICTED_PEAK_WINDOW_MINUTES
    )
    window_start = predicted_peak_local_at - window_delta
    window_end = predicted_peak_local_at + window_delta
    local_now = now.astimezone(ZoneInfo(event.timezone))
    if local_now < window_start:
        return None

    candidate_times: list[datetime] = []
    for point in observation.hourly_points:
        point_bucket = _hourly_point_bucket_for_market(point, market_unit=market_unit)
        if point_bucket != observed_bucket:
            continue
        if not _datetime_in_window(
            point.ts_utc,
            window_start=window_start,
            window_end=window_end,
            now=now,
        ):
            continue
        candidate_times.append(_aware_datetime(point.ts_utc).astimezone(UTC))

    latest_bucket = _risk_latest_observed_bucket_for_market(
        forecast_snapshot=forecast_snapshot,
        market_unit=market_unit,
    )
    if observation.latest_observed_at is not None and latest_bucket == observed_bucket:
        if _datetime_in_window(
            observation.latest_observed_at,
            window_start=window_start,
            window_end=window_end,
            now=now,
        ):
            candidate_times.append(
                _aware_datetime(observation.latest_observed_at).astimezone(UTC)
            )

    if observation.peak_observed_at is not None:
        if _datetime_in_window(
            observation.peak_observed_at,
            window_start=window_start,
            window_end=window_end,
            now=now,
        ):
            candidate_times.append(
                _aware_datetime(observation.peak_observed_at).astimezone(UTC)
            )

    if not candidate_times:
        return None
    latest_touch = max(candidate_times)
    return max(0, int((now.astimezone(UTC) - latest_touch).total_seconds() // 60))


def _warming_continuation_guard_active(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot | None,
    observed_bucket: int,
    predicted_high_bucket: int | None,
    market_unit: str,
    execution: TemperatureExecutionConfig,
    now: datetime,
) -> bool:
    if predicted_high_bucket is None or predicted_high_bucket <= observed_bucket:
        return False
    observation = None if forecast_snapshot is None else forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return True

    minutes_since_peak = _minutes_since_predicted_peak_window_observed_touch(
        event=event,
        forecast_snapshot=forecast_snapshot,
        observed_bucket=observed_bucket,
        market_unit=market_unit,
        now=now,
    )
    if minutes_since_peak is None:
        return True

    required_minutes = _warming_failure_confirmation_minutes(
        observation=observation,
        execution=execution,
    )
    if minutes_since_peak < required_minutes:
        return True

    latest_bucket = _risk_latest_observed_bucket_for_market(
        forecast_snapshot=forecast_snapshot,
        market_unit=market_unit,
    )
    if latest_bucket is not None and latest_bucket > observed_bucket:
        return True
    return False


def _observed_bucket_stop_loss_window_open(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot | None,
    observed_bucket: int,
    market_unit: str,
    execution: TemperatureExecutionConfig,
    now: datetime,
) -> bool:
    if event.metric is not TemperatureMetric.DAILY_HIGH:
        return True
    observation = None if forecast_snapshot is None else forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return False
    if observation.observation_finalized:
        return True
    local_now = now.astimezone(ZoneInfo(event.timezone))
    if local_now.time() < execution.observed_bucket_stop_loss_start_local_time:
        return False

    minutes_since_peak = _minutes_since_predicted_peak_window_observed_touch(
        event=event,
        forecast_snapshot=forecast_snapshot,
        observed_bucket=observed_bucket,
        market_unit=market_unit,
        now=now,
    )
    if minutes_since_peak is None:
        return False

    required_minutes = _warming_failure_confirmation_minutes(
        observation=observation,
        execution=execution,
    )
    return minutes_since_peak >= required_minutes


def _observed_bucket_exact_stop_loss_active(
    *,
    event: TemperatureMarketEvent,
    position: PositionThesis,
    forecast_snapshot: ForecastSnapshot | None,
    execution: TemperatureExecutionConfig,
    now: datetime,
) -> bool:
    if not event.buckets or not _pure_ordinary_buy_no_position(position):
        return False

    market_unit = str(event.buckets[0].reference_unit or "C").upper()
    observed_bucket = _risk_observed_bucket_for_market(
        forecast_snapshot=forecast_snapshot,
        market_unit=market_unit,
    )
    if observed_bucket is None:
        return False
    if not _observed_bucket_stop_loss_window_open(
        event=event,
        forecast_snapshot=forecast_snapshot,
        observed_bucket=observed_bucket,
        market_unit=market_unit,
        execution=execution,
        now=now,
    ):
        return False
    predicted_high_bucket = _risk_predicted_high_bucket_for_market(
        forecast_snapshot=forecast_snapshot,
        market_unit=market_unit,
    )
    if _warming_continuation_guard_active(
        event=event,
        forecast_snapshot=forecast_snapshot,
        observed_bucket=observed_bucket,
        predicted_high_bucket=predicted_high_bucket,
        market_unit=market_unit,
        execution=execution,
        now=now,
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
    return observed_index == position_index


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
                if order.position_id is None or stale_observation_pause
            )
            if stale_observation_pause:
                # Stale official observations should only block new exposure and avoid
                # forcing maintenance exits for already-open positions.
                return TemperatureMaintenanceCycleResult(
                    execution_intents=intents,
                    supplemental_fair_values=[],
                )
            open_orders = [order for order in open_orders if order.position_id is not None]
        observed_stop_loss_tokens = {
            token_id
            for token_id, position in positions_by_token.items()
            if token_id in no_token_ids
            and _observed_bucket_exact_stop_loss_active(
                event=event,
                position=position,
                forecast_snapshot=forecast_snapshot,
                execution=execution,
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
                position = positions_by_token.get(order.token_id)
                required_exit_active = order.token_id in observed_stop_loss_tokens or (
                    position is not None and position.exit_required
                )
                if (
                    required_exit_active
                    and order.side is Side.BUY
                ):
                    intents.append(
                        ExecutionIntent(
                            intent_id=f"{order.order_id}:cancel",
                            action=ExecutionIntentAction.CANCEL,
                            token_id=order.token_id,
                            order_id=order.order_id,
                            candidate_id=order.candidate_id,
                            position_id=order.position_id,
                            reason=(
                                _OBSERVED_BUCKET_EXACT_STOP_LOSS_REASON
                                if order.token_id in observed_stop_loss_tokens
                                else _REQUIRED_EXIT_REASON
                            ),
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
