import json
import os
from datetime import UTC, date, datetime, time
from decimal import Decimal

import httpx

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.forecast import ForecastRequest, TemperatureOfficialObservationService
from pm_path_arb.temperature.forecast.observations import (
    _WUNDERGROUND_PULLBACK_LOCAL_TIME_BY_CITY_KEY,
    _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY,
    _normalize_city_key_for_mapping,
    _official_observed_bucket_stop_loss_start_local_time,
    _official_pullback_breakout_start_local_time,
    _official_pullback_effective_local_time,
    _metar_cloud_summary,
    _metar_weather_summary,
    _round_temperature_bucket,
    _temperature_trend_signal,
    _uses_delayed_wunderground_pullback_trigger,
    _wunderground_same_day_observation_mode,
)
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint, ResolutionSource
from pm_path_arb.temperature.models.forecasts import OfficialObservationSnapshot, ProviderForecast
from pm_path_arb.temperature.forecast.ensemble import (
    TemperatureEnsembleService,
    _apply_official_observation_constraints,
)
from pm_path_arb.temperature.config import TemperatureForecastConfig
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderKind, ProviderStatus, TemperatureMetric
from pm_path_arb.weather.models import (
    HourlyTemperaturePoint as WeatherHourlyTemperaturePoint,
    TemperatureReference,
)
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


def _station_timeseries_url(*, station_code: str, country_code: str) -> str:
    return (
        f"https://api.weather.com/v1/location/{station_code}%3A9%3A{country_code}"
        "/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )


def _station_historical_url(*, station_code: str, country_code: str, target_date: date) -> str:
    return (
        f"https://api.weather.com/v1/location/{station_code}%3A9%3A{country_code}"
        "/observations/historical.json"
        f"?apiKey=test-key&units=e&startDate={target_date.strftime('%Y%m%d')}&endDate={target_date.strftime('%Y%m%d')}"
    )


def _site_observation_url(*, latitude: float, longitude: float) -> str:
    return (
        "https://api.weather.com/v1/geocode/"
        f"{latitude}/{longitude}/observations.json"
        "?language=en-US&units=e&apiKey=test-key"
    )


def _timeseries_observation(
    local_time: str,
    *,
    temp: int,
    feels_like: int | None = None,
    phrase: str = "Sunny",
    obs_id: str | None = None,
) -> dict[str, object]:
    local_dt = datetime.fromisoformat(local_time)
    observation = {
        "valid_time_gmt": int(local_dt.astimezone(UTC).timestamp()),
        "temp": temp,
        "feels_like": temp if feels_like is None else feels_like,
        "wx_phrase": phrase,
    }
    if obs_id is not None:
        observation["obs_id"] = obs_id
    return observation


def _site_observation(
    local_time: str,
    *,
    temp: int,
    feels_like: int | None = None,
    phrase: str = "Sunny",
    station_key: str | None = None,
) -> str:
    local_dt = datetime.fromisoformat(local_time)
    payload = {
        "observation": {
            "valid_time_gmt": int(local_dt.astimezone(UTC).timestamp()),
            "temp": temp,
            "feels_like": temp if feels_like is None else feels_like,
            "wx_phrase": phrase,
        }
    }
    if station_key is not None:
        payload["observation"]["key"] = station_key
    return json.dumps(payload)


def _weather_hourly_point(local_time: str, *, temp: int) -> WeatherHourlyTemperaturePoint:
    local_dt = datetime.fromisoformat(local_time)
    temperature_f = Decimal(str(temp))
    temperature_c = ((temperature_f - Decimal("32")) * Decimal("5") / Decimal("9")).quantize(
        Decimal("0.001")
    )
    return WeatherHourlyTemperaturePoint(
        local_time=local_dt,
        temperature_f=temperature_f,
        temperature_c=temperature_c,
    )


def _temperature_reference(
    *,
    target_date: date,
    source_url: str,
    hourly_source_url: str,
    points: list[WeatherHourlyTemperaturePoint],
) -> TemperatureReference:
    high_f = max(point.temperature_f for point in points)
    high_c = max(point.temperature_c for point in points)
    return TemperatureReference(
        target_date=target_date,
        source_url=source_url,
        source_unit="F",
        high_f=high_f,
        high_c=high_c,
        hourly_source_url=hourly_source_url,
        hourly_high_f=high_f,
        hourly_high_c=high_c,
        hourly_points=points,
        fetched_at=datetime(2026, 4, 7, 18, 0, tzinfo=UTC),
    )


def test_wunderground_same_day_observation_mode_matches_discovered_city_key_spellings() -> None:
    expected_by_city_key = {
        "Amsterdam",
        "Austin",
        "Beijing",
        "Buenos Aires",
        "Chengdu",
        "Chicago",
        "Dallas",
        "Denver",
        "Kuala Lumpur",
        "Los Angeles",
        "london",
        "Madrid",
        "Miami",
        "Mexico City",
        "Milan",
        "Munich",
        "NYC",
        "Paris",
        "Seattle",
        "Seoul",
        "singapore",
        "shanghai",
        "Shenzhen",
        "taipei",
        "Tokyo",
        "Toronto",
        "Warsaw",
        "Wellington",
        "Atlanta",
        "Houston",
        "San Francisco",
        "Panama City",
        "chongqing",
        "wuhan",
        "lucknow",
        "Ankara",
        "busan",
        "helsinki",
        "sao paulo",
        "jakarta",
        "Cape Town",
        "Lagos",
        "Jeddah",
    }

    for city_key in expected_by_city_key:
        assert _wunderground_same_day_observation_mode(city_key=city_key) == "historical_json"

    assert _wunderground_same_day_observation_mode(city_key="  Mexico   City  ") == "historical_json"
    assert _wunderground_same_day_observation_mode(city_key="  Shenzhen  ") == "historical_json"


def test_wunderground_same_day_observation_mode_map_uses_normalized_keys() -> None:
    for city_key in _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY:
        assert city_key == _normalize_city_key_for_mapping(city_key)

    expected_normalized_keys = {
        "amsterdam",
        "ankara",
        "atlanta",
        "austin",
        "beijing",
        "buenos aires",
        "busan",
        "cape town",
        "chengdu",
        "chicago",
        "chongqing",
        "dallas",
        "denver",
        "helsinki",
        "houston",
        "jakarta",
        "jeddah",
        "kuala lumpur",
        "lagos",
        "los angeles",
        "london",
        "lucknow",
        "madrid",
        "mexico city",
        "miami",
        "milan",
        "munich",
        "nyc",
        "panama city",
        "paris",
        "san francisco",
        "sao paulo",
        "seattle",
        "seoul",
        "shanghai",
        "shenzhen",
        "singapore",
        "taipei",
        "tokyo",
        "toronto",
        "warsaw",
        "wellington",
    }

    assert expected_normalized_keys <= set(_WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY)


def test_delayed_wunderground_pullback_trigger_applies_only_to_listed_cities() -> None:
    assert _uses_delayed_wunderground_pullback_trigger(city_key="taipei") is True
    assert _uses_delayed_wunderground_pullback_trigger(city_key="  Mexico   City  ") is True
    assert _uses_delayed_wunderground_pullback_trigger(city_key="phoenix") is False


def test_official_pullback_times_can_be_city_specific() -> None:
    assert _official_pullback_effective_local_time(
        city_key="shanghai",
        source_name="wunderground.com",
    ) == time(hour=14, minute=30)
    assert _official_pullback_breakout_start_local_time(
        city_key="shanghai",
        source_name="wunderground.com",
    ) == time(hour=14, minute=30)
    assert _official_pullback_effective_local_time(
        city_key="london",
        source_name="wunderground.com",
    ) == time(hour=16, minute=30)
    assert _official_pullback_effective_local_time(
        city_key="Los Angeles",
        source_name="wunderground.com",
    ) == time(hour=13)
    assert _official_pullback_effective_local_time(
        city_key="taipei",
        source_name="wunderground.com",
    ) == time(hour=17)
    assert _official_pullback_breakout_start_local_time(
        city_key="phoenix",
        source_name="wunderground.com",
    ) == time(hour=13)


def test_official_observed_bucket_stop_loss_start_time_uses_city_profile_when_earlier() -> None:
    assert _official_observed_bucket_stop_loss_start_local_time(
        city_key="shanghai",
        source_name="wunderground.com",
        default_start_local_time=time(hour=13),
    ) == time(hour=11, minute=30)
    assert _official_observed_bucket_stop_loss_start_local_time(
        city_key="london",
        source_name="wunderground.com",
        default_start_local_time=time(hour=13),
    ) == time(hour=13)
    assert _official_observed_bucket_stop_loss_start_local_time(
        city_key="phoenix",
        source_name="wunderground.com",
        default_start_local_time=time(hour=12),
    ) == time(hour=12)


def test_wunderground_pullback_time_map_uses_normalized_keys_and_covers_same_day_cities() -> None:
    for city_key in _WUNDERGROUND_PULLBACK_LOCAL_TIME_BY_CITY_KEY:
        assert city_key == _normalize_city_key_for_mapping(city_key)

    assert set(_WUNDERGROUND_PULLBACK_LOCAL_TIME_BY_CITY_KEY) == set(
        _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY
    )


def test_temperature_bucket_rounding_uses_six_seven_rule() -> None:
    assert _round_temperature_bucket(Decimal("17.699")) == 17
    assert _round_temperature_bucket(Decimal("17.700")) == 18
    assert _round_temperature_bucket(Decimal("17.778")) == 18
    assert _round_temperature_bucket(Decimal("26.667")) == 26


class _FakeRoutedWundergroundProvider:
    def __init__(
        self,
        *,
        hourly_history_reference: TemperatureReference,
        observation_timeseries_reference: TemperatureReference,
        site_observation_reference: TemperatureReference | None = None,
        historical_observation_reference: TemperatureReference | None = None,
    ) -> None:
        self.hourly_history_reference = hourly_history_reference
        self.observation_timeseries_reference = observation_timeseries_reference
        self.site_observation_reference = site_observation_reference or _temperature_reference(
            target_date=observation_timeseries_reference.target_date,
            source_url=observation_timeseries_reference.source_url,
            hourly_source_url="fake://site-based",
            points=[observation_timeseries_reference.hourly_points[-1]],
        )
        self.historical_observation_reference = historical_observation_reference or (
            observation_timeseries_reference.model_copy(
                update={"hourly_source_url": "fake://historical-json"}
            )
        )
        self.hourly_history_calls = 0
        self.observation_timeseries_calls = 0
        self.site_observation_calls = 0
        self.historical_observation_calls = 0

    def fetch_hourly_history(self, *, city, target_date, source_url=None) -> TemperatureReference:
        del city, target_date, source_url
        self.hourly_history_calls += 1
        return self.hourly_history_reference

    def fetch_observation_timeseries(self, *, city, target_date, source_url=None) -> TemperatureReference:
        del city, target_date, source_url
        self.observation_timeseries_calls += 1
        return self.observation_timeseries_reference

    def fetch_site_observation(
        self,
        *,
        city,
        target_date,
        source_url=None,
        latitude=None,
        longitude=None,
        expected_station_code=None,
    ) -> TemperatureReference:
        del city, target_date, source_url, latitude, longitude, expected_station_code
        self.site_observation_calls += 1
        return self.site_observation_reference

    def fetch_historical_observations(self, *, city, target_date, source_url=None) -> TemperatureReference:
        del city, target_date, source_url
        self.historical_observation_calls += 1
        return self.historical_observation_reference


def _assert_routed_wunderground_snapshot(
    *,
    city_key: str,
    display_name: str,
    timezone_name: str,
    target_date: date,
    latitude: float,
    longitude: float,
    station_id: str,
    station_name: str,
    source_url: str,
    built_at: datetime,
    expected_mode: str,
    expected_high_c: Decimal,
    expected_high_bucket_c: int,
    hourly_points: list[tuple[str, int]],
    timeseries_points: list[tuple[str, int]],
) -> None:
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[_weather_hourly_point(local_time, temp=temp) for local_time, temp in hourly_points],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[_weather_hourly_point(local_time, temp=temp) for local_time, temp in timeseries_points],
        ),
        historical_observation_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://historical-json",
            points=[_weather_hourly_point(local_time, temp=temp) for local_time, temp in timeseries_points],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key=city_key,
            display_name=display_name,
            timezone=timezone_name,
            target_date=target_date,
            latitude=latitude,
            longitude=longitude,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone=timezone_name,
                metric=TemperatureMetric.DAILY_HIGH,
                station_id=station_id,
                station_name=station_name,
                url=source_url,
            ),
        ),
        built_at=built_at,
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == expected_high_c
    assert snapshot.observed_high_bucket_c == expected_high_bucket_c
    assert snapshot.metadata["observation_mode"] == expected_mode
    if expected_mode == "hourly_history":
        assert snapshot.metadata["hourly_source_url"] == "fake://hourly-history"
        assert provider.hourly_history_calls == 1
        assert provider.observation_timeseries_calls == 0
        assert provider.site_observation_calls == 0
        assert provider.historical_observation_calls == 0
    elif expected_mode == "historical_json":
        assert snapshot.metadata["hourly_source_url"] == "fake://historical-json"
        assert provider.hourly_history_calls == 0
        assert provider.observation_timeseries_calls == 0
        assert provider.site_observation_calls == 0
        assert provider.historical_observation_calls == 1
    else:
        assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
        assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
        assert provider.hourly_history_calls == 0
        assert provider.observation_timeseries_calls == 1
        assert provider.site_observation_calls == 1
        assert provider.historical_observation_calls == 0


