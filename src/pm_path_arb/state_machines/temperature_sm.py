from __future__ import annotations

from pm_path_arb.state_machines._base import BaseStateMachine
from pm_path_arb.temperature.types import (
    CandidateState,
    ForecastLifecycleState,
    PositionState,
    ResolutionState,
    TemperatureMarketState,
    TemperatureOrderState,
    TemperatureRunState,
)


class TemperatureRunStateMachine(BaseStateMachine):
    entity_type = "temperature_run"
    id_field = "run_id"
    state_field = "status"
    allowed_transitions = {
        TemperatureRunState.BOOTSTRAPPING.value: {
            TemperatureRunState.READY.value,
            TemperatureRunState.PAUSED.value,
        },
        TemperatureRunState.READY.value: {
            TemperatureRunState.DEGRADED.value,
            TemperatureRunState.PAUSED.value,
            TemperatureRunState.STOPPED.value,
        },
        TemperatureRunState.DEGRADED.value: {
            TemperatureRunState.READY.value,
            TemperatureRunState.PAUSED.value,
            TemperatureRunState.STOPPED.value,
        },
        TemperatureRunState.PAUSED.value: {
            TemperatureRunState.READY.value,
            TemperatureRunState.STOPPED.value,
        },
    }
    terminal_state_values = BaseStateMachine._terminal({TemperatureRunState.STOPPED.value})


class TemperatureMarketStateMachine(BaseStateMachine):
    entity_type = "temperature_market_event"
    id_field = "market_event_id"
    state_field = "state"
    allowed_transitions = {
        TemperatureMarketState.DISCOVERED.value: {
            TemperatureMarketState.NORMALIZED.value,
        },
        TemperatureMarketState.NORMALIZED.value: {
            TemperatureMarketState.ELIGIBLE.value,
            TemperatureMarketState.REJECTED.value,
        },
        TemperatureMarketState.ELIGIBLE.value: {
            TemperatureMarketState.TRADABLE.value,
            TemperatureMarketState.REJECTED.value,
        },
        TemperatureMarketState.TRADABLE.value: {
            TemperatureMarketState.LOCKED.value,
        },
        TemperatureMarketState.LOCKED.value: {
            TemperatureMarketState.RESOLVED.value,
        },
        TemperatureMarketState.RESOLVED.value: {
            TemperatureMarketState.ARCHIVED.value,
        },
    }
    terminal_state_values = BaseStateMachine._terminal(
        {
            TemperatureMarketState.ARCHIVED.value,
            TemperatureMarketState.REJECTED.value,
        }
    )


class ForecastStateMachine(BaseStateMachine):
    entity_type = "forecast_snapshot"
    id_field = "forecast_snapshot_id"
    state_field = "lifecycle_state"
    allowed_transitions = {
        ForecastLifecycleState.MISSING.value: {
            ForecastLifecycleState.FETCHED.value,
        },
        ForecastLifecycleState.FETCHED.value: {
            ForecastLifecycleState.NORMALIZED.value,
            ForecastLifecycleState.INVALID.value,
        },
        ForecastLifecycleState.NORMALIZED.value: {
            ForecastLifecycleState.ENSEMBLED.value,
            ForecastLifecycleState.INVALID.value,
        },
        ForecastLifecycleState.ENSEMBLED.value: {
            ForecastLifecycleState.STALE.value,
            ForecastLifecycleState.ARCHIVED.value,
        },
        ForecastLifecycleState.STALE.value: {
            ForecastLifecycleState.ENSEMBLED.value,
            ForecastLifecycleState.ARCHIVED.value,
        },
    }
    terminal_state_values = BaseStateMachine._terminal(
        {
            ForecastLifecycleState.INVALID.value,
            ForecastLifecycleState.ARCHIVED.value,
        }
    )


