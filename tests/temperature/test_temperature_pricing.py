from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from pm_path_arb.common.errors import ForecastQuorumError
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
)
from pm_path_arb.temperature.forecast import TemperatureEnsembleService
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket
from pm_path_arb.temperature.pricing import (
    BucketPricingContext,
    TemperatureFairValueService,
    bucket_probability,
    estimate_fee_cost,
)
from pm_path_arb.temperature.types import ProviderKind, ProviderStatus, TemperatureBucketShape


def _provider(
    provider_id: str,
    high_c: str,
    *,
    age_minutes: int = 30,
    hourly_high_c: str | None = None,
) -> ProviderForecast:
    now = datetime.now(UTC)
    hourly_points = []
    if hourly_high_c is not None:
        hourly_points = [
            HourlyTemperaturePoint(ts_utc=now, temp_c=Decimal(hourly_high_c)),
        ]
    return ProviderForecast(
        provider_forecast_id=f"{provider_id}-1",
        provider_id=provider_id,
        provider_kind=ProviderKind.PRIMARY,
        provider_name=provider_id,
        status=ProviderStatus.SUCCESS,
        provider_timestamp=now - timedelta(minutes=age_minutes),
        fetched_at=now,
        high_c=Decimal(high_c),
        hourly_points=hourly_points,
    )


def test_temperature_ensemble_service_builds_distribution_and_family_dilution() -> None:
    service = TemperatureEnsembleService()
    config = TemperatureForecastConfig(
        providers=["open_meteo", "openweather", "noaa_gfs", "icon"],
        min_quorum=3,
        soft_staleness_minutes=90,
        max_staleness_minutes=180,
        max_disagreement_c=Decimal("2.5"),
    )
    built_at = datetime.now(UTC)

    result = service.build(
        city_key="london",
        target_date=date(2026, 4, 1),
        providers=[
            _provider("open_meteo", "20"),
            _provider("openweather", "20"),
            _provider("noaa_gfs", "21"),
            _provider("icon", "22"),
        ],
        config=config,
        built_at=built_at,
    )

    assert result.forecast_snapshot.freshness_ok is True
    assert result.distribution.city_key == "london"
    assert abs(sum(result.distribution.probabilities_by_temp_c.values(), start=Decimal("0")) - Decimal("1")) < Decimal("0.000001")
    assert result.provider_weights["open_meteo"] < result.provider_weights["noaa_gfs"]
    assert result.provider_weights["openweather"] < result.provider_weights["noaa_gfs"]
    assert result.disagreement_score_c == Decimal("2")


def test_temperature_ensemble_service_uses_hourly_high_and_stale_penalty_flags() -> None:
    service = TemperatureEnsembleService()
    config = TemperatureForecastConfig(
        providers=["open_meteo", "noaa_gfs", "icon"],
        min_quorum=3,
        soft_staleness_minutes=90,
        max_staleness_minutes=180,
        max_disagreement_c=Decimal("2.5"),
    )
    result = service.build(
        city_key="shanghai",
        target_date=date(2026, 4, 1),
        providers=[
            _provider("open_meteo", "25", hourly_high_c="27"),
            _provider("noaa_gfs", "26", age_minutes=120),
            _provider("icon", "27"),
        ],
        config=config,
        built_at=datetime.now(UTC),
    )

    assert result.degraded_freshness is True
    weighted = {item.provider_id: item for item in result.weighted_primary_providers}
    assert weighted["open_meteo"].mu_c == Decimal("27")
    assert "noaa_gfs" in result.degraded_provider_ids


def test_temperature_ensemble_service_requires_quorum_after_stale_exclusion() -> None:
    service = TemperatureEnsembleService()
    config = TemperatureForecastConfig(
        providers=["open_meteo", "noaa_gfs", "icon"],
        min_quorum=3,
        soft_staleness_minutes=90,
        max_staleness_minutes=180,
        max_disagreement_c=Decimal("2.5"),
    )

    with pytest.raises(ForecastQuorumError):
        service.build(
            city_key="shanghai",
            target_date=date(2026, 4, 1),
            providers=[
                _provider("open_meteo", "25", age_minutes=300),
                _provider("noaa_gfs", "26"),
                _provider("icon", "27"),
            ],
            config=config,
            built_at=datetime.now(UTC),
        )


