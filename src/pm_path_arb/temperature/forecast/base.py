from __future__ import annotations

from datetime import date
from typing import Protocol

from pydantic import Field

from pm_path_arb.temperature.models.common import ResolutionSource, TemperatureBaseModel
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ProviderKind


class ForecastRequest(TemperatureBaseModel):
    city_key: str
    display_name: str
    timezone: str
    target_date: date
    latitude: float | None = None
    longitude: float | None = None
    resolution_source: ResolutionSource | None = None
    contract_alignment_mode: str = "city_coordinates_fallback"
    alignment_metadata: dict[str, object] = Field(default_factory=dict)
    metadata: dict[str, object] = Field(default_factory=dict)


class TemperatureForecastProvider(Protocol):
    provider_id: str
    provider_kind: ProviderKind

    def fetch(self, request: ForecastRequest) -> ProviderForecast:
        ...
