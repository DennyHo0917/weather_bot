from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Protocol

from pydantic import ConfigDict

from pm_path_arb.temperature.models.common import TemperatureBaseModel


class CalibrationAdjustment(TemperatureBaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    bias_c: Decimal = Decimal("0.0")
    sigma_multiplier: Decimal = Decimal("1.0")


class TemperatureCalibrator(Protocol):
    def adjustment_for(self, *, city_key: str, target_date: date) -> CalibrationAdjustment:
        ...


class NullTemperatureCalibrator:
    def adjustment_for(self, *, city_key: str, target_date: date) -> CalibrationAdjustment:
        del city_key, target_date
        return CalibrationAdjustment()
