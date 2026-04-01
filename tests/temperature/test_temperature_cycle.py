from datetime import UTC, date, datetime
from decimal import Decimal

from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    ProviderForecast,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureCityProfile,
    TemperatureDistribution,
    TemperatureMarketEvent,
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
        risk=TemperatureRiskConfig(),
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
        risk=TemperatureRiskConfig(),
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
        risk=TemperatureRiskConfig(),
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
        risk=TemperatureRiskConfig(),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        now=now,
    )

    assert result.alpha_result is not None
    assert result.alpha_result.alpha_status is TemperatureAlphaStatus.ALPHA_ACTIVE
    assert result.alpha_result.corrected_distribution.probabilities_by_temp_c != distribution.probabilities_by_temp_c
    fair_value_by_token = {fair_value.token_id: fair_value for fair_value in result.fair_values}
    assert fair_value_by_token["token-20"].bucket_probability > Decimal("0.25")
