from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.common.types import RedemptionTaskStatus, SettlementActionType
from pm_path_arb.domain.entities.settlement import RedemptionTask, SettlementReport
from pm_path_arb.state_machines.temperature_sm import PositionStateMachine, ResolutionStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.types import PositionState, ResolutionState

_REDEEM_IN_FLIGHT_STATUSES = {
    RedemptionTaskStatus.SUBMITTED,
    RedemptionTaskStatus.CONFIRMED,
    RedemptionTaskStatus.RETRYABLE,
}


class TemperatureSettlementFeedbackResult(TemperatureBaseModel):
    ledger: PaperExecutionLedger
    updated_position_ids: list[str] = Field(default_factory=list)
    resolution_transitions: list[StateTransitionRecord] = Field(default_factory=list)
    position_transitions: list[StateTransitionRecord] = Field(default_factory=list)


class TemperatureSettlementFeedbackService:
    def __init__(self) -> None:
        self._position_sm = PositionStateMachine()
        self._resolution_sm = ResolutionStateMachine()

    def apply(
        self,
        *,
        ledger: PaperExecutionLedger,
        settlement: SettlementReport,
        now: datetime,
    ) -> TemperatureSettlementFeedbackResult:
        working = ledger.model_copy(deep=True)
        updated_position_ids: list[str] = []
        resolution_transitions: list[StateTransitionRecord] = []
        position_transitions: list[StateTransitionRecord] = []

        for task in settlement.tasks:
            if task.action_type is not SettlementActionType.REDEEM:
                continue
            token_id = task.asset
            if not token_id:
                continue
            position = working.positions.get(token_id)
            if position is None:
                continue
            updated, resolution_records, position_records = self._apply_redeem_task(
                position=position,
                task=task,
                now=now,
            )
            if updated != position:
                working.positions[token_id] = updated
                updated_position_ids.append(updated.position_id)
            resolution_transitions.extend(resolution_records)
            position_transitions.extend(position_records)

        return TemperatureSettlementFeedbackResult(
            ledger=working,
            updated_position_ids=sorted(set(updated_position_ids)),
            resolution_transitions=resolution_transitions,
            position_transitions=position_transitions,
        )

    def _apply_redeem_task(
        self,
        *,
        position: PositionThesis,
        task: RedemptionTask,
        now: datetime,
    ) -> tuple[PositionThesis, list[StateTransitionRecord], list[StateTransitionRecord]]:
        working = position.model_copy(deep=True)
        resolution_transitions: list[StateTransitionRecord] = []
        position_transitions: list[StateTransitionRecord] = []

        if task.status in _REDEEM_IN_FLIGHT_STATUSES:
            working, resolution_records = self._mark_redeem_pending(
                position=working,
                now=now,
            )
            return working, resolution_records, position_transitions

        if task.status is not RedemptionTaskStatus.SUCCEEDED:
            return working, resolution_transitions, position_transitions

        working, resolution_records = self._mark_redeemed(
            position=working,
            now=now,
        )
        resolution_transitions.extend(resolution_records)

        if working.status is PositionState.OPENING:
            working, record = self._position_sm.transition(
                working,
                PositionState.OPEN,
                "settlement_opening_completed",
                reason="settlement completed while position was still marked opening",
            )
            working = working.model_copy(update={"updated_at": now})
            position_transitions.append(record)
        elif working.status is PositionState.ORPHANED_NEEDS_RECONCILE:
            working, record = self._position_sm.transition(
                working,
                PositionState.OPEN,
                "settlement_reconciliation_restored",
                reason="settlement completed and position can be finalized",
            )
            working = working.model_copy(update={"updated_at": now})
            position_transitions.append(record)

        if working.status is PositionState.OPEN:
            working, record = self._position_sm.transition(
                working,
                PositionState.SETTLED,
                "redeem_succeeded",
                reason="settlement watcher confirmed redeem success",
            )
            working = working.model_copy(update={"updated_at": now, "open_size": Decimal("0")})
            position_transitions.append(record)

        return working, resolution_transitions, position_transitions

    def _mark_redeem_pending(
        self,
        *,
        position: PositionThesis,
        now: datetime,
    ) -> tuple[PositionThesis, list[StateTransitionRecord]]:
        working = position
        transitions: list[StateTransitionRecord] = []

        if working.resolution_state is ResolutionState.AWAITING_OFFICIAL_RESULT:
            working, record = self._resolution_sm.transition(
                working,
                ResolutionState.RESOLVED_YES,
                "settlement_redeemable_observed",
                reason="live portfolio reported redeemable winning position",
            )
            working = working.model_copy(update={"updated_at": now})
            transitions.append(record)

        if working.resolution_state is ResolutionState.RESOLVED_YES:
            working, record = self._resolution_sm.transition(
                working,
                ResolutionState.REDEEM_PENDING,
                "redeem_submitted",
                reason="redeem task is in flight",
            )
            working = working.model_copy(update={"updated_at": now})
            transitions.append(record)

        return working, transitions

    def _mark_redeemed(
        self,
        *,
        position: PositionThesis,
        now: datetime,
    ) -> tuple[PositionThesis, list[StateTransitionRecord]]:
        working, transitions = self._mark_redeem_pending(position=position, now=now)
        if working.resolution_state is ResolutionState.REDEEM_PENDING:
            working, record = self._resolution_sm.transition(
                working,
                ResolutionState.REDEEMED,
                "redeem_succeeded",
                reason="settlement watcher confirmed redeem success",
            )
            working = working.model_copy(update={"updated_at": now})
            transitions.append(record)
        return working, transitions
