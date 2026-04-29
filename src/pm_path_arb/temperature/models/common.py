from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pm_path_arb.temperature.types import TemperatureMetric


class TemperatureBaseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResolutionSource(TemperatureBaseModel):
    source_name: str
    timezone: str
    metric: TemperatureMetric = TemperatureMetric.DAILY_HIGH
    station_id: str | None = None
    station_name: str | None = None
    url: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class HourlyTemperaturePoint(TemperatureBaseModel):
    ts_utc: datetime
    temp_c: Decimal
    temp_ref: Decimal | None = None
    reference_unit: str = "C"
    condition: str | None = None
    cloud_cover_text: str | None = None
    cloud_base_ft: int | None = None
    raw_report: str | None = None
    weather_source: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