def test_estimate_fee_cost_uses_polymarket_weather_formula() -> None:
    assert estimate_fee_cost(
        Decimal("0.50"),
        fee_rate_bps=Decimal("500"),
    ) == Decimal("0.012500")
    assert estimate_fee_cost(
        Decimal("0.80"),
        fee_rate_bps=Decimal("500"),
    ) == Decimal("0.008000")


def test_bucket_probability_maps_across_supported_bucket_shapes() -> None:
    service = TemperatureEnsembleService()
    config = TemperatureForecastConfig(
        providers=["open_meteo", "noaa_gfs", "icon"],
        min_quorum=3,
        soft_staleness_minutes=90,
        max_staleness_minutes=180,
        max_disagreement_c=Decimal("2.5"),
    )
    result = service.build(
        city_key="london",
        target_date=date(2026, 4, 1),
        providers=[
            _provider("open_meteo", "21"),
            _provider("noaa_gfs", "21"),
            _provider("icon", "21"),
        ],
        config=config,
        built_at=datetime.now(UTC),
    )
    distribution = result.distribution

    exact = TemperatureBucketMarket(
        bucket_market_id="bucket-1",
        token_id="token-1",
        condition_id="cond-1",
        raw_label="21C",
        bucket_label="21C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("21"),
        upper_bound_c=Decimal("21"),
        best_bid=Decimal("0.20"),
        best_ask=Decimal("0.22"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    )
    bounded = exact.model_copy(
        update={
            "bucket_market_id": "bucket-2",
            "token_id": "token-2",
            "bucket_shape": TemperatureBucketShape.BOUNDED,
            "raw_label": "20C to 22C",
            "bucket_label": "20C to 22C",
            "lower_bound_c": Decimal("20"),
            "upper_bound_c": Decimal("22"),
        }
    )
    open_high = exact.model_copy(
        update={
            "bucket_market_id": "bucket-3",
            "token_id": "token-3",
            "bucket_shape": TemperatureBucketShape.OPEN_HIGH,
            "raw_label": "21C or higher",
            "bucket_label": "21C or higher",
            "upper_bound_c": None,
        }
    )

    exact_probability = bucket_probability(distribution, exact)
    bounded_probability = bucket_probability(distribution, bounded)
    open_high_probability = bucket_probability(distribution, open_high)

    assert exact_probability > Decimal("0")
    assert bounded_probability >= exact_probability
    assert open_high_probability >= exact_probability


def test_temperature_fair_value_service_computes_entry_and_exit_targets() -> None:
    ensemble = TemperatureEnsembleService().build(
        city_key="new-york",
        target_date=date(2026, 4, 1),
        providers=[
            _provider("open_meteo", "24"),
            _provider("noaa_gfs", "24"),
            _provider("icon", "24"),
        ],
        config=TemperatureForecastConfig(
            providers=["open_meteo", "noaa_gfs", "icon"],
            min_quorum=3,
        ),
        built_at=datetime.now(UTC),
    )
    bucket = TemperatureBucketMarket(
        bucket_market_id="bucket-1",
        token_id="token-1",
        condition_id="cond-1",
        raw_label="24C",
        bucket_label="24C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("24"),
        upper_bound_c=Decimal("24"),
        best_bid=Decimal("0.12"),
        best_ask=Decimal("0.14"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    )
    fair_value = TemperatureFairValueService().price_bucket(
        bucket=bucket,
        distribution=ensemble.distribution,
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        context=BucketPricingContext(
            degraded_freshness=ensemble.degraded_freshness,
            provider_ids=tuple(ensemble.included_provider_ids),
            fee_rate_bps=Decimal("500"),
        ),
    )

    assert fair_value.fair_value == fair_value.bucket_probability
    assert fair_value.entry_price_target >= Decimal("0")
    assert fair_value.exit_price_target >= fair_value.entry_price_target
    assert fair_value.explanation.fee_cost == Decimal("0")
    assert fair_value.explanation.provider_ids == ["icon", "noaa_gfs", "open_meteo"]
