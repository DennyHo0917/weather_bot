from __future__ import annotations

from datetime import datetime

from pydantic import Field

from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.types import TemperatureRunState, TemperatureRuntimeMode


class TemperatureRun(TemperatureBaseModel):
    run_id: str
    mode: TemperatureRuntimeMode
    status: TemperatureRunState = TemperatureRunState.BOOTSTRAPPING
    active_city_keys: list[str] = Field(default_factory=list)
    started_at: datetime
    updated_at: datetime