class CandidateStateMachine(BaseStateMachine):
    entity_type = "trade_candidate"
    id_field = "candidate_id"
    state_field = "state"
    allowed_transitions = {
        CandidateState.IDENTIFIED.value: {
            CandidateState.PRICED.value,
        },
        CandidateState.PRICED.value: {
            CandidateState.RISK_REJECTED.value,
            CandidateState.RISK_APPROVED.value,
        },
        CandidateState.RISK_APPROVED.value: {
            CandidateState.EXECUTION_PLANNED.value,
            CandidateState.EXPIRED.value,
        },
    }
    terminal_state_values = BaseStateMachine._terminal(
        {
            CandidateState.RISK_REJECTED.value,
            CandidateState.EXECUTION_PLANNED.value,
            CandidateState.EXPIRED.value,
        }
    )


class TemperatureOrderStateMachine(BaseStateMachine):
    entity_type = "temperature_order"
    id_field = "order_id"
    state_field = "status"
    allowed_transitions = {
        TemperatureOrderState.PLANNED.value: {
            TemperatureOrderState.SUBMITTING.value,
        },
        TemperatureOrderState.SUBMITTING.value: {
            TemperatureOrderState.RESTING.value,
            TemperatureOrderState.REJECTED.value,
            TemperatureOrderState.ERROR_PENDING_RECONCILE.value,
        },
        TemperatureOrderState.RESTING.value: {
            TemperatureOrderState.PARTIAL_FILL.value,
            TemperatureOrderState.FILLED.value,
            TemperatureOrderState.CANCEL_PENDING.value,
            TemperatureOrderState.EXPIRED.value,
        },
        TemperatureOrderState.PARTIAL_FILL.value: {
            TemperatureOrderState.FILLED.value,
            TemperatureOrderState.CANCEL_PENDING.value,
        },
        TemperatureOrderState.CANCEL_PENDING.value: {
            TemperatureOrderState.RESTING.value,
            TemperatureOrderState.CANCELED.value,
        },
        TemperatureOrderState.ERROR_PENDING_RECONCILE.value: {
            TemperatureOrderState.RESTING.value,
            TemperatureOrderState.CANCELED.value,
        },
    }
    terminal_state_values = BaseStateMachine._terminal(
        {
            TemperatureOrderState.FILLED.value,
            TemperatureOrderState.CANCELED.value,
            TemperatureOrderState.EXPIRED.value,
            TemperatureOrderState.REJECTED.value,
        }
    )


class PositionStateMachine(BaseStateMachine):
    entity_type = "position_thesis"
    id_field = "position_id"
    state_field = "status"
    allowed_transitions = {
        PositionState.NONE.value: {
            PositionState.OPENING.value,
        },
        PositionState.OPENING.value: {
            PositionState.OPEN.value,
        },
        PositionState.OPEN.value: {
            PositionState.REDUCING.value,
            PositionState.SETTLED.value,
            PositionState.ORPHANED_NEEDS_RECONCILE.value,
        },
        PositionState.REDUCING.value: {
            PositionState.OPEN.value,
            PositionState.CLOSED.value,
            PositionState.ORPHANED_NEEDS_RECONCILE.value,
        },
        PositionState.ORPHANED_NEEDS_RECONCILE.value: {
            PositionState.OPEN.value,
        },
    }
    terminal_state_values = BaseStateMachine._terminal(
        {
            PositionState.CLOSED.value,
            PositionState.SETTLED.value,
        }
    )


class ResolutionStateMachine(BaseStateMachine):
    entity_type = "position_resolution"
    id_field = "position_id"
    state_field = "resolution_state"
    allowed_transitions = {
        ResolutionState.AWAITING_OFFICIAL_RESULT.value: {
            ResolutionState.RESOLVED_YES.value,
            ResolutionState.RESOLVED_NO.value,
        },
        ResolutionState.RESOLVED_YES.value: {
            ResolutionState.REDEEM_PENDING.value,
            ResolutionState.ARCHIVED.value,
        },
        ResolutionState.REDEEM_PENDING.value: {
            ResolutionState.REDEEMED.value,
        },
        ResolutionState.REDEEMED.value: {
            ResolutionState.ARCHIVED.value,
        },
        ResolutionState.RESOLVED_NO.value: {
            ResolutionState.ARCHIVED.value,
        },
    }
    terminal_state_values = BaseStateMachine._terminal({ResolutionState.ARCHIVED.value})
