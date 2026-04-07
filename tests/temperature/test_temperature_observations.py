import json
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx

from pm_path_arb.temperature.forecast import ForecastRequest, TemperatureOfficialObservationService
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint, ResolutionSource
from pm_path_arb.temperature.models.forecasts import OfficialObservationSnapshot, ProviderForecast
from pm_path_arb.temperature.forecast.ensemble import (
    TemperatureEnsembleService,
    _apply_official_observation_constraints,
)
from pm_path_arb.temperature.config import TemperatureForecastConfig
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderKind, ProviderStatus, TemperatureMetric
from pm_path_arb.weather.wunderground import WundergroundTemperatureProvider


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _MappedHttpClient:
    def __init__(self, payloads: dict[str, str]) -> None:
        self._payloads = payloads

    def get(self, url: str):
        return _FakeResponse(self._payloads[url])


def _timeseries_payload(*observations: dict[str, object]) -> str:
    return json.dumps({"observations": list(observations)})


def _station_location_url(*, station_code: str) -> str:
    return (
        "https://api.weather.com/v3/location/point"
        f"?apiKey=test-key&language=en-US&icaoCode={station_code}&format=json"
    )


def _station_location_payload(*, latitude: float, longitude: float) -> str:
    return json.dumps({"location": {"latitude": latitude, "longitude": longitude}})


def _timeseries_observation(
    local_time: str,
    *,
    temp: int,
    feels_like: int | None = None,
    phrase: str = "Sunny",
) -> dict[str, object]:
    local_dt = datetime.fromisoformat(local_time)
    return {
        "valid_time_gmt": int(local_dt.astimezone(UTC).timestamp()),
        "temp": temp,
        "feels_like": temp if feels_like is None else feels_like,
        "wx_phrase": phrase,
    }