def test_official_observation_service_builds_wunderground_snapshot_and_detects_pullback() -> None:
    daily_url = "https://www.wunderground.com/history/daily/tw/taipei/RCTP"
    dated_daily_url = f"{daily_url}/date/2026-04-02"
    api_url = _station_timeseries_url(station_code="RCTP", country_code="TW")
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-02T16:00:00+08:00", temp=74, obs_id="RCTP"),
        _timeseries_observation("2026-04-02T17:00:00+08:00", temp=77, obs_id="RCTP"),
        _timeseries_observation("2026-04-02T18:00:00+08:00", temp=75, obs_id="RCTP"),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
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
        built_at=datetime(2026, 4, 2, 10, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_bucket_c == 25
    assert snapshot.first_pullback_seen is True
    assert [point.condition for point in snapshot.hourly_points] == ["Sunny", "Sunny", "Sunny"]
    assert {point.weather_source for point in snapshot.hourly_points} == {"wunderground.com"}
    assert snapshot.observation_finalized is True
    assert snapshot.latest_observed_temp_c == Decimal("23.889")


def test_official_observation_service_records_supplementary_aviationweather_metar_for_wunderground(
    tmp_path,
) -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/tx/dallas/KDAL"
    dated_daily_url = f"{daily_url}/date/2026-04-28"
    api_url = _station_timeseries_url(station_code="KDAL", country_code="US")
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-28T12:53:00-05:00", temp=81, phrase="Haze", obs_id="KDAL"),
        _timeseries_observation(
            "2026-04-28T13:53:00-05:00",
            temp=82,
            phrase="Mostly Cloudy",
            obs_id="KDAL",
        ),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
                api_url: history_payload,
            }
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "aviationweather.gov"
        assert request.url.params["stationString"] == "KDAL"
        assert request.extensions["timeout"] == {
            "connect": 2.5,
            "read": 2.5,
            "write": 2.5,
            "pool": 2.5,
        }
        return httpx.Response(
            200,
            text=(
                "raw_text,station_id,observation_time,latitude,longitude,temp_c\n"
                "METAR KDAL 281753Z 18011KT 6SM HZ SCT020 BKN055 OVC220 27/20 A2992, "
                "KDAL, 2026-04-28T17:53:00.000Z, 32.8471, -96.8518, 27\n"
                "METAR KDAL 281853Z 17012KT 6SM HZ BKN020 BKN055 OVC220 28/20 A2991, "
                "KDAL, 2026-04-28T18:53:00.000Z, 32.8471, -96.8518, 28\n"
            ),
            request=request,
        )

    audit_path = tmp_path / "official_observations.jsonl"
    service = TemperatureOfficialObservationService(
        wunderground_provider=provider,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        observation_audit_jsonl=audit_path,
        supplementary_observation_sources=("aviationweather",),
        supplementary_observation_timeout_seconds=2.5,
        supplementary_observation_alert_delta_c=Decimal("0.1"),
    )

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="dallas",
            display_name="Dallas",
            timezone="America/Chicago",
            target_date=date(2026, 4, 28),
            latitude=32.8471,
            longitude=-96.8518,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Chicago",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KDAL",
                url=daily_url,
            ),
        ),
        built_at=datetime(2026, 4, 28, 19, 3, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert [point.condition for point in snapshot.hourly_points] == ["Haze", "Mostly Cloudy"]

    supplement = snapshot.metadata["supplementary_observations"][0]
    assert supplement["source_name"] == "aviationweather.gov"
    assert supplement["station_id"] == "KDAL"
    assert supplement["status"] == "success"
    assert supplement["timeout_seconds"] == 2.5
    assert supplement["latest_raw_report"] == (
        "METAR KDAL 281853Z 17012KT 6SM HZ BKN020 BKN055 OVC220 28/20 A2991"
    )
    assert supplement["latest_cloud_cover_text"] == "BKN020 BKN055 OVC220"
    assert supplement["latest_cloud_base_ft"] == 2000
    assert supplement["latest_metar"] == {
        "wind_direction": "170",
        "wind_direction_degrees": 170,
        "wind_speed_kt": 12,
        "visibility_sm": "6",
        "weather_codes": ["HZ"],
        "temperature_c": "28",
        "dewpoint_c": "20",
        "dewpoint_spread_c": "8",
        "altimeter_inhg": "29.91",
        "pressure_hpa": "1012.9",
    }
    assert supplement["official_high_delta_c"] == "0.222"
    assert supplement["temperature_delta_alert"] is True
    trend_signal = supplement["temperature_trend_signal"]
    assert trend_signal["basis"] == "audit_only"
    assert trend_signal["direction"] == "warming"
    assert trend_signal["warming_evidence_count"] == 3
    assert trend_signal["cooling_evidence_count"] == 1
    assert [
        (item["name"], item["direction"], item["source_name"])
        for item in trend_signal["evidence"]
    ] == [
        ("latest_observation_change", "warming", "wunderground.com"),
        ("latest_observation_at_observed_high", "supporting", "wunderground.com"),
        ("latest_observation_change", "warming", "aviationweather.gov"),
        ("latest_observation_at_observed_high", "supporting", "aviationweather.gov"),
        ("supplementary_latest_vs_official", "warming", "aviationweather.gov"),
        ("latest_cloud_signal", "cooling", "aviationweather.gov"),
    ]
    assert snapshot.metadata["temperature_trend_signal"] == trend_signal
    assert supplement["alerts"] == [
        {
            "type": "supplementary_observation_temperature_delta",
            "severity": "warning",
            "source_name": "aviationweather.gov",
            "station_id": "KDAL",
            "threshold_c": "0.1",
            "threshold_f": "0.180",
            "latest_observed_at": "2026-04-28T18:53:00+00:00",
            "triggered_deltas": [
                {
                    "name": "observed_high",
                    "delta_c": "0.222",
                    "abs_delta_c": "0.222",
                    "delta_f": "0.400",
                    "abs_delta_f": "0.400",
                },
                {
                    "name": "latest_observed",
                    "delta_c": "0.222",
                    "abs_delta_c": "0.222",
                    "delta_f": "0.400",
                    "abs_delta_f": "0.400",
                },
            ],
        }
    ]
    assert supplement["hourly_points"][-1]["raw_report"] == (
        "METAR KDAL 281853Z 17012KT 6SM HZ BKN020 BKN055 OVC220 28/20 A2991"
    )
    assert supplement["hourly_points"][-1]["condition"] == "HZ"
    assert supplement["hourly_points"][-1]["metadata"]["cloud_layers"] == [
        {"token": "BKN020", "cover": "BKN", "base_ft": 2000},
        {"token": "BKN055", "cover": "BKN", "base_ft": 5500},
        {"token": "OVC220", "cover": "OVC", "base_ft": 22000},
    ]
    assert supplement["hourly_points"][-1]["metadata"]["metar"] == supplement["latest_metar"]
    daily_audit_path = tmp_path / "official_observations.2026-04-28.jsonl"
    audit_records = [
        json.loads(line) for line in daily_audit_path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(audit_records) == 1
    audit_record = audit_records[0]
    assert audit_record["record_type"] == "temperature_official_observation"
    assert audit_record["city_key"] == "dallas"
    assert audit_record["snapshot"]["status"] == "success"
    assert audit_record["snapshot"]["metadata"]["supplementary_observations"][0][
        "latest_raw_report"
    ] == "METAR KDAL 281853Z 17012KT 6SM HZ BKN020 BKN055 OVC220 28/20 A2991"
    assert audit_record["snapshot"]["metadata"]["supplementary_observation_alerts"] == supplement[
        "alerts"
    ]
    assert audit_record["snapshot"]["metadata"]["temperature_trend_signal"] == trend_signal


def test_official_observation_service_keeps_only_seven_days_of_audit_files(tmp_path) -> None:
    audit_path = tmp_path / "official_observations.jsonl"
    expired_path = tmp_path / "official_observations.2026-04-30.jsonl"
    oldest_kept_path = tmp_path / "official_observations.2026-05-01.jsonl"
    unrelated_path = tmp_path / "official_observations.backup.jsonl"
    legacy_path = audit_path

    expired_path.write_text('{"created_at":"2026-04-30T00:00:00+00:00"}\n', encoding="utf-8")
    oldest_kept_path.write_text('{"created_at":"2026-05-01T00:00:00+00:00"}\n', encoding="utf-8")
    unrelated_path.write_text("keep me\n", encoding="utf-8")
    legacy_path.write_text("legacy\n", encoding="utf-8")
    legacy_mtime = datetime(2026, 4, 29, 12, tzinfo=UTC).timestamp()
    os.utime(legacy_path, (legacy_mtime, legacy_mtime))

    service = TemperatureOfficialObservationService(observation_audit_jsonl=audit_path)
    request = ForecastRequest(
        city_key="dallas",
        display_name="Dallas",
        timezone="America/Chicago",
        target_date=date(2026, 5, 7),
        latitude=32.8471,
        longitude=-96.8518,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Chicago",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KDAL",
            url="https://www.wunderground.com/history/daily/us/tx/dallas/KDAL",
        ),
    )
    snapshot = OfficialObservationSnapshot(
        observation_id="KDAL:2026-05-07",
        source_name="wunderground.com",
        target_date=date(2026, 5, 7),
        fetched_at=datetime(2026, 5, 7, 12, tzinfo=UTC),
        observed_high_c=Decimal("22"),
    )

    service._append_observation_audit(
        request=request,
        built_at=datetime(2026, 5, 7, 12, tzinfo=UTC),
        snapshot=snapshot,
    )

    current_path = tmp_path / "official_observations.2026-05-07.jsonl"
    assert current_path.exists()
    assert not expired_path.exists()
    assert not legacy_path.exists()
    assert oldest_kept_path.exists()
    assert unrelated_path.exists()


def test_official_observation_service_records_supplementary_aviationweather_timeout() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/tx/dallas/KDAL"
    dated_daily_url = f"{daily_url}/date/2026-04-28"
    api_url = _station_timeseries_url(station_code="KDAL", country_code="US")
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-28T12:53:00-05:00", temp=81, obs_id="KDAL"),
        _timeseries_observation("2026-04-28T13:53:00-05:00", temp=82, obs_id="KDAL"),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
                api_url: history_payload,
            }
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow aviationweather", request=request)

    service = TemperatureOfficialObservationService(
        wunderground_provider=provider,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        supplementary_observation_sources=("aviationweather",),
        supplementary_observation_timeout_seconds=1.0,
    )

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="dallas",
            display_name="Dallas",
            timezone="America/Chicago",
            target_date=date(2026, 4, 28),
            latitude=32.8471,
            longitude=-96.8518,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Chicago",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KDAL",
                url=daily_url,
            ),
        ),
        built_at=datetime(2026, 4, 28, 19, 3, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_bucket_c == 28
    supplement = snapshot.metadata["supplementary_observations"][0]
    assert supplement["status"] == "timeout"
    assert supplement["timeout_seconds"] == 1.0
    assert supplement["reason"] == "slow aviationweather"


def test_metar_cloud_summary_preserves_convective_cloud_modifiers() -> None:
    cloud_cover_text, cloud_base_ft, cloud_layers = _metar_cloud_summary(
        "METAR KDAL 281853Z 17012KT 6SM SCT030TCU BKN050CB OVC220 28/20 A2991"
    )

    assert cloud_cover_text == "SCT030TCU BKN050CB OVC220"
    assert cloud_base_ft == 3000
    assert cloud_layers == [
        {"token": "SCT030TCU", "cover": "SCT", "base_ft": 3000, "modifier": "TCU"},
        {"token": "BKN050CB", "cover": "BKN", "base_ft": 5000, "modifier": "CB"},
        {"token": "OVC220", "cover": "OVC", "base_ft": 22000},
    ]


def test_metar_weather_summary_parses_trend_inputs() -> None:
    summary = _metar_weather_summary(
        "METAR KDAL 281853Z 17012G24KT 1 1/2SM -RA BR BKN008 18/17 Q1016"
    )

    assert summary == {
        "wind_direction": "170",
        "wind_direction_degrees": 170,
        "wind_speed_kt": 12,
        "wind_gust_kt": 24,
        "visibility_sm": "1.5",
        "weather_codes": ["-RA", "BR"],
        "temperature_c": "18",
        "dewpoint_c": "17",
        "dewpoint_spread_c": "1",
        "pressure_hpa": "1016",
        "altimeter_inhg": "30",
    }


def test_temperature_trend_signal_records_cooling_evidence_chain() -> None:
    official_points = [
        HourlyTemperaturePoint(
            ts_utc=datetime(2026, 4, 28, 17, 53, tzinfo=UTC),
            temp_c=Decimal("29.0"),
        ),
        HourlyTemperaturePoint(
            ts_utc=datetime(2026, 4, 28, 18, 53, tzinfo=UTC),
            temp_c=Decimal("28.5"),
        ),
    ]
    supplementary_points = [
        HourlyTemperaturePoint(
            ts_utc=datetime(2026, 4, 28, 17, 53, tzinfo=UTC),
            temp_c=Decimal("29.0"),
            weather_source="aviationweather.gov",
        ),
        HourlyTemperaturePoint(
            ts_utc=datetime(2026, 4, 28, 18, 53, tzinfo=UTC),
            temp_c=Decimal("28.0"),
            cloud_cover_text="BKN020",
            cloud_base_ft=2000,
            weather_source="aviationweather.gov",
            metadata={
                "cloud_layers": [
                    {"token": "BKN020", "cover": "BKN", "base_ft": 2000},
                ]
            },
        ),
    ]

    signal = _temperature_trend_signal(
        built_at=datetime(2026, 4, 28, 19, 3, tzinfo=UTC),
        timezone_name="America/Chicago",
        official_points=official_points,
        supplementary_points=supplementary_points,
        official_observed_high_c=Decimal("29.0"),
        supplementary_observed_high_c=Decimal("29.0"),
        supplementary_latest_vs_official_delta_c=Decimal("-0.5"),
    )

    assert signal["basis"] == "audit_only"
    assert signal["direction"] == "cooling"
    assert signal["warming_evidence_count"] == 0
    assert signal["cooling_evidence_count"] == 6
    assert [
        (item["name"], item["direction"], item["source_name"])
        for item in signal["evidence"]
    ] == [
        ("latest_observation_change", "cooling", "wunderground.com"),
        ("latest_observation_below_observed_high", "cooling", "wunderground.com"),
        ("latest_observation_change", "cooling", "aviationweather.gov"),
        ("latest_observation_below_observed_high", "cooling", "aviationweather.gov"),
        ("supplementary_latest_vs_official", "cooling", "aviationweather.gov"),
        ("latest_cloud_signal", "cooling", "aviationweather.gov"),
    ]


def test_temperature_trend_signal_records_metar_weather_evidence() -> None:
    official_points = [
        HourlyTemperaturePoint(
            ts_utc=datetime(2026, 4, 28, 18, 53, tzinfo=UTC),
            temp_c=Decimal("18.0"),
        ),
    ]
    supplementary_points = [
        HourlyTemperaturePoint(
            ts_utc=datetime(2026, 4, 28, 18, 53, tzinfo=UTC),
            temp_c=Decimal("18.0"),
            weather_source="aviationweather.gov",
            metadata={
                "metar": _metar_weather_summary(
                    "METAR KDAL 281853Z 17012G24KT 1 1/2SM -RA BR BKN008 18/17 Q1016"
                )
            },
        )
    ]

    signal = _temperature_trend_signal(
        built_at=datetime(2026, 4, 28, 19, 3, tzinfo=UTC),
        timezone_name="America/Chicago",
        official_points=official_points,
        supplementary_points=supplementary_points,
        official_observed_high_c=None,
        supplementary_observed_high_c=None,
        supplementary_latest_vs_official_delta_c=Decimal("0"),
    )

    assert signal["direction"] == "cooling"
    assert [
        (item["name"], item["direction"], item["source_name"])
        for item in signal["evidence"]
    ] == [
        ("latest_metar_weather_signal", "cooling", "aviationweather.gov"),
    ]
    assert signal["evidence"][0]["reasons"] == [
        "precipitation_fog_or_convective_weather",
        "restricted_visibility",
        "near_saturated_air",
    ]


def test_official_observation_service_ignores_wunderground_pullbacks_before_local_1500() -> None:
    daily_url = "https://www.wunderground.com/history/daily/tw/taipei/RCTP"
    dated_daily_url = f"{daily_url}/date/2026-04-02"
    api_url = _station_timeseries_url(station_code="RCTP", country_code="TW")
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-02T13:00:00+08:00", temp=74, obs_id="RCTP"),
        _timeseries_observation("2026-04-02T14:00:00+08:00", temp=77, obs_id="RCTP"),
        _timeseries_observation("2026-04-02T14:30:00+08:00", temp=75, obs_id="RCTP"),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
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
        built_at=datetime(2026, 4, 2, 6, 40, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_bucket_c == 25
    assert snapshot.first_pullback_seen is False
    assert snapshot.observation_finalized is False


def test_official_observation_service_uses_shanghai_specific_wunderground_pullback_time() -> None:
    daily_url = "https://www.wunderground.com/history/daily/cn/shanghai/ZSPD"
    dated_daily_url = f"{daily_url}/date/2026-04-02"
    api_url = _station_timeseries_url(station_code="ZSPD", country_code="CN")
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-02T14:00:00+08:00", temp=64, obs_id="ZSPD"),
        _timeseries_observation("2026-04-02T14:30:00+08:00", temp=63, obs_id="ZSPD"),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
                api_url: history_payload,
            }
        )
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="shanghai",
            display_name="Shanghai",
            timezone="Asia/Shanghai",
            target_date=date(2026, 4, 2),
            latitude=31.15,
            longitude=121.803,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Shanghai",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="ZSPD",
                station_name="Shanghai Pudong International Airport",
                url=daily_url,
            ),
        ),
        built_at=datetime(2026, 4, 2, 6, 40, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_bucket_c == 18
    assert snapshot.first_pullback_seen is True
    assert snapshot.first_pullback_at == datetime(2026, 4, 2, 6, 30, tzinfo=UTC)


def test_wunderground_same_day_observation_ignores_future_hourly_points() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ga/atlanta/KATL"
    dated_daily_url = f"{daily_url}/date/2026-04-03"
    api_url = _station_timeseries_url(station_code="KATL", country_code="US")
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-03T10:00:00-04:00", temp=71, obs_id="KATL"),
        _timeseries_observation("2026-04-03T11:00:00-04:00", temp=72, obs_id="KATL"),
        _timeseries_observation("2026-04-03T16:00:00-04:00", temp=83, obs_id="KATL"),
        _timeseries_observation("2026-04-03T17:00:00-04:00", temp=80, obs_id="KATL"),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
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


def test_wunderground_same_day_observation_rounds_bucket_before_breakout() -> None:
    daily_url = "https://www.wunderground.com/history/daily/es/madrid/LEMD"
    dated_daily_url = f"{daily_url}/date/2026-04-04"
    api_url = _station_timeseries_url(station_code="LEMD", country_code="ES")
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-04T17:00:00+02:00", temp=74, obs_id="LEMD"),
        _timeseries_observation("2026-04-04T18:00:00+02:00", temp=75, obs_id="LEMD"),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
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
    assert snapshot.reference_unit == "F"
    assert snapshot.observed_high_c == Decimal("23.889")
    assert snapshot.observed_high_ref == Decimal("75.000")
    assert snapshot.observed_high_bucket_c == 24
    assert snapshot.latest_observed_temp_ref == Decimal("75.000")
    assert snapshot.latest_observed_bucket_c == 24
    assert snapshot.prior_observed_high_bucket_c == 23
    assert snapshot.new_high_detected is True


def test_wunderground_same_day_observation_fails_when_only_future_points_exist() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ga/atlanta/KATL"
    dated_daily_url = f"{daily_url}/date/2026-04-03"
    api_url = _station_timeseries_url(station_code="KATL", country_code="US")
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-03T16:00:00-04:00", temp=83, obs_id="KATL"),
        _timeseries_observation("2026-04-03T17:00:00-04:00", temp=80, obs_id="KATL"),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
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
    api_url = _station_timeseries_url(station_code="KLAX", country_code="US")
    daily_html = (
        '"SUN_API_KEY":"test-key",'
        '"calendarDayTemperatureMax":[88],'
        '"temperatureMax":[88],'
        '"validTimeLocal":["2026-04-06T07:00:00-0700"]'
    )
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-05T23:53:00-07:00", temp=63, phrase="Cloudy", obs_id="KLAX"),
        _timeseries_observation("2026-04-06T10:53:00-07:00", temp=75, phrase="Mostly Cloudy", obs_id="KLAX"),
        _timeseries_observation("2026-04-06T11:53:00-07:00", temp=77, phrase="Mostly Cloudy", obs_id="KLAX"),
        _timeseries_observation("2026-04-06T14:53:00-07:00", temp=88, phrase="Hot", obs_id="KLAX"),
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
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


def test_wunderground_same_day_observation_merges_timeseries_with_sitebased_latest_point() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ca/los-angeles/KLAX"
    dated_daily_url = f"{daily_url}/date/2026-04-06"
    timeseries_url = _station_timeseries_url(station_code="KLAX", country_code="US")
    site_url = _site_observation_url(latitude=33.9416, longitude=-118.4085)
    daily_html = '"SUN_API_KEY":"test-key"'
    history_payload = _timeseries_payload(
        _timeseries_observation("2026-04-06T10:53:00-07:00", temp=75, phrase="Mostly Cloudy", obs_id="KLAX"),
        _timeseries_observation("2026-04-06T11:53:00-07:00", temp=77, phrase="Mostly Cloudy", obs_id="KLAX"),
    )
    site_payload = _site_observation(
        "2026-04-06T12:07:00-07:00",
        temp=80,
        phrase="Hot",
        station_key="KLAX",
    )
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: daily_html,
                daily_url: daily_html,
                timeseries_url: history_payload,
                site_url: site_payload,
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
                latitude=33.9416,
                longitude=-118.4085,
            ),
        ),
        built_at=datetime(2026, 4, 6, 19, 10, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == timeseries_url
    assert snapshot.metadata["site_observation_source_url"] == site_url
    assert snapshot.metadata["hourly_point_count"] == 3
    assert snapshot.metadata["timeseries_point_count"] == 2
    assert snapshot.metadata["site_observation_point_count"] == 1
    assert snapshot.observed_high_c == Decimal("26.667")
    assert snapshot.observed_high_bucket_c == 26
    assert snapshot.latest_observed_temp_c == Decimal("26.667")
    assert snapshot.latest_observed_bucket_c == 26
    assert snapshot.new_high_detected is True


def test_wunderground_same_day_observation_reuses_fresh_site_point_between_fast_polls() -> None:
    target_date = date(2026, 4, 6)
    source_url = "https://www.wunderground.com/history/daily/us/ca/los-angeles/KLAX"

    class _FastPollSameDayProvider:
        def __init__(self) -> None:
            self.timeseries_reference = _temperature_reference(
                target_date=target_date,
                source_url=source_url,
                hourly_source_url="fake://timeseries",
                points=[
                    _weather_hourly_point("2026-04-06T10:53:00-07:00", temp=75),
                    _weather_hourly_point("2026-04-06T11:53:00-07:00", temp=77),
                ],
            )
            self.site_observation_reference = _temperature_reference(
                target_date=target_date,
                source_url=source_url,
                hourly_source_url="fake://site-based",
                points=[_weather_hourly_point("2026-04-06T12:07:00-07:00", temp=80)],
            )
            self.observation_timeseries_calls = 0
            self.site_observation_calls = 0

        def fetch_observation_timeseries(self, *, city, target_date, source_url=None) -> TemperatureReference:
            del city, target_date, source_url
            self.observation_timeseries_calls += 1
            return self.timeseries_reference

        def fetch_site_observation(
            self,
            *,
            city,
            target_date,
            source_url=None,
            latitude=None,
            longitude=None,
            expected_station_code=None,
        ) -> TemperatureReference:
            del city, target_date, source_url, latitude, longitude, expected_station_code
            self.site_observation_calls += 1
            return self.site_observation_reference

    provider = _FastPollSameDayProvider()
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]
    request = ForecastRequest(
        city_key="Los Angeles",
        display_name="Los Angeles",
        timezone="America/Los_Angeles",
        target_date=target_date,
        latitude=34.05223,
        longitude=-118.24368,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Los_Angeles",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KLAX",
            station_name="Los Angeles International Airport",
            url=source_url,
            latitude=33.9416,
            longitude=-118.4085,
        ),
    )

    first_snapshot = service.fetch(
        request=request,
        built_at=datetime(2026, 4, 6, 19, 7, 5, tzinfo=UTC),
    )
    second_snapshot = service.fetch(
        request=request,
        built_at=datetime(2026, 4, 6, 19, 7, 10, tzinfo=UTC),
    )

    assert first_snapshot is not None
    assert first_snapshot.status == "success"
    assert first_snapshot.metadata["site_observation_point_count"] == 1
    assert second_snapshot is not None
    assert second_snapshot.status == "success"
    assert second_snapshot.metadata["cached_point_count"] == 3
    assert second_snapshot.metadata["site_observation_point_count"] == 0
    assert second_snapshot.metadata["hourly_point_count"] == 3
    assert second_snapshot.latest_observed_temp_c == Decimal("26.667")
    assert second_snapshot.latest_observed_bucket_c == 26
    assert provider.observation_timeseries_calls == 2
    assert provider.site_observation_calls == 1


