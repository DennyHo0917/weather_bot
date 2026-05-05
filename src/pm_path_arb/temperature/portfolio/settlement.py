from __future__ import annotations

from decimal import Decimal
from datetime import datetime
from typing import Any

from pydantic import Field

from pm_path_arb.common.types import RedemptionTaskStatus, SettlementActionType
from pm_path_arb.domain.entities.settlement import RedemptionTask, SettlementReport
from pm_path_arb.state_machines.temperature_sm import PositionStateMachine, ResolutionStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.market_semantics import bucket_contains_observed_high
from pm_path_arb.temperature.models import ResolutionJournalRecord
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.markets import build_tradable_bucket_map
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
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


class TemperatureObservationResolutionResult(TemperatureBaseModel):
    ledger: PaperExecutionLedger
    updated_position_ids: list[str] = Field(default_factory=list)
    resolution_transitions: list[StateTransitionRecord] = Field(default_factory=list)


def _resolution_outcome(resolution_state: ResolutionState) -> str:
    if resolution_state is ResolutionState.RESOLVED_YES:
        return "won"
    if resolution_state is ResolutionState.RESOLVED_NO:
        return "lost"
    if resolution_state is ResolutionState.REDEEM_PENDING:
        return "redeem_pending"
    if resolution_state is ResolutionState.REDEEMED:
        return "redeemed"
    return resolution_state.value


def _payout_per_share_for_state(resolution_state: ResolutionState) -> Decimal | None:
    if resolution_state in {
        ResolutionState.RESOLVED_YES,
        ResolutionState.REDEEM_PENDING,
        ResolutionState.REDEEMED,
    }:
        return Decimal("1")
    if resolution_state is ResolutionState.RESOLVED_NO:
        return Decimal("0")
    return None