def test_official_observation_service_builds_wunderground_snapshot_and_detects_pullback() -> None:
    daily_url = "https://www.wunderground.com/history/daily/cn/taipei/RCTP"
    dated_daily_url = f"{daily_url}/date/2026-04-02"
    station_location_url = _station_location_url(station_code="RCTP")
    api_url = (
        "https://api.weather.com/v1/geocode/25.0777/121.2328/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-02T12:00:00+08:00", temp=74),
        _timeseries_observation("2026-04-02T13:00:00+08:00", temp=77),
        _timeseries_observation("2026-04-02T14:00:00+08:00", temp=75),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
                station_location_url: _station_location_payload(latitude=25.0777, longitude=121.2328),
                api_url: history_payload,
            }
        )
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="taipei",
            display_name="Taipei",
            timezone="Asia/Taipei",
            target_date=date(2026, 4, 2),
            latitude=25.0777,
            longitude=121.2328,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Taipei",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="RCTP",
                station_name="Taiwan Taoyuan International Airport",
                url=daily_url,
            ),
        ),
        built_at=datetime(2026, 4, 2, 6, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_bucket_c == 25
    assert snapshot.first_pullback_seen is True
    assert snapshot.observation_finalized is True
    assert snapshot.latest_observed_temp_c == Decimal("23.889")


def test_wunderground_same_day_observation_ignores_future_hourly_points() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ga/atlanta/KATL"
    dated_daily_url = f"{daily_url}/date/2026-04-03"
    station_location_url = _station_location_url(station_code="KATL")
    api_url = (
        "https://api.weather.com/v1/geocode/33.6407/-84.4277/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-03T10:00:00-04:00", temp=71),
        _timeseries_observation("2026-04-03T11:00:00-04:00", temp=72),
        _timeseries_observation("2026-04-03T16:00:00-04:00", temp=83),
        _timeseries_observation("2026-04-03T17:00:00-04:00", temp=80),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
                station_location_url: _station_location_payload(latitude=33.6407, longitude=-84.4277),
                api_url: history_payload,
            }
        )
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Atlanta",
            display_name="Atlanta",
            timezone="America/New_York",
            target_date=date(2026, 4, 3),
            latitude=33.6407,
            longitude=-84.4277,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/New_York",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KATL",
                station_name="Hartsfield-Jackson Atlanta International Airport",
                url=daily_url,
            ),
        ),
        built_at=datetime(2026, 4, 3, 15, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("22.222")
    assert snapshot.observed_high_bucket_c == 22
    assert snapshot.latest_observed_temp_c == Decimal("22.222")
    assert snapshot.first_pullback_seen is False
    assert snapshot.observation_finalized is False


def test_wunderground_same_day_observation_truncates_bucket_before_breakout() -> None:
    daily_url = "https://www.wunderground.com/history/daily/es/madrid/LEMD"
    dated_daily_url = f"{daily_url}/date/2026-04-04"
    station_location_url = _station_location_url(station_code="LEMD")
    api_url = (
        "https://api.weather.com/v1/geocode/40.4893/-3.5676/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-04T17:00:00+02:00", temp=74),
        _timeseries_observation("2026-04-04T18:00:00+02:00", temp=75),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
                station_location_url: _station_location_payload(latitude=40.4893, longitude=-3.5676),
                api_url: history_payload,
            }
        )
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Madrid",
            display_name="Madrid",
            timezone="Europe/Madrid",
            target_date=date(2026, 4, 4),
            latitude=40.4893,
            longitude=-3.5676,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Europe/Madrid",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="LEMD",
                station_name="Adolfo Suarez Madrid-Barajas Airport",
                url=daily_url,
            ),
        ),
        built_at=datetime(2026, 4, 4, 16, 5, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("23.889")
    assert snapshot.observed_high_bucket_c == 23
    assert snapshot.latest_observed_bucket_c == 23
    assert snapshot.prior_observed_high_bucket_c is None
    assert snapshot.new_high_detected is False


def test_wunderground_same_day_observation_fails_when_only_future_points_exist() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ga/atlanta/KATL"
    dated_daily_url = f"{daily_url}/date/2026-04-03"
    station_location_url = _station_location_url(station_code="KATL")
    api_url = (
        "https://api.weather.com/v1/geocode/33.6407/-84.4277/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-03T16:00:00-04:00", temp=83),
        _timeseries_observation("2026-04-03T17:00:00-04:00", temp=80),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
                station_location_url: _station_location_payload(latitude=33.6407, longitude=-84.4277),
                api_url: history_payload,
            }
        )
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Atlanta",
            display_name="Atlanta",
            timezone="America/New_York",
            target_date=date(2026, 4, 3),
            latitude=33.6407,
            longitude=-84.4277,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/New_York",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KATL",
                station_name="Hartsfield-Jackson Atlanta International Airport",
                url=daily_url,
            ),
        ),
        built_at=datetime(2026, 4, 3, 15, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "failed"
    assert snapshot.metadata["reason"] == "wunderground_observation_not_yet_available"


def test_wunderground_same_day_observation_prefers_timeseries_observations_over_forecast_arrays() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ca/los-angeles/KLAX"
    dated_daily_url = f"{daily_url}/date/2026-04-06"
    station_location_url = _station_location_url(station_code="KLAX")
    api_url = (
        "https://api.weather.com/v1/geocode/33.96/-118.4/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )
    daily_html = (
        '"SUN_API_KEY":"test-key",'
        '"calendarDayTemperatureMax":[88],'
        '"temperatureMax":[88],'
        '"validTimeLocal":["2026-04-06T07:00:00-0700"]'
    )
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-05T23:53:00-07:00", temp=63, phrase="Cloudy"),
        _timeseries_observation("2026-04-06T10:53:00-07:00", temp=75, phrase="Mostly Cloudy"),
        _timeseries_observation("2026-04-06T11:53:00-07:00", temp=77, phrase="Mostly Cloudy"),
        _timeseries_observation("2026-04-06T14:53:00-07:00", temp=88, phrase="Hot"),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
                station_location_url: _station_location_payload(latitude=33.96, longitude=-118.4),
                api_url: history_payload,
            }
        )
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Los Angeles",
            display_name="Los Angeles",
            timezone="America/Los_Angeles",
            target_date=date(2026, 4, 6),
            latitude=34.05223,
            longitude=-118.24368,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Los_Angeles",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KLAX",
                station_name="Los Angeles International Airport",
                url=daily_url,
            ),
        ),
        built_at=datetime(2026, 4, 6, 19, 5, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("25.000")
    assert snapshot.observed_high_bucket_c == 25
    assert snapshot.latest_observed_temp_c == Decimal("25.000")
    assert snapshot.new_high_detected is True
    assert snapshot.metadata["hourly_source_url"] == api_url


def test_wunderground_same_day_observation_marks_empty_timeseries_as_not_yet_available() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ny/new-york-city/KLGA"
    dated_daily_url = f"{daily_url}/date/2026-04-07"
    station_location_url = _station_location_url(station_code="KLGA")
    api_url = (
        "https://api.weather.com/v1/geocode/40.761/-73.864/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: '"SUN_API_KEY":"test-key"',
                daily_url: '"SUN_API_KEY":"test-key"',
                station_location_url: _station_location_payload(latitude=40.761, longitude=-73.864),
                api_url: _timeseries_payload(),
            }
        )
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="NYC",
            display_name="New York",
            timezone="America/New_York",
            target_date=date(2026, 4, 7),
            latitude=40.7128,
            longitude=-74.0060,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/New_York",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KLGA",
                station_name="LaGuardia Airport",
                url=daily_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 4, 10, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "failed"
    assert snapshot.metadata["reason"] == "wunderground_observation_not_yet_available"


