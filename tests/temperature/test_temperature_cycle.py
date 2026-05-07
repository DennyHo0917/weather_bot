from datetime import UTC, date, datetime
from decimal import Decimal

from pm_path_arb.domain.value_objects.price_level import PriceLevel
from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.forecast import TemperatureEnsembleService
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    HourlyTemperaturePoint,
    OfficialForecastSnapshot,
    OfficialObservationSnapshot,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureCityProfile,
    TemperatureDistribution,
    TemperatureMarketEvent,
    TemperatureSameDayNoAnchorState,
)
from pm_path_arb.temperature.orchestration.cycle import (
    _build_same_day_protected_anchor_evaluation,
    _official_predicted_high_bucket,
    _same_day_buy_no_forecast_window_open,
)
from pm_path_arb.temperature.orchestration import TemperatureEntryCycleService
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot, TemperatureKillSwitchState
from pm_path_arb.temperature.types import (
    ForecastLifecycleState,
    ProviderKind,
    ProviderStatus,
    TemperatureAlphaStatus,
    TemperatureBucketShape,
    TemperatureMetric,
    TemperatureMarketState,
)


def _event(best_ask: str = "0.24") -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id="event-1",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id="evt-1",
        event_slug="evt-1",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-1",
                token_id="token-1",
                condition_id="condition-1",
                raw_label="21C",
                bucket_label="21C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("21"),
                upper_bound_c=Decimal("21"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal(best_ask),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )


def _forecast_snapshot() -> ForecastSnapshot:
    now = datetime.now(UTC)
    return ForecastSnapshot(
        forecast_snapshot_id="forecast-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-1",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("21"),
                metadata={
                    "family": "open_meteo_family",
                    "wind_speed_max": Decimal("16"),
                    "wind_speed_afternoon_avg": Decimal("19"),
                    "humidity_avg": Decimal("72"),
                    "humidity_afternoon_avg": Decimal("78"),
                    "dew_point_avg_c": Decimal("12"),
                    "cloud_cover_avg": Decimal("48"),
                    "cloud_cover_afternoon_avg": Decimal("73"),
                    "precip_probability_max": Decimal("55"),
                    "precip_probability_afternoon_max": Decimal("62"),
                    "pressure_trend_3h": Decimal("-0.9"),
                },
            )
        ],
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )


def _distribution() -> TemperatureDistribution:
    return TemperatureDistribution(
        distribution_id="dist-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        probabilities_by_temp_c={21: Decimal("1.0")},
        support_min_c=21,
        support_max_c=21,
        generated_at=datetime.now(UTC),
    )


def _same_day_buy_no_event(
    *,
    city_key: str,
    display_name: str,
    timezone: str,
    target_date: date,
) -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id=f"event-{city_key}-same-day-no",
        city_key=city_key,
        display_name=display_name,
        timezone=timezone,
        target_date=target_date,
        event_id=f"evt-{city_key}-same-day-no",
        event_slug=f"evt-{city_key}-same-day-no",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone=timezone,
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"{city_key}-bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"{city_key}-condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                ask_levels=(PriceLevel(price=Decimal("0.05"), quantity=Decimal("50")),),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in (29, 30, 31, 32, 33, 34, 35, 36)
        ],
    )


def _same_day_buy_no_distribution(
    *,
    city_key: str,
    target_date: date,
    generated_at: datetime,
) -> TemperatureDistribution:
    return TemperatureDistribution(
        distribution_id=f"dist-{city_key}-same-day-no",
        city_key=city_key,
        target_date=target_date,
        probabilities_by_temp_c={
            31: Decimal("0.10"),
            32: Decimal("0.15"),
            33: Decimal("0.25"),
            34: Decimal("0.20"),
            35: Decimal("0.18"),
            36: Decimal("0.12"),
        },
        support_min_c=31,
        support_max_c=36,
        generated_at=generated_at,
    )


def _same_day_buy_no_forecast_snapshot(
    *,
    city_key: str,
    target_date: date,
    built_at: datetime,
    include_tail_observation: bool = True,
    include_breakout_signal: bool = False,
) -> ForecastSnapshot:
    official_observation = None
    if include_tail_observation or include_breakout_signal:
        official_observation = _tail_cooling_observation(
            observation_id=f"obs-{city_key}-same-day-no",
            target_date=target_date,
            fetched_at=built_at,
            observed_high_c=Decimal("31"),
            latest_observed_temp_c=Decimal("30.6"),
            prior_observed_high_bucket_c=30,
            new_high_detected=include_breakout_signal,
            new_high_at=built_at if include_breakout_signal else None,
        )

    return ForecastSnapshot(
        forecast_snapshot_id=f"forecast-{city_key}-same-day-no",
        city_key=city_key,
        target_date=target_date,
        providers=[
            ProviderForecast(
                provider_forecast_id=f"pf-{city_key}-same-day-no",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=built_at,
                fetched_at=built_at,
                high_c=Decimal("35"),
                metadata={"contract_alignment_mode": "city_coordinates_fallback"},
            )
        ],
        official_observation=official_observation,
        official_forecast=OfficialForecastSnapshot(
            forecast_id=f"official-forecast-{city_key}-same-day-no",
            source_name="wunderground.com",
            source_url=f"https://www.wunderground.com/history/daily/{city_key}",
            target_date=target_date,
            fetched_at=built_at,
            predicted_high_c=Decimal("35"),
            predicted_high_ref=Decimal("35"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=built_at,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )


def _primary_provider_forecast(
    *,
    provider_id: str,
    family: str,
    high_c: str,
    fetched_at: datetime,
) -> ProviderForecast:
    return ProviderForecast(
        provider_forecast_id=f"pf-{provider_id}-{fetched_at.isoformat()}",
        provider_id=provider_id,
        provider_kind=ProviderKind.PRIMARY,
        provider_name=provider_id,
        status=ProviderStatus.SUCCESS,
        lifecycle_state=ForecastLifecycleState.NORMALIZED,
        provider_timestamp=fetched_at,
        fetched_at=fetched_at,
        high_c=Decimal(high_c),
        metadata={"family": family},
    )


def _tail_cooling_observation(
    *,
    observation_id: str,
    target_date: date,
    fetched_at: datetime,
    observed_high_c: Decimal,
    latest_observed_temp_c: Decimal,
    source_name: str = "wunderground.com",
    reference_unit: str = "C",
    observed_high_ref: Decimal | None = None,
    latest_observed_temp_ref: Decimal | None = None,
    observed_high_bucket_c: int | None = None,
    latest_observed_bucket_c: int | None = None,
    prior_observed_high_bucket_c: int | None = None,
    hourly_points: list[HourlyTemperaturePoint] | None = None,
    trend_signal: dict[str, object] | None = None,
    supplementary_observations: list[dict[str, object]] | None = None,
    new_high_detected: bool = False,
    new_high_at: datetime | None = None,
) -> OfficialObservationSnapshot:
    metadata: dict[str, object] = {
        "temperature_trend_signal": trend_signal
        or {
            "basis": "audit_only",
            "direction": "cooling",
            "warming_evidence_count": 0,
            "cooling_evidence_count": 1,
            "evidence": [
                {
                    "name": "latest_observation_below_observed_high",
                    "direction": "cooling",
                    "source_name": source_name,
                }
            ],
        }
    }
    if supplementary_observations is not None:
        metadata["supplementary_observations"] = supplementary_observations
    return OfficialObservationSnapshot(
        observation_id=observation_id,
        source_name=source_name,
        status="success",
        target_date=target_date,
        fetched_at=fetched_at,
        reference_unit=reference_unit,
        observed_high_c=observed_high_c,
        observed_high_ref=observed_high_ref,
        observed_high_bucket_c=observed_high_bucket_c
        if observed_high_bucket_c is not None
        else int(observed_high_c),
        latest_observed_temp_c=latest_observed_temp_c,
        latest_observed_temp_ref=latest_observed_temp_ref,
        latest_observed_bucket_c=latest_observed_bucket_c
        if latest_observed_bucket_c is not None
        else int(latest_observed_temp_c),
        latest_observed_at=fetched_at,
        hourly_points=hourly_points
        or [
            HourlyTemperaturePoint(
                ts_utc=fetched_at,
                temp_c=latest_observed_temp_c,
                temp_ref=latest_observed_temp_ref,
                reference_unit=reference_unit,
            )
        ],
        metadata=metadata,
        prior_observed_high_bucket_c=prior_observed_high_bucket_c,
        new_high_detected=new_high_detected,
        new_high_at=new_high_at,
    )


def test_official_predicted_high_bucket_uses_six_seven_rounding_for_celsius() -> None:
    now = datetime.now(UTC)
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-six-seven-rounding",
        city_key="beijing",
        target_date=date(2026, 4, 14),
        providers=[],
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-six-seven-rounding",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/cn/beijing/ZBAA",
            target_date=date(2026, 4, 14),
            fetched_at=now,
            predicted_high_c=Decimal("20.556"),
            predicted_high_ref=Decimal("20.556"),
            reference_unit="C",
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0"),
    )

    assert _official_predicted_high_bucket(forecast_snapshot, unit="C") == 20


def test_official_predicted_high_bucket_rounds_up_at_point_seven_for_celsius() -> None:
    now = datetime.now(UTC)
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-six-seven-rounding-up",
        city_key="beijing",
        target_date=date(2026, 4, 14),
        providers=[],
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-six-seven-rounding-up",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/cn/beijing/ZBAA",
            target_date=date(2026, 4, 14),
            fetched_at=now,
            predicted_high_c=Decimal("20.700"),
            predicted_high_ref=Decimal("20.700"),
            reference_unit="C",
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0"),
    )

    assert _official_predicted_high_bucket(forecast_snapshot, unit="C") == 21