def test_wunderground_same_day_observation_marks_empty_timeseries_as_not_yet_available() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ny/new-york-city/KLGA"
    dated_daily_url = f"{daily_url}/date/2026-04-07"
    api_url = _station_timeseries_url(station_code="KLGA", country_code="US")
    provider = WundergroundTemperatureProvider(
        http_client=_MappedHttpClient(
            {
                dated_daily_url: '"SUN_API_KEY":"test-key"',
                daily_url: '"SUN_API_KEY":"test-key"',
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


def test_wunderground_same_day_observation_uses_cached_points_when_timeseries_temporarily_fails() -> None:
    target_date = date(2026, 4, 8)
    source_url = "https://www.wunderground.com/history/daily/us/ca/los-angeles/KLAX"

    class _CachingSameDayProvider:
        def __init__(self) -> None:
            self.timeseries_reference = _temperature_reference(
                target_date=target_date,
                source_url=source_url,
                hourly_source_url="fake://timeseries",
                points=[
                    _weather_hourly_point("2026-04-08T09:53:00-07:00", temp=70),
                    _weather_hourly_point("2026-04-08T10:53:00-07:00", temp=72),
                ],
            )
            self.site_observation_reference = _temperature_reference(
                target_date=target_date,
                source_url=source_url,
                hourly_source_url="fake://site-based",
                points=[_weather_hourly_point("2026-04-08T11:07:00-07:00", temp=74)],
            )
            self.fail_timeseries = False
            self.observation_timeseries_calls = 0
            self.site_observation_calls = 0
            self.historical_observation_calls = 0

        def fetch_observation_timeseries(self, *, city, target_date, source_url=None) -> TemperatureReference:
            del city, target_date, source_url
            self.observation_timeseries_calls += 1
            if self.fail_timeseries:
                raise ExternalApiUnavailableError("timeseries unavailable")
            return self.timeseries_reference

        def fetch_site_observation(
            self,
            *,
            city,
            target_date,
            source_url=None,
            latitude=None,
            longitude=None,
            expected_station_code=None,
        ) -> TemperatureReference:
            del city, target_date, source_url, latitude, longitude, expected_station_code
            self.site_observation_calls += 1
            return self.site_observation_reference

        def fetch_historical_observations(self, *, city, target_date, source_url=None) -> TemperatureReference:
            del city, target_date, source_url
            self.historical_observation_calls += 1
            raise AssertionError("historical fallback should not run when cache is available")

    provider = _CachingSameDayProvider()
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]
    request = ForecastRequest(
        city_key="Los Angeles",
        display_name="Los Angeles",
        timezone="America/Los_Angeles",
        target_date=target_date,
        latitude=34.05223,
        longitude=-118.24368,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="America/Los_Angeles",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KLAX",
            station_name="Los Angeles International Airport",
            url=source_url,
            latitude=33.9416,
            longitude=-118.4085,
        ),
    )

    first_snapshot = service.fetch(
        request=request,
        built_at=datetime(2026, 4, 8, 18, 10, tzinfo=UTC),
    )

    assert first_snapshot is not None
    assert first_snapshot.status == "success"
    assert first_snapshot.observed_high_c == Decimal("23.333")
    assert first_snapshot.metadata["cached_point_count"] == 0
    assert first_snapshot.metadata["hourly_point_count"] == 3

    provider.fail_timeseries = True
    provider.site_observation_reference = _temperature_reference(
        target_date=target_date,
        source_url=source_url,
        hourly_source_url="fake://site-based",
        points=[_weather_hourly_point("2026-04-08T12:07:00-07:00", temp=75)],
    )

    second_snapshot = service.fetch(
        request=request,
        built_at=datetime(2026, 4, 8, 19, 10, tzinfo=UTC),
    )

    assert second_snapshot is not None
    assert second_snapshot.status == "success"
    assert second_snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert second_snapshot.metadata["cached_point_count"] == 3
    assert second_snapshot.metadata["timeseries_point_count"] == 0
    assert second_snapshot.metadata["site_observation_point_count"] == 1
    assert second_snapshot.metadata["hourly_point_count"] == 4
    assert second_snapshot.observed_high_c == Decimal("23.889")
    assert second_snapshot.observed_high_bucket_c == 24
    assert second_snapshot.latest_observed_temp_c == Decimal("23.889")
    assert second_snapshot.latest_observed_bucket_c == 24
    assert provider.observation_timeseries_calls == 2
    assert provider.site_observation_calls == 2
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_shenzhen() -> None:
    target_date = date(2026, 4, 8)
    source_url = "https://www.wunderground.com/history/daily/cn/shenzhen/ZGSZ"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-08T00:00:00+08:00", temp=79),
                _weather_hourly_point("2026-04-08T01:00:00+08:00", temp=79),
                _weather_hourly_point("2026-04-08T02:00:00+08:00", temp=79),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-08T00:00:00+08:00", temp=81),
                _weather_hourly_point("2026-04-08T01:00:00+08:00", temp=81),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Shenzhen",
            display_name="Shenzhen",
            timezone="Asia/Shanghai",
            target_date=target_date,
            latitude=22.637,
            longitude=113.831,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Shanghai",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="ZGSZ",
                station_name="Shenzhen Bao'an International Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 8, 3, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("27.222")
    assert snapshot.observed_high_bucket_c == 27
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_chicago() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/us/il/chicago/KORD"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T14:00:00-05:00", temp=36),
                _weather_hourly_point("2026-04-07T17:00:00-05:00", temp=38),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T14:51:00-05:00", temp=38),
                _weather_hourly_point("2026-04-07T15:51:00-05:00", temp=37),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Chicago",
            display_name="Chicago",
            timezone="America/Chicago",
            target_date=target_date,
            latitude=41.977,
            longitude=-87.905,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Chicago",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KORD",
                station_name="Chicago O'Hare Intl Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 20, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("3.333")
    assert snapshot.observed_high_bucket_c == 3
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_shanghai() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/cn/shanghai/ZSPD"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T15:00:00+08:00", temp=60),
                _weather_hourly_point("2026-04-07T16:00:00+08:00", temp=57),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T15:00:00+08:00", temp=59),
                _weather_hourly_point("2026-04-07T15:30:00+08:00", temp=59),
                _weather_hourly_point("2026-04-07T16:00:00+08:00", temp=57),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="shanghai",
            display_name="Shanghai",
            timezone="Asia/Shanghai",
            target_date=target_date,
            latitude=31.15,
            longitude=121.803,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Shanghai",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="ZSPD",
                station_name="Shanghai Pudong International Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 9, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("15.000")
    assert snapshot.observed_high_bucket_c == 15
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_london() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/gb/london/EGLC"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T14:00:00+01:00", temp=64),
                _weather_hourly_point("2026-04-07T15:00:00+01:00", temp=64),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T12:20:00+01:00", temp=61),
                _weather_hourly_point("2026-04-07T12:50:00+01:00", temp=63),
                _weather_hourly_point("2026-04-07T15:50:00+01:00", temp=64),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="london",
            display_name="London",
            timezone="Europe/London",
            target_date=target_date,
            latitude=51.51,
            longitude=0.028,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Europe/London",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="EGLC",
                station_name="London City Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 16, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("17.778")
    assert snapshot.observed_high_bucket_c == 18
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_seoul() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/kr/incheon/RKSI"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T15:00:00+09:00", temp=51),
                _weather_hourly_point("2026-04-07T16:00:00+09:00", temp=49),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00+09:00", temp=50),
                _weather_hourly_point("2026-04-07T16:30:00+09:00", temp=50),
                _weather_hourly_point("2026-04-07T17:00:00+09:00", temp=50),
            ],
        ),
        site_observation_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://site-based",
            points=[_weather_hourly_point("2026-04-07T17:00:00+09:00", temp=52)],
        ),
        historical_observation_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://historical-json",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00+09:00", temp=50),
                _weather_hourly_point("2026-04-07T16:30:00+09:00", temp=50),
                _weather_hourly_point("2026-04-07T17:00:00+09:00", temp=52),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Seoul",
            display_name="Seoul",
            timezone="Asia/Seoul",
            target_date=target_date,
            latitude=37.4943,
            longitude=126.4905,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Seoul",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="RKSI",
                station_name="Incheon Intl Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 8, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("11.111")
    assert snapshot.observed_high_bucket_c == 11
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_denver() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/us/co/aurora/KBKF"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T14:00:00-06:00", temp=71),
                _weather_hourly_point("2026-04-07T15:00:00-06:00", temp=69),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T12:58:00-06:00", temp=68),
                _weather_hourly_point("2026-04-07T15:58:00-06:00", temp=69),
                _weather_hourly_point("2026-04-07T18:03:00-06:00", temp=64),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Denver",
            display_name="Denver",
            timezone="America/Denver",
            target_date=target_date,
            latitude=39.705,
            longitude=-104.764,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Denver",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KBKF",
                station_name="Buckley Space Force Base",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 22, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("20.556")
    assert snapshot.observed_high_bucket_c == 20
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_milan() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/it/milan/LIMC"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T17:00:00+02:00", temp=77),
                _weather_hourly_point("2026-04-07T18:00:00+02:00", temp=77),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T12:50:00+02:00", temp=70),
                _weather_hourly_point("2026-04-07T14:20:00+02:00", temp=73),
                _weather_hourly_point("2026-04-07T16:50:00+02:00", temp=77),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="milan",
            display_name="Milan",
            timezone="Europe/Rome",
            target_date=target_date,
            latitude=45.626,
            longitude=8.696,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Europe/Rome",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="LIMC",
                station_name="Milan Malpensa Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 17, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("25.000")
    assert snapshot.observed_high_bucket_c == 25
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_munich() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/de/munich/EDDM"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T15:00:00+02:00", temp=64),
                _weather_hourly_point("2026-04-07T16:00:00+02:00", temp=64),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T11:50:00+02:00", temp=59),
                _weather_hourly_point("2026-04-07T14:50:00+02:00", temp=64),
                _weather_hourly_point("2026-04-07T17:50:00+02:00", temp=64),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Munich",
            display_name="Munich",
            timezone="Europe/Berlin",
            target_date=target_date,
            latitude=48.354,
            longitude=11.792,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Europe/Berlin",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="EDDM",
                station_name="Munich Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 16, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("17.778")
    assert snapshot.observed_high_bucket_c == 18
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_paris() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/fr/paris/LFPG"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00+02:00", temp=73),
                _weather_hourly_point("2026-04-07T17:00:00+02:00", temp=73),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T12:30:00+02:00", temp=66),
                _weather_hourly_point("2026-04-07T16:00:00+02:00", temp=73),
                _weather_hourly_point("2026-04-07T18:30:00+02:00", temp=72),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Paris",
            display_name="Paris",
            timezone="Europe/Paris",
            target_date=target_date,
            latitude=49.017,
            longitude=2.594,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Europe/Paris",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="LFPG",
                station_name="Charles de Gaulle Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 16, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("22.778")
    assert snapshot.observed_high_bucket_c == 23
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_nyc() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/us/ny/new-york-city/KLGA"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T13:00:00-04:00", temp=51),
                _weather_hourly_point("2026-04-07T14:00:00-04:00", temp=53),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T12:51:00-04:00", temp=51),
                _weather_hourly_point("2026-04-07T13:51:00-04:00", temp=53),
                _weather_hourly_point("2026-04-07T15:51:00-04:00", temp=48),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="NYC",
            display_name="New York City",
            timezone="America/New_York",
            target_date=target_date,
            latitude=40.761,
            longitude=-73.864,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/New_York",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KLGA",
                station_name="LaGuardia Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 20, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("11.667")
    assert snapshot.observed_high_bucket_c == 11
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_amsterdam() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/nl/amsterdam/EHAM"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00+02:00", temp=60),
                _weather_hourly_point("2026-04-07T17:00:00+02:00", temp=61),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T12:25:00+02:00", temp=55),
                _weather_hourly_point("2026-04-07T14:55:00+02:00", temp=59),
                _weather_hourly_point("2026-04-07T16:25:00+02:00", temp=61),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Amsterdam",
            display_name="Amsterdam",
            timezone="Europe/Amsterdam",
            target_date=target_date,
            latitude=52.31,
            longitude=4.765,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Europe/Amsterdam",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="EHAM",
                station_name="Amsterdam Airport Schiphol",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 15, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("16.111")
    assert snapshot.observed_high_bucket_c == 16
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_toronto() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/ca/mississauga/CYYZ"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00-04:00", temp=35),
                _weather_hourly_point("2026-04-07T18:00:00-04:00", temp=35),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T12:00:00-04:00", temp=28),
                _weather_hourly_point("2026-04-07T15:00:00-04:00", temp=32),
                _weather_hourly_point("2026-04-07T16:00:00-04:00", temp=34),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Toronto",
            display_name="Toronto",
            timezone="America/Toronto",
            target_date=target_date,
            latitude=43.712,
            longitude=-79.655,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Toronto",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="CYYZ",
                station_name="Toronto Pearson Intl Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 20, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("1.111")
    assert snapshot.observed_high_bucket_c == 1
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_beijing() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/cn/beijing/ZBAA"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T15:00:00+08:00", temp=60),
                _weather_hourly_point("2026-04-07T16:00:00+08:00", temp=59),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T15:30:00+08:00", temp=61),
                _weather_hourly_point("2026-04-07T16:00:00+08:00", temp=59),
                _weather_hourly_point("2026-04-07T18:30:00+08:00", temp=57),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Beijing",
            display_name="Beijing",
            timezone="Asia/Shanghai",
            target_date=target_date,
            latitude=40.047,
            longitude=116.593,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Shanghai",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="ZBAA",
                station_name="Beijing Capital International Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 11, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("16.111")
    assert snapshot.observed_high_bucket_c == 16
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_wellington() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/nz/wellington/NZWN"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T21:00:00+12:00", temp=61),
                _weather_hourly_point("2026-04-07T22:00:00+12:00", temp=61),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T19:30:00+12:00", temp=61),
                _weather_hourly_point("2026-04-07T21:00:00+12:00", temp=63),
                _weather_hourly_point("2026-04-07T23:30:00+12:00", temp=61),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Wellington",
            display_name="Wellington",
            timezone="Pacific/Auckland",
            target_date=target_date,
            latitude=-41.318,
            longitude=174.796,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Pacific/Auckland",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="NZWN",
                station_name="Wellington Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 11, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("17.222")
    assert snapshot.observed_high_bucket_c == 17
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_mexico_city() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/mx/mexico-city/MMMX"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T14:00:00-06:00", temp=75),
                _weather_hourly_point("2026-04-07T15:00:00-06:00", temp=76),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T11:43:00-06:00", temp=73),
                _weather_hourly_point("2026-04-07T15:40:00-06:00", temp=77),
                _weather_hourly_point("2026-04-07T16:17:00-06:00", temp=61),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Mexico City",
            display_name="Mexico City",
            timezone="America/Mexico_City",
            target_date=target_date,
            latitude=19.437,
            longitude=-99.081,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Mexico_City",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="MMMX",
                station_name="Mexico City International Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 22, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("25.000")
    assert snapshot.observed_high_bucket_c == 25
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_dallas() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/us/tx/dallas/KDAL"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T15:00:00-05:00", temp=72),
                _weather_hourly_point("2026-04-07T17:00:00-05:00", temp=73),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T12:53:00-05:00", temp=69),
                _weather_hourly_point("2026-04-07T15:53:00-05:00", temp=72),
                _weather_hourly_point("2026-04-07T17:53:00-05:00", temp=71),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Dallas",
            display_name="Dallas",
            timezone="America/Chicago",
            target_date=target_date,
            latitude=32.846,
            longitude=-96.87,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Chicago",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KDAL",
                station_name="Dallas Love Field",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 23, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("22.222")
    assert snapshot.observed_high_bucket_c == 22
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_singapore() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/sg/singapore/WSSS"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T17:00:00+08:00", temp=80),
                _weather_hourly_point("2026-04-07T18:00:00+08:00", temp=81),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T16:30:00+08:00", temp=79),
                _weather_hourly_point("2026-04-07T18:00:00+08:00", temp=81),
                _weather_hourly_point("2026-04-07T20:30:00+08:00", temp=79),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="singapore",
            display_name="Singapore",
            timezone="Asia/Singapore",
            target_date=target_date,
            latitude=1.347,
            longitude=103.998,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Singapore",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="WSSS",
                station_name="Singapore Changi Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 12, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("27.222")
    assert snapshot.observed_high_bucket_c == 27
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_madrid() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/es/madrid/LEMD"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00+02:00", temp=70),
                _weather_hourly_point("2026-04-07T18:00:00+02:00", temp=71),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T15:30:00+02:00", temp=68),
                _weather_hourly_point("2026-04-07T16:30:00+02:00", temp=72),
                _weather_hourly_point("2026-04-07T18:30:00+02:00", temp=72),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Madrid",
            display_name="Madrid",
            timezone="Europe/Madrid",
            target_date=target_date,
            latitude=40.452,
            longitude=-3.584,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Europe/Madrid",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="LEMD",
                station_name="Adolfo Suarez Madrid-Barajas Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 17, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("22.222")
    assert snapshot.observed_high_bucket_c == 22
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_buenos_aires() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/ar/buenos-aires/SABE"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T04:00:00-03:00", temp=67),
                _weather_hourly_point("2026-04-07T05:00:00-03:00", temp=66),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T08:19:00-03:00", temp=66),
                _weather_hourly_point("2026-04-07T13:45:00-03:00", temp=66),
                _weather_hourly_point("2026-04-07T20:42:00-03:00", temp=63),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Buenos Aires",
            display_name="Buenos Aires",
            timezone="America/Argentina/Buenos_Aires",
            target_date=target_date,
            latitude=-34.586,
            longitude=-58.432,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Argentina/Buenos_Aires",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="SABE",
                station_name="Aeroparque Jorge Newbery",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 18, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("18.889")
    assert snapshot.observed_high_bucket_c == 19
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_austin() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/us/tx/austin/KAUS"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T14:00:00-05:00", temp=74),
                _weather_hourly_point("2026-04-07T15:00:00-05:00", temp=75),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T12:53:00-05:00", temp=72),
                _weather_hourly_point("2026-04-07T14:53:00-05:00", temp=75),
                _weather_hourly_point("2026-04-07T16:53:00-05:00", temp=75),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Austin",
            display_name="Austin",
            timezone="America/Chicago",
            target_date=target_date,
            latitude=30.162,
            longitude=-97.689,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Chicago",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KAUS",
                station_name="Austin-Bergstrom International Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 22, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("23.889")
    assert snapshot.observed_high_bucket_c == 24
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_tokyo() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/jp/tokyo/RJTT"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00+09:00", temp=65),
                _weather_hourly_point("2026-04-07T17:00:00+09:00", temp=62),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T17:30:00+09:00", temp=55),
                _weather_hourly_point("2026-04-07T18:00:00+09:00", temp=55),
                _weather_hourly_point("2026-04-07T23:30:00+09:00", temp=50),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Tokyo",
            display_name="Tokyo",
            timezone="Asia/Tokyo",
            target_date=target_date,
            latitude=35.55,
            longitude=139.784,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Tokyo",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="RJTT",
                station_name="Tokyo Haneda Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 14, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("12.778")
    assert snapshot.observed_high_bucket_c == 13
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_los_angeles() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/us/ca/los-angeles/KLAX"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T11:00:00-07:00", temp=68),
                _weather_hourly_point("2026-04-07T12:00:00-07:00", temp=69),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T09:53:00-07:00", temp=66),
                _weather_hourly_point("2026-04-07T10:53:00-07:00", temp=68),
                _weather_hourly_point("2026-04-07T12:53:00-07:00", temp=69),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Los Angeles",
            display_name="Los Angeles",
            timezone="America/Los_Angeles",
            target_date=target_date,
            latitude=33.942,
            longitude=-118.408,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Los_Angeles",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KLAX",
                station_name="Los Angeles International Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 20, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("20.556")
    assert snapshot.observed_high_bucket_c == 20
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_kuala_lumpur() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/my/kuala-lumpur/WMKK"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00+08:00", temp=93),
                _weather_hourly_point("2026-04-07T17:00:00+08:00", temp=92),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T16:30:00+08:00", temp=95),
                _weather_hourly_point("2026-04-07T18:00:00+08:00", temp=93),
                _weather_hourly_point("2026-04-07T21:00:00+08:00", temp=84),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Kuala Lumpur",
            display_name="Kuala Lumpur",
            timezone="Asia/Kuala_Lumpur",
            target_date=target_date,
            latitude=2.745,
            longitude=101.707,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Kuala_Lumpur",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="WMKK",
                station_name="Kuala Lumpur International Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 15, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("35.000")
    assert snapshot.observed_high_bucket_c == 35
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_warsaw() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/pl/warsaw/EPWA"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T15:00:00+02:00", temp=50),
                _weather_hourly_point("2026-04-07T16:00:00+02:00", temp=49),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T13:00:00+02:00", temp=50),
                _weather_hourly_point("2026-04-07T14:30:00+02:00", temp=50),
                _weather_hourly_point("2026-04-07T16:00:00+02:00", temp=50),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Warsaw",
            display_name="Warsaw",
            timezone="Europe/Warsaw",
            target_date=target_date,
            latitude=52.165,
            longitude=20.967,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Europe/Warsaw",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="EPWA",
                station_name="Warsaw Chopin Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 15, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("10.000")
    assert snapshot.observed_high_bucket_c == 10
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_miami() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/us/fl/miami/KMIA"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T13:00:00-04:00", temp=81),
                _weather_hourly_point("2026-04-07T14:00:00-04:00", temp=81),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T11:53:00-04:00", temp=79),
                _weather_hourly_point("2026-04-07T13:53:00-04:00", temp=83),
                _weather_hourly_point("2026-04-07T14:53:00-04:00", temp=81),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Miami",
            display_name="Miami",
            timezone="America/New_York",
            target_date=target_date,
            latitude=25.795,
            longitude=-80.287,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/New_York",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KMIA",
                station_name="Miami Intl Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 19, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("28.333")
    assert snapshot.observed_high_bucket_c == 28
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_seattle() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/us/wa/seattle/KSEA"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T13:00:00-07:00", temp=53),
                _weather_hourly_point("2026-04-07T14:00:00-07:00", temp=55),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T09:53:00-07:00", temp=47),
                _weather_hourly_point("2026-04-07T12:53:00-07:00", temp=51),
                _weather_hourly_point("2026-04-07T14:53:00-07:00", temp=55),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Seattle",
            display_name="Seattle",
            timezone="America/Los_Angeles",
            target_date=target_date,
            latitude=47.45,
            longitude=-122.309,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="America/Los_Angeles",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="KSEA",
                station_name="Seattle-Tacoma International Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 22, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("12.778")
    assert snapshot.observed_high_bucket_c == 13
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_taipei() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/tw/taipei/RCSS"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00+08:00", temp=69),
                _weather_hourly_point("2026-04-07T17:00:00+08:00", temp=68),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T16:30:00+08:00", temp=68),
                _weather_hourly_point("2026-04-07T17:00:00+08:00", temp=68),
                _weather_hourly_point("2026-04-07T23:30:00+08:00", temp=68),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="taipei",
            display_name="Taipei",
            timezone="Asia/Taipei",
            target_date=target_date,
            latitude=25.058,
            longitude=121.551,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Taipei",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="RCSS",
                station_name="Taipei Songshan Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 15, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("20.000")
    assert snapshot.observed_high_bucket_c == 20
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_chengdu() -> None:
    target_date = date(2026, 4, 7)
    source_url = "https://www.wunderground.com/history/daily/cn/chengdu/ZUUU"
    provider = _FakeRoutedWundergroundProvider(
        hourly_history_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://hourly-history",
            points=[
                _weather_hourly_point("2026-04-07T16:00:00+08:00", temp=68),
                _weather_hourly_point("2026-04-07T19:00:00+08:00", temp=67),
            ],
        ),
        observation_timeseries_reference=_temperature_reference(
            target_date=target_date,
            source_url=source_url,
            hourly_source_url="fake://timeseries",
            points=[
                _weather_hourly_point("2026-04-07T17:00:00+08:00", temp=67),
                _weather_hourly_point("2026-04-07T20:00:00+08:00", temp=66),
                _weather_hourly_point("2026-04-07T23:00:00+08:00", temp=64),
            ],
        ),
    )
    service = TemperatureOfficialObservationService(wunderground_provider=provider)  # type: ignore[arg-type]

    snapshot = service.fetch(
        request=ForecastRequest(
            city_key="Chengdu",
            display_name="Chengdu",
            timezone="Asia/Shanghai",
            target_date=target_date,
            latitude=30.578,
            longitude=103.947,
            resolution_source=ResolutionSource(
                source_name="wunderground.com",
                timezone="Asia/Shanghai",
                metric=TemperatureMetric.DAILY_HIGH,
                station_id="ZUUU",
                station_name="Chengdu Shuangliu International Airport",
                url=source_url,
            ),
        ),
        built_at=datetime(2026, 4, 7, 15, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.observed_high_c == Decimal("19.444")
    assert snapshot.observed_high_bucket_c == 19
    assert snapshot.metadata["observation_mode"] == "timeseries_sitebased"
    assert snapshot.metadata["hourly_source_url"] == "fake://timeseries"
    assert snapshot.metadata["site_observation_source_url"] == "fake://site-based"
    assert provider.hourly_history_calls == 0
    assert provider.observation_timeseries_calls == 1
    assert provider.site_observation_calls == 1
    assert provider.historical_observation_calls == 0


def test_wunderground_same_day_observation_uses_historical_json_for_atlanta() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="Atlanta",
        display_name="Atlanta",
        timezone_name="America/New_York",
        target_date=date(2026, 4, 7),
        latitude=33.64,
        longitude=-84.427,
        station_id="KATL",
        station_name="Hartsfield-Jackson Atlanta International Airport",
        source_url="https://www.wunderground.com/history/daily/us/ga/atlanta/KATL",
        built_at=datetime(2026, 4, 7, 19, 30, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("22.222"),
        expected_high_bucket_c=22,
        hourly_points=[
            ("2026-04-07T11:00:00-04:00", 70),
            ("2026-04-07T12:00:00-04:00", 71),
        ],
        timeseries_points=[
            ("2026-04-07T10:53:00-04:00", 67),
            ("2026-04-07T12:53:00-04:00", 71),
            ("2026-04-07T14:53:00-04:00", 72),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_houston() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="Houston",
        display_name="Houston",
        timezone_name="America/Chicago",
        target_date=date(2026, 4, 7),
        latitude=29.99,
        longitude=-95.336,
        station_id="KIAH",
        station_name="George Bush Intercontinental Airport",
        source_url="https://www.wunderground.com/history/daily/us/tx/houston/KIAH",
        built_at=datetime(2026, 4, 7, 20, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("27.778"),
        expected_high_bucket_c=28,
        hourly_points=[
            ("2026-04-07T13:00:00-05:00", 80),
            ("2026-04-07T14:00:00-05:00", 81),
        ],
        timeseries_points=[
            ("2026-04-07T11:53:00-05:00", 79),
            ("2026-04-07T13:53:00-05:00", 82),
            ("2026-04-07T14:53:00-05:00", 81),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_san_francisco() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="San Francisco",
        display_name="San Francisco",
        timezone_name="America/Los_Angeles",
        target_date=date(2026, 4, 7),
        latitude=37.618,
        longitude=-122.375,
        station_id="KSFO",
        station_name="San Francisco International Airport",
        source_url="https://www.wunderground.com/history/daily/us/ca/san-francisco/KSFO",
        built_at=datetime(2026, 4, 7, 22, 30, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("17.222"),
        expected_high_bucket_c=17,
        hourly_points=[
            ("2026-04-07T13:00:00-07:00", 61),
            ("2026-04-07T14:00:00-07:00", 62),
        ],
        timeseries_points=[
            ("2026-04-07T09:56:00-07:00", 58),
            ("2026-04-07T12:56:00-07:00", 62),
            ("2026-04-07T14:56:00-07:00", 63),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_panama_city() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="Panama City",
        display_name="Panama City",
        timezone_name="America/Panama",
        target_date=date(2026, 4, 7),
        latitude=9.071,
        longitude=-79.383,
        station_id="MPTO",
        station_name="Tocumen International Airport",
        source_url="https://www.wunderground.com/history/daily/pa/panama-city/MPTO",
        built_at=datetime(2026, 4, 7, 21, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("32.222"),
        expected_high_bucket_c=32,
        hourly_points=[
            ("2026-04-07T13:00:00-05:00", 91),
            ("2026-04-07T14:00:00-05:00", 92),
        ],
        timeseries_points=[
            ("2026-04-07T13:27:00-05:00", 90),
            ("2026-04-07T14:27:00-05:00", 90),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_lagos() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="Lagos",
        display_name="Lagos",
        timezone_name="Africa/Lagos",
        target_date=date(2026, 4, 13),
        latitude=6.5244,
        longitude=3.3792,
        station_id="DNMM",
        station_name="Lagos",
        source_url="https://www.wunderground.com/history/daily/ng/lagos/DNMM",
        built_at=datetime(2026, 4, 13, 11, 30, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("33.889"),
        expected_high_bucket_c=34,
        hourly_points=[
            ("2026-04-13T09:00:00+01:00", 88),
            ("2026-04-13T10:00:00+01:00", 88),
        ],
        timeseries_points=[
            ("2026-04-13T09:00:00+01:00", 88),
            ("2026-04-13T10:00:00+01:00", 88),
            ("2026-04-13T11:00:00+01:00", 91),
            ("2026-04-13T12:00:00+01:00", 93),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_cape_town() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="Cape Town",
        display_name="Cape Town",
        timezone_name="Africa/Johannesburg",
        target_date=date(2026, 4, 13),
        latitude=-33.9249,
        longitude=18.4241,
        station_id="FACT",
        station_name="Cape Town International Airport",
        source_url="https://www.wunderground.com/history/daily/za/cape-town/FACT",
        built_at=datetime(2026, 4, 13, 11, 30, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("25.000"),
        expected_high_bucket_c=25,
        hourly_points=[
            ("2026-04-13T09:00:00+02:00", 66),
            ("2026-04-13T10:00:00+02:00", 70),
            ("2026-04-13T11:00:00+02:00", 73),
            ("2026-04-13T12:00:00+02:00", 77),
            ("2026-04-13T13:00:00+02:00", 78),
        ],
        timeseries_points=[
            ("2026-04-13T09:00:00+02:00", 66),
            ("2026-04-13T10:00:00+02:00", 72),
            ("2026-04-13T11:00:00+02:00", 73),
            ("2026-04-13T11:54:00+02:00", 77),
            ("2026-04-13T12:00:00+02:00", 77),
            ("2026-04-13T13:00:00+02:00", 77),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_jeddah() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="Jeddah",
        display_name="Jeddah",
        timezone_name="Asia/Riyadh",
        target_date=date(2026, 4, 13),
        latitude=21.4858,
        longitude=39.1925,
        station_id="OEJN",
        station_name="King Abdulaziz International Airport",
        source_url="https://www.wunderground.com/history/daily/sa/jeddah/OEJN",
        built_at=datetime(2026, 4, 13, 11, 30, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("28.889"),
        expected_high_bucket_c=29,
        hourly_points=[
            ("2026-04-13T10:00:00+03:00", 82),
            ("2026-04-13T11:00:00+03:00", 85),
            ("2026-04-13T12:00:00+03:00", 86),
            ("2026-04-13T13:00:00+03:00", 86),
            ("2026-04-13T14:00:00+03:00", 85),
        ],
        timeseries_points=[
            ("2026-04-13T10:00:00+03:00", 82),
            ("2026-04-13T11:00:00+03:00", 84),
            ("2026-04-13T12:00:00+03:00", 84),
            ("2026-04-13T13:00:00+03:00", 84),
            ("2026-04-13T14:00:00+03:00", 84),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_chongqing() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="chongqing",
        display_name="Chongqing",
        timezone_name="Asia/Shanghai",
        target_date=date(2026, 4, 7),
        latitude=29.719,
        longitude=106.641,
        station_id="ZUCK",
        station_name="Chongqing Jiangbei International Airport",
        source_url="https://www.wunderground.com/history/daily/cn/chongqing/ZUCK",
        built_at=datetime(2026, 4, 7, 12, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("21.667"),
        expected_high_bucket_c=21,
        hourly_points=[
            ("2026-04-07T16:00:00+08:00", 70),
            ("2026-04-07T17:00:00+08:00", 72),
        ],
        timeseries_points=[
            ("2026-04-07T16:30:00+08:00", 71),
            ("2026-04-07T17:30:00+08:00", 70),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_wuhan() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="wuhan",
        display_name="Wuhan",
        timezone_name="Asia/Shanghai",
        target_date=date(2026, 4, 7),
        latitude=30.783,
        longitude=114.208,
        station_id="ZHHH",
        station_name="Wuhan Tianhe International Airport",
        source_url="https://www.wunderground.com/history/daily/cn/wuhan/ZHHH",
        built_at=datetime(2026, 4, 7, 12, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("24.444"),
        expected_high_bucket_c=24,
        hourly_points=[
            ("2026-04-07T15:00:00+08:00", 75),
            ("2026-04-07T16:00:00+08:00", 77),
        ],
        timeseries_points=[
            ("2026-04-07T15:30:00+08:00", 76),
            ("2026-04-07T16:30:00+08:00", 76),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_lucknow() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="lucknow",
        display_name="Lucknow",
        timezone_name="Asia/Kolkata",
        target_date=date(2026, 4, 7),
        latitude=26.761,
        longitude=80.889,
        station_id="VILK",
        station_name="Chaudhary Charan Singh International Airport",
        source_url="https://www.wunderground.com/history/daily/in/lucknow/VILK",
        built_at=datetime(2026, 4, 7, 12, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("35.000"),
        expected_high_bucket_c=35,
        hourly_points=[
            ("2026-04-07T15:00:00+05:30", 94),
            ("2026-04-07T16:00:00+05:30", 93),
        ],
        timeseries_points=[
            ("2026-04-07T15:30:00+05:30", 95),
            ("2026-04-07T16:00:00+05:30", 95),
            ("2026-04-07T17:00:00+05:30", 93),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_ankara() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="Ankara",
        display_name="Ankara",
        timezone_name="Europe/Istanbul",
        target_date=date(2026, 4, 7),
        latitude=40.128,
        longitude=32.995,
        station_id="LTAC",
        station_name="Esenboga Airport",
        source_url="https://www.wunderground.com/history/daily/tr/ankara/LTAC",
        built_at=datetime(2026, 4, 7, 15, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("16.111"),
        expected_high_bucket_c=16,
        hourly_points=[
            ("2026-04-07T15:00:00+03:00", 59),
            ("2026-04-07T16:00:00+03:00", 60),
        ],
        timeseries_points=[
            ("2026-04-07T15:20:00+03:00", 59),
            ("2026-04-07T16:50:00+03:00", 61),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_busan() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="busan",
        display_name="Busan",
        timezone_name="Asia/Seoul",
        target_date=date(2026, 4, 7),
        latitude=35.179,
        longitude=128.938,
        station_id="RKPK",
        station_name="Gimhae International Airport",
        source_url="https://www.wunderground.com/history/daily/kr/busan/RKPK",
        built_at=datetime(2026, 4, 7, 10, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("15.556"),
        expected_high_bucket_c=15,
        hourly_points=[
            ("2026-04-07T15:00:00+09:00", 59),
            ("2026-04-07T16:00:00+09:00", 61),
        ],
        timeseries_points=[
            ("2026-04-07T15:30:00+09:00", 60),
            ("2026-04-07T16:30:00+09:00", 60),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_helsinki() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="helsinki",
        display_name="Helsinki",
        timezone_name="Europe/Helsinki",
        target_date=date(2026, 4, 7),
        latitude=60.317,
        longitude=24.963,
        station_id="EFHK",
        station_name="Helsinki Airport",
        source_url="https://www.wunderground.com/history/daily/fi/helsinki/EFHK",
        built_at=datetime(2026, 4, 7, 13, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("10.000"),
        expected_high_bucket_c=10,
        hourly_points=[
            ("2026-04-07T14:00:00+03:00", 48),
            ("2026-04-07T15:00:00+03:00", 49),
        ],
        timeseries_points=[
            ("2026-04-07T14:20:00+03:00", 46),
            ("2026-04-07T14:50:00+03:00", 48),
            ("2026-04-07T15:20:00+03:00", 50),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_sao_paulo() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="sao paulo",
        display_name="Sao Paulo",
        timezone_name="America/Sao_Paulo",
        target_date=date(2026, 4, 7),
        latitude=-23.435,
        longitude=-46.473,
        station_id="SBGR",
        station_name="Sao Paulo/Guarulhos International Airport",
        source_url="https://www.wunderground.com/history/daily/br/sao-paulo/SBGR",
        built_at=datetime(2026, 4, 7, 18, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("25.556"),
        expected_high_bucket_c=25,
        hourly_points=[
            ("2026-04-07T13:00:00-03:00", 77),
            ("2026-04-07T14:00:00-03:00", 79),
        ],
        timeseries_points=[
            ("2026-04-07T13:25:00-03:00", 78),
            ("2026-04-07T14:55:00-03:00", 78),
        ],
    )


def test_wunderground_same_day_observation_uses_historical_json_for_jakarta() -> None:
    _assert_routed_wunderground_snapshot(
        city_key="jakarta",
        display_name="Jakarta",
        timezone_name="Asia/Jakarta",
        target_date=date(2026, 4, 7),
        latitude=-6.126,
        longitude=106.655,
        station_id="WIII",
        station_name="Soekarno-Hatta International Airport",
        source_url="https://www.wunderground.com/history/daily/id/jakarta/WIII",
        built_at=datetime(2026, 4, 7, 12, 0, tzinfo=UTC),
        expected_mode="timeseries_sitebased",
        expected_high_c=Decimal("31.111"),
        expected_high_bucket_c=31,
        hourly_points=[
            ("2026-04-07T15:00:00+07:00", 86),
            ("2026-04-07T16:00:00+07:00", 87),
        ],
        timeseries_points=[
            ("2026-04-07T15:30:00+07:00", 86),
            ("2026-04-07T16:00:00+07:00", 88),
            ("2026-04-07T16:30:00+07:00", 87),
        ],
    )


def test_official_observation_service_fetches_weather_gov_via_aviationweather_dataserver() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "aviationweather.gov"
        assert request.url.params["stationString"] == "RCTP"
        return httpx.Response(
            200,
            text=(
                "raw_text,station_id,observation_time,latitude,longitude,temp_c\n"
                "METAR RCTP 020700Z 05008KT 9999 BKN020 OVC250 25/21 Q1012, "
                "RCTP, 2026-04-02T07:00:00.000Z, 25.0780, 121.2330, 25\n"
                "METAR RCTP 020730Z 06009KT 9999 SCT018 BKN030 24/21 Q1012, "
                "RCTP, 2026-04-02T07:30:00.000Z, 25.0780, 121.2330, 24\n"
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
    assert snapshot.metadata["latest_raw_report"] == (
        "METAR RCTP 020730Z 06009KT 9999 SCT018 BKN030 24/21 Q1012"
    )
    assert snapshot.metadata["latest_cloud_cover_text"] == "SCT018 BKN030"
    assert snapshot.metadata["latest_cloud_base_ft"] == 1800
    assert snapshot.hourly_points[0].raw_report == (
        "METAR RCTP 020700Z 05008KT 9999 BKN020 OVC250 25/21 Q1012"
    )
    assert snapshot.hourly_points[0].cloud_cover_text == "BKN020 OVC250"
    assert snapshot.hourly_points[0].cloud_base_ft == 2000
    assert snapshot.hourly_points[0].weather_source == "aviationweather.gov"
    assert snapshot.hourly_points[0].metadata["cloud_layers"] == [
        {"token": "BKN020", "cover": "BKN", "base_ft": 2000},
        {"token": "OVC250", "cover": "OVC", "base_ft": 25000},
    ]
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


def test_official_observation_service_restores_same_day_wunderground_cache_after_restart(
    tmp_path,
) -> None:
    class _SeedProvider:
        def fetch_observation_timeseries(self, *, city, target_date, source_url=None) -> TemperatureReference:
            del city, target_date, source_url
            return _temperature_reference(
                target_date=date(2026, 4, 2),
                source_url="https://www.wunderground.com/history/daily/tw/taipei/RCTP",
                hourly_source_url="fake://timeseries-seed",
                points=[
                    _weather_hourly_point("2026-04-02T16:00:00+08:00", temp=74),
                    _weather_hourly_point("2026-04-02T17:00:00+08:00", temp=77),
                ],
            )

        def fetch_site_observation(
            self,
            *,
            city,
            target_date,
            source_url=None,
            latitude=None,
            longitude=None,
            expected_station_code=None,
        ) -> TemperatureReference:
            del city, target_date, source_url, latitude, longitude, expected_station_code
            return _temperature_reference(
                target_date=date(2026, 4, 2),
                source_url="https://www.wunderground.com/history/daily/tw/taipei/RCTP",
                hourly_source_url="fake://site-seed",
                points=[_weather_hourly_point("2026-04-02T17:00:00+08:00", temp=77)],
            )

    class _RestartProvider:
        def fetch_observation_timeseries(self, *, city, target_date, source_url=None) -> TemperatureReference:
            del city, target_date, source_url
            raise ExternalApiUnavailableError("temporary_wunderground_timeseries_failure")

        def fetch_site_observation(
            self,
            *,
            city,
            target_date,
            source_url=None,
            latitude=None,
            longitude=None,
            expected_station_code=None,
        ) -> TemperatureReference:
            del city, target_date, source_url, latitude, longitude, expected_station_code
            return _temperature_reference(
                target_date=date(2026, 4, 2),
                source_url="https://www.wunderground.com/history/daily/tw/taipei/RCTP",
                hourly_source_url="fake://site-restart",
                points=[_weather_hourly_point("2026-04-02T18:00:00+08:00", temp=75)],
            )

    request = ForecastRequest(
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
            url="https://www.wunderground.com/history/daily/tw/taipei/RCTP",
        ),
    )
    cache_path = tmp_path / "official_observation_cache.json"

    seed_service = TemperatureOfficialObservationService(
        wunderground_provider=_SeedProvider(),  # type: ignore[arg-type]
        cache_path=cache_path,
    )
    seed_snapshot = seed_service.fetch(
        request=request,
        built_at=datetime(2026, 4, 2, 10, 30, tzinfo=UTC),
    )

    assert seed_snapshot is not None
    assert seed_snapshot.status == "success"
    assert seed_snapshot.observed_high_bucket_c == 25
    assert cache_path.exists()

    restarted_service = TemperatureOfficialObservationService(
        wunderground_provider=_RestartProvider(),  # type: ignore[arg-type]
        cache_path=cache_path,
    )
    restarted_snapshot = restarted_service.fetch(
        request=request,
        built_at=datetime(2026, 4, 2, 11, 5, tzinfo=UTC),
    )

    assert restarted_snapshot is not None
    assert restarted_snapshot.status == "success"
    assert restarted_snapshot.observed_high_bucket_c == 25
    assert restarted_snapshot.latest_observed_bucket_c == 24
    assert restarted_snapshot.metadata["cached_point_count"] == 2
    assert restarted_snapshot.metadata["site_observation_source_url"] == "fake://site-restart"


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
