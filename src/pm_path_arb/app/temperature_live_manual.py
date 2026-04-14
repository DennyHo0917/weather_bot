from __future__ import annotations

from datetime import datetime
from typing import Any

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.app.temperature_live_stack import TemperatureLiveStack, build_temperature_live_stack
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.risk import TemperatureExposureSnapshot
from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.time import utc_now


def run_env_temperature_live(
    context: BootstrapContext,
    *,
    now: datetime | None = None,
    step_count: int | None = None,
    run_id: str | None = None,
    export_replay_dataset: bool = False,
    limit_per_type: int = 25,
    stack: TemperatureLiveStack | None = None,
    initial_ledger: PaperExecutionLedger | None = None,
    initial_exposure: TemperatureExposureSnapshot | None = None,
) -> dict[str, Any]:
    temperature_stack = stack or build_temperature_live_stack(context)
    effective_step_count = 1 if step_count is None else step_count
    if effective_step_count < 1:
        raise ConfigurationError("temperature live step_count must be >= 1")

    started_at = now or utc_now()
    run_state_store = getattr(temperature_stack, "run_state_store", None)
    initial_next_day_no_anchor_states = (
        {}
        if run_state_store is None
        else run_state_store.load_next_day_no_anchor_states()
    )
    initial_same_day_no_anchor_states = (
        {}
        if run_state_store is None
        else run_state_store.load_same_day_no_anchor_states()
    )
    result = temperature_stack.automation_service.run_once(
        strategy_config=temperature_stack.strategy_config,
        now=started_at,
        step_count=effective_step_count,
        run_id=run_id,
        export_replay_dataset=export_replay_dataset,
        limit_per_type=limit_per_type,
        initial_ledger=initial_ledger,
        initial_exposure=initial_exposure,
        initial_same_day_no_anchor_states=initial_same_day_no_anchor_states,
        initial_next_day_no_anchor_states=initial_next_day_no_anchor_states,
    )
    if run_state_store is not None and result.session_result is not None:
        run_state_store.save_same_day_no_anchor_states(
            result.session_result.same_day_no_anchor_states
        )
        run_state_store.save_next_day_no_anchor_states(
            result.session_result.next_day_no_anchor_states
        )
    payload = result.model_dump(mode="json")
    reconciliation_snapshot = None
    if result.session_result is not None:
        reconciliation = temperature_stack.live_reconciliation_service.reconcile(
            ledger=result.session_result.batch_result.ledger,
            now=started_at,
        )
        reconciliation_snapshot = reconciliation.reconciliation.snapshot.model_dump(mode="json")
    payload.update(
        {
            "started_at": started_at.isoformat(),
            "step_count": effective_step_count,
            "t1_seconds": temperature_stack.strategy_config.execution.t1_seconds,
            "mode": temperature_stack.strategy_config.runtime.mode.value,
            "discovery_mode": "global_scan",
            "configured_city_filter": temperature_stack.strategy_config.universe.target_cities,
            "global_top_k_buckets": temperature_stack.strategy_config.universe.global_top_k_buckets,
            "api_credentials_loaded": temperature_stack.trading_client.load_api_credentials() is not None,
            "portfolio_reconciliation": reconciliation_snapshot,
        }
    )
    return payload
