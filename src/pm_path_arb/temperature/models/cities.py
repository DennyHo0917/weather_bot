from __future__ import annotations

from pydantic import Field

from pm_path_arb.temperature.models.common import TemperatureBaseModel


class TemperatureCityProfile(TemperatureBaseModel):
    city_key: str
    display_name: str
    timezone: str
    latitude: float
    longitude: float
    requested_name: str | None = None
    country_code: str | None = None
    country: str | None = None
    admin1: str | None = None
    market_terms: tuple[str, ...] = Field(default_factory=tuple)
