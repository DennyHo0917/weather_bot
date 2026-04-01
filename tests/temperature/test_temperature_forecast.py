from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from pm_path_arb.common.errors import ConfigurationError, ExternalApiUnavailableError
from pm_path_arb.temperature.config import TemperatureForecastConfig
from pm_path_arb.temperature.forecast import (
    ForecastProviderRegistry,
    ForecastRequest,
    TemperatureForecastPipelineService,
    assess_forecast_freshness,
)
from pm_path_arb.temperature.forecast.providers import (
    AccuWeatherForecastProvider,
    ClimateReanalyzerReferenceProvider,
    EcmwfForecastProvider,
    IconForecastProvider,
    NoaaCdoCalibrationProvider,
    NoaaGfsForecastProvider,
    OpenMeteoForecastProvider,
    OpenWeatherForecastProvider,
    TomorrowIoForecastProvider,
    TropicalTidbitsReferenceProvider,
    WindyReferenceProvider,
)
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderKind, ProviderStatus


def test_forecast_provider_registry_tracks_primary_provider_ids() -> None:
    registry = ForecastProviderRegistry(
        [
            OpenMeteoForecastProvider(),
            NoaaGfsForecastProvider(),
            EcmwfForecastProvider(),
            IconForecastProvider(),
        ]
    )

    assert registry.all_ids() == ["ecmwf", "icon", "noaa_gfs", "open_meteo"]
    assert [provider.provider_id for provider in registry.primary_providers()] == [
        "open_meteo",
        "noaa_gfs",
        "ecmwf",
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


def _request() -> ForecastRequest:
    return ForecastRequest(
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        latitude=51.5072,
        longitude=-0.1276,
    )


def _open_meteo_payload(max_temp: str = "18.6") -> dict:
    return {
        "timezone": "Europe/London",
        "daily": {
            "time": ["2026-04-01"],
            "temperature_2m_max": [float(max_temp)],
        },
        "hourly": {
            "time": [
                "2026-04-01T00:00",
                "2026-04-01T06:00",
                "2026-04-01T12:00",
            ],
            "temperature_2m": [7.1, 12.4, 18.2],
        },
    }


def _tomorrow_payload(max_temp: str = "18.6") -> dict:
    return {
        "timelines": {
            "daily": [
                {
                    "time": "2026-04-01T00:00:00+01:00",
                    "values": {"temperatureMax": float(max_temp)},
                }
            ],
            "hourly": [
                {
                    "time": "2026-04-01T00:00:00+01:00",
                    "values": {"temperature": 7.1},
                },
                {
                    "time": "2026-04-01T06:00:00+01:00",
                    "values": {"temperature": 12.4},
                },
                {
                    "time": "2026-04-01T12:00:00+01:00",
                    "values": {"temperature": 18.2},
                },
            ],
        }
    }


def _openweather_payload(max_temp: str = "18.6") -> dict:
    return {
        "timezone": "Europe/London",
        "daily": [{"temp": {"max": float(max_temp)}}],
        "hourly": [
            {"dt": 1775023200, "temp": 7.1},
            {"dt": 1775044800, "temp": 12.4},
            {"dt": 1775066400, "temp": 18.2},
        ],
    }


def _accuweather_daily_payload(max_temp: str = "18.6") -> dict:
    return {
        "DailyForecasts": [
            {
                "Temperature": {
                    "Maximum": {"Value": float(max_temp)},
                }
            }
        ]
    }


def _accuweather_hourly_payload() -> list[dict]:
    return [
        {"DateTime": "2026-04-01T00:00:00+01:00", "Temperature": {"Value": 7.1}},
        {"DateTime": "2026-04-01T06:00:00+01:00", "Temperature": {"Value": 12.4}},
        {"DateTime": "2026-04-01T12:00:00+01:00", "Temperature": {"Value": 18.2}},
    ]


def _client_for_open_meteo_path(expected_path: str, payload: dict) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == expected_path
        assert request.url.params["latitude"] == "51.5072"
        assert request.url.params["longitude"] == "-0.1276"
        assert request.url.params["start_date"] == "2026-04-01"
        assert request.url.params["end_date"] == "2026-04-01"
        assert request.url.params["timezone"] == "Europe/London"
        return httpx.Response(200, json=payload, request=request)

    return httpx.Client(
        base_url="https://api.open-meteo.com",
        transport=httpx.MockTransport(handler),
    )


def _client_for_tomorrow(payload: dict) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v4/weather/forecast"
        assert request.url.params["location"] == "51.5072,-0.1276"
        assert request.url.params["timesteps"] == "1h,1d"
        assert request.url.params["timezone"] == "Europe/London"
        assert request.url.params["apikey"] == "tomorrow-key"
        return httpx.Response(200, json=payload, request=request)

    return httpx.Client(
        base_url="https://api.tomorrow.io",
        transport=httpx.MockTransport(handler),
    )


def _client_for_openweather(payload: dict) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/data/3.0/onecall"
        assert request.url.params["lat"] == "51.5072"
        assert request.url.params["lon"] == "-0.1276"
        assert request.url.params["appid"] == "openweather-key"
        assert request.url.params["units"] == "metric"
        return httpx.Response(200, json=payload, request=request)

    return httpx.Client(
        base_url="https://api.openweathermap.org",
        transport=httpx.MockTransport(handler),
    )


def _client_for_accuweather(daily_payload: dict, hourly_payload: list[dict]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/locations/v1/cities/geoposition/search":
            assert request.url.params["apikey"] == "accuweather-key"
            assert request.url.params["q"] == "51.5072,-0.1276"
            return httpx.Response(200, json={"Key": "328328"}, request=request)
        if request.url.path == "/forecasts/v1/daily/1day/328328":
            return httpx.Response(200, json=daily_payload, request=request)
        if request.url.path == "/forecasts/v1/hourly/12hour/328328":
            return httpx.Response(200, json=hourly_payload, request=request)
        raise AssertionError(f"unexpected accuweather path: {request.url.path}")

    return httpx.Client(
        base_url="https://dataservice.accuweather.com",
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.parametrize(
    ("provider", "path", "provider_name"),
    [
        (OpenMeteoForecastProvider, "/v1/forecast", "Open-Meteo"),
        (NoaaGfsForecastProvider, "/v1/gfs", "NOAA GFS"),
        (EcmwfForecastProvider, "/v1/ecmwf", "ECMWF"),
        (IconForecastProvider, "/v1/dwd-icon", "DWD ICON"),
    ],
)
def test_open_meteo_family_forecast_providers_fetch_daily_high_and_hourly_points(
    provider,
    path: str,
    provider_name: str,
) -> None:
    request = _request()
    forecast = provider(http_client=_client_for_open_meteo_path(path, _open_meteo_payload())).fetch(request)

    assert forecast.provider_name == provider_name
    assert forecast.status is ProviderStatus.SUCCESS
    assert forecast.lifecycle_state is ForecastLifecycleState.NORMALIZED
    assert forecast.high_c == Decimal("18.6")
    assert len(forecast.hourly_points) == 3
    assert forecast.hourly_points[-1].temp_c == Decimal("18.2")
    assert forecast.metadata["endpoint_path"] == path


def test_tomorrow_io_provider_fetches_daily_high_and_hourly_points() -> None:
    forecast = TomorrowIoForecastProvider(
        api_key="tomorrow-key",
        http_client=_client_for_tomorrow(_tomorrow_payload()),
    ).fetch(_request())

    assert forecast.provider_name == "Tomorrow.io"
    assert forecast.status is ProviderStatus.SUCCESS
    assert forecast.high_c == Decimal("18.6")
    assert len(forecast.hourly_points) == 3
    assert forecast.metadata["endpoint_path"] == "/v4/weather/forecast"


def test_openweather_provider_fetches_daily_high_and_hourly_points() -> None:
    forecast = OpenWeatherForecastProvider(
        api_key="openweather-key",
        http_client=_client_for_openweather(_openweather_payload()),
    ).fetch(_request())

    assert forecast.provider_name == "OpenWeather"
    assert forecast.status is ProviderStatus.SUCCESS
    assert forecast.high_c == Decimal("18.6")
    assert len(forecast.hourly_points) == 3
    assert forecast.metadata["endpoint_path"] == "/data/3.0/onecall"


def test_accuweather_provider_fetches_daily_high_and_hourly_points() -> None:
    forecast = AccuWeatherForecastProvider(
        api_key="accuweather-key",
        http_client=_client_for_accuweather(
            _accuweather_daily_payload(),
            _accuweather_hourly_payload(),
        ),
    ).fetch(_request())

    assert forecast.provider_name == "AccuWeather"
    assert forecast.status is ProviderStatus.SUCCESS
    assert forecast.high_c == Decimal("18.6")
    assert len(forecast.hourly_points) == 3
    assert forecast.metadata["daily_endpoint"] == "/forecasts/v1/daily/1day/328328"


def test_paid_and_reference_forecast_providers_can_return_disabled_records() -> None:
    request = _request()
    disabled = [
        TomorrowIoForecastProvider().fetch(request),
        OpenWeatherForecastProvider().fetch(request),
        AccuWeatherForecastProvider().fetch(request),
        TropicalTidbitsReferenceProvider().fetch(request),
        WindyReferenceProvider().fetch(request),
        ClimateReanalyzerReferenceProvider().fetch(request),
        NoaaCdoCalibrationProvider().fetch(request),
    ]

    assert {item.provider_id for item in disabled} == {
        "tomorrow_io",
        "openweather",
        "accuweather",
        "tropical_tidbits",
        "windy",
        "climate_reanalyzer",
        "noaa_cdo",
    }
    assert all(item.status is ProviderStatus.DISABLED for item in disabled)
    assert disabled[0].provider_kind is ProviderKind.PRIMARY
    assert disabled[3].provider_kind is ProviderKind.REFERENCE_SURFACE
    assert disabled[-1].provider_kind is ProviderKind.HISTORICAL_CALIBRATION


def test_forecast_provider_requires_coordinates() -> None:
    provider = OpenMeteoForecastProvider(
        http_client=_client_for_open_meteo_path("/v1/forecast", _open_meteo_payload())
    )

    with pytest.raises(ConfigurationError):
        provider.fetch(
            ForecastRequest(
                city_key="london",
                display_name="London",
                timezone="Europe/London",
                target_date=date(2026, 4, 1),
            )
        )


class FailingIconProvider:
    provider_id = "icon"
    provider_kind = ProviderKind.PRIMARY

    def fetch(self, request: ForecastRequest) -> ProviderForecast:
        raise ExternalApiUnavailableError(f"icon unavailable for {request.city_key}")


def test_forecast_pipeline_service_builds_distribution_and_keeps_failed_provider_records() -> None:
    registry = ForecastProviderRegistry(
        [
            OpenMeteoForecastProvider(
                http_client=_client_for_open_meteo_path("/v1/forecast", _open_meteo_payload(max_temp="19.4"))
            ),
            FailingIconProvider(),
            TropicalTidbitsReferenceProvider(),
        ]
    )
    service = TemperatureForecastPipelineService(registry=registry)

    result = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(
            providers=["open_meteo", "icon", "tropical_tidbits"],
            min_quorum=1,
        ),
    )

    assert result.distribution.support_min_c <= 19 <= result.distribution.support_max_c
    assert result.forecast_snapshot.city_key == "london"
    assert {provider.provider_id for provider in result.forecast_snapshot.providers} == {
        "open_meteo",
        "icon",
        "tropical_tidbits",
    }
    failed = next(provider for provider in result.forecast_snapshot.providers if provider.provider_id == "icon")
    assert failed.status is ProviderStatus.FAILED
    assert "icon unavailable" in str(failed.metadata["error"])
    reference = next(
        provider for provider in result.forecast_snapshot.providers if provider.provider_id == "tropical_tidbits"
    )
    assert reference.status is ProviderStatus.DISABLED
