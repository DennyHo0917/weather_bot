from pathlib import Path

from pm_path_arb.weather.cities import CityResolutionService, FileCityResolutionCache
from pm_path_arb.weather.models import CityResolutionResult


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _FakeHttpClient:
    def __init__(self, payloads: dict[str, dict]) -> None:
        self._payloads = payloads
        self.calls = 0

    def get(self, _url: str, *, params: dict[str, object]):
        self.calls += 1
        return _FakeResponse(self._payloads[str(params["name"])])


def test_city_resolution_service_resolves_unique_city_and_uses_cache(tmp_path: Path) -> None:
    cache = FileCityResolutionCache(tmp_path / "city-cache.json")
    payloads = {
        "San Francisco": {
            "results": [
                {
                    "name": "San Francisco",
                    "latitude": 37.77493,
                    "longitude": -122.41942,
                    "country_code": "US",
                    "country": "United States",
                    "admin1": "California",
                    "timezone": "America/Los_Angeles",
                    "population": 864816,
                    "feature_code": "PPLA2",
                },
                {
                    "name": "San Francisco",
                    "latitude": 13.7,
                    "longitude": -88.1,
                    "country_code": "SV",
                    "country": "El Salvador",
                    "admin1": "Departamento de Morazán",
                    "timezone": "America/El_Salvador",
                    "population": 16152,
                    "feature_code": "PPLA",
                },
            ]
        }
    }
    client = _FakeHttpClient(payloads)
    service = CityResolutionService(cache=cache, http_client=client)  # type: ignore[arg-type]

    result = service.resolve("San Francisco")

    assert result.status == "resolved"
    assert result.city is not None
    assert result.city.timezone == "America/Los_Angeles"
    assert result.city.wunderground_url.endswith("/weather/37.77493,-122.41942")

    cached_client = _FakeHttpClient({})
    cached_service = CityResolutionService(cache=cache, http_client=cached_client)  # type: ignore[arg-type]
    cached = cached_service.resolve("San Francisco")

    assert cached.status == "resolved"
    assert cached.city is not None
    assert cached.city.timezone == "America/Los_Angeles"
    assert cached_client.calls == 0


def test_city_resolution_service_marks_ambiguous_city(tmp_path: Path) -> None:
    cache = FileCityResolutionCache(tmp_path / "city-cache.json")
    client = _FakeHttpClient(
        {
            "Springfield": {
                "results": [
                    {
                        "name": "Springfield",
                        "latitude": 37.21533,
                        "longitude": -93.29824,
                        "country_code": "US",
                        "country": "United States",
                        "admin1": "Missouri",
                        "timezone": "America/Chicago",
                        "population": 170188,
                        "feature_code": "PPLA2",
                    },
                    {
                        "name": "Springfield",
                        "latitude": 42.10148,
                        "longitude": -72.58981,
                        "country_code": "US",
                        "country": "United States",
                        "admin1": "Massachusetts",
                        "timezone": "America/New_York",
                        "population": 154341,
                        "feature_code": "PPL",
                    },
                ]
            }
        }
    )
    service = CityResolutionService(cache=cache, http_client=client)  # type: ignore[arg-type]

    result = service.resolve("Springfield")

    assert result.status == "ambiguous"
    assert result.city is None
    assert result.warnings == ["ambiguous_city"]


def test_city_resolution_service_maps_hk_and_nyc_aliases(tmp_path: Path) -> None:
    cache = FileCityResolutionCache(tmp_path / "city-cache.json")
    client = _FakeHttpClient(
        {
            "Hong Kong": {
                "results": [
                    {
                        "name": "Hong Kong",
                        "latitude": 22.27832,
                        "longitude": 114.17469,
                        "country_code": None,
                        "country": None,
                        "admin1": None,
                        "timezone": "Asia/Hong_Kong",
                        "population": 7491609,
                        "feature_code": "PPLC",
                    },
                    {
                        "name": "Hong Kong",
                        "latitude": 24.0,
                        "longitude": 111.0,
                        "country_code": "CN",
                        "country": "China",
                        "admin1": "Guangxi",
                        "timezone": "Asia/Shanghai",
                        "population": 5,
                        "feature_code": "PPL",
                    },
                ]
            },
            "New York City": {
                "results": [
                    {
                        "name": "New York",
                        "latitude": 40.71427,
                        "longitude": -74.00597,
                        "country_code": "US",
                        "country": "United States",
                        "admin1": "New York",
                        "timezone": "America/New_York",
                        "population": 8804190,
                        "feature_code": "PPL",
                    }
                ]
            },
        }
    )
    service = CityResolutionService(cache=cache, http_client=client)  # type: ignore[arg-type]

    hk = service.resolve("HK")
    nyc = service.resolve("NYC")

    assert hk.status == "resolved"
    assert hk.city is not None
    assert hk.city.timezone == "Asia/Hong_Kong"
    assert set(hk.city.market_terms) == {"hong kong", "hk"}

    assert nyc.status == "resolved"
    assert nyc.city is not None
    assert nyc.city.timezone == "America/New_York"
    assert set(nyc.city.market_terms) == {"new york", "nyc"}


