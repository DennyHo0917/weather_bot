from datetime import date

import httpx

from pm_path_arb.temperature.history.models.schema import ForecastFetchRequest, StationMappingRecord
from pm_path_arb.temperature.history.providers.openmeteo_historical_forecast import (
    OpenMeteoHistoricalForecastProvider,
)
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient


def test_openmeteo_historical_forecast_provider_parses_hourly_rows() -> None:
    payload = {
        "hourly": {
            "time": ["2026-04-21T00:00", "2026-04-21T01:00"],
            "temperature_2m": [12.5, 13.0],
            "dew_point_2m": [5.2, 5.1],
            "cloud_cover": [10, 20],
            "wind_speed_10m": [1.5, 2.0],
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    provider = OpenMeteoHistoricalForecastProvider(
        requester=ResilientHttpClient(
            namespace="openmeteo_test",
            http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        )
    )
    request = ForecastFetchRequest(
        station=StationMappingRecord(
            polymarket_city="Chicago",
            settlement_station_name="Chicago O'Hare Intl Airport",
            icao="KORD",
            lat=41.9742,
            lon=-87.9073,
            timezone="America/Chicago",
        ),
        start_date=date(2026, 4, 21),
        end_date=date(2026, 4, 21),
    )

    records = provider.fetch(request)

    assert len(records) == 2
    assert records[0].record_type == "hourly_forecast"
    assert records[0].temperature_2m_c == 12.5
    assert records[1].cloud_cover_pct == 20.0
