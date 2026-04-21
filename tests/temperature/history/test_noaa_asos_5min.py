from datetime import date

import httpx

from pm_path_arb.temperature.history.models.schema import ObservationFetchRequest, StationMappingRecord
from pm_path_arb.temperature.history.providers.noaa_asos_5min import NoaaAsosFiveMinuteProvider
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient


def test_noaa_asos_5min_provider_parses_station_month_lines() -> None:
    payload = (
        "14933KDSM DSM20210801000011008/01/21 00:00:31  5-MIN "
        "KDSM 010600Z 32006KT 6SM HZ FU CLR 22/17 A3006 RMK AO2 T02170167 $\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=payload)

    provider = NoaaAsosFiveMinuteProvider(
        requester=ResilientHttpClient(
            namespace="asos5_test",
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
    )
    request = ObservationFetchRequest(
        station=StationMappingRecord(
            polymarket_city="Des Moines",
            settlement_station_name="Des Moines International Airport",
            icao="KDSM",
            timezone="America/Chicago",
        ),
        start_date=date(2021, 8, 1),
        end_date=date(2021, 8, 1),
    )

    records = provider.fetch(request)

    assert len(records) == 1
    assert records[0].temperature_c == 22.0
    assert records[0].wind_speed_mps == 3.087
