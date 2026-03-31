from datetime import UTC, date, datetime, timedelta

import pytest

from pm_path_arb.common.errors import ConfigurationError, ExternalApiUnavailableError
from pm_path_arb.temperature.forecast import ForecastProviderRegistry, ForecastRequest, assess_forecast_freshness
from pm_path_arb.temperature.forecast.providers import (
    IconForecastProvider,
    NoaaGfsForecastProvider,
    OpenMeteoForecastProvider,
)


def test_forecast_provider_registry_tracks_primary_provider_ids() -> None:
    registry = ForecastProviderRegistry(
        [OpenMeteoForecastProvider(), NoaaGfsForecastProvider(), IconForecastProvider()]
    )

    assert registry.all_ids() == ["icon", "noaa_gfs", "open_meteo"]
    assert [provider.provider_id for provider in registry.primary_providers()] == [
        "open_meteo",
        "noaa_gfs",
        "icon",
    ]


def test_forecast_provider_registry_rejects_duplicate_ids() -> None:
    registry = ForecastProviderRegistry()
    registry.register(OpenMeteoForecastProvider())

    with pytest.raises(ConfigurationError):
        registry.register(OpenMeteoForecastProvider())


def test_assess_forecast_freshness_uses_phase_one_thresholds() -> None:
    pricing_time = datetime.now(UTC)

    fresh = assess_forecast_freshness(
        pricing_time=pricing_time,
        provider_timestamp=pricing_time - timedelta(minutes=45),
        soft_staleness_minutes=90,
        max_staleness_minutes=180,
    )
    degraded = assess_forecast_freshness(
        pricing_time=pricing_time,
        provider_timestamp=pricing_time - timedelta(minutes=120),
        soft_staleness_minutes=90,
        max_staleness_minutes=180,
    )
    stale = assess_forecast_freshness(
        pricing_time=pricing_time,
        provider_timestamp=pricing_time - timedelta(minutes=240),
        soft_staleness_minutes=90,
        max_staleness_minutes=180,
    )

    assert str(fresh.multiplier) == "1.00"
    assert str(degraded.multiplier) == "0.75"
    assert stale.excluded is True


def test_forecast_provider_stubs_fail_closed_until_real_adapters_exist() -> None:
    provider = OpenMeteoForecastProvider()
    request = ForecastRequest(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
    )

    with pytest.raises(ExternalApiUnavailableError):
        provider.fetch(request)
