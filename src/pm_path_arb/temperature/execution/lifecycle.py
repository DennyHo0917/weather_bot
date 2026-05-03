from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.entry_sources import entry_source_from_intent_reason
from pm_path_arb.common.errors import IllegalStateTransitionError
from pm_path_arb.state_machines.temperature_sm import PositionStateMachine, TemperatureOrderStateMachine
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    PositionState,
    TemperatureEntrySource,
    TemperatureOrderState,
)

_REQUIRED_EXIT_REASON = "required_exit"


def _position_component_field(source: TemperatureEntrySource) -> str:
    if source is TemperatureEntrySource.ORDINARY:
        return "ordinary_open_size"
    if source is TemperatureEntrySource.BREAKOUT:
        return "breakout_open_size"
    if source is TemperatureEntrySource.PULLBACK:
        return "pullback_open_size"
    if source is TemperatureEntrySource.PRE_BREAKOUT:
        return "pre_breakout_open_size"
    raise ValueError(f"unsupported entry source {source}")


def _apply_entry_source_fill(
    position: PositionThesis,
    *,
    order: TemperatureOrder | None = None,
    source: TemperatureEntrySource | None,
    fill_size: Decimal,
) -> dict[str, Decimal]:
    if source is None:
        return {}
    field_name = _position_component_field(source)
    updates = {
        field_name: getattr(position, field_name) + fill_size,
    }
    if source is TemperatureEntrySource.ORDINARY and order is not None:
        threshold = order.original_size if order.original_size > 0 else fill_size
        existing_threshold = position.ordinary_passive_exit_threshold_size
        updates["ordinary_passive_exit_threshold_size"] = (
            threshold
            if existing_threshold is None
            else max(existing_threshold, threshold)
        )
    return updates


def _scale_position_sources(
    position: PositionThesis,
    *,
    new_open_size: Decimal,
) -> dict[str, Decimal]:
    if position.open_size <= 0 or new_open_size <= 0:
        return {
            "ordinary_open_size": Decimal("0"),
            "breakout_open_size": Decimal("0"),
            "pullback_open_size": Decimal("0"),
            "pre_breakout_open_size": Decimal("0"),
        }
    ratio = new_open_size / position.open_size
    return {
        "ordinary_open_size": position.ordinary_open_size * ratio,
        "breakout_open_size": position.breakout_open_size * ratio,
        "pullback_open_size": position.pullback_open_size * ratio,
        "pre_breakout_open_size": position.pre_breakout_open_size * ratio,
    }


def _reduce_position_sources(
    position: PositionThesis,
    *,
    fill_size: Decimal,
    source: TemperatureEntrySource | None,
) -> dict[str, Decimal]:
    new_open_size = position.open_size - fill_size
    if new_open_size <= 0:
        return {
            "ordinary_open_size": Decimal("0"),
            "breakout_open_size": Decimal("0"),
            "pullback_open_size": Decimal("0"),
            "pre_breakout_open_size": Decimal("0"),
        }
    if source is None:
        return _scale_position_sources(position, new_open_size=new_open_size)

    if source is TemperatureEntrySource.ORDINARY:
        available = position.source_open_size(
            TemperatureEntrySource.ORDINARY,
            include_unclassified_in_ordinary=True,
        )
        if available < fill_size:
            return _scale_position_sources(position, new_open_size=new_open_size)
        unclassified = position.unclassified_open_size()
        ordinary_delta = max(fill_size - unclassified, Decimal("0"))
        return {
            "ordinary_open_size": max(position.ordinary_open_size - ordinary_delta, Decimal("0")),
            "breakout_open_size": position.breakout_open_size,
            "pullback_open_size": position.pullback_open_size,
            "pre_breakout_open_size": position.pre_breakout_open_size,
        }

    available = position.source_open_size(source)
    if available < fill_size:
        return _scale_position_sources(position, new_open_size=new_open_size)
    field_name = _position_component_field(source)
    return {
        "ordinary_open_size": position.ordinary_open_size,
        "breakout_open_size": position.breakout_open_size,
        "pullback_open_size": position.pullback_open_size,
        "pre_breakout_open_size": position.pre_breakout_open_size,
        field_name: max(getattr(position, field_name) - fill_size, Decimal("0")),
    }


