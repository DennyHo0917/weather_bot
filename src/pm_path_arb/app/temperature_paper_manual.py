from __future__ import annotations

from datetime import datetime
from typing import Any

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.app.temperature_paper_stack import (
    TemperaturePaperStack,
    build_temperature_paper_stack,
)
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.time import utc_now


def run_env_temperature_paper(
    context: BootstrapContext,
    *,
    now: datetime | None = None,
    step_count: int | None = None,
    run_id: str | None = None,
    export_replay_dataset: bool = True,
    limit_per_type: int = 25,
    stack: TemperaturePaperStack | None = None,
) -> dict[str, Any]:
    temperature_stack = stack or build_temperature_paper_stack(context)
    effective_step_count = (
        context.env_settings.polymarket_temperature_session_step_count
        if step_count is None
        else step_count
    )
    if effective_step_count < 1:
        raise ConfigurationError("POLYMARKET_TEMPERATURE_SESSION_STEP_COUNT must be >= 1")

    started_at = now or utc_now()
    result = temperature_stack.automation_service.run_once(
        strategy_config=temperature_stack.strategy_config,
        now=started_at,
        step_count=effective_step_count,
        run_id=run_id,
        export_replay_dataset=export_replay_dataset,
        limit_per_type=limit_per_type,
    )
    payload = result.model_dump(mode="json")
    payload.update(
        {
            "started_at": started_at.isoformat(),
            "step_count": effective_step_count,
            "t1_seconds": temperature_stack.strategy_config.execution.t1_seconds,
            "mode": temperature_stack.strategy_config.runtime.mode.value,
            "discovery_mode": "global_scan",
            "configured_city_filter": temperature_stack.strategy_config.universe.target_cities,
            "global_top_k_buckets": temperature_stack.strategy_config.universe.global_top_k_buckets,
        }
    )
    return payload
