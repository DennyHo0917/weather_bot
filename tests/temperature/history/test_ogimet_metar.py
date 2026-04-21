from datetime import date

import httpx

from pm_path_arb.temperature.history.models.schema import ObservationFetchRequest, StationMappingRecord
from pm_path_arb.temperature.history.providers.ogimet_metar import OgimetMetarProvider
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient


def test_ogimet_metar_provider_parses_html_rows() -> None:
    payload = """
SA 21/04/2026 17:51->
    METAR KORD 211751Z 22012KT FEW030 SCT250 26/17 A2992 RMK AO2=
SA 21/04/2026 18:00->
    METAR KORD NIL=
"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=payload)

    provider = OgimetMetarProvider(
        requester=ResilientHttpClient(
            namespace="ogimet_test",
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
    )
    request = ObservationFetchRequest(
        station=StationMappingRecord(
            polymarket_city="Chicago",
            settlement_station_name="Chicago O'Hare Intl Airport",
            icao="KORD",
            timezone="America/Chicago",
        ),
        start_date=date(2026, 4, 21),
        end_date=date(2026, 4, 21),
    )

    records = provider.fetch(request)

    assert len(records) == 2
    assert records[0].temperature_c == 26.0
    assert records[1].qc_flag == "missing"
