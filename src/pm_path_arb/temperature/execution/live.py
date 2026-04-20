from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import logging
import time
from typing import Any

import httpx

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.types import Side
from pm_path_arb.temperature.execution.lifecycle import (
    FillLifecycleUpdate,
    OrderLifecycleUpdate,
    TemperatureOrderLifecycleService,
    TemperaturePositionLifecycleService,
)
from pm_path_arb.temperature.execution.simulator import (
    PaperExecutionBatchResult,
    PaperExecutionIntentResult,
    PaperExecutionLedger,
)
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.types import ExecutionIntentAction, PositionState, TemperatureOrderState


_MAX_SUBMISSION_FAILURE_REASON_CHARS = 400


def _extract_order_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in ("orderID", "id"):
        value = payload.get(key)
        if value in (None, ""):
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _parse_fee_rate_bps(payload: Any) -> int:
    if not isinstance(payload, dict):
        return 0
    value = payload.get("fee_rate_bps")
    if value in (None, ""):
        return 0
    return int(Decimal(str(value)))


def _truncate_submission_failure_reason(text: str) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= _MAX_SUBMISSION_FAILURE_REASON_CHARS:
        return normalized
    return normalized[: _MAX_SUBMISSION_FAILURE_REASON_CHARS - 1] + "..."