def test_temperature_entry_cycle_produces_create_intent() -> None:
    service = TemperatureEntryCycleService()
    now = datetime.now(UTC)

    result = service.evaluate_event(
        event=_event(),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(breakout_order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action.value == "create"
    assert result.planned_candidates[0].state.value == "execution_planned"


def test_temperature_entry_cycle_expires_candidate_when_quote_cannot_be_safely_placed() -> None:
    service = TemperatureEntryCycleService()
    now = datetime.now(UTC)

    result = service.evaluate_event(
        event=_event(best_ask="0.24"),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(breakout_order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        remaining_t1_cycles=2,
    )

    assert len(result.execution_intents) == 1
    assert result.execution_intents[0].action.value == "hold"
    assert result.expired_candidates[0].state.value == "expired"


def test_temperature_entry_cycle_surfaces_baseline_only_alpha_outputs() -> None:
    service = TemperatureEntryCycleService()
    now = datetime.now(UTC)

    result = service.evaluate_event(
        event=_event(),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=TemperatureAlphaConfig(enabled=True),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(breakout_order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert result.alpha_result is not None
    assert result.alpha_result.alpha_status is TemperatureAlphaStatus.BASELINE_ONLY
    assert result.alpha_result.corrected_distribution.probabilities_by_temp_c == _distribution().probabilities_by_temp_c
    assert len(result.scored_opportunities) == 1
    assert result.scored_opportunities[0].token_id == "token-1"


def test_temperature_entry_cycle_uses_corrected_distribution_when_alpha_is_active() -> None:
    service = TemperatureEntryCycleService()
    now = datetime.now(UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-alpha",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id="evt-alpha",
        event_slug="evt-alpha",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-20",
                token_id="token-20",
                condition_id="condition-20",
                raw_label="20C",
                bucket_label="20C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("20"),
                upper_bound_c=Decimal("20"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.28"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-21",
                token_id="token-21",
                condition_id="condition-21",
                raw_label="21C",
                bucket_label="21C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("21"),
                upper_bound_c=Decimal("21"),
                best_bid=Decimal("0.40"),
                best_ask=Decimal("0.46"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-alpha",
        city_key="london",
        target_date=date(2026, 4, 1),
        probabilities_by_temp_c={20: Decimal("0.25"), 21: Decimal("0.75")},
        support_min_c=20,
        support_max_c=21,
        generated_at=now,
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=_forecast_snapshot(),
        city_profile=TemperatureCityProfile(
            city_key="london",
            display_name="London",
            timezone="Europe/London",
            latitude=51.5072,
            longitude=-0.1276,
        ),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        alpha=TemperatureAlphaConfig(enabled=True),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(breakout_order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert result.alpha_result is not None
    assert result.alpha_result.alpha_status is TemperatureAlphaStatus.ALPHA_ACTIVE
    assert result.alpha_result.corrected_distribution.probabilities_by_temp_c != distribution.probabilities_by_temp_c
    fair_value_by_token = {fair_value.token_id: fair_value for fair_value in result.fair_values}
    assert fair_value_by_token["token-20"].bucket_probability > Decimal("0.25")


def test_temperature_entry_cycle_builds_buy_no_candidate_after_official_new_high() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 18, 5, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-buy-no",
        city_key="taipei",
        display_name="Taipei",
        timezone="Asia/Taipei",
        target_date=date(2026, 4, 2),
        event_id="evt-buy-no",
        event_slug="evt-buy-no",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="weather.gov",
            timezone="Asia/Taipei",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="RCTP",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-15",
                token_id="yes-token-15",
                yes_token_id="yes-token-15",
                no_token_id="no-token-15",
                condition_id="condition-15",
                raw_label="15C",
                bucket_label="15C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("15"),
                upper_bound_c=Decimal("15"),
                best_bid=Decimal("0.68"),
                best_ask=Decimal("0.70"),
                no_best_bid=Decimal("0.30"),
                no_best_ask=Decimal("0.32"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-16",
                token_id="yes-token-16",
                yes_token_id="yes-token-16",
                no_token_id="no-token-16",
                condition_id="condition-16",
                raw_label="16C",
                bucket_label="16C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("16"),
                upper_bound_c=Decimal("16"),
                best_bid=Decimal("0.20"),
                best_ask=Decimal("0.24"),
                no_best_bid=Decimal("0.76"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-buy-no",
        city_key="taipei",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={15: Decimal("0.05"), 16: Decimal("0.95")},
        support_min_c=15,
        support_max_c=16,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-buy-no",
        city_key="taipei",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-buy-no",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("16"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-buy-no",
            source_name="weather.gov",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            status="success",
            observed_high_c=Decimal("16"),
            observed_high_bucket_c=16,
            latest_observed_temp_c=Decimal("16"),
            latest_observed_bucket_c=16,
            prior_observed_high_bucket_c=15,
            new_high_detected=True,
            new_high_at=now,
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(breakout_order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert any(candidate.side == "buy_no" for candidate in result.planned_candidates)
    assert any(intent.token_id == "no-token-15" for intent in result.execution_intents)
    assert any(score.token_id == "no-token-15" for score in result.scored_opportunities)


def test_temperature_entry_cycle_builds_buy_no_candidates_from_latest_observed_high_without_delta() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 4, 6, 0, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-buy-no-observed-high",
        city_key="dallas",
        display_name="Dallas",
        timezone="America/Chicago",
        target_date=date(2026, 4, 4),
        event_id="evt-buy-no-observed-high",
        event_slug="evt-buy-no-observed-high",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="weather.gov",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KDAL",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-22",
                token_id="yes-token-22",
                yes_token_id="yes-token-22",
                no_token_id="no-token-22",
                condition_id="condition-22",
                raw_label="22C",
                bucket_label="22C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("22"),
                upper_bound_c=Decimal("22"),
                best_bid=Decimal("0.05"),
                best_ask=Decimal("0.07"),
                no_best_bid=Decimal("0.90"),
                no_best_ask=Decimal("0.92"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-23",
                token_id="yes-token-23",
                yes_token_id="yes-token-23",
                no_token_id="no-token-23",
                condition_id="condition-23",
                raw_label="23C",
                bucket_label="23C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("23"),
                upper_bound_c=Decimal("23"),
                best_bid=Decimal("0.08"),
                best_ask=Decimal("0.10"),
                no_best_bid=Decimal("0.78"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-24",
                token_id="yes-token-24",
                yes_token_id="yes-token-24",
                no_token_id="no-token-24",
                condition_id="condition-24",
                raw_label="24C",
                bucket_label="24C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("24"),
                upper_bound_c=Decimal("24"),
                best_bid=Decimal("0.35"),
                best_ask=Decimal("0.38"),
                no_best_bid=Decimal("0.60"),
                no_best_ask=Decimal("0.64"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-buy-no-observed-high",
        city_key="dallas",
        target_date=date(2026, 4, 4),
        probabilities_by_temp_c={22: Decimal("0.05"), 23: Decimal("0.10"), 24: Decimal("0.85")},
        support_min_c=22,
        support_max_c=24,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-buy-no-observed-high",
        city_key="dallas",
        target_date=date(2026, 4, 4),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-buy-no-observed-high",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("24"),
                metadata={"contract_alignment_mode": "station_id_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-buy-no-observed-high",
            source_name="weather.gov",
            target_date=date(2026, 4, 4),
            fetched_at=now,
            status="success",
            observed_high_c=Decimal("24"),
            observed_high_bucket_c=24,
            latest_observed_temp_c=Decimal("24"),
            latest_observed_bucket_c=24,
            prior_observed_high_bucket_c=None,
            new_high_detected=False,
            new_high_at=None,
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(breakout_order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    planned_token_ids = {candidate.token_id for candidate in result.planned_candidates}
    intent_token_ids = {intent.token_id for intent in result.execution_intents}
    scored_token_ids = {score.token_id for score in result.scored_opportunities}

    assert {"no-token-22", "no-token-23"} <= planned_token_ids
    assert {"no-token-22", "no-token-23"} <= intent_token_ids
    assert {"no-token-22", "no-token-23"} <= scored_token_ids


def test_temperature_entry_cycle_keeps_current_wunderground_bucket_tradeable_until_next_full_degree() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 4, 16, 0, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-buy-no-wunderground-truncation",
        city_key="madrid",
        display_name="Madrid",
        timezone="Europe/Madrid",
        target_date=date(2026, 4, 4),
        event_id="evt-buy-no-wunderground-truncation",
        event_slug="evt-buy-no-wunderground-truncation",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/Madrid",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="LEMD",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-22",
                token_id="yes-token-22",
                yes_token_id="yes-token-22",
                no_token_id="no-token-22",
                condition_id="condition-22",
                raw_label="22C",
                bucket_label="22C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("22"),
                upper_bound_c=Decimal("22"),
                best_bid=Decimal("0.05"),
                best_ask=Decimal("0.07"),
                no_best_bid=Decimal("0.90"),
                no_best_ask=Decimal("0.92"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-23",
                token_id="yes-token-23",
                yes_token_id="yes-token-23",
                no_token_id="no-token-23",
                condition_id="condition-23",
                raw_label="23C",
                bucket_label="23C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("23"),
                upper_bound_c=Decimal("23"),
                best_bid=Decimal("0.08"),
                best_ask=Decimal("0.10"),
                no_best_bid=Decimal("0.78"),
                no_best_ask=Decimal("0.80"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-24",
                token_id="yes-token-24",
                yes_token_id="yes-token-24",
                no_token_id="no-token-24",
                condition_id="condition-24",
                raw_label="24C",
                bucket_label="24C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("24"),
                upper_bound_c=Decimal("24"),
                best_bid=Decimal("0.35"),
                best_ask=Decimal("0.38"),
                no_best_bid=Decimal("0.60"),
                no_best_ask=Decimal("0.64"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-buy-no-wunderground-truncation",
        city_key="madrid",
        target_date=date(2026, 4, 4),
        probabilities_by_temp_c={22: Decimal("0.05"), 23: Decimal("0.10"), 24: Decimal("0.85")},
        support_min_c=22,
        support_max_c=24,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-buy-no-wunderground-truncation",
        city_key="madrid",
        target_date=date(2026, 4, 4),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-buy-no-wunderground-truncation",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("24"),
                metadata={"contract_alignment_mode": "station_id_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-buy-no-wunderground-truncation",
            source_name="wunderground.com",
            target_date=date(2026, 4, 4),
            fetched_at=now,
            status="success",
            observed_high_c=Decimal("23.889"),
            observed_high_bucket_c=23,
            latest_observed_temp_c=Decimal("23.889"),
            latest_observed_bucket_c=23,
            prior_observed_high_bucket_c=None,
            new_high_detected=False,
            new_high_at=None,
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(breakout_order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert any(candidate.side == "buy_no" for candidate in result.planned_candidates)
    assert any(intent.token_id == "no-token-22" for intent in result.execution_intents)
    assert all(intent.token_id != "no-token-23" for intent in result.execution_intents)


def test_temperature_entry_cycle_falls_back_to_next_tradable_lower_bucket_for_buy_no() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 4, 6, 0, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-buy-no-liquidity-fallback",
        city_key="tel-aviv",
        display_name="Tel Aviv",
        timezone="Asia/Jerusalem",
        target_date=date(2026, 4, 4),
        event_id="evt-buy-no-liquidity-fallback",
        event_slug="evt-buy-no-liquidity-fallback",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="weather.gov",
            timezone="Asia/Jerusalem",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="LLBG",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-22",
                token_id="yes-token-22",
                yes_token_id="yes-token-22",
                no_token_id="no-token-22",
                condition_id="condition-22",
                raw_label="22C",
                bucket_label="22C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("22"),
                upper_bound_c=Decimal("22"),
                best_bid=Decimal("0.02"),
                best_ask=Decimal("0.03"),
                no_best_bid=Decimal("0.92"),
                no_best_ask=Decimal("0.93"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-23",
                token_id="yes-token-23",
                yes_token_id="yes-token-23",
                no_token_id="no-token-23",
                condition_id="condition-23",
                raw_label="23C",
                bucket_label="23C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("23"),
                upper_bound_c=Decimal("23"),
                best_bid=None,
                best_ask=Decimal("0.001"),
                no_best_bid=Decimal("0.999"),
                no_best_ask=None,
                tick_size=Decimal("0.001"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-24",
                token_id="yes-token-24",
                yes_token_id="yes-token-24",
                no_token_id="no-token-24",
                condition_id="condition-24",
                raw_label="24C",
                bucket_label="24C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("24"),
                upper_bound_c=Decimal("24"),
                best_bid=Decimal("0.40"),
                best_ask=Decimal("0.44"),
                no_best_bid=Decimal("0.56"),
                no_best_ask=Decimal("0.60"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-buy-no-liquidity-fallback",
        city_key="tel-aviv",
        target_date=date(2026, 4, 4),
        probabilities_by_temp_c={22: Decimal("0.02"), 23: Decimal("0.05"), 24: Decimal("0.93")},
        support_min_c=22,
        support_max_c=24,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-buy-no-liquidity-fallback",
        city_key="tel-aviv",
        target_date=date(2026, 4, 4),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-buy-no-liquidity-fallback",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("24"),
                metadata={"contract_alignment_mode": "station_id_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-buy-no-liquidity-fallback",
            source_name="weather.gov",
            target_date=date(2026, 4, 4),
            fetched_at=now,
            status="success",
            observed_high_c=Decimal("24"),
            observed_high_bucket_c=24,
            latest_observed_temp_c=Decimal("24"),
            latest_observed_bucket_c=24,
            prior_observed_high_bucket_c=22,
            new_high_detected=True,
            new_high_at=now,
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(breakout_order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert any(candidate.side == "buy_no" for candidate in result.planned_candidates)
    assert any(intent.token_id == "no-token-22" for intent in result.execution_intents)
    assert all(intent.token_id != "no-token-23" for intent in result.execution_intents)


def test_temperature_entry_cycle_prefers_observed_bucket_yes_after_official_pullback() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 13, 0, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-buy-yes-pullback",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-buy-yes-pullback",
        event_slug="evt-buy-yes-pullback",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-17",
                token_id="yes-token-17",
                condition_id="condition-17",
                raw_label="17C",
                bucket_label="17C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("17"),
                upper_bound_c=Decimal("17"),
                best_bid=Decimal("0.45"),
                best_ask=Decimal("0.47"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-18",
                token_id="yes-token-18",
                condition_id="condition-18",
                raw_label="18C",
                bucket_label="18C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("18"),
                upper_bound_c=Decimal("18"),
                best_bid=Decimal("0.55"),
                best_ask=Decimal("0.57"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    ensemble = TemperatureEnsembleService().build(
        city_key="london",
        target_date=event.target_date,
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-buy-yes-pullback",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("18.5"),
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-buy-yes-pullback",
            source_name="wunderground.com",
            target_date=event.target_date,
            fetched_at=now,
            status="success",
            observed_high_c=Decimal("17"),
            observed_high_bucket_c=17,
            latest_observed_temp_c=Decimal("16"),
            latest_observed_bucket_c=16,
            peak_observed_at=now,
            first_pullback_seen=True,
            first_pullback_at=now,
            minutes_since_peak=60,
            observation_finalized=True,
        ),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        built_at=now,
    )

    result = service.evaluate_event(
        event=event,
        distribution=ensemble.distribution,
        forecast_snapshot=ensemble.forecast_snapshot,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(
            entry_ev_threshold=Decimal("0"),
            fill_penalty=Decimal("0"),
        ),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    fair_values_by_token = {fair_value.token_id: fair_value for fair_value in result.fair_values}

    assert fair_values_by_token["yes-token-17"].bucket_probability >= Decimal("0.85")
    assert fair_values_by_token["yes-token-17"].bucket_probability > (
        fair_values_by_token["yes-token-18"].bucket_probability
    )
    assert [candidate.token_id for candidate in result.planned_candidates] == ["yes-token-17"]
    assert [intent.token_id for intent in result.execution_intents] == ["yes-token-17"]


def test_temperature_entry_cycle_builds_same_day_band_buy_no_candidates_after_local_four_am() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-no",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-no",
        event_slug="evt-same-day-no",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in (29, 30, 31, 32, 33, 34, 35, 36)
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-no",
        city_key="london",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={
            31: Decimal("0.10"),
            32: Decimal("0.15"),
            33: Decimal("0.25"),
            34: Decimal("0.20"),
            35: Decimal("0.18"),
            36: Decimal("0.12"),
        },
        support_min_c=31,
        support_max_c=36,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-no",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-no",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("35"),
                metadata={"contract_alignment_mode": "city_coordinates_fallback"},
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-same-day-no",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("31"),
            latest_observed_temp_c=Decimal("30.6"),
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-no",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("35"),
            predicted_high_ref=Decimal("35"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=2,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }
    breakout_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "official_new_high_invalidated_lower_exact_bucket"
    }
    overlapping_plans = [
        candidate
        for candidate in result.planned_candidates
        if candidate.token_id in {"no-token-29", "no-token-30"}
    ]

    assert {"no-token-29", "no-token-30", "no-token-31", "no-token-32"} <= same_day_no_tokens
    assert breakout_tokens == {"no-token-29", "no-token-30"}
    assert len(overlapping_plans) == 4
    assert {
        candidate.decision_reason for candidate in overlapping_plans
    } == {
        "same_day_prediction_outside_range_no",
        "official_new_high_invalidated_lower_exact_bucket",
    }


def test_temperature_entry_cycle_same_day_buy_no_subtracts_taker_fee() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=_same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
        ),
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    envelope = next(
        envelope
        for envelope in result.candidate_envelopes
        if envelope.candidate.token_id == "no-token-32"
        and envelope.candidate.decision_reason == "same_day_prediction_outside_range_no"
    )
    assert envelope.fair_value.explanation.fee_cost == Decimal("0.004500")
    assert envelope.candidate.edge == Decimal("0.095500")
    assert envelope.candidate.ev_net == Decimal("0.085500")
    assert envelope.fair_value.ev_net_entry == Decimal("0.085500")


def test_temperature_entry_cycle_records_same_day_yes_band_paper_basket_without_execution() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    ask_sizes_by_label = {
        "34C": Decimal("20"),
        "35C": Decimal("40"),
        "36C": Decimal("50"),
    }
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "ask_levels": (
                            (
                                PriceLevel(price=Decimal("0.05"), quantity=Decimal("10")),
                                PriceLevel(price=Decimal("0.06"), quantity=Decimal("10")),
                            )
                            if bucket.bucket_label == "34C"
                            else (
                                PriceLevel(
                                    price=Decimal("0.05"),
                                    quantity=ask_sizes_by_label[bucket.bucket_label],
                                ),
                            )
                        )
                    }
                )
                if bucket.bucket_label in ask_sizes_by_label
                else bucket
                for bucket in event.buckets
            ]
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=_same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
        ),
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    assert result.execution_intents == []
    assert result.planned_candidates == []
    assert len(result.yes_band_paper_records) == 1
    record = result.yes_band_paper_records[0]
    assert record.qualified is True
    assert record.reason == "basket_positive_ev"
    assert record.bucket_labels == ["34C", "35C", "36C"]
    assert record.bucket_token_ids == ["yes-token-34", "yes-token-35", "yes-token-36"]
    assert record.yes_asks == [Decimal("0.055"), Decimal("0.05"), Decimal("0.05")]
    assert record.yes_ask_sizes == [Decimal("20"), Decimal("40"), Decimal("50")]
    assert record.basket_executable_shares == Decimal("20")
    assert record.basket_required_balance_usd == Decimal("3.100")
    assert record.available_balance_usd is None
    assert record.basket_cost == Decimal("0.155")
    assert record.fee_cost == Decimal("0.00734875")
    assert record.in_band_probability == Decimal("0.50")
    assert record.ev_net_entry == Decimal("0.33765125")
    assert result.yes_band_paper_counts["yes_band_paper_qualified"] == 1


def test_temperature_entry_cycle_yes_band_paper_requires_available_balance_for_whole_basket() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=_same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
        ),
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(available_balance_usd=Decimal("2.99")),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    assert len(result.yes_band_paper_records) == 1
    record = result.yes_band_paper_records[0]
    assert record.qualified is False
    assert record.reason == "insufficient_available_balance"
    assert record.basket_cost == Decimal("0.15")
    assert record.basket_executable_shares == Decimal("20")
    assert record.basket_required_balance_usd == Decimal("3.00")
    assert record.available_balance_usd == Decimal("2.99")
    assert result.yes_band_paper_counts["yes_band_paper_insufficient_available_balance"] == 1
    assert "yes_band_paper_qualified" not in result.yes_band_paper_counts


def test_temperature_entry_cycle_yes_band_paper_requires_top_ask_depth() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(update={"ask_levels": ()})
                if bucket.bucket_label == "34C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=_same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
        ),
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert len(result.yes_band_paper_records) == 1
    record = result.yes_band_paper_records[0]
    assert record.qualified is False
    assert record.reason == "yes_ask_depth_missing"
    assert record.yes_ask_sizes == [None, Decimal("50"), Decimal("50")]
    assert record.basket_executable_shares is None
    assert "yes_band_paper_qualified" not in result.yes_band_paper_counts


def test_temperature_entry_cycle_yes_band_paper_requires_three_level_depth_for_simulated_size() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "ask_levels": (
                            PriceLevel(price=Decimal("0.05"), quantity=Decimal("8")),
                            PriceLevel(price=Decimal("0.06"), quantity=Decimal("6")),
                            PriceLevel(price=Decimal("0.07"), quantity=Decimal("5")),
                            PriceLevel(price=Decimal("0.08"), quantity=Decimal("50")),
                        )
                    }
                )
                if bucket.bucket_label == "34C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=_same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
        ),
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert len(result.yes_band_paper_records) == 1
    record = result.yes_band_paper_records[0]
    assert record.qualified is False
    assert record.reason == "yes_ask_depth_insufficient"
    assert record.yes_ask_sizes == [Decimal("19"), Decimal("50"), Decimal("50")]
    assert record.basket_executable_shares == Decimal("19")
    assert record.basket_cost is None
    assert result.yes_band_paper_counts["yes_band_paper_yes_ask_depth_insufficient"] == 1
    assert "yes_band_paper_qualified" not in result.yes_band_paper_counts


def test_temperature_entry_cycle_yes_band_paper_rejects_non_positive_ev_at_fee_buffer() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "best_ask": Decimal("0.32"),
                        "ask_levels": (
                            PriceLevel(price=Decimal("0.32"), quantity=Decimal("50")),
                        ),
                    }
                )
                if bucket.bucket_label in {"34C", "35C", "36C"}
                else bucket
                for bucket in event.buckets
            ]
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=_same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
        ),
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    assert len(result.yes_band_paper_records) == 1
    record = result.yes_band_paper_records[0]
    assert record.qualified is False
    assert record.reason == "basket_ev_non_positive"
    assert record.basket_cost == Decimal("0.96")
    assert record.basket_executable_shares == Decimal("20")
    assert result.yes_band_paper_counts["yes_band_paper_basket_ev_non_positive"] == 1
    assert "yes_band_paper_qualified" not in result.yes_band_paper_counts


def test_temperature_entry_cycle_yes_band_paper_rejects_basket_cost_above_fee_buffer() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "best_ask": Decimal("0.321"),
                        "ask_levels": (
                            PriceLevel(price=Decimal("0.321"), quantity=Decimal("50")),
                        ),
                    }
                )
                if bucket.bucket_label in {"34C", "35C", "36C"}
                else bucket
                for bucket in event.buckets
            ]
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=_same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
        ),
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    assert len(result.yes_band_paper_records) == 1
    record = result.yes_band_paper_records[0]
    assert record.qualified is False
    assert record.reason == "basket_cost_above_max"
    assert record.basket_cost == Decimal("0.963")
    assert "yes_band_paper_qualified" not in result.yes_band_paper_counts


def test_temperature_entry_cycle_yes_band_paper_excludes_invalidated_leg() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    ask_sizes_by_label = {
        "35C": Decimal("40"),
        "36C": Decimal("50"),
    }
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "ask_levels": (
                            PriceLevel(
                                price=Decimal("0.05"),
                                quantity=ask_sizes_by_label[bucket.bucket_label],
                            ),
                        )
                    }
                )
                if bucket.bucket_label in ask_sizes_by_label
                else bucket.model_copy(update={"ask_levels": ()})
                if bucket.bucket_label == "34C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_observation is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_observation": forecast_snapshot.official_observation.model_copy(
                update={
                    "observed_high_c": Decimal("35"),
                    "observed_high_bucket_c": 35,
                    "latest_observed_temp_c": Decimal("35"),
                    "latest_observed_bucket_c": 35,
                }
            )
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    assert len(result.yes_band_paper_records) == 1
    record = result.yes_band_paper_records[0]
    assert record.qualified is True
    assert record.reason == "basket_positive_ev"
    assert record.invalidated_bucket_labels == ["34C"]
    assert record.bucket_labels == ["35C", "36C"]
    assert record.bucket_token_ids == ["yes-token-35", "yes-token-36"]
    assert record.yes_asks == [Decimal("0.05"), Decimal("0.05")]
    assert record.yes_ask_sizes == [Decimal("40"), Decimal("50")]
    assert record.basket_executable_shares == Decimal("20")
    assert record.basket_cost == Decimal("0.10")
    assert record.fee_cost == Decimal("0.004750")
    assert record.in_band_probability == Decimal("0.30")
    assert record.ev_net_entry == Decimal("0.195250")


def test_temperature_entry_cycle_records_pre_breakout_paper_for_current_high_bucket_only() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "no_best_bid": Decimal("0.22"),
                        "no_best_ask": Decimal("0.24"),
                        "no_bid_levels": (
                            PriceLevel(price=Decimal("0.22"), quantity=Decimal("7")),
                        ),
                        "no_ask_levels": (
                            PriceLevel(price=Decimal("0.24"), quantity=Decimal("5")),
                            PriceLevel(price=Decimal("0.26"), quantity=Decimal("5")),
                        ),
                    }
                )
                if bucket.bucket_label == "31C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_observation is not None
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_observation": forecast_snapshot.official_observation.model_copy(
                update={
                    "latest_observed_temp_c": Decimal("31"),
                    "latest_observed_bucket_c": 31,
                    "new_high_detected": True,
                    "new_high_at": now,
                    "metadata": {
                        "temperature_trend_signal": {
                            "basis": "audit_only",
                            "direction": "warming",
                            "warming_evidence_count": 2,
                            "cooling_evidence_count": 0,
                            "evidence": [
                                {
                                    "name": "latest_observation_change",
                                    "direction": "warming",
                                    "source_name": "wunderground.com",
                                },
                                {
                                    "name": "latest_observation_at_observed_high",
                                    "direction": "supporting",
                                    "source_name": "wunderground.com",
                                },
                            ],
                        }
                    },
                }
            ),
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={"metadata": {"predicted_peak_local_time": "06:00"}}
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
            pre_breakout_maker_buy_no_max_entry_price=Decimal("0.70"),
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    assert result.execution_intents == []
    assert len(result.pre_breakout_paper_records) == 1
    record = result.pre_breakout_paper_records[0]
    assert record.current_bucket_label == "31C"
    assert record.target_bucket_label == "31C"
    assert record.no_token_id == "no-token-31"
    assert record.breakout_threshold_bucket == 32
    assert record.raw_breakout_probability == Decimal("0.75")
    assert record.breakout_probability == Decimal("0.65")
    assert record.breakout_probability_cap == Decimal("0.65")
    assert record.breakout_probability_cap_reason == "provider_support_cap"
    assert record.provider_breakout_support_count == 1
    assert record.provider_breakout_support_family_count == 1
    assert record.fair_value_edge_cap == Decimal("0.15")
    assert record.nowcast_probability_before_cap == Decimal("0.75")
    assert record.warming_grade == "breakout_ready"
    assert record.strong_warming_evidence_names == ["latest_observation_change"]
    assert record.dedup_warming_source_count == 1
    assert record.settlement_bucket_now == 31
    assert record.next_settlement_bucket == 32
    assert record.settlement_tick_distance == 1
    assert record.entry_price_implied_prob == Decimal("0.24")
    assert record.reason == "qualified"
    assert record.taker_qualified is True
    assert record.taker_entry_price == Decimal("0.24")
    assert record.no_best_bid_size == Decimal("7")
    assert record.no_best_ask_size == Decimal("5")
    assert record.taker_executable_size == Decimal("10")
    assert record.taker_fee_cost == Decimal("0.009120")
    assert record.taker_ev_net_entry == Decimal("0.140880")
    assert record.taker_reason == "qualified"
    assert record.maker_qualified is True
    assert record.maker_entry_price == Decimal("0.23")
    assert record.maker_fee_cost == Decimal("0")
    assert record.maker_ev_net_entry == Decimal("0.15")
    assert result.pre_breakout_paper_counts["pre_breakout_paper_record"] == 1
    assert result.pre_breakout_paper_counts["pre_breakout_paper_qualified"] == 1

    live_result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
            pre_breakout_maker_buy_no_max_entry_price=Decimal("0.70"),
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            pre_breakout_order_shares=Decimal("8"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    pre_breakout_intents = [
        intent
        for intent in live_result.execution_intents
        if intent.reason == "buy_no_same_day_pre_breakout_entry"
    ]
    assert len(pre_breakout_intents) == 1
    live_intent = pre_breakout_intents[0]
    assert live_intent.reason == "buy_no_same_day_pre_breakout_entry"
    assert live_intent.token_id == "no-token-31"
    assert live_intent.price == Decimal("0.2475")
    assert live_intent.size == Decimal("8.000000")
    assert live_intent.maker_only is False
    pre_breakout_fair_values = [
        fair_value
        for fair_value in live_result.fair_values
        if fair_value.pricing_id.endswith(":pre_breakout")
    ]
    assert len(pre_breakout_fair_values) == 1
    assert pre_breakout_fair_values[0].fair_value == Decimal("0.3975")
    assert pre_breakout_fair_values[0].ev_net_entry == Decimal("0.1406878125")


def test_temperature_entry_cycle_pre_breakout_live_blocks_suppressive_weather() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "no_best_bid": Decimal("0.48"),
                        "no_best_ask": Decimal("0.50"),
                        "no_bid_levels": (
                            PriceLevel(price=Decimal("0.48"), quantity=Decimal("7")),
                        ),
                        "no_ask_levels": (
                            PriceLevel(price=Decimal("0.50"), quantity=Decimal("5")),
                        ),
                    }
                )
                if bucket.bucket_label == "31C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_observation is not None
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_observation": forecast_snapshot.official_observation.model_copy(
                update={
                    "latest_observed_temp_c": Decimal("31"),
                    "latest_observed_bucket_c": 31,
                    "new_high_detected": True,
                    "new_high_at": now,
                    "metadata": {
                        "temperature_trend_signal": {
                            "basis": "audit_only",
                            "direction": "warming",
                            "warming_evidence_count": 2,
                            "cooling_evidence_count": 0,
                            "evidence": [
                                {
                                    "name": "latest_observation_change",
                                    "direction": "warming",
                                    "source_name": "wunderground.com",
                                },
                                {
                                    "name": "latest_observation_at_observed_high",
                                    "direction": "supporting",
                                    "source_name": "wunderground.com",
                                },
                            ],
                        },
                        "supplementary_observations": [
                            {
                                "source_name": "aviationweather.gov",
                                "status": "success",
                                "latest_raw_report": (
                                    "METAR EGLL 020330Z 22004KT 9999 SCT013 31/24 Q1011"
                                ),
                                "latest_cloud_cover_text": "SCT013",
                                "latest_cloud_base_ft": 1300,
                                "latest_metar": {
                                    "wind_speed_kt": "4",
                                    "pressure_hpa": "1011",
                                },
                            }
                        ],
                    },
                }
            ),
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={"metadata": {"predicted_peak_local_time": "06:00"}}
            ),
        }
    )
    execution = TemperatureExecutionConfig(
        buy_no=True,
        pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
        pre_breakout_maker_buy_no_max_entry_price=Decimal("0.70"),
    )
    risk = TemperatureRiskConfig(
        order_shares=Decimal("10"),
        pre_breakout_order_shares=Decimal("5"),
        max_order_notional_usd=Decimal("100"),
        max_bucket_notional_usd=Decimal("500"),
        max_event_notional_usd=Decimal("500"),
        max_city_day_notional_usd=Decimal("500"),
        max_global_notional_usd=Decimal("500"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=execution,
        risk=risk,
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    assert len(result.pre_breakout_paper_records) == 1
    record = result.pre_breakout_paper_records[0]
    assert record.taker_qualified is True
    assert record.warming_grade == "breakout_ready"
    assert record.weather_supports_heating is False
    assert record.weather_suppresses_heating is True
    assert record.latest_cloud_cover_text == "SCT013"
    assert record.latest_cloud_base_ft == 1300
    pre_breakout_intents = [
        intent
        for intent in result.execution_intents
        if intent.reason == "buy_no_same_day_pre_breakout_entry"
    ]
    assert pre_breakout_intents == []
    assert result.same_day_no_skip_counts["pre_breakout_live_skip_weather_suppresses_heating"] == 1

    live_only_result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=execution.model_copy(update={"pre_breakout_paper_enabled": False}),
        risk=risk,
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    live_only_pre_breakout_intents = [
        intent
        for intent in live_only_result.execution_intents
        if intent.reason == "buy_no_same_day_pre_breakout_entry"
    ]
    assert live_only_result.pre_breakout_paper_records == []
    assert live_only_pre_breakout_intents == []
    assert (
        live_only_result.same_day_no_skip_counts[
            "pre_breakout_live_skip_weather_suppresses_heating"
        ]
        == 1
    )


def test_temperature_entry_cycle_pre_breakout_live_blocks_late_wu_headroom() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 4, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "no_best_bid": Decimal("0.10"),
                        "no_best_ask": Decimal("0.12"),
                        "no_bid_levels": (
                            PriceLevel(price=Decimal("0.10"), quantity=Decimal("10")),
                        ),
                        "no_ask_levels": (
                            PriceLevel(price=Decimal("0.12"), quantity=Decimal("5")),
                        ),
                    }
                )
                if bucket.bucket_label == "31C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_observation is not None
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_observation": forecast_snapshot.official_observation.model_copy(
                update={
                    "observed_high_c": Decimal("31.111"),
                    "observed_high_bucket_c": 31,
                    "latest_observed_temp_c": Decimal("31.111"),
                    "latest_observed_bucket_c": 31,
                    "new_high_detected": True,
                    "new_high_at": now,
                    "metadata": {
                        "temperature_trend_signal": {
                            "basis": "audit_only",
                            "direction": "warming",
                            "warming_evidence_count": 2,
                            "cooling_evidence_count": 0,
                            "evidence": [
                                {
                                    "name": "latest_observation_change",
                                    "direction": "warming",
                                    "source_name": "wunderground.com",
                                },
                                {
                                    "name": "latest_observation_at_observed_high",
                                    "direction": "supporting",
                                    "source_name": "wunderground.com",
                                },
                            ],
                        }
                    },
                }
            ),
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={
                    "predicted_high_c": Decimal("31.111"),
                    "predicted_high_ref": Decimal("31.111"),
                    "metadata": {"predicted_peak_local_time": "06:00"},
                }
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
            pre_breakout_maker_buy_no_max_entry_price=Decimal("0.70"),
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            pre_breakout_order_shares=Decimal("5"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    assert len(result.pre_breakout_paper_records) == 1
    assert result.pre_breakout_paper_records[0].taker_qualified is True
    pre_breakout_intents = [
        intent
        for intent in result.execution_intents
        if intent.reason == "buy_no_same_day_pre_breakout_entry"
    ]
    assert pre_breakout_intents == []
    assert result.same_day_no_skip_counts["pre_breakout_live_skip_late_wu_headroom"] == 1


def test_temperature_entry_cycle_pre_breakout_live_requires_strong_warming() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "no_best_bid": Decimal("0.10"),
                        "no_best_ask": Decimal("0.12"),
                        "no_bid_levels": (
                            PriceLevel(price=Decimal("0.10"), quantity=Decimal("10")),
                        ),
                        "no_ask_levels": (
                            PriceLevel(price=Decimal("0.12"), quantity=Decimal("5")),
                        ),
                    }
                )
                if bucket.bucket_label == "31C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_observation is not None
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_observation": forecast_snapshot.official_observation.model_copy(
                update={
                    "latest_observed_temp_c": Decimal("31"),
                    "latest_observed_bucket_c": 31,
                    "metadata": {
                        "temperature_trend_signal": {
                            "basis": "audit_only",
                            "direction": "warming",
                            "warming_evidence_count": 1,
                            "cooling_evidence_count": 0,
                            "evidence": [
                                {
                                    "name": "latest_observation_at_observed_high",
                                    "direction": "warming",
                                }
                            ],
                        }
                    },
                }
            ),
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={"metadata": {"predicted_peak_local_time": "06:00"}}
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
            pre_breakout_maker_buy_no_max_entry_price=Decimal("0.70"),
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            pre_breakout_order_shares=Decimal("5"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    assert len(result.pre_breakout_paper_records) == 1
    record = result.pre_breakout_paper_records[0]
    assert record.taker_qualified is False
    assert record.taker_reason == "weak_warming"
    assert record.warming_grade == "weak_warming"
    assert record.breakout_probability == Decimal("0")
    pre_breakout_intents = [
        intent
        for intent in result.execution_intents
        if intent.reason == "buy_no_same_day_pre_breakout_entry"
    ]
    assert pre_breakout_intents == []
    assert result.pre_breakout_paper_counts["pre_breakout_paper_taker_weak_warming"] == 1


def test_temperature_entry_cycle_pre_breakout_ignores_official_high_distribution() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "no_best_bid": Decimal("0.68"),
                        "no_best_ask": Decimal("0.80"),
                        "no_ask_levels": (
                            PriceLevel(price=Decimal("0.80"), quantity=Decimal("5")),
                        ),
                    }
                )
                if bucket.bucket_label == "31C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_observation is not None
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_observation": forecast_snapshot.official_observation.model_copy(
                update={
                    "observed_high_c": Decimal("30.778"),
                    "observed_high_bucket_c": 31,
                    "latest_observed_temp_c": Decimal("30.778"),
                    "latest_observed_bucket_c": 31,
                    "new_high_detected": True,
                    "new_high_at": now,
                    "metadata": {
                        "temperature_trend_signal": {
                            "basis": "audit_only",
                            "direction": "warming",
                            "warming_evidence_count": 2,
                            "cooling_evidence_count": 0,
                            "evidence": [
                                {
                                    "name": "latest_observation_change",
                                    "direction": "warming",
                                    "source_name": "wunderground.com",
                                },
                                {
                                    "name": "latest_observation_at_observed_high",
                                    "direction": "supporting",
                                    "source_name": "wunderground.com",
                                },
                            ],
                        }
                    },
                }
            ),
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={
                    "predicted_high_c": Decimal("32"),
                    "predicted_high_ref": Decimal("32"),
                    "metadata": {"predicted_peak_local_time": "06:00"},
                }
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=TemperatureDistribution(
            distribution_id="dist-london-pre-breakout-official-high-ignored",
            city_key="london",
            target_date=date(2026, 4, 2),
            probabilities_by_temp_c={32: Decimal("1")},
            support_min_c=32,
            support_max_c=32,
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
            pre_breakout_maker_buy_no_max_entry_price=Decimal("0.70"),
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            pre_breakout_order_shares=Decimal("5"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
    )

    blocked_pre_breakout_intents = [
        intent
        for intent in result.execution_intents
        if intent.reason == "buy_no_same_day_pre_breakout_entry"
    ]
    assert blocked_pre_breakout_intents == []
    assert len(result.pre_breakout_paper_records) == 1
    record = result.pre_breakout_paper_records[0]
    assert record.current_bucket_label == "31C"
    assert record.breakout_threshold_bucket == 32
    assert record.breakout_probability == Decimal("0")
    assert record.taker_qualified is False
    assert record.taker_reason == "not_near_settlement_trigger"
    assert record.maker_qualified is False
    assert record.maker_reason == "not_near_settlement_trigger"


def test_temperature_entry_cycle_pre_breakout_skips_open_low_bucket_below_exact_current_high() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    open_low_bucket = TemperatureBucketMarket(
        bucket_market_id="bucket-28-low",
        token_id="yes-token-28-low",
        yes_token_id="yes-token-28-low",
        no_token_id="no-token-28-low",
        condition_id="condition-28-low",
        raw_label="28C or lower",
        bucket_label="28C or lower",
        bucket_shape=TemperatureBucketShape.OPEN_LOW,
        upper_bound_c=Decimal("28"),
        best_bid=Decimal("0.10"),
        best_ask=Decimal("0.20"),
        no_best_bid=Decimal("0.50"),
        no_best_ask=Decimal("0.70"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    )
    event = event.model_copy(update={"buckets": [open_low_bucket, *event.buckets]})
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_observation is not None
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_observation": forecast_snapshot.official_observation.model_copy(
                update={
                    "observed_high_c": Decimal("27"),
                    "observed_high_bucket_c": 27,
                    "latest_observed_temp_c": Decimal("27"),
                    "latest_observed_bucket_c": 27,
                    "metadata": {
                        "temperature_trend_signal": {
                            "basis": "audit_only",
                            "direction": "warming",
                            "warming_evidence_count": 2,
                            "cooling_evidence_count": 0,
                            "evidence": [
                                {
                                    "name": "latest_observation_change",
                                    "direction": "warming",
                                },
                                {
                                    "name": "latest_observation_at_observed_high",
                                    "direction": "warming",
                                },
                            ],
                        }
                    },
                }
            ),
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={"metadata": {"predicted_peak_local_time": "06:00"}}
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=TemperatureDistribution(
            distribution_id="dist-london-open-low-pre-breakout",
            city_key="london",
            target_date=date(2026, 4, 2),
            probabilities_by_temp_c={27: Decimal("0.35"), 28: Decimal("0.65")},
            support_min_c=27,
            support_max_c=28,
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert result.pre_breakout_paper_records == []
    assert result.pre_breakout_paper_counts["pre_breakout_paper_skip_current_finite_bucket_missing"] == 1


def test_temperature_entry_cycle_pre_breakout_paper_runs_from_local_midnight_until_peak() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 1, 23, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    event = event.model_copy(
        update={
            "buckets": [
                bucket.model_copy(
                    update={
                        "no_best_bid": Decimal("0.68"),
                        "no_best_ask": Decimal("0.70"),
                        "no_bid_levels": (
                            PriceLevel(price=Decimal("0.68"), quantity=Decimal("7")),
                        ),
                        "no_ask_levels": (
                            PriceLevel(price=Decimal("0.70"), quantity=Decimal("5")),
                        ),
                    }
                )
                if bucket.bucket_label == "31C"
                else bucket
                for bucket in event.buckets
            ]
        }
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_observation is not None
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_observation": forecast_snapshot.official_observation.model_copy(
                update={
                    "latest_observed_temp_c": Decimal("31"),
                    "latest_observed_bucket_c": 31,
                    "metadata": {
                        "temperature_trend_signal": {
                            "basis": "audit_only",
                            "direction": "warming",
                            "warming_evidence_count": 1,
                            "cooling_evidence_count": 0,
                            "evidence": [
                                {
                                    "name": "latest_observation_at_observed_high",
                                    "direction": "warming",
                                }
                            ],
                        }
                    },
                }
            ),
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={"metadata": {"predicted_peak_local_time": "08:00"}}
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert len(result.pre_breakout_paper_records) == 1
    record = result.pre_breakout_paper_records[0]
    assert record.current_bucket_label == "31C"
    assert record.breakout_probability == Decimal("0")
    assert record.nowcast_probability_before_cap == Decimal("0.75")
    assert record.warming_grade == "weak_warming"
    assert record.taker_qualified is False
    assert record.taker_reason == "weak_warming"
    assert result.pre_breakout_paper_counts["pre_breakout_paper_record"] == 1


def test_temperature_entry_cycle_pre_breakout_paper_skips_after_predicted_peak() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 15, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_observation is not None
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_observation": forecast_snapshot.official_observation.model_copy(
                update={
                    "latest_observed_temp_c": Decimal("31"),
                    "latest_observed_bucket_c": 31,
                    "metadata": {
                        "temperature_trend_signal": {
                            "basis": "audit_only",
                            "direction": "warming",
                            "warming_evidence_count": 1,
                            "cooling_evidence_count": 0,
                            "evidence": [
                                {
                                    "name": "latest_observation_at_observed_high",
                                    "direction": "warming",
                                }
                            ],
                        }
                    },
                }
            ),
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={"metadata": {"predicted_peak_local_time": "15:00"}}
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert result.pre_breakout_paper_records == []
    assert result.pre_breakout_paper_counts["pre_breakout_paper_skip_predicted_peak_reached"] == 1


def test_temperature_entry_cycle_pre_breakout_uses_current_range_bucket_for_fahrenheit() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 18, 30, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-nyc-pre-breakout",
        city_key="new-york",
        display_name="New York",
        timezone="America/New_York",
        target_date=date(2026, 4, 2),
        event_id="evt-nyc-pre-breakout",
        event_slug="evt-nyc-pre-breakout",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/New_York",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{low}-{high}",
                token_id=f"yes-token-{low}-{high}",
                yes_token_id=f"yes-token-{low}-{high}",
                no_token_id=f"no-token-{low}-{high}",
                condition_id=f"condition-{low}-{high}",
                raw_label=f"{low}-{high}F",
                bucket_label=f"{low}-{high}F",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal(low),
                upper_bound_ref=Decimal(high),
                lower_bound_c=Decimal("0"),
                upper_bound_c=Decimal("40"),
                best_bid=Decimal("0.10"),
                best_ask=Decimal("0.20"),
                no_best_bid=Decimal("0.50"),
                no_best_ask=Decimal("0.76"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for low, high in ((58, 59), (60, 61), (62, 63), (64, 65))
        ],
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-nyc-pre-breakout",
        city_key="new-york",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-nyc-pre-breakout",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("18"),
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-nyc-pre-breakout",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("16.111"),
            observed_high_ref=Decimal("61"),
            observed_high_bucket_c=16,
            latest_observed_temp_c=Decimal("16.111"),
            latest_observed_temp_ref=Decimal("61"),
            latest_observed_bucket_c=16,
            reference_unit="F",
            trend_signal={
                "basis": "audit_only",
                "direction": "warming",
                "warming_evidence_count": 1,
                "cooling_evidence_count": 0,
                "evidence": [
                    {"name": "latest_observation_at_observed_high", "direction": "warming"}
                ],
            },
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-nyc-pre-breakout",
            source_name="wunderground.com",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("18"),
            predicted_high_ref=Decimal("64"),
            reference_unit="F",
            metadata={"predicted_peak_local_time": "15:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=TemperatureDistribution(
            distribution_id="dist-nyc-pre-breakout",
            city_key="new-york",
            target_date=date(2026, 4, 2),
            probabilities_by_temp_c={18: Decimal("1")},
            support_min_c=18,
            support_max_c=18,
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert len(result.pre_breakout_paper_records) == 1
    record = result.pre_breakout_paper_records[0]
    assert record.current_bucket_label == "60-61F"
    assert record.target_bucket_label == "60-61F"
    assert record.breakout_threshold_bucket == 62
    assert record.breakout_probability == Decimal("0")
    assert record.nowcast_probability_before_cap == Decimal("0.90")
    assert record.warming_grade == "weak_warming"
    assert record.settlement_bucket_now == 61
    assert record.next_settlement_bucket == 62
    assert record.settlement_tick_distance == 1
    assert record.no_token_id == "no-token-60-61"
    assert record.taker_qualified is False
    assert record.taker_reason == "weak_warming"
    assert record.maker_qualified is False


def test_temperature_entry_cycle_pre_breakout_uses_legacy_gap_distance_not_tick_distance() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 18, 30, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-nyc-pre-breakout-legacy-gap",
        city_key="new-york",
        display_name="New York",
        timezone="America/New_York",
        target_date=date(2026, 4, 2),
        event_id="evt-nyc-pre-breakout-legacy-gap",
        event_slug="evt-nyc-pre-breakout-legacy-gap",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/New_York",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{low}-{high}",
                token_id=f"yes-token-{low}-{high}",
                yes_token_id=f"yes-token-{low}-{high}",
                no_token_id=f"no-token-{low}-{high}",
                condition_id=f"condition-{low}-{high}",
                raw_label=f"{low}-{high}F",
                bucket_label=f"{low}-{high}F",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal(low),
                upper_bound_ref=Decimal(high),
                lower_bound_c=Decimal("0"),
                upper_bound_c=Decimal("40"),
                best_bid=Decimal("0.10"),
                best_ask=Decimal("0.20"),
                no_best_bid=Decimal("0.48"),
                no_best_ask=Decimal("0.50"),
                no_ask_levels=(PriceLevel(price=Decimal("0.50"), quantity=Decimal("5")),),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for low, high in ((58, 59), (60, 61), (62, 63), (64, 65))
        ],
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-nyc-pre-breakout-legacy-gap",
        city_key="new-york",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-nyc-pre-breakout-legacy-gap",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("18"),
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-nyc-pre-breakout-legacy-gap",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("15.778"),
            observed_high_ref=Decimal("60.4"),
            observed_high_bucket_c=16,
            latest_observed_temp_c=Decimal("15.778"),
            latest_observed_temp_ref=Decimal("60.4"),
            latest_observed_bucket_c=16,
            reference_unit="F",
            new_high_detected=True,
            new_high_at=now,
            trend_signal={
                "basis": "audit_only",
                "direction": "warming",
                "warming_evidence_count": 1,
                "cooling_evidence_count": 0,
                "evidence": [
                    {
                        "name": "latest_observation_change",
                        "direction": "warming",
                        "source_name": "wunderground.com",
                    }
                ],
            },
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-nyc-pre-breakout-legacy-gap",
            source_name="wunderground.com",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("18"),
            predicted_high_ref=Decimal("64"),
            reference_unit="F",
            metadata={"predicted_peak_local_time": "15:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=TemperatureDistribution(
            distribution_id="dist-nyc-pre-breakout-legacy-gap",
            city_key="new-york",
            target_date=date(2026, 4, 2),
            probabilities_by_temp_c={18: Decimal("1")},
            support_min_c=18,
            support_max_c=18,
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        allowed_token_ids=(),
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            pre_breakout_taker_buy_no_max_entry_price=Decimal("0.80"),
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert len(result.pre_breakout_paper_records) == 1
    record = result.pre_breakout_paper_records[0]
    assert record.current_bucket_label == "60-61F"
    assert record.breakout_threshold_bucket == 62
    assert record.settlement_tick_distance == 2
    assert record.nowcast_probability_before_cap == Decimal("0.75")
    assert record.warming_grade == "breakout_ready"
    assert record.raw_breakout_probability == Decimal("0.75")
    assert record.breakout_probability == Decimal("0.65")
    assert record.breakout_probability_cap_reason == "provider_support_cap"
    assert record.taker_qualified is True
    assert record.taker_entry_price == Decimal("0.50")


def test_temperature_entry_cycle_same_day_buy_no_requires_official_observation() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=_same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
            include_tail_observation=False,
        ),
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=10,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert not {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }
    assert result.same_day_no_skip_counts == {"official_observation_missing": 1}


def test_temperature_entry_cycle_same_day_buy_no_does_not_require_tail_cooling_confirmation() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )

    scenarios = [
        (
            "latest_at_high",
            Decimal("31"),
            {
                "basis": "audit_only",
                "direction": "warming",
                "warming_evidence_count": 1,
                "cooling_evidence_count": 0,
                "evidence": [
                    {
                        "name": "latest_observation_at_observed_high",
                        "direction": "warming",
                        "source_name": "wunderground.com",
                    }
                ],
            },
        ),
        (
            "warming_trend",
            Decimal("30.9"),
            {
                "basis": "audit_only",
                "direction": "warming",
                "warming_evidence_count": 1,
                "cooling_evidence_count": 0,
                "evidence": [
                    {
                        "name": "latest_observation_change",
                        "direction": "warming",
                        "source_name": "wunderground.com",
                    }
                ],
            },
        ),
        (
            "flat_without_cooling",
            Decimal("30.9"),
            {
                "basis": "audit_only",
                "direction": "flat",
                "warming_evidence_count": 0,
                "cooling_evidence_count": 0,
                "evidence": [],
            },
        ),
    ]

    for scenario_name, latest_observed_temp_c, trend_signal in scenarios:
        forecast_snapshot = _same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
        ).model_copy(
            update={
                "official_observation": _tail_cooling_observation(
                    observation_id=f"obs-london-{scenario_name}",
                    target_date=date(2026, 4, 2),
                    fetched_at=now,
                    observed_high_c=Decimal("31"),
                    latest_observed_temp_c=latest_observed_temp_c,
                    prior_observed_high_bucket_c=30,
                    trend_signal=trend_signal,
                )
            }
        )

        result = service.evaluate_event(
            event=event,
            distribution=_same_day_buy_no_distribution(
                city_key="london",
                target_date=date(2026, 4, 2),
                generated_at=now,
            ),
            forecast_snapshot=forecast_snapshot,
            allow_buy_yes=False,
            exposure=TemperatureExposureSnapshot(),
            kill_switch=TemperatureKillSwitchState(),
            pricing=TemperaturePricingConfig(),
            execution=TemperatureExecutionConfig(buy_no=True),
            risk=TemperatureRiskConfig(
                order_shares=Decimal("10"),
                max_order_notional_usd=Decimal("100"),
                max_bucket_notional_usd=Decimal("500"),
                max_event_notional_usd=Decimal("500"),
                max_city_day_notional_usd=Decimal("500"),
                max_global_notional_usd=Decimal("500"),
                max_buckets_per_event=10,
            ),
            forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
            now=now,
        )

        same_day_no_tokens = {
            candidate.token_id
            for candidate in result.planned_candidates
            if candidate.decision_reason == "same_day_prediction_outside_range_no"
        }
        assert same_day_no_tokens, scenario_name
        assert "latest_at_or_above_observed_high" not in result.same_day_no_skip_counts
        assert "latest_observation_at_observed_high" not in result.same_day_no_skip_counts
        assert "trend_signal_warming" not in result.same_day_no_skip_counts
        assert "tail_cooling_not_confirmed" not in result.same_day_no_skip_counts


