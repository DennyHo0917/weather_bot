from datetime import date

import httpx

from pm_path_arb.temperature.history.models.schema import ObservationFetchRequest, StationMappingRecord
from pm_path_arb.temperature.history.providers.noaa_isd import NoaaIsdProvider
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient


def test_noaa_isd_provider_parses_access_api_rows() -> None:
    payload = [
        {
            "DATE": "2021-08-01T00:00:00",
            "TMP": "+0220,1",
            "DEW": "+0170,1",
            "WND": "320,1,N,0031,1",
            "GA1": "CLR",
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    provider = NoaaIsdProvider(
        requester=ResilientHttpClient(
            namespace="isd_test",
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
    )
    request = ObservationFetchRequest(
        station=StationMappingRecord(
            polymarket_city="Des Moines",
            settlement_station_name="Des Moines International Airport",
            icao="KDSM",
            timezone="America/Chicago",
            notes="isd_station_id=72546014933",
        ),
        start_date=date(2021, 8, 1),
        end_date=date(2021, 8, 1),
    )

    records = provider.fetch(request)

    assert len(records) == 1
    assert records[0].temperature_c == 22.0
    assert records[0].dewpoint_c == 17.0
    assert records[0].wind_dir_deg == 320
    assert records[0].wind_speed_mps == 3.1
