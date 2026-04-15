from datetime import date
import json

import pytest

from pm_path_arb.common.errors import ExternalApiUnavailableError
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
    assert reference.high_f == 51
    assert round(float(reference.high_c), 3) == 10.556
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


def test_wunderground_provider_rejects_calendar_day_temperature_max_when_temperature_max_missing() -> None:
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

    with pytest.raises(ExternalApiUnavailableError):
        provider.fetch_daily_high(
            city=city,
            target_date=date(2026, 3, 25),
            source_url="https://www.wunderground.com/history/daily/cn/shanghai/ZSPD",
        )


def test_wunderground_provider_prefers_temperature_max_over_calendar_day_temperature_max() -> None:
    html = (
        '"calendarDayTemperatureMax":[51,50,68],'
        '"temperatureMax":[null,38,68],'
        '"validTimeLocal":["2026-04-06T07:00:00-0500","2026-04-07T07:00:00-0500","2026-04-08T07:00:00-0500"]'
    )
    provider = WundergroundTemperatureProvider(http_client=_FakeHttpClient(html))  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="Chicago",
        requested_name="Chicago",
        display_name="Chicago, Illinois, United States",
        timezone="America/Chicago",
        latitude=41.8781,
        longitude=-87.6298,
        country_code="US",
        country="United States",
        admin1="Illinois",
        reference_unit="F",
        wunderground_url="https://www.wunderground.com/history/daily/us/il/chicago/KORD",
        market_terms=("chicago",),
    )

    reference = provider.fetch_daily_high(
        city=city,
        target_date=date(2026, 4, 7),
        source_url="https://www.wunderground.com/history/daily/us/il/chicago/KORD",
    )

    assert reference.high_f == 38
    assert str(reference.high_c) == "3.333"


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

    assert reference.high_f == 61
    assert reference.hourly_source_url == hourly_url
    assert reference.hourly_high_f == 61
    assert str(reference.hourly_high_c) == "16.111"
    assert len(reference.hourly_points) == 3
    assert reference.hourly_points[1].local_time.isoformat() == "2026-03-26T13:00:00+08:00"
    assert reference.hourly_points[1].temperature_f == 61
    assert reference.hourly_points[1].condition == "Cloudy"
    assert client.urls == [daily_url, hourly_url]


def test_wunderground_provider_fetches_hourly_history_from_history_page_api() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ca/los-angeles/KLAX"
    dated_daily_url = f"{daily_url}/date/2026-04-06"
    api_url = (
        "https://api.weather.com/v3/wx/conditions/historical/hourly/1day"
        "?icaoCode=KLAX&units=e&language=en-US&format=json&apiKey=test-key"
    )
    page_html = (
        '"SUN_API_KEY":"test-key",'
        '"calendarDayTemperatureMax":[88],'
        '"temperatureMax":[88],'
        '"validTimeLocal":["2026-04-06T07:00:00-0700"]'
    )
    history_payload = (
        '{"validTimeLocal":["2026-04-05T23:00:00-0700","2026-04-06T10:00:00-0700","2026-04-06T11:00:00-0700"],'
        '"temperature":[63,70,76],'
        '"temperatureFeelsLike":[63,70,76],'
        '"wxPhraseLong":["Clear","Sunny","Sunny"]}'
    )
    client = _MappedHttpClient(
        {
            dated_daily_url: page_html,
            daily_url: page_html,
            api_url: history_payload,
        }
    )
    provider = WundergroundTemperatureProvider(http_client=client)  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="Los Angeles",
        requested_name="Los Angeles",
        display_name="Los Angeles, California, United States",
        timezone="America/Los_Angeles",
        latitude=33.9425,
        longitude=-118.4081,
        country_code="US",
        country="United States",
        admin1="California",
        reference_unit="F",
        wunderground_url=daily_url,
        market_terms=("los angeles",),
    )

    reference = provider.fetch_hourly_history(
        city=city,
        target_date=date(2026, 4, 6),
        source_url=daily_url,
    )

    assert reference.source_url == daily_url
    assert reference.hourly_source_url == api_url
    assert reference.high_f == 76
    assert round(float(reference.high_c), 3) == 24.444
    assert len(reference.hourly_points) == 2
    assert reference.hourly_points[0].local_time.isoformat() == "2026-04-06T10:00:00-07:00"
    assert reference.hourly_points[1].temperature_f == 76
    assert client.urls == [dated_daily_url, api_url]