def test_temperature_entry_cycle_same_day_buy_no_raises_anchor_for_clear_warming() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 9, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="panama",
        display_name="Panama City",
        timezone="UTC",
        target_date=date(2026, 4, 2),
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="panama",
        target_date=date(2026, 4, 2),
        built_at=now,
    )
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={
                    "predicted_high_c": Decimal("31"),
                    "predicted_high_ref": Decimal("31"),
                    "metadata": {"predicted_peak_local_time": "11:00"},
                }
            ),
            "official_observation": _tail_cooling_observation(
                observation_id="obs-panama-clear-warming",
                target_date=date(2026, 4, 2),
                fetched_at=now,
                observed_high_c=Decimal("27.2"),
                latest_observed_temp_c=Decimal("27.2"),
                trend_signal={
                    "basis": "audit_only",
                    "direction": "warming",
                    "warming_evidence_count": 3,
                    "cooling_evidence_count": 0,
                    "evidence": [
                        {
                            "name": "latest_observation_at_observed_high",
                            "direction": "warming",
                            "source_name": "wunderground.com",
                        }
                    ],
                },
                supplementary_observations=[
                    {
                        "source_name": "aviationweather.gov",
                        "status": "success",
                        "latest_raw_report": (
                            "METAR MPMG 020930Z 29010KT 9000 FEW010 SCT080 27/25 Q1008"
                        ),
                        "latest_cloud_cover_text": "FEW010 SCT080",
                        "latest_cloud_base_ft": 1000,
                    }
                ],
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="panama",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=10,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }
    assert "no-token-33" not in same_day_no_tokens
    assert "no-token-34" not in same_day_no_tokens
    assert "no-token-35" not in same_day_no_tokens
    assert result.same_day_no_skip_counts["upper_tail_risk_not_cleared"] == 1
    assert result.same_day_no_anchor_state is not None
    assert result.same_day_no_anchor_state.protected_predicted_buckets == (31, 32, 33, 34)