def _order_source_from_intent(intent: ExecutionIntent) -> TemperatureEntrySource | None:
    if intent.action is ExecutionIntentAction.EXIT and intent.reason != _REQUIRED_EXIT_REASON:
        return TemperatureEntrySource.ORDINARY
    return entry_source_from_intent_reason(intent.reason)


def _effective_order_source(order: TemperatureOrder) -> TemperatureEntrySource | None:
    if order.entry_source is not None:
        return order.entry_source
    if order.position_id is not None and order.side is Side.SELL and order.rationale != _REQUIRED_EXIT_REASON:
        return TemperatureEntrySource.ORDINARY
    return None


class OrderLifecycleUpdate(TemperatureBaseModel):
    order: TemperatureOrder
    transitions: list[StateTransitionRecord] = Field(default_factory=list)


class FillLifecycleUpdate(TemperatureBaseModel):
    order: TemperatureOrder | None = None
    position: PositionThesis
    order_transitions: list[StateTransitionRecord] = Field(default_factory=list)
    position_transitions: list[StateTransitionRecord] = Field(default_factory=list)


class TemperatureOrderLifecycleService:
    def __init__(self) -> None:
        self._order_sm = TemperatureOrderStateMachine()

    def create_order_from_intent(
        self,
        *,
        intent: ExecutionIntent,
        pricing_id: str | None = None,
        now: datetime,
    ) -> OrderLifecycleUpdate:
        if intent.action not in {
            ExecutionIntentAction.CREATE,
            ExecutionIntentAction.REPLACE,
            ExecutionIntentAction.EXIT,
        }:
            raise ValueError(f"cannot create order from intent action {intent.action.value}")
        if intent.side is None or intent.price is None or intent.size <= 0:
            raise ValueError("actionable intent is missing tradable order fields")

        order = TemperatureOrder(
            order_id=intent.order_id or intent.intent_id,
            token_id=intent.token_id,
            side=intent.side,
            status=TemperatureOrderState.PLANNED,
            intent_id=intent.intent_id,
            candidate_id=intent.candidate_id,
            position_id=intent.position_id,
            pricing_id=pricing_id,
            rationale=intent.reason,
            entry_source=_order_source_from_intent(intent),
            price=intent.price,
            original_size=intent.size,
            open_size=intent.size,
            created_at=now,
            updated_at=now,
        )
        return OrderLifecycleUpdate(order=order)

    def begin_submission(self, order: TemperatureOrder) -> OrderLifecycleUpdate:
        transitioned, record = self._order_sm.transition(order, TemperatureOrderState.SUBMITTING, "submit")
        return OrderLifecycleUpdate(order=transitioned, transitions=[record])

    def acknowledge_resting(self, order: TemperatureOrder, *, reason: str = "accepted") -> OrderLifecycleUpdate:
        transitioned, record = self._order_sm.transition(
            order,
            TemperatureOrderState.RESTING,
            "acknowledge_resting",
            reason=reason,
        )
        return OrderLifecycleUpdate(order=transitioned, transitions=[record])

    def reject_submission(self, order: TemperatureOrder, *, reason: str) -> OrderLifecycleUpdate:
        transitioned, record = self._order_sm.transition(
            order,
            TemperatureOrderState.REJECTED,
            "reject_submission",
            reason=reason,
        )
        return OrderLifecycleUpdate(order=transitioned, transitions=[record])

    def mark_submission_ambiguous(self, order: TemperatureOrder, *, reason: str) -> OrderLifecycleUpdate:
        transitioned, record = self._order_sm.transition(
            order,
            TemperatureOrderState.ERROR_PENDING_RECONCILE,
            "submission_ambiguous",
            reason=reason,
        )
        return OrderLifecycleUpdate(order=transitioned, transitions=[record])

    def request_cancel(self, order: TemperatureOrder, *, reason: str) -> OrderLifecycleUpdate:
        transitioned, record = self._order_sm.transition(
            order,
            TemperatureOrderState.CANCEL_PENDING,
            "request_cancel",
            reason=reason,
        )
        return OrderLifecycleUpdate(order=transitioned, transitions=[record])

    def confirm_canceled(self, order: TemperatureOrder, *, reason: str = "cancel_confirmed") -> OrderLifecycleUpdate:
        transitioned, record = self._order_sm.transition(
            order,
            TemperatureOrderState.CANCELED,
            "confirm_canceled",
            reason=reason,
        )
        return OrderLifecycleUpdate(order=transitioned, transitions=[record])

    def mark_expired(self, order: TemperatureOrder, *, reason: str) -> OrderLifecycleUpdate:
        transitioned, record = self._order_sm.transition(
            order,
            TemperatureOrderState.EXPIRED,
            "expire_order",
            reason=reason,
        )
        return OrderLifecycleUpdate(order=transitioned, transitions=[record])

    def apply_fill(
        self,
        *,
        order: TemperatureOrder,
        fill_size: Decimal,
        filled_at: datetime,
    ) -> OrderLifecycleUpdate:
        if fill_size <= 0:
            raise ValueError("fill_size must be positive")
        if fill_size > order.open_size:
            raise ValueError("fill_size cannot exceed open order size")

        remaining_size = order.open_size - fill_size
        transitions: list[StateTransitionRecord] = []

        if remaining_size == 0:
            if order.status is TemperatureOrderState.RESTING:
                order, record = self._order_sm.transition(
                    order,
                    TemperatureOrderState.FILLED,
                    "fill_complete",
                )
                transitions.append(record)
            elif order.status is TemperatureOrderState.PARTIAL_FILL:
                order = order.model_copy(
                    update={
                        "status": TemperatureOrderState.FILLED,
                        "open_size": Decimal("0"),
                        "updated_at": filled_at,
                    }
                )
            else:
                raise IllegalStateTransitionError(
                    f"cannot apply terminal fill while order is {order.status.value}"
                )
            order = order.model_copy(update={"open_size": Decimal("0"), "updated_at": filled_at})
            return OrderLifecycleUpdate(order=order, transitions=transitions)

        if order.status is TemperatureOrderState.RESTING:
            order, record = self._order_sm.transition(
                order,
                TemperatureOrderState.PARTIAL_FILL,
                "partial_fill",
            )
            transitions.append(record)
        elif order.status is not TemperatureOrderState.PARTIAL_FILL:
            raise IllegalStateTransitionError(
                f"cannot apply partial fill while order is {order.status.value}"
            )

        order = order.model_copy(update={"open_size": remaining_size, "updated_at": filled_at})
        return OrderLifecycleUpdate(order=order, transitions=transitions)


