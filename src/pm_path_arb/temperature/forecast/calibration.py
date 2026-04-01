from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from pydantic import ConfigDict, Field, model_validator

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.temperature.models.common import TemperatureBaseModel


class CalibrationAdjustment(TemperatureBaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    bias_c: Decimal = Decimal("0.0")
    sigma_multiplier: Decimal = Decimal("1.0")


class CalibrationEntry(TemperatureBaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    city_key: str
    month: int
    bias_c: Decimal = Decimal("0.0")
    sigma_multiplier: Decimal = Decimal("1.0")
    sample_size: int = 0

    @model_validator(mode="after")
    def validate_entry(self) -> "CalibrationEntry":
        if self.month < 1 or self.month > 12:
            raise ValueError("calibration month must be between 1 and 12")
        if self.sigma_multiplier <= 0:
            raise ValueError("sigma_multiplier must be positive")
        return self


class CalibrationTableDocument(TemperatureBaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = "phase_1"
    source: str | None = None
    generated_at: datetime | None = None
    entries: list[CalibrationEntry] = Field(default_factory=list)


class TemperatureCalibrator(Protocol):
    def adjustment_for(self, *, city_key: str, target_date: date) -> CalibrationAdjustment:
        ...


class NullTemperatureCalibrator:
    def adjustment_for(self, *, city_key: str, target_date: date) -> CalibrationAdjustment:
        del city_key, target_date
        return CalibrationAdjustment()


class JsonTemperatureCalibrator:
    def __init__(self, *, document: CalibrationTableDocument) -> None:
        self._document = document
        self._entries: dict[tuple[str, int], CalibrationAdjustment] = {}
        for entry in document.entries:
            self._entries[(entry.city_key.casefold(), entry.month)] = CalibrationAdjustment(
                bias_c=entry.bias_c,
                sigma_multiplier=entry.sigma_multiplier,
            )

    @property
    def document(self) -> CalibrationTableDocument:
        return self._document

    @classmethod
    def from_path(cls, path: str | Path) -> "JsonTemperatureCalibrator":
        document = load_calibration_table(path)
        return cls(document=document)

    def adjustment_for(self, *, city_key: str, target_date: date) -> CalibrationAdjustment:
        month = target_date.month
        exact = self._entries.get((city_key.casefold(), month))
        if exact is not None:
            return exact
        wildcard = self._entries.get(("*", month))
        if wildcard is not None:
            return wildcard
        return CalibrationAdjustment()


def load_calibration_table(path: str | Path) -> CalibrationTableDocument:
    table_path = Path(path)
    if not table_path.exists():
        raise ConfigurationError(f"temperature calibration table does not exist: {table_path}")
    try:
        payload = json.loads(table_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigurationError(
            f"temperature calibration table is not valid JSON: {table_path}"
        ) from exc
    normalized = _normalize_calibration_payload(payload)
    try:
        return CalibrationTableDocument.model_validate(normalized)
    except Exception as exc:
        raise ConfigurationError(
            f"temperature calibration table is invalid: {table_path}"
        ) from exc


def build_temperature_calibrator(path: str | Path | None) -> TemperatureCalibrator:
    if path is None:
        return NullTemperatureCalibrator()
    return JsonTemperatureCalibrator.from_path(path)


def _normalize_calibration_payload(payload: Any) -> dict[str, Any]:
    if isinstance(payload, list):
        return {"entries": payload}
    if isinstance(payload, dict):
        return payload
    raise ConfigurationError("temperature calibration payload must be a JSON object or array")