def test_temperature_entry_cycle_same_day_buy_no_blocks_upper_second_bucket_before_real_high_clears() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 5, 2, 0, 30, tzinfo=UTC)
    target_date = date(2026, 5, 2)
    event = _same_day_buy_no_event(
        city_key="singapore",
        display_name="Singapore",
        timezone="Asia/Singapore",
        target_date=target_date,
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="singapore",
        target_date=target_date,
        built_at=now,
    )
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={
                    "predicted_high_c": Decimal("31"),
                    "predicted_high_ref": Decimal("31"),
                    "metadata": {"predicted_peak_local_time": "10:00"},
                }
            ),
            "official_observation": _tail_cooling_observation(
                observation_id="obs-singapore-upper-tail-risk",
                target_date=target_date,
                fetched_at=now,
                observed_high_c=Decimal("27.2"),
                latest_observed_temp_c=Decimal("26.1"),
                observed_high_bucket_c=27,
                latest_observed_bucket_c=26,
                trend_signal={
                    "basis": "audit_only",
                    "direction": "cooling",
                    "warming_evidence_count": 1,
                    "cooling_evidence_count": 2,
                    "evidence": [
                        {
                            "name": "latest_observation_below_observed_high",
                            "direction": "cooling",
                            "source_name": "wunderground.com",
                        }
                    ],
                },
                hourly_points=[
                    HourlyTemperaturePoint(
                        ts_utc=datetime(2026, 5, 1, 23, 30, tzinfo=UTC),
                        temp_c=Decimal("26.1"),
                    ),
                    HourlyTemperaturePoint(
                        ts_utc=datetime(2026, 5, 2, 0, 0, tzinfo=UTC),
                        temp_c=Decimal("26.1"),
                    ),
                ],
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="singapore",
            target_date=target_date,
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=10,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }
    assert "no-token-33" not in same_day_no_tokens
    assert "no-token-34" not in same_day_no_tokens
    assert "no-token-36" in same_day_no_tokens
    assert result.same_day_no_skip_counts["upper_tail_risk_not_cleared"] == 1
    assert result.same_day_no_anchor_state is not None
    assert result.same_day_no_anchor_state.protected_predicted_buckets == (31, 32, 33)


