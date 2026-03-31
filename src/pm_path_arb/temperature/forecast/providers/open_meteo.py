from __future__ import annotations

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ProviderKind


class OpenMeteoForecastProvider:
    provider_id = "open_meteo"
    provider_kind = ProviderKind.PRIMARY

    def fetch(self, request: ForecastRequest) -> ProviderForecast:
        raise ExternalApiUnavailableError(
            f"{self.provider_id} adapter is not implemented yet for {request.city_key}"
        )
