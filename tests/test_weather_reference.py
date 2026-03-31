from datetime import date

from pm_path_arb.weather.models import ResolvedCity
from pm_path_arb.weather.wunderground import WundergroundTemperatureProvider


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _FakeHttpClient:
    def __init__(self, text: str) -> None:
        self._text = text
        self.urls: list[str] = []

    def get(self, url: str):
        self.urls.append(url)
        return _FakeResponse(self._text)


class _MappedHttpClient:
    def __init__(self, payloads: dict[str, str]) -> None:
        self._payloads = payloads
        self.urls: list[str] = []

    def get(self, url: str):
        self.urls.append(url)
        return _FakeResponse(self._payloads[url])


def test_wunderground_provider_converts_fahrenheit_to_celsius() -> None:
    html = (
        '"calendarDayTemperatureMax":[52,50],'
        '"temperatureMax":[51,49],'
        '"validTimeLocal":["2026-03-24T07:00:00-0700","2026-03-23T07:00:00-0700"]'
    )
    client = _FakeHttpClient(html)
    provider = WundergroundTemperatureProvider(http_client=client)  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="New York",
        requested_name="New York",
        display_name="New York, New York, United States",
        timezone="America/New_York",
        latitude=40.71427,
        longitude=-74.00597,
        country_code="US",
        country="United States",
        admin1="New York",
        reference_unit="F",
        wunderground_url="https://www.wunderground.com/weather/40.71427,-74.00597",
        market_terms=("new york",),
    )

    reference = provider.fetch_daily_high(
        city=city,
        target_date=date(2026, 3, 24),
        source_url="https://www.wunderground.com/history/daily/us/ny/KJFK",
    )

    assert reference.source_unit == "F"
    assert reference.high_f == 52
    assert round(float(reference.high_c), 3) == 11.111
    assert reference.source_url == "https://www.wunderground.com/history/daily/us/ny/KJFK"
    assert reference.hourly_source_url is None
    assert reference.hourly_high_f is None
    assert reference.hourly_points == []
    assert client.urls[0] == "https://www.wunderground.com/history/daily/us/ny/KJFK"


def test_wunderground_provider_prefers_forecast_block_when_multiple_arrays_exist() -> None:
    html = (
        '"temperatureMax":[85,84,84],"validTimeLocal":["2026-03-24T07:00:00+0800","2026-03-23T07:00:00+0800","2026-03-22T07:00:00+0800"]'
        '"temperatureMax":[80,76,77,76],"validTimeLocal":["2026-03-25T07:00:00+0800","2026-03-26T07:00:00+0800","2026-03-27T07:00:00+0800","2026-03-28T07:00:00+0800"]'
    )
    provider = WundergroundTemperatureProvider(http_client=_FakeHttpClient(html))  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="HK",
        requested_name="HK",
        display_name="Hong Kong",
        timezone="Asia/Hong_Kong",
        latitude=22.27832,
        longitude=114.17469,
        country_code="HK",
        country=None,
        admin1=None,
        reference_unit="C",
        wunderground_url="https://www.wunderground.com/weather/22.27832,114.17469",
        market_terms=("hk", "hong kong"),
    )

    reference = provider.fetch_daily_high(city=city, target_date=date(2026, 3, 25))

    assert reference.source_unit == "F"
    assert reference.high_f == 80
    assert str(reference.high_c) == "26.667"


def test_wunderground_provider_prefers_calendar_day_temperature_max_for_station_page() -> None:
    html = (
        '"calendarDayTemperatureMax":[62,63,61],'
        '"temperatureMax":[null,63,61],'
        '"validTimeLocal":["2026-03-25T07:00:00+0800","2026-03-26T07:00:00+0800","2026-03-27T07:00:00+0800"]'
    )
    provider = WundergroundTemperatureProvider(http_client=_FakeHttpClient(html))  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="shanghai",
        requested_name="shanghai",
        display_name="Shanghai",
        timezone="Asia/Shanghai",
        latitude=31.22222,
        longitude=121.45806,
        country_code="CN",
        country="China",
        admin1="Shanghai",
        reference_unit="C",
        wunderground_url="https://www.wunderground.com/weather/31.22222,121.45806",
        market_terms=("shanghai",),
    )

    reference = provider.fetch_daily_high(
        city=city,
        target_date=date(2026, 3, 25),
        source_url="https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
    )

    assert reference.high_f == 62
    assert str(reference.high_c) == "16.667"
    assert reference.source_url == "https://www.wunderground.com/history/daily/cn/shanghai/ZSPD"


def test_wunderground_provider_derives_hourly_station_url_and_extracts_hourly_points() -> None:
    daily_url = "https://www.wunderground.com/history/daily/cn/shanghai/ZSPD"
    hourly_url = "https://www.wunderground.com/hourly/cn/shanghai/ZSPD/date/2026-03-26"
    daily_html = (
        '"calendarDayTemperatureMax":[62],'
        '"temperatureMax":[61],'
        '"validTimeLocal":["2026-03-26T07:00:00+0800"]'
    )
    hourly_html = (
        daily_html
        + '"temperature":[60,61,60],'
        '"temperatureFeelsLike":[59,60,59],'
        '"wxPhraseShort":["Cloudy","Cloudy","Cloudy"],'
        '"validTimeLocal":["2026-03-26T12:00:00+0800","2026-03-26T13:00:00+0800","2026-03-26T14:00:00+0800"]'
    )
    client = _MappedHttpClient({daily_url: daily_html, hourly_url: hourly_html})
    provider = WundergroundTemperatureProvider(http_client=client)  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="shanghai",
        requested_name="shanghai",
        display_name="Shanghai",
        timezone="Asia/Shanghai",
        latitude=31.22222,
        longitude=121.45806,
        country_code="CN",
        country="China",
        admin1="Shanghai",
        reference_unit="C",
        wunderground_url="https://www.wunderground.com/weather/31.22222,121.45806",
        market_terms=("shanghai",),
    )

    reference = provider.fetch_daily_high(
        city=city,
        target_date=date(2026, 3, 26),
        source_url=daily_url,
    )

    assert reference.high_f == 62
    assert reference.hourly_source_url == hourly_url
    assert reference.hourly_high_f == 61
    assert str(reference.hourly_high_c) == "16.111"
    assert len(reference.hourly_points) == 3
    assert reference.hourly_points[1].local_time.isoformat() == "2026-03-26T13:00:00+08:00"
    assert reference.hourly_points[1].temperature_f == 61
    assert reference.hourly_points[1].condition == "Cloudy"
    assert client.urls == [daily_url, hourly_url]
