from __future__ import annotations

import httpx

from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.forecast.normalization import build_disabled_provider_forecast
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ProviderKind


class WindyReferenceProvider:
    provider_id = "windy"
    provider_kind = ProviderKind.REFERENCE_SURFACE

    def __init__(self, *, http_client: httpx.Client | None = None) -> None:
        del http_client

    def fetch(self, request: ForecastRequest) -> ProviderForecast:
        coordinates = ""
        if request.latitude is not None and request.longitude is not None:
            coordinates = f"?{request.latitude},{request.longitude},8"
        return build_disabled_provider_forecast(
            provider_id=self.provider_id,
            provider_kind=self.provider_kind,
            provider_name="Windy",
            request=request,
            reason="reference_surface_only",
            contract_alignment_mode="reference_surface_only",
            metadata={
                "reference_url": f"https://www.windy.com/{coordinates}".rstrip("/"),
                "city_query": request.display_name,
            },
        )
