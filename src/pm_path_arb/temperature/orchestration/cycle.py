from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import Field

from pm_path_arb.domain.value_objects.price_level import PriceLevel
from pm_path_arb.state_machines.temperature_sm import CandidateStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.market_semantics import (
    bucket_invalidated_by_observed_high,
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
from pm_path_arb.temperature.execution import TemperatureExecutionPlanner
from pm_path_arb.temperature.models import (
    TemperatureCityProfile,
    TemperatureHighAnchorCorrectionPaperRecord,
    TemperaturePreBreakoutPaperRecord,
    TemperatureSameDayNoAnchorState,
    TemperatureYesBandPaperRecord,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.decisions import ExecutionIntent, TradeCandidate
from pm_path_arb.temperature.models.forecasts import ForecastSnapshot, TemperatureDistribution
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.pricing import (
    BucketPricingContext,
    TemperatureFairValueService,
    bucket_probability,
    estimate_fee_cost,
)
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
    ProviderKind,
    ProviderStatus,
    TemperatureAlphaStatus,
    TemperatureBucketShape,
)

_BUY_NO_EXIT_PRICE = Decimal("0.99")
_BUY_NO_PROTECTED_BUCKETS_PER_SIDE = 1
_YES_BAND_PAPER_MAX_BASKET_COST = Decimal("0.96")
_YES_BAND_PAPER_SIMULATED_SIZE = Decimal("20")
_YES_BAND_PAPER_ORDERBOOK_DEPTH_LEVELS = 3
_PRE_BREAKOUT_PAPER_SIMULATED_SIZE = Decimal("1")
_PRE_BREAKOUT_ORDERBOOK_DEPTH_LEVELS = 3
_PRE_BREAKOUT_NOWCAST_IMMEDIATE_GAP_C = Decimal("0.25")
_PRE_BREAKOUT_NOWCAST_NEAR_GAP_C = Decimal("0.50")
_PRE_BREAKOUT_NOWCAST_MAX_GAP_C = Decimal("0.75")
_PRE_BREAKOUT_NOWCAST_SUPPORT_BONUS = Decimal("0.05")
_PRE_BREAKOUT_NOWCAST_CANDIDATE_MAX_PROBABILITY = Decimal("0.65")
_PRE_BREAKOUT_NOWCAST_MAX_PROBABILITY = Decimal("0.85")
_PRE_BREAKOUT_SINGLE_SOURCE_PROBABILITY_CAP = Decimal("0.45")
_PRE_BREAKOUT_MULTI_SOURCE_NO_PROVIDER_PROBABILITY_CAP = Decimal("0.50")
_PRE_BREAKOUT_PROVIDER_SUPPORT_PROBABILITY_CAP = Decimal("0.65")
_PRE_BREAKOUT_PROVIDER_MULTI_SOURCE_PROBABILITY_CAP = Decimal("0.70")
_PRE_BREAKOUT_FAIR_VALUE_MAX_EDGE = Decimal("0.15")
_PRE_BREAKOUT_LATE_FORECAST_HEADROOM_WINDOW = timedelta(minutes=45)
_PRE_BREAKOUT_LATE_FORECAST_HEADROOM_MIN_GAP_C = Decimal("0.25")
_PRE_BREAKOUT_LIVE_STRONG_WARMING_EVIDENCE = frozenset(
    {"latest_observation_change", "supplementary_latest_vs_official"}
)
_PRE_BREAKOUT_WARMING_GRADE_WEAK = "weak_warming"
_PRE_BREAKOUT_WARMING_GRADE_CANDIDATE = "candidate_warming"
_PRE_BREAKOUT_WARMING_GRADE_READY = "breakout_ready"
_PRE_BREAKOUT_MAX_SETTLEMENT_TICK_SEARCH = 20
_PRE_BREAKOUT_STALLED_PEAK_MINUTES = 30
_PRE_BREAKOUT_STALE_LATEST_MINUTES = 20
_SAME_DAY_NOWCAST_GUARD_LOCAL_TIME = time(hour=12, minute=30)
_SAME_DAY_FORECAST_BUST_GAP_C = Decimal("4") * Decimal("5") / Decimal("9")
_SAME_DAY_NEAR_OBSERVED_BUCKET_F = Decimal("2")
_SAME_DAY_NO_FORECAST_PEAK_LEAD_TIME = timedelta(hours=2)
_SAME_DAY_WARMING_NEAR_HIGH_C = Decimal("0.3")
_SAME_DAY_UPPER_TAIL_RISK_CLEAR_MINUTES = 90
_SAME_DAY_SUPPRESSIVE_CLOUD_BASE_FT = 6000
_SAME_DAY_PROVIDER_MAX_GUARD_MIN_PROVIDERS = 3
_SAME_DAY_WU_OBSERVED_UPPER_TAIL_GAP_BUCKETS = 2
_SAME_DAY_NO_BAND_REASON = "same_day_prediction_outside_range_no"
_SAME_DAY_BREAKOUT_LOWER_NO_REASON = "official_new_high_invalidated_lower_exact_bucket"
_SAME_DAY_PRE_BREAKOUT_NO_REASON = "official_pre_breakout_current_bucket"


@dataclass(frozen=True)
class _PreBreakoutWarmingAssessment:
    warming_grade: str
    strong_warming_evidence_names: tuple[str, ...] = ()
    dedup_warming_source_count: int = 0
    latest_source_temp: Decimal | None = None
    latest_source_unit: str | None = None
    wu_source_temp_f: Decimal | None = None
    settlement_bucket_now: int | None = None
    next_settlement_bucket: int | None = None
    settlement_tick_distance: int | None = None
    minutes_since_peak: int | None = None
    minutes_since_latest: int | None = None
    minutes_to_predicted_peak: int | None = None
    block_reason: str | None = None


@dataclass(frozen=True)
class _PreBreakoutProbabilityCalibration:
    probability: Decimal
    cap: Decimal
    cap_reason: str
    provider_support_count: int = 0
    provider_support_family_count: int = 0


def _increment_same_day_no_skip(
    skip_counts: dict[str, int] | None,
    reason: str,
) -> None:
    if skip_counts is None:
        return
    skip_counts[reason] = skip_counts.get(reason, 0) + 1


def _ordinary_buy_no_top_of_book_entry_block_reason(
    *,
    no_bucket: TemperatureBucketMarket,
    execution: TemperatureExecutionConfig,
) -> str | None:
    if no_bucket.best_ask is None:
        return "no_ask_missing"
    if no_bucket.best_ask <= 0:
        return "no_ask_non_positive"
    if no_bucket.best_ask < execution.buy_no_min_entry_price:
        return "no_ask_below_min"
    if no_bucket.best_ask > execution.buy_no_max_entry_price:
        return "no_ask_above_max"
    return None


def _breakout_buy_no_entry_price(no_bucket: TemperatureBucketMarket) -> Decimal | None:
    if no_bucket.best_ask is None or no_bucket.best_ask <= 0:
        return None
    if no_bucket.second_best_ask is not None:
        return min(no_bucket.second_best_ask, Decimal("0.99"))
    return min(no_bucket.best_ask + no_bucket.tick_size, Decimal("0.99"))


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
        return (
            predicted_bucket - extension,
            predicted_bucket + extension,
        )

    lower, upper = center_bucket.integer_bounds(unit=unit)
    if center_bucket.bucket_shape is TemperatureBucketShape.OPEN_LOW:
        effective_upper = upper if upper is not None else predicted_bucket
        effective_lower = effective_upper - typical_span + 1
        return (
            effective_lower,
            effective_upper + extension,
        )
    if center_bucket.bucket_shape is TemperatureBucketShape.OPEN_HIGH:
        effective_lower = lower if lower is not None else predicted_bucket
        effective_upper = effective_lower + typical_span - 1
        return (
            effective_lower - extension,
            effective_upper,
        )
    if lower is None or upper is None:
        return (
            predicted_bucket - extension,
            predicted_bucket + extension,
        )
    return (
        lower - extension,
        upper + extension,
    )


def _latest_observed_bucket_for_unit(
    forecast_snapshot: ForecastSnapshot,
    *,
    unit: str,
) -> int | None:
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return None
    requested_unit = unit.upper()
    source_unit = observation.reference_unit.upper()
    if (
        observation.latest_observed_temp_ref is not None
        and source_unit == requested_unit
    ):
        return round_temperature_bucket_for_unit(
            observation.latest_observed_temp_ref,
            unit=requested_unit,
        )
    if observation.latest_observed_temp_c is None:
        return None
    if requested_unit == "F":
        return round_temperature_bucket_for_unit(
            _to_fahrenheit(observation.latest_observed_temp_c),
            unit=requested_unit,
        )
    return round_temperature_bucket_for_unit(
        observation.latest_observed_temp_c,
        unit=requested_unit,
    )


def _same_day_observation_buy_no_data_block_reason(
    *,
    forecast_snapshot: ForecastSnapshot,
) -> str | None:
    observation = forecast_snapshot.official_observation
    if observation is None:
        return "official_observation_missing"
    if observation.status != "success":
        return "official_observation_not_success"
    if observation.latest_observed_temp_c is None:
        return "latest_observed_temp_missing"
    if observation.observed_high_c is None:
        return "observed_high_missing"
    return None


def _aggregated_ask_levels(
    levels: tuple[PriceLevel, ...],
    *,
    max_levels: int,
) -> list[PriceLevel]:
    quantities_by_price: dict[Decimal, Decimal] = {}
    for level in levels:
        if level.price <= 0 or level.quantity <= 0:
            continue
        quantities_by_price[level.price] = (
            quantities_by_price.get(level.price, Decimal("0")) + level.quantity
        )
    return [
        PriceLevel(price=price, quantity=quantity)
        for price, quantity in sorted(quantities_by_price.items())[:max_levels]
    ]


def _build_same_day_yes_band_paper_records(
    *,
    event: TemperatureMarketEvent,
    distribution: TemperatureDistribution,
    forecast_snapshot: ForecastSnapshot,
    protected_predicted_buckets: tuple[int, ...],
    now: datetime,
    fee_rate_bps: Decimal = Decimal("0"),
    available_balance_usd: Decimal | None = None,
) -> tuple[list[TemperatureYesBandPaperRecord], dict[str, int]]:
    counts: dict[str, int] = {}
    _increment_same_day_no_skip(counts, "yes_band_paper_input")
    if not _is_same_local_day(event=event, now=now):
        _increment_same_day_no_skip(counts, "yes_band_paper_skip_not_same_local_day")
        return [], counts
    window_block_reason = _same_day_buy_no_forecast_window_block_reason(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
    )
    if window_block_reason is not None:
        _increment_same_day_no_skip(counts, f"yes_band_paper_skip_{window_block_reason}")
        return [], counts
    if not protected_predicted_buckets:
        _increment_same_day_no_skip(counts, "yes_band_paper_skip_protected_anchor_bucket_missing")
        return [], counts
    observation_data_block_reason = _same_day_observation_buy_no_data_block_reason(
        forecast_snapshot=forecast_snapshot,
    )
    if observation_data_block_reason is not None:
        _increment_same_day_no_skip(counts, f"yes_band_paper_skip_{observation_data_block_reason}")
        return [], counts

    observation = forecast_snapshot.official_observation
    official_forecast = forecast_snapshot.official_forecast
    market_unit = _market_reference_unit(event)
    records: list[TemperatureYesBandPaperRecord] = []
    seen_bucket_sets: set[tuple[str, ...]] = set()
    for protected_bucket in protected_predicted_buckets:
        lower_bound, upper_bound = _protected_band_bounds(
            event=event,
            predicted_bucket=protected_bucket,
            unit=market_unit,
        )
        protected_band_buckets = [
            bucket
            for bucket in event.buckets
            if _bucket_intersects_band(
                bucket=bucket,
                lower_bound=lower_bound,
                upper_bound=upper_bound,
                unit=market_unit,
            )
        ]
        invalidated_band_buckets = [
            bucket
            for bucket in protected_band_buckets
            if bucket_invalidated_by_observed_high(bucket, observation)
        ]
        band_buckets = [
            bucket
            for bucket in protected_band_buckets
            if not bucket_invalidated_by_observed_high(bucket, observation)
        ]
        if not band_buckets:
            _increment_same_day_no_skip(counts, "yes_band_paper_skip_no_live_band_bucket")
            continue
        bucket_token_ids = [bucket.primary_yes_token_id for bucket in band_buckets]
        bucket_set_key = tuple(bucket_token_ids)
        if bucket_set_key in seen_bucket_sets:
            continue
        seen_bucket_sets.add(bucket_set_key)

        yes_ask_fills = [
            _ask_ladder_vwap_for_size(
                bucket.ask_levels,
                size=_YES_BAND_PAPER_SIMULATED_SIZE,
                max_levels=_YES_BAND_PAPER_ORDERBOOK_DEPTH_LEVELS,
            )
            for bucket in band_buckets
        ]
        yes_asks = [
            vwap if vwap is not None else bucket.best_ask
            for (vwap, _executable_size), bucket in zip(yes_ask_fills, band_buckets, strict=True)
        ]
        yes_ask_sizes = [
            executable_size
            for _vwap, executable_size in yes_ask_fills
        ]
        missing_ask = any(executable_size is None for executable_size in yes_ask_sizes)
        depth_insufficient = any(
            vwap is None and executable_size is not None
            for vwap, executable_size in yes_ask_fills
        )
        common_available_shares = (
            None
            if missing_ask
            else min((size for size in yes_ask_sizes if size is not None), default=Decimal("0"))
        )
        basket_executable_shares = (
            None
            if common_available_shares is None
            else min(common_available_shares, _YES_BAND_PAPER_SIMULATED_SIZE)
        )
        basket_cost = (
            None
            if missing_ask or depth_insufficient
            else sum((ask for ask in yes_asks if ask is not None), Decimal("0"))
        )
        fee_cost = (
            Decimal("0")
            if basket_cost is None
            else sum(
                (estimate_fee_cost(ask, fee_rate_bps=fee_rate_bps) for ask in yes_asks if ask is not None),
                Decimal("0"),
            )
        )
        basket_required_balance_usd = (
            None
            if basket_cost is None or basket_executable_shares is None
            else basket_cost * basket_executable_shares
        )
        balance_sufficient = (
            True
            if available_balance_usd is None
            else (
                basket_required_balance_usd is not None
                and available_balance_usd >= basket_required_balance_usd
            )
        )
        in_band_probability = sum(
            (bucket_probability(distribution, bucket) for bucket in band_buckets),
            Decimal("0"),
        )
        ev_net_entry = None if basket_cost is None else in_band_probability - basket_cost - fee_cost
        ev_positive = ev_net_entry is not None and ev_net_entry > 0
        qualified = (
            basket_cost is not None
            and basket_executable_shares is not None
            and basket_executable_shares >= _YES_BAND_PAPER_SIMULATED_SIZE
            and basket_cost <= _YES_BAND_PAPER_MAX_BASKET_COST
            and ev_positive
            and balance_sufficient
        )
        if missing_ask:
            reason = "yes_ask_depth_missing"
        elif depth_insufficient or basket_executable_shares < _YES_BAND_PAPER_SIMULATED_SIZE:
            reason = "yes_ask_depth_insufficient"
        elif not balance_sufficient:
            reason = "insufficient_available_balance"
        elif basket_cost is not None and basket_cost > _YES_BAND_PAPER_MAX_BASKET_COST:
            reason = "basket_cost_above_max"
        elif not ev_positive:
            reason = "basket_ev_non_positive"
        else:
            reason = "basket_positive_ev"

        record = TemperatureYesBandPaperRecord(
            record_id=(
                f"yes-band-paper:{event.market_event_id}:"
                f"{protected_bucket}:{now.isoformat()}"
            ),
            market_event_id=event.market_event_id,
            city_key=event.city_key,
            target_date=event.target_date,
            forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
            created_at=now,
            reference_unit=market_unit,
            protected_anchor_bucket=protected_bucket,
            band_lower=lower_bound,
            band_upper=upper_bound,
            bucket_token_ids=bucket_token_ids,
            bucket_labels=[bucket.bucket_label for bucket in band_buckets],
            invalidated_bucket_labels=[
                bucket.bucket_label for bucket in invalidated_band_buckets
            ],
            yes_asks=yes_asks,
            yes_ask_sizes=yes_ask_sizes,
            basket_executable_shares=basket_executable_shares,
            basket_required_balance_usd=basket_required_balance_usd,
            available_balance_usd=available_balance_usd,
            basket_cost=basket_cost,
            fee_cost=fee_cost,
            in_band_probability=in_band_probability,
            ev_net_entry=ev_net_entry,
            qualified=qualified,
            reason=reason,
            observed_high_c=None if observation is None else observation.observed_high_c,
            latest_observed_temp_c=(
                None if observation is None else observation.latest_observed_temp_c
            ),
            predicted_high_c=(
                None if official_forecast is None else official_forecast.predicted_high_c
            ),
        )
        records.append(record)
        _increment_same_day_no_skip(counts, "yes_band_paper_record")
        _increment_same_day_no_skip(counts, f"yes_band_paper_{reason}")
        if qualified:
            _increment_same_day_no_skip(counts, "yes_band_paper_qualified")
    return records, counts


def _metadata_decimal(value: object) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _observation_trend_signal(
    forecast_snapshot: ForecastSnapshot,
) -> dict[str, object] | None:
    observation = forecast_snapshot.official_observation
    if observation is None:
        return None
    signal = observation.metadata.get("temperature_trend_signal")
    return signal if isinstance(signal, dict) else None


def _trend_evidence_names(signal: dict[str, object] | None) -> list[str]:
    if signal is None:
        return []
    evidence = signal.get("evidence")
    if not isinstance(evidence, list):
        return []
    names: list[str] = []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name:
            names.append(name)
    return names


def _trend_evidence_items(signal: dict[str, object] | None) -> list[dict[str, object]]:
    if signal is None:
        return []
    evidence = signal.get("evidence")
    if not isinstance(evidence, list):
        return []
    return [item for item in evidence if isinstance(item, dict)]


def _strong_warming_evidence_names(signal: dict[str, object] | None) -> tuple[str, ...]:
    names: list[str] = []
    for item in _trend_evidence_items(signal):
        if item.get("direction") != "warming":
            continue
        name = str(item.get("name") or "").strip()
        if name in _PRE_BREAKOUT_LIVE_STRONG_WARMING_EVIDENCE and name not in names:
            names.append(name)
    return tuple(names)


def _dedup_warming_source_count(signal: dict[str, object] | None) -> int:
    sources: set[str] = set()
    for item in _trend_evidence_items(signal):
        if item.get("direction") != "warming":
            continue
        name = str(item.get("name") or "").strip()
        if name not in _PRE_BREAKOUT_LIVE_STRONG_WARMING_EVIDENCE:
            continue
        source = str(item.get("source_name") or "unknown").strip() or "unknown"
        sources.add(source)
    return len(sources)


def _latest_observation_weather_context(forecast_snapshot: ForecastSnapshot) -> dict[str, object]:
    observation = forecast_snapshot.official_observation
    if observation is None:
        return {}
    context: dict[str, object] = {}
    if observation.hourly_points:
        latest_point = observation.hourly_points[-1]
        context["latest_raw_report"] = latest_point.raw_report
        context["latest_cloud_cover_text"] = latest_point.cloud_cover_text
        context["latest_cloud_base_ft"] = latest_point.cloud_base_ft
        metar = latest_point.metadata.get("metar")
        if isinstance(metar, dict):
            context["latest_wind_speed_kt"] = _metadata_decimal(metar.get("wind_speed_kt"))
            context["latest_pressure_hpa"] = _metadata_decimal(metar.get("pressure_hpa"))
    supplementary = observation.metadata.get("supplementary_observations")
    if isinstance(supplementary, list):
        for item in reversed(supplementary):
            if not isinstance(item, dict):
                continue
            if item.get("status") not in {None, "success"}:
                continue
            context["latest_raw_report"] = item.get("latest_raw_report")
            context["latest_cloud_cover_text"] = item.get("latest_cloud_cover_text")
            context["latest_cloud_base_ft"] = _metadata_decimal(item.get("latest_cloud_base_ft"))
            metar = item.get("latest_metar")
            if isinstance(metar, dict):
                context["latest_wind_speed_kt"] = _metadata_decimal(metar.get("wind_speed_kt"))
                context["latest_pressure_hpa"] = _metadata_decimal(metar.get("pressure_hpa"))
            break
    return context


def _pre_breakout_fair_value_amount(
    breakout_probability: Decimal,
    *,
    entry_price: Decimal | None,
) -> Decimal:
    fair_value_amount = breakout_probability * _BUY_NO_EXIT_PRICE
    if entry_price is not None and entry_price > 0:
        fair_value_amount = min(
            fair_value_amount,
            entry_price + _PRE_BREAKOUT_FAIR_VALUE_MAX_EDGE,
        )
    return min(fair_value_amount, _BUY_NO_EXIT_PRICE)


def _pre_breakout_taker_evaluation(
    *,
    no_bucket: TemperatureBucketMarket,
    breakout_probability: Decimal,
    execution: TemperatureExecutionConfig,
    fee_rate_bps: Decimal,
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None, bool, str]:
    if no_bucket.best_ask is None:
        return None, None, None, None, False, "no_ask_missing"
    if no_bucket.best_ask <= 0:
        return no_bucket.best_ask, None, None, None, False, "no_ask_non_positive"
    entry_price, executable_size = _ask_ladder_vwap_for_size(
        no_bucket.ask_levels,
        size=_PRE_BREAKOUT_PAPER_SIMULATED_SIZE,
        max_levels=_PRE_BREAKOUT_ORDERBOOK_DEPTH_LEVELS,
    )
    if executable_size is None:
        return no_bucket.best_ask, None, None, None, False, "no_ask_depth_missing"
    if entry_price is None:
        return (
            no_bucket.best_ask,
            None,
            None,
            executable_size,
            False,
            "no_ask_depth_insufficient",
        )
    fee_cost = estimate_fee_cost(entry_price, fee_rate_bps=fee_rate_bps)
    fair_value_amount = _pre_breakout_fair_value_amount(
        breakout_probability,
        entry_price=entry_price,
    )
    ev_net_entry = fair_value_amount - entry_price - fee_cost
    if entry_price > execution.pre_breakout_taker_buy_no_max_entry_price:
        return entry_price, fee_cost, ev_net_entry, None, False, "no_ask_above_max"
    if ev_net_entry <= 0:
        return entry_price, fee_cost, ev_net_entry, executable_size, False, "breakout_ev_non_positive"
    return entry_price, fee_cost, ev_net_entry, executable_size, True, "qualified"


def _top_of_book_size(levels: tuple[PriceLevel, ...], price: Decimal | None) -> Decimal | None:
    if price is None:
        return None
    total = Decimal("0")
    for level in levels:
        if level.price == price:
            total += level.quantity
    if total <= 0:
        return None
    return total


def _ask_ladder_vwap_for_size(
    levels: tuple[PriceLevel, ...],
    *,
    size: Decimal,
    max_levels: int,
) -> tuple[Decimal | None, Decimal | None]:
    if size <= 0:
        return None, None
    ask_levels = _aggregated_ask_levels(levels, max_levels=max_levels)
    if not ask_levels:
        return None, None
    executable_size = sum((level.quantity for level in ask_levels), Decimal("0"))
    if executable_size < size:
        return None, executable_size
    remaining = size
    notional = Decimal("0")
    for level in ask_levels:
        if remaining <= 0:
            break
        fill_size = min(remaining, level.quantity)
        notional += level.price * fill_size
        remaining -= fill_size
    return notional / size, executable_size


def _pre_breakout_maker_entry_price(
    *,
    no_bucket: TemperatureBucketMarket,
    execution: TemperatureExecutionConfig,
) -> Decimal | None:
    max_price = execution.pre_breakout_maker_buy_no_max_entry_price
    tick_size = no_bucket.tick_size
    entry_price = max_price
    if no_bucket.best_bid is not None and no_bucket.best_bid > 0:
        entry_price = min(
            no_bucket.best_bid + (Decimal(execution.maker_tick_improvement) * tick_size),
            max_price,
        )
    if no_bucket.best_ask is not None:
        entry_price = min(entry_price, no_bucket.best_ask - tick_size)
    if entry_price <= 0:
        return None
    return min(entry_price, Decimal("0.99"))


def _pre_breakout_maker_evaluation(
    *,
    no_bucket: TemperatureBucketMarket,
    breakout_probability: Decimal,
    execution: TemperatureExecutionConfig,
) -> tuple[Decimal | None, Decimal | None, Decimal | None, bool, str]:
    entry_price = _pre_breakout_maker_entry_price(
        no_bucket=no_bucket,
        execution=execution,
    )
    if entry_price is None:
        return None, None, None, False, "maker_quote_unavailable"
    fee_cost = Decimal("0")
    fair_value_amount = _pre_breakout_fair_value_amount(
        breakout_probability,
        entry_price=entry_price,
    )
    ev_net_entry = fair_value_amount - entry_price - fee_cost
    if ev_net_entry <= 0:
        return entry_price, fee_cost, ev_net_entry, False, "breakout_ev_non_positive"
    return entry_price, fee_cost, ev_net_entry, True, "qualified"


def _pre_breakout_current_finite_bucket(
    *,
    event: TemperatureMarketEvent,
    observed_high_bucket: int,
    unit: str,
) -> TemperatureBucketMarket | None:
    finite_buckets: list[TemperatureBucketMarket] = []
    for bucket in event.buckets:
        lower, upper = bucket.integer_bounds(unit=unit)
        if lower is None or upper is None:
            continue
        if bucket.contains_integer_value(observed_high_bucket, unit=unit):
            finite_buckets.append(bucket)
    if not finite_buckets:
        return None

    def sort_key(bucket: TemperatureBucketMarket) -> tuple[int, int, str]:
        lower, upper = bucket.integer_bounds(unit=unit)
        span = 1_000_000 if lower is None or upper is None else upper - lower + 1
        shape_priority = 0 if bucket.bucket_shape is TemperatureBucketShape.EXACT else 1
        return (span, shape_priority, bucket.bucket_label)

    return min(finite_buckets, key=sort_key)


def _observation_temperature_value_for_unit(
    *,
    observation,
    unit: str,
) -> Decimal | None:
    target_unit = unit.upper()
    if observation.latest_observed_temp_c is None:
        return None
    if (
        target_unit == "F"
        and observation.latest_observed_temp_ref is not None
        and str(observation.reference_unit or "C").upper() == "F"
    ):
        return observation.latest_observed_temp_ref
    if target_unit == "F":
        return _to_fahrenheit(observation.latest_observed_temp_c)
    return observation.latest_observed_temp_c


def _convert_temperature_value(
    value: Decimal,
    *,
    source_unit: str,
    target_unit: str,
) -> Decimal:
    source = source_unit.upper()
    target = target_unit.upper()
    if source == target:
        return value
    if source == "F" and target == "C":
        return _to_celsius(value)
    if source == "C" and target == "F":
        return _to_fahrenheit(value)
    raise ValueError(f"unsupported temperature unit conversion: {source_unit} -> {target_unit}")


def _latest_source_temperature(
    observation,
) -> tuple[Decimal | None, str | None]:
    source_unit = str(getattr(observation, "reference_unit", "C") or "C").upper()
    latest_ref = getattr(observation, "latest_observed_temp_ref", None)
    if latest_ref is not None:
        return Decimal(str(latest_ref)), source_unit
    latest_c = getattr(observation, "latest_observed_temp_c", None)
    if latest_c is not None:
        return Decimal(str(latest_c)), "C"
    return None, None


def _settlement_bucket_from_source_temperature(
    value: Decimal,
    *,
    source_unit: str,
    market_unit: str,
) -> int:
    market_value = _convert_temperature_value(
        value,
        source_unit=source_unit,
        target_unit=market_unit,
    )
    return round_temperature_bucket_for_unit(market_value, unit=market_unit)


def _settlement_tick_distance(
    *,
    latest_source_temp: Decimal | None,
    latest_source_unit: str | None,
    market_unit: str,
    next_settlement_bucket: int,
) -> int | None:
    if latest_source_temp is None or latest_source_unit is None:
        return None
    for ticks in range(_PRE_BREAKOUT_MAX_SETTLEMENT_TICK_SEARCH + 1):
        bucket = _settlement_bucket_from_source_temperature(
            latest_source_temp + Decimal(ticks),
            source_unit=latest_source_unit,
            market_unit=market_unit,
        )
        if bucket >= next_settlement_bucket:
            return ticks
    return None


def _pre_breakout_recent_warming_streak(
    forecast_snapshot: ForecastSnapshot,
) -> bool:
    observation = forecast_snapshot.official_observation
    if observation is None or len(observation.hourly_points) < 3:
        return False
    recent_points = observation.hourly_points[-3:]
    return (
        recent_points[0].temp_c < recent_points[1].temp_c
        and recent_points[1].temp_c < recent_points[2].temp_c
    )


def _pre_breakout_trigger_value_for_unit(
    breakout_threshold_bucket: int,
    *,
    unit: str,
) -> Decimal:
    return Decimal(breakout_threshold_bucket) - Decimal("0.3")


def _official_predicted_high_value_for_unit(
    forecast_snapshot: ForecastSnapshot,
    *,
    unit: str,
) -> Decimal | None:
    official_forecast = forecast_snapshot.official_forecast
    if (
        official_forecast is None
        or official_forecast.status != "success"
        or official_forecast.predicted_high_c is None
    ):
        return None
    requested_unit = unit.upper()
    source_unit = str(official_forecast.reference_unit or "C").upper()
    if requested_unit == source_unit and official_forecast.predicted_high_ref is not None:
        return official_forecast.predicted_high_ref
    if requested_unit == "F":
        return _to_fahrenheit(official_forecast.predicted_high_c)
    return official_forecast.predicted_high_c


def _temperature_gap_c(gap: Decimal, *, unit: str) -> Decimal:
    if unit.upper() == "F":
        return gap * Decimal("5") / Decimal("9")
    return gap


def _pre_breakout_settlement_trigger_gap_c(
    *,
    latest_source_temp: Decimal | None,
    latest_source_unit: str | None,
    market_unit: str,
    next_settlement_bucket: int,
) -> Decimal | None:
    if latest_source_temp is None or latest_source_unit is None:
        return None
    market_value = _convert_temperature_value(
        latest_source_temp,
        source_unit=latest_source_unit,
        target_unit=market_unit,
    )
    trigger_value = _pre_breakout_trigger_value_for_unit(
        next_settlement_bucket,
        unit=market_unit,
    )
    return _temperature_gap_c(trigger_value - market_value, unit=market_unit)


def _pre_breakout_nowcast_breakout_probabilities(
    *,
    forecast_snapshot: ForecastSnapshot,
    breakout_threshold_bucket: int,
    unit: str,
) -> tuple[Decimal, Decimal]:
    # This probability is a local nowcast; live entry applies separate forecast-headroom vetoes.
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return Decimal("0"), Decimal("0")
    if not _same_day_latest_near_observed_high(forecast_snapshot):
        return Decimal("0"), Decimal("0")

    latest_value = _observation_temperature_value_for_unit(
        observation=observation,
        unit=unit,
    )
    if latest_value is None:
        return Decimal("0"), Decimal("0")

    trigger_value = _pre_breakout_trigger_value_for_unit(
        breakout_threshold_bucket,
        unit=unit,
    )
    gap_c = _temperature_gap_c(trigger_value - latest_value, unit=unit)

    if gap_c <= 0:
        probability = _PRE_BREAKOUT_NOWCAST_MAX_PROBABILITY
    elif gap_c <= _PRE_BREAKOUT_NOWCAST_IMMEDIATE_GAP_C:
        probability = Decimal("0.95")
    elif gap_c <= _PRE_BREAKOUT_NOWCAST_NEAR_GAP_C:
        probability = Decimal("0.90")
    elif gap_c <= _PRE_BREAKOUT_NOWCAST_MAX_GAP_C:
        probability = Decimal("0.75")
    else:
        return Decimal("0"), Decimal("0")

    weather_context = _latest_observation_weather_context(forecast_snapshot)
    if _same_day_weather_supports_heating(weather_context):
        probability += _PRE_BREAKOUT_NOWCAST_SUPPORT_BONUS
    return min(probability, _PRE_BREAKOUT_NOWCAST_MAX_PROBABILITY), probability


def _pre_breakout_nowcast_breakout_probability(
    *,
    forecast_snapshot: ForecastSnapshot,
    breakout_threshold_bucket: int,
    unit: str,
) -> Decimal:
    probability, _ = _pre_breakout_nowcast_breakout_probabilities(
        forecast_snapshot=forecast_snapshot,
        breakout_threshold_bucket=breakout_threshold_bucket,
        unit=unit,
    )
    return probability


def _pre_breakout_provider_breakout_support_counts(
    forecast_snapshot: ForecastSnapshot,
    *,
    breakout_threshold_bucket: int,
    unit: str,
) -> tuple[int, int]:
    supporting_families: set[str] = set()
    support_count = 0
    for provider in forecast_snapshot.providers:
        if provider.provider_id == "official_only":
            continue
        if provider.metadata.get("counts_toward_quorum") is False:
            continue
        if provider.provider_kind is not ProviderKind.PRIMARY:
            continue
        if provider.status not in {ProviderStatus.SUCCESS, ProviderStatus.STALE}:
            continue
        high_c = _provider_high_c(provider)
        if high_c is None:
            continue
        if _bucket_from_c(high_c, unit=unit) < breakout_threshold_bucket:
            continue
        support_count += 1
        supporting_families.add(_provider_family(provider))
    return support_count, len(supporting_families)


def _pre_breakout_calibrated_breakout_probability(
    *,
    raw_breakout_probability: Decimal,
    warming_assessment: _PreBreakoutWarmingAssessment,
    forecast_snapshot: ForecastSnapshot,
    breakout_threshold_bucket: int,
    unit: str,
    weather_context: dict[str, object],
) -> _PreBreakoutProbabilityCalibration:
    provider_support_count, provider_support_family_count = (
        _pre_breakout_provider_breakout_support_counts(
            forecast_snapshot,
            breakout_threshold_bucket=breakout_threshold_bucket,
            unit=unit,
        )
    )
    strong_names = set(warming_assessment.strong_warming_evidence_names)
    multi_source_support = (
        warming_assessment.dedup_warming_source_count >= 2
        or "supplementary_latest_vs_official" in strong_names
        or _same_day_weather_supports_heating(weather_context)
    )
    if provider_support_count > 0 and multi_source_support:
        cap = _PRE_BREAKOUT_PROVIDER_MULTI_SOURCE_PROBABILITY_CAP
        cap_reason = "provider_multi_source_cap"
    elif provider_support_count > 0:
        cap = _PRE_BREAKOUT_PROVIDER_SUPPORT_PROBABILITY_CAP
        cap_reason = "provider_support_cap"
    elif multi_source_support:
        cap = _PRE_BREAKOUT_MULTI_SOURCE_NO_PROVIDER_PROBABILITY_CAP
        cap_reason = "multi_source_no_provider_cap"
    else:
        cap = _PRE_BREAKOUT_SINGLE_SOURCE_PROBABILITY_CAP
        cap_reason = "single_source_cap"
    return _PreBreakoutProbabilityCalibration(
        probability=min(raw_breakout_probability, cap),
        cap=cap,
        cap_reason=cap_reason,
        provider_support_count=provider_support_count,
        provider_support_family_count=provider_support_family_count,
    )


def _pre_breakout_predicted_peak_local_at(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
) -> datetime | None:
    predicted_peak_local_time = _official_predicted_peak_local_time(
        event=event,
        forecast_snapshot=forecast_snapshot,
    )
    if predicted_peak_local_time is None:
        return None
    return datetime.combine(
        event.target_date,
        predicted_peak_local_time,
        tzinfo=ZoneInfo(event.timezone),
    )


def _pre_breakout_minutes_to_predicted_peak(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
) -> int | None:
    predicted_peak_local_at = _pre_breakout_predicted_peak_local_at(
        event=event,
        forecast_snapshot=forecast_snapshot,
    )
    if predicted_peak_local_at is None:
        return None
    return int((predicted_peak_local_at - now.astimezone(ZoneInfo(event.timezone))).total_seconds() // 60)


def _pre_breakout_warming_assessment(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    market_unit: str,
    next_settlement_bucket: int,
) -> _PreBreakoutWarmingAssessment:
    observation = forecast_snapshot.official_observation
    trend_signal = _observation_trend_signal(forecast_snapshot)
    trend_direction = "" if trend_signal is None else str(trend_signal.get("direction") or "")
    cooling_evidence_count = 0 if trend_signal is None else int(trend_signal.get("cooling_evidence_count") or 0)
    strong_names = _strong_warming_evidence_names(trend_signal)
    warming_source_count = _dedup_warming_source_count(trend_signal)
    latest_source_temp, latest_source_unit = (
        (None, None) if observation is None else _latest_source_temperature(observation)
    )
    wu_source_temp_f = None
    if latest_source_temp is not None and latest_source_unit is not None:
        wu_source_temp_f = _convert_temperature_value(
            latest_source_temp,
            source_unit=latest_source_unit,
            target_unit="F",
        )

    settlement_bucket_now = None
    if latest_source_temp is not None and latest_source_unit is not None:
        settlement_bucket_now = _settlement_bucket_from_source_temperature(
            latest_source_temp,
            source_unit=latest_source_unit,
            market_unit=market_unit,
        )
    tick_distance = _settlement_tick_distance(
        latest_source_temp=latest_source_temp,
        latest_source_unit=latest_source_unit,
        market_unit=market_unit,
        next_settlement_bucket=next_settlement_bucket,
    )
    trigger_gap_c = _pre_breakout_settlement_trigger_gap_c(
        latest_source_temp=latest_source_temp,
        latest_source_unit=latest_source_unit,
        market_unit=market_unit,
        next_settlement_bucket=next_settlement_bucket,
    )
    minutes_since_peak = None if observation is None else observation.minutes_since_peak
    minutes_since_latest = None if observation is None else observation.minutes_since_latest
    minutes_to_peak = _pre_breakout_minutes_to_predicted_peak(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
    )

    common = {
        "strong_warming_evidence_names": strong_names,
        "dedup_warming_source_count": warming_source_count,
        "latest_source_temp": latest_source_temp,
        "latest_source_unit": latest_source_unit,
        "wu_source_temp_f": wu_source_temp_f,
        "settlement_bucket_now": settlement_bucket_now,
        "next_settlement_bucket": next_settlement_bucket,
        "settlement_tick_distance": tick_distance,
        "minutes_since_peak": minutes_since_peak,
        "minutes_since_latest": minutes_since_latest,
        "minutes_to_predicted_peak": minutes_to_peak,
    }
    if trend_direction != "warming":
        return _PreBreakoutWarmingAssessment(
            warming_grade=_PRE_BREAKOUT_WARMING_GRADE_WEAK,
            block_reason="trend_not_warming",
            **common,
        )
    if cooling_evidence_count > 0:
        return _PreBreakoutWarmingAssessment(
            warming_grade=_PRE_BREAKOUT_WARMING_GRADE_WEAK,
            block_reason="cooling_evidence",
            **common,
        )
    if not strong_names or warming_source_count <= 0:
        return _PreBreakoutWarmingAssessment(
            warming_grade=_PRE_BREAKOUT_WARMING_GRADE_WEAK,
            block_reason="weak_warming",
            **common,
        )
    if trigger_gap_c is None or trigger_gap_c > _PRE_BREAKOUT_NOWCAST_MAX_GAP_C:
        return _PreBreakoutWarmingAssessment(
            warming_grade=_PRE_BREAKOUT_WARMING_GRADE_WEAK,
            block_reason="not_near_settlement_trigger",
            **common,
        )
    if minutes_since_latest is not None and minutes_since_latest > _PRE_BREAKOUT_STALE_LATEST_MINUTES:
        return _PreBreakoutWarmingAssessment(
            warming_grade=_PRE_BREAKOUT_WARMING_GRADE_CANDIDATE,
            block_reason="stale_latest_observation",
            **common,
        )
    if (
        minutes_since_peak is not None
        and minutes_since_peak >= _PRE_BREAKOUT_STALLED_PEAK_MINUTES
        and not bool(getattr(observation, "new_high_detected", False))
    ):
        return _PreBreakoutWarmingAssessment(
            warming_grade=_PRE_BREAKOUT_WARMING_GRADE_CANDIDATE,
            block_reason="stalled_peak",
            **common,
        )

    strong_confirmation = (
        warming_source_count >= 2
        or "supplementary_latest_vs_official" in strong_names
        or bool(getattr(observation, "new_high_detected", False))
        or _pre_breakout_recent_warming_streak(forecast_snapshot)
    )
    if not strong_confirmation:
        return _PreBreakoutWarmingAssessment(
            warming_grade=_PRE_BREAKOUT_WARMING_GRADE_CANDIDATE,
            block_reason="needs_strong_confirmation",
            **common,
        )
    return _PreBreakoutWarmingAssessment(
        warming_grade=_PRE_BREAKOUT_WARMING_GRADE_READY,
        **common,
    )


def _pre_breakout_live_late_forecast_headroom_blocked(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    record: TemperaturePreBreakoutPaperRecord,
    now: datetime,
) -> bool:
    if record.breakout_threshold_bucket is None:
        return False
    predicted_peak_local_at = _pre_breakout_predicted_peak_local_at(
        event=event,
        forecast_snapshot=forecast_snapshot,
    )
    if predicted_peak_local_at is None:
        return False
    local_now = now.astimezone(ZoneInfo(event.timezone))
    time_to_peak = predicted_peak_local_at - local_now
    if time_to_peak < timedelta(0) or time_to_peak > _PRE_BREAKOUT_LATE_FORECAST_HEADROOM_WINDOW:
        return False

    unit = record.reference_unit
    trigger_value = _pre_breakout_trigger_value_for_unit(
        record.breakout_threshold_bucket,
        unit=unit,
    )
    official_high_value = _official_predicted_high_value_for_unit(
        forecast_snapshot,
        unit=unit,
    )
    if official_high_value is None or official_high_value >= trigger_value:
        return False

    observation = forecast_snapshot.official_observation
    if observation is None:
        return False
    latest_value = _observation_temperature_value_for_unit(
        observation=observation,
        unit=unit,
    )
    if latest_value is None:
        return False
    current_gap_c = _temperature_gap_c(trigger_value - latest_value, unit=unit)
    return current_gap_c > _PRE_BREAKOUT_LATE_FORECAST_HEADROOM_MIN_GAP_C


def _pre_breakout_live_warming_block_reason(
    *,
    forecast_snapshot: ForecastSnapshot,
    record: TemperaturePreBreakoutPaperRecord,
) -> str | None:
    weather_context = _latest_observation_weather_context(forecast_snapshot)
    if record.weather_suppresses_heating or _same_day_weather_suppresses_heating(weather_context):
        return "weather_suppresses_heating"
    if record.cooling_evidence_count > 0:
        return "cooling_evidence"
    if record.warming_grade == _PRE_BREAKOUT_WARMING_GRADE_READY:
        return None
    return record.warming_grade or _PRE_BREAKOUT_WARMING_GRADE_WEAK


def _build_pre_breakout_paper_records(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    execution: TemperatureExecutionConfig,
    fee_rate_bps: Decimal = Decimal("0"),
) -> tuple[list[TemperaturePreBreakoutPaperRecord], dict[str, int]]:
    counts: dict[str, int] = {}
    _increment_same_day_no_skip(counts, "pre_breakout_paper_input")
    if not _is_same_local_day(event=event, now=now):
        _increment_same_day_no_skip(counts, "pre_breakout_paper_skip_not_same_local_day")
        return [], counts
    observation_data_block_reason = _same_day_observation_buy_no_data_block_reason(
        forecast_snapshot=forecast_snapshot,
    )
    if observation_data_block_reason is not None:
        _increment_same_day_no_skip(
            counts,
            f"pre_breakout_paper_skip_{observation_data_block_reason}",
        )
        return [], counts
    observation = forecast_snapshot.official_observation
    if observation is None:
        _increment_same_day_no_skip(counts, "pre_breakout_paper_skip_official_observation_missing")
        return [], counts

    market_unit = _market_reference_unit(event)
    observed_high_bucket = observed_high_bucket_for_unit(observation, unit=market_unit)
    if observed_high_bucket is None:
        _increment_same_day_no_skip(counts, "pre_breakout_paper_skip_observed_high_bucket_missing")
        return [], counts

    predicted_peak_local_at = _pre_breakout_predicted_peak_local_at(
        event=event,
        forecast_snapshot=forecast_snapshot,
    )
    if predicted_peak_local_at is None:
        _increment_same_day_no_skip(counts, "pre_breakout_paper_skip_predicted_peak_time_missing")
        return [], counts
    local_now = now.astimezone(ZoneInfo(event.timezone))
    if local_now >= predicted_peak_local_at:
        _increment_same_day_no_skip(counts, "pre_breakout_paper_skip_predicted_peak_reached")
        return [], counts

    trend_signal = _observation_trend_signal(forecast_snapshot)
    trend_direction = None if trend_signal is None else str(trend_signal.get("direction") or "")
    if not trend_direction:
        _increment_same_day_no_skip(counts, "pre_breakout_paper_skip_trend_signal_missing")
        return [], counts
    if trend_direction != "warming":
        _increment_same_day_no_skip(counts, f"pre_breakout_paper_skip_trend_{trend_direction}")
        return [], counts

    target_bucket = _pre_breakout_current_finite_bucket(
        event=event,
        observed_high_bucket=observed_high_bucket,
        unit=market_unit,
    )
    if target_bucket is None:
        _increment_same_day_no_skip(counts, "pre_breakout_paper_skip_current_finite_bucket_missing")
        return [], counts
    no_bucket = target_bucket.as_no_bucket()
    if no_bucket is None:
        _increment_same_day_no_skip(counts, "pre_breakout_paper_skip_no_token_missing")
        return [], counts

    target_lower, target_upper = target_bucket.integer_bounds(unit=market_unit)
    if target_upper is None:
        _increment_same_day_no_skip(counts, "pre_breakout_paper_skip_current_finite_bucket_missing")
        return [], counts
    breakout_threshold_bucket = target_upper + 1
    warming_assessment = _pre_breakout_warming_assessment(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
        market_unit=market_unit,
        next_settlement_bucket=breakout_threshold_bucket,
    )
    raw_breakout_probability, nowcast_probability_before_cap = (
        _pre_breakout_nowcast_breakout_probabilities(
            forecast_snapshot=forecast_snapshot,
            breakout_threshold_bucket=breakout_threshold_bucket,
            unit=market_unit,
        )
    )
    weather_context = _latest_observation_weather_context(forecast_snapshot)
    weather_supports_heating = _same_day_weather_supports_heating(weather_context)
    weather_suppresses_heating = _same_day_weather_suppresses_heating(weather_context)
    probability_calibration = _pre_breakout_calibrated_breakout_probability(
        raw_breakout_probability=raw_breakout_probability,
        warming_assessment=warming_assessment,
        forecast_snapshot=forecast_snapshot,
        breakout_threshold_bucket=breakout_threshold_bucket,
        unit=market_unit,
        weather_context=weather_context,
    )
    if warming_assessment.warming_grade == _PRE_BREAKOUT_WARMING_GRADE_READY:
        breakout_probability = probability_calibration.probability
    elif warming_assessment.warming_grade == _PRE_BREAKOUT_WARMING_GRADE_CANDIDATE:
        breakout_probability = min(
            probability_calibration.probability,
            _PRE_BREAKOUT_NOWCAST_CANDIDATE_MAX_PROBABILITY,
        )
    else:
        breakout_probability = Decimal("0")

    entry_allowed = warming_assessment.warming_grade == _PRE_BREAKOUT_WARMING_GRADE_READY
    if entry_allowed:
        taker_price, taker_fee, taker_ev, taker_executable_size, taker_qualified, taker_reason = (
            _pre_breakout_taker_evaluation(
                no_bucket=no_bucket,
                breakout_probability=breakout_probability,
                execution=execution,
                fee_rate_bps=fee_rate_bps,
            )
        )
        maker_price, maker_fee, maker_ev, maker_qualified, maker_reason = (
            _pre_breakout_maker_evaluation(
                no_bucket=no_bucket,
                breakout_probability=breakout_probability,
                execution=execution,
            )
        )
    else:
        taker_price = no_bucket.best_ask
        taker_fee = None
        taker_ev = None
        _taker_vwap, taker_executable_size = _ask_ladder_vwap_for_size(
            no_bucket.ask_levels,
            size=_PRE_BREAKOUT_PAPER_SIMULATED_SIZE,
            max_levels=_PRE_BREAKOUT_ORDERBOOK_DEPTH_LEVELS,
        )
        taker_qualified = False
        taker_reason = warming_assessment.block_reason or "breakout_not_ready"
        maker_price = _pre_breakout_maker_entry_price(no_bucket=no_bucket, execution=execution)
        maker_fee = None
        maker_ev = None
        maker_qualified = False
        maker_reason = warming_assessment.block_reason or "breakout_not_ready"
    qualified = taker_qualified or maker_qualified
    if qualified:
        reason = "qualified"
    elif taker_reason != "qualified":
        reason = f"taker_{taker_reason}"
    else:
        reason = f"maker_{maker_reason}"

    record = TemperaturePreBreakoutPaperRecord(
        record_id=(
            f"pre-breakout-paper:{event.market_event_id}:"
            f"{no_bucket.token_id}:{now.isoformat()}"
        ),
        market_event_id=event.market_event_id,
        city_key=event.city_key,
        target_date=event.target_date,
        forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
        created_at=now,
        reference_unit=market_unit,
        observed_high_bucket=observed_high_bucket,
        breakout_threshold_bucket=breakout_threshold_bucket,
        raw_breakout_probability=raw_breakout_probability,
        breakout_probability=breakout_probability,
        breakout_probability_cap=probability_calibration.cap,
        breakout_probability_cap_reason=probability_calibration.cap_reason,
        provider_breakout_support_count=probability_calibration.provider_support_count,
        provider_breakout_support_family_count=(
            probability_calibration.provider_support_family_count
        ),
        observed_high_c=observation.observed_high_c,
        latest_observed_temp_c=observation.latest_observed_temp_c,
        latest_observed_at=observation.latest_observed_at,
        latest_source_temp=warming_assessment.latest_source_temp,
        latest_source_unit=warming_assessment.latest_source_unit,
        wu_source_temp_f=warming_assessment.wu_source_temp_f,
        settlement_bucket_now=warming_assessment.settlement_bucket_now,
        next_settlement_bucket=warming_assessment.next_settlement_bucket,
        settlement_tick_distance=warming_assessment.settlement_tick_distance,
        current_bucket_label=target_bucket.bucket_label,
        target_bucket_label=target_bucket.bucket_label,
        target_bucket_lower=target_lower,
        target_bucket_upper=target_upper,
        yes_token_id=target_bucket.primary_yes_token_id,
        no_token_id=no_bucket.token_id,
        yes_best_bid=target_bucket.best_bid,
        yes_best_ask=target_bucket.best_ask,
        no_best_bid=no_bucket.best_bid,
        no_best_ask=no_bucket.best_ask,
        no_best_bid_size=_top_of_book_size(no_bucket.bid_levels, no_bucket.best_bid),
        no_best_ask_size=_top_of_book_size(no_bucket.ask_levels, no_bucket.best_ask),
        taker_entry_price=taker_price,
        taker_executable_size=taker_executable_size,
        taker_fee_cost=taker_fee,
        taker_ev_net_entry=taker_ev,
        taker_qualified=taker_qualified,
        taker_reason=taker_reason,
        maker_entry_price=maker_price,
        maker_fee_cost=maker_fee,
        maker_ev_net_entry=maker_ev,
        maker_qualified=maker_qualified,
        maker_reason=maker_reason,
        qualified=qualified,
        reason=reason,
        trend_direction=trend_direction,
        warming_evidence_count=int(trend_signal.get("warming_evidence_count") or 0),
        cooling_evidence_count=int(trend_signal.get("cooling_evidence_count") or 0),
        trend_evidence_names=_trend_evidence_names(trend_signal),
        warming_grade=warming_assessment.warming_grade,
        strong_warming_evidence_names=list(warming_assessment.strong_warming_evidence_names),
        dedup_warming_source_count=warming_assessment.dedup_warming_source_count,
        minutes_since_peak=warming_assessment.minutes_since_peak,
        minutes_since_latest=warming_assessment.minutes_since_latest,
        minutes_to_predicted_peak=warming_assessment.minutes_to_predicted_peak,
        entry_price_implied_prob=taker_price,
        nowcast_probability_before_cap=nowcast_probability_before_cap,
        fair_value_edge_cap=_PRE_BREAKOUT_FAIR_VALUE_MAX_EDGE,
        weather_supports_heating=weather_supports_heating,
        weather_suppresses_heating=weather_suppresses_heating,
        latest_raw_report=(
            None
            if weather_context.get("latest_raw_report") is None
            else str(weather_context.get("latest_raw_report"))
        ),
        latest_cloud_cover_text=(
            None
            if weather_context.get("latest_cloud_cover_text") is None
            else str(weather_context.get("latest_cloud_cover_text"))
        ),
        latest_cloud_base_ft=_context_cloud_base_ft(weather_context),
        latest_wind_speed_kt=weather_context.get("latest_wind_speed_kt"),
        latest_pressure_hpa=weather_context.get("latest_pressure_hpa"),
    )
    _increment_same_day_no_skip(counts, "pre_breakout_paper_record")
    _increment_same_day_no_skip(counts, f"pre_breakout_paper_taker_{taker_reason}")
    _increment_same_day_no_skip(counts, f"pre_breakout_paper_maker_{maker_reason}")
    if qualified:
        _increment_same_day_no_skip(counts, "pre_breakout_paper_qualified")
    return [record], counts


def _build_pre_breakout_no_candidates(
    *,
    event: TemperatureMarketEvent,
    records: list[TemperaturePreBreakoutPaperRecord],
    forecast_snapshot: ForecastSnapshot,
    forecast_snapshot_id: str,
    created_at: datetime,
    execution: TemperatureExecutionConfig,
    order_shares: Decimal | None,
    fee_rate_bps: Decimal,
    skip_counts: dict[str, int] | None = None,
) -> tuple[list[BucketFairValue], list[CandidateEnvelope], list[ScoredTemperatureOpportunity]]:
    if order_shares is None or order_shares <= 0:
        return [], [], []
    buckets_by_no_token: dict[str, tuple[int, TemperatureBucketMarket]] = {}
    market_unit = _market_reference_unit(event)
    for bucket_index, bucket in enumerate(event.buckets):
        no_bucket = bucket.as_no_bucket()
        if no_bucket is not None:
            buckets_by_no_token[no_bucket.token_id] = (bucket_index, no_bucket)

    fair_values: list[BucketFairValue] = []
    envelopes: list[CandidateEnvelope] = []
    scores: list[ScoredTemperatureOpportunity] = []
    for record in records:
        if not record.taker_qualified or record.taker_entry_price is None:
            continue
        if _pre_breakout_live_late_forecast_headroom_blocked(
            event=event,
            forecast_snapshot=forecast_snapshot,
            record=record,
            now=created_at,
        ):
            _increment_same_day_no_skip(
                skip_counts,
                "pre_breakout_live_skip_late_wu_headroom",
            )
            continue
        warming_block_reason = _pre_breakout_live_warming_block_reason(
            forecast_snapshot=forecast_snapshot,
            record=record,
        )
        if warming_block_reason is not None:
            _increment_same_day_no_skip(
                skip_counts,
                f"pre_breakout_live_skip_{warming_block_reason}",
            )
            continue
        bucket_match = buckets_by_no_token.get(record.no_token_id)
        if bucket_match is None:
            continue
        bucket_index, no_bucket = bucket_match
        entry_price, executable_size = _ask_ladder_vwap_for_size(
            no_bucket.ask_levels,
            size=order_shares,
            max_levels=_PRE_BREAKOUT_ORDERBOOK_DEPTH_LEVELS,
        )
        if executable_size is None:
            _increment_same_day_no_skip(
                skip_counts,
                "pre_breakout_live_skip_no_ask_depth_missing",
            )
            continue
        if entry_price is None:
            _increment_same_day_no_skip(
                skip_counts,
                "pre_breakout_live_skip_no_ask_depth_insufficient",
            )
            continue
        if entry_price <= 0 or entry_price > execution.pre_breakout_taker_buy_no_max_entry_price:
            _increment_same_day_no_skip(
                skip_counts,
                "pre_breakout_live_skip_no_ask_vwap_above_max",
            )
            continue
        breakout_probability = record.breakout_probability or Decimal("0")
        fee_cost = estimate_fee_cost(entry_price, fee_rate_bps=fee_rate_bps)
        fair_value_amount = _pre_breakout_fair_value_amount(
            breakout_probability,
            entry_price=entry_price,
        )
        fair_value_probability = min(
            breakout_probability,
            fair_value_amount / _BUY_NO_EXIT_PRICE,
        )
        ev_net_entry = fair_value_amount - entry_price - fee_cost
        if ev_net_entry <= 0:
            continue
        target_exit = _BUY_NO_EXIT_PRICE - (
            Decimal(execution.exit_buffer_ticks) * no_bucket.tick_size
        )
        pricing_id = f"{forecast_snapshot_id}:{no_bucket.token_id}:pre_breakout"
        fair_value = BucketFairValue(
            pricing_id=pricing_id,
            token_id=no_bucket.token_id,
            bucket_probability=fair_value_probability,
            fair_value=fair_value_amount,
            entry_price_target=entry_price,
            exit_price_target=max(Decimal("0"), target_exit),
            ev_net_entry=ev_net_entry,
            ev_net_exit=Decimal("1"),
            explanation={
                "provider_ids": [],
                "fee_cost": fee_cost,
                "fill_penalty": Decimal("0"),
                "stale_penalty": Decimal("0"),
                "formula_version": "buy_no_pre_breakout_v1",
                "entry_price_assumption": entry_price,
                "exit_price_assumption": _BUY_NO_EXIT_PRICE,
            },
        )
        fair_values.append(fair_value)

        lower, upper = no_bucket.integer_bounds(unit=market_unit)
        bucket_width = 1 if lower is None or upper is None else max(upper - lower + 1, 1)
        candidate = TradeCandidate(
            candidate_id=f"{event.market_event_id}:{no_bucket.token_id}:pre-breakout",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=no_bucket.token_id,
            side="buy_no",
            fair_value=fair_value_amount,
            market_price=entry_price,
            edge=fair_value_amount - entry_price - fee_cost,
            ev_net=ev_net_entry,
            forecast_snapshot_id=forecast_snapshot_id,
            state=CandidateState.PRICED,
            decision_reason=_SAME_DAY_PRE_BREAKOUT_NO_REASON,
        )
        envelopes.append(
            CandidateEnvelope(
                candidate=candidate,
                event=event,
                bucket=no_bucket,
                fair_value=fair_value,
                bucket_index=bucket_index,
                bucket_width_c=bucket_width,
                expected_entry_price=entry_price,
            )
        )
        scores.append(
            ScoredTemperatureOpportunity(
                score_id=f"score:{event.market_event_id}:{no_bucket.token_id}:pre-breakout",
                market_event_id=event.market_event_id,
                city_key=event.city_key,
                target_date=event.target_date,
                token_id=no_bucket.token_id,
                estimate_id=f"{forecast_snapshot_id}:pre-breakout",
                pricing_id=pricing_id,
                bucket_probability=fair_value_probability,
                entry_ev_net=ev_net_entry,
                confidence_score=fair_value_probability,
                execution_score=Decimal("1"),
                final_score=ev_net_entry,
                rank_within_event=0,
                suppression_reasons=[],
                created_at=created_at,
            )
        )
    return fair_values, envelopes, _rank_scores(scores)


def _same_day_buy_no_forecast_window_block_reason(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
) -> str | None:
    predicted_peak_local_time = _official_predicted_peak_local_time(
        event=event,
        forecast_snapshot=forecast_snapshot,
    )
    if predicted_peak_local_time is None:
        return "forecast_peak_time_missing"
    timezone = ZoneInfo(event.timezone)
    local_now = now.astimezone(timezone)
    entry_start_at = (
        datetime.combine(event.target_date, predicted_peak_local_time, tzinfo=timezone)
        - _SAME_DAY_NO_FORECAST_PEAK_LEAD_TIME
    )
    if local_now < entry_start_at:
        return "forecast_peak_window_closed"
    return None


def _same_day_buy_no_forecast_window_open(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
) -> bool:
    return (
        _same_day_buy_no_forecast_window_block_reason(
            event=event,
            forecast_snapshot=forecast_snapshot,
            now=now,
        )
        is None
    )


def _official_predicted_peak_local_time(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
) -> time | None:
    official_forecast = forecast_snapshot.official_forecast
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


def _reference_unit_delta_from_fahrenheit(value_f: Decimal, *, unit: str) -> Decimal:
    if unit.upper() == "F":
        return value_f
    return value_f * Decimal("5") / Decimal("9")


def _same_day_forecast_bust_risk_blocks_bucket(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    bucket: TemperatureBucketMarket,
    unit: str,
) -> bool:
    local_built_at = forecast_snapshot.built_at.astimezone(ZoneInfo(event.timezone))
    if local_built_at.date() != event.target_date or (
        local_built_at.hour,
        local_built_at.minute,
    ) < (
        _SAME_DAY_NOWCAST_GUARD_LOCAL_TIME.hour,
        _SAME_DAY_NOWCAST_GUARD_LOCAL_TIME.minute,
    ):
        return False

    observation = forecast_snapshot.official_observation
    official_forecast = forecast_snapshot.official_forecast
    if (
        observation is None
        or observation.status != "success"
        or observation.observed_high_c is None
        or official_forecast is None
        or official_forecast.status != "success"
        or official_forecast.predicted_high_c is None
    ):
        return False

    if official_forecast.predicted_high_c - observation.observed_high_c < _SAME_DAY_FORECAST_BUST_GAP_C:
        return False

    observed_bucket = observed_high_bucket_for_unit(observation, unit=unit)
    bucket_lower, _bucket_upper = bucket.integer_bounds(unit=unit)
    if observed_bucket is None or bucket_lower is None:
        return False
    if bucket.strictly_below_integer_value(observed_bucket, unit=unit):
        return False

    near_observed_delta = _reference_unit_delta_from_fahrenheit(
        _SAME_DAY_NEAR_OBSERVED_BUCKET_F,
        unit=unit,
    )
    return Decimal(bucket_lower) - Decimal(observed_bucket) <= near_observed_delta


def _same_day_tail_near_predicted_high_blocks_upper_bucket(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    bucket: TemperatureBucketMarket,
    protected_predicted_buckets: tuple[int, ...],
    unit: str,
) -> bool:
    latest_observed_bucket = _latest_observed_bucket_for_unit(forecast_snapshot, unit=unit)
    if latest_observed_bucket is None:
        return False
    bucket_lower, _bucket_upper = bucket.integer_bounds(unit=unit)
    if bucket_lower is None:
        return False
    typical_span = _typical_bucket_span(event=event, unit=unit)
    for protected_bucket in protected_predicted_buckets:
        _protected_lower, protected_upper = _protected_band_bounds(
            event=event,
            predicted_bucket=protected_bucket,
            unit=unit,
        )
        if latest_observed_bucket < protected_bucket - typical_span:
            continue
        if bucket_lower <= protected_upper:
            continue
        if Decimal(bucket_lower) - Decimal(protected_upper) <= Decimal(typical_span):
            return True
    return False


def _same_day_minutes_since_observed_peak(
    *,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
) -> int | None:
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return None
    if observation.minutes_since_peak is not None:
        return observation.minutes_since_peak
    if observation.peak_observed_at is None:
        return None
    peak_observed_at = observation.peak_observed_at
    if peak_observed_at.tzinfo is None:
        peak_observed_at = peak_observed_at.replace(tzinfo=UTC)
    return int((now.astimezone(UTC) - peak_observed_at.astimezone(UTC)).total_seconds() // 60)


def _same_day_recent_points_confirm_pullback(
    *,
    forecast_snapshot: ForecastSnapshot,
    observed_high_bucket: int,
    unit: str,
    typical_span: int,
) -> bool:
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return False
    if len(observation.hourly_points) < 2:
        return False
    pullback_threshold = observed_high_bucket - typical_span
    recent_points = sorted(
        observation.hourly_points,
        key=lambda point: point.ts_utc,
    )[-2:]
    return all(
        _temperature_point_bucket(point, unit=unit) <= pullback_threshold
        for point in recent_points
    )


def _same_day_upper_tail_risk_not_cleared(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    unit: str,
) -> bool:
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return False
    if observation.observation_finalized:
        return False

    minutes_to_peak = _minutes_until_official_predicted_peak(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
    )
    if minutes_to_peak is not None and minutes_to_peak > 0:
        return True

    trend_signal = _observation_trend_signal(forecast_snapshot)
    trend_direction = "" if trend_signal is None else str(trend_signal.get("direction") or "")
    if trend_direction == "warming":
        return True

    observed_high_bucket = observed_high_bucket_for_unit(observation, unit=unit)
    latest_observed_bucket = _latest_observed_bucket_for_unit(forecast_snapshot, unit=unit)
    if observed_high_bucket is None or latest_observed_bucket is None:
        return True

    typical_span = _typical_bucket_span(event=event, unit=unit)
    if latest_observed_bucket > observed_high_bucket - typical_span:
        return True

    minutes_since_peak = _same_day_minutes_since_observed_peak(
        forecast_snapshot=forecast_snapshot,
        now=now,
    )
    if (
        minutes_since_peak is None
        or minutes_since_peak < _SAME_DAY_UPPER_TAIL_RISK_CLEAR_MINUTES
    ):
        return True

    return not _same_day_recent_points_confirm_pullback(
        forecast_snapshot=forecast_snapshot,
        observed_high_bucket=observed_high_bucket,
        unit=unit,
        typical_span=typical_span,
    )


def _same_day_uncleared_upper_tail_risk_blocks_bucket(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    bucket: TemperatureBucketMarket,
    protected_predicted_buckets: tuple[int, ...],
    unit: str,
    now: datetime,
) -> bool:
    if not protected_predicted_buckets:
        return False
    if not _same_day_upper_tail_risk_not_cleared(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
        unit=unit,
    ):
        return False

    typical_span = _typical_bucket_span(event=event, unit=unit)
    protected_upper = max(
        _protected_band_bounds(
            event=event,
            predicted_bucket=protected_bucket,
            unit=unit,
        )[1]
        for protected_bucket in protected_predicted_buckets
    )
    return _bucket_intersects_band(
        bucket=bucket,
        lower_bound=protected_upper + 1,
        upper_bound=protected_upper + typical_span,
        unit=unit,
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


def _weather_context_text(context: dict[str, object]) -> str:
    return " ".join(
        str(value)
        for value in (
            context.get("latest_cloud_cover_text"),
            context.get("latest_raw_report"),
        )
        if value
    ).upper()


def _weather_tokens(text: str) -> set[str]:
    return {
        token.strip()
        for token in text.replace("/", " ").replace("=", " ").split()
        if token.strip()
    }


def _metar_cloud_token_base_ft(token: str) -> int | None:
    normalized = token.strip().upper()
    if len(normalized) < 6 or not normalized[:3].isalpha():
        return None
    height = normalized[3:6]
    if not height.isdigit():
        return None
    return int(height) * 100


def _context_cloud_base_ft(context: dict[str, object]) -> int | None:
    value = context.get("latest_cloud_base_ft")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _same_day_weather_suppresses_heating(context: dict[str, object]) -> bool:
    text = _weather_context_text(context)
    if not text:
        return False
    tokens = _weather_tokens(text)
    if any(
        token.startswith(("-RA", "+RA", "RA", "SHRA", "TSRA", "DZ", "FG", "TS", "VCTS"))
        for token in tokens
    ):
        return True
    for token in tokens:
        if not token.startswith(("BKN", "OVC", "VV")):
            continue
        cloud_base_ft = _metar_cloud_token_base_ft(token)
        if cloud_base_ft is not None and cloud_base_ft <= _SAME_DAY_SUPPRESSIVE_CLOUD_BASE_FT:
            return True
    cloud_base_ft = _context_cloud_base_ft(context)
    if cloud_base_ft is not None and cloud_base_ft <= 1500 and "FEW" not in text:
        return True
    return False


def _same_day_weather_supports_heating(context: dict[str, object]) -> bool:
    if _same_day_weather_suppresses_heating(context):
        return False
    text = _weather_context_text(context)
    if not text:
        return False
    tokens = _weather_tokens(text)
    return any(
        token.startswith(("CAVOK", "CLR", "SKC", "NSC", "NCD", "FEW", "SCT"))
        for token in tokens
    )


def _same_day_local_nowcast_guard_open(
    *,
    event: TemperatureMarketEvent,
    now: datetime,
) -> bool:
    local_now = now.astimezone(ZoneInfo(event.timezone))
    return local_now.date() == event.target_date and (
        local_now.hour,
        local_now.minute,
    ) >= (
        _SAME_DAY_NOWCAST_GUARD_LOCAL_TIME.hour,
        _SAME_DAY_NOWCAST_GUARD_LOCAL_TIME.minute,
    )


def _minutes_until_official_predicted_peak(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
) -> int | None:
    predicted_peak_local_time = _official_predicted_peak_local_time(
        event=event,
        forecast_snapshot=forecast_snapshot,
    )
    if predicted_peak_local_time is None:
        return None
    timezone = ZoneInfo(event.timezone)
    predicted_peak_local_at = datetime.combine(
        event.target_date,
        predicted_peak_local_time,
        tzinfo=timezone,
    )
    return int((predicted_peak_local_at - now.astimezone(timezone)).total_seconds() // 60)


def _same_day_latest_near_observed_high(forecast_snapshot: ForecastSnapshot) -> bool:
    observation = forecast_snapshot.official_observation
    if (
        observation is None
        or observation.status != "success"
        or observation.observed_high_c is None
        or observation.latest_observed_temp_c is None
    ):
        return False
    return (
        observation.observed_high_c - observation.latest_observed_temp_c
        <= _SAME_DAY_WARMING_NEAR_HIGH_C
    )


def _same_day_observed_anchor_guard_applies(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    predicted_bucket: int | None,
    observed_bucket: int | None,
) -> bool:
    if predicted_bucket is None or observed_bucket is None or predicted_bucket <= observed_bucket:
        return False
    trend_signal = _observation_trend_signal(forecast_snapshot)
    trend_direction = "" if trend_signal is None else str(trend_signal.get("direction") or "")
    weather_context = _latest_observation_weather_context(forecast_snapshot)
    suppressive_weather = _same_day_weather_suppresses_heating(weather_context)
    minutes_to_peak = _minutes_until_official_predicted_peak(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
    )
    return (
        suppressive_weather and _same_day_local_nowcast_guard_open(event=event, now=now)
    ) or (
        trend_direction == "cooling"
        and minutes_to_peak is not None
        and minutes_to_peak <= 0
    )


def _same_day_base_high_anchor_buckets(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    unit: str = "C",
) -> tuple[int, ...]:
    raw_bucket = _official_predicted_high_bucket(forecast_snapshot, unit=unit)
    observation = forecast_snapshot.official_observation
    observed_bucket = (
        observed_high_bucket_for_unit(observation, unit=unit)
        if observation is not None and observation.status == "success"
        else None
    )
    if raw_bucket is None:
        return _unique_predicted_buckets(observed_bucket)
    if observed_bucket is None:
        return _unique_predicted_buckets(raw_bucket)
    if observed_bucket >= raw_bucket:
        return _unique_predicted_buckets(raw_bucket, observed_bucket)
    if _same_day_observed_anchor_guard_applies(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
        predicted_bucket=raw_bucket,
        observed_bucket=observed_bucket,
    ):
        return _unique_predicted_buckets(observed_bucket, raw_bucket)
    return _unique_predicted_buckets(raw_bucket)


def _bucket_from_c(value_c: Decimal, *, unit: str) -> int:
    target_unit = unit.upper()
    if target_unit == "F":
        return round_temperature_bucket_for_unit(_to_fahrenheit(value_c), unit=target_unit)
    return round_temperature_bucket_for_unit(value_c, unit=target_unit)


def _provider_high_c(provider) -> Decimal | None:
    values: list[Decimal] = []
    if provider.high_c is not None:
        values.append(provider.high_c)
    values.extend(point.temp_c for point in provider.hourly_points)
    return max(values) if values else None


def _provider_family(provider) -> str:
    family = str(provider.metadata.get("family") or "").strip()
    return family or provider.provider_id


def _paper_anchor_primary_provider_highs(
    forecast_snapshot: ForecastSnapshot,
    *,
    unit: str,
) -> list[dict[str, object]]:
    provider_highs: list[dict[str, object]] = []
    for provider in forecast_snapshot.providers:
        if provider.provider_id == "official_only":
            continue
        if provider.metadata.get("counts_toward_quorum") is False:
            continue
        if provider.provider_kind is not ProviderKind.PRIMARY:
            continue
        if provider.status not in {ProviderStatus.SUCCESS, ProviderStatus.STALE}:
            continue
        high_c = _provider_high_c(provider)
        if high_c is None:
            continue
        hourly_high_c = max((point.temp_c for point in provider.hourly_points), default=None)
        provider_highs.append(
            {
                "provider_id": provider.provider_id,
                "family": _provider_family(provider),
                "status": provider.status.value,
                "high_c": str(high_c),
                "hourly_high_c": None if hourly_high_c is None else str(hourly_high_c),
                "bucket": _bucket_from_c(high_c, unit=unit),
            }
        )
    return provider_highs


def _upper_median(values: list[int]) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _protected_bucket_labels(
    *,
    event: TemperatureMarketEvent,
    protected_anchor_buckets: tuple[int, ...],
    unit: str,
) -> list[str]:
    labels: list[str] = []
    if not protected_anchor_buckets:
        return labels
    for bucket in event.buckets:
        if any(
            _bucket_intersects_band(
                bucket=bucket,
                lower_bound=protected_lower,
                upper_bound=protected_upper,
                unit=unit,
            )
            for protected_anchor in protected_anchor_buckets
            for protected_lower, protected_upper in (
                _protected_band_bounds(
                    event=event,
                    predicted_bucket=protected_anchor,
                    unit=unit,
                ),
            )
        ):
            labels.append(bucket.bucket_label or bucket.raw_label)
    return labels


class _SameDayProtectedAnchorEvaluation(TemperatureBaseModel):
    runtime_protected_anchor_buckets: tuple[int, ...] = ()
    protected_anchor_buckets: tuple[int, ...] = ()
    raw_wu_bucket: int | None = None
    observed_high_bucket: int | None = None
    latest_observed_bucket: int | None = None
    corrected_anchor_bucket: int | None = None
    extra_protected_bucket_labels: list[str] = Field(default_factory=list)
    upper_protection_extra_buckets: int = 0
    provider_highs: list[dict[str, object]] = Field(default_factory=list)
    provider_count: int = 0
    provider_family_count: int = 0
    provider_median_bucket: int | None = None
    provider_max_bucket: int | None = None
    provider_families_above_wu_plus_one: list[str] = Field(default_factory=list)
    provider_families_above_wu_plus_two: list[str] = Field(default_factory=list)
    minutes_to_official_peak: int | None = None
    trend_direction: str | None = None
    warming_evidence_count: int = 0
    cooling_evidence_count: int = 0
    weather_supports_heating: bool = False
    weather_suppresses_heating: bool = False
    latest_raw_report: str | None = None
    latest_cloud_cover_text: str | None = None
    latest_wind_speed_kt: Decimal | None = None
    latest_pressure_hpa: Decimal | None = None
    confidence: Decimal = Decimal("0")
    would_extend_runtime_protection: bool = False
    reason_codes: list[str] = Field(default_factory=list)


def _build_same_day_protected_anchor_evaluation(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    runtime_protected_anchor_buckets: tuple[int, ...],
) -> _SameDayProtectedAnchorEvaluation:
    if not _is_same_local_day(event=event, now=now):
        return _SameDayProtectedAnchorEvaluation(
            runtime_protected_anchor_buckets=runtime_protected_anchor_buckets,
            protected_anchor_buckets=runtime_protected_anchor_buckets,
            reason_codes=["not_same_local_day"],
        )

    market_unit = _market_reference_unit(event)
    typical_span = _typical_bucket_span(event=event, unit=market_unit)
    raw_wu_bucket = _official_predicted_high_bucket(forecast_snapshot, unit=market_unit)
    observation = forecast_snapshot.official_observation
    observed_high_bucket = (
        observed_high_bucket_for_unit(observation, unit=market_unit)
        if observation is not None and observation.status == "success"
        else None
    )
    latest_observed_bucket = _latest_observed_bucket_for_unit(
        forecast_snapshot,
        unit=market_unit,
    )
    base_candidates = [
        value
        for value in (raw_wu_bucket, observed_high_bucket)
        if value is not None
    ]
    corrected_anchor_bucket = max(base_candidates) if base_candidates else None
    reason_codes: list[str] = []
    upper_protection_extra_buckets = 0

    provider_highs = _paper_anchor_primary_provider_highs(
        forecast_snapshot,
        unit=market_unit,
    )
    provider_buckets = [
        int(item["bucket"])
        for item in provider_highs
        if item.get("bucket") is not None
    ]
    provider_median_bucket = _upper_median(provider_buckets)
    provider_max_bucket = max(provider_buckets) if provider_buckets else None
    provider_families = {
        str(item["family"])
        for item in provider_highs
        if str(item.get("family") or "").strip()
    }
    families_above_plus_one: set[str] = set()
    families_above_plus_two: set[str] = set()
    if raw_wu_bucket is not None:
        for item in provider_highs:
            bucket = item.get("bucket")
            if bucket is None:
                continue
            family = str(item.get("family") or "")
            if int(bucket) >= raw_wu_bucket + typical_span:
                families_above_plus_one.add(family)
            if int(bucket) >= raw_wu_bucket + (typical_span * 2):
                families_above_plus_two.add(family)
        if (
            provider_median_bucket is not None
            and provider_median_bucket >= raw_wu_bucket + typical_span
        ):
            corrected_anchor_bucket = max(
                corrected_anchor_bucket or provider_median_bucket,
                raw_wu_bucket + typical_span,
            )
            upper_protection_extra_buckets = max(upper_protection_extra_buckets, 1)
            reason_codes.append("provider_median_above_wu_plus_one")
        if provider_max_bucket is not None and provider_max_bucket >= raw_wu_bucket + typical_span:
            reason_codes.append("provider_max_above_wu_plus_one")
            if len(provider_highs) >= _SAME_DAY_PROVIDER_MAX_GUARD_MIN_PROVIDERS:
                upper_protection_extra_buckets = max(upper_protection_extra_buckets, 1)
                reason_codes.append("provider_max_guard_above_wu_plus_one")

    minutes_to_peak = _minutes_until_official_predicted_peak(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
    )
    if len(families_above_plus_two) >= 2 and (
        minutes_to_peak is None or minutes_to_peak > 0
    ):
        upper_protection_extra_buckets = max(upper_protection_extra_buckets, 2)
        if raw_wu_bucket is not None:
            corrected_anchor_bucket = max(
                corrected_anchor_bucket or raw_wu_bucket,
                raw_wu_bucket + typical_span,
            )
        reason_codes.append("multiple_provider_families_above_wu_plus_two")

    trend_signal = _observation_trend_signal(forecast_snapshot)
    trend_direction = None if trend_signal is None else str(trend_signal.get("direction") or "")
    warming_evidence_count = (
        0 if trend_signal is None else int(trend_signal.get("warming_evidence_count") or 0)
    )
    cooling_evidence_count = (
        0 if trend_signal is None else int(trend_signal.get("cooling_evidence_count") or 0)
    )
    weather_context = _latest_observation_weather_context(forecast_snapshot)
    weather_supports_heating = _same_day_weather_supports_heating(weather_context)
    weather_suppresses_heating = _same_day_weather_suppresses_heating(weather_context)
    if (
        raw_wu_bucket is not None
        and observed_high_bucket is not None
        and trend_direction != "cooling"
        and not weather_suppresses_heating
        and raw_wu_bucket - observed_high_bucket
        >= _SAME_DAY_WU_OBSERVED_UPPER_TAIL_GAP_BUCKETS * typical_span
    ):
        upper_protection_extra_buckets = max(upper_protection_extra_buckets, 1)
        reason_codes.append("wu_observed_gap_upper_tail_guard")
    latest_near_high = _same_day_latest_near_observed_high(forecast_snapshot)
    if latest_near_high and trend_direction != "cooling":
        if weather_suppresses_heating:
            reason_codes.append("latest_near_high_suppressed_by_weather")
        else:
            upper_protection_extra_buckets = max(upper_protection_extra_buckets, 1)
            reason_codes.append("latest_observation_near_high_without_cooling")
    if (
        weather_supports_heating
        and trend_direction != "cooling"
        and (minutes_to_peak is None or minutes_to_peak > 0)
    ):
        upper_protection_extra_buckets = max(upper_protection_extra_buckets, 1)
        reason_codes.append("metar_supports_heating_before_peak")
        if raw_wu_bucket is not None and (
            (observed_high_bucket is not None and observed_high_bucket >= raw_wu_bucket)
            or provider_max_bucket is not None
            and provider_max_bucket >= raw_wu_bucket + typical_span
        ):
            upper_protection_extra_buckets = max(upper_protection_extra_buckets, 2)
            reason_codes.append("metar_heating_with_upper_tail_context")
    if weather_suppresses_heating:
        reason_codes.append("metar_suppresses_heating")
    if not provider_highs:
        reason_codes.append("external_provider_high_missing")
    if raw_wu_bucket is None:
        reason_codes.append("wu_anchor_missing")
    if observed_high_bucket is None:
        reason_codes.append("observed_high_missing")
    if not reason_codes:
        reason_codes.append("no_anchor_adjustment")

    protected_anchor_buckets = _unique_predicted_buckets(
        *runtime_protected_anchor_buckets,
        corrected_anchor_bucket,
    )
    if upper_protection_extra_buckets > 0:
        extra_start = max(
            [
                value
                for value in (*runtime_protected_anchor_buckets, corrected_anchor_bucket)
                if value is not None
            ],
            default=corrected_anchor_bucket,
        )
        if extra_start is not None:
            protected_anchor_buckets = _unique_predicted_buckets(
                *protected_anchor_buckets,
                *(
                    extra_start + (typical_span * offset)
                    for offset in range(1, upper_protection_extra_buckets + 1)
                ),
            )

    runtime_labels = set(
        _protected_bucket_labels(
            event=event,
            protected_anchor_buckets=runtime_protected_anchor_buckets,
            unit=market_unit,
        )
    )
    protected_labels = _protected_bucket_labels(
        event=event,
        protected_anchor_buckets=protected_anchor_buckets,
        unit=market_unit,
    )
    extra_protected_labels = [
        label for label in protected_labels if label not in runtime_labels
    ]

    confidence = Decimal("0.35")
    if provider_highs:
        confidence += Decimal("0.25")
    if trend_signal is not None:
        confidence += Decimal("0.15")
    if weather_context:
        confidence += Decimal("0.15")
    if observation is not None and observation.status == "success":
        confidence += Decimal("0.10")
    confidence = min(confidence, Decimal("1"))

    return _SameDayProtectedAnchorEvaluation(
        runtime_protected_anchor_buckets=runtime_protected_anchor_buckets,
        protected_anchor_buckets=protected_anchor_buckets,
        raw_wu_bucket=raw_wu_bucket,
        observed_high_bucket=observed_high_bucket,
        latest_observed_bucket=latest_observed_bucket,
        corrected_anchor_bucket=corrected_anchor_bucket,
        extra_protected_bucket_labels=extra_protected_labels,
        upper_protection_extra_buckets=upper_protection_extra_buckets,
        provider_highs=provider_highs,
        provider_count=len(provider_highs),
        provider_family_count=len(provider_families),
        provider_median_bucket=provider_median_bucket,
        provider_max_bucket=provider_max_bucket,
        provider_families_above_wu_plus_one=sorted(families_above_plus_one),
        provider_families_above_wu_plus_two=sorted(families_above_plus_two),
        minutes_to_official_peak=minutes_to_peak,
        trend_direction=trend_direction,
        warming_evidence_count=warming_evidence_count,
        cooling_evidence_count=cooling_evidence_count,
        weather_supports_heating=weather_supports_heating,
        weather_suppresses_heating=weather_suppresses_heating,
        latest_raw_report=(
            None
            if weather_context.get("latest_raw_report") is None
            else str(weather_context.get("latest_raw_report"))
        ),
        latest_cloud_cover_text=(
            None
            if weather_context.get("latest_cloud_cover_text") is None
            else str(weather_context.get("latest_cloud_cover_text"))
        ),
        latest_wind_speed_kt=weather_context.get("latest_wind_speed_kt"),
        latest_pressure_hpa=weather_context.get("latest_pressure_hpa"),
        confidence=confidence,
        would_extend_runtime_protection=bool(extra_protected_labels),
        reason_codes=reason_codes,
    )


def _build_high_anchor_correction_paper_records(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    runtime_protected_anchor_buckets: tuple[int, ...],
    protected_anchor_evaluation: _SameDayProtectedAnchorEvaluation | None = None,
) -> tuple[list[TemperatureHighAnchorCorrectionPaperRecord], dict[str, int]]:
    counts: dict[str, int] = {}
    _increment_same_day_no_skip(counts, "high_anchor_correction_paper_input")
    if not _is_same_local_day(event=event, now=now):
        _increment_same_day_no_skip(counts, "high_anchor_correction_paper_skip_not_same_local_day")
        return [], counts

    market_unit = _market_reference_unit(event)
    evaluation = protected_anchor_evaluation or _build_same_day_protected_anchor_evaluation(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
        runtime_protected_anchor_buckets=runtime_protected_anchor_buckets,
    )
    if evaluation.would_extend_runtime_protection:
        _increment_same_day_no_skip(counts, "high_anchor_correction_paper_would_extend")
    _increment_same_day_no_skip(counts, "high_anchor_correction_paper_record")

    return [
        TemperatureHighAnchorCorrectionPaperRecord(
            record_id=f"high-anchor-correction-paper:{event.market_event_id}:{now.isoformat()}",
            market_event_id=event.market_event_id,
            city_key=event.city_key,
            target_date=event.target_date,
            forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
            created_at=now,
            reference_unit=market_unit,
            raw_wu_bucket=evaluation.raw_wu_bucket,
            observed_high_bucket=evaluation.observed_high_bucket,
            latest_observed_bucket=evaluation.latest_observed_bucket,
            corrected_anchor_bucket=evaluation.corrected_anchor_bucket,
            runtime_protected_anchor_buckets=list(evaluation.runtime_protected_anchor_buckets),
            simulated_protected_anchor_buckets=list(evaluation.protected_anchor_buckets),
            simulated_extra_protected_bucket_labels=evaluation.extra_protected_bucket_labels,
            upper_protection_extra_buckets=evaluation.upper_protection_extra_buckets,
            provider_highs=evaluation.provider_highs,
            provider_count=evaluation.provider_count,
            provider_family_count=evaluation.provider_family_count,
            provider_median_bucket=evaluation.provider_median_bucket,
            provider_max_bucket=evaluation.provider_max_bucket,
            provider_families_above_wu_plus_one=evaluation.provider_families_above_wu_plus_one,
            provider_families_above_wu_plus_two=evaluation.provider_families_above_wu_plus_two,
            minutes_to_official_peak=evaluation.minutes_to_official_peak,
            trend_direction=evaluation.trend_direction,
            warming_evidence_count=evaluation.warming_evidence_count,
            cooling_evidence_count=evaluation.cooling_evidence_count,
            weather_supports_heating=evaluation.weather_supports_heating,
            weather_suppresses_heating=evaluation.weather_suppresses_heating,
            latest_raw_report=evaluation.latest_raw_report,
            latest_cloud_cover_text=evaluation.latest_cloud_cover_text,
            latest_wind_speed_kt=evaluation.latest_wind_speed_kt,
            latest_pressure_hpa=evaluation.latest_pressure_hpa,
            confidence=evaluation.confidence,
            would_extend_runtime_protection=evaluation.would_extend_runtime_protection,
            reason_codes=evaluation.reason_codes,
        )
    ], counts


def _official_forecast_timeout_blocks_market(forecast_snapshot: ForecastSnapshot) -> bool:
    official_forecast = forecast_snapshot.official_forecast
    if official_forecast is not None and official_forecast.status == "failed":
        reason = str(official_forecast.metadata.get("reason") or "").casefold()
        if "timed out" in reason or "timeout" in reason:
            return True
        return False
    return any(
        provider.metadata.get("blocked_by_official_forecast_failure") is True
        for provider in forecast_snapshot.providers
    )


def _same_day_runtime_protected_anchor_buckets(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    protected_predicted_buckets: tuple[int, ...] = (),
) -> tuple[int, ...]:
    market_unit = _market_reference_unit(event)
    anchor_buckets = _same_day_base_high_anchor_buckets(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
        unit=market_unit,
    )
    protected_predicted_buckets = _unique_predicted_buckets(
        *protected_predicted_buckets,
        *anchor_buckets,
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
        return protected_predicted_buckets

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


def _with_unified_same_day_protected_anchor_buckets(
    evaluation: _SameDayNoAnchorEvaluation,
    protected_anchor_buckets: tuple[int, ...],
) -> _SameDayNoAnchorEvaluation:
    if (
        not protected_anchor_buckets
        or protected_anchor_buckets == evaluation.protected_predicted_buckets
    ):
        return evaluation
    state = evaluation.state
    if state is not None:
        state = state.model_copy(
            update={"protected_predicted_buckets": protected_anchor_buckets}
        )
    return evaluation.model_copy(
        update={
            "protected_predicted_buckets": protected_anchor_buckets,
            "state": state,
        }
    )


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
        or not _same_day_buy_no_forecast_window_open(
            event=event,
            forecast_snapshot=forecast_snapshot,
            now=now,
        )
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
    anchor_buckets = _same_day_base_high_anchor_buckets(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
        unit=market_unit,
    )
    if (
        official_forecast is None
        or official_forecast.status != "success"
        or not anchor_buckets
    ):
        return _SameDayNoAnchorEvaluation(
            persisted_predicted_buckets=persisted_predicted_buckets,
            protected_predicted_buckets=protected_predicted_buckets,
            state=compatible_state,
        )

    protected_predicted_buckets = _unique_predicted_buckets(
        *protected_predicted_buckets,
        *anchor_buckets,
    )
    last_seen_predicted_bucket = _official_predicted_high_bucket(
        forecast_snapshot,
        unit=market_unit,
    )
    if last_seen_predicted_bucket is None:
        last_seen_predicted_bucket = anchor_buckets[-1]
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
            last_seen_predicted_bucket=last_seen_predicted_bucket,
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
            "last_seen_predicted_bucket": last_seen_predicted_bucket,
            "last_seen_at": now,
        }
    )
    return _SameDayNoAnchorEvaluation(
        persisted_predicted_buckets=persisted_predicted_buckets,
        protected_predicted_buckets=protected_predicted_buckets,
        state=updated_state,
    )


def _market_reference_unit(event: TemperatureMarketEvent) -> str:
    for bucket in event.buckets:
        reference_unit = (bucket.reference_unit or "C").strip().upper()
        if reference_unit:
            return reference_unit
    return "C"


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
    # Skip a bucket as soon as it contains any discrete temperature inside the protected band.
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
        fee_cost = no_fair_value.explanation.fee_cost
        candidate = TradeCandidate(
            candidate_id=f"{event.market_event_id}:{no_bucket.token_id}:buy_no",
            city_key=event.city_key,
            target_date=event.target_date,
            token_id=no_bucket.token_id,
            side="buy_no",
            fair_value=Decimal("1"),
            market_price=entry_price,
            edge=Decimal("1") - entry_price - fee_cost,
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
    fee_rate_bps: Decimal = Decimal("0"),
    skip_counts: dict[str, int] | None = None,
) -> tuple[list[BucketFairValue], list[CandidateEnvelope], list[ScoredTemperatureOpportunity]]:
    if not execution.buy_no:
        _increment_same_day_no_skip(skip_counts, "execution_buy_no_disabled")
        return [], [], []
    if not protected_predicted_buckets:
        _increment_same_day_no_skip(skip_counts, "protected_anchor_bucket_missing")
        return [], [], []
    observation_data_block_reason = _same_day_observation_buy_no_data_block_reason(
        forecast_snapshot=forecast_snapshot,
    )
    if observation_data_block_reason is not None:
        _increment_same_day_no_skip(skip_counts, observation_data_block_reason)
        return [], [], []

    fair_values: list[BucketFairValue] = []
    envelopes: list[CandidateEnvelope] = []
    scores: list[ScoredTemperatureOpportunity] = []
    market_unit = _market_reference_unit(event)

    for bucket_index, bucket in enumerate(event.buckets):
        band_unit = bucket.reference_unit.upper()
        if _same_day_forecast_bust_risk_blocks_bucket(
            event=event,
            forecast_snapshot=forecast_snapshot,
            bucket=bucket,
            unit=band_unit,
        ):
            _increment_same_day_no_skip(skip_counts, "forecast_bust_guard")
            continue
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
            _increment_same_day_no_skip(skip_counts, "protected_band")
            continue
        if _same_day_tail_near_predicted_high_blocks_upper_bucket(
            event=event,
            forecast_snapshot=forecast_snapshot,
            bucket=bucket,
            protected_predicted_buckets=bucket_protected_buckets,
            unit=band_unit,
        ):
            _increment_same_day_no_skip(skip_counts, "tail_near_predicted_high_upper_bucket")
            continue
        if _same_day_uncleared_upper_tail_risk_blocks_bucket(
            event=event,
            forecast_snapshot=forecast_snapshot,
            bucket=bucket,
            protected_predicted_buckets=bucket_protected_buckets,
            unit=band_unit,
            now=created_at,
        ):
            _increment_same_day_no_skip(skip_counts, "upper_tail_risk_not_cleared")
            continue
        no_bucket = bucket.as_no_bucket()
        if no_bucket is None:
            _increment_same_day_no_skip(skip_counts, "no_token_missing")
            continue
        entry_block_reason = _ordinary_buy_no_top_of_book_entry_block_reason(
            no_bucket=no_bucket,
            execution=execution,
        )
        if entry_block_reason is not None:
            _increment_same_day_no_skip(skip_counts, entry_block_reason)
            continue

        fee_cost = estimate_fee_cost(no_bucket.best_ask, fee_rate_bps=fee_rate_bps)
        profit_room = _BUY_NO_EXIT_PRICE - no_bucket.best_ask - fee_cost
        if profit_room <= 0:
            _increment_same_day_no_skip(skip_counts, "profit_room_non_positive")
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
                "fee_cost": fee_cost,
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
            edge=Decimal("1") - no_bucket.best_ask - fee_cost,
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
    protected_anchor_buckets: tuple[int, ...],
    execution: TemperatureExecutionConfig,
    now: datetime,
    fee_rate_bps: Decimal = Decimal("0"),
    skip_counts: dict[str, int] | None = None,
) -> tuple[list[BucketFairValue], list[CandidateEnvelope], list[ScoredTemperatureOpportunity]]:
    if not execution.buy_no:
        _increment_same_day_no_skip(skip_counts, "execution_buy_no_disabled")
        return [], [], []
    if not _is_same_local_day(event=event, now=now):
        _increment_same_day_no_skip(skip_counts, "not_same_local_day")
        return [], [], []
    window_block_reason = _same_day_buy_no_forecast_window_block_reason(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
    )
    if window_block_reason is not None:
        _increment_same_day_no_skip(skip_counts, window_block_reason)
        return [], [], []
    return _build_predicted_no_band_candidates(
        event=event,
        forecast_snapshot=forecast_snapshot,
        forecast_snapshot_id=forecast_snapshot_id,
        created_at=created_at,
        protected_predicted_buckets=protected_anchor_buckets,
        decision_reason=_SAME_DAY_NO_BAND_REASON,
        pricing_suffix="same_day_no_band",
        candidate_suffix="same-day-no",
        score_suffix="same-day-no",
        formula_version="buy_no_same_day_band_v1",
        execution=execution,
        fee_rate_bps=fee_rate_bps,
        skip_counts=skip_counts,
    )


def _build_invalidated_no_fair_values(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    execution: TemperatureExecutionConfig,
    forecast_snapshot_id: str,
    fee_rate_bps: Decimal = Decimal("0"),
) -> list[BucketFairValue]:
    observation = forecast_snapshot.official_observation
    if observation is None or observation.status != "success":
        return []

    fair_values: list[BucketFairValue] = []
    for bucket in event.buckets:
        if not bucket_invalidated_by_observed_high(bucket, observation):
            continue
        no_bucket = bucket.as_no_bucket()
        if no_bucket is None:
            continue
        breakout_entry_price = _breakout_buy_no_entry_price(no_bucket)
        if breakout_entry_price is None:
            continue
        if breakout_entry_price > execution.breakout_buy_no_max_entry_price:
            continue
        fee_cost = estimate_fee_cost(breakout_entry_price, fee_rate_bps=fee_rate_bps)
        profit_room = _BUY_NO_EXIT_PRICE - breakout_entry_price - fee_cost
        if profit_room <= 0:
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
                    "fee_cost": fee_cost,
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
    same_day_no_skip_counts: dict[str, int] = Field(default_factory=dict)
    yes_band_paper_counts: dict[str, int] = Field(default_factory=dict)
    yes_band_paper_records: list[TemperatureYesBandPaperRecord] = Field(default_factory=list)
    pre_breakout_paper_counts: dict[str, int] = Field(default_factory=dict)
    pre_breakout_paper_records: list[TemperaturePreBreakoutPaperRecord] = Field(default_factory=list)
    high_anchor_correction_paper_counts: dict[str, int] = Field(default_factory=dict)
    high_anchor_correction_paper_records: list[TemperatureHighAnchorCorrectionPaperRecord] = Field(default_factory=list)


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
        same_day_no_skip_counts: dict[str, int] = {}
        if not allow_buy_no:
            _increment_same_day_no_skip(same_day_no_skip_counts, "cycle_allow_buy_no_false")
        elif breakout_only:
            _increment_same_day_no_skip(same_day_no_skip_counts, "breakout_only")
        pre_breakout_live_enabled = risk.pre_breakout_order_shares is not None
        pre_breakout_signal_records, pre_breakout_signal_counts = (
            _build_pre_breakout_paper_records(
                event=event,
                forecast_snapshot=forecast_snapshot,
                now=now,
                execution=execution,
                fee_rate_bps=fee_rate_bps,
            )
            if allow_buy_no
            and execution.buy_no
            and not breakout_only
            and (execution.pre_breakout_paper_enabled or pre_breakout_live_enabled)
            else ([], {})
        )
        pre_breakout_paper_records = (
            pre_breakout_signal_records if execution.pre_breakout_paper_enabled else []
        )
        pre_breakout_paper_counts = (
            pre_breakout_signal_counts if execution.pre_breakout_paper_enabled else {}
        )
        high_anchor_correction_paper_records: list[TemperatureHighAnchorCorrectionPaperRecord] = []
        high_anchor_correction_paper_counts: dict[str, int] = {}
        if _official_forecast_timeout_blocks_market(forecast_snapshot):
            if allow_buy_no and not breakout_only:
                _increment_same_day_no_skip(same_day_no_skip_counts, "official_forecast_timeout")
            return TemperatureEntryCycleResult(
                risk_batch=RiskEvaluationBatch(),
                same_day_no_anchor_state=same_day_no_anchor_state,
                same_day_no_skip_counts=same_day_no_skip_counts,
                pre_breakout_paper_counts=pre_breakout_paper_counts,
                pre_breakout_paper_records=pre_breakout_paper_records,
                high_anchor_correction_paper_counts=high_anchor_correction_paper_counts,
                high_anchor_correction_paper_records=high_anchor_correction_paper_records,
            )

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
        runtime_same_day_protected_no_anchor_buckets = _same_day_runtime_protected_anchor_buckets(
            event=event,
            forecast_snapshot=forecast_snapshot,
            now=now,
            protected_predicted_buckets=same_day_no_anchor.protected_predicted_buckets,
        )
        protected_anchor_evaluation = (
            _build_same_day_protected_anchor_evaluation(
                event=event,
                forecast_snapshot=forecast_snapshot,
                now=now,
                runtime_protected_anchor_buckets=runtime_same_day_protected_no_anchor_buckets,
            )
            if allow_buy_no and not breakout_only
            else _SameDayProtectedAnchorEvaluation(
                runtime_protected_anchor_buckets=runtime_same_day_protected_no_anchor_buckets,
                protected_anchor_buckets=runtime_same_day_protected_no_anchor_buckets,
            )
        )
        same_day_protected_anchor_buckets = protected_anchor_evaluation.protected_anchor_buckets
        if (
            allow_buy_no
            and execution.buy_no
            and not breakout_only
            and _is_same_local_day(event=event, now=now)
            and _same_day_buy_no_forecast_window_open(
                event=event,
                forecast_snapshot=forecast_snapshot,
                now=now,
            )
        ):
            same_day_no_anchor = _with_unified_same_day_protected_anchor_buckets(
                same_day_no_anchor,
                same_day_protected_anchor_buckets,
            )
        high_anchor_correction_paper_records, high_anchor_correction_paper_counts = (
            _build_high_anchor_correction_paper_records(
                event=event,
                forecast_snapshot=forecast_snapshot,
                now=now,
                runtime_protected_anchor_buckets=runtime_same_day_protected_no_anchor_buckets,
                protected_anchor_evaluation=protected_anchor_evaluation,
            )
            if allow_buy_no and execution.buy_no and not breakout_only
            else ([], {})
        )
        ordinary_buy_no_protected_anchor_buckets = same_day_no_anchor.protected_predicted_buckets
        yes_band_paper_records, yes_band_paper_counts = (
            _build_same_day_yes_band_paper_records(
                event=event,
                distribution=active_distribution,
                forecast_snapshot=forecast_snapshot,
                protected_predicted_buckets=ordinary_buy_no_protected_anchor_buckets,
                now=now,
                fee_rate_bps=fee_rate_bps,
                available_balance_usd=exposure.available_balance_usd,
            )
            if allow_buy_no and not breakout_only
            else ([], {})
        )
        enabled_breakout_signals = set(
            ("new_high",)
            if breakout_only and not breakout_signal_types
            else (breakout_signal_types or ())
        )
        include_lower_breakout = allow_buy_no and execution.breakout_enabled and (
            not breakout_only or "new_high" in enabled_breakout_signals
        )
        invalidated_no_fair_values = (
            _build_invalidated_no_fair_values(
                event=event,
                forecast_snapshot=forecast_snapshot,
                execution=execution,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                fee_rate_bps=fee_rate_bps,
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
                protected_anchor_buckets=same_day_protected_anchor_buckets,
                execution=execution,
                now=now,
                fee_rate_bps=fee_rate_bps,
                skip_counts=same_day_no_skip_counts,
            )
            if allow_buy_no and not breakout_only
            else ([], [], [])
        )
        if same_day_no_fair_values:
            fair_values.extend(same_day_no_fair_values)
        pre_breakout_no_fair_values, pre_breakout_no_envelopes, pre_breakout_no_scores = (
            _build_pre_breakout_no_candidates(
                event=event,
                records=pre_breakout_signal_records,
                forecast_snapshot=forecast_snapshot,
                forecast_snapshot_id=forecast_snapshot.forecast_snapshot_id,
                created_at=now,
                execution=execution,
                order_shares=risk.pre_breakout_order_shares,
                fee_rate_bps=fee_rate_bps,
                skip_counts=same_day_no_skip_counts,
            )
            if allow_buy_no and not breakout_only and pre_breakout_live_enabled
            else ([], [], [])
        )
        if pre_breakout_no_fair_values:
            fair_values.extend(pre_breakout_no_fair_values)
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
        additional_candidates: list[CandidateEnvelope] = []
        if same_day_no_envelopes:
            scored_opportunities.extend(same_day_no_scores)
        if pre_breakout_no_envelopes:
            additional_candidates.extend(pre_breakout_no_envelopes)
            scored_opportunities.extend(pre_breakout_no_scores)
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
        if breakout_no_envelopes or same_day_no_envelopes or pre_breakout_no_envelopes:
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
            same_day_no_skip_counts=same_day_no_skip_counts,
            yes_band_paper_counts=yes_band_paper_counts,
            yes_band_paper_records=yes_band_paper_records,
            pre_breakout_paper_counts=pre_breakout_paper_counts,
            pre_breakout_paper_records=pre_breakout_paper_records,
            high_anchor_correction_paper_counts=high_anchor_correction_paper_counts,
            high_anchor_correction_paper_records=high_anchor_correction_paper_records,
        )
