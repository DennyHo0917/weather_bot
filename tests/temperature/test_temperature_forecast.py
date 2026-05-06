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
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint, ResolutionSource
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
from pm_path_arb.temperature.models.forecasts import (
    OfficialForecastSnapshot,
    OfficialObservationSnapshot,
    ProviderForecast,
)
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
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            station_name="Heathrow",
            url="https://example.com/heathrow-station",
        ),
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
            "relative_humidity_2m": [80, 70, 60],
            "dew_point_2m": [4.0, 6.0, 8.0],
            "cloud_cover": [90, 50, 10],
            "precipitation_probability": [60, 30, 10],
            "precipitation": [1.2, 0.4, 0.0],
            "surface_pressure": [1012.0, 1013.5, 1014.0],
            "wind_speed_10m": [10.0, 12.0, 14.0],
            "wind_gusts_10m": [18.0, 20.0, 22.0],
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
                    "values": {
                        "temperature": 7.1,
                        "windSpeed": 10.0,
                        "windGust": 18.0,
                        "humidity": 80,
                        "dewPoint": 4.0,
                        "cloudCover": 90,
                        "precipitationProbability": 60,
                        "precipitationIntensity": 1.2,
                        "pressureSurfaceLevel": 1012.0,
                    },
                },
                {
                    "time": "2026-04-01T06:00:00+01:00",
                    "values": {
                        "temperature": 12.4,
                        "windSpeed": 12.0,
                        "windGust": 20.0,
                        "humidity": 70,
                        "dewPoint": 6.0,
                        "cloudCover": 50,
                        "precipitationProbability": 30,
                        "precipitationIntensity": 0.4,
                        "pressureSurfaceLevel": 1013.5,
                    },
                },
                {
                    "time": "2026-04-01T12:00:00+01:00",
                    "values": {
                        "temperature": 18.2,
                        "windSpeed": 14.0,
                        "windGust": 22.0,
                        "humidity": 60,
                        "dewPoint": 8.0,
                        "cloudCover": 10,
                        "precipitationProbability": 10,
                        "precipitationIntensity": 0.0,
                        "pressureSurfaceLevel": 1014.0,
                    },
                },
            ],
        }
    }