def test_temperature_entry_cycle_applies_multisource_anchor_correction_to_protected_anchors() -> None:
    service = TemperatureEntryCycleService()
    target_date = date(2026, 5, 2)
    now = datetime(2026, 5, 2, 6, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="singapore",
        display_name="Singapore",
        timezone="Asia/Singapore",
        target_date=target_date,
    )
    trend_signal = {
        "basis": "audit_only",
        "direction": "warming",
        "warming_evidence_count": 2,
        "cooling_evidence_count": 0,
        "evidence": [
            {"name": "latest_observation_at_observed_high", "direction": "warming"},
            {"name": "latest_cloud_signal", "direction": "warming"},
        ],
    }
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="singapore",
        target_date=target_date,
        built_at=now,
    ).model_copy(
        update={
            "providers": [
                ProviderForecast(
                    provider_forecast_id="pf-singapore-open-meteo",
                    provider_id="open_meteo",
                    provider_kind=ProviderKind.PRIMARY,
                    provider_name="Open-Meteo",
                    status=ProviderStatus.SUCCESS,
                    lifecycle_state=ForecastLifecycleState.NORMALIZED,
                    provider_timestamp=now,
                    fetched_at=now,
                    high_c=Decimal("33"),
                    metadata={"family": "aggregator_api"},
                ),
                ProviderForecast(
                    provider_forecast_id="pf-singapore-ecmwf",
                    provider_id="ecmwf",
                    provider_kind=ProviderKind.PRIMARY,
                    provider_name="ECMWF",
                    status=ProviderStatus.SUCCESS,
                    lifecycle_state=ForecastLifecycleState.NORMALIZED,
                    provider_timestamp=now,
                    fetched_at=now,
                    high_c=Decimal("33"),
                    metadata={"family": "ecmwf_family"},
                ),
            ],
            "official_observation": _tail_cooling_observation(
                observation_id="obs-singapore-paper-correction",
                target_date=target_date,
                fetched_at=now,
                observed_high_c=Decimal("31"),
                latest_observed_temp_c=Decimal("31"),
                trend_signal=trend_signal,
                supplementary_observations=[
                    {
                        "source": "aviationweather",
                        "status": "success",
                        "latest_raw_report": "METAR WSSS 020630Z 09005KT CAVOK 31/24 Q1012",
                        "latest_cloud_cover_text": "CAVOK",
                        "latest_cloud_base_ft": None,
                        "latest_metar": {
                            "wind_speed_kt": "5",
                            "pressure_hpa": "1012",
                        },
                    }
                ],
            ),
            "official_forecast": OfficialForecastSnapshot(
                forecast_id="official-forecast-singapore-paper-correction",
                source_name="wunderground.com",
                source_url="https://www.wunderground.com/history/daily/singapore",
                target_date=target_date,
                fetched_at=now,
                predicted_high_c=Decimal("31"),
                predicted_high_ref=Decimal("31"),
                reference_unit="C",
                metadata={"predicted_peak_local_time": "16:00"},
            ),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="singapore",
            target_date=target_date,
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo", "ecmwf"], min_quorum=1),
        now=now,
    )

    record = result.high_anchor_correction_paper_records[0]
    assert result.high_anchor_correction_paper_counts["high_anchor_correction_paper_record"] == 1
    assert record.raw_wu_bucket == 31
    assert record.provider_count == 2
    assert record.provider_family_count == 2
    assert record.provider_median_bucket == 33
    assert record.corrected_anchor_bucket == 32
    assert record.upper_protection_extra_buckets == 2
    assert record.would_extend_runtime_protection is True
    assert "provider_median_above_wu_plus_one" in record.reason_codes
    assert "multiple_provider_families_above_wu_plus_two" in record.reason_codes
    assert record.simulated_protected_anchor_buckets == [31, 32, 33, 34]
    assert "35C" in record.simulated_extra_protected_bucket_labels
    assert result.same_day_no_anchor_state is not None
    assert result.same_day_no_anchor_state.protected_predicted_buckets == (31, 32, 33, 34)
    assert [
        yes_record.protected_anchor_bucket for yes_record in result.yes_band_paper_records
    ] == list(result.same_day_no_anchor_state.protected_predicted_buckets)

    live_same_day_tokens = {
        envelope.candidate.token_id
        for envelope in result.candidate_envelopes
        if envelope.candidate.decision_reason == "same_day_prediction_outside_range_no"
    }
    assert "no-token-35" not in live_same_day_tokens


def test_same_day_protected_anchor_guards_provider_max_when_provider_sample_is_deep() -> None:
    target_date = date(2026, 5, 2)
    now = datetime(2026, 5, 2, 6, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="singapore",
        display_name="Singapore",
        timezone="UTC",
        target_date=target_date,
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="singapore",
        target_date=target_date,
        built_at=now,
    )
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "providers": [
                _primary_provider_forecast(
                    provider_id="open_meteo",
                    family="open_meteo_family",
                    high_c="31",
                    fetched_at=now,
                ),
                _primary_provider_forecast(
                    provider_id="ecmwf",
                    family="ecmwf_family",
                    high_c="31",
                    fetched_at=now,
                ),
                _primary_provider_forecast(
                    provider_id="gfs",
                    family="gfs_family",
                    high_c="32",
                    fetched_at=now,
                ),
            ],
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={
                    "predicted_high_c": Decimal("31"),
                    "predicted_high_ref": Decimal("31"),
                    "metadata": {"predicted_peak_local_time": "16:00"},
                }
            ),
            "official_observation": _tail_cooling_observation(
                observation_id="obs-singapore-provider-max-guard",
                target_date=target_date,
                fetched_at=now,
                observed_high_c=Decimal("31"),
                latest_observed_temp_c=Decimal("30.2"),
            ),
        }
    )

    evaluation = _build_same_day_protected_anchor_evaluation(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
        runtime_protected_anchor_buckets=(31,),
    )

    assert evaluation.provider_median_bucket == 31
    assert evaluation.provider_max_bucket == 32
    assert evaluation.corrected_anchor_bucket == 31
    assert evaluation.upper_protection_extra_buckets == 1
    assert evaluation.protected_anchor_buckets == (31, 32)
    assert "provider_max_guard_above_wu_plus_one" in evaluation.reason_codes


def test_same_day_protected_anchor_guards_wu_observed_gap_upper_tail() -> None:
    target_date = date(2026, 5, 2)
    now = datetime(2026, 5, 2, 10, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="UTC",
        target_date=target_date,
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=target_date,
        built_at=now,
    )
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "providers": [
                _primary_provider_forecast(
                    provider_id="open_meteo",
                    family="open_meteo_family",
                    high_c="31",
                    fetched_at=now,
                )
            ],
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={
                    "predicted_high_c": Decimal("31"),
                    "predicted_high_ref": Decimal("31"),
                    "metadata": {"predicted_peak_local_time": "16:00"},
                }
            ),
            "official_observation": _tail_cooling_observation(
                observation_id="obs-london-wu-observed-gap",
                target_date=target_date,
                fetched_at=now,
                observed_high_c=Decimal("29"),
                latest_observed_temp_c=Decimal("28.5"),
                trend_signal={
                    "basis": "audit_only",
                    "direction": "warming",
                    "warming_evidence_count": 1,
                    "cooling_evidence_count": 0,
                    "evidence": [
                        {"name": "forecast_gap_before_peak", "direction": "warming"}
                    ],
                },
            ),
        }
    )

    evaluation = _build_same_day_protected_anchor_evaluation(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
        runtime_protected_anchor_buckets=(31,),
    )

    assert evaluation.upper_protection_extra_buckets == 1
    assert evaluation.protected_anchor_buckets == (31, 32)
    assert "wu_observed_gap_upper_tail_guard" in evaluation.reason_codes


def test_same_day_protected_anchor_does_not_add_near_high_extra_for_suppressive_weather() -> None:
    target_date = date(2026, 5, 2)
    now = datetime(2026, 5, 2, 13, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="atlanta",
        display_name="Atlanta",
        timezone="UTC",
        target_date=target_date,
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="atlanta",
        target_date=target_date,
        built_at=now,
    )
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "providers": [
                _primary_provider_forecast(
                    provider_id="open_meteo",
                    family="open_meteo_family",
                    high_c="31",
                    fetched_at=now,
                )
            ],
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={
                    "predicted_high_c": Decimal("31"),
                    "predicted_high_ref": Decimal("31"),
                    "metadata": {"predicted_peak_local_time": "16:00"},
                }
            ),
            "official_observation": _tail_cooling_observation(
                observation_id="obs-atlanta-suppressive-near-high",
                target_date=target_date,
                fetched_at=now,
                observed_high_c=Decimal("31"),
                latest_observed_temp_c=Decimal("31"),
                trend_signal={
                    "basis": "audit_only",
                    "direction": "warming",
                    "warming_evidence_count": 2,
                    "cooling_evidence_count": 0,
                    "evidence": [
                        {"name": "latest_observation_at_observed_high", "direction": "warming"}
                    ],
                },
                supplementary_observations=[
                    {
                        "source_name": "aviationweather.gov",
                        "status": "success",
                        "latest_raw_report": "METAR KATL 021330Z 16003KT 10SM -RA OVC020 31/28",
                        "latest_cloud_cover_text": "OVC020",
                        "latest_cloud_base_ft": 2000,
                    }
                ],
            ),
        }
    )

    evaluation = _build_same_day_protected_anchor_evaluation(
        event=event,
        forecast_snapshot=forecast_snapshot,
        now=now,
        runtime_protected_anchor_buckets=(31,),
    )

    assert evaluation.weather_suppresses_heating is True
    assert evaluation.upper_protection_extra_buckets == 0
    assert evaluation.protected_anchor_buckets == (31,)
    assert "latest_near_high_suppressed_by_weather" in evaluation.reason_codes
    assert "latest_observation_near_high_without_cooling" not in evaluation.reason_codes


def test_temperature_entry_cycle_same_day_buy_no_allows_first_unprotected_bucket_after_real_high_clears() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 5, 2, 4, 30, tzinfo=UTC)
    target_date = date(2026, 5, 2)
    event = _same_day_buy_no_event(
        city_key="singapore",
        display_name="Singapore",
        timezone="Asia/Singapore",
        target_date=target_date,
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="singapore",
        target_date=target_date,
        built_at=now,
    )
    assert forecast_snapshot.official_forecast is not None
    forecast_snapshot = forecast_snapshot.model_copy(
        update={
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={
                    "predicted_high_c": Decimal("31"),
                    "predicted_high_ref": Decimal("31"),
                    "metadata": {"predicted_peak_local_time": "10:00"},
                }
            ),
            "official_observation": _tail_cooling_observation(
                observation_id="obs-singapore-upper-tail-cleared",
                target_date=target_date,
                fetched_at=now,
                observed_high_c=Decimal("31"),
                latest_observed_temp_c=Decimal("29.1"),
                observed_high_bucket_c=31,
                latest_observed_bucket_c=29,
                trend_signal={
                    "basis": "audit_only",
                    "direction": "cooling",
                    "warming_evidence_count": 0,
                    "cooling_evidence_count": 2,
                    "evidence": [
                        {
                            "name": "latest_observation_below_observed_high",
                            "direction": "cooling",
                            "source_name": "wunderground.com",
                        }
                    ],
                },
                hourly_points=[
                    HourlyTemperaturePoint(
                        ts_utc=datetime(2026, 5, 2, 3, 30, tzinfo=UTC),
                        temp_c=Decimal("29.1"),
                    ),
                    HourlyTemperaturePoint(
                        ts_utc=datetime(2026, 5, 2, 4, 0, tzinfo=UTC),
                        temp_c=Decimal("29.1"),
                    ),
                ],
            ).model_copy(update={"minutes_since_peak": 150}),
        }
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="singapore",
            target_date=target_date,
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=10,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }
    assert "no-token-33" not in same_day_no_tokens
    assert "no-token-35" in same_day_no_tokens
    assert "upper_tail_risk_not_cleared" not in result.same_day_no_skip_counts


def test_temperature_entry_cycle_same_day_buy_no_keeps_raw_anchor_for_suppressive_weather() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 16, 30, tzinfo=UTC)
    target_date = date(2026, 4, 2)

    def f_bucket(lower_f: str, upper_f: str) -> TemperatureBucketMarket:
        lower = Decimal(lower_f)
        upper = Decimal(upper_f)
        return TemperatureBucketMarket(
            bucket_market_id=f"atlanta-bucket-{lower_f}-{upper_f}",
            token_id=f"yes-token-{lower_f}-{upper_f}",
            yes_token_id=f"yes-token-{lower_f}-{upper_f}",
            no_token_id=f"no-token-{lower_f}-{upper_f}",
            condition_id=f"atlanta-condition-{lower_f}-{upper_f}",
            raw_label=f"{lower_f}-{upper_f}F",
            bucket_label=f"{lower_f}-{upper_f}F",
            bucket_shape=TemperatureBucketShape.BOUNDED,
            reference_unit="F",
            lower_bound_ref=lower,
            upper_bound_ref=upper,
            lower_bound_c=(lower - Decimal("32")) * Decimal("5") / Decimal("9"),
            upper_bound_c=(upper - Decimal("32")) * Decimal("5") / Decimal("9"),
            best_bid=Decimal("0.02"),
            best_ask=Decimal("0.03"),
            no_best_bid=Decimal("0.89"),
            no_best_ask=Decimal("0.90"),
            tick_size=Decimal("0.01"),
            min_order_size=Decimal("1"),
        )

    event = TemperatureMarketEvent(
        market_event_id="event-atlanta-suppressive-nowcast",
        city_key="atlanta",
        display_name="Atlanta",
        timezone="UTC",
        target_date=target_date,
        event_id="evt-atlanta-suppressive-nowcast",
        event_slug="evt-atlanta-suppressive-nowcast",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="UTC",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            f_bucket("62", "63"),
            f_bucket("64", "65"),
            f_bucket("66", "67"),
            f_bucket("68", "69"),
            f_bucket("70", "71"),
        ],
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-atlanta-suppressive-nowcast",
        city_key="atlanta",
        target_date=target_date,
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-atlanta-suppressive-nowcast",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("20"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-atlanta-suppressive-nowcast",
            target_date=target_date,
            fetched_at=now,
            reference_unit="F",
            observed_high_c=Decimal("17.778"),
            observed_high_ref=Decimal("64"),
            observed_high_bucket_c=18,
            latest_observed_temp_c=Decimal("17.778"),
            latest_observed_temp_ref=Decimal("64"),
            latest_observed_bucket_c=18,
            trend_signal={
                "basis": "audit_only",
                "direction": "warming",
                "warming_evidence_count": 2,
                "cooling_evidence_count": 1,
                "evidence": [
                    {
                        "name": "latest_observation_at_observed_high",
                        "direction": "warming",
                        "source_name": "wunderground.com",
                    }
                ],
            },
            supplementary_observations=[
                {
                    "source_name": "aviationweather.gov",
                    "status": "success",
                    "latest_raw_report": (
                        "METAR KATL 021630Z 16003KT 10SM -RA SCT110 OVC150 "
                        "18/07 A2994"
                    ),
                    "latest_cloud_cover_text": "SCT110 OVC150",
                    "latest_cloud_base_ft": 11000,
                }
            ],
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-atlanta-suppressive-nowcast",
            source_name="wunderground.com",
            target_date=target_date,
            fetched_at=now,
            predicted_high_c=Decimal("20"),
            predicted_high_ref=Decimal("68"),
            reference_unit="F",
            metadata={"predicted_peak_local_time": "18:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    prior_anchor = TemperatureSameDayNoAnchorState(
        market_event_id=event.market_event_id,
        city_key=event.city_key,
        timezone=event.timezone,
        target_date=event.target_date,
        reference_unit="F",
        protected_predicted_buckets=(68,),
        anchored_at=datetime(2026, 4, 2, 16, 0, tzinfo=UTC),
        source_name="wunderground.com",
        forecast_id="prior-raw-forecast",
        last_seen_predicted_bucket=68,
        last_seen_at=datetime(2026, 4, 2, 16, 0, tzinfo=UTC),
    )

    result = service.evaluate_event(
        event=event,
        distribution=TemperatureDistribution(
            distribution_id="dist-atlanta-suppressive-nowcast",
            city_key="atlanta",
            target_date=target_date,
            probabilities_by_temp_c={20: Decimal("1")},
            support_min_c=20,
            support_max_c=20,
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=10,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        same_day_no_anchor_state=prior_anchor,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }
    assert "no-token-64-65" not in same_day_no_tokens
    assert "no-token-66-67" not in same_day_no_tokens
    assert "no-token-68-69" not in same_day_no_tokens
    assert "no-token-70-71" not in same_day_no_tokens
    assert result.same_day_no_anchor_state is not None
    assert result.same_day_no_anchor_state.protected_predicted_buckets == (68, 64)


def test_temperature_entry_cycle_same_day_buy_no_skips_upper_adjacent_when_latest_near_predicted_high() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    base_event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    template_bucket = base_event.buckets[0]
    event = base_event.model_copy(
        update={
            "buckets": [
                template_bucket.model_copy(
                    update={
                        "bucket_market_id": f"london-bucket-{temp_c}",
                        "token_id": f"yes-token-{temp_c}",
                        "yes_token_id": f"yes-token-{temp_c}",
                        "no_token_id": f"no-token-{temp_c}",
                        "condition_id": f"london-condition-{temp_c}",
                        "raw_label": f"{temp_c}C",
                        "bucket_label": f"{temp_c}C",
                        "lower_bound_c": Decimal(temp_c),
                        "upper_bound_c": Decimal(temp_c),
                    }
                )
                for temp_c in range(33, 39)
            ]
        }
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-london-near-predicted-high",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-london-near-predicted-high",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("35"),
                metadata={"contract_alignment_mode": "city_coordinates_fallback"},
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-london-near-predicted-high",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("35"),
            latest_observed_temp_c=Decimal("34.6"),
            observed_high_bucket_c=35,
            latest_observed_bucket_c=34,
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-london-near-predicted-high",
            source_name="wunderground.com",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("35"),
            predicted_high_ref=Decimal("35"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=10,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }

    assert "no-token-33" in same_day_no_tokens
    assert "no-token-37" not in same_day_no_tokens
    assert "no-token-38" in same_day_no_tokens
    assert result.same_day_no_skip_counts["tail_near_predicted_high_upper_bucket"] == 1


def test_temperature_entry_cycle_breakout_buy_no_subtracts_taker_fee() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )

    result = service.evaluate_event(
        event=event,
        distribution=_same_day_buy_no_distribution(
            city_key="london",
            target_date=date(2026, 4, 2),
            generated_at=now,
        ),
        forecast_snapshot=_same_day_buy_no_forecast_snapshot(
            city_key="london",
            target_date=date(2026, 4, 2),
            built_at=now,
            include_breakout_signal=True,
        ),
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        fee_rate_bps=Decimal("500"),
        breakout_only=True,
        breakout_signal_types=("new_high",),
    )

    envelope = next(
        envelope
        for envelope in result.candidate_envelopes
        if envelope.candidate.token_id == "no-token-30"
        and envelope.candidate.decision_reason
        == "official_new_high_invalidated_lower_exact_bucket"
    )
    assert envelope.fair_value.explanation.fee_cost == Decimal("0.004095")
    assert envelope.candidate.edge == Decimal("0.085905")
    assert envelope.candidate.ev_net == Decimal("0.075905")
    assert envelope.fair_value.ev_net_entry == Decimal("0.075905")


def test_temperature_entry_cycle_skips_market_when_official_forecast_times_out() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    distribution = _same_day_buy_no_distribution(
        city_key="london",
        target_date=date(2026, 4, 2),
        generated_at=now,
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
        include_breakout_signal=True,
    )
    assert forecast_snapshot.official_forecast is not None
    blocked_snapshot = forecast_snapshot.model_copy(
        update={
            "official_forecast": forecast_snapshot.official_forecast.model_copy(
                update={
                    "status": "failed",
                    "predicted_high_c": None,
                    "predicted_high_ref": None,
                    "metadata": {"reason": "The read operation timed out"},
                }
            ),
            "freshness_ok": True,
        }
    )
    prior_anchor = TemperatureSameDayNoAnchorState(
        market_event_id=event.market_event_id,
        city_key=event.city_key,
        timezone=event.timezone,
        target_date=event.target_date,
        reference_unit="C",
        protected_predicted_buckets=(35,),
        anchored_at=now,
        source_name="wunderground.com",
        source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
        forecast_id="official-forecast-before-timeout",
        last_seen_predicted_bucket=35,
        last_seen_at=now,
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=blocked_snapshot,
        same_day_no_anchor_state=prior_anchor,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=10,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert result.alpha_result is None
    assert result.fair_values == []
    assert result.scored_opportunities == []
    assert result.candidate_envelopes == []
    assert result.risk_batch.approved == []
    assert result.risk_batch.rejected == []
    assert result.execution_intents == []
    assert result.planned_candidates == []
    assert result.expired_candidates == []
    assert result.same_day_no_anchor_state == prior_anchor


def test_temperature_entry_cycle_same_day_buy_no_opens_at_3am_for_non_seoul_cities() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 2, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
    )
    distribution = _same_day_buy_no_distribution(
        city_key="london",
        target_date=date(2026, 4, 2),
        generated_at=now,
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="london",
        target_date=date(2026, 4, 2),
        built_at=now,
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=4,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }


def test_temperature_entry_cycle_same_day_buy_no_keeps_seoul_gate_at_4am() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 13, 16, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="seoul",
        display_name="Seoul",
        timezone="Asia/Seoul",
        target_date=date(2026, 4, 14),
    )
    distribution = _same_day_buy_no_distribution(
        city_key="seoul",
        target_date=date(2026, 4, 14),
        generated_at=now,
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="seoul",
        target_date=date(2026, 4, 14),
        built_at=now,
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=4,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert not {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }


def test_temperature_entry_cycle_breakout_only_ignores_seoul_same_day_buy_no_gate() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 13, 16, 30, tzinfo=UTC)
    event = _same_day_buy_no_event(
        city_key="seoul",
        display_name="Seoul",
        timezone="Asia/Seoul",
        target_date=date(2026, 4, 14),
    )
    distribution = _same_day_buy_no_distribution(
        city_key="seoul",
        target_date=date(2026, 4, 14),
        generated_at=now,
    )
    forecast_snapshot = _same_day_buy_no_forecast_snapshot(
        city_key="seoul",
        target_date=date(2026, 4, 14),
        built_at=now,
        include_breakout_signal=True,
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=2,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
    )

    assert {candidate.token_id for candidate in result.planned_candidates} == {
        "no-token-29",
        "no-token-30",
    }
    assert {
        candidate.decision_reason for candidate in result.planned_candidates
    } == {"official_new_high_invalidated_lower_exact_bucket"}