def test_city_resolution_service_recomputes_alias_cache_entries(tmp_path: Path) -> None:
    cache = FileCityResolutionCache(tmp_path / "city-cache.json")
    cache.save(
        {
            "nyc": CityResolutionResult(requested_name="nyc", status="ambiguous", warnings=["ambiguous_city"])
        }
    )
    client = _FakeHttpClient(
        {
            "New York City": {
                "results": [
                    {
                        "name": "New York",
                        "latitude": 40.71427,
                        "longitude": -74.00597,
                        "country_code": "US",
                        "country": "United States",
                        "admin1": "New York",
                        "timezone": "America/New_York",
                        "population": 8804190,
                        "feature_code": "PPL",
                    }
                ]
            }
        }
    )
    service = CityResolutionService(cache=cache, http_client=client)  # type: ignore[arg-type]

    result = service.resolve("NYC")

    assert result.status == "resolved"
    assert result.city is not None
    assert result.city.timezone == "America/New_York"
    assert client.calls == 1


def test_city_resolution_service_maps_helsinki_and_sao_paulo_aliases(tmp_path: Path) -> None:
    cache = FileCityResolutionCache(tmp_path / "city-cache.json")
    client = _FakeHttpClient(
        {
            "Helsingfors": {
                "results": [
                    {
                        "name": "Helsingfors",
                        "latitude": 60.16952,
                        "longitude": 24.93545,
                        "country_code": "FI",
                        "country": "Finland",
                        "admin1": "Uusimaa",
                        "timezone": "Europe/Helsinki",
                        "population": 658864,
                        "feature_code": "PPLC",
                    },
                    {
                        "name": "Helsinki Airport",
                        "latitude": 60.31722,
                        "longitude": 24.9633,
                        "country_code": "FI",
                        "country": "Finland",
                        "admin1": "Uusimaa",
                        "timezone": "Europe/Helsinki",
                        "population": None,
                        "feature_code": "AIRP",
                    },
                ]
            },
            "São Paulo": {
                "results": [
                    {
                        "name": "São Paulo",
                        "latitude": -23.5475,
                        "longitude": -46.63611,
                        "country_code": "BR",
                        "country": "Brazil",
                        "admin1": "Sao Paulo",
                        "timezone": "America/Sao_Paulo",
                        "population": 12400232,
                        "feature_code": "PPLA",
                    },
                    {
                        "name": "São Paulo",
                        "latitude": 39.0,
                        "longitude": -8.0,
                        "country_code": "PT",
                        "country": "Portugal",
                        "admin1": "Leiria",
                        "timezone": "Europe/Lisbon",
                        "population": None,
                        "feature_code": "PPL",
                    },
                ]
            },
        }
    )
    service = CityResolutionService(cache=cache, http_client=client)  # type: ignore[arg-type]

    helsinki = service.resolve("Helsinki")
    sao_paulo = service.resolve("Sao Paulo")

    assert helsinki.status == "resolved"
    assert helsinki.city is not None
    assert helsinki.city.timezone == "Europe/Helsinki"
    assert set(helsinki.city.market_terms) == {"helsinki", "helsingfors"}

    assert sao_paulo.status == "resolved"
    assert sao_paulo.city is not None
    assert sao_paulo.city.timezone == "America/Sao_Paulo"
    assert set(sao_paulo.city.market_terms) == {"sao paulo", "são paulo"}