def _openweather_payload(max_temp: str = "18.6") -> dict:
    return {
        "timezone": "Europe/London",
        "daily": [{"temp": {"max": float(max_temp)}}],
        "hourly": [
            {
                "dt": 1775023200,
                "temp": 7.1,
                "humidity": 80,
                "dew_point": 4.0,
                "clouds": 90,
                "pop": 0.6,
                "rain": {"1h": 1.2},
                "pressure": 1012.0,
                "wind_speed": 10.0,
                "wind_gust": 18.0,
            },
            {
                "dt": 1775044800,
                "temp": 12.4,
                "humidity": 70,
                "dew_point": 6.0,
                "clouds": 50,
                "pop": 0.3,
                "rain": {"1h": 0.4},
                "pressure": 1013.5,
                "wind_speed": 12.0,
                "wind_gust": 20.0,
            },
            {
                "dt": 1775066400,
                "temp": 18.2,
                "humidity": 60,
                "dew_point": 8.0,
                "clouds": 10,
                "pop": 0.1,
                "pressure": 1014.0,
                "wind_speed": 14.0,
                "wind_gust": 22.0,
            },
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
        {
            "DateTime": "2026-04-01T00:00:00+01:00",
            "Temperature": {"Value": 7.1},
            "Wind": {"Speed": {"Value": 10.0}},
            "WindGust": {"Speed": {"Value": 18.0}},
            "RelativeHumidity": 80,
            "DewPoint": {"Value": 4.0},
            "CloudCover": 90,
            "PrecipitationProbability": 60,
            "TotalLiquid": {"Value": 1.2},
            "Pressure": {"Metric": {"Value": 1012.0}},
        },
        {
            "DateTime": "2026-04-01T06:00:00+01:00",
            "Temperature": {"Value": 12.4},
            "Wind": {"Speed": {"Value": 12.0}},
            "WindGust": {"Speed": {"Value": 20.0}},
            "RelativeHumidity": 70,
            "DewPoint": {"Value": 6.0},
            "CloudCover": 50,
            "PrecipitationProbability": 30,
            "TotalLiquid": {"Value": 0.4},
            "Pressure": {"Metric": {"Value": 1013.5}},
        },
        {
            "DateTime": "2026-04-01T12:00:00+01:00",
            "Temperature": {"Value": 18.2},
            "Wind": {"Speed": {"Value": 14.0}},
            "WindGust": {"Speed": {"Value": 22.0}},
            "RelativeHumidity": 60,
            "DewPoint": {"Value": 8.0},
            "CloudCover": 10,
            "PrecipitationProbability": 10,
            "TotalLiquid": {"Value": 0.0},
            "Pressure": {"Metric": {"Value": 1014.0}},
        },
    ]


def _client_for_open_meteo_path(expected_path: str, payload: dict) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == expected_path
        assert request.url.params["latitude"] == "51.5072"
        assert request.url.params["longitude"] == "-0.1276"
        assert request.url.params["start_date"] == "2026-04-01"
        assert request.url.params["end_date"] == "2026-04-01"
        assert request.url.params["timezone"] == "Europe/London"
        assert "wind_speed_10m" in request.url.params["hourly"]
        assert "relative_humidity_2m" in request.url.params["hourly"]
        return httpx.Response(200, json=payload, request=request)

    return httpx.Client(
        base_url="https://api.open-meteo.com",
        transport=httpx.MockTransport(handler),
    )


def _counting_open_meteo_client(
    expected_path: str,
    payloads: list[dict],
) -> tuple[httpx.Client, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path == expected_path
        payload = payloads[min(len(calls) - 1, len(payloads) - 1)]
        return httpx.Response(200, json=payload, request=request)

    return (
        httpx.Client(
            base_url="https://api.open-meteo.com",
            transport=httpx.MockTransport(handler),
        ),
        calls,
    )


def _rate_limited_then_success_open_meteo_client() -> tuple[httpx.Client, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, json={"reason": "limited"}, request=request)
        return httpx.Response(200, json=_open_meteo_payload(max_temp="21.5"), request=request)

    return (
        httpx.Client(
            base_url="https://api.open-meteo.com",
            transport=httpx.MockTransport(handler),
        ),
        calls,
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
    assert forecast.metadata["contract_alignment_mode"] == "city_coordinates_fallback"
    assert forecast.metadata["resolution_source_name"] == "official_station"
    assert forecast.metadata["resolution_station_name"] == "Heathrow"
    assert forecast.metadata["wind_speed_max"] == "14.0"
    assert forecast.metadata["humidity_avg"] == "70"
    assert forecast.metadata["cloud_cover_avg"] == "50"
    assert forecast.metadata["precip_amount_sum"] == "1.6"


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
    assert forecast.metadata["contract_alignment_mode"] == "city_coordinates_fallback"
    assert forecast.metadata["wind_speed_max"] == "14.0"
    assert forecast.metadata["pressure_trend_3h"] == "0.5"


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
    assert forecast.metadata["contract_alignment_mode"] == "city_coordinates_fallback"
    assert forecast.metadata["precip_probability_max"] == "60.0"
    assert forecast.metadata["dew_point_avg_c"] == "6.0"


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
    assert forecast.metadata["contract_alignment_mode"] == "city_coordinates_fallback"
    assert forecast.metadata["wind_gust_max"] == "22.0"
    assert forecast.metadata["pressure_avg"] == "1013.166666666666666666666667"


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
    assert disabled[0].metadata["contract_alignment_mode"] == "city_coordinates_fallback"
    assert disabled[3].metadata["contract_alignment_mode"] == "reference_surface_only"
    assert disabled[-1].metadata["contract_alignment_mode"] == "historical_reference_only"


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


class _FakeLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def warning(self, message: str, *args) -> None:
        self.messages.append(message % args if args else message)


class _FailingObservationService:
    def __init__(self, reason: str = "wunderground_timeseries_observation_unavailable") -> None:
        self._reason = reason

    def fetch(self, *, request: ForecastRequest, built_at: datetime) -> OfficialObservationSnapshot:
        return OfficialObservationSnapshot(
            observation_id="obs-failed",
            source_name="wunderground.com",
            source_url=request.resolution_source.url if request.resolution_source is not None else None,
            status="failed",
            target_date=request.target_date,
            fetched_at=built_at,
            metadata={"reason": self._reason},
        )


class _NullOfficialForecastService:
    def fetch(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        official_observation: OfficialObservationSnapshot | None = None,
    ):
        del request, built_at, official_observation
        return None


class _WarningOnlyOfficialForecastService:
    def __init__(self, reason: str) -> None:
        self._reason = reason

    def fetch(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        official_observation: OfficialObservationSnapshot | None = None,
    ) -> OfficialForecastSnapshot:
        del official_observation
        return OfficialForecastSnapshot(
            forecast_id="forecast-success-with-warning",
            source_name="wunderground.com",
            source_url=request.resolution_source.url if request.resolution_source is not None else None,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            predicted_high_c=Decimal("19.444"),
            predicted_high_ref=Decimal("67"),
            reference_unit="F",
            metadata={"daily_hourly_mismatch_reason": self._reason},
        )


class _FailingOfficialForecastService:
    def __init__(self, reason: str = "The read operation timed out") -> None:
        self._reason = reason

    def fetch(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        official_observation: OfficialObservationSnapshot | None = None,
    ) -> OfficialForecastSnapshot:
        del official_observation
        return OfficialForecastSnapshot(
            forecast_id="forecast-failed",
            source_name="wunderground.com",
            source_url=request.resolution_source.url if request.resolution_source is not None else None,
            status="failed",
            target_date=request.target_date,
            fetched_at=built_at,
            metadata={"reason": self._reason},
        )


class _SuccessfulObservationService:
    def fetch(self, *, request: ForecastRequest, built_at: datetime) -> OfficialObservationSnapshot:
        return OfficialObservationSnapshot(
            observation_id="obs-success",
            source_name="wunderground.com",
            source_url=request.resolution_source.url if request.resolution_source is not None else None,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            observed_high_c=Decimal("18"),
        )


class _SparseSameDayObservationService:
    def fetch(self, *, request: ForecastRequest, built_at: datetime) -> OfficialObservationSnapshot:
        point_at = built_at - timedelta(minutes=30)
        point = HourlyTemperaturePoint(
            ts_utc=point_at,
            temp_c=Decimal("18"),
            temp_ref=Decimal("18"),
            reference_unit="C",
        )
        return OfficialObservationSnapshot(
            observation_id="obs-sparse",
            source_name="wunderground.com",
            source_url=request.resolution_source.url if request.resolution_source is not None else None,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            observed_high_c=Decimal("18"),
            observed_high_ref=Decimal("18"),
            observed_high_bucket_c=18,
            latest_observed_temp_c=Decimal("18"),
            latest_observed_temp_ref=Decimal("18"),
            latest_observed_bucket_c=18,
            latest_observed_at=point_at,
            minutes_since_latest=30,
            hourly_points=[point],
        )


class _AgingSameDayObservationService:
    def __init__(self, *, age_minutes: int) -> None:
        self._age_minutes = age_minutes

    def fetch(self, *, request: ForecastRequest, built_at: datetime) -> OfficialObservationSnapshot:
        point_at = built_at - timedelta(minutes=self._age_minutes)
        point = HourlyTemperaturePoint(
            ts_utc=point_at,
            temp_c=Decimal("18"),
            temp_ref=Decimal("18"),
            reference_unit="C",
        )
        return OfficialObservationSnapshot(
            observation_id="obs-stale",
            source_name="wunderground.com",
            source_url=request.resolution_source.url if request.resolution_source is not None else None,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            observed_high_c=Decimal("18"),
            observed_high_ref=Decimal("18"),
            observed_high_bucket_c=18,
            latest_observed_temp_c=Decimal("18"),
            latest_observed_temp_ref=Decimal("18"),
            latest_observed_bucket_c=18,
            latest_observed_at=point_at,
            minutes_since_latest=self._age_minutes,
            hourly_points=[point],
        )


class _FinalizedEmptySameDayObservationService:
    def fetch(self, *, request: ForecastRequest, built_at: datetime) -> OfficialObservationSnapshot:
        return OfficialObservationSnapshot(
            observation_id="obs-finalized-empty",
            source_name="wunderground.com",
            source_url=request.resolution_source.url if request.resolution_source is not None else None,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            observation_finalized=True,
            hourly_points=[],
        )


class _FirstPointThenFailureObservationService:
    def __init__(self) -> None:
        self._call_count = 0

    def fetch(self, *, request: ForecastRequest, built_at: datetime) -> OfficialObservationSnapshot:
        self._call_count += 1
        if self._call_count == 1:
            point = HourlyTemperaturePoint(
                ts_utc=built_at,
                temp_c=Decimal("18"),
                temp_ref=Decimal("18"),
                reference_unit="C",
            )
            return OfficialObservationSnapshot(
                observation_id="obs-first-point",
                source_name="wunderground.com",
                source_url=request.resolution_source.url if request.resolution_source is not None else None,
                status="success",
                target_date=request.target_date,
                fetched_at=built_at,
                observed_high_c=Decimal("18"),
                observed_high_ref=Decimal("18"),
                observed_high_bucket_c=18,
                latest_observed_temp_c=Decimal("18"),
                latest_observed_temp_ref=Decimal("18"),
                latest_observed_bucket_c=18,
                latest_observed_at=built_at,
                minutes_since_latest=0,
                hourly_points=[point],
            )
        return OfficialObservationSnapshot(
            observation_id="obs-failed-after-first-point",
            source_name="wunderground.com",
            source_url=request.resolution_source.url if request.resolution_source is not None else None,
            status="failed",
            target_date=request.target_date,
            fetched_at=built_at,
            metadata={"reason": "wunderground_timeseries_observation_unavailable"},
        )


class _RecordingOfficialForecastService:
    def __init__(self) -> None:
        self.received_observation: OfficialObservationSnapshot | None = None

    def fetch(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        official_observation: OfficialObservationSnapshot | None = None,
    ):
        del request, built_at
        self.received_observation = official_observation
        return None


class _FixedOfficialForecastService:
    def __init__(self, *, predicted_high_c: str, reference_unit: str = "C") -> None:
        self._predicted_high_c = Decimal(predicted_high_c)
        self._reference_unit = reference_unit

    def fetch(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        official_observation: OfficialObservationSnapshot | None = None,
    ) -> OfficialForecastSnapshot:
        del official_observation
        predicted_high_ref = self._predicted_high_c
        if self._reference_unit == "F":
            predicted_high_ref = ((self._predicted_high_c * Decimal("9")) / Decimal("5")) + Decimal("32")
        return OfficialForecastSnapshot(
            forecast_id="forecast-fixed",
            source_name="wunderground.com",
            source_url=request.resolution_source.url if request.resolution_source is not None else None,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            predicted_high_c=self._predicted_high_c,
            predicted_high_ref=predicted_high_ref,
            reference_unit=self._reference_unit,
        )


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
    assert failed.metadata["contract_alignment_mode"] == "fetch_failed_before_alignment"
    reference = next(
        provider for provider in result.forecast_snapshot.providers if provider.provider_id == "tropical_tidbits"
    )
    assert reference.status is ProviderStatus.DISABLED
    assert reference.metadata["contract_alignment_mode"] == "reference_surface_only"


def test_forecast_pipeline_attaches_primary_provider_audit_without_requiring_ensemble() -> None:
    registry = ForecastProviderRegistry(
        [
            OpenMeteoForecastProvider(
                http_client=_client_for_open_meteo_path("/v1/forecast", _open_meteo_payload(max_temp="20.2"))
            ),
            FailingIconProvider(),
        ]
    )
    service = TemperatureForecastPipelineService(
        registry=registry,
        observation_service=_SuccessfulObservationService(),
        official_forecast_service=_FixedOfficialForecastService(predicted_high_c="18"),
    )

    result = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(
            providers=["open_meteo", "icon"],
            min_quorum=2,
        ),
        require_primary_ensemble=False,
        include_primary_provider_audit=True,
    )

    assert result.distribution.distribution_id.startswith("official_only:")
    providers_by_id = {
        provider.provider_id: provider for provider in result.forecast_snapshot.providers
    }
    assert set(providers_by_id) == {"open_meteo", "icon", "official_only"}
    assert providers_by_id["open_meteo"].high_c == Decimal("20.2")
    assert providers_by_id["icon"].status is ProviderStatus.FAILED
    assert "icon unavailable" in str(providers_by_id["icon"].metadata["error"])
    assert providers_by_id["official_only"].metadata["counts_toward_quorum"] is False


def test_forecast_pipeline_reuses_successful_provider_forecast_within_cache_ttl() -> None:
    http_client, calls = _counting_open_meteo_client(
        "/v1/forecast",
        [
            _open_meteo_payload(max_temp="20.2"),
            _open_meteo_payload(max_temp="21.5"),
        ],
    )
    registry = ForecastProviderRegistry([OpenMeteoForecastProvider(http_client=http_client)])
    service = TemperatureForecastPipelineService(
        registry=registry,
        observation_service=_SuccessfulObservationService(),
        official_forecast_service=_FixedOfficialForecastService(predicted_high_c="18"),
    )
    config = TemperatureForecastConfig(
        providers=["open_meteo"],
        min_quorum=1,
        provider_cache_ttl_minutes=60,
    )

    service.fetch_and_build(
        request=_request(),
        config=config,
        built_at=datetime(2026, 4, 1, 9, 0, 0, tzinfo=UTC),
        require_primary_ensemble=False,
        include_primary_provider_audit=True,
    )
    follow_up = service.fetch_and_build(
        request=_request(),
        config=config,
        built_at=datetime(2026, 4, 1, 9, 30, 0, tzinfo=UTC),
        require_primary_ensemble=False,
        include_primary_provider_audit=True,
    )

    providers_by_id = {
        provider.provider_id: provider for provider in follow_up.forecast_snapshot.providers
    }
    assert len(calls) == 1
    assert providers_by_id["open_meteo"].high_c == Decimal("20.2")
    assert providers_by_id["open_meteo"].metadata["cache_status"] == "hit"
    assert providers_by_id["open_meteo"].metadata["cache_age_seconds"] == 1800


def test_forecast_pipeline_opens_open_meteo_cooldown_after_429() -> None:
    http_client, calls = _rate_limited_then_success_open_meteo_client()
    registry = ForecastProviderRegistry([OpenMeteoForecastProvider(http_client=http_client)])
    service = TemperatureForecastPipelineService(
        registry=registry,
        observation_service=_SuccessfulObservationService(),
        official_forecast_service=_FixedOfficialForecastService(predicted_high_c="18"),
    )
    config = TemperatureForecastConfig(
        providers=["open_meteo"],
        min_quorum=1,
        open_meteo_429_cooldown_minutes=60,
    )

    first = service.fetch_and_build(
        request=_request(),
        config=config,
        built_at=datetime(2026, 4, 1, 9, 0, 0, tzinfo=UTC),
        require_primary_ensemble=False,
        include_primary_provider_audit=True,
    )
    follow_up = service.fetch_and_build(
        request=_request(),
        config=config,
        built_at=datetime(2026, 4, 1, 9, 5, 0, tzinfo=UTC),
        require_primary_ensemble=False,
        include_primary_provider_audit=True,
    )

    first_provider = next(
        provider
        for provider in first.forecast_snapshot.providers
        if provider.provider_id == "open_meteo"
    )
    follow_up_provider = next(
        provider
        for provider in follow_up.forecast_snapshot.providers
        if provider.provider_id == "open_meteo"
    )
    assert len(calls) == 1
    assert first_provider.status is ProviderStatus.FAILED
    assert "429 Too Many Requests" in first_provider.metadata["error"]
    assert follow_up_provider.status is ProviderStatus.FAILED
    assert follow_up_provider.metadata["rate_limit_cooldown_active"] is True
    assert follow_up_provider.metadata["rate_limit_provider_group"] == "api.open-meteo.com"


def test_forecast_pipeline_logs_not_yet_available_official_observation_reason() -> None:
    logger = _FakeLogger()
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_FailingObservationService("wunderground_observation_not_yet_available"),
        official_forecast_service=_NullOfficialForecastService(),
        logger=logger,
    )

    service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        require_primary_ensemble=False,
    )

    assert logger.messages == [
        "官方观测暂不可用，跳过城市：london 2026-04-01，原因：history 返回空数据，官方数据尚未发布"
    ]


