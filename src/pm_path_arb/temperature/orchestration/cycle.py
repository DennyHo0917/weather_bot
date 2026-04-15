from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import Field

from pm_path_arb.state_machines.temperature_sm import CandidateStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.market_semantics import (
    bucket_invalidated_by_observed_high,
    bucket_is_strictly_above_observed_high,
    observed_high_bucket_for_unit,
    round_temperature_bucket_for_unit,
)
from pm_path_arb.temperature.alpha import (
    AlphaAuditRecord,
    AlphaComputationResult,
    ScoredTemperatureOpportunity,
    TemperatureAlphaService,
)
from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.forecast.observations import (
    _official_pullback_breakout_start_local_time,
)
from pm_path_arb.temperature.execution import TemperatureExecutionPlanner
from pm_path_arb.temperature.models import (
    TemperatureCityProfile,
    TemperatureNextDayNoAnchorState,
    TemperatureSameDayNoAnchorState,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.decisions import ExecutionIntent, TradeCandidate
from pm_path_arb.temperature.models.forecasts import ForecastSnapshot, TemperatureDistribution
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.pricing import BucketPricingContext, TemperatureFairValueService
from pm_path_arb.temperature.risk import (
    CandidateEnvelope,
    RiskEvaluationBatch,
    TemperatureCandidateSelector,
    TemperatureExposureSnapshot,
    TemperatureKillSwitchState,
    TemperatureRiskPolicyService,
)
from pm_path_arb.temperature.types import (
    CandidateState,
    ProviderStatus,
    TemperatureAlphaStatus,
    TemperatureBucketShape,
)

_BUY_NO_EXIT_PRICE = Decimal("0.99")
_BUY_NO_MIN_PROFIT = Decimal("0.05")
_BUY_NO_PROTECTED_BUCKETS_PER_SIDE = 2
_DEFAULT_SAME_DAY_NO_FORECAST_START_LOCAL_TIME = time(hour=1)
_SAME_DAY_NO_FORECAST_START_LOCAL_TIME_BY_CITY_KEY = {
    "seoul": time(hour=4),
}
_SAME_DAY_NO_BAND_REASON = "same_day_prediction_outside_range_no"
_NEXT_DAY_NO_BAND_REASON = "next_day_prediction_outside_range_no"
_SAME_DAY_BREAKOUT_LOWER_NO_REASON = "official_new_high_invalidated_lower_exact_bucket"
_SAME_DAY_PULLBACK_UPPER_NO_REASON = "official_first_pullback_invalidated_higher_bucket"


def _buy_no_top_of_book_is_within_entry_bounds(
    *,
    no_bucket: TemperatureBucketMarket,
    execution: TemperatureExecutionConfig,
) -> bool:
    if no_bucket.best_ask is None:
        return False
    return (
        no_bucket.best_ask > 0
        and no_bucket.best_ask >= execution.buy_no_min_entry_price
        and no_bucket.best_ask <= execution.buy_no_max_entry_price
    )


def _rank_scores(
    scores: list[ScoredTemperatureOpportunity],
) -> list[ScoredTemperatureOpportunity]:
    ranked = sorted(
        scores,
        key=lambda item: (
            -item.final_score,
            -item.entry_ev_net,
            item.token_id,
        ),
    )
    return [
        score.model_copy(update={"rank_within_event": index})
        for index, score in enumerate(ranked, start=1)
    ]


def _is_next_local_day(*, event: TemperatureMarketEvent, now: datetime) -> bool:
    local_today = now.astimezone(ZoneInfo(event.timezone)).date()
    return (event.target_date - local_today).days == 1


def _is_same_local_day(*, event: TemperatureMarketEvent, now: datetime) -> bool:
    return now.astimezone(ZoneInfo(event.timezone)).date() == event.target_date


def _to_fahrenheit(value_c: Decimal) -> Decimal:
    return (value_c * Decimal("9") / Decimal("5")) + Decimal("32")


def _to_celsius(value_f: Decimal) -> Decimal:
    return (value_f - Decimal("32")) * Decimal("5") / Decimal("9")


def _temperature_point_bucket(point, *, unit: str) -> int:
    target_unit = unit.upper()
    source_unit = str(getattr(point, "reference_unit", "C") or "C").upper()
    source_value = getattr(point, "temp_ref", None)
    if source_value is not None and source_unit == target_unit:
        return round_temperature_bucket_for_unit(Decimal(str(source_value)), unit=target_unit)

    value_c = point.temp_c
    if target_unit == "F":
        return round_temperature_bucket_for_unit(_to_fahrenheit(value_c), unit=target_unit)
    return round_temperature_bucket_for_unit(value_c, unit=target_unit)


def _convert_predicted_bucket(
    value: int,
    *,
    source_unit: str,
    target_unit: str,
) -> int:
    source = source_unit.upper()
    target = target_unit.upper()
    if source == target:
        return value
    if source == "C" and target == "F":
        converted = _to_fahrenheit(Decimal(value))
    elif source == "F" and target == "C":
        converted = _to_celsius(Decimal(value))
    else:
        raise ValueError(f"unsupported temperature unit conversion: {source_unit} -> {target_unit}")
    return round_temperature_bucket_for_unit(converted, unit=target)


def _unique_predicted_buckets(*values: int | None) -> tuple[int, ...]:
    unique: list[int] = []
    for value in values:
        if value is None or value in unique:
            continue
        unique.append(value)
    return tuple(unique)


def _finite_bucket_span(bucket: TemperatureBucketMarket, *, unit: str) -> int | None:
    lower, upper = bucket.integer_bounds(unit=unit)
    if lower is None or upper is None or upper < lower:
        return None
    return upper - lower + 1


def _typical_bucket_span(
    *,
    event: TemperatureMarketEvent,
    unit: str,
) -> int:
    spans = [
        span
        for span in (
            _finite_bucket_span(bucket, unit=unit)
            for bucket in event.buckets
        )
        if span is not None and span > 0
    ]
    return min(spans) if spans else 1


def _predicted_center_bucket(
    *,
    event: TemperatureMarketEvent,
    predicted_bucket: int,
    unit: str,
) -> TemperatureBucketMarket | None:
    containing = [
        bucket
        for bucket in event.buckets
        if bucket.contains_integer_value(predicted_bucket, unit=unit)
    ]
    if not containing:
        return None

    def sort_key(bucket: TemperatureBucketMarket) -> tuple[int, int, int, int]:
        lower, upper = bucket.integer_bounds(unit=unit)
        finite = lower is not None and upper is not None
        span = (upper - lower + 1) if finite else 1_000_000
        lower_sort = lower if lower is not None else -1_000_000
        shape_priority = (
            0
            if bucket.bucket_shape in {TemperatureBucketShape.EXACT, TemperatureBucketShape.BOUNDED}
            else 1
        )
        return (shape_priority, span, lower_sort, 0 if finite else 1)

    return min(containing, key=sort_key)


def _protected_band_bounds(
    *,
    event: TemperatureMarketEvent,
    predicted_bucket: int,
    unit: str,
) -> tuple[int, int]:
    typical_span = _typical_bucket_span(event=event, unit=unit)
    extension = typical_span * _BUY_NO_PROTECTED_BUCKETS_PER_SIDE
    center_bucket = _predicted_center_bucket(
        event=event,
        predicted_bucket=predicted_bucket,
        unit=unit,
    )
    if center_bucket is None:
        return predicted_bucket - extension, predicted_bucket + extension

    lower, upper = center_bucket.integer_bounds(unit=unit)
    if center_bucket.bucket_shape is TemperatureBucketShape.OPEN_LOW:
        effective_upper = upper if upper is not None else predicted_bucket
        effective_lower = effective_upper - typical_span + 1
        return effective_lower, effective_upper + extension
    if center_bucket.bucket_shape is TemperatureBucketShape.OPEN_HIGH:
        effective_lower = lower if lower is not None else predicted_bucket
        effective_upper = effective_lower + typical_span - 1
        return effective_lower - extension, effective_upper
    if lower is None or upper is None:
        return predicted_bucket - extension, predicted_bucket + extension
    return lower - extension, upper + extension


def _same_day_buy_no_forecast_window_open(
    *,
    event: TemperatureMarketEvent,
    now: datetime,
) -> bool:
    local_now = now.astimezone(ZoneInfo(event.timezone))
    start_local_time = _SAME_DAY_NO_FORECAST_START_LOCAL_TIME_BY_CITY_KEY.get(
        str(event.city_key or "").strip().casefold(),
        _DEFAULT_SAME_DAY_NO_FORECAST_START_LOCAL_TIME,
    )
    return (local_now.hour, local_now.minute) >= (
        start_local_time.hour,
        start_local_time.minute,
    )


def _predicted_high_bucket(
    distribution: TemperatureDistribution,
    *,
    unit: str = "C",
) -> int | None:
    probabilities = distribution.probabilities_by_temp_c
    if not probabilities:
        return None
    total_probability = sum(probabilities.values(), Decimal("0"))
    if total_probability <= 0:
        return None
    weighted_sum = sum(Decimal(temp_c) * probability for temp_c, probability in probabilities.items())
    mean_temp_c = weighted_sum / total_probability
    if unit.upper() == "F":
        return round_temperature_bucket_for_unit(_to_fahrenheit(mean_temp_c), unit=unit)
    return round_temperature_bucket_for_unit(mean_temp_c, unit=unit)


def _official_predicted_high_bucket(
    forecast_snapshot: ForecastSnapshot,
    *,
    unit: str = "C",
) -> int | None:
    official_forecast = forecast_snapshot.official_forecast
    if (
        official_forecast is None
        or official_forecast.status != "success"
        or official_forecast.predicted_high_c is None
    ):
        return None
    requested_unit = unit.upper()
    source_unit = official_forecast.reference_unit.upper()
    if requested_unit == source_unit and official_forecast.predicted_high_ref is not None:
        return round_temperature_bucket_for_unit(
            official_forecast.predicted_high_ref,
            unit=requested_unit,
        )
    if requested_unit == "F":
        return round_temperature_bucket_for_unit(
            _to_fahrenheit(official_forecast.predicted_high_c),
            unit=requested_unit,
        )
    return round_temperature_bucket_for_unit(
        official_forecast.predicted_high_c,
        unit=requested_unit,
    )


def _effective_same_day_no_anchor_bucket(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
) -> int | None:
    market_unit = _market_reference_unit(event)
    predicted_bucket = _official_predicted_high_bucket(
        forecast_snapshot,
        unit=market_unit,
    )
    observation = forecast_snapshot.official_observation
    observed_bucket = None
    if observation is not None and observation.status == "success":
        observed_bucket = observed_high_bucket_for_unit(
            observation,
            unit=market_unit,
        )
    if predicted_bucket is None:
        return observed_bucket
    if observed_bucket is None:
        return predicted_bucket
    return max(predicted_bucket, observed_bucket)


def _same_day_protected_no_anchor_buckets(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    protected_predicted_buckets: tuple[int, ...] = (),
    persisted_predicted_buckets: tuple[int, ...] = (),
) -> tuple[int, ...]:
    market_unit = _market_reference_unit(event)
    persisted_protected_predicted_buckets = _unique_predicted_buckets(*persisted_predicted_buckets)
    predicted_bucket = _official_predicted_high_bucket(
        forecast_snapshot,
        unit=market_unit,
    )
    protected_predicted_buckets = _unique_predicted_buckets(
        *protected_predicted_buckets,
        predicted_bucket,
    )
    observation = forecast_snapshot.official_observation
    if not protected_predicted_buckets:
        return _unique_predicted_buckets(
            observed_high_bucket_for_unit(
                observation,
                unit=market_unit,
            )
        )
    if observation is None or observation.status != "success":
        return protected_predicted_buckets
    if not observation.hourly_points:
        effective_anchor_bucket = _effective_same_day_no_anchor_bucket(
            event=event,
            forecast_snapshot=forecast_snapshot,
        )
        if not persisted_protected_predicted_buckets:
            return _unique_predicted_buckets(effective_anchor_bucket)
        return _unique_predicted_buckets(
            *protected_predicted_buckets,
            effective_anchor_bucket,
        )

    observed_protected_buckets: list[int] = []
    running_high_bucket: int | None = None
    protection_floor = max(protected_predicted_buckets)
    for point in sorted(observation.hourly_points, key=lambda item: item.ts_utc):
        point_bucket = _temperature_point_bucket(point, unit=market_unit)
        if running_high_bucket is not None and point_bucket <= running_high_bucket:
            continue
        running_high_bucket = point_bucket
        if point_bucket > protection_floor:
            observed_protected_buckets.append(point_bucket)
    return _unique_predicted_buckets(*protected_predicted_buckets, *observed_protected_buckets)


class _SameDayNoAnchorEvaluation(TemperatureBaseModel):
    persisted_predicted_buckets: tuple[int, ...] = ()
    protected_predicted_buckets: tuple[int, ...] = ()
    state: TemperatureSameDayNoAnchorState | None = None


def _evaluate_same_day_no_anchor(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    prior_state: TemperatureSameDayNoAnchorState | None,
    execution: TemperatureExecutionConfig,
    now: datetime,
) -> _SameDayNoAnchorEvaluation:
    if (
        not execution.buy_no
        or not _is_same_local_day(event=event, now=now)
        or not _same_day_buy_no_forecast_window_open(event=event, now=now)
    ):
        return _SameDayNoAnchorEvaluation(state=prior_state)

    market_unit = _market_reference_unit(event)
    compatible_state = (
        prior_state
        if prior_state is not None
        and prior_state.market_event_id == event.market_event_id
        and prior_state.target_date == event.target_date
        and prior_state.reference_unit.upper() == market_unit
        else None
    )
    persisted_predicted_buckets = (
        ()
        if compatible_state is None
        else compatible_state.protected_predicted_buckets
    )
    protected_predicted_buckets = persisted_predicted_buckets
    official_forecast = forecast_snapshot.official_forecast
    predicted_bucket = _official_predicted_high_bucket(
        forecast_snapshot,
        unit=market_unit,
    )
    if (
        official_forecast is None
        or official_forecast.status != "success"
        or predicted_bucket is None
    ):
        return _SameDayNoAnchorEvaluation(
            persisted_predicted_buckets=persisted_predicted_buckets,
            protected_predicted_buckets=protected_predicted_buckets,
            state=compatible_state,
        )

    protected_predicted_buckets = _unique_predicted_buckets(
        *protected_predicted_buckets,
        predicted_bucket,
    )
    if compatible_state is None:
        anchored_state = TemperatureSameDayNoAnchorState(
            market_event_id=event.market_event_id,
            city_key=event.city_key,
            timezone=event.timezone,
            target_date=event.target_date,
            reference_unit=market_unit,
            protected_predicted_buckets=protected_predicted_buckets,
            anchored_at=now,
            source_name=official_forecast.source_name,
            source_url=official_forecast.source_url,
            forecast_id=official_forecast.forecast_id,
            last_seen_predicted_bucket=predicted_bucket,
            last_seen_at=now,
        )
        return _SameDayNoAnchorEvaluation(
            persisted_predicted_buckets=persisted_predicted_buckets,
            protected_predicted_buckets=protected_predicted_buckets,
            state=anchored_state,
        )

    updated_state = compatible_state.model_copy(
        update={
            "protected_predicted_buckets": protected_predicted_buckets,
            "source_name": official_forecast.source_name,
            "source_url": official_forecast.source_url,
            "forecast_id": official_forecast.forecast_id,
            "last_seen_predicted_bucket": predicted_bucket,
            "last_seen_at": now,
        }
    )
    return _SameDayNoAnchorEvaluation(
        persisted_predicted_buckets=persisted_predicted_buckets,
        protected_predicted_buckets=protected_predicted_buckets,
        state=updated_state,
    )


class _NextDayNoAnchorEvaluation(TemperatureBaseModel):
    effective_predicted_bucket: int | None = None
    protected_predicted_buckets: tuple[int, ...] = ()
    state: TemperatureNextDayNoAnchorState | None = None
    anchor_shift_confirmed: bool = False


def _market_reference_unit(event: TemperatureMarketEvent) -> str:
    for bucket in event.buckets:
        reference_unit = (bucket.reference_unit or "C").strip().upper()
        if reference_unit:
            return reference_unit
    return "C"


def _next_day_shift_threshold(*, execution: TemperatureExecutionConfig, unit: str) -> int:
    return (
        execution.next_day_shift_threshold_f
        if unit.upper() == "F"
        else execution.next_day_shift_threshold_c
    )


def _has_next_day_shift_reanchor_window(
    *,
    event: TemperatureMarketEvent,
    execution: TemperatureExecutionConfig,
    now: datetime,
) -> bool:
    local_tz = ZoneInfo(event.timezone)
    local_now = now.astimezone(local_tz)
    local_target_start = datetime.combine(event.target_date, time.min, tzinfo=local_tz)
    return local_now <= (
        local_target_start
        - timedelta(hours=execution.next_day_shift_min_hours_before_target_day)
    )


def _evaluate_next_day_no_anchor(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    prior_state: TemperatureNextDayNoAnchorState | None,
    execution: TemperatureExecutionConfig,
    now: datetime,
) -> _NextDayNoAnchorEvaluation:
    if not execution.buy_no or not _is_next_local_day(event=event, now=now):
        return _NextDayNoAnchorEvaluation(state=prior_state)

    market_unit = _market_reference_unit(event)
    predicted_bucket = _official_predicted_high_bucket(
        forecast_snapshot,
        unit=market_unit,
    )
    official_forecast = forecast_snapshot.official_forecast
    if (
        official_forecast is None
        or official_forecast.status != "success"
        or predicted_bucket is None
    ):
        return _NextDayNoAnchorEvaluation(state=prior_state)

    compatible_state = (
        prior_state
        if prior_state is not None
        and prior_state.market_event_id == event.market_event_id
        and prior_state.target_date == event.target_date
        and prior_state.reference_unit.upper() == market_unit
        else None
    )
    if compatible_state is None:
        anchored_state = TemperatureNextDayNoAnchorState(
            market_event_id=event.market_event_id,
            city_key=event.city_key,
            timezone=event.timezone,
            target_date=event.target_date,
            reference_unit=market_unit,
            anchor_predicted_bucket=predicted_bucket,
            anchored_at=now,
            source_name=official_forecast.source_name,
            source_url=official_forecast.source_url,
            forecast_id=official_forecast.forecast_id,
            last_seen_predicted_bucket=predicted_bucket,
            last_seen_at=now,
        )
        return _NextDayNoAnchorEvaluation(
            effective_predicted_bucket=predicted_bucket,
            protected_predicted_buckets=_unique_predicted_buckets(predicted_bucket),
            state=anchored_state,
        )

    updated_state = compatible_state.model_copy(
        update={
            "source_name": official_forecast.source_name,
            "source_url": official_forecast.source_url,
            "forecast_id": official_forecast.forecast_id,
            "last_seen_predicted_bucket": predicted_bucket,
            "last_seen_at": now,
        }
    )
    shift_threshold = _next_day_shift_threshold(execution=execution, unit=market_unit)
    significant_shift = abs(predicted_bucket - updated_state.anchor_predicted_bucket) >= shift_threshold
    if not significant_shift:
        stabilized_state = updated_state.model_copy(
            update={
                "pending_predicted_bucket": None,
                "pending_started_at": None,
                "pending_confirmation_count": 0,
            }
        )
        return _NextDayNoAnchorEvaluation(
            effective_predicted_bucket=stabilized_state.anchor_predicted_bucket,
            protected_predicted_buckets=_unique_predicted_buckets(
                stabilized_state.anchor_predicted_bucket
            ),
            state=stabilized_state,
        )

    if updated_state.pending_predicted_bucket == predicted_bucket:
        pending_count = updated_state.pending_confirmation_count + 1
        pending_started_at = updated_state.pending_started_at or now
    else:
        pending_count = 1
        pending_started_at = now
    pending_state = updated_state.model_copy(
        update={
            "pending_predicted_bucket": predicted_bucket,
            "pending_started_at": pending_started_at,
            "pending_confirmation_count": pending_count,
        }
    )
    if pending_count < execution.next_day_shift_confirmations:
        return _NextDayNoAnchorEvaluation(
            effective_predicted_bucket=pending_state.anchor_predicted_bucket,
            protected_predicted_buckets=_unique_predicted_buckets(
                pending_state.anchor_predicted_bucket,
                predicted_bucket,
            ),
            state=pending_state,
        )
    if not _has_next_day_shift_reanchor_window(
        event=event,
        execution=execution,
        now=now,
    ):
        return _NextDayNoAnchorEvaluation(
            effective_predicted_bucket=pending_state.anchor_predicted_bucket,
            protected_predicted_buckets=_unique_predicted_buckets(
                pending_state.anchor_predicted_bucket,
                predicted_bucket,
            ),
            state=pending_state,
        )

    confirmed_state = pending_state.model_copy(
        update={
            "anchor_predicted_bucket": predicted_bucket,
            "anchored_at": now,
            "pending_predicted_bucket": None,
            "pending_started_at": None,
            "pending_confirmation_count": 0,
            "last_shift_confirmed_at": now,
        }
    )
    return _NextDayNoAnchorEvaluation(
        effective_predicted_bucket=predicted_bucket,
        protected_predicted_buckets=_unique_predicted_buckets(predicted_bucket),
        state=confirmed_state,
        anchor_shift_confirmed=(predicted_bucket != compatible_state.anchor_predicted_bucket),
    )


def _bucket_intersects_band(
    *,
    bucket: TemperatureBucketMarket,
    lower_bound: int,
    upper_bound: int,
    unit: str,
) -> bool:
    bucket_lower, bucket_upper = bucket.integer_bounds(unit=unit)
    if bucket_lower is None and bucket_upper is None:
        return True
    if bucket_lower is not None and bucket_upper is not None and bucket_lower > bucket_upper:
        return False
    if bucket_lower is None:
        return bucket_upper is not None and bucket_upper >= lower_bound
    if bucket_upper is None:
        return bucket_lower <= upper_bound
    # For next-day buy_no, skip a bucket as soon as it contains any discrete
    # temperature inside the protected band.
    return any(
        bucket_lower <= temperature <= bucket_upper
        for temperature in range(lower_bound, upper_bound + 1)
    )


def _build_breakout_no_candidates(
    *,
    event: TemperatureMarketEvent,
    no_fair_values_by_token: dict[str, BucketFairValue],
    forecast_snapshot: ForecastSnapshot,
    forecast_snapshot_id: str,
    created_at: datetime,
    execution: TemperatureExecutionConfig,
) -> tuple[list[CandidateEnvelope], list[ScoredTemperatureOpportunity]]:
    if not execution.buy_no:
        return [], []
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return [], []
    market_unit = _market_reference_unit(event)

    envelopes: list[CandidateEnvelope] = []
    scores: list[ScoredTemperatureOpportunity] = []
    for bucket_index, candidate_bucket in sorted(
        enumerate(event.buckets),
        key=lambda item: (
            item[1].integer_bounds(unit=market_unit)[1] is None,
            -(item[1].integer_bounds(unit=market_unit)[1] or -1_000_000),
            item[0],
        ),
    ):
        if not bucket_invalidated_by_observed_high(candidate_bucket, observation):
            continue
        no_bucket = candidate_bucket.as_no_bucket()
        if no_bucket is None:
            continue
        no_fair_value = no_fair_values_by_token.get(no_bucket.token_id)
        if no_fair_value is None:
            continue
        entry_price = (
            no_fair_value.explanation.entry_price_assumption
            or no_fair_value.entry_price_target
        )
        candidate = TradeCandidate(
            candidate_id=f"{event.market_event_id}:{no_bucket.token_id}:buy_no",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=no_bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=entry_price,
            edge=Decimal("1") - entry_price,
            ev_net=no_fair_value.ev_net_entry,
            forecast_snapshot_id=forecast_snapshot_id,
            state=CandidateState.PRICED,
            decision_reason=_SAME_DAY_BREAKOUT_LOWER_NO_REASON,
        )
        envelopes.append(
            CandidateEnvelope(
                candidate=candidate,
                event=event,
                bucket=no_bucket,
                fair_value=no_fair_value,
                bucket_index=bucket_index,
                bucket_width_c=1,
                expected_entry_price=entry_price,
            )
        )
        scores.append(
            ScoredTemperatureOpportunity(
                score_id=f"score:{event.market_event_id}:{no_bucket.token_id}:buy_no",
                market_event_id=event.market_event_id,
                city_key=event.city_key,
                target_date=event.target_date,
                token_id=no_bucket.token_id,
                estimate_id=f"{forecast_snapshot_id}:buy_no",
                pricing_id=no_fair_value.pricing_id,
                bucket_probability=Decimal("1"),
                entry_ev_net=no_fair_value.ev_net_entry,
                confidence_score=Decimal("1"),
                execution_score=Decimal("1"),
                final_score=no_fair_value.ev_net_entry,
                rank_within_event=0,
                suppression_reasons=[],
                created_at=created_at,
            )
        )
    return envelopes, _rank_scores(scores)


def _pullback_breakout_window_open(
    *,
    forecast_snapshot: ForecastSnapshot,
    timezone_name: str,
) -> bool:
    observation = forecast_snapshot.official_observation
    if (
        observation is None
        or observation.status != "success"
        or not observation.first_pullback_seen
        or observation.first_pullback_at is None
    ):
        return False
    start_local_time = _official_pullback_breakout_start_local_time(
        city_key=forecast_snapshot.city_key,
        source_name=observation.source_name,
    )
    return (
        observation.first_pullback_at.astimezone(ZoneInfo(timezone_name)).time()
        >= start_local_time
    )


def _build_pullback_high_no_candidates(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    forecast_snapshot_id: str,
    created_at: datetime,
    execution: TemperatureExecutionConfig,
) -> tuple[list[BucketFairValue], list[CandidateEnvelope], list[ScoredTemperatureOpportunity]]:
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return [], [], []
    if not _pullback_breakout_window_open(
        forecast_snapshot=forecast_snapshot,
        timezone_name=event.timezone,
    ):
        return [], [], []

    fair_values: list[BucketFairValue] = []
    envelopes: list[CandidateEnvelope] = []
    scores: list[ScoredTemperatureOpportunity] = []
    for bucket_index, bucket in enumerate(event.buckets):
        if not bucket_is_strictly_above_observed_high(bucket, observation):
            continue
        no_bucket = bucket.as_no_bucket()
        if no_bucket is None or not _buy_no_top_of_book_is_within_entry_bounds(
            no_bucket=no_bucket,
            execution=execution,
        ):
            continue
        breakout_entry_price = no_bucket.best_ask + no_bucket.tick_size
        profit_room = _BUY_NO_EXIT_PRICE - breakout_entry_price
        if profit_room < _BUY_NO_MIN_PROFIT:
            continue
        target_exit = _BUY_NO_EXIT_PRICE - (
            Decimal(execution.exit_buffer_ticks) * no_bucket.tick_size
        )
        fair_value = BucketFairValue(
            pricing_id=f"{forecast_snapshot_id}:{no_bucket.token_id}:buy_no_pullback",
            token_id=no_bucket.token_id,
            bucket_probability=Decimal("1"),
            fair_value=Decimal("1"),
            entry_price_target=breakout_entry_price,
            exit_price_target=max(Decimal("0"), target_exit),
            ev_net_entry=profit_room,
            ev_net_exit=Decimal("1"),
            explanation={
                "provider_ids": [],
                "fee_cost": Decimal("0"),
                "fill_penalty": Decimal("0"),
                "stale_penalty": Decimal("0"),
                "formula_version": "buy_no_pullback_v1",
                "entry_price_assumption": breakout_entry_price,
                "exit_price_assumption": _BUY_NO_EXIT_PRICE,
            },
        )
        fair_values.append(fair_value)
        candidate = TradeCandidate(
            candidate_id=f"{event.market_event_id}:{no_bucket.token_id}:buy_no_pullback",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=no_bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=breakout_entry_price,
            edge=Decimal("1") - breakout_entry_price,
            ev_net=profit_room,
            forecast_snapshot_id=forecast_snapshot_id,
            state=CandidateState.PRICED,
            decision_reason=_SAME_DAY_PULLBACK_UPPER_NO_REASON,
        )
        envelope = CandidateEnvelope(
            candidate=candidate,
            event=event,
            bucket=no_bucket,
            fair_value=fair_value,
            bucket_index=bucket_index,
            bucket_width_c=1,
            expected_entry_price=breakout_entry_price,
        )
        envelopes.append(envelope)
        scores.append(
            ScoredTemperatureOpportunity(
                score_id=f"score:{event.market_event_id}:{no_bucket.token_id}:buy_no_pullback",
                market_event_id=event.market_event_id,
                city_key=event.city_key,
                target_date=event.target_date,
                token_id=no_bucket.token_id,
                estimate_id=f"{forecast_snapshot_id}:buy_no_pullback",
                pricing_id=fair_value.pricing_id,
                bucket_probability=Decimal("1"),
                entry_ev_net=profit_room,
                confidence_score=Decimal("1"),
                execution_score=Decimal("1"),
                final_score=profit_room,
                rank_within_event=0,
                suppression_reasons=[],
                created_at=created_at,
            )
        )
    return fair_values, envelopes, _rank_scores(scores)


def _build_predicted_no_band_candidates(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    forecast_snapshot_id: str,
    created_at: datetime,
    protected_predicted_buckets: tuple[int, ...],
    decision_reason: str,
    pricing_suffix: str,
    candidate_suffix: str,
    score_suffix: str,
    formula_version: str,
    execution: TemperatureExecutionConfig,
) -> tuple[list[BucketFairValue], list[CandidateEnvelope], list[ScoredTemperatureOpportunity]]:
    if not execution.buy_no:
        return [], [], []
    if not protected_predicted_buckets:
        return [], [], []

    fair_values: list[BucketFairValue] = []
    envelopes: list[CandidateEnvelope] = []
    scores: list[ScoredTemperatureOpportunity] = []
    market_unit = _market_reference_unit(event)

    for bucket_index, bucket in enumerate(event.buckets):
        band_unit = bucket.reference_unit.upper()
        bucket_protected_buckets = _unique_predicted_buckets(
            *(
                _convert_predicted_bucket(
                    predicted_bucket,
                    source_unit=market_unit,
                    target_unit=band_unit,
                )
                for predicted_bucket in protected_predicted_buckets
            )
        )
        if any(
            _bucket_intersects_band(
                bucket=bucket,
                lower_bound=protected_lower,
                upper_bound=protected_upper,
                unit=band_unit,
            )
            for protected_bucket in bucket_protected_buckets
            for protected_lower, protected_upper in (_protected_band_bounds(
                event=event,
                predicted_bucket=protected_bucket,
                unit=band_unit,
            ),)
        ):
            continue
        no_bucket = bucket.as_no_bucket()
        if no_bucket is None or not _buy_no_top_of_book_is_within_entry_bounds(
            no_bucket=no_bucket,
            execution=execution,
        ):
            continue

        profit_room = _BUY_NO_EXIT_PRICE - no_bucket.best_ask
        if profit_room <= 0:
            continue

        target_exit = _BUY_NO_EXIT_PRICE - (
            Decimal(execution.exit_buffer_ticks) * no_bucket.tick_size
        )
        fair_value = BucketFairValue(
            pricing_id=f"{forecast_snapshot_id}:{no_bucket.token_id}:{pricing_suffix}",
            token_id=no_bucket.token_id,
            bucket_probability=Decimal("1"),
            fair_value=Decimal("1"),
            entry_price_target=no_bucket.best_ask,
            exit_price_target=max(Decimal("0"), target_exit),
            ev_net_entry=profit_room,
            ev_net_exit=Decimal("1"),
            explanation={
                "provider_ids": [],
                "fee_cost": Decimal("0"),
                "fill_penalty": Decimal("0"),
                "stale_penalty": Decimal("0"),
                "formula_version": formula_version,
                "entry_price_assumption": no_bucket.best_ask,
                "exit_price_assumption": _BUY_NO_EXIT_PRICE,
            },
        )
        fair_values.append(fair_value)

        candidate = TradeCandidate(
            candidate_id=f"{event.market_event_id}:{no_bucket.token_id}:{candidate_suffix}",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=no_bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=no_bucket.best_ask,
            edge=Decimal("1") - no_bucket.best_ask,
            ev_net=profit_room,
            forecast_snapshot_id=forecast_snapshot_id,
            state=CandidateState.PRICED,
            decision_reason=decision_reason,
        )
        envelope = CandidateEnvelope(
            candidate=candidate,
            event=event,
            bucket=no_bucket,
            fair_value=fair_value,
            bucket_index=bucket_index,
            bucket_width_c=1,
            expected_entry_price=no_bucket.best_ask,
        )
        envelopes.append(envelope)
        scores.append(
            ScoredTemperatureOpportunity(
                score_id=f"score:{event.market_event_id}:{no_bucket.token_id}:{score_suffix}",
                market_event_id=event.market_event_id,
                city_key=event.city_key,
                target_date=event.target_date,
                token_id=no_bucket.token_id,
                estimate_id=f"{forecast_snapshot_id}:{score_suffix}",
                pricing_id=fair_value.pricing_id,
                bucket_probability=Decimal("1"),
                entry_ev_net=profit_room,
                confidence_score=Decimal("1"),
                execution_score=Decimal("1"),
                final_score=profit_room,
                rank_within_event=0,
                suppression_reasons=[],
                created_at=created_at,
            )
        )
    return fair_values, envelopes, _rank_scores(scores)


def _build_same_day_no_band_candidates(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    forecast_snapshot_id: str,
    created_at: datetime,
    protected_predicted_buckets: tuple[int, ...],
    persisted_predicted_buckets: tuple[int, ...],
    execution: TemperatureExecutionConfig,
    now: datetime,
) -> tuple[list[BucketFairValue], list[CandidateEnvelope], list[ScoredTemperatureOpportunity]]:
    if not execution.buy_no:
        return [], [], []
    if not _is_same_local_day(event=event, now=now):
        return [], [], []
    if not _same_day_buy_no_forecast_window_open(event=event, now=now):
        return [], [], []
    return _build_predicted_no_band_candidates(
        event=event,
        forecast_snapshot=forecast_snapshot,
        forecast_snapshot_id=forecast_snapshot_id,
        created_at=created_at,
        protected_predicted_buckets=_same_day_protected_no_anchor_buckets(
            event=event,
            forecast_snapshot=forecast_snapshot,
            protected_predicted_buckets=protected_predicted_buckets,
            persisted_predicted_buckets=persisted_predicted_buckets,
        ),
        decision_reason=_SAME_DAY_NO_BAND_REASON,
        pricing_suffix="same_day_no_band",
        candidate_suffix="same-day-no",
        score_suffix="same-day-no",
        formula_version="buy_no_same_day_band_v1",
        execution=execution,
    )


def _build_next_day_no_band_candidates(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    forecast_snapshot_id: str,
    created_at: datetime,
    execution: TemperatureExecutionConfig,
    now: datetime,
    protected_predicted_buckets: tuple[int, ...],
) -> tuple[list[BucketFairValue], list[CandidateEnvelope], list[ScoredTemperatureOpportunity]]:
    if not execution.buy_no:
        return [], [], []
    if not _is_next_local_day(event=event, now=now):
        return [], [], []
    return _build_predicted_no_band_candidates(
        event=event,
        forecast_snapshot=forecast_snapshot,
        forecast_snapshot_id=forecast_snapshot_id,
        created_at=created_at,
        protected_predicted_buckets=protected_predicted_buckets,
        decision_reason=_NEXT_DAY_NO_BAND_REASON,
        pricing_suffix="next_day_no_band",
        candidate_suffix="next-day-no",
        score_suffix="next-day-no",
        formula_version="buy_no_next_day_band_v1",
        execution=execution,
    )


def _build_invalidated_no_fair_values(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    execution: TemperatureExecutionConfig,
    forecast_snapshot_id: str,
) -> list[BucketFairValue]:
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return []

    fair_values: list[BucketFairValue] = []
    for bucket in event.buckets:
        if not bucket_invalidated_by_observed_high(bucket, observation):
            continue
        no_bucket = bucket.as_no_bucket()
        if no_bucket is None or not _buy_no_top_of_book_is_within_entry_bounds(
            no_bucket=no_bucket,
            execution=execution,
        ):
            continue
        breakout_entry_price = no_bucket.best_ask + no_bucket.tick_size
        profit_room = _BUY_NO_EXIT_PRICE - breakout_entry_price
        if profit_room < _BUY_NO_MIN_PROFIT:
            continue
        target_exit = _BUY_NO_EXIT_PRICE - (
            Decimal(execution.exit_buffer_ticks) * no_bucket.tick_size
        )
        fair_values.append(
            BucketFairValue(
                pricing_id=f"{forecast_snapshot_id}:{no_bucket.token_id}:buy_no",
                token_id=no_bucket.token_id,
                bucket_probability=Decimal("1"),
                fair_value=Decimal("1"),
                entry_price_target=breakout_entry_price,
                exit_price_target=max(Decimal("0"), target_exit),
                ev_net_entry=profit_room,
                ev_net_exit=Decimal("1"),
                explanation={
                    "provider_ids": [],
                    "fee_cost": Decimal("0"),
                    "fill_penalty": Decimal("0"),
                    "stale_penalty": Decimal("0"),
                    "formula_version": "buy_no_breakout_v1",
                    "entry_price_assumption": breakout_entry_price,
                    "exit_price_assumption": _BUY_NO_EXIT_PRICE,
                },
            )
        )
    return fair_values


class TemperatureEntryCycleResult(TemperatureBaseModel):
    alpha_result: AlphaComputationResult | None = None
    fair_values: list[BucketFairValue] = Field(default_factory=list)
    scored_opportunities: list[ScoredTemperatureOpportunity] = Field(default_factory=list)
    candidate_envelopes: list[CandidateEnvelope] = Field(default_factory=list)
    risk_batch: RiskEvaluationBatch
    execution_intents: list[ExecutionIntent] = Field(default_factory=list)
    planned_candidates: list[TradeCandidate] = Field(default_factory=list)
    expired_candidates: list[TradeCandidate] = Field(default_factory=list)
    candidate_transitions: list[StateTransitionRecord] = Field(default_factory=list)
    same_day_no_anchor_state: TemperatureSameDayNoAnchorState | None = None
    next_day_no_anchor_state: TemperatureNextDayNoAnchorState | None = None
    next_day_no_anchor_shift_confirmed: bool = False


class TemperatureEntryCycleService:
    def __init__(
        self,
        *,
        fair_value_service: TemperatureFairValueService | None = None,
        candidate_selector: TemperatureCandidateSelector | None = None,
        risk_service: TemperatureRiskPolicyService | None = None,
        execution_planner: TemperatureExecutionPlanner | None = None,
        alpha_service: TemperatureAlphaService | None = None,
    ) -> None:
        self._fair_value_service = fair_value_service or TemperatureFairValueService()
        self._candidate_selector = candidate_selector or TemperatureCandidateSelector()
        self._risk_service = risk_service or TemperatureRiskPolicyService()
        self._execution_planner = execution_planner or TemperatureExecutionPlanner()
        self._alpha_service = alpha_service or TemperatureAlphaService()
        self._candidate_sm = CandidateStateMachine()

    def build_alpha_audit_record(
        self,
        *,
        result: AlphaComputationResult,
        run_id: str | None = None,
        created_at: datetime | None = None,
    ) -> AlphaAuditRecord:
        return self._alpha_service.build_audit_record(
            result=result,
            run_id=run_id,
            created_at=created_at,
        )

    def evaluate_event(
        self,
        *,
        event: TemperatureMarketEvent,
        distribution: TemperatureDistribution,
        forecast_snapshot: ForecastSnapshot,
        city_profile: TemperatureCityProfile | None = None,
        allow_buy_yes: bool = True,
        allow_buy_no: bool = True,
        allowed_token_ids: tuple[str, ...] | None = None,
        same_day_no_anchor_state: TemperatureSameDayNoAnchorState | None = None,
        next_day_no_anchor_state: TemperatureNextDayNoAnchorState | None = None,
        exposure: TemperatureExposureSnapshot,
        kill_switch: TemperatureKillSwitchState,
        alpha: TemperatureAlphaConfig | None = None,
        pricing: TemperaturePricingConfig,
        execution: TemperatureExecutionConfig,
        risk: TemperatureRiskConfig,
        forecast: TemperatureForecastConfig,
        now: datetime,
        fee_rate_bps: Decimal = Decimal("0"),
        remaining_t1_cycles: int | None = None,
        breakout_only: bool = False,
        breakout_signal_types: tuple[str, ...] | None = None,
    ) -> TemperatureEntryCycleResult:
        included_provider_ids = [
            provider.provider_id
            for provider in forecast_snapshot.providers
            if provider.status in {ProviderStatus.SUCCESS, ProviderStatus.STALE}
        ]
        degraded_freshness = any(
            provider.status is ProviderStatus.STALE for provider in forecast_snapshot.providers
        )
        pricing_context = BucketPricingContext(
            provider_ids=tuple(included_provider_ids),
            degraded_freshness=degraded_freshness,
            fee_rate_bps=fee_rate_bps,
        )
        alpha_result = self._alpha_service.build(
            event=event,
            forecast_snapshot=forecast_snapshot,
            baseline_distribution=distribution,
            city_profile=city_profile,
            alpha_config=alpha,
            generated_at=now,
        )
        active_distribution = (
            alpha_result.corrected_distribution
            if alpha_result.alpha_status is TemperatureAlphaStatus.ALPHA_ACTIVE
            else distribution
        )
        if allow_buy_yes:
            fair_values = self._fair_value_service.price_event(
                buckets=event.buckets,
                distribution=active_distribution,
                pricing=pricing,
                execution=execution,
                context=pricing_context,
            )
            scored_opportunities = self._alpha_service.score_event(
                event=event,
                fair_values=fair_values,
                result=alpha_result,
                forecast_snapshot=forecast_snapshot,
                created_at=now,
            )
        else:
            fair_values = []
            scored_opportunities = []
        same_day_no_anchor = _evaluate_same_day_no_anchor(
            event=event,
            forecast_snapshot=forecast_snapshot,
            prior_state=same_day_no_anchor_state,
            execution=execution,
            now=now,
        )
        next_day_no_anchor = _evaluate_next_day_no_anchor(
            event=event,
            forecast_snapshot=forecast_snapshot,
            prior_state=next_day_no_anchor_state,
            execution=execution,
            now=now,
        )
        enabled_breakout_signals = set(
            ("new_high", "first_pullback")
            if breakout_only and not breakout_signal_types
            else (breakout_signal_types or ())
        )
        include_lower_breakout = allow_buy_no and execution.breakout_enabled and (
            not breakout_only or "new_high" in enabled_breakout_signals
        )
        include_pullback_breakout = allow_buy_no and execution.pullback_enabled and breakout_only and (
            "first_pullback" in enabled_breakout_signals
        )
        invalidated_no_fair_values = (
            _build_invalidated_no_fair_values(
                event=event,
                forecast_snapshot=forecast_snapshot,
                execution=execution,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
            )
            if include_lower_breakout
            else []
        )
        if invalidated_no_fair_values:
            fair_values.extend(invalidated_no_fair_values)
        same_day_no_fair_values, same_day_no_envelopes, same_day_no_scores = (
            _build_same_day_no_band_candidates(
                event=event,
                forecast_snapshot=forecast_snapshot,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                created_at=now,
                protected_predicted_buckets=same_day_no_anchor.protected_predicted_buckets,
                persisted_predicted_buckets=same_day_no_anchor.persisted_predicted_buckets,
                execution=execution,
                now=now,
            )
            if allow_buy_no and not breakout_only
            else ([], [], [])
        )
        if same_day_no_fair_values:
            fair_values.extend(same_day_no_fair_values)
        next_day_no_fair_values, next_day_no_envelopes, next_day_no_scores = (
            _build_next_day_no_band_candidates(
                event=event,
                forecast_snapshot=forecast_snapshot,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                created_at=now,
                execution=execution,
                now=now,
                protected_predicted_buckets=next_day_no_anchor.protected_predicted_buckets,
            )
            if allow_buy_no and not breakout_only
            else ([], [], [])
        )
        if next_day_no_fair_values:
            fair_values.extend(next_day_no_fair_values)
        no_fair_values_by_token = {
            fair_value.token_id: fair_value for fair_value in invalidated_no_fair_values
        }
        breakout_no_envelopes, breakout_no_scores = (
            _build_breakout_no_candidates(
                event=event,
                no_fair_values_by_token=no_fair_values_by_token,
                forecast_snapshot=forecast_snapshot,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                created_at=now,
                execution=execution,
            )
            if include_lower_breakout
            else ([], [])
        )
        pullback_no_fair_values, pullback_no_envelopes, pullback_no_scores = (
            _build_pullback_high_no_candidates(
                event=event,
                forecast_snapshot=forecast_snapshot,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                created_at=now,
                execution=execution,
            )
            if include_pullback_breakout
            else ([], [], [])
        )
        if pullback_no_fair_values:
            fair_values.extend(pullback_no_fair_values)
        additional_candidates: list[CandidateEnvelope] = []
        if same_day_no_envelopes:
            scored_opportunities.extend(same_day_no_scores)
        if next_day_no_envelopes:
            scored_opportunities.extend(next_day_no_scores)
        if pullback_no_envelopes:
            scored_opportunities.extend(pullback_no_scores)
        if breakout_no_envelopes:
            breakout_token_ids = {
                envelope.candidate.token_id for envelope in breakout_no_envelopes
            }
            overlapping_same_day = [
                envelope
                for envelope in same_day_no_envelopes
                if envelope.candidate.token_id in breakout_token_ids
            ]
            non_overlapping_same_day = [
                envelope
                for envelope in same_day_no_envelopes
                if envelope.candidate.token_id not in breakout_token_ids
            ]
            additional_candidates.extend(overlapping_same_day)
            additional_candidates.extend(breakout_no_envelopes)
            additional_candidates.extend(non_overlapping_same_day)
            scored_opportunities.extend(breakout_no_scores)
        elif same_day_no_envelopes:
            additional_candidates.extend(same_day_no_envelopes)
        if pullback_no_envelopes:
            additional_candidates.extend(pullback_no_envelopes)
        if next_day_no_envelopes:
            additional_candidates.extend(next_day_no_envelopes)
        if (
            breakout_no_envelopes
            or same_day_no_envelopes
            or pullback_no_envelopes
            or next_day_no_envelopes
        ):
            scored_opportunities = _rank_scores(scored_opportunities)
        candidate_envelopes = self._candidate_selector.build_candidates(
            event=event,
            fair_values=fair_values,
            forecast_snapshot=forecast_snapshot,
        )
        candidate_envelopes.extend(additional_candidates)
        if allowed_token_ids is not None:
            allowed = set(allowed_token_ids)
            candidate_envelopes = [
                envelope
                for envelope in candidate_envelopes
                if envelope.candidate.token_id in allowed
            ]
        risk_batch = self._risk_service.evaluate_candidates(
            candidates=candidate_envelopes,
            exposure=exposure,
            risk=risk,
            execution=execution,
            forecast=forecast,
            forecast_snapshot=forecast_snapshot,
            kill_switch=kill_switch,
            now=now,
        )

        execution_intents: list[ExecutionIntent] = []
        planned_candidates: list[TradeCandidate] = []
        expired_candidates: list[TradeCandidate] = []
        transitions: list[StateTransitionRecord] = []

        for approved in risk_batch.approved:
            intent = self._execution_planner.build_entry_intent(
                approved=approved,
                execution=execution,
                now=now,
                remaining_t1_cycles=remaining_t1_cycles,
            )
            execution_intents.append(intent)
            candidate = approved.envelope.candidate
            if intent.action.value == "create":
                transitioned, record = self._candidate_sm.transition(
                    candidate,
                    CandidateState.EXECUTION_PLANNED,
                    "entry_quote_built",
                    reason=intent.reason,
                )
                planned_candidates.append(transitioned)
                transitions.append(record)
            else:
                transitioned, record = self._candidate_sm.transition(
                    candidate,
                    CandidateState.EXPIRED,
                    "entry_quote_unavailable",
                    reason=intent.reason,
                )
                expired_candidates.append(transitioned)
                transitions.append(record)

        return TemperatureEntryCycleResult(
            alpha_result=alpha_result,
            fair_values=fair_values,
            scored_opportunities=scored_opportunities,
            candidate_envelopes=candidate_envelopes,
            risk_batch=risk_batch,
            execution_intents=execution_intents,
            planned_candidates=planned_candidates,
            expired_candidates=expired_candidates,
            candidate_transitions=transitions,
            same_day_no_anchor_state=same_day_no_anchor.state,
            next_day_no_anchor_state=next_day_no_anchor.state,
            next_day_no_anchor_shift_confirmed=next_day_no_anchor.anchor_shift_confirmed,
        )
