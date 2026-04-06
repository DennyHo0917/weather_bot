from datetime import UTC, date, datetime
from decimal import Decimal

from pm_path_arb.temperature.forecast import ForecastRequest, TemperatureOfficialForecastService
from pm_path_arb.temperature.models.common import ResolutionSource
from pm_path_arb.temperature.types import TemperatureMetric


class _StubDailyHighReference:
    def __init__(self) -> None:
        self.source_url = "https://www.wunderground.com/history/daily/cn/shanghai/ZSSS"
        self.hourly_source_url = "https://www.wunderground.com/hourly/cn/shanghai/ZSSS/date/2026-04-06"
        self.high_c = Decimal("28")
        self.high_f = Decimal("82.4")
        self.hourly_high_f = None
        self.hourly_high_c = None


class _StubWundergroundProvider:
    def __init__(self) -> None:
        self.calls: list[tuple[str, date]] = []

    def fetch_daily_high(self, *, city, target_date, source_url):
        del source_url
        self.calls.append((city.city_key, target_date))
        return _StubDailyHighReference()


def _request() -> ForecastRequest:
    return ForecastRequest(
        city_key="shanghai",
        display_name="Shanghai",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 6),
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
    assert provider.calls == [("shanghai", date(2026, 4, 6))]
