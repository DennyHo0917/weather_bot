from __future__ import annotations

from typing import Any
from uuid import uuid4

from pm_path_arb.common.errors import IllegalStateTransitionError
from pm_path_arb.common.time import utc_now
from pm_path_arb.common.types import SystemRunState
from pm_path_arb.domain.entities.system_run import SystemRun
from pm_path_arb.state_machines import SystemStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord


class LiveRuntimeController:
    def __init__(self, machine: SystemStateMachine | None = None) -> None:
        self._machine = machine or SystemStateMachine()

    def start(self, *, run_id: str | None = None) -> tuple[SystemRun, list[StateTransitionRecord]]:
        now = utc_now()
        run = SystemRun(
            run_id=run_id or f"live-{uuid4().hex[:12]}",
            status=SystemRunState.STARTING,
            started_at=now,
            updated_at=now,
        )
        records: list[StateTransitionRecord] = []
        run, record = self._machine.transition(run, SystemRunState.WARMING_UP, trigger="bootstrap")
        records.append(record)
        run, record = self._machine.transition(run, SystemRunState.READY, trigger="warmup_complete")
        records.append(record)
        return run, records

    def transition(
        self,
        run: SystemRun,
        to_state: SystemRunState,
        trigger: str,
        *,
        reason: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> tuple[SystemRun, list[StateTransitionRecord]]:
        try:
            updated, record = self._machine.transition(
                run,
                to_state,
                trigger=trigger,
                reason=reason,
                payload=payload,
            )
            return updated, [record]
        except IllegalStateTransitionError as exc:
            return self.handle_illegal_transition(
                run,
                exc,
                trigger="illegal_transition",
                payload={
                    "requested_state": to_state.value,
                    "original_trigger": trigger,
                },
            )

    def handle_illegal_transition(
        self,
        run: SystemRun,
        error: IllegalStateTransitionError,
        *,
        trigger: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[SystemRun, list[StateTransitionRecord]]:
        if run.status not in {SystemRunState.READY, SystemRunState.DEGRADED}:
            raise error

        emergency_payload = {
            "current_state": run.status.value,
            "error": str(error),
        }
        if payload:
            emergency_payload.update(payload)

        updated, record = self._machine.transition(
            run,
            SystemRunState.EMERGENCY_STOP,
            trigger=trigger,
            reason="illegal_state_transition",
            payload=emergency_payload,
        )
        return updated, [record]

    def graceful_stop(self, run: SystemRun, *, trigger: str = "session_complete") -> tuple[SystemRun, list[StateTransitionRecord]]:
        records: list[StateTransitionRecord] = []
        current = run
        if current.status == SystemRunState.STOPPED:
            return current, records

        if current.status == SystemRunState.EMERGENCY_STOP:
            current, record = self._machine.transition(
                current,
                SystemRunState.STOPPING,
                trigger=trigger,
                reason="emergency_shutdown",
            )
            records.append(record)
        elif current.status in {SystemRunState.READY, SystemRunState.DEGRADED, SystemRunState.PAUSED}:
            current, record = self._machine.transition(
                current,
                SystemRunState.STOPPING,
                trigger=trigger,
            )
            records.append(record)

        if current.status == SystemRunState.STOPPING:
            current, record = self._machine.transition(
                current,
                SystemRunState.STOPPED,
                trigger="shutdown_complete",
            )
            records.append(record)
        return current, records
