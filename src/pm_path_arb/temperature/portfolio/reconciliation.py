from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.state_machines.temperature_sm import PositionStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.models.audit import (
    ObservedPortfolioState,
    PortfolioReconciliationSnapshot,
    PositionSizeMismatch,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.types import PositionState, TemperatureOrderState

_STABLE_OPEN_ORDER_STATES = {
    TemperatureOrderState.RESTING,
    TemperatureOrderState.PARTIAL_FILL,
    TemperatureOrderState.CANCEL_PENDING,
    TemperatureOrderState.ERROR_PENDING_RECONCILE,
}
_ACTIVE_POSITION_STATES = {
    PositionState.OPENING,
    PositionState.OPEN,
    PositionState.REDUCING,
    PositionState.ORPHANED_NEEDS_RECONCILE,
}


class PortfolioReconciliationResult(TemperatureBaseModel):
    snapshot: PortfolioReconciliationSnapshot
    positions: list[PositionThesis]
    transitions: list[StateTransitionRecord] = Field(default_factory=list)


class TemperaturePortfolioReconciliationService:
    def __init__(self) -> None:
        self._position_sm = PositionStateMachine()

    def reconcile(
        self,
        *,
        internal_orders: list[TemperatureOrder],
        internal_positions: list[PositionThesis],
        observed: ObservedPortfolioState,
        now: datetime,
        snapshot_id: str | None = None,
    ) -> PortfolioReconciliationResult:
        internal_open_orders = sorted(
            order.order_id for order in internal_orders if order.status in _STABLE_OPEN_ORDER_STATES
        )
        observed_open_orders = sorted(set(observed.open_order_ids))
        missing_order_ids = sorted(set(internal_open_orders) - set(observed_open_orders))
        unexpected_order_ids = sorted(set(observed_open_orders) - set(internal_open_orders))

        internal_sizes = {
            position.token_id: position.open_size
            for position in internal_positions
            if position.status in _ACTIVE_POSITION_STATES and position.open_size > 0
        }
        observed_sizes = {
            token_id: size
            for token_id, size in observed.position_sizes_by_token.items()
            if size > 0
        }
        mismatch_token_ids = sorted(set(internal_sizes) | set(observed_sizes))
        mismatches = [
            PositionSizeMismatch(
                token_id=token_id,
                internal_size=internal_sizes.get(token_id, Decimal("0")),
                observed_size=observed_sizes.get(token_id, Decimal("0")),
            )
            for token_id in mismatch_token_ids
            if internal_sizes.get(token_id, Decimal("0")) != observed_sizes.get(token_id, Decimal("0"))
        ]

        transitions: list[StateTransitionRecord] = []
        orphaned_position_ids: list[str] = []
        reopened_position_ids: list[str] = []
        mismatch_tokens = {item.token_id for item in mismatches}
        updated_positions: list[PositionThesis] = []

        for position in internal_positions:
            if position.token_id in mismatch_tokens and position.status is not PositionState.ORPHANED_NEEDS_RECONCILE:
                transitioned, record = self._position_sm.transition(
                    position,
                    PositionState.ORPHANED_NEEDS_RECONCILE,
                    "reconciliation_mismatch",
                    reason="observed size does not match internal size",
                )
                updated_positions.append(transitioned)
                transitions.append(record)
                orphaned_position_ids.append(position.position_id)
                continue
            if (
                position.status is PositionState.ORPHANED_NEEDS_RECONCILE
                and position.token_id not in mismatch_tokens
            ):
                transitioned, record = self._position_sm.transition(
                    position,
                    PositionState.OPEN,
                    "reconciliation_restored",
                    reason="observed size matches internal size again",
                )
                updated_positions.append(transitioned)
                transitions.append(record)
                reopened_position_ids.append(position.position_id)
                continue
            updated_positions.append(position.model_copy(update={"updated_at": now}))

        actions: list[str] = []
        if missing_order_ids or unexpected_order_ids or mismatches:
            actions.append("pause_trading")
        if mismatches:
            actions.append("reconcile_positions")
        if missing_order_ids or unexpected_order_ids:
            actions.append("reconcile_orders")

        snapshot = PortfolioReconciliationSnapshot(
            snapshot_id=snapshot_id or f"recon:{now.isoformat()}",
            healthy=not actions,
            internal_open_order_ids=internal_open_orders,
            observed_open_order_ids=observed_open_orders,
            missing_order_ids=missing_order_ids,
            unexpected_order_ids=unexpected_order_ids,
            internal_position_sizes_by_token=internal_sizes,
            observed_position_sizes_by_token=observed_sizes,
            position_size_mismatches=mismatches,
            orphaned_position_ids=orphaned_position_ids,
            reopened_position_ids=reopened_position_ids,
            actions=actions,
            created_at=now,
        )
        return PortfolioReconciliationResult(
            snapshot=snapshot,
            positions=updated_positions,
            transitions=transitions,
        )
