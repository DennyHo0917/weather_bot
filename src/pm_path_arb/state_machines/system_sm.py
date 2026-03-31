from __future__ import annotations

from pm_path_arb.common.types import SystemRunState
from pm_path_arb.state_machines._base import BaseStateMachine


class SystemStateMachine(BaseStateMachine):
    entity_type = "system_run"
    id_field = "run_id"
    allowed_transitions = {
        SystemRunState.STARTING.value: {
            SystemRunState.WARMING_UP.value,
        },
        SystemRunState.WARMING_UP.value: {
            SystemRunState.READY.value,
        },
        SystemRunState.READY.value: {
            SystemRunState.DEGRADED.value,
            SystemRunState.PAUSED.value,
            SystemRunState.STOPPING.value,
            SystemRunState.EMERGENCY_STOP.value,
        },
        SystemRunState.DEGRADED.value: {
            SystemRunState.READY.value,
            SystemRunState.PAUSED.value,
            SystemRunState.EMERGENCY_STOP.value,
        },
        SystemRunState.PAUSED.value: {
            SystemRunState.READY.value,
            SystemRunState.STOPPING.value,
        },
        SystemRunState.EMERGENCY_STOP.value: {
            SystemRunState.STOPPING.value,
        },
        SystemRunState.STOPPING.value: {
            SystemRunState.STOPPED.value,
        },
    }
    terminal_state_values = BaseStateMachine._terminal(
        {
            SystemRunState.STOPPED.value,
        }
    )