def test_wunderground_provider_fetches_observation_timeseries_for_same_day_history() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ca/los-angeles/KLAX"
    dated_daily_url = f"{daily_url}/date/2026-04-06"
    api_url = (
        "https://api.weather.com/v1/location/KLAX%3A9%3AUS/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )
    page_html = '"SUN_API_KEY":"test-key"'
    timeseries_payload = json.dumps(
        {
            "observations": [
                {
                    "obs_id": "KLAX",
                    "key": "KLAX",
                    "valid_time_gmt": 1775497980,
                    "temp": 75,
                    "feels_like": 75,
                    "wx_phrase": "Mostly Cloudy",
                },
                {
                    "obs_id": "KLAX",
                    "key": "KLAX",
                    "valid_time_gmt": 1775501580,
                    "temp": 77,
                    "feels_like": 77,
                    "wx_phrase": "Mostly Cloudy",
                },
            ]
        }
    )
    client = _MappedHttpClient(
        {
            dated_daily_url: page_html,
            daily_url: page_html,
            api_url: timeseries_payload,
        }
    )
    provider = WundergroundTemperatureProvider(http_client=client)  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="Los Angeles",
        requested_name="Los Angeles",
        display_name="Los Angeles, California, United States",
        timezone="America/Los_Angeles",
        latitude=34.05223,
        longitude=-118.24368,
        country_code=None,
        country=None,
        admin1="California",
        reference_unit="F",
        wunderground_url=daily_url,
        market_terms=("los angeles",),
    )

    reference = provider.fetch_observation_timeseries(
        city=city,
        target_date=date(2026, 4, 6),
        source_url=daily_url,
    )

    assert reference.source_url == daily_url
    assert reference.hourly_source_url == api_url
    assert reference.high_f == 77
    assert round(float(reference.high_c), 3) == 25.0
    assert len(reference.hourly_points) == 2
    assert reference.hourly_points[1].local_time.isoformat() == "2026-04-06T11:53:00-07:00"
    assert reference.hourly_points[1].temperature_f == 77
    assert client.urls == [dated_daily_url, api_url]


def test_wunderground_provider_reuses_history_api_context_across_observation_fetches() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/ca/los-angeles/KLAX"
    dated_daily_url = f"{daily_url}/date/2026-04-06"
    station_api_url = (
        "https://api.weather.com/v1/location/KLAX%3A9%3AUS/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )
    site_api_url = (
        "https://api.weather.com/v1/geocode/33.9425/-118.4081/observations.json"
        "?language=en-US&units=e&apiKey=test-key"
    )
    page_html = '"SUN_API_KEY":"test-key"'
    timeseries_payload = json.dumps(
        {
            "observations": [
                {
                    "obs_id": "KLAX",
                    "key": "KLAX",
                    "valid_time_gmt": 1775497980,
                    "temp": 75,
                    "feels_like": 75,
                    "wx_phrase": "Mostly Cloudy",
                },
                {
                    "obs_id": "KLAX",
                    "key": "KLAX",
                    "valid_time_gmt": 1775501580,
                    "temp": 77,
                    "feels_like": 77,
                    "wx_phrase": "Mostly Cloudy",
                },
            ]
        }
    )
    site_payload = json.dumps(
        {
            "observation": {
                "key": "KLAX",
                "valid_time_gmt": 1775501580,
                "temp": 77,
                "feels_like": 77,
                "wx_phrase": "Mostly Cloudy",
            }
        }
    )
    client = _MappedHttpClient(
        {
            dated_daily_url: page_html,
            daily_url: page_html,
            station_api_url: timeseries_payload,
            site_api_url: site_payload,
        }
    )
    provider = WundergroundTemperatureProvider(http_client=client)  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="Los Angeles",
        requested_name="Los Angeles",
        display_name="Los Angeles, California, United States",
        timezone="America/Los_Angeles",
        latitude=33.9425,
        longitude=-118.4081,
        country_code="US",
        country="United States",
        admin1="California",
        reference_unit="F",
        wunderground_url=daily_url,
        market_terms=("los angeles",),
    )

    timeseries_reference = provider.fetch_observation_timeseries(
        city=city,
        target_date=date(2026, 4, 6),
        source_url=daily_url,
    )
    site_reference = provider.fetch_site_observation(
        city=city,
        target_date=date(2026, 4, 6),
        source_url=daily_url,
        latitude=33.9425,
        longitude=-118.4081,
        expected_station_code="KLAX",
    )

    assert timeseries_reference.hourly_source_url == station_api_url
    assert site_reference.hourly_source_url == site_api_url
    assert client.urls == [dated_daily_url, station_api_url, site_api_url]


