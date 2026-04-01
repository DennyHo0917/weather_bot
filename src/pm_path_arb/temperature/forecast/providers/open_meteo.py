from __future__ import annotations

import httpx

from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.forecast.providers._open_meteo import OpenMeteoForecastApiClient
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ProviderKind


class OpenMeteoForecastProvider:
    provider_id = "open_meteo"
    provider_kind = ProviderKind.PRIMARY

    def __init__(self, *, http_client: httpx.Client | None = None) -> None:
        self._client = OpenMeteoForecastApiClient(
            endpoint_path="/v1/forecast",
            provider_id=self.provider_id,
            provider_name="Open-Meteo",
            provider_kind=self.provider_kind,
            http_client=http_client,
        )

    def fetch(self, request: ForecastRequest) -> ProviderForecast:
        return self._client.fetch(request)
