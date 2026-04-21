from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum

from pydantic import Field

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.execution.lifecycle import (
    FillLifecycleUpdate,
    OrderLifecycleUpdate,
    TemperatureOrderLifecycleService,
    TemperaturePositionLifecycleService,
    _effective_order_source,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.types import ExecutionIntentAction, PositionState


class PaperFillModel(str, Enum):
    NO_FILL = "no_fill"
    TOP_OF_BOOK = "top_of_book"


class PaperExecutionLedger(TemperatureBaseModel):
    open_orders: dict[str, TemperatureOrder] = Field(default_factory=dict)
    positions: dict[str, PositionThesis] = Field(default_factory=dict)


class PaperExecutionIntentResult(TemperatureBaseModel):
    intent: ExecutionIntent
    order: TemperatureOrder | None = None
    position: PositionThesis | None = None
    order_transitions: list[OrderLifecycleUpdate] = Field(default_factory=list)
    fill_update: FillLifecycleUpdate | None = None
    filled: bool = False


class PaperExecutionBatchResult(TemperatureBaseModel):
    ledger: PaperExecutionLedger
    intent_results: list[PaperExecutionIntentResult] = Field(default_factory=list)


class TemperaturePaperExecutionSimulator:
    def __init__(
        self,
        *,
        fill_model: PaperFillModel = PaperFillModel.TOP_OF_BOOK,
        order_lifecycle: TemperatureOrderLifecycleService | None = None,
        position_lifecycle: TemperaturePositionLifecycleService | None = None,
    ) -> None:
        self._fill_model = fill_model
        self._order_lifecycle = order_lifecycle or TemperatureOrderLifecycleService()
        self._position_lifecycle = position_lifecycle or TemperaturePositionLifecycleService()

    def simulate(
        self,
        *,
        intents: list[ExecutionIntent],
        buckets_by_token: dict[str, TemperatureBucketMarket],
        fair_values_by_token: dict[str, BucketFairValue],
        distribution_id: str,
        now: datetime,
        ledger: PaperExecutionLedger | None = None,
        journal_store: FileExecutionJournalStore | None = None,
    ) -> PaperExecutionBatchResult:
        return self.execute_batch(
            intents=intents,
            buckets_by_token=buckets_by_token,
            fair_values_by_token=fair_values_by_token,
            distribution_id=distribution_id,
            now=now,
            ledger=ledger,
            journal_store=journal_store,
        )

    def execute_batch(
        self,
        *,
        intents: list[ExecutionIntent],
        buckets_by_token: dict[str, TemperatureBucketMarket],
        fair_values_by_token: dict[str, BucketFairValue],
        distribution_id: str,
        now: datetime,
        ledger: PaperExecutionLedger | None = None,
        journal_store: FileExecutionJournalStore | None = None,
    ) -> PaperExecutionBatchResult:
        working = ledger.model_copy(deep=True) if ledger is not None else PaperExecutionLedger()
        results: list[PaperExecutionIntentResult] = []

        for intent in intents:
            result = self._simulate_one(
                intent=intent,
                buckets_by_token=buckets_by_token,
                fair_values_by_token=fair_values_by_token,
                distribution_id=distribution_id,
                now=now,
                ledger=working,
                journal_store=journal_store,
            )
            results.append(result)

        return PaperExecutionBatchResult(ledger=working, intent_results=results)

    def _simulate_one(
        self,
        *,
        intent: ExecutionIntent,
        buckets_by_token: dict[str, TemperatureBucketMarket],
        fair_values_by_token: dict[str, BucketFairValue],
        distribution_id: str,
        now: datetime,
        ledger: PaperExecutionLedger,
        journal_store: FileExecutionJournalStore | None,
    ) -> PaperExecutionIntentResult:
        if intent.action is ExecutionIntentAction.HOLD:
            return PaperExecutionIntentResult(intent=intent)

        if intent.action is ExecutionIntentAction.CANCEL:
            existing = ledger.open_orders.pop(intent.order_id or "", None)
            if existing is None:
                return PaperExecutionIntentResult(intent=intent)
            cancel_pending = self._order_lifecycle.request_cancel(existing, reason=intent.reason)
            canceled = self._order_lifecycle.confirm_canceled(cancel_pending.order, reason=intent.reason)
            self._append_order_updates(journal_store, [cancel_pending, canceled], now)
            position = None
            if existing.position_id is not None:
                current_position = ledger.positions.get(existing.token_id)
                if (
                    current_position is not None
                    and current_position.position_id == existing.position_id
                    and current_position.status is PositionState.REDUCING
                ):
                    reopened = self._position_lifecycle.cancel_exit(position=current_position, now=now)
                    ledger.positions[existing.token_id] = reopened.position
                    position = reopened.position
            return PaperExecutionIntentResult(
                intent=intent,
                order=canceled.order,
                position=position,
                order_transitions=[cancel_pending, canceled],
            )

        existing = None
        if intent.action is ExecutionIntentAction.REPLACE and intent.order_id:
            existing = ledger.open_orders.pop(intent.order_id, None)
            if existing is not None:
                cancel_pending = self._order_lifecycle.request_cancel(existing, reason="paper_replace")
                canceled = self._order_lifecycle.confirm_canceled(cancel_pending.order, reason="paper_replace")
                self._append_order_updates(journal_store, [cancel_pending, canceled], now)

        order_updates: list[OrderLifecycleUpdate] = []
        planned = self._order_lifecycle.create_order_from_intent(
            intent=intent,
            pricing_id=fair_values_by_token[intent.token_id].pricing_id if intent.token_id in fair_values_by_token else None,
            now=now,
        )
        if existing is not None:
            planned = OrderLifecycleUpdate(
                order=planned.order.model_copy(
                    update={
                        "repricing_count": existing.repricing_count + 1,
                        "entry_source": existing.entry_source or planned.order.entry_source,
                    }
                ),
                transitions=planned.transitions,
            )
        submitting = self._order_lifecycle.begin_submission(planned.order)
        resting = self._order_lifecycle.acknowledge_resting(submitting.order, reason="paper_accept")
        order_updates.extend([planned, submitting, resting])
        self._append_order_updates(journal_store, [submitting, resting], now)

        order = resting.order
        bucket = buckets_by_token[order.token_id]
        fair_value = fair_values_by_token[order.token_id]
        if not self._should_fill(order=order, bucket=bucket):
            position = None
            if intent.action is ExecutionIntentAction.EXIT:
                existing_position = ledger.positions.get(intent.token_id)
                if existing_position is None:
                    raise ValueError(f"missing position for exit intent {intent.position_id}")
                if existing_position.status is PositionState.OPEN:
                    live_update = self._position_lifecycle.mark_exit_live(position=existing_position)
                    ledger.positions[intent.token_id] = live_update.position
                    position = live_update.position
                else:
                    position = existing_position
            ledger.open_orders[order.order_id] = order
            return PaperExecutionIntentResult(
                intent=intent,
                order=order,
                position=position,
                order_transitions=order_updates,
            )

        filled_update = self._order_lifecycle.apply_fill(order=order, fill_size=order.open_size, filled_at=now)
        order_updates.append(filled_update)
        self._append_order_updates(journal_store, [filled_update], now)

        position_update = self._apply_position_fill(
            intent=intent,
            order=filled_update.order,
            fair_value=fair_value,
            distribution_id=distribution_id,
            now=now,
            ledger=ledger,
        )
        if journal_store is not None:
            journal_store.append_fill_event(
                fill_id=f"fill:{filled_update.order.order_id}:{now.isoformat()}",
                order=filled_update.order,
                position=position_update.position,
                fill_role="entry" if intent.action is ExecutionIntentAction.CREATE else "exit",
                fill_price=filled_update.order.price,
                fill_size=filled_update.order.original_size,
                recorded_at=now,
            )

        return PaperExecutionIntentResult(
            intent=intent,
            order=filled_update.order,
            position=position_update.position,
            order_transitions=order_updates,
            fill_update=position_update,
            filled=True,
        )

    def _apply_position_fill(
        self,
        *,
        intent: ExecutionIntent,
        order: TemperatureOrder,
        fair_value: BucketFairValue,
        distribution_id: str,
        now: datetime,
        ledger: PaperExecutionLedger,
    ) -> FillLifecycleUpdate:
        if intent.action is ExecutionIntentAction.EXIT:
            existing = ledger.positions.get(intent.token_id)
            if existing is None:
                raise ValueError(f"missing position for exit intent {intent.position_id}")
            update = self._position_lifecycle.record_exit_fill(
                position=existing,
                fill_size=order.original_size,
                fill_price=order.price,
                fair_value=fair_value,
                distribution_id=distribution_id,
                now=now,
                source=_effective_order_source(order),
            )
            if update.position.open_size > 0:
                ledger.positions[intent.token_id] = update.position
            else:
                ledger.positions.pop(intent.token_id, None)
            return update

        existing = ledger.positions.get(intent.token_id)
        update = self._position_lifecycle.record_entry_fill(
            order=order,
            fill_size=order.original_size,
            fill_price=order.price,
            fair_value=fair_value,
            distribution_id=distribution_id,
            now=now,
            position=existing,
        )
        ledger.positions[intent.token_id] = update.position
        return update

    def _should_fill(self, *, order: TemperatureOrder, bucket: TemperatureBucketMarket) -> bool:
        if self._fill_model is PaperFillModel.NO_FILL:
            return False
        if order.side is Side.BUY:
            return bucket.best_ask is not None and order.price >= bucket.best_ask
        return bucket.best_bid is not None and order.price <= bucket.best_bid

    @staticmethod
    def _append_order_updates(
        journal_store: FileExecutionJournalStore | None,
        updates: list[OrderLifecycleUpdate],
        recorded_at: datetime,
    ) -> None:
        if journal_store is None:
            return
        for update in updates:
            if update.transitions:
                for transition in update.transitions:
                    journal_store.append_order_transition(
                        order=update.order,
                        transition=transition,
                        recorded_at=recorded_at,
                    )
