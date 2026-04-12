from datetime import date

import httpx

from pm_path_arb.temperature.catalog.resolution import TemperatureResolutionContractParser
from pm_path_arb.temperature.forecast import TemperatureForecastAlignmentService
from pm_path_arb.temperature.models import ResolutionSource, TemperatureCityProfile
from pm_path_arb.temperature.types import TemperatureMetric


def _city() -> TemperatureCityProfile:
    return TemperatureCityProfile(
        city_key="london",
        requested_name="London",
        display_name="London",
        timezone="Europe/London",
        latitude=51.5072,
        longitude=-0.1276,
        country_code="GB",
        country="United Kingdom",
        admin1="England",
    )


def _new_york_city() -> TemperatureCityProfile:
    return TemperatureCityProfile(
        city_key="new york",
        requested_name="New York",
        display_name="New York",
        timezone="America/New_York",
        latitude=40.7128,
        longitude=-74.0060,
        country_code="US",
        country="United States",
        admin1="New York",
    )


def _cape_town_city() -> TemperatureCityProfile:
    return TemperatureCityProfile(
        city_key="cape town",
        requested_name="Cape Town",
        display_name="Cape Town",
        timezone="Africa/Johannesburg",
        latitude=-33.9258,
        longitude=18.4232,
        country_code="ZA",
        country="South Africa",
        admin1="Western Cape",
    )


def _lagos_city() -> TemperatureCityProfile:
    return TemperatureCityProfile(
        city_key="lagos",
        requested_name="Lagos",
        display_name="Lagos",
        timezone="Africa/Lagos",
        latitude=6.4541,
        longitude=3.3947,
        country_code="NG",
        country="Nigeria",
        admin1="Lagos",
    )


def _jeddah_city() -> TemperatureCityProfile:
    return TemperatureCityProfile(
        city_key="jeddah",
        requested_name="Jeddah",
        display_name="Jeddah",
        timezone="Asia/Riyadh",
        latitude=21.4901,
        longitude=39.1862,
        country_code="SA",
        country="Saudi Arabia",
        admin1="Mecca Region",
    )


def test_resolution_parser_extracts_coordinates_from_source_url() -> None:
    parser = TemperatureResolutionContractParser()

    resolution_source = parser.build_resolution_source(
        timezone="Europe/London",
        metric=TemperatureMetric.DAILY_HIGH,
        text_candidates=["https://www.wunderground.com/weather/51.4706,-0.4619"],
    )

    assert resolution_source is not None
    assert resolution_source.latitude == 51.4706
    assert resolution_source.longitude == -0.4619


def test_resolution_parser_extracts_station_code_from_parenthetical_airport_code() -> None:
    parser = TemperatureResolutionContractParser()

    resolution_source = parser.build_resolution_source(
        timezone="Europe/London",
        metric=TemperatureMetric.DAILY_HIGH,
        text_candidates=["Resolves according to Heathrow Airport (LHR)."],
    )

    assert resolution_source is not None
    assert resolution_source.station_id == "LHR"
    assert resolution_source.metadata["station_id_source"] == "parenthetical_code"


def test_resolution_parser_extracts_station_code_from_url_path() -> None:
    parser = TemperatureResolutionContractParser()

    resolution_source = parser.build_resolution_source(
        timezone="America/New_York",
        metric=TemperatureMetric.DAILY_HIGH,
        text_candidates=["https://example.com/weather/us/ny/new-york-city/KNYC"],
    )

    assert resolution_source is not None
    assert resolution_source.station_id == "KNYC"
    assert resolution_source.metadata["station_id_source"] == "url_segment"


def test_resolution_parser_prefers_weather_gov_site_query_param() -> None:
    parser = TemperatureResolutionContractParser()

    resolution_source = parser.build_resolution_source(
        timezone="Asia/Taipei",
        metric=TemperatureMetric.DAILY_HIGH,
        text_candidates=["https://www.weather.gov/wrh/timeseries?site=RCTP"],
    )

    assert resolution_source is not None
    assert resolution_source.station_id == "RCTP"
    assert resolution_source.metadata["station_id_source"] == "url_segment"