def test_wunderground_provider_fetches_historical_observations_for_same_day_history() -> None:
    daily_url = "https://www.wunderground.com/history/daily/kr/incheon/RKSI"
    dated_daily_url = f"{daily_url}/date/2026-04-13"
    api_url = (
        "https://api.weather.com/v1/location/RKSI%3A9%3AKR/observations/historical.json"
        "?apiKey=test-key&units=e&startDate=20260413&endDate=20260413"
    )
    page_html = '"SUN_API_KEY":"test-key"'
    historical_payload = json.dumps(
        {
            "observations": [
                {
                    "obs_id": "RKSI",
                    "key": "RKSI",
                    "valid_time_gmt": 1776042000,
                    "temp": 63,
                    "feels_like": 63,
                    "wx_phrase": "Fair",
                },
                {
                    "obs_id": "RKSI",
                    "key": "RKSI",
                    "valid_time_gmt": 1776043800,
                    "temp": 64,
                    "feels_like": 64,
                    "wx_phrase": "Fair",
                },
                {
                    "obs_id": "RKSI",
                    "key": "RKSI",
                    "valid_time_gmt": 1776047400,
                    "temp": 68,
                    "feels_like": 68,
                    "wx_phrase": "Fair",
                },
            ]
        }
    )
    client = _MappedHttpClient(
        {
            dated_daily_url: page_html,
            daily_url: page_html,
            api_url: historical_payload,
        }
    )
    provider = WundergroundTemperatureProvider(http_client=client)  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="Seoul",
        requested_name="Seoul",
        display_name="Seoul, South Korea",
        timezone="Asia/Seoul",
        latitude=37.5665,
        longitude=126.9780,
        country_code="KR",
        country="South Korea",
        admin1="Seoul",
        reference_unit="F",
        wunderground_url=daily_url,
        market_terms=("seoul",),
    )

    reference = provider.fetch_historical_observations(
        city=city,
        target_date=date(2026, 4, 13),
        source_url=daily_url,
    )

    assert reference.source_url == daily_url
    assert reference.hourly_source_url == api_url
    assert reference.high_f == 68
    assert round(float(reference.high_c), 3) == 20.0
    assert len(reference.hourly_points) == 3
    assert reference.hourly_points[0].local_time.isoformat() == "2026-04-13T10:00:00+09:00"
    assert reference.hourly_points[2].temperature_f == 68
    assert client.urls == [dated_daily_url, api_url]


def test_wunderground_provider_accepts_historical_override_station_code() -> None:
    daily_url = "https://www.wunderground.com/history/daily/cn/shenzhen/ZGSZ"
    dated_daily_url = f"{daily_url}/date/2026-04-13"
    api_url = (
        "https://api.weather.com/v1/location/ZGSZ%3A9%3ACN/observations/historical.json"
        "?apiKey=test-key&units=e&startDate=20260413&endDate=20260413"
    )
    page_html = '"SUN_API_KEY":"test-key"'
    historical_payload = json.dumps(
        {
            "observations": [
                {
                    "obs_id": "45035",
                    "key": "45035",
                    "valid_time_gmt": 1776009600,
                    "temp": 77,
                    "feels_like": 77,
                    "wx_phrase": "Fair",
                },
                {
                    "obs_id": "45035",
                    "key": "45035",
                    "valid_time_gmt": 1776013200,
                    "temp": 79,
                    "feels_like": 79,
                    "wx_phrase": "Fair",
                },
            ]
        }
    )
    client = _MappedHttpClient(
        {
            dated_daily_url: page_html,
            daily_url: page_html,
            api_url: historical_payload,
        }
    )
    provider = WundergroundTemperatureProvider(http_client=client)  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="Shenzhen",
        requested_name="Shenzhen",
        display_name="Shenzhen, China",
        timezone="Asia/Shanghai",
        latitude=22.5431,
        longitude=114.0579,
        country_code="CN",
        country="China",
        admin1="Guangdong",
        reference_unit="F",
        wunderground_url=daily_url,
        market_terms=("shenzhen",),
    )

    reference = provider.fetch_historical_observations(
        city=city,
        target_date=date(2026, 4, 13),
        source_url=daily_url,
    )

    assert reference.source_url == daily_url
    assert reference.hourly_source_url == api_url
    assert reference.high_f == 79
    assert round(float(reference.high_c), 3) == 26.111
    assert len(reference.hourly_points) == 2
    assert reference.hourly_points[0].local_time.isoformat() == "2026-04-13T00:00:00+08:00"
    assert reference.hourly_points[1].temperature_f == 79
    assert client.urls == [dated_daily_url, api_url]