def test_official_observation_service_fetches_weather_gov_via_aviationweather_dataserver() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "aviationweather.gov"
        assert request.url.params["stationString"] == "RCTP"
        return httpx.Response(
            200,
            text=(
                "raw_text,station_id,observation_time,latitude,longitude,temp_c\n"
                "METAR RCTP 020700Z, RCTP, 2026-04-02T07:00:00.000Z, 25.0780, 121.2330, 25\n"
                "METAR RCTP 020730Z, RCTP, 2026-04-02T07:30:00.000Z, 25.0780, 121.2330, 24\n"
            ),
            request=request,
        )

    service = TemperatureOfficialObservationService(
        wunderground_provider=WundergroundTemperatureProvider(http_client=_MappedHttpClient({})),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="taipei",
            display_name="Taipei",
            timezone="Asia/Taipei",
            target_date=date(2026, 4, 2),
            latitude=25.0777,
            longitude=121.2328,
            resolution_source=ResolutionSource(
                source_name="weather.gov",
                timezone="Asia/Taipei",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="RCTP",
                url="https://www.weather.gov/wrh/timeseries?site=RCTP",
            ),
        ),
        built_at=datetime(2026, 4, 2, 6, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_bucket_c == 25
    assert snapshot.first_pullback_seen is True
    assert snapshot.observation_finalized is True
    assert snapshot.metadata["adapter"] == "aviationweather_dataserver"


def test_official_observation_service_ignores_pullbacks_before_local_1230() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "aviationweather.gov"
        return httpx.Response(
            200,
            text=(
                "raw_text,station_id,observation_time,latitude,longitude,temp_c\n"
                "METAR LTFM 012220Z, LTFM, 2026-04-01T22:20:00.000Z, 41.2620, 28.7400, 9\n"
                "METAR LTFM 012250Z, LTFM, 2026-04-01T22:50:00.000Z, 41.2620, 28.7400, 10\n"
                "METAR LTFM 020020Z, LTFM, 2026-04-02T00:20:00.000Z, 41.2620, 28.7400, 9\n"
                "METAR LTFM 020820Z, LTFM, 2026-04-02T08:20:00.000Z, 41.2620, 28.7400, 13\n"
                "METAR LTFM 021120Z, LTFM, 2026-04-02T11:20:00.000Z, 41.2620, 28.7400, 13\n"
            ),
            request=request,
        )

    service = TemperatureOfficialObservationService(
        wunderground_provider=WundergroundTemperatureProvider(http_client=_MappedHttpClient({})),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Istanbul",
            display_name="Istanbul",
            timezone="Europe/Istanbul",
            target_date=date(2026, 4, 2),
            latitude=41.2620,
            longitude=28.7400,
            resolution_source=ResolutionSource(
                source_name="weather.gov",
                timezone="Europe/Istanbul",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="LTFM",
                url="https://www.weather.gov/wrh/timeseries?site=LTFM",
            ),
        ),
        built_at=datetime(2026, 4, 2, 11, 52, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_bucket_c == 13
    assert snapshot.first_pullback_seen is False
    assert snapshot.observation_finalized is False


def test_official_observation_service_detects_recent_new_high_breakout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "aviationweather.gov"
        return httpx.Response(
            200,
            text=(
                "raw_text,station_id,observation_time,latitude,longitude,temp_c\n"
                "METAR RCTP 020500Z, RCTP, 2026-04-02T05:00:00.000Z, 25.0780, 121.2330, 15\n"
                "METAR RCTP 020600Z, RCTP, 2026-04-02T06:00:00.000Z, 25.0780, 121.2330, 16\n"
            ),
            request=request,
        )

    service = TemperatureOfficialObservationService(
        wunderground_provider=WundergroundTemperatureProvider(http_client=_MappedHttpClient({})),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="taipei",
            display_name="Taipei",
            timezone="Asia/Taipei",
            target_date=date(2026, 4, 2),
            latitude=25.0777,
            longitude=121.2328,
            resolution_source=ResolutionSource(
                source_name="weather.gov",
                timezone="Asia/Taipei",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="RCTP",
                url="https://www.weather.gov/wrh/timeseries?site=RCTP",
            ),
        ),
        built_at=datetime(2026, 4, 2, 6, 5, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_bucket_c == 16
    assert snapshot.prior_observed_high_bucket_c == 15
    assert snapshot.latest_observed_bucket_c == 16
    assert snapshot.new_high_detected is True
    assert snapshot.new_high_at == datetime(2026, 4, 2, 6, 0, tzinfo=UTC)


def test_ensemble_service_applies_official_observation_constraints() -> None:
    result = TemperatureEnsembleService().build(
        city_key="taipei",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-1",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=datetime(2026, 4, 2, 5, 0, tzinfo=UTC),
                fetched_at=datetime(2026, 4, 2, 5, 0, tzinfo=UTC),
                high_c=Decimal("27.0"),
            )
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-1",
            source_name="wunderground.com",
            target_date=date(2026, 4, 2),
            fetched_at=datetime(2026, 4, 2, 6, 0, tzinfo=UTC),
            status="success",
            observed_high_c=Decimal("25.0"),
            observed_high_bucket_c=25,
            first_pullback_seen=True,
            observation_finalized=True,
        ),
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        built_at=datetime(2026, 4, 2, 6, 0, tzinfo=UTC),
    )

    assert 24 not in result.distribution.probabilities_by_temp_c
    assert result.distribution.probabilities_by_temp_c[25] > Decimal("0.50")
    assert result.distribution.probabilities_by_temp_c[25] > sum(
        probability
        for temp_c, probability in result.distribution.probabilities_by_temp_c.items()
        if temp_c > 25
    )
    assert any(temp_c > 25 for temp_c in result.distribution.probabilities_by_temp_c)
    assert result.distribution.probabilities_by_temp_c[25] < Decimal("1")


def test_official_pullback_enforces_minimum_55_percent_observed_bucket_probability() -> None:
    adjusted = _apply_official_observation_constraints(
        probabilities_by_temp_c={
            25: Decimal("0.01"),
            26: Decimal("0.99"),
        },
        observation=OfficialObservationSnapshot(
            observation_id="obs-floor",
            source_name="wunderground.com",
            target_date=date(2026, 4, 2),
            fetched_at=datetime(2026, 4, 2, 6, 0, tzinfo=UTC),
            status="success",
            observed_high_c=Decimal("25.0"),
            observed_high_bucket_c=25,
            first_pullback_seen=True,
            observation_finalized=True,
        ),
    )

    assert adjusted[25] >= Decimal("0.55")
    assert adjusted[25] == Decimal("0.55")
    assert adjusted[26] == Decimal("0.45")


def test_official_pullback_probability_scales_up_with_larger_temperature_drop() -> None:
    small_pullback = _apply_official_observation_constraints(
        probabilities_by_temp_c={
            17: Decimal("0.01"),
            18: Decimal("0.99"),
        },
        observation=OfficialObservationSnapshot(
            observation_id="obs-small-pullback",
            source_name="wunderground.com",
            target_date=date(2026, 4, 2),
            fetched_at=datetime(2026, 4, 2, 14, 0, tzinfo=UTC),
            status="success",
            observed_high_c=Decimal("17.0"),
            observed_high_bucket_c=17,
            latest_observed_temp_c=Decimal("16.8"),
            latest_observed_bucket_c=17,
            first_pullback_seen=True,
            observation_finalized=True,
        ),
    )
    large_pullback = _apply_official_observation_constraints(
        probabilities_by_temp_c={
            17: Decimal("0.01"),
            18: Decimal("0.99"),
        },
        observation=OfficialObservationSnapshot(
            observation_id="obs-large-pullback",
            source_name="wunderground.com",
            target_date=date(2026, 4, 2),
            fetched_at=datetime(2026, 4, 2, 14, 0, tzinfo=UTC),
            status="success",
            observed_high_c=Decimal("17.0"),
            observed_high_bucket_c=17,
            latest_observed_temp_c=Decimal("16.6"),
            latest_observed_bucket_c=17,
            first_pullback_seen=True,
            observation_finalized=True,
        ),
    )

    assert small_pullback[17] == Decimal("0.660")
    assert large_pullback[17] == Decimal("0.770")
    assert large_pullback[17] > small_pullback[17] > Decimal("0.55")


def test_ensemble_service_uses_only_official_pullback_for_observation_constraints() -> None:
    result = TemperatureEnsembleService().build(
        city_key="madrid",
        target_date=date(2026, 4, 2),
        providers=[
            ProviderForecast(
                provider_forecast_id="pf-1",
                provider_id="open_meteo",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="Open-Meteo",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=datetime(2026, 4, 2, 5, 0, tzinfo=UTC),
                fetched_at=datetime(2026, 4, 2, 5, 0, tzinfo=UTC),
                high_c=Decimal("27.0"),
                hourly_points=[
                    HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 2, 11, 0, tzinfo=UTC), temp_c=Decimal("24.0")),
                    HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 2, 12, 0, tzinfo=UTC), temp_c=Decimal("25.0")),
                    HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 2, 13, 0, tzinfo=UTC), temp_c=Decimal("24.6")),
                ],
                metadata={"timezone": "Europe/Madrid"},
            ),
            ProviderForecast(
                provider_forecast_id="pf-2",
                provider_id="noaa_gfs",
                provider_kind=ProviderKind.PRIMARY,
                provider_name="NOAA GFS",
                status=ProviderStatus.SUCCESS,
                lifecycle_state=ForecastLifecycleState.NORMALIZED,
                provider_timestamp=datetime(2026, 4, 2, 5, 0, tzinfo=UTC),
                fetched_at=datetime(2026, 4, 2, 5, 0, tzinfo=UTC),
                high_c=Decimal("28.0"),
                hourly_points=[
                    HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 2, 11, 0, tzinfo=UTC), temp_c=Decimal("24.5")),
                    HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 2, 12, 0, tzinfo=UTC), temp_c=Decimal("25.2")),
                    HourlyTemperaturePoint(ts_utc=datetime(2026, 4, 2, 13, 0, tzinfo=UTC), temp_c=Decimal("24.7")),
                ],
                metadata={"timezone": "Europe/Madrid"},
            ),
        ],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-1",
            source_name="wunderground.com",
            target_date=date(2026, 4, 2),
            fetched_at=datetime(2026, 4, 2, 6, 0, tzinfo=UTC),
            status="success",
            observed_high_c=Decimal("25.0"),
            observed_high_bucket_c=25,
            first_pullback_seen=True,
            observation_finalized=True,
        ),
        config=TemperatureForecastConfig(providers=["open_meteo", "noaa_gfs"], min_quorum=1),
        built_at=datetime(2026, 4, 2, 6, 0, tzinfo=UTC),
    )

    assert 24 not in result.distribution.probabilities_by_temp_c
    assert result.distribution.probabilities_by_temp_c[25] > Decimal("0")
    assert any(temp_c > 25 for temp_c in result.distribution.probabilities_by_temp_c)
    assert result.distribution.probabilities_by_temp_c[25] < Decimal("1")
