from datetime import datetime, timezone

from pm_path_arb.weather.discovery import WeatherMarketDiscoveryService
from pm_path_arb.weather.models import ResolvedCity


class _FakeGammaClient:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def public_search(self, *, query: str, **kwargs):
        del kwargs
        self.queries.append(query)
        if query not in {"San Francisco", "san francisco"}:
            return {"events": []}
        return {
            "events": [
                {
                    "id": "event-sf",
                    "slug": "sf-temp-2026-03-24",
                    "title": "Highest temperature in San Francisco on March 24, 2026",
                    "description": "Resolves using Wunderground official forecast.",
                    "resolutionSource": "https://www.wunderground.com/weather/37.77493,-122.41942",
                    "endDate": "2026-03-24T23:59:00Z",
                    "markets": [
                        {
                            "id": "market-13",
                            "conditionId": "0x13",
                            "question": "Will the highest temperature in San Francisco be 13C on March 24?",
                            "description": "Resolves using Wunderground official forecast.",
                            "resolutionSource": "https://www.wunderground.com/weather/37.77493,-122.41942",
                            "slug": "sf-13c",
                            "outcomes": '["Yes","No"]',
                            "clobTokenIds": '["tok-13-yes","tok-13-no"]',
                            "active": True,
                            "closed": False,
                        },
                        {
                            "id": "market-14",
                            "conditionId": "0x14",
                            "question": "Will the highest temperature in San Francisco be 14C on March 24?",
                            "description": "Resolves using Wunderground official forecast.",
                            "resolutionSource": "https://www.wunderground.com/weather/37.77493,-122.41942",
                            "slug": "sf-14c",
                            "outcomes": '["Yes","No"]',
                            "clobTokenIds": '["tok-14-yes","tok-14-no"]',
                            "active": True,
                            "closed": False,
                        },
                    ],
                }
            ]
        }


class _FakeFahrenheitGammaClient:
    def public_search(self, *, query: str, **kwargs):
        del kwargs
        if query not in {"New York", "new york", "NYC", "nyc"}:
            return {"events": []}
        return {
            "events": [
                {
                    "id": "event-nyc",
                    "slug": "nyc-temp-2026-03-25",
                    "title": "Highest temperature in New York City on March 25, 2026",
                    "description": "Resolves using Wunderground official forecast.",
                    "resolutionSource": "https://www.wunderground.com/weather/40.71427,-74.00597",
                    "endDate": "2026-03-25T23:59:00-04:00",
                    "markets": [
                        {
                            "id": "market-52-53f",
                            "conditionId": "0x52f",
                            "question": "Will the highest temperature in New York City be between 52-53°F on March 25?",
                            "description": "Resolves using Wunderground official forecast.",
                            "resolutionSource": "https://www.wunderground.com/weather/40.71427,-74.00597",
                            "slug": "nyc-52-53f",
                            "outcomes": '["Yes","No"]',
                            "clobTokenIds": '["tok-52-53f-yes","tok-52-53f-no"]',
                            "active": True,
                            "closed": False,
                            "lowerBound": "52",
                            "upperBound": "53",
                        }
                    ],
                }
            ]
        }


class _FakeOpenEndedGammaClient:
    def public_search(self, *, query: str, **kwargs):
        del kwargs
        if query not in {"HK", "hk", "Hong Kong", "hong kong"}:
            return {"events": []}
        return {
            "events": [
                {
                    "id": "event-hk",
                    "slug": "hk-temp-2026-03-25",
                    "title": "Highest temperature in Hong Kong on March 25, 2026",
                    "description": "Resolves using Wunderground official forecast.",
                    "resolutionSource": "https://www.wunderground.com/weather/22.27832,114.17469",
                    "endDate": "2026-03-25T23:59:00+08:00",
                    "markets": [
                        {
                            "id": "market-28plus",
                            "conditionId": "0x28plus",
                            "question": "Will the highest temperature in Hong Kong be 28°C or higher on March 25?",
                            "description": "Resolves using Wunderground official forecast.",
                            "resolutionSource": "https://www.wunderground.com/weather/22.27832,114.17469",
                            "slug": "hk-28c-or-higher",
                            "outcomes": '["Yes","No"]',
                            "clobTokenIds": '["tok-28plus-yes","tok-28plus-no"]',
                            "active": True,
                            "closed": False,
                        }
                    ],
                }
            ]
        }


def test_weather_discovery_groups_same_city_event_into_market_spec() -> None:
    gamma_client = _FakeGammaClient()
    service = WeatherMarketDiscoveryService(
        gamma_client=gamma_client,
        market_page_size=100,
        market_max_pages=1,
    )

    specs = service.discover(
        cities=[
            ResolvedCity(
                city_key="San Francisco",
                requested_name="San Francisco",
                display_name="San Francisco, California, United States",
                timezone="UTC",
                latitude=37.77493,
                longitude=-122.41942,
                country_code="US",
                country="United States",
                admin1="California",
                reference_unit="F",
                wunderground_url="https://www.wunderground.com/weather/37.77493,-122.41942",
                market_terms=("san francisco",),
            )
        ],
        as_of=datetime(2026, 3, 24, 12, tzinfo=timezone.utc),
    )

    assert len(specs) == 1
    assert specs[0].city_key == "San Francisco"
    assert specs[0].event_id == "event-sf"
    assert [bucket.bucket_values for bucket in specs[0].buckets] == [(13,), (14,)]
    assert any(query.casefold() == "san francisco" for query in gamma_client.queries)


def test_weather_discovery_infers_fahrenheit_market_unit() -> None:
    service = WeatherMarketDiscoveryService(
        gamma_client=_FakeFahrenheitGammaClient(),
        market_page_size=100,
        market_max_pages=1,
    )

    specs = service.discover(
        cities=[
            ResolvedCity(
                city_key="NYC",
                requested_name="NYC",
                display_name="New York, New York, United States",
                timezone="America/New_York",
                latitude=40.71427,
                longitude=-74.00597,
                country_code="US",
                country="United States",
                admin1="New York",
                reference_unit="F",
                wunderground_url="https://www.wunderground.com/weather/40.71427,-74.00597",
                market_terms=("nyc", "new york"),
            )
        ],
        as_of=datetime(2026, 3, 25, 12, tzinfo=timezone.utc),
    )

    assert len(specs) == 1
    assert specs[0].unit == "F"
    assert specs[0].buckets[0].matches(53) is True


def test_weather_discovery_parses_open_ended_bucket_bounds_from_question() -> None:
    service = WeatherMarketDiscoveryService(
        gamma_client=_FakeOpenEndedGammaClient(),
        market_page_size=100,
        market_max_pages=1,
    )

    specs = service.discover(
        cities=[
            ResolvedCity(
                city_key="HK",
                requested_name="HK",
                display_name="Hong Kong",
                timezone="Asia/Hong_Kong",
                latitude=22.27832,
                longitude=114.17469,
                country_code="HK",
                country="Hong Kong",
                admin1=None,
                reference_unit="F",
                wunderground_url="https://www.wunderground.com/weather/22.27832,114.17469",
                market_terms=("hk", "hong kong"),
            )
        ],
        as_of=datetime(2026, 3, 25, 12, tzinfo=timezone.utc),
    )

    assert len(specs) == 1
    assert specs[0].unit == "C"
    assert specs[0].buckets[0].matches(31) is True