def test_wunderground_provider_accepts_historical_override_country_code() -> None:
    daily_url = "https://www.wunderground.com/history/daily/cn/taipei/RCTP"
    dated_daily_url = f"{daily_url}/date/2026-04-13"
    api_url = (
        "https://api.weather.com/v1/location/RCTP%3A9%3ATW/observations/historical.json"
        "?apiKey=test-key&units=e&startDate=20260413&endDate=20260413"
    )
    page_html = '"SUN_API_KEY":"test-key"'
    historical_payload = json.dumps(
        {
            "observations": [
                {
                    "obs_id": "RCTP",
                    "key": "RCTP",
                    "valid_time_gmt": 1776038400,
                    "temp": 68,
                    "feels_like": 68,
                    "wx_phrase": "Fair",
                },
                {
                    "obs_id": "RCTP",
                    "key": "RCTP",
                    "valid_time_gmt": 1776042000,
                    "temp": 69,
                    "feels_like": 69,
                    "wx_phrase": "Fair",
                },
            ]
        }
    )
    client = _MappedHttpClient(
        {
            dated_daily_url: page_html,
            daily_url: page_html,
            api_url: historical_payload,
        }
    )
    provider = WundergroundTemperatureProvider(http_client=client)  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="Taipei",
        requested_name="Taipei",
        display_name="Taipei, Taiwan",
        timezone="Asia/Taipei",
        latitude=25.033,
        longitude=121.5654,
        country_code=None,
        country=None,
        admin1=None,
        reference_unit="F",
        wunderground_url=daily_url,
        market_terms=("taipei",),
    )

    reference = provider.fetch_historical_observations(
        city=city,
        target_date=date(2026, 4, 13),
        source_url=daily_url,
    )

    assert reference.source_url == daily_url
    assert reference.hourly_source_url == api_url
    assert reference.high_f == 69
    assert round(float(reference.high_c), 3) == 20.556
    assert len(reference.hourly_points) == 2
    assert reference.hourly_points[0].local_time.isoformat() == "2026-04-13T08:00:00+08:00"
    assert reference.hourly_points[1].temperature_f == 69
    assert client.urls == [dated_daily_url, api_url]


def test_wunderground_provider_falls_back_to_hourly_history_when_station_timeseries_mismatches() -> None:
    daily_url = "https://www.wunderground.com/history/daily/us/fl/miami/KMIA"
    dated_daily_url = f"{daily_url}/date/2026-04-08"
    station_api_url = (
        "https://api.weather.com/v1/location/KMIA%3A9%3AUS/observations/timeseries.json"
        "?language=en-US&units=e&hours=23&apiKey=test-key"
    )
    history_api_url = (
        "https://api.weather.com/v3/wx/conditions/historical/hourly/1day"
        "?icaoCode=KMIA&units=e&language=en-US&format=json&apiKey=test-key"
    )
    page_html = (
        '"SUN_API_KEY":"test-key",'
        '"calendarDayTemperatureMax":[76],'
        '"temperatureMax":[76],'
        '"validTimeLocal":["2026-04-08T07:00:00-0400"]'
    )
    wrong_station_timeseries_payload = json.dumps(
        {
            "observations": [
                {
                    "obs_id": "KOPF",
                    "key": "KOPF",
                    "valid_time_gmt": 1775667180,
                    "temp": 79,
                    "feels_like": 82,
                    "wx_phrase": "Partly Cloudy",
                }
            ]
        }
    )
    history_payload = (
        '{"validTimeLocal":["2026-04-08T11:53:00-0400","2026-04-08T12:53:00-0400"],'
        '"temperature":[72,72],'
        '"temperatureFeelsLike":[72,72],'
        '"wxPhraseLong":["Heavy Rain","Light Rain"]}'
    )
    client = _MappedHttpClient(
        {
            dated_daily_url: page_html,
            daily_url: page_html,
            station_api_url: wrong_station_timeseries_payload,
            history_api_url: history_payload,
        }
    )
    provider = WundergroundTemperatureProvider(http_client=client)  # type: ignore[arg-type]
    city = ResolvedCity(
        city_key="Miami",
        requested_name="Miami",
        display_name="Miami, Florida, United States",
        timezone="America/New_York",
        latitude=25.795,
        longitude=-80.287,
        country_code="US",
        country="United States",
        admin1="Florida",
        reference_unit="F",
        wunderground_url=daily_url,
        market_terms=("miami",),
    )

    reference = provider.fetch_observation_timeseries(
        city=city,
        target_date=date(2026, 4, 8),
        source_url=daily_url,
    )

    assert reference.source_url == daily_url
    assert reference.hourly_source_url == history_api_url
    assert reference.high_f == 72
    assert round(float(reference.high_c), 3) == 22.222
    assert len(reference.hourly_points) == 2
    assert reference.hourly_points[1].local_time.isoformat() == "2026-04-08T12:53:00-04:00"
    assert client.urls == [dated_daily_url, station_api_url, history_api_url]