def test_forecast_pipeline_can_suppress_official_observation_warning_logging() -> None:
    logger = _FakeLogger()
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_FailingObservationService("wunderground_observation_not_yet_available"),
        official_forecast_service=_NullOfficialForecastService(),
        logger=logger,
    )

    service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        require_primary_ensemble=False,
        log_official_warnings=False,
    )

    assert logger.messages == []


def test_forecast_pipeline_throttles_repeated_official_observation_warnings() -> None:
    logger = _FakeLogger()
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_FailingObservationService("wunderground_observation_not_yet_available"),
        official_forecast_service=_NullOfficialForecastService(),
        logger=logger,
    )

    service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        built_at=datetime(2026, 4, 1, 0, 0, 0, tzinfo=UTC),
        require_primary_ensemble=False,
    )
    service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        built_at=datetime(2026, 4, 1, 0, 0, 30, tzinfo=UTC),
        require_primary_ensemble=False,
    )
    service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        built_at=datetime(2026, 4, 1, 0, 5, 1, tzinfo=UTC),
        require_primary_ensemble=False,
    )

    assert logger.messages == [
        "官方观测暂不可用，跳过城市：london 2026-04-01，原因：history 返回空数据，官方数据尚未发布",
        "官方观测暂不可用，跳过城市：london 2026-04-01，原因：history 返回空数据，官方数据尚未发布",
    ]


