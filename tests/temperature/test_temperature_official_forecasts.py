from datetime import UTC, date, datetime
from decimal import Decimal

import httpx

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.forecast import ForecastRequest, TemperatureOfficialForecastService
from pm_path_arb.temperature.models.common import ResolutionSource
from pm_path_arb.temperature.models.forecasts import OfficialObservationSnapshot
from pm_path_arb.temperature.types import TemperatureMetric


class _StubDailyHighReference:
    def __init__(
        self,
        *,
        high_c: str = "28",
        high_f: str = "82.4",
        hourly_high_f: str | None = None,
        hourly_high_c: str | None = None,
        hourly_points: list[object] | None = None,
    ) -> None:
        self.source_url = "https://www.wunderground.com/history/daily/cn/shanghai/ZSSS"
        self.hourly_source_url = "https://www.wunderground.com/hourly/cn/shanghai/ZSSS/date/2026-04-06"
        self.high_c = Decimal(high_c)
        self.high_f = Decimal(high_f)
        self.hourly_high_f = None if hourly_high_f is None else Decimal(hourly_high_f)
        self.hourly_high_c = None if hourly_high_c is None else Decimal(hourly_high_c)
        self.hourly_points = hourly_points or []


class _StubHourlyPoint:
    def __init__(self, local_time: str, *, temperature_f: str, temperature_c: str) -> None:
        self.local_time = datetime.fromisoformat(local_time)
        self.temperature_f = Decimal(temperature_f)
        self.temperature_c = Decimal(temperature_c)


class _StubWundergroundProvider:
    def __init__(
        self,
        *,
        reference: _StubDailyHighReference | None = None,
        hourly_reference: _StubDailyHighReference | None = None,
        daily_error: str | None = None,
        hourly_error: str | None = None,
    ) -> None:
        self.calls: list[tuple[str, str, date]] = []
        self.reference = reference or _StubDailyHighReference()
        self.hourly_reference = hourly_reference or self.reference
        self.daily_error = daily_error
        self.hourly_error = hourly_error

    def fetch_daily_high(self, *, city, target_date, source_url):
        del source_url
        self.calls.append(("daily", city.city_key, target_date))
        if self.daily_error is not None:
            raise ExternalApiUnavailableError(self.daily_error)
        return self.reference

    def fetch_hourly_forecast(self, *, city, target_date, source_url):
        del source_url
        self.calls.append(("hourly", city.city_key, target_date))
        if self.hourly_error is not None:
            raise ExternalApiUnavailableError(self.hourly_error)
        return self.hourly_reference


def _request(*, target_date: date = date(2026, 4, 6)) -> ForecastRequest:
    return ForecastRequest(
        city_key="shanghai",
        display_name="Shanghai",
        timezone="Asia/Shanghai",
        target_date=target_date,
        latitude=31.1434,
        longitude=121.8052,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="ZSSS",
            station_name="Shanghai Hongqiao International Airport",
            url="https://www.wunderground.com/history/daily/cn/shanghai/ZSSS",
        ),
    )


def _weather_gov_request(*, target_date: date = date(2026, 4, 6)) -> ForecastRequest:
    return ForecastRequest(
        city_key="new-york",
        display_name="New York",
        timezone="America/New_York",
        target_date=target_date,
        latitude=40.7128,
        longitude=-74.0060,
        resolution_source=ResolutionSource(
            source_name="weather.gov",
            timezone="America/New_York",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KNYC",
            station_name="New York City Central Park",
            url="https://www.weather.gov/wrh/timeseries?site=KNYC",
        ),
    )


def _official_observation(*, observed_high_c: str) -> OfficialObservationSnapshot:
    return OfficialObservationSnapshot(
        observation_id="obs-success",
        source_name="wunderground.com",
        source_url="https://www.wunderground.com/history/daily/cn/shanghai/ZSSS",
        status="success",
        target_date=date(2026, 4, 6),
        fetched_at=datetime(2026, 4, 5, 23, 0, tzinfo=UTC),
        observed_high_c=Decimal(observed_high_c),
    )