def _submission_failure_reason(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
        try:
            response_text = exc.response.text.strip()
        except Exception:
            response_text = ""
        if response_text:
            return _truncate_submission_failure_reason(f"http_{status_code}: {response_text}")
        return f"http_{status_code}"
    details = str(exc).strip()
    exc_name = type(exc).__name__
    if not details:
        return exc_name
    if details == exc_name or details.startswith(f"{exc_name}[") or details.startswith(f"{exc_name}:"):
        return _truncate_submission_failure_reason(details)
    return _truncate_submission_failure_reason(f"{exc_name}: {details}")


def _submission_tick_size_option(*, price: Decimal, tick_size: Decimal) -> dict[str, str] | None:
    if tick_size <= 0:
        return None
    ticks = price / tick_size
    if ticks != ticks.to_integral_value():
        return None
    return {"tick_size": str(tick_size)}


def _format_ms_stats(samples: list[float]) -> str:
    if not samples:
        return "n=0"
    sorted_samples = sorted(samples)
    sample_count = len(sorted_samples)
    p50 = sorted_samples[(sample_count - 1) // 2]
    p90 = sorted_samples[min(sample_count - 1, int((sample_count - 1) * 0.9))]
    return f"n={sample_count} p50={p50:.1f} p90={p90:.1f} max={sorted_samples[-1]:.1f}"


def _enum_value(value: Any) -> str:
    raw_value = getattr(value, "value", value)
    return str(raw_value)


class TemperatureLiveExecutionExecutor:
    def __init__(
        self,
        *,
        trading_client,
        public_client=None,
        order_lifecycle: TemperatureOrderLifecycleService | None = None,
        position_lifecycle: TemperaturePositionLifecycleService | None = None,
        order_type: str = "GTC",
        logger: logging.Logger | None = None,
    ) -> None:
        self._trading_client = trading_client
        self._public_client = public_client
        self._order_lifecycle = order_lifecycle or TemperatureOrderLifecycleService()
        self._position_lifecycle = position_lifecycle or TemperaturePositionLifecycleService()
        self._order_type = order_type
        self._logger = logger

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
        del distribution_id
        batch_started = time.perf_counter()
        working = ledger.model_copy(deep=True) if ledger is not None else PaperExecutionLedger()
        results: list[PaperExecutionIntentResult] = []
        intent_elapsed_ms_samples: list[float] = []

        for intent in intents:
            intent_started = time.perf_counter()
            intent_result = self._execute_one(
                intent=intent,
                buckets_by_token=buckets_by_token,
                fair_values_by_token=fair_values_by_token,
                now=now,
                ledger=working,
                journal_store=journal_store,
            )
            intent_elapsed_ms = (time.perf_counter() - intent_started) * 1000.0
            intent_elapsed_ms_samples.append(intent_elapsed_ms)
            results.append(intent_result)
            if self._logger is not None:
                order_status = (
                    None
                    if intent_result.order is None
                    else _enum_value(intent_result.order.status)
                )
                self._logger.info(
                    "execution 埋点：intent token=%s action=%s reason=%s elapsed_ms=%.1f status=%s",
                    intent.token_id,
                    _enum_value(intent.action),
                    intent.reason,
                    intent_elapsed_ms,
                    order_status or "none",
                )

        if self._logger is not None:
            self._logger.info(
                "execution 埋点：batch intents=%s elapsed_ms=%.1f intent_ms[%s]",
                len(intents),
                (time.perf_counter() - batch_started) * 1000.0,
                _format_ms_stats(intent_elapsed_ms_samples),
            )

        return PaperExecutionBatchResult(ledger=working, intent_results=results)

    def _execute_one(
        self,
        *,
        intent: ExecutionIntent,
        buckets_by_token: dict[str, TemperatureBucketMarket],
        fair_values_by_token: dict[str, BucketFairValue],
        now: datetime,
        ledger: PaperExecutionLedger,
        journal_store: FileExecutionJournalStore | None,
    ) -> PaperExecutionIntentResult:
        if intent.action is ExecutionIntentAction.HOLD:
            return PaperExecutionIntentResult(intent=intent)

        if intent.action is ExecutionIntentAction.CANCEL:
            return self._cancel_existing_order(
                intent=intent,
                ledger=ledger,
                now=now,
                journal_store=journal_store,
                reopen_exit_position=True,
            )

        if intent.action is ExecutionIntentAction.REPLACE:
            existing = ledger.open_orders.get(intent.order_id or "")
            if existing is None:
                return PaperExecutionIntentResult(intent=intent)
            cancel_result = self._cancel_existing_order(
                intent=intent,
                ledger=ledger,
                now=now,
                journal_store=journal_store,
                reopen_exit_position=False,
            )
            # For BUY reprices in live mode, do not immediately submit a replacement in the
            # same tick. Waiting for the next cycle gives reconciliation a chance to absorb
            # late fills from the canceled order and avoids accidental double exposure.
            if existing.side is Side.BUY:
                return cancel_result
            if (
                cancel_result.order is None
                or cancel_result.order.status is not TemperatureOrderState.CANCELED
            ):
                return cancel_result
            return self._submit_order_from_intent(
                intent=intent,
                bucket=buckets_by_token[intent.token_id],
                fair_value=fair_values_by_token[intent.token_id],
                now=now,
                ledger=ledger,
                journal_store=journal_store,
                previous_order=existing,
            )

        return self._submit_order_from_intent(
            intent=intent,
            bucket=buckets_by_token[intent.token_id],
            fair_value=fair_values_by_token[intent.token_id],
            now=now,
            ledger=ledger,
            journal_store=journal_store,
            previous_order=None,
        )

    def _cancel_existing_order(
        self,
        *,
        intent: ExecutionIntent,
        ledger: PaperExecutionLedger,
        now: datetime,
        journal_store: FileExecutionJournalStore | None,
        reopen_exit_position: bool,
    ) -> PaperExecutionIntentResult:
        existing = ledger.open_orders.get(intent.order_id or "")
        if existing is None:
            return PaperExecutionIntentResult(intent=intent)

        cancel_pending = self._order_lifecycle.request_cancel(existing, reason=intent.reason)
        ledger.open_orders[existing.order_id] = cancel_pending.order
        self._append_order_updates(journal_store, [cancel_pending], now)
        try:
            self._trading_client.cancel_order(existing.order_id)
        except Exception:
            return PaperExecutionIntentResult(
                intent=intent,
                order=cancel_pending.order,
                order_transitions=[cancel_pending],
            )

        canceled = self._order_lifecycle.confirm_canceled(cancel_pending.order, reason=intent.reason)
        ledger.open_orders.pop(existing.order_id, None)
        self._append_order_updates(journal_store, [canceled], now)

        position = None
        if reopen_exit_position and existing.position_id is not None:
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

    def _submit_order_from_intent(
        self,
        *,
        intent: ExecutionIntent,
        bucket: TemperatureBucketMarket,
        fair_value: BucketFairValue,
        now: datetime,
        ledger: PaperExecutionLedger,
        journal_store: FileExecutionJournalStore | None,
        previous_order: TemperatureOrder | None,
    ) -> PaperExecutionIntentResult:
        planned = self._order_lifecycle.create_order_from_intent(
            intent=intent,
            pricing_id=fair_value.pricing_id,
            now=now,
        )
        if previous_order is not None:
            planned = OrderLifecycleUpdate(
                order=planned.order.model_copy(
                    update={
                        "repricing_count": previous_order.repricing_count + 1,
                        "entry_source": previous_order.entry_source or planned.order.entry_source,
                    }
                ),
                transitions=planned.transitions,
            )
        submitting = self._order_lifecycle.begin_submission(planned.order)
        self._append_order_updates(journal_store, [submitting], now)
        submission_options = _submission_tick_size_option(
            price=submitting.order.price,
            tick_size=bucket.tick_size,
        )
        fee_rate_started = time.perf_counter()
        fee_rate_bps = self._resolve_fee_rate_bps(intent.token_id)
        fee_rate_elapsed_ms = (time.perf_counter() - fee_rate_started) * 1000.0

        submission_started = time.perf_counter()
        try:
            payload = self._trading_client.create_and_submit_order(
                {
                    "token_id": intent.token_id,
                    "price": str(submitting.order.price),
                    "size": str(submitting.order.original_size),
                    "side": self._resolve_side(submitting.order.side),
                    "fee_rate_bps": fee_rate_bps,
                },
                options=submission_options,
                order_type=self._order_type,
            )
            submission_elapsed_ms = (time.perf_counter() - submission_started) * 1000.0
            external_order_id = _extract_order_id(payload)
            if external_order_id is None:
                raise RuntimeError("missing order id in trading response")
        except Exception as exc:
            submission_elapsed_ms = (time.perf_counter() - submission_started) * 1000.0
            failure = self._classify_submission_failure(submitting.order, exc)
            if failure.order.status is TemperatureOrderState.ERROR_PENDING_RECONCILE:
                ledger.open_orders[failure.order.order_id] = failure.order
            self._append_order_updates(journal_store, [failure], now)
            if self._logger is not None:
                self._logger.info(
                    "execution 埋点：submit token=%s action=%s fee_bps=%s fee_ms=%.1f "
                    "submit_ms=%.1f status=%s error=%s",
                    intent.token_id,
                    _enum_value(intent.action),
                    fee_rate_bps,
                    fee_rate_elapsed_ms,
                    submission_elapsed_ms,
                    _enum_value(failure.order.status),
                    _submission_failure_reason(exc),
                )
            return PaperExecutionIntentResult(
                intent=intent,
                order=failure.order,
                order_transitions=[submitting, failure],
            )

        acknowledged = self._order_lifecycle.acknowledge_resting(
            submitting.order.model_copy(update={"order_id": external_order_id}),
            reason="live_accept",
        )
        ledger.open_orders[acknowledged.order.order_id] = acknowledged.order
        self._append_order_updates(journal_store, [acknowledged], now)

        position = None
        if intent.action is ExecutionIntentAction.EXIT:
            position = self._mark_exit_live(intent=intent, ledger=ledger)

        if self._logger is not None:
            self._logger.info(
                "execution 埋点：submit token=%s action=%s fee_bps=%s fee_ms=%.1f "
                "submit_ms=%.1f status=%s external_order_id=%s",
                intent.token_id,
                _enum_value(intent.action),
                fee_rate_bps,
                fee_rate_elapsed_ms,
                submission_elapsed_ms,
                _enum_value(acknowledged.order.status),
                external_order_id,
            )

        return PaperExecutionIntentResult(
            intent=intent,
            order=acknowledged.order,
            position=position,
            order_transitions=[submitting, acknowledged],
        )

    def _resolve_fee_rate_bps(self, token_id: str) -> int:
        if self._public_client is None:
            return 0
        try:
            return _parse_fee_rate_bps(self._public_client.get_fee_rate(token_id))
        except Exception:
            return 0

    def _classify_submission_failure(
        self,
        order: TemperatureOrder,
        exc: Exception,
    ) -> OrderLifecycleUpdate:
        reason = _submission_failure_reason(exc)
        if isinstance(exc, (ConfigurationError, ValueError)):
            return self._order_lifecycle.reject_submission(order, reason=reason)
        if isinstance(exc, httpx.HTTPStatusError):
            status_code = exc.response.status_code
            if 400 <= status_code < 500 and status_code != 429:
                return self._order_lifecycle.reject_submission(
                    order,
                    reason=reason,
                )
        return self._order_lifecycle.mark_submission_ambiguous(
            order,
            reason=reason,
        )

    def _mark_exit_live(
        self,
        *,
        intent: ExecutionIntent,
        ledger: PaperExecutionLedger,
    ) -> PositionThesis:
        existing_position = ledger.positions.get(intent.token_id)
        if existing_position is None:
            raise ValueError(f"missing position for exit intent {intent.position_id}")
        if existing_position.status is PositionState.OPEN:
            live_update = self._position_lifecycle.mark_exit_live(position=existing_position)
            ledger.positions[intent.token_id] = live_update.position
            return live_update.position
        return existing_position

    @staticmethod
    def _resolve_side(side: Side) -> str:
        return "BUY" if side is Side.BUY else "SELL"

    @staticmethod
    def _append_order_updates(
        journal_store: FileExecutionJournalStore | None,
        updates: list[OrderLifecycleUpdate],
        recorded_at: datetime,
    ) -> None:
        if journal_store is None:
            return
        for update in updates:
            for transition in update.transitions:
                journal_store.append_order_transition(
                    order=update.order,
                    transition=transition,
                    recorded_at=recorded_at,
                )
