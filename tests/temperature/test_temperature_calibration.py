from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.temperature.config import TemperatureForecastConfig
from pm_path_arb.temperature.forecast import (
    CalibrationTableDocument,
    JsonTemperatureCalibrator,
    TemperatureEnsembleService,
    build_temperature_calibrator,
)
from pm_path_arb.temperature.forecast.calibration import CalibrationEntry
from pm_path_arb.temperature.models import ProviderForecast
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderKind, ProviderStatus


def _provider_forecast(high_c: str = "19.0") -> ProviderForecast:
    now = datetime.now(UTC)
    return ProviderForecast(
        provider_forecast_id="open_meteo:london:2026-04-01",
        provider_id="open_meteo",
        provider_kind=ProviderKind.PRIMARY,
        provider_name="Open-Meteo",
        status=ProviderStatus.SUCCESS,
        lifecycle_state=ForecastLifecycleState.NORMALIZED,
        provider_timestamp=now,
        fetched_at=now,
        high_c=Decimal(high_c),
    )


def test_json_temperature_calibrator_loads_city_month_entry(tmp_path) -> None:
    table_path = tmp_path / "calibration.json"
    table_path.write_text(
        """{
          "schema_version": "phase_1",
          "entries": [
            {"city_key": "london", "month": 4, "bias_c": "1.25", "sigma_multiplier": "1.10"}
          ]
        }""",
        encoding="utf-8",
    )

    calibrator = JsonTemperatureCalibrator.from_path(table_path)
    adjustment = calibrator.adjustment_for(city_key="london", target_date=date(2026, 4, 1))

    assert adjustment.bias_c == Decimal("1.25")
    assert adjustment.sigma_multiplier == Decimal("1.10")


def test_build_temperature_calibrator_falls_back_to_null_when_no_path() -> None:
    calibrator = build_temperature_calibrator(None)

    adjustment = calibrator.adjustment_for(city_key="london", target_date=date(2026, 4, 1))

    assert adjustment.bias_c == Decimal("0.0")
    assert adjustment.sigma_multiplier == Decimal("1.0")


def test_temperature_ensemble_service_applies_calibration_bias() -> None:
    calibrator = JsonTemperatureCalibrator(
        document=CalibrationTableDocument(
            entries=[
                CalibrationEntry(
                    city_key="london",
                    month=4,
                    bias_c=Decimal("1.0"),
                    sigma_multiplier=Decimal("1.25"),
                )
            ]
        )
    )

    result = TemperatureEnsembleService(calibrator=calibrator).build(
        city_key="london",
        target_date=date(2026, 4, 1),
        providers=[_provider_forecast()],
        config=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        built_at=datetime.now(UTC),
    )

    assert len(result.weighted_primary_providers) == 1
    weighted = result.weighted_primary_providers[0]
    assert weighted.mu_c == Decimal("18.0")
    assert weighted.sigma_c == Decimal("2.000")


def test_json_temperature_calibrator_rejects_invalid_payload(tmp_path) -> None:
    table_path = tmp_path / "invalid.json"
    table_path.write_text("{\"entries\": [{\"city_key\": \"london\", \"month\": 13}]}", encoding="utf-8")

    with pytest.raises(ConfigurationError):
        JsonTemperatureCalibrator.from_path(table_path)