def test_resolution_parser_prefers_wunderground_url_station_id_over_natural_language_once() -> None:
    parser = TemperatureResolutionContractParser()

    resolution_source = parser.build_resolution_source(
        timezone="Europe/London",
        metric=TemperatureMetric.DAILY_HIGH,
        text_candidates=[
            (
                "This market will resolve to the temperature range that contains the highest "
                "temperature recorded at the London City Airport Station in degrees Celsius on 8 Apr '26. "
                "The resolution source for this market will be information from Wunderground, "
                "specifically the highest temperature recorded for all times on this day by the "
                "Forecast for the London City Airport Station once information is finalized, "
                "available here: https://www.wunderground.com/history/daily/gb/london/EGLC."
            )
        ],
    )

    assert resolution_source is not None
    assert resolution_source.source_name == "wunderground.com"
    assert resolution_source.station_id == "EGLC"
    assert resolution_source.station_name == "London City Airport"
    assert resolution_source.url == "https://www.wunderground.com/history/daily/gb/london/EGLC"
    assert resolution_source.metadata["station_id_source"] == "url_segment"


def test_alignment_service_uses_resolution_contract_coordinates() -> None:
    service = TemperatureForecastAlignmentService()

    resolution = service.resolve(
        city=_city(),
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_name="Heathrow",
            latitude=51.4706,
            longitude=-0.4619,
        ),
    )

    assert resolution.latitude == 51.4706
    assert resolution.longitude == -0.4619
    assert resolution.contract_alignment_mode == "station_coordinates_aligned"


def test_alignment_service_geocodes_station_name_when_needed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/search"
        assert request.url.params["name"] == "Heathrow London"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "name": "Heathrow Airport",
                        "latitude": 51.4706,
                        "longitude": -0.4619,
                        "country_code": "GB",
                        "timezone": "Europe/London",
                        "feature_code": "AIRP",
                    }
                ]
            },
            request=request,
        )

    service = TemperatureForecastAlignmentService(
        geocoder=_HttpStationGeocoder(
            httpx.Client(
                base_url="https://geocoding-api.open-meteo.com",
                transport=httpx.MockTransport(handler),
            )
        )
    )

    resolution = service.resolve(
        city=_city(),
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_name="Heathrow",
        ),
    )

    assert resolution.latitude == 51.4706
    assert resolution.longitude == -0.4619
    assert resolution.contract_alignment_mode == "station_name_aligned"
    assert resolution.metadata["matched_name"] == "Heathrow Airport"


def test_alignment_service_uses_station_registry_for_airport_code() -> None:
    service = TemperatureForecastAlignmentService(
        geocoder=_FailingGeocoder(),
    )

    resolution = service.resolve(
        city=_city(),
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="LHR",
        ),
    )

    assert resolution.latitude == 51.4706
    assert resolution.longitude == -0.4619
    assert resolution.contract_alignment_mode == "station_id_aligned"
    assert resolution.metadata["alignment_source"] == "station_registry_id"


def test_alignment_service_uses_station_registry_for_weather_station_code() -> None:
    service = TemperatureForecastAlignmentService(
        geocoder=_FailingGeocoder(),
    )

    resolution = service.resolve(
        city=_new_york_city(),
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="America/New_York",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="KNYC",
        ),
    )

    assert resolution.latitude == 40.7794
    assert resolution.longitude == -73.969
    assert resolution.contract_alignment_mode == "station_id_aligned"
    assert resolution.metadata["alignment_source"] == "station_registry_id"


def test_alignment_service_uses_station_registry_for_station_name() -> None:
    service = TemperatureForecastAlignmentService(
        geocoder=_FailingGeocoder(),
    )

    resolution = service.resolve(
        city=_new_york_city(),
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="America/New_York",
            metric=TemperatureMetric.DAILY_HIGH,
            station_name="Central Park weather station",
        ),
    )

    assert resolution.latitude == 40.7794
    assert resolution.longitude == -73.969
    assert resolution.contract_alignment_mode == "station_name_aligned"
    assert resolution.metadata["alignment_source"] == "station_registry_name"