def test_forecast_pipeline_keeps_same_day_market_tradable_when_first_point_is_fresh() -> None:
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_SparseSameDayObservationService(),
        official_forecast_service=_NullOfficialForecastService(),
    )

    result = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(
            providers=["open_meteo"],
            min_quorum=1,
            same_day_observation_min_points_after_guard=1,
        ),
        built_at=datetime(2026, 4, 1, 11, 30, 0, tzinfo=UTC),
        require_primary_ensemble=False,
    )

    assert result.forecast_snapshot.official_observation_trading_ok is True
    assert result.forecast_snapshot.official_observation_trading_reason is None


def test_forecast_pipeline_pauses_same_day_market_when_first_point_reaches_stale_threshold() -> None:
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_AgingSameDayObservationService(age_minutes=59),
        official_forecast_service=_NullOfficialForecastService(),
    )

    result = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(
            providers=["open_meteo"],
            min_quorum=1,
            same_day_observation_max_age_minutes=59,
        ),
        built_at=datetime(2026, 4, 1, 9, 30, 0, tzinfo=UTC),
        require_primary_ensemble=False,
    )

    assert result.forecast_snapshot.official_observation_trading_ok is False
    assert (
        result.forecast_snapshot.official_observation_trading_reason
        == "official_observation_stale_after_first_point"
    )