def test_temperature_entry_cycle_same_day_buy_no_anchors_to_higher_observed_high() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-no-observed-anchor",
        city_key="lagos",
        display_name="Lagos",
        timezone="Africa/Lagos",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-no-observed-anchor",
        event_slug="evt-same-day-no-observed-anchor",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Africa/Lagos",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in (29, 30, 31, 32, 33, 34, 35, 36, 37)
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-no-observed-anchor",
        city_key="lagos",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={
            30: Decimal("0.15"),
            31: Decimal("0.35"),
            32: Decimal("0.30"),
            33: Decimal("0.20"),
        },
        support_min_c=30,
        support_max_c=33,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-no-observed-anchor",
        city_key="lagos",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-no-observed-anchor",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("31"),
                metadata={"contract_alignment_mode": "city_coordinates_fallback"},
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-same-day-no-observed-anchor",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            reference_unit="C",
            observed_high_c=Decimal("34"),
            observed_high_ref=Decimal("34"),
            observed_high_bucket_c=34,
            latest_observed_temp_c=Decimal("33.6"),
            latest_observed_temp_ref=Decimal("33.6"),
            latest_observed_bucket_c=34,
            hourly_points=[
                HourlyTemperaturePoint(
                    ts_utc=datetime(2026, 4, 2, 0, 15, tzinfo=UTC),
                    temp_c=Decimal("34"),
                ),
                HourlyTemperaturePoint(
                    ts_utc=now,
                    temp_c=Decimal("33.6"),
                ),
            ],
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-no-observed-anchor",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/ng/lagos/DNMM",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("31"),
            predicted_high_ref=Decimal("31"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=2,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }

    assert {"no-token-29", "no-token-37"} <= same_day_no_tokens
    assert not {
        "no-token-30",
        "no-token-31",
        "no-token-32",
        "no-token-33",
        "no-token-34",
        "no-token-35",
        "no-token-36",
    } & same_day_no_tokens


def test_temperature_entry_cycle_same_day_buy_no_keeps_predicted_band_after_observed_reanchor() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 3, 30, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-no-cumulative-band",
        city_key="lagos",
        display_name="Lagos",
        timezone="Africa/Lagos",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-no-cumulative-band",
        event_slug="evt-same-day-no-cumulative-band",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Africa/Lagos",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in range(28, 39)
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-no-cumulative-band",
        city_key="lagos",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={
            30: Decimal("0.15"),
            31: Decimal("0.35"),
            32: Decimal("0.30"),
            33: Decimal("0.20"),
        },
        support_min_c=30,
        support_max_c=33,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-no-cumulative-band",
        city_key="lagos",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-no-cumulative-band",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("31"),
                metadata={"contract_alignment_mode": "city_coordinates_fallback"},
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-same-day-no-cumulative-band",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            reference_unit="C",
            observed_high_c=Decimal("34"),
            observed_high_ref=Decimal("34"),
            observed_high_bucket_c=34,
            latest_observed_temp_c=Decimal("33.6"),
            latest_observed_temp_ref=Decimal("33.6"),
            latest_observed_bucket_c=34,
            hourly_points=[
                HourlyTemperaturePoint(
                    ts_utc=datetime(2026, 4, 2, 0, 15, tzinfo=UTC),
                    temp_c=Decimal("31"),
                ),
                HourlyTemperaturePoint(
                    ts_utc=datetime(2026, 4, 2, 0, 45, tzinfo=UTC),
                    temp_c=Decimal("34"),
                ),
                HourlyTemperaturePoint(
                    ts_utc=now,
                    temp_c=Decimal("33.6"),
                ),
            ],
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-no-cumulative-band",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/ng/lagos/DNMM",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("31"),
            predicted_high_ref=Decimal("31"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=4,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }

    assert {"no-token-28", "no-token-29", "no-token-37", "no-token-38"} <= same_day_no_tokens
    assert not {
        "no-token-30",
        "no-token-31",
        "no-token-32",
        "no-token-33",
        "no-token-34",
        "no-token-35",
        "no-token-36",
    } & same_day_no_tokens


