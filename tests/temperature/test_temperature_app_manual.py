from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.config.settings import EnvSettings
from pm_path_arb.temperature.config import (
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
    TemperatureRuntimeConfig,
    TemperatureStrategyConfig,
    TemperatureUniverseConfig,
)
from pm_path_arb.temperature.orchestration import TemperaturePaperAutomationResult
from pm_path_arb.temperature.types import TemperatureRuntimeMode
from pm_path_arb.app.temperature_paper_manual import run_env_temperature_paper


class _FakeAutomationService:
    def __init__(self) -> None:
        self.calls = []

    def run_once(self, **kwargs) -> TemperaturePaperAutomationResult:
        self.calls.append(kwargs)
        return TemperaturePaperAutomationResult(eligible_event_count=2)


def _strategy_config() -> TemperatureStrategyConfig:
    return TemperatureStrategyConfig(
        universe=TemperatureUniverseConfig(target_cities=["london"]),
        forecast=TemperatureForecastConfig(providers=["open_meteo"], min_quorum=1),
        pricing=TemperaturePricingConfig(),
        execution=TemperatureExecutionConfig(t1_seconds=180),
        risk=TemperatureRiskConfig(),
        runtime=TemperatureRuntimeConfig(mode=TemperatureRuntimeMode.PAPER),
    )


def test_run_env_temperature_paper_uses_env_step_count_default() -> None:
    automation_service = _FakeAutomationService()
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=automation_service,
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_temperature_session_step_count=4),
    )
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)

    payload = run_env_temperature_paper(
        context,
        now=now,
        export_replay_dataset=False,
        stack=stack,
    )

    assert payload["step_count"] == 4
    assert payload["mode"] == "paper"
    assert payload["t1_seconds"] == 180
    assert payload["discovery_mode"] == "global_scan"
    assert payload["configured_city_filter"] == ["london"]
    assert payload["global_top_k_buckets"] == 10
    assert automation_service.calls[0]["step_count"] == 4
    assert automation_service.calls[0]["export_replay_dataset"] is False


def test_run_env_temperature_paper_rejects_non_positive_step_count() -> None:
    stack = SimpleNamespace(
        strategy_config=_strategy_config(),
        automation_service=_FakeAutomationService(),
    )
    context = SimpleNamespace(
        env_settings=EnvSettings(polymarket_temperature_session_step_count=0),
    )

    with pytest.raises(ConfigurationError, match="STEP_COUNT"):
        run_env_temperature_paper(context, stack=stack)