def test_forecast_pipeline_keeps_same_day_market_tradable_before_first_observation_point() -> None:
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_FailingObservationService("wunderground_observation_not_yet_available"),
        official_forecast_service=_NullOfficialForecastService(),
    )

    result = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        built_at=datetime(2026, 4, 1, 8, 0, 0, tzinfo=UTC),
        require_primary_ensemble=False,
    )

    assert result.forecast_snapshot.official_observation_trading_ok is True
    assert result.forecast_snapshot.official_observation_trading_reason is None


def test_forecast_pipeline_pauses_same_day_market_when_first_observation_missing_after_guard() -> None:
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_FailingObservationService("wunderground_observation_not_yet_available"),
        official_forecast_service=_NullOfficialForecastService(),
    )

    result = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        built_at=datetime(2026, 4, 1, 18, 0, 0, tzinfo=UTC),
        require_primary_ensemble=False,
    )

    assert result.forecast_snapshot.official_observation_trading_ok is False
    assert (
        result.forecast_snapshot.official_observation_trading_reason
        == "official_observation_unavailable_after_guard"
    )


def test_forecast_pipeline_pauses_same_day_market_when_points_remain_sparse_after_guard() -> None:
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_SparseSameDayObservationService(),
        official_forecast_service=_NullOfficialForecastService(),
    )

    result = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(
            providers=["open_meteo"],
            min_quorum=1,
            same_day_observation_min_points_after_guard=2,
        ),
        built_at=datetime(2026, 4, 1, 11, 30, 0, tzinfo=UTC),
        require_primary_ensemble=False,
    )

    assert result.forecast_snapshot.official_observation_trading_ok is False
    assert (
        result.forecast_snapshot.official_observation_trading_reason
        == "official_observation_too_sparse_after_guard"
    )