def test_alignment_service_uses_station_registry_for_cape_town_station_code() -> None:
    service = TemperatureForecastAlignmentService(
        geocoder=_FailingGeocoder(),
    )

    resolution = service.resolve(
        city=_cape_town_city(),
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Africa/Johannesburg",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="FACT",
        ),
    )

    assert resolution.latitude == -33.9648
    assert resolution.longitude == 18.6017
    assert resolution.contract_alignment_mode == "station_id_aligned"
    assert resolution.metadata["alignment_source"] == "station_registry_id"


def test_alignment_service_uses_station_registry_for_lagos_station_name() -> None:
    service = TemperatureForecastAlignmentService(
        geocoder=_FailingGeocoder(),
    )

    resolution = service.resolve(
        city=_lagos_city(),
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Africa/Lagos",
            metric=TemperatureMetric.DAILY_HIGH,
            station_name="Murtala Muhammed International Airport",
        ),
    )

    assert resolution.latitude == 6.5774
    assert resolution.longitude == 3.3212
    assert resolution.contract_alignment_mode == "station_name_aligned"
    assert resolution.metadata["alignment_source"] == "station_registry_name"


def test_alignment_service_uses_station_registry_for_jeddah_airport_code() -> None:
    service = TemperatureForecastAlignmentService(
        geocoder=_FailingGeocoder(),
    )

    resolution = service.resolve(
        city=_jeddah_city(),
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Asia/Riyadh",
            metric=TemperatureMetric.DAILY_HIGH,
            station_id="JED",
        ),
    )

    assert resolution.latitude == 21.6702
    assert resolution.longitude == 39.1525
    assert resolution.contract_alignment_mode == "station_id_aligned"
    assert resolution.metadata["alignment_source"] == "station_registry_id"


def test_alignment_service_falls_back_when_station_name_cannot_be_matched() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "name": "London",
                        "latitude": 51.5072,
                        "longitude": -0.1276,
                        "country_code": "GB",
                        "timezone": "Europe/London",
                        "feature_code": "PPLC",
                    }
                ]
            },
            request=request,
        )

    service = TemperatureForecastAlignmentService(
        geocoder=_HttpStationGeocoder(
            httpx.Client(
                base_url="https://geocoding-api.open-meteo.com",
                transport=httpx.MockTransport(handler),
            )
        )
    )

    resolution = service.resolve(
        city=_city(),
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
            station_name="Unknown Observation Tower",
        ),
    )

    assert resolution.latitude == 51.5072
    assert resolution.longitude == -0.1276
    assert resolution.contract_alignment_mode == "city_coordinates_fallback"


class _HttpStationGeocoder:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def search(self, *, query: str, country_code: str | None = None):
        params = {"name": query}
        if country_code is not None:
            params["countryCode"] = country_code
        response = self._client.get("/v1/search", params=params)
        payload = response.json()
        results = payload.get("results", [])
        return [
            _Candidate(
                name=item["name"],
                latitude=item["latitude"],
                longitude=item["longitude"],
                country_code=item.get("country_code"),
                admin1=item.get("admin1"),
                admin2=item.get("admin2"),
                timezone=item.get("timezone"),
                feature_code=item.get("feature_code"),
            )
            for item in results
        ]


class _Candidate:
    def __init__(
        self,
        *,
        name: str,
        latitude: float,
        longitude: float,
        country_code: str | None = None,
        admin1: str | None = None,
        admin2: str | None = None,
        timezone: str | None = None,
        feature_code: str | None = None,
    ) -> None:
        self.name = name
        self.latitude = latitude
        self.longitude = longitude
        self.country_code = country_code
        self.admin1 = admin1
        self.admin2 = admin2
        self.timezone = timezone
        self.feature_code = feature_code


class _FailingGeocoder:
    def search(self, *, query: str, country_code: str | None = None):
        raise AssertionError(f"registry hit expected before geocoder search for query={query} country_code={country_code}")
