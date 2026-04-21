from datetime import date

import httpx

from pm_path_arb.temperature.history.models.schema import ObservationFetchRequest, StationMappingRecord
from pm_path_arb.temperature.history.providers.iem_metar import IemMetarProvider
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient


def _request() -> ObservationFetchRequest:
    return ObservationFetchRequest(
        station=StationMappingRecord(
            polymarket_city="Chicago",
            settlement_station_name="Chicago O'Hare Intl Airport",
            icao="KORD",
            iata="ORD",
            lat=41.9742,
            lon=-87.9073,
            timezone="America/Chicago",
            country="US",
        ),
        start_date=date(2026, 4, 20),
        end_date=date(2026, 4, 21),
    )


def test_iem_metar_provider_parses_csv_rows() -> None:
    payload = """station,valid,tmpf,dwpf,relh,drct,sknt,metar,skyc1,skyc2,skyc3,skyc4
ORD,2026-04-21 17:51,78.8,62.6,58,220.00,12.00,KORD 211751Z 22012KT FEW030 SCT250 26/17 A2992 RMK AO2,FEW,SCT,,\n"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=payload)

    provider = IemMetarProvider(
        requester=ResilientHttpClient(
            namespace="iem_metar_test",
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
    )

    records = provider.fetch(_request())

    assert len(records) == 1
    assert records[0].source == "iem_metar"
    assert records[0].temperature_c == 26.0
    assert records[0].dewpoint_c == 17.0
    assert records[0].wind_speed_mps == 6.173
    assert records[0].cloud_cover_text == "FEW SCT"


def test_iem_metar_provider_tolerates_string_null_scalars() -> None:
    payload = """station,valid,tmpf,dwpf,relh,drct,sknt,metar,skyc1,skyc2,skyc3,skyc4
ORD,2026-04-21 17:51,null,null,58,null,null,KORD 211751Z /////KT FEW030 SCT250 26/17 A2992 RMK AO2,FEW,SCT,,\n"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=payload)

    provider = IemMetarProvider(
        requester=ResilientHttpClient(
            namespace="iem_metar_test",
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
    )

    records = provider.fetch(_request())

    assert len(records) == 1
    assert records[0].temperature_c == 26.0
    assert records[0].dewpoint_c == 17.0
    assert records[0].wind_speed_mps is None
    assert records[0].wind_dir_deg is None