class TemperaturePositionLifecycleService:
    def __init__(self) -> None:
        self._position_sm = PositionStateMachine()

    def record_entry_fill(
        self,
        *,
        order: TemperatureOrder,
        fill_size: Decimal,
        fill_price: Decimal,
        fair_value: BucketFairValue,
        distribution_id: str,
        now: datetime,
        position: PositionThesis | None = None,
    ) -> FillLifecycleUpdate:
        if fill_size <= 0:
            raise ValueError("fill_size must be positive")

        if position is None:
            position = PositionThesis(
                position_id=f"pos:{order.token_id}",
                token_id=order.token_id,
                status=PositionState.NONE,
                entry_fair_value=fair_value.fair_value,
                latest_fair_value=fair_value.fair_value,
                entry_distribution_id=distribution_id,
                latest_distribution_id=distribution_id,
                entry_price=fill_price,
                current_price=fill_price,
                open_size=fill_size,
                **_apply_entry_source_fill(
                    PositionThesis(
                        position_id=f"pos:{order.token_id}",
                        token_id=order.token_id,
                        status=PositionState.NONE,
                        entry_fair_value=fair_value.fair_value,
                        latest_fair_value=fair_value.fair_value,
                        entry_distribution_id=distribution_id,
                        latest_distribution_id=distribution_id,
                        entry_price=fill_price,
                        current_price=fill_price,
                        open_size=fill_size,
                        created_at=now,
                        updated_at=now,
                    ),
                    order=order,
                    source=order.entry_source,
                    fill_size=fill_size,
                ),
                created_at=now,
                updated_at=now,
            )
            position, opening_record = self._position_sm.transition(
                position,
                PositionState.OPENING,
                "first_fill_observed",
            )
            position, open_record = self._position_sm.transition(
                position,
                PositionState.OPEN,
                "inventory_recorded",
            )
            return FillLifecycleUpdate(
                order=order,
                position=position,
                position_transitions=[opening_record, open_record],
            )

        new_open_size = position.open_size + fill_size
        weighted_entry_price = (
            (position.entry_price * position.open_size) + (fill_price * fill_size)
        ) / new_open_size
        updated = position.model_copy(
            update={
                "entry_price": weighted_entry_price,
                "latest_fair_value": fair_value.fair_value,
                "latest_distribution_id": distribution_id,
                "current_price": fill_price,
                "open_size": new_open_size,
                **_apply_entry_source_fill(
                    position,
                    order=order,
                    source=order.entry_source,
                    fill_size=fill_size,
                ),
                "updated_at": now,
            }
        )
        if updated.status is PositionState.OPENING:
            updated, record = self._position_sm.transition(updated, PositionState.OPEN, "inventory_recorded")
            return FillLifecycleUpdate(order=order, position=updated, position_transitions=[record])
        return FillLifecycleUpdate(order=order, position=updated)

    def mark_exit_live(self, *, position: PositionThesis) -> FillLifecycleUpdate:
        transitioned, record = self._position_sm.transition(
            position,
            PositionState.REDUCING,
            "exit_order_live",
        )
        return FillLifecycleUpdate(position=transitioned, position_transitions=[record])

    def record_exit_fill(
        self,
        *,
        position: PositionThesis,
        fill_size: Decimal,
        fill_price: Decimal,
        fair_value: BucketFairValue,
        distribution_id: str,
        now: datetime,
        source: TemperatureEntrySource | None = None,
    ) -> FillLifecycleUpdate:
        if fill_size <= 0:
            raise ValueError("fill_size must be positive")
        if fill_size > position.open_size:
            raise ValueError("fill_size cannot exceed open position size")

        transitions: list[StateTransitionRecord] = []
        working = position
        if working.status is PositionState.OPEN:
            working, record = self._position_sm.transition(working, PositionState.REDUCING, "exit_fill_started")
            transitions.append(record)
        elif working.status is not PositionState.REDUCING:
            raise IllegalStateTransitionError(f"cannot record exit fill while position is {working.status.value}")

        remaining_size = working.open_size - fill_size
        updated = working.model_copy(
            update={
                "latest_fair_value": fair_value.fair_value,
                "latest_distribution_id": distribution_id,
                "current_price": fill_price,
                "open_size": remaining_size,
                **_reduce_position_sources(working, fill_size=fill_size, source=source),
                "updated_at": now,
            }
        )
        if remaining_size == 0:
            updated, record = self._position_sm.transition(updated, PositionState.CLOSED, "exit_fill_complete")
            transitions.append(record)
        return FillLifecycleUpdate(position=updated, position_transitions=transitions)

    def cancel_exit(self, *, position: PositionThesis, now: datetime) -> FillLifecycleUpdate:
        updated = position.model_copy(update={"updated_at": now})
        transitioned, record = self._position_sm.transition(updated, PositionState.OPEN, "exit_canceled")
        return FillLifecycleUpdate(position=transitioned, position_transitions=[record])