def test_official_forecast_service_skips_same_day_before_local_one_am() -> None:
    provider = _StubWundergroundProvider()
    service = TemperatureOfficialForecastService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=_request(),
        built_at=datetime(2026, 4, 5, 16, 30, tzinfo=UTC),
    )

    assert snapshot is None
    assert provider.calls == []


def test_official_forecast_service_allows_same_day_after_local_one_am() -> None:
    provider = _StubWundergroundProvider()
    service = TemperatureOfficialForecastService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=_request(),
        built_at=datetime(2026, 4, 5, 17, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.predicted_high_c == Decimal("28")
    assert snapshot.metadata["derivation_mode"] == "daily_high"
    assert provider.calls == [("daily", "shanghai", date(2026, 4, 6))]


def test_official_forecast_service_adds_weather_gov_predicted_peak_metadata() -> None:
    forecast_url = "https://api.weather.gov/gridpoints/OKX/33,35/forecast/hourly"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.weather.gov" and request.url.path.startswith("/points/"):
            return httpx.Response(
                200,
                json={"properties": {"forecastHourly": forecast_url}},
            )
        if str(request.url) == forecast_url:
            return httpx.Response(
                200,
                json={
                    "properties": {
                        "periods": [
                            {
                                "startTime": "2026-04-06T09:00:00-04:00",
                                "temperature": 72,
                                "temperatureUnit": "F",
                            },
                            {
                                "startTime": "2026-04-06T14:00:00-04:00",
                                "temperature": 81,
                                "temperatureUnit": "F",
                            },
                            {
                                "startTime": "2026-04-06T16:00:00-04:00",
                                "temperature": 81,
                                "temperatureUnit": "F",
                            },
                        ]
                    }
                },
            )
        return httpx.Response(404)

    service = TemperatureOfficialForecastService(
        http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )

    snapshot = service.fetch(
        request=_weather_gov_request(),
        built_at=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.predicted_high_ref == Decimal("81")
    assert snapshot.metadata["adapter"] == "weather_gov_points_hourly"
    assert snapshot.metadata["predicted_peak_local_time"] == "14:00"
    assert snapshot.metadata["predicted_peak_at"] == "2026-04-06T14:00:00-04:00"


def test_official_forecast_service_keeps_daily_high_on_wunderground_daily_hourly_mismatch() -> None:
    provider = _StubWundergroundProvider(
        reference=_StubDailyHighReference(
            high_c="19.444",
            high_f="67",
            hourly_high_f="76",
            hourly_high_c="24.444",
            hourly_points=[
                _StubHourlyPoint("2026-04-06T10:00:00+08:00", temperature_f="70", temperature_c="21.111"),
                _StubHourlyPoint("2026-04-06T14:00:00+08:00", temperature_f="76", temperature_c="24.444"),
                _StubHourlyPoint("2026-04-06T16:00:00+08:00", temperature_f="74", temperature_c="23.333"),
            ],
        )
    )
    service = TemperatureOfficialForecastService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=_request(),
        built_at=datetime(2026, 4, 5, 17, 30, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.predicted_high_c == Decimal("19.444")
    assert snapshot.predicted_high_ref == Decimal("67")
    assert snapshot.metadata["derivation_mode"] == "daily_high"
    assert snapshot.metadata["daily_hourly_mismatch_reason"] == (
        "wunderground_daily_hourly_mismatch:daily=67:hourly=76"
    )
    assert snapshot.metadata["predicted_peak_local_time"] == "14:00"
    assert snapshot.metadata["predicted_peak_c"] == "24.444"
    assert snapshot.metadata["predicted_peak_f"] == "76"
    assert provider.calls == [("daily", "shanghai", date(2026, 4, 6))]


def test_official_forecast_service_raises_same_day_daily_high_to_observed_high() -> None:
    provider = _StubWundergroundProvider(
        reference=_StubDailyHighReference(
            high_c="31.667",
            high_f="89",
            hourly_high_f="88",
            hourly_high_c="31.111",
        )
    )
    service = TemperatureOfficialForecastService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=_request(target_date=date(2026, 4, 6)),
        built_at=datetime(2026, 4, 6, 3, 0, tzinfo=UTC),
        official_observation=_official_observation(observed_high_c="33.889"),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.predicted_high_c == Decimal("33.889")
    assert snapshot.predicted_high_ref == Decimal("93.000")
    assert snapshot.metadata["derivation_mode"] == "daily_high_plus_observed"
    assert snapshot.metadata["observed_high_c"] == "33.889"
    assert snapshot.metadata["observed_high_f"] == "93.000"
    assert provider.calls == [("daily", "shanghai", date(2026, 4, 6))]


def test_official_forecast_service_falls_back_to_hourly_when_wunderground_daily_high_is_missing() -> None:
    provider = _StubWundergroundProvider(
        daily_error="Wunderground forecast did not include daily high for 2026-04-06",
        hourly_reference=_StubDailyHighReference(
            high_c="27",
            high_f="80.6",
            hourly_high_c="27",
            hourly_high_f="80.6",
            hourly_points=[
                _StubHourlyPoint("2026-04-06T11:00:00+08:00", temperature_f="78.8", temperature_c="26"),
                _StubHourlyPoint("2026-04-06T15:00:00+08:00", temperature_f="80.6", temperature_c="27"),
            ],
        ),
    )
    service = TemperatureOfficialForecastService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=_request(),
        built_at=datetime(2026, 4, 5, 12, 0, tzinfo=UTC),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.predicted_high_c == Decimal("27")
    assert snapshot.predicted_high_ref == Decimal("80.6")
    assert snapshot.metadata["derivation_mode"] == "hourly_full_day"
    assert snapshot.metadata["daily_high_reason"] == (
        "Wunderground forecast did not include daily high for 2026-04-06"
    )
    assert snapshot.metadata["predicted_peak_local_time"] == "15:00"
    assert provider.calls == [
        ("daily", "shanghai", date(2026, 4, 6)),
        ("hourly", "shanghai", date(2026, 4, 6)),
    ]


def test_official_forecast_service_combines_observation_with_remaining_hourly_forecast() -> None:
    provider = _StubWundergroundProvider(
        daily_error="Wunderground forecast did not include daily high for 2026-04-06",
        hourly_reference=_StubDailyHighReference(
            high_c="27",
            high_f="80.6",
            hourly_high_c="27",
            hourly_high_f="80.6",
        ),
    )
    service = TemperatureOfficialForecastService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=_request(),
        built_at=datetime(2026, 4, 5, 23, 0, tzinfo=UTC),
        official_observation=_official_observation(observed_high_c="29"),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.predicted_high_c == Decimal("29")
    assert snapshot.predicted_high_ref == Decimal("84.200")
    assert snapshot.metadata["derivation_mode"] == "observed_plus_remaining_hourly"
    assert snapshot.metadata["observed_high_c"] == "29"
    assert snapshot.metadata["observed_high_f"] == "84.200"
    assert provider.calls == [
        ("daily", "shanghai", date(2026, 4, 6)),
        ("hourly", "shanghai", date(2026, 4, 6)),
    ]


def test_official_forecast_service_uses_observation_only_when_remaining_hourly_forecast_is_empty() -> None:
    provider = _StubWundergroundProvider(
        daily_error="Wunderground forecast did not include daily high for 2026-04-06",
        hourly_error="Wunderground forecast did not include hourly temperatures for 2026-04-06",
    )
    service = TemperatureOfficialForecastService(wunderground_provider=provider)

    snapshot = service.fetch(
        request=_request(),
        built_at=datetime(2026, 4, 5, 23, 0, tzinfo=UTC),
        official_observation=_official_observation(observed_high_c="29"),
    )

    assert snapshot is not None
    assert snapshot.status == "success"
    assert snapshot.predicted_high_c == Decimal("29")
    assert snapshot.predicted_high_ref == Decimal("84.200")
    assert snapshot.metadata["derivation_mode"] == "observed_only"
    assert snapshot.metadata["hourly_fallback_error"] == (
        "Wunderground forecast did not include hourly temperatures for 2026-04-06"
    )
