from datetime import date

import httpx

from pm_path_arb.temperature.history.models.schema import ForecastFetchRequest, StationMappingRecord
from pm_path_arb.temperature.history.providers.iem_taf import IemTafProvider
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient


def test_iem_taf_provider_parses_grouped_products() -> None:
    payload = """station,valid,fx_valid,raw,is_tempo,fx_valid_end,sknt,drct,gust,visibility,presentwx,skyc,skyl,ws_level,ws_drct,ws_sknt,product_id,ftype,is_amendment
KORD,2026-04-21 05:35,2026-04-21 05:35,22007KT P6SM BKN200,False,,7.0,220.0,0.0,6.01,[],['BKN'],[20000],,,,202604210535-KCHI-FTUS43-TAFORD,Observation,False
KORD,2026-04-21 05:35,2026-04-21 07:00,FM210700 24012KT P6SM BKN200,False,,12.0,240.0,0.0,6.01,[],['BKN'],[20000],,,,202604210535-KCHI-FTUS43-TAFORD,Forecast,False
"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=payload)

    provider = IemTafProvider(
        requester=ResilientHttpClient(
            namespace="iem_taf_test",
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
    )
    request = ForecastFetchRequest(
        station=StationMappingRecord(
            polymarket_city="Chicago",
            settlement_station_name="Chicago O'Hare Intl Airport",
            icao="KORD",
            iata="ORD",
            timezone="America/Chicago",
        ),
        start_date=date(2026, 4, 21),
        end_date=date(2026, 4, 21),
    )

    records = provider.fetch(request)

    assert len(records) == 1
    assert records[0].record_type == "taf"
    assert "FM210700" in records[0].raw_taf