def test_forecast_pipeline_uses_last_seen_same_day_observation_timestamp_after_fetch_failure() -> None:
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_FirstPointThenFailureObservationService(),
        official_forecast_service=_NullOfficialForecastService(),
    )

    initial = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(
            providers=["open_meteo"],
            min_quorum=1,
            same_day_observation_max_age_minutes=59,
            same_day_observation_min_points_after_guard=1,
        ),
        built_at=datetime(2026, 4, 1, 12, 0, 0, tzinfo=UTC),
        require_primary_ensemble=False,
    )
    follow_up = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(
            providers=["open_meteo"],
            min_quorum=1,
            same_day_observation_max_age_minutes=59,
            same_day_observation_min_points_after_guard=1,
        ),
        built_at=datetime(2026, 4, 1, 12, 59, 0, tzinfo=UTC),
        require_primary_ensemble=False,
    )

    assert initial.forecast_snapshot.official_observation_trading_ok is True
    assert follow_up.forecast_snapshot.official_observation_trading_ok is False
    assert (
        follow_up.forecast_snapshot.official_observation_trading_reason
        == "official_observation_stale_after_first_point"
    )


def test_forecast_pipeline_logs_chinese_official_forecast_mismatch_warning() -> None:
    logger = _FakeLogger()
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_FailingObservationService("wunderground_observation_not_yet_available"),
        official_forecast_service=_WarningOnlyOfficialForecastService(
            "wunderground_daily_hourly_mismatch:daily=67:hourly=76"
        ),
        logger=logger,
    )

    service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        require_primary_ensemble=False,
    )

    assert logger.messages == [
        "官方观测暂不可用，跳过城市：london 2026-04-01，原因：history 返回空数据，官方数据尚未发布",
        "官方预报存在日/小时高温偏差，继续使用日高温：london 2026-04-01，原因：WU 日最高温与逐小时高温不一致（日高温=67°F，小时高温=76°F）",
    ]


