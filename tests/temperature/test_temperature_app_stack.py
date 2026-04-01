from pathlib import Path

import pytest

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
    TemperatureRuntimeConfig,
    TemperatureStrategyConfig,
    TemperatureUniverseConfig,
)
from pm_path_arb.temperature.types import TemperatureRuntimeMode
from pm_path_arb.app.temperature_paper_stack import (
    build_temperature_forecast_registry,
    resolve_temperature_runtime_root,
)


def _strategy_config(*, decision_log=None, snapshot_dir=None, replay_dir=None) -> TemperatureStrategyConfig:
    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"]),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(
            mode=TemperatureRuntimeMode.PAPER,
            decision_log_jsonl=decision_log,
            snapshot_dir=snapshot_dir,
            replay_dataset_dir=replay_dir,
        ),
    )


def test_build_temperature_forecast_registry_supports_phase_one_providers() -> None:
    registry = build_temperature_forecast_registry(["open_meteo", "noaa_gfs", "icon"])

    assert registry.all_ids() == ["icon", "noaa_gfs", "open_meteo"]


def test_build_temperature_forecast_registry_supports_documented_source_matrix() -> None:
    registry = build_temperature_forecast_registry(
        [
            "open_meteo",
            "noaa_gfs",
            "ecmwf",
            "icon",
            "tomorrow_io",
            "openweather",
            "accuweather",
            "tropical_tidbits",
            "windy",
            "climate_reanalyzer",
            "noaa_cdo",
        ]
    )

    assert registry.all_ids() == [
        "accuweather",
        "climate_reanalyzer",
        "ecmwf",
        "icon",
        "noaa_cdo",
        "noaa_gfs",
        "open_meteo",
        "openweather",
        "tomorrow_io",
        "tropical_tidbits",
        "windy",
    ]


def test_build_temperature_forecast_registry_rejects_unknown_provider() -> None:
    with pytest.raises(ConfigurationError, match="does not yet implement"):
        build_temperature_forecast_registry(["open_meteo", "unknown_provider"])


def test_resolve_temperature_runtime_root_uses_shared_parent() -> None:
    config = _strategy_config(
        decision_log=Path(".runtime/temperature/decision_log.jsonl"),
        snapshot_dir=Path(".runtime/temperature/snapshots"),
        replay_dir=Path(".runtime/temperature/replay"),
    )

    root = resolve_temperature_runtime_root(config)

    assert root is not None
    assert root.name == "temperature"


def test_resolve_temperature_runtime_root_requires_consistent_parent() -> None:
    config = _strategy_config(
        decision_log=Path(".runtime/temperature/decision_log.jsonl"),
        snapshot_dir=Path(".runtime/other/snapshots"),
    )

    with pytest.raises(ConfigurationError, match="same parent root"):
        resolve_temperature_runtime_root(config)
