from datetime import UTC, datetime

from pm_path_arb.temperature.orchestration import TemperatureLiveRuntime
from pm_path_arb.temperature.types import TemperatureRuntimeMode


def test_temperature_live_runtime_starts_in_live_mode() -> None:
    runtime = TemperatureLiveRuntime()

    run, _ = runtime.start(
        active_city_keys=["london"],
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
        run_id="live-1",
    )

    assert run.mode is TemperatureRuntimeMode.LIVE