class TemperatureSettlementFeedbackService:
    def __init__(
        self,
        *,
        execution_journal_store: FileExecutionJournalStore | None = None,
    ) -> None:
        self._position_sm = PositionStateMachine()
        self._resolution_sm = ResolutionStateMachine()
        self._execution_journal_store = execution_journal_store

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
                self._append_resolution_task_records(
                    task=task,
                    position=updated,
                    transitions=resolution_records,
                    created_at=now,
                )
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
                resolve_awaiting=False,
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
        resolve_awaiting: bool,
    ) -> tuple[PositionThesis, list[StateTransitionRecord]]:
        working = position
        transitions: list[StateTransitionRecord] = []

        if (
            resolve_awaiting
            and working.resolution_state is ResolutionState.AWAITING_OFFICIAL_RESULT
        ):
            working, record = self._resolution_sm.transition(
                working,
                ResolutionState.RESOLVED_YES,
                "settlement_redeem_succeeded",
                reason="settlement watcher confirmed redeem success for awaiting position",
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
        working, transitions = self._mark_redeem_pending(
            position=position,
            now=now,
            resolve_awaiting=True,
        )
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

    def _append_resolution_task_records(
        self,
        *,
        task: RedemptionTask,
        position: PositionThesis,
        transitions: list[StateTransitionRecord],
        created_at: datetime,
    ) -> None:
        if self._execution_journal_store is None:
            return
        for transition in transitions:
            resolution_state = ResolutionState(transition.to_state)
            self._execution_journal_store.append_resolution_record(
                ResolutionJournalRecord(
                    journal_id=f"settlement:{task.task_key}:{transition.to_state}",
                    source="settlement_task",
                    token_id=position.token_id,
                    position_id=position.position_id,
                    event_slug=task.event_slug,
                    outcome=_resolution_outcome(resolution_state),
                    resolution_state=resolution_state,
                    payout_per_share=_payout_per_share_for_state(resolution_state),
                    payload={
                        "task_key": task.task_key,
                        "settlement_status": task.status.value,
                        "condition_id": task.condition_id,
                        "transaction_id": task.last_transaction_id,
                        "transaction_hash": task.last_transaction_hash,
                        "transition_trigger": transition.trigger,
                    },
                    created_at=created_at,
                )
            )


class TemperatureObservationResolutionService:
    def __init__(
        self,
        *,
        execution_journal_store: FileExecutionJournalStore | None = None,
    ) -> None:
        self._resolution_sm = ResolutionStateMachine()
        self._execution_journal_store = execution_journal_store

    def apply(
        self,
        *,
        ledger: PaperExecutionLedger,
        cycle_outputs: list[Any],
        now: datetime,
    ) -> TemperatureObservationResolutionResult:
        working = ledger.model_copy(deep=True)
        updated_position_ids: list[str] = []
        resolution_transitions: list[StateTransitionRecord] = []

        for output in cycle_outputs:
            cycle_input = getattr(output, "cycle_input", None)
            if cycle_input is None:
                continue
            event = cycle_input.event
            observation = cycle_input.forecast_snapshot.official_observation
            if (
                observation is None
                or observation.status != "success"
                or not observation.observation_finalized
            ):
                continue

            tradable_buckets = build_tradable_bucket_map(event.buckets)
            for token_id, position in list(working.positions.items()):
                if position.open_size <= 0 or position.resolution_state is not ResolutionState.AWAITING_OFFICIAL_RESULT:
                    continue
                bucket = tradable_buckets.get(token_id)
                if bucket is None:
                    continue
                resolved_state = self._resolve_state_for_token(
                    token_id=token_id,
                    bucket=bucket,
                    observation=observation,
                )
                updated, transition = self._resolution_sm.transition(
                    position,
                    resolved_state,
                    "official_observation_finalized",
                    reason="official observation finalized outcome for tracked position",
                    payload={
                        "observation_id": observation.observation_id,
                        "observed_high_bucket_c": observation.observed_high_bucket_c,
                    },
                )
                updated = updated.model_copy(update={"updated_at": now})
                working.positions[token_id] = updated
                updated_position_ids.append(updated.position_id)
                resolution_transitions.append(transition)
                self._append_observation_resolution_record(
                    position=updated,
                    event=event,
                    observation=observation,
                    resolution_state=resolved_state,
                    created_at=now,
                )

        return TemperatureObservationResolutionResult(
            ledger=working,
            updated_position_ids=sorted(set(updated_position_ids)),
            resolution_transitions=resolution_transitions,
        )

    @staticmethod
    def _resolve_state_for_token(
        *,
        token_id: str,
        bucket,
        observation,
    ) -> ResolutionState:
        bucket_wins = bucket_contains_observed_high(bucket, observation)
        if token_id == bucket.no_token_id:
            return ResolutionState.RESOLVED_NO if bucket_wins else ResolutionState.RESOLVED_YES
        return ResolutionState.RESOLVED_YES if bucket_wins else ResolutionState.RESOLVED_NO

    def _append_observation_resolution_record(
        self,
        *,
        position: PositionThesis,
        event,
        observation,
        resolution_state: ResolutionState,
        created_at: datetime,
    ) -> None:
        if self._execution_journal_store is None:
            return
        observed_bucket = observation.observed_high_bucket_c
        reference_unit = event.buckets[0].reference_unit if event.buckets else None
        self._execution_journal_store.append_resolution_record(
            ResolutionJournalRecord(
                journal_id=(
                    f"observation:{observation.observation_id}:{event.market_event_id}:"
                    f"{position.token_id}:{resolution_state.value}"
                ),
                source="official_observation",
                token_id=position.token_id,
                position_id=position.position_id,
                market_event_id=event.market_event_id,
                event_id=event.event_id,
                event_slug=event.event_slug,
                city_key=event.city_key,
                target_date=event.target_date,
                outcome=_resolution_outcome(resolution_state),
                resolution_state=resolution_state,
                payout_per_share=_payout_per_share_for_state(resolution_state),
                observation_id=observation.observation_id,
                observed_high_bucket=observed_bucket,
                reference_unit=reference_unit,
                payload={
                    "source_name": observation.source_name,
                    "source_url": observation.source_url,
                    "observation_finalized": observation.observation_finalized,
                },
                created_at=created_at,
            )
        )