def test_temperature_entry_cycle_same_day_buy_no_preserves_prior_predicted_band() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 13, 19, 30, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-no-prior-band",
        city_key="seoul",
        display_name="Seoul",
        timezone="Asia/Seoul",
        target_date=date(2026, 4, 14),
        event_id="evt-same-day-no-prior-band",
        event_slug="evt-same-day-no-prior-band",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Seoul",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="RKSS",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.02"),
                best_ask=Decimal("0.04"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in range(16, 25)
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-no-prior-band",
        city_key="seoul",
        target_date=date(2026, 4, 14),
        probabilities_by_temp_c={
            18: Decimal("0.60"),
            19: Decimal("0.30"),
            20: Decimal("0.10"),
        },
        support_min_c=18,
        support_max_c=20,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-no-prior-band",
        city_key="seoul",
        target_date=date(2026, 4, 14),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-no-prior-band",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("18"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-same-day-no-prior-band",
            target_date=date(2026, 4, 14),
            fetched_at=now,
            reference_unit="C",
            observed_high_c=Decimal("13"),
            observed_high_ref=Decimal("13"),
            observed_high_bucket_c=13,
            latest_observed_temp_c=Decimal("12.6"),
            latest_observed_temp_ref=Decimal("12.6"),
            latest_observed_bucket_c=13,
            hourly_points=[
                HourlyTemperaturePoint(
                    ts_utc=datetime(2026, 4, 13, 23, 30, tzinfo=UTC),
                    temp_c=Decimal("13"),
                ),
                HourlyTemperaturePoint(
                    ts_utc=now,
                    temp_c=Decimal("12.6"),
                ),
            ],
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-no-prior-band",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/kr/seoul/RKSS",
            target_date=date(2026, 4, 14),
            fetched_at=now,
            predicted_high_c=Decimal("18.333"),
            predicted_high_ref=Decimal("18.333"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )
    prior_anchor = TemperatureSameDayNoAnchorState(
        market_event_id=event.market_event_id,
        city_key=event.city_key,
        timezone=event.timezone,
        target_date=event.target_date,
        reference_unit="C",
        protected_predicted_buckets=(19,),
        anchored_at=datetime(2026, 4, 13, 16, 30, tzinfo=UTC),
        source_name="wunderground.com",
        source_url="https://www.wunderground.com/history/daily/kr/seoul/RKSS",
        forecast_id="official-forecast-old",
        last_seen_predicted_bucket=19,
        last_seen_at=datetime(2026, 4, 13, 16, 30, tzinfo=UTC),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=10,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        same_day_no_anchor_state=prior_anchor,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }

    assert "no-token-20" not in same_day_no_tokens
    assert "no-token-21" not in same_day_no_tokens
    assert {"no-token-22", "no-token-23", "no-token-24"} <= same_day_no_tokens
    assert result.same_day_no_skip_counts["upper_tail_risk_not_cleared"] == 1
    assert result.same_day_no_anchor_state is not None
    assert result.same_day_no_anchor_state.protected_predicted_buckets == (19, 18)


def test_temperature_entry_cycle_same_day_buy_no_uses_raw_fahrenheit_points_for_f_markets() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 20, 0, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-no-f-raw-hourly",
        city_key="san-francisco",
        display_name="San Francisco",
        timezone="America/Los_Angeles",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-no-f-raw-hourly",
        event_slug="evt-same-day-no-f-raw-hourly",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Los_Angeles",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KSFO",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-52-53",
                token_id="yes-token-52-53",
                yes_token_id="yes-token-52-53",
                no_token_id="no-token-52-53",
                condition_id="condition-52-53",
                raw_label="52-53F",
                bucket_label="11C to 12C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("52"),
                upper_bound_ref=Decimal("53"),
                lower_bound_c=Decimal("11"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.05"),
                best_ask=Decimal("0.06"),
                no_best_bid=Decimal("0.92"),
                no_best_ask=Decimal("0.93"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-54-55",
                token_id="yes-token-54-55",
                yes_token_id="yes-token-54-55",
                no_token_id="no-token-54-55",
                condition_id="condition-54-55",
                raw_label="54-55F",
                bucket_label="13C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("54"),
                upper_bound_ref=Decimal("55"),
                lower_bound_c=Decimal("13"),
                upper_bound_c=Decimal("13"),
                best_bid=Decimal("0.06"),
                best_ask=Decimal("0.07"),
                no_best_bid=Decimal("0.91"),
                no_best_ask=Decimal("0.92"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-56-57",
                token_id="yes-token-56-57",
                yes_token_id="yes-token-56-57",
                no_token_id="no-token-56-57",
                condition_id="condition-56-57",
                raw_label="56-57F",
                bucket_label="14C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("56"),
                upper_bound_ref=Decimal("57"),
                lower_bound_c=Decimal("14"),
                upper_bound_c=Decimal("14"),
                best_bid=Decimal("0.07"),
                best_ask=Decimal("0.08"),
                no_best_bid=Decimal("0.90"),
                no_best_ask=Decimal("0.91"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-58-59",
                token_id="yes-token-58-59",
                yes_token_id="yes-token-58-59",
                no_token_id="no-token-58-59",
                condition_id="condition-58-59",
                raw_label="58-59F",
                bucket_label="15C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("58"),
                upper_bound_ref=Decimal("59"),
                lower_bound_c=Decimal("15"),
                upper_bound_c=Decimal("15"),
                best_bid=Decimal("0.08"),
                best_ask=Decimal("0.09"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-60-61",
                token_id="yes-token-60-61",
                yes_token_id="yes-token-60-61",
                no_token_id="no-token-60-61",
                condition_id="condition-60-61",
                raw_label="60-61F",
                bucket_label="16C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("60"),
                upper_bound_ref=Decimal("61"),
                lower_bound_c=Decimal("16"),
                upper_bound_c=Decimal("16"),
                best_bid=Decimal("0.09"),
                best_ask=Decimal("0.10"),
                no_best_bid=Decimal("0.88"),
                no_best_ask=Decimal("0.89"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-62-63",
                token_id="yes-token-62-63",
                yes_token_id="yes-token-62-63",
                no_token_id="no-token-62-63",
                condition_id="condition-62-63",
                raw_label="62-63F",
                bucket_label="17C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("62"),
                upper_bound_ref=Decimal("63"),
                lower_bound_c=Decimal("17"),
                upper_bound_c=Decimal("17"),
                best_bid=Decimal("0.10"),
                best_ask=Decimal("0.11"),
                no_best_bid=Decimal("0.87"),
                no_best_ask=Decimal("0.88"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-64-65",
                token_id="yes-token-64-65",
                yes_token_id="yes-token-64-65",
                no_token_id="no-token-64-65",
                condition_id="condition-64-65",
                raw_label="64-65F",
                bucket_label="18C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("64"),
                upper_bound_ref=Decimal("65"),
                lower_bound_c=Decimal("18"),
                upper_bound_c=Decimal("18"),
                best_bid=Decimal("0.11"),
                best_ask=Decimal("0.12"),
                no_best_bid=Decimal("0.86"),
                no_best_ask=Decimal("0.87"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-no-f-raw-hourly",
        city_key="san-francisco",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={
            13: Decimal("0.10"),
            14: Decimal("0.45"),
            15: Decimal("0.30"),
            16: Decimal("0.15"),
        },
        support_min_c=13,
        support_max_c=16,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-no-f-raw-hourly",
        city_key="san-francisco",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-no-f-raw-hourly",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("14"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-same-day-no-f-raw-hourly",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            reference_unit="F",
            observed_high_c=Decimal("15"),
            observed_high_ref=Decimal("59"),
            observed_high_bucket_c=15,
            latest_observed_temp_c=Decimal("14.444"),
            latest_observed_temp_ref=Decimal("58"),
            latest_observed_bucket_c=15,
            hourly_points=[
                HourlyTemperaturePoint(
                    ts_utc=datetime(2026, 4, 2, 18, 0, tzinfo=UTC),
                    temp_c=Decimal("15"),
                    temp_ref=Decimal("59"),
                    reference_unit="F",
                ),
                HourlyTemperaturePoint(
                    ts_utc=datetime(2026, 4, 2, 19, 0, tzinfo=UTC),
                    temp_c=Decimal("14.444"),
                    temp_ref=Decimal("58"),
                    reference_unit="F",
                ),
            ],
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-no-f-raw-hourly",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/us/ca/san-francisco/KSFO",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("14"),
            predicted_high_ref=Decimal("56"),
            reference_unit="F",
            metadata={"predicted_peak_local_time": "15:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=4,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }

    assert same_day_no_tokens == {"no-token-52-53", "no-token-64-65"}
    assert not {
        "no-token-54-55",
        "no-token-56-57",
        "no-token-58-59",
        "no-token-60-61",
        "no-token-62-63",
    } & same_day_no_tokens


def test_temperature_entry_cycle_same_day_buy_no_blocks_near_observed_bucket_when_forecast_bust_risk() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 28, 18, 3, tzinfo=UTC)
    target_date = date(2026, 4, 28)

    def f_bucket(lower_f: str, upper_f: str) -> TemperatureBucketMarket:
        lower = Decimal(lower_f)
        upper = Decimal(upper_f)
        lower_c = (lower - Decimal("32")) * Decimal("5") / Decimal("9")
        upper_c = (upper - Decimal("32")) * Decimal("5") / Decimal("9")
        return TemperatureBucketMarket(
            bucket_market_id=f"bucket-{lower_f}-{upper_f}",
            token_id=f"yes-token-{lower_f}-{upper_f}",
            yes_token_id=f"yes-token-{lower_f}-{upper_f}",
            no_token_id=f"no-token-{lower_f}-{upper_f}",
            condition_id=f"condition-{lower_f}-{upper_f}",
            raw_label=f"{lower_f}-{upper_f}F",
            bucket_label=f"{lower_f}-{upper_f}F",
            bucket_shape=TemperatureBucketShape.BOUNDED,
            reference_unit="F",
            lower_bound_ref=lower,
            upper_bound_ref=upper,
            lower_bound_c=lower_c,
            upper_bound_c=upper_c,
            best_bid=Decimal("0.02"),
            best_ask=Decimal("0.03"),
            no_best_bid=Decimal("0.95"),
            no_best_ask=Decimal("0.96"),
            tick_size=Decimal("0.01"),
            min_order_size=Decimal("1"),
        )

    event = TemperatureMarketEvent(
        market_event_id="event-dallas-same-day-no-bust-risk",
        city_key="dallas",
        display_name="Dallas",
        timezone="America/Chicago",
        target_date=target_date,
        event_id="evt-dallas-same-day-no-bust-risk",
        event_slug="evt-dallas-same-day-no-bust-risk",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KDAL",
            station_name="Dallas Love Field",
            url="https://www.wunderground.com/history/daily/us/tx/dallas/KDAL",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            f_bucket("82", "83"),
            f_bucket("84", "85"),
            f_bucket("86", "87"),
            f_bucket("88", "89"),
            f_bucket("90", "91"),
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-dallas-same-day-no-bust-risk",
        city_key="dallas",
        target_date=target_date,
        probabilities_by_temp_c={31: Decimal("1")},
        support_min_c=31,
        support_max_c=31,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-dallas-same-day-no-bust-risk",
        city_key="dallas",
        target_date=target_date,
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-dallas-same-day-no-bust-risk",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("31.111"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-dallas-same-day-no-bust-risk",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/us/tx/dallas/KDAL",
            status="success",
            target_date=target_date,
            fetched_at=now,
            reference_unit="F",
            observed_high_c=Decimal("27.222"),
            observed_high_ref=Decimal("81"),
            observed_high_bucket_c=27,
            latest_observed_temp_c=Decimal("27.222"),
            latest_observed_temp_ref=Decimal("81"),
            latest_observed_bucket_c=27,
            latest_observed_at=datetime(2026, 4, 28, 17, 53, tzinfo=UTC),
            hourly_points=[
                HourlyTemperaturePoint(
                    ts_utc=datetime(2026, 4, 28, 16, 53, tzinfo=UTC),
                    temp_c=Decimal("26.667"),
                    temp_ref=Decimal("80"),
                    reference_unit="F",
                ),
                HourlyTemperaturePoint(
                    ts_utc=datetime(2026, 4, 28, 17, 53, tzinfo=UTC),
                    temp_c=Decimal("27.222"),
                    temp_ref=Decimal("81"),
                    reference_unit="F",
                ),
            ],
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-dallas-same-day-no-bust-risk",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/us/tx/dallas/KDAL",
            target_date=target_date,
            fetched_at=now,
            predicted_high_c=Decimal("31.111"),
            predicted_high_ref=Decimal("88"),
            reference_unit="F",
            metadata={
                "predicted_peak_local_time": "15:00",
                "derivation_mode": "daily_high",
                "hourly_high_f": "87",
                "hourly_high_c": "30.556",
            },
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            buy_no_max_entry_price=Decimal("0.96"),
        ),
        risk=TemperatureRiskConfig(order_shares=Decimal("10")),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "same_day_prediction_outside_range_no"
    }

    assert "no-token-82-83" not in same_day_no_tokens


def test_temperature_entry_cycle_breakout_only_skips_same_day_band_buy_no_candidates() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 1, 30, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-breakout-only",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-breakout-only",
        event_slug="evt-same-day-breakout-only",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in (29, 30, 31, 32, 33, 34, 35, 36)
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-breakout-only",
        city_key="london",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={
            31: Decimal("0.10"),
            32: Decimal("0.15"),
            33: Decimal("0.25"),
            34: Decimal("0.20"),
            35: Decimal("0.18"),
            36: Decimal("0.12"),
        },
        support_min_c=31,
        support_max_c=36,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-breakout-only",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-breakout-only",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("35"),
                metadata={"contract_alignment_mode": "city_coordinates_fallback"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-same-day-breakout-only",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("31"),
            observed_high_bucket_c=31,
            latest_observed_temp_c=Decimal("31"),
            latest_observed_bucket_c=31,
            prior_observed_high_bucket_c=30,
            new_high_detected=True,
            new_high_at=now,
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-breakout-only",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("35"),
            predicted_high_ref=Decimal("35"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=2,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
    )

    assert {candidate.token_id for candidate in result.planned_candidates} == {
        "no-token-29",
        "no-token-30",
    }
    assert {
        candidate.decision_reason for candidate in result.planned_candidates
    } == {"official_new_high_invalidated_lower_exact_bucket"}
    assert {intent.token_id for intent in result.execution_intents} == {
        "no-token-29",
        "no-token-30",
    }


def test_temperature_entry_cycle_breakout_only_respects_breakout_enabled_flag() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 1, 30, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-breakout-disabled",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-breakout-disabled",
        event_slug="evt-same-day-breakout-disabled",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in (29, 30, 31, 32, 33, 34, 35, 36)
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-breakout-disabled",
        city_key="london",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={
            31: Decimal("0.10"),
            32: Decimal("0.15"),
            33: Decimal("0.25"),
            34: Decimal("0.20"),
            35: Decimal("0.18"),
            36: Decimal("0.12"),
        },
        support_min_c=31,
        support_max_c=36,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-breakout-disabled",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-breakout-disabled",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("35"),
                metadata={"contract_alignment_mode": "city_coordinates_fallback"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-same-day-breakout-disabled",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("31"),
            observed_high_bucket_c=31,
            latest_observed_temp_c=Decimal("31"),
            latest_observed_bucket_c=31,
            prior_observed_high_bucket_c=30,
            new_high_detected=True,
            new_high_at=now,
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-breakout-disabled",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("35"),
            predicted_high_ref=Decimal("35"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            breakout_enabled=False,
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            pullback_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=2,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
    )

    assert result.planned_candidates == []
    assert result.execution_intents == []


def test_temperature_entry_cycle_breakout_only_ignores_pullback_signal_after_retirement() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 7, 5, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-pullback-breakout",
        city_key="shanghai",
        display_name="Shanghai",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-pullback-breakout",
        event_slug="evt-same-day-pullback-breakout",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in (17, 18, 19, 20, 21)
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-pullback-breakout",
        city_key="shanghai",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={17: Decimal("0.1"), 18: Decimal("0.2"), 19: Decimal("0.7")},
        support_min_c=17,
        support_max_c=19,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-pullback-breakout",
        city_key="shanghai",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-pullback-breakout",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("19"),
                metadata={"contract_alignment_mode": "station_id_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-same-day-pullback-breakout",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("19"),
            observed_high_bucket_c=19,
            latest_observed_temp_c=Decimal("18"),
            latest_observed_bucket_c=18,
            peak_observed_at=datetime(2026, 4, 2, 5, 0, tzinfo=UTC),
            first_pullback_seen=True,
            first_pullback_at=datetime(2026, 4, 2, 6, 30, tzinfo=UTC),
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            pullback_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=2,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("first_pullback",),
    )

    assert result.planned_candidates == []
    assert result.execution_intents == []


def test_temperature_entry_cycle_breakout_only_respects_pullback_enabled_flag() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 7, 5, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-pullback-disabled",
        city_key="shanghai",
        display_name="Shanghai",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-pullback-disabled",
        event_slug="evt-same-day-pullback-disabled",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in (17, 18, 19, 20, 21)
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-pullback-disabled",
        city_key="shanghai",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={17: Decimal("0.1"), 18: Decimal("0.2"), 19: Decimal("0.7")},
        support_min_c=17,
        support_max_c=19,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-pullback-disabled",
        city_key="shanghai",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-pullback-disabled",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("19"),
                metadata={"contract_alignment_mode": "station_id_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-same-day-pullback-disabled",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("19"),
            observed_high_bucket_c=19,
            latest_observed_temp_c=Decimal("18"),
            latest_observed_bucket_c=18,
            peak_observed_at=datetime(2026, 4, 2, 5, 0, tzinfo=UTC),
            first_pullback_seen=True,
            first_pullback_at=datetime(2026, 4, 2, 6, 30, tzinfo=UTC),
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            pullback_enabled=False,
        ),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=2,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("first_pullback",),
    )

    assert result.planned_candidates == []
    assert result.execution_intents == []


def test_temperature_entry_cycle_breakout_only_skips_shanghai_pullback_before_city_gate() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 6, 5, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-pullback-before-3pm",
        city_key="shanghai",
        display_name="Shanghai",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-pullback-before-3pm",
        event_slug="evt-same-day-pullback-before-3pm",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{temp_c}",
                token_id=f"yes-token-{temp_c}",
                yes_token_id=f"yes-token-{temp_c}",
                no_token_id=f"no-token-{temp_c}",
                condition_id=f"condition-{temp_c}",
                raw_label=f"{temp_c}C",
                bucket_label=f"{temp_c}C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal(temp_c),
                upper_bound_c=Decimal(temp_c),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
            for temp_c in (17, 18, 19, 20, 21)
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-pullback-before-3pm",
        city_key="shanghai",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={17: Decimal("0.1"), 18: Decimal("0.2"), 19: Decimal("0.7")},
        support_min_c=17,
        support_max_c=19,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-pullback-before-3pm",
        city_key="shanghai",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-pullback-before-3pm",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("19"),
                metadata={"contract_alignment_mode": "station_id_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-same-day-pullback-before-3pm",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("19"),
            observed_high_bucket_c=19,
            latest_observed_temp_c=Decimal("18"),
            latest_observed_bucket_c=18,
            peak_observed_at=datetime(2026, 4, 2, 5, 0, tzinfo=UTC),
            first_pullback_seen=True,
            first_pullback_at=datetime(2026, 4, 2, 6, 0, tzinfo=UTC),
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=2,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("first_pullback",),
    )

    assert result.planned_candidates == []
    assert result.execution_intents == []


def test_temperature_entry_cycle_allows_same_day_band_buy_no_after_local_three_am() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 2, 30, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-pre4am",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-pre4am",
        event_slug="evt-same-day-pre4am",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-32",
                token_id="yes-token-32",
                yes_token_id="yes-token-32",
                no_token_id="no-token-32",
                condition_id="condition-32",
                raw_label="32C",
                bucket_label="32C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("32"),
                upper_bound_c=Decimal("32"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-pre4am",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-pre4am",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("35"),
                metadata={"contract_alignment_mode": "city_coordinates_fallback"},
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-same-day-pre4am",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("31"),
            latest_observed_temp_c=Decimal("30.6"),
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-pre4am",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("35"),
            predicted_high_ref=Decimal("35"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=TemperatureDistribution(
            distribution_id="dist-same-day-pre4am",
            city_key="london",
            target_date=date(2026, 4, 2),
            probabilities_by_temp_c={32: Decimal("1")},
            support_min_c=32,
            support_max_c=32,
            generated_at=now,
        ),
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert any(
        candidate.candidate_id == "event-same-day-pre4am:no-token-32:same-day-no"
        for candidate in result.planned_candidates
    )


def test_temperature_entry_cycle_respects_configured_buy_no_max_entry_price() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 18, 5, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-no-cap",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-no-cap",
        event_slug="evt-same-day-no-cap",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="EGLC",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-12",
                token_id="yes-token-12",
                yes_token_id="yes-token-12",
                no_token_id="no-token-12",
                condition_id="condition-12",
                raw_label="12C",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.93"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-no-cap",
        city_key="london",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={16: Decimal("1.0")},
        support_min_c=16,
        support_max_c=16,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-no-cap",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-no-cap",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("16"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-no-cap",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("16"),
            predicted_high_ref=Decimal("16"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_max_entry_price=Decimal("0.94")),
        risk=TemperatureRiskConfig(
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert result.planned_candidates == []


def test_temperature_entry_cycle_breakout_uses_dedicated_max_entry_price() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 18, 5, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-breakout-max-entry-price",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-breakout-max-entry-price",
        event_slug="evt-breakout-max-entry-price",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="EGLC",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-12-breakout-cap",
                token_id="yes-token-12-breakout-cap",
                yes_token_id="yes-token-12-breakout-cap",
                no_token_id="no-token-12-breakout-cap",
                condition_id="condition-12-breakout-cap",
                raw_label="12C",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.04"),
                no_best_bid=Decimal("0.95"),
                no_best_ask=Decimal("0.96"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-breakout-max-entry-price",
        city_key="london",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={13: Decimal("1.0")},
        support_min_c=13,
        support_max_c=13,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-breakout-max-entry-price",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-breakout-max-entry-price",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("13"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-breakout-max-entry-price",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("13"),
            observed_high_bucket_c=13,
            latest_observed_temp_c=Decimal("13"),
            latest_observed_bucket_c=13,
            prior_observed_high_bucket_c=12,
            new_high_detected=True,
            new_high_at=now,
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    breakout_allowed = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            buy_no_max_entry_price=Decimal("0.90"),
            breakout_buy_no_max_entry_price=Decimal("0.97"),
        ),
        risk=TemperatureRiskConfig(
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("new_high",),
    )

    breakout_intents = [
        intent
        for intent in breakout_allowed.execution_intents
        if intent.reason == "buy_no_same_day_new_high_breakout_entry"
    ]
    assert len(breakout_intents) == 1
    assert breakout_intents[0].price == Decimal("0.97")

    breakout_blocked = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            buy_no_max_entry_price=Decimal("0.99"),
            breakout_buy_no_max_entry_price=Decimal("0.96"),
        ),
        risk=TemperatureRiskConfig(
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("new_high",),
    )

    assert all(
        candidate.decision_reason != "official_new_high_invalidated_lower_exact_bucket"
        for candidate in breakout_blocked.planned_candidates
    )
    assert all(
        intent.reason != "buy_no_same_day_new_high_breakout_entry"
        for intent in breakout_blocked.execution_intents
    )


def test_temperature_entry_cycle_uses_second_no_ask_for_breakout_entry_assumption() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 18, 5, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-breakout-second-ask",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-breakout-second-ask",
        event_slug="evt-breakout-second-ask",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="EGLC",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-12-breakout-second-ask",
                token_id="yes-token-12-breakout-second-ask",
                yes_token_id="yes-token-12-breakout-second-ask",
                no_token_id="no-token-12-breakout-second-ask",
                condition_id="condition-12-breakout-second-ask",
                raw_label="12C",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.04"),
                no_best_bid=Decimal("0.95"),
                no_best_ask=Decimal("0.96"),
                no_ask_levels=(
                    PriceLevel(price=Decimal("0.96"), quantity=Decimal("3")),
                    PriceLevel(price=Decimal("0.98"), quantity=Decimal("12")),
                ),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-breakout-second-ask",
        city_key="london",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={13: Decimal("1.0")},
        support_min_c=13,
        support_max_c=13,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-breakout-second-ask",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-breakout-second-ask",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("13"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-breakout-second-ask",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            observed_high_c=Decimal("13"),
            observed_high_bucket_c=13,
            latest_observed_temp_c=Decimal("13"),
            latest_observed_bucket_c=13,
            prior_observed_high_bucket_c=12,
            new_high_detected=True,
            new_high_at=now,
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            buy_no_max_entry_price=Decimal("0.90"),
            breakout_buy_no_max_entry_price=Decimal("0.99"),
        ),
        risk=TemperatureRiskConfig(
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("new_high",),
    )

    breakout_intents = [
        intent
        for intent in result.execution_intents
        if intent.reason == "buy_no_same_day_new_high_breakout_entry"
    ]
    assert len(breakout_intents) == 1
    assert breakout_intents[0].price == Decimal("0.98")


def test_temperature_entry_cycle_respects_configured_buy_no_min_entry_price() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 18, 5, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-no-floor",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-no-floor",
        event_slug="evt-same-day-no-floor",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="EGLC",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-12-floor",
                token_id="yes-token-12-floor",
                yes_token_id="yes-token-12-floor",
                no_token_id="no-token-12-floor",
                condition_id="condition-12-floor",
                raw_label="12C",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.40"),
                best_ask=Decimal("0.41"),
                no_best_bid=Decimal("0.58"),
                no_best_ask=Decimal("0.59"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-no-floor",
        city_key="london",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={16: Decimal("1.0")},
        support_min_c=16,
        support_max_c=16,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-no-floor",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-no-floor",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("16"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-no-floor",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("16"),
            predicted_high_ref=Decimal("16"),
            reference_unit="C",
            metadata={"predicted_peak_local_time": "05:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            buy_no_min_entry_price=Decimal("0.60"),
            buy_no_max_entry_price=Decimal("0.94"),
        ),
        risk=TemperatureRiskConfig(
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert result.planned_candidates == []


def test_temperature_entry_cycle_builds_same_day_band_buy_no_candidates_by_bucket_distance_for_fahrenheit_market() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 20, 0, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-no-f",
        city_key="san-francisco",
        display_name="San Francisco",
        timezone="America/Los_Angeles",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-no-f",
        event_slug="evt-same-day-no-f",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Los_Angeles",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KSFO",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-44-45",
                token_id="yes-token-44-45",
                yes_token_id="yes-token-44-45",
                no_token_id="no-token-44-45",
                condition_id="condition-44-45",
                raw_label="Will the highest temperature in San Francisco be between 44-45°F on April 2?",
                bucket_label="6C to 7C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("44"),
                upper_bound_ref=Decimal("45"),
                lower_bound_c=Decimal("6"),
                upper_bound_c=Decimal("7"),
                best_bid=Decimal("0.05"),
                best_ask=Decimal("0.06"),
                no_best_bid=Decimal("0.92"),
                no_best_ask=Decimal("0.93"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-46-47",
                token_id="yes-token-46-47",
                yes_token_id="yes-token-46-47",
                no_token_id="no-token-46-47",
                condition_id="condition-46-47",
                raw_label="Will the highest temperature in San Francisco be between 46-47°F on April 2?",
                bucket_label="8C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("46"),
                upper_bound_ref=Decimal("47"),
                lower_bound_c=Decimal("8"),
                upper_bound_c=Decimal("8"),
                best_bid=Decimal("0.06"),
                best_ask=Decimal("0.07"),
                no_best_bid=Decimal("0.91"),
                no_best_ask=Decimal("0.92"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-48-49",
                token_id="yes-token-48-49",
                yes_token_id="yes-token-48-49",
                no_token_id="no-token-48-49",
                condition_id="condition-48-49",
                raw_label="Will the highest temperature in San Francisco be between 48-49°F on April 2?",
                bucket_label="9C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("48"),
                upper_bound_ref=Decimal("49"),
                lower_bound_c=Decimal("9"),
                upper_bound_c=Decimal("9"),
                best_bid=Decimal("0.07"),
                best_ask=Decimal("0.08"),
                no_best_bid=Decimal("0.90"),
                no_best_ask=Decimal("0.91"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-50-51",
                token_id="yes-token-50-51",
                yes_token_id="yes-token-50-51",
                no_token_id="no-token-50-51",
                condition_id="condition-50-51",
                raw_label="Will the highest temperature in San Francisco be between 50-51°F on April 2?",
                bucket_label="10C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("50"),
                upper_bound_ref=Decimal("51"),
                lower_bound_c=Decimal("10"),
                upper_bound_c=Decimal("10"),
                best_bid=Decimal("0.12"),
                best_ask=Decimal("0.13"),
                no_best_bid=Decimal("0.85"),
                no_best_ask=Decimal("0.86"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-52-53",
                token_id="yes-token-52-53",
                yes_token_id="yes-token-52-53",
                no_token_id="no-token-52-53",
                condition_id="condition-52-53",
                raw_label="Will the highest temperature in San Francisco be between 52-53°F on April 2?",
                bucket_label="11C to 12C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("52"),
                upper_bound_ref=Decimal("53"),
                lower_bound_c=Decimal("11"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.08"),
                best_ask=Decimal("0.09"),
                no_best_bid=Decimal("0.89"),
                no_best_ask=Decimal("0.90"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-54-55",
                token_id="yes-token-54-55",
                yes_token_id="yes-token-54-55",
                no_token_id="no-token-54-55",
                condition_id="condition-54-55",
                raw_label="Will the highest temperature in San Francisco be between 54-55°F on April 2?",
                bucket_label="13C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("54"),
                upper_bound_ref=Decimal("55"),
                lower_bound_c=Decimal("13"),
                upper_bound_c=Decimal("13"),
                best_bid=Decimal("0.07"),
                best_ask=Decimal("0.08"),
                no_best_bid=Decimal("0.90"),
                no_best_ask=Decimal("0.91"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-56-57",
                token_id="yes-token-56-57",
                yes_token_id="yes-token-56-57",
                no_token_id="no-token-56-57",
                condition_id="condition-56-57",
                raw_label="Will the highest temperature in San Francisco be between 56-57°F on April 2?",
                bucket_label="14C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("56"),
                upper_bound_ref=Decimal("57"),
                lower_bound_c=Decimal("14"),
                upper_bound_c=Decimal("14"),
                best_bid=Decimal("0.06"),
                best_ask=Decimal("0.07"),
                no_best_bid=Decimal("0.91"),
                no_best_ask=Decimal("0.92"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-no-f",
        city_key="san-francisco",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={
            8: Decimal("0.05"),
            9: Decimal("0.10"),
            10: Decimal("0.35"),
            11: Decimal("0.25"),
            12: Decimal("0.15"),
            13: Decimal("0.05"),
            14: Decimal("0.05"),
        },
        support_min_c=8,
        support_max_c=14,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-no-f",
        city_key="san-francisco",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-no-f",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("10"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_observation=_tail_cooling_observation(
            observation_id="obs-same-day-no-f",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            reference_unit="F",
            observed_high_c=Decimal("8.333"),
            observed_high_ref=Decimal("47"),
            observed_high_bucket_c=8,
            latest_observed_temp_c=Decimal("7.778"),
            latest_observed_temp_ref=Decimal("46"),
            latest_observed_bucket_c=8,
        ),
        official_forecast=OfficialForecastSnapshot(
            forecast_id="official-forecast-same-day-no-f",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/us/ca/san-francisco/KSFO",
            target_date=date(2026, 4, 2),
            fetched_at=now,
            predicted_high_c=Decimal("10"),
            predicted_high_ref=Decimal("50"),
            reference_unit="F",
            metadata={"predicted_peak_local_time": "15:00"},
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=10,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    same_day_no_tokens = {
        envelope.candidate.token_id
        for envelope in result.candidate_envelopes
        if envelope.candidate.decision_reason == "same_day_prediction_outside_range_no"
    }
    assert "no-token-44-45" in same_day_no_tokens
    assert "no-token-46-47" in same_day_no_tokens
    assert "no-token-54-55" not in same_day_no_tokens
    assert "no-token-56-57" in same_day_no_tokens
    assert "no-token-48-49" not in same_day_no_tokens
    assert "no-token-50-51" not in same_day_no_tokens
    assert "no-token-52-53" not in same_day_no_tokens
    assert result.same_day_no_skip_counts["upper_tail_risk_not_cleared"] == 1


def test_temperature_entry_cycle_requires_official_same_day_forecast_for_buy_no() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 2, 18, 5, tzinfo=UTC)
    event = TemperatureMarketEvent(
        market_event_id="event-same-day-no-missing-official",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 2),
        event_id="evt-same-day-no-missing-official",
        event_slug="evt-same-day-no-missing-official",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="EGLC",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-12",
                token_id="yes-token-12",
                yes_token_id="yes-token-12",
                no_token_id="no-token-12",
                condition_id="condition-12",
                raw_label="12C",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.03"),
                best_ask=Decimal("0.05"),
                no_best_bid=Decimal("0.94"),
                no_best_ask=Decimal("0.95"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )
    distribution = TemperatureDistribution(
        distribution_id="dist-same-day-no-missing-official",
        city_key="london",
        target_date=date(2026, 4, 2),
        probabilities_by_temp_c={16: Decimal("1.0")},
        support_min_c=16,
        support_max_c=16,
        generated_at=now,
    )
    forecast_snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-same-day-no-missing-official",
        city_key="london",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-same-day-no-missing-official",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("16"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )

    result = service.evaluate_event(
        event=event,
        distribution=distribution,
        forecast_snapshot=forecast_snapshot,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert not any(candidate.side == "buy_no" for candidate in result.planned_candidates)


def _fahrenheit_to_c(value_f: str) -> Decimal:
    return ((Decimal(value_f) - Decimal("32")) * Decimal("5") / Decimal("9")).quantize(
        Decimal("0.001")
    )


def _bounded_fahrenheit_event(
    *,
    market_event_id: str,
    event_slug: str,
    bucket_ranges: tuple[tuple[str, str], ...],
) -> TemperatureMarketEvent:
    buckets: list[TemperatureBucketMarket] = []
    for index, (lower_ref, upper_ref) in enumerate(bucket_ranges, start=1):
        lower_c = _fahrenheit_to_c(lower_ref)
        upper_c = _fahrenheit_to_c(upper_ref)
        yes_best_ask = Decimal("0.08") + (Decimal(index - 1) * Decimal("0.02"))
        no_best_ask = Decimal("0.90") - (Decimal(index - 1) * Decimal("0.02"))
        buckets.append(
            TemperatureBucketMarket(
                bucket_market_id=f"bucket-{lower_ref}-{upper_ref}",
                token_id=f"yes-token-{lower_ref}-{upper_ref}",
                yes_token_id=f"yes-token-{lower_ref}-{upper_ref}",
                no_token_id=f"no-token-{lower_ref}-{upper_ref}",
                condition_id=f"condition-{lower_ref}-{upper_ref}",
                raw_label=(
                    "Will the highest temperature in San Francisco be "
                    f"between {lower_ref}-{upper_ref}°F on April 1?"
                ),
                bucket_label=f"{lower_ref}-{upper_ref}F",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal(lower_ref),
                upper_bound_ref=Decimal(upper_ref),
                lower_bound_c=lower_c,
                upper_bound_c=upper_c,
                best_bid=max(Decimal("0.01"), yes_best_ask - Decimal("0.01")),
                best_ask=yes_best_ask,
                no_best_bid=max(Decimal("0.01"), no_best_ask - Decimal("0.01")),
                no_best_ask=no_best_ask,
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        )
    return TemperatureMarketEvent(
        market_event_id=market_event_id,
        city_key="San Francisco",
        display_name="San Francisco",
        timezone="America/Los_Angeles",
        target_date=date(2026, 4, 1),
        event_id=event_slug,
        event_slug=event_slug,
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Los_Angeles",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KSFO",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=buckets,
    )


def _sf_dual_bucket_event() -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id="event-sf-dual-bucket",
        city_key="San Francisco",
        display_name="San Francisco",
        timezone="America/Los_Angeles",
        target_date=date(2026, 4, 1),
        event_id="evt-sf-dual-bucket",
        event_slug="evt-sf-dual-bucket",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Los_Angeles",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KSFO",
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-54-55",
                token_id="yes-token-54-55",
                yes_token_id="yes-token-54-55",
                no_token_id="no-token-54-55",
                condition_id="condition-54-55",
                raw_label="Will the highest temperature in San Francisco be between 54-55°F on April 1?",
                bucket_label="12C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("54"),
                upper_bound_ref=Decimal("55"),
                lower_bound_c=Decimal("12"),
                upper_bound_c=Decimal("12"),
                best_bid=Decimal("0.05"),
                best_ask=Decimal("0.06"),
                no_best_bid=Decimal("0.92"),
                no_best_ask=Decimal("0.93"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-56-57",
                token_id="yes-token-56-57",
                yes_token_id="yes-token-56-57",
                no_token_id="no-token-56-57",
                condition_id="condition-56-57",
                raw_label="Will the highest temperature in San Francisco be between 56-57°F on April 1?",
                bucket_label="13C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("56"),
                upper_bound_ref=Decimal("57"),
                lower_bound_c=Decimal("13"),
                upper_bound_c=Decimal("13"),
                best_bid=Decimal("0.10"),
                best_ask=Decimal("0.11"),
                no_best_bid=Decimal("0.88"),
                no_best_ask=Decimal("0.89"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-58-59",
                token_id="yes-token-58-59",
                yes_token_id="yes-token-58-59",
                no_token_id="no-token-58-59",
                condition_id="condition-58-59",
                raw_label="Will the highest temperature in San Francisco be between 58-59°F on April 1?",
                bucket_label="14C to 15C",
                bucket_shape=TemperatureBucketShape.BOUNDED,
                reference_unit="F",
                lower_bound_ref=Decimal("58"),
                upper_bound_ref=Decimal("59"),
                lower_bound_c=Decimal("14"),
                upper_bound_c=Decimal("15"),
                best_bid=Decimal("0.12"),
                best_ask=Decimal("0.14"),
                no_best_bid=Decimal("0.86"),
                no_best_ask=Decimal("0.88"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
            TemperatureBucketMarket(
                bucket_market_id="bucket-60-plus",
                token_id="yes-token-60-plus",
                yes_token_id="yes-token-60-plus",
                no_token_id="no-token-60-plus",
                condition_id="condition-60-plus",
                raw_label="Will the highest temperature in San Francisco be 60°F or higher on April 1?",
                bucket_label="15C or higher",
                bucket_shape=TemperatureBucketShape.OPEN_HIGH,
                reference_unit="F",
                lower_bound_ref=Decimal("60"),
                upper_bound_ref=None,
                lower_bound_c=Decimal("15"),
                upper_bound_c=None,
                best_bid=Decimal("0.16"),
                best_ask=Decimal("0.18"),
                no_best_bid=Decimal("0.82"),
                no_best_ask=Decimal("0.84"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            ),
        ],
    )


def _sf_dual_bucket_distribution(now: datetime) -> TemperatureDistribution:
    return TemperatureDistribution(
        distribution_id="dist-sf-dual-bucket",
        city_key="San Francisco",
        target_date=date(2026, 4, 1),
        probabilities_by_temp_c={
            12: Decimal("0.1"),
            13: Decimal("0.4"),
            14: Decimal("0.3"),
            15: Decimal("0.2"),
        },
        support_min_c=12,
        support_max_c=15,
        generated_at=now,
    )


def _sf_dual_bucket_snapshot(
    now: datetime,
    *,
    observed_high_ref: str,
    latest_ref: str,
    first_pullback_seen: bool = False,
    first_pullback_at: datetime | None = None,
) -> ForecastSnapshot:
    observed_high_c = _fahrenheit_to_c(observed_high_ref)
    latest_observed_c = _fahrenheit_to_c(latest_ref)
    return ForecastSnapshot(
        forecast_snapshot_id="forecast-sf-dual-bucket",
        city_key="San Francisco",
        target_date=date(2026, 4, 1),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-sf-dual-bucket",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=now,
                fetched_at=now,
                high_c=Decimal("15"),
                metadata={"contract_alignment_mode": "station_name_aligned"},
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-sf-dual-bucket",
            source_name="wunderground.com",
            status="success",
            target_date=date(2026, 4, 1),
            fetched_at=now,
            reference_unit="F",
            observed_high_c=observed_high_c,
            observed_high_ref=Decimal(observed_high_ref),
            observed_high_bucket_c=14,
            latest_observed_temp_c=latest_observed_c,
            latest_observed_temp_ref=Decimal(latest_ref),
            latest_observed_bucket_c=13 if Decimal(latest_ref) < Decimal(observed_high_ref) else 14,
            first_pullback_seen=first_pullback_seen,
            first_pullback_at=first_pullback_at,
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0.5"),
    )


def test_temperature_entry_cycle_does_not_invalidate_fahrenheit_dual_bucket_at_upper_bound() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 1, 22, 10, tzinfo=UTC)

    result = service.evaluate_event(
        event=_sf_dual_bucket_event(),
        distribution=_sf_dual_bucket_distribution(now),
        forecast_snapshot=_sf_dual_bucket_snapshot(
            now,
            observed_high_ref="57",
            latest_ref="57",
        ),
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=4,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("new_high",),
    )

    planned_token_ids = {candidate.token_id for candidate in result.planned_candidates}
    assert "no-token-54-55" in planned_token_ids
    assert "no-token-56-57" not in planned_token_ids


def test_temperature_entry_cycle_invalidates_fahrenheit_dual_bucket_after_true_breakout() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 1, 23, 10, tzinfo=UTC)

    result = service.evaluate_event(
        event=_sf_dual_bucket_event(),
        distribution=_sf_dual_bucket_distribution(now),
        forecast_snapshot=_sf_dual_bucket_snapshot(
            now,
            observed_high_ref="58",
            latest_ref="58",
        ),
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=4,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("new_high",),
    )

    breakout_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "official_new_high_invalidated_lower_exact_bucket"
    }
    assert breakout_tokens == {"no-token-54-55", "no-token-56-57"}


def test_temperature_entry_cycle_breakout_avoids_current_fahrenheit_49_50_bucket() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 1, 21, 10, tzinfo=UTC)

    result = service.evaluate_event(
        event=_bounded_fahrenheit_event(
            market_event_id="event-breakout-f-49-50",
            event_slug="evt-breakout-f-49-50",
            bucket_ranges=(("45", "46"), ("47", "48"), ("49", "50"), ("51", "52")),
        ),
        distribution=_sf_dual_bucket_distribution(now),
        forecast_snapshot=_sf_dual_bucket_snapshot(
            now,
            observed_high_ref="50",
            latest_ref="50",
        ),
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=4,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("new_high",),
    )

    breakout_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "official_new_high_invalidated_lower_exact_bucket"
    }
    assert breakout_tokens == {"no-token-45-46", "no-token-47-48"}


def test_temperature_entry_cycle_breakout_avoids_current_fahrenheit_50_51_bucket() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 1, 21, 10, tzinfo=UTC)

    result = service.evaluate_event(
        event=_bounded_fahrenheit_event(
            market_event_id="event-breakout-f-50-51",
            event_slug="evt-breakout-f-50-51",
            bucket_ranges=(("46", "47"), ("48", "49"), ("50", "51"), ("52", "53")),
        ),
        distribution=_sf_dual_bucket_distribution(now),
        forecast_snapshot=_sf_dual_bucket_snapshot(
            now,
            observed_high_ref="50",
            latest_ref="50",
        ),
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True),
        risk=TemperatureRiskConfig(
            breakout_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=4,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("new_high",),
    )

    breakout_tokens = {
        candidate.token_id
        for candidate in result.planned_candidates
        if candidate.decision_reason == "official_new_high_invalidated_lower_exact_bucket"
    }
    assert breakout_tokens == {"no-token-46-47", "no-token-48-49"}


def test_temperature_entry_cycle_ignores_pullback_signal_for_fahrenheit_markets_after_retirement() -> None:
    service = TemperatureEntryCycleService()
    now = datetime(2026, 4, 1, 22, 10, tzinfo=UTC)

    result = service.evaluate_event(
        event=_sf_dual_bucket_event(),
        distribution=_sf_dual_bucket_distribution(now),
        forecast_snapshot=_sf_dual_bucket_snapshot(
            now,
            observed_high_ref="57",
            latest_ref="56",
            first_pullback_seen=True,
            first_pullback_at=datetime(2026, 4, 1, 22, 0, tzinfo=UTC),
        ),
        allow_buy_yes=False,
        exposure=TemperatureExposureSnapshot(),
        kill_switch=TemperatureKillSwitchState(),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(buy_no=True, pullback_enabled=True),
        risk=TemperatureRiskConfig(
            breakout_order_shares=Decimal("10"),
            pullback_order_shares=Decimal("10"),
            max_order_notional_usd=Decimal("100"),
            max_bucket_notional_usd=Decimal("500"),
            max_event_notional_usd=Decimal("500"),
            max_city_day_notional_usd=Decimal("500"),
            max_global_notional_usd=Decimal("500"),
            max_buckets_per_event=4,
        ),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
        breakout_only=True,
        breakout_signal_types=("first_pullback",),
    )

    assert result.planned_candidates == []
    assert result.execution_intents == []


def test_same_day_buy_no_forecast_window_opens_two_hours_before_predicted_peak() -> None:
    event = _event().model_copy(
        update={
            "city_key": "nyc",
            "display_name": "New York, New York, United States",
            "timezone": "America/New_York",
        }
    )
    forecast_snapshot = _forecast_snapshot().model_copy(
        update={
            "official_forecast": OfficialForecastSnapshot(
                forecast_id="official-forecast-peak",
                source_name="wunderground.com",
                target_date=event.target_date,
                fetched_at=datetime(2026, 4, 1, 5, 0, tzinfo=UTC),
                predicted_high_c=Decimal("21"),
                metadata={"predicted_peak_local_time": "05:00"},
            )
        }
    )

    assert (
        _same_day_buy_no_forecast_window_open(
            event=event,
            forecast_snapshot=forecast_snapshot,
            now=datetime(2026, 4, 1, 6, 30, tzinfo=UTC),
        )
        is False
    )
    assert _same_day_buy_no_forecast_window_open(
        event=event,
        forecast_snapshot=forecast_snapshot.model_copy(
            update={
                "official_forecast": forecast_snapshot.official_forecast.model_copy(
                    update={"metadata": {"predicted_peak_local_time": "04:00"}}
                )
            }
        ),
        now=datetime(2026, 4, 1, 6, 30, tzinfo=UTC),
    )