def test_forecast_pipeline_passes_official_observation_to_official_forecast_service() -> None:
    official_forecast_service = _RecordingOfficialForecastService()
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_SuccessfulObservationService(),
        official_forecast_service=official_forecast_service,
    )

    service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        require_primary_ensemble=False,
    )

    assert official_forecast_service.received_observation is not None
    assert official_forecast_service.received_observation.status == "success"
    assert official_forecast_service.received_observation.observed_high_c == Decimal("18")


def test_forecast_pipeline_blocks_market_when_official_forecast_times_out() -> None:
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_SuccessfulObservationService(),
        official_forecast_service=_FailingOfficialForecastService(),
    )

    result = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        require_primary_ensemble=False,
    )

    forecast_snapshot = result.forecast_snapshot
    blocked_provider = forecast_snapshot.providers[0]

    assert forecast_snapshot.freshness_ok is False
    assert forecast_snapshot.lifecycle_state is ForecastLifecycleState.INVALID
    assert forecast_snapshot.official_observation_trading_ok is False
    assert forecast_snapshot.official_observation_trading_reason == "official_forecast_unavailable"
    assert forecast_snapshot.official_observation is not None
    assert forecast_snapshot.official_observation.observed_high_c == Decimal("18")
    assert forecast_snapshot.official_forecast is not None
    assert forecast_snapshot.official_forecast.status == "failed"
    assert blocked_provider.status is ProviderStatus.FAILED
    assert blocked_provider.high_c is None
    assert blocked_provider.metadata["blocked_by_official_forecast_failure"] is True
    assert blocked_provider.metadata["official_forecast_reason"] == "The read operation timed out"
    assert result.distribution.probabilities_by_temp_c == {0: Decimal("1")}
    assert result.included_provider_ids == []
    assert result.excluded_provider_ids == ["official_only"]


def test_forecast_pipeline_official_only_uses_six_seven_bucket_rounding() -> None:
    service = TemperatureForecastPipelineService(
        registry=ForecastProviderRegistry([]),
        observation_service=_SuccessfulObservationService(),
        official_forecast_service=_FixedOfficialForecastService(predicted_high_c="20.556"),
    )

    result = service.fetch_and_build(
        request=_request(),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        require_primary_ensemble=False,
    )

    assert result.distribution.probabilities_by_temp_c == {20: Decimal("1")}
