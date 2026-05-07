from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_FLOOR
import logging
import time
from typing import Any

import httpx

from pm_path_arb.common.errors import ConfigurationError
from pm_path_arb.common.types import Side
from pm_path_arb.infra.polymarket.parsing import parse_decimal
from pm_path_arb.temperature.execution.lifecycle import (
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
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    PositionState,
    TemperatureEntrySource,
    TemperatureOrderState,
)


_MAX_SUBMISSION_FAILURE_REASON_CHARS = 400
_MARKETABLE_BUY_MIN_NOTIONAL_USD = Decimal("1")
_MARKETABLE_BUY_MAKER_AMOUNT_QUANT = Decimal("0.01")
_PRE_BREAKOUT_ORDER_METADATA = (
    "0x" + "pm-path-arb:pre-breakout".encode("ascii").hex().ljust(64, "0")
)
_PRE_BREAKOUT_ORDERBOOK_DEPTH_LEVELS = 3
_USDC_SCALE = Decimal("1000000")
_SIZE_QUANT = Decimal("0.000001")
_EXECUTION_BATCH_TELEMETRY_SLOW_MS = 250.0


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


def _should_log_execution_batch(*, intents: list[ExecutionIntent], elapsed_ms: float) -> bool:
    return elapsed_ms >= _EXECUTION_BATCH_TELEMETRY_SLOW_MS or any(
        intent.action is not ExecutionIntentAction.HOLD for intent in intents
    )


def _enum_value(value: Any) -> str:
    raw_value = getattr(value, "value", value)
    return str(raw_value)


def _normalize_collateral_amount(payload: dict[str, Any], value: Any) -> Decimal:
    amount = parse_decimal(value)
    if isinstance(payload.get("allowances"), dict):
        text = str(value).strip()
        if text and text.lstrip("-").isdigit():
            return amount / _USDC_SCALE
    return amount


def _extract_collateral_balance_usd(payload: Any) -> Decimal | None:
    if not isinstance(payload, dict):
        return None
    for key in ("available", "balance", "balance_available", "available_balance"):
        value = payload.get(key)
        if value in (None, ""):
            continue
        return _normalize_collateral_amount(payload, value)
    return None


def _extract_collateral_allowance_usd(payload: Any) -> Decimal | None:
    if not isinstance(payload, dict):
        return None
    # Do not infer monetary allowance from `allowances` mapping values: in live payloads
    # this mapping can be non-monetary flags. Only trust explicit allowance amount fields.
    for key in ("allowance", "allowance_available", "available_allowance"):
        value = payload.get(key)
        if value in (None, ""):
            continue
        return _normalize_collateral_amount(payload, value)
    return None


def _effective_spend_limit_usd(*, balance_usd: Decimal | None, allowance_usd: Decimal | None) -> Decimal | None:
    if balance_usd is None and allowance_usd is None:
        return None
    if balance_usd is None:
        return max(allowance_usd or Decimal("0"), Decimal("0"))
    if allowance_usd is None:
        return max(balance_usd, Decimal("0"))
    return max(min(balance_usd, allowance_usd), Decimal("0"))


def _extract_price_levels(
    levels: Any,
    *,
    is_bid: bool,
    max_levels: int | None = None,
) -> list[tuple[Decimal, Decimal]]:
    if not isinstance(levels, list):
        return []
    quantities_by_price: dict[Decimal, Decimal] = {}
    for level in levels:
        if not isinstance(level, dict):
            continue
        raw_price = level.get("price")
        if raw_price in (None, ""):
            continue
        try:
            price = parse_decimal(raw_price)
            quantity = parse_decimal(level.get("size", level.get("quantity", "0")))
        except Exception:
            continue
        if quantity <= 0:
            continue
        quantities_by_price[price] = quantities_by_price.get(price, Decimal("0")) + quantity
    if not quantities_by_price:
        return []
    sorted_levels = sorted(quantities_by_price.items(), reverse=is_bid)
    if max_levels is not None:
        return sorted_levels[:max_levels]
    return sorted_levels


def _extract_best_price_and_size(levels: Any, *, is_bid: bool) -> tuple[Decimal | None, Decimal | None]:
    sorted_levels = _extract_price_levels(levels, is_bid=is_bid, max_levels=1)
    if not sorted_levels:
        return None, None
    return sorted_levels[0]


def _extract_best_bid_ask(payload: Any) -> tuple[Decimal | None, Decimal | None]:
    best_bid, best_ask, _best_bid_size, _best_ask_size = _extract_best_bid_ask_with_sizes(payload)
    return best_bid, best_ask


def _extract_best_bid_ask_with_sizes(
    payload: Any,
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]:
    if not isinstance(payload, dict):
        return None, None, None, None
    best_bid, best_bid_size = _extract_best_price_and_size(payload.get("bids"), is_bid=True)
    best_ask, best_ask_size = _extract_best_price_and_size(payload.get("asks"), is_bid=False)
    return best_bid, best_ask, best_bid_size, best_ask_size


def _extract_ask_levels(payload: Any, *, max_levels: int | None = None) -> list[tuple[Decimal, Decimal]]:
    if not isinstance(payload, dict):
        return []
    return _extract_price_levels(payload.get("asks"), is_bid=False, max_levels=max_levels)


def _marketable_buy_plan_from_asks(
    ask_levels: list[tuple[Decimal, Decimal]],
    *,
    size: Decimal,
) -> tuple[Decimal | None, Decimal | None]:
    if size <= 0:
        return None, None
    remaining = size
    notional = Decimal("0")
    limit_price: Decimal | None = None
    for price, available_size in ask_levels:
        if remaining <= 0:
            break
        fill_size = min(remaining, available_size)
        if fill_size <= 0:
            continue
        notional += price * fill_size
        remaining -= fill_size
        limit_price = price
    if remaining > 0 or limit_price is None:
        return None, None
    return notional / size, limit_price


def _floor_size(value: Decimal) -> Decimal:
    if value <= 0:
        return Decimal("0")
    return value.quantize(_SIZE_QUANT, rounding=ROUND_FLOOR)


def _marketable_buy_maker_amount_precision_ok(*, price: Decimal, size: Decimal) -> bool:
    notional = price * size
    return notional == notional.quantize(_MARKETABLE_BUY_MAKER_AMOUNT_QUANT)


def _marketable_buy_precision_safe_price(
    *,
    price: Decimal,
    size: Decimal,
    tick_size: Decimal,
    max_price: Decimal,
) -> Decimal | None:
    if _marketable_buy_maker_amount_precision_ok(price=price, size=size):
        return price
    if tick_size <= 0:
        return None

    candidate = price
    while candidate < max_price:
        candidate += tick_size
        if candidate >= Decimal("1") or candidate > max_price:
            return None
        if _marketable_buy_maker_amount_precision_ok(price=candidate, size=size):
            return candidate
    return None


def _is_breakout_buy_entry_order(order: TemperatureOrder) -> bool:
    return (
        order.side is Side.BUY
        and order.position_id is None
        and order.entry_source is TemperatureEntrySource.BREAKOUT
    )


def _is_pre_breakout_buy_entry_order(order: TemperatureOrder) -> bool:
    return (
        order.side is Side.BUY
        and order.position_id is None
        and order.entry_source is TemperatureEntrySource.PRE_BREAKOUT
    )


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

        batch_elapsed_ms = (time.perf_counter() - batch_started) * 1000.0
        if self._logger is not None and _should_log_execution_batch(
            intents=intents,
            elapsed_ms=batch_elapsed_ms,
        ):
            self._logger.info(
                "execution 埋点：batch intents=%s actionable=%s elapsed_ms=%.1f intent_ms[%s]",
                len(intents),
                sum(1 for intent in intents if intent.action is not ExecutionIntentAction.HOLD),
                batch_elapsed_ms,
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
        effective_intent = intent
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
        attempts, preflight_failure_reason = self._build_submission_attempts(
            order=planned.order,
            bucket=bucket,
        )
        submitting_order = planned.order
        if attempts:
            first_attempt = attempts[0]
            effective_intent = intent.model_copy(
                update={
                    "price": first_attempt["price"],
                    "size": first_attempt["size"],
                }
            )
            submitting_order = planned.order.model_copy(
                update={
                    "price": first_attempt["price"],
                    "original_size": first_attempt["size"],
                    "open_size": first_attempt["size"],
                }
            )
        submitting = self._order_lifecycle.begin_submission(submitting_order)
        self._append_order_updates(journal_store, [submitting], now)

        if not attempts:
            failure = self._order_lifecycle.reject_submission(
                submitting.order,
                reason=preflight_failure_reason or "preflight_submission_blocked",
            )
            self._append_order_updates(journal_store, [failure], now)
            return PaperExecutionIntentResult(
                intent=effective_intent,
                order=failure.order,
                order_transitions=[submitting, failure],
            )

        submission_started = time.perf_counter()
        external_order_id: str | None = None
        selected_order_type = str(self._order_type).upper()
        selected_order = submitting.order
        selected_exc: Exception | None = None
        final_failure: OrderLifecycleUpdate | None = None
        for index, attempt in enumerate(attempts):
            attempt_order_type = str(attempt["order_type"]).upper()
            attempt_price = attempt["price"]
            attempt_size = attempt["size"]
            attempt_order = submitting.order.model_copy(
                update={
                    "price": attempt_price,
                    "original_size": attempt_size,
                    "open_size": attempt_size,
                }
            )
            submission_options = _submission_tick_size_option(
                price=attempt_price,
                tick_size=bucket.tick_size,
            )
            try:
                order_args = {
                    "token_id": intent.token_id,
                    "price": str(attempt_order.price),
                    "size": str(attempt_order.original_size),
                    "side": self._resolve_side(attempt_order.side),
                }
                metadata = self._order_metadata(attempt_order)
                if metadata is not None:
                    order_args["metadata"] = metadata
                payload = self._trading_client.create_and_submit_order(
                    order_args,
                    options=submission_options,
                    order_type=attempt_order_type,
                )
                external_order_id = _extract_order_id(payload)
                if external_order_id is None:
                    raise RuntimeError("missing order id in trading response")
                selected_order = attempt_order
                selected_order_type = attempt_order_type
                effective_intent = effective_intent.model_copy(
                    update={
                        "price": attempt_order.price,
                        "size": attempt_order.original_size,
                    }
                )
                break
            except Exception as exc:
                failure = self._classify_submission_failure(attempt_order, exc)
                if (
                    index < len(attempts) - 1
                    and failure.order.status is TemperatureOrderState.REJECTED
                ):
                    continue
                final_failure = failure
                selected_exc = exc
                selected_order = attempt_order
                selected_order_type = attempt_order_type
                break

        submission_elapsed_ms = (time.perf_counter() - submission_started) * 1000.0
        submitting = OrderLifecycleUpdate(order=selected_order, transitions=submitting.transitions)

        if external_order_id is None:
            failure = final_failure or self._order_lifecycle.mark_submission_ambiguous(
                selected_order,
                reason="submission_failed_without_error",
            )
            if failure.order.status is TemperatureOrderState.ERROR_PENDING_RECONCILE:
                ledger.open_orders[failure.order.order_id] = failure.order
            self._append_order_updates(journal_store, [failure], now)
            if self._logger is not None:
                self._logger.info(
                    "execution 埋点：submit token=%s action=%s order_type=%s "
                    "submit_ms=%.1f status=%s error=%s",
                    intent.token_id,
                    _enum_value(intent.action),
                    selected_order_type,
                    submission_elapsed_ms,
                    _enum_value(failure.order.status),
                    "" if selected_exc is None else _submission_failure_reason(selected_exc),
                )
            return PaperExecutionIntentResult(
                intent=effective_intent,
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
                "execution 埋点：submit token=%s action=%s order_type=%s "
                "submit_ms=%.1f status=%s external_order_id=%s",
                intent.token_id,
                _enum_value(intent.action),
                selected_order_type,
                submission_elapsed_ms,
                _enum_value(acknowledged.order.status),
                external_order_id,
            )

        return PaperExecutionIntentResult(
            intent=effective_intent,
            order=acknowledged.order,
            position=position,
            order_transitions=[submitting, acknowledged],
        )

    def _build_submission_attempts(
        self,
        *,
        order: TemperatureOrder,
        bucket: TemperatureBucketMarket,
    ) -> tuple[list[dict[str, Any]], str | None]:
        order_types = self._candidate_order_types(order)
        best_bid: Decimal | None = None
        best_ask: Decimal | None = None
        ask_levels: list[tuple[Decimal, Decimal]] = []
        pre_breakout_limit_price: Decimal | None = None
        book_failure_reason: str | None = None
        orderbook_checked = False

        if order.side is Side.BUY:
            (
                best_bid,
                best_ask,
                _best_bid_size,
                _best_ask_size,
                ask_levels,
                book_failure_reason,
                orderbook_checked,
            ) = self._load_live_top_of_book(order.token_id)
            if book_failure_reason is not None:
                return [], book_failure_reason
            if orderbook_checked and best_ask is None:
                return [], "orderbook_missing_asks"
            if _is_pre_breakout_buy_entry_order(order):
                if best_ask is None:
                    return [], "pre_breakout_no_ask_missing"
                if best_ask > order.price:
                    return [], "pre_breakout_no_ask_above_entry_price"
                pre_breakout_vwap, pre_breakout_limit_price = _marketable_buy_plan_from_asks(
                    ask_levels[:_PRE_BREAKOUT_ORDERBOOK_DEPTH_LEVELS],
                    size=order.original_size,
                )
                if pre_breakout_vwap is None or pre_breakout_limit_price is None:
                    return [], "pre_breakout_no_ask_depth_insufficient"
                if pre_breakout_vwap > order.price:
                    return [], "pre_breakout_no_ask_vwap_above_entry_price"

        spend_limit_usd = self._effective_collateral_spend_limit_usd() if order.side is Side.BUY else None
        attempts: list[dict[str, Any]] = []
        latest_skip_reason: str | None = None

        for order_type in order_types:
            price = order.price
            if _is_breakout_buy_entry_order(order):
                if order_type in {"FAK", "FOK"} and best_ask is not None:
                    price = min(best_ask + bucket.tick_size, Decimal("0.99"))
                elif best_bid is not None and best_bid > 0:
                    price = best_bid
            elif _is_pre_breakout_buy_entry_order(order) and pre_breakout_limit_price is not None:
                price = pre_breakout_limit_price

            if price <= 0 or price >= 1:
                latest_skip_reason = "non_tradable_submission_price"
                continue

            size = order.original_size
            if spend_limit_usd is not None:
                affordable_size = _floor_size(spend_limit_usd / price)
                size = min(size, affordable_size)

            if size < bucket.min_order_size:
                latest_skip_reason = "insufficient_balance_allowance"
                continue

            is_marketable_buy = (
                order.side is Side.BUY
                and best_ask is not None
                and price >= best_ask
            )
            if is_marketable_buy and (price * size) < _MARKETABLE_BUY_MIN_NOTIONAL_USD:
                latest_skip_reason = "marketable_notional_below_minimum"
                continue
            if is_marketable_buy and order_type in {"FAK", "FOK"}:
                max_price = (
                    max(order.price, price)
                    if _is_pre_breakout_buy_entry_order(order)
                    else Decimal("0.99")
                )
                precision_safe_price = _marketable_buy_precision_safe_price(
                    price=price,
                    size=size,
                    tick_size=bucket.tick_size,
                    max_price=max_price,
                )
                if precision_safe_price is None:
                    latest_skip_reason = "marketable_buy_amount_precision_invalid"
                    continue
                price = precision_safe_price

            attempts.append(
                {
                    "order_type": order_type,
                    "price": price,
                    "size": size,
                }
            )

        if attempts:
            return attempts, None
        return [], latest_skip_reason or "preflight_submission_blocked"

    def _candidate_order_types(self, order: TemperatureOrder) -> list[str]:
        default_order_type = str(self._order_type).upper()
        if _is_pre_breakout_buy_entry_order(order):
            return ["FAK"]
        if _is_breakout_buy_entry_order(order):
            if default_order_type == "FAK":
                return ["FAK"]
            return ["FAK", default_order_type]
        return [default_order_type]

    def _load_live_top_of_book(
        self,
        token_id: str,
    ) -> tuple[
        Decimal | None,
        Decimal | None,
        Decimal | None,
        Decimal | None,
        list[tuple[Decimal, Decimal]],
        str | None,
        bool,
    ]:
        if self._public_client is None:
            return None, None, None, None, [], None, False
        get_orderbook = getattr(self._public_client, "get_orderbook", None)
        if not callable(get_orderbook):
            return None, None, None, None, [], None, False
        try:
            payload = get_orderbook(token_id)
        except Exception as exc:
            reason = _submission_failure_reason(exc).lower()
            if "does not exist" in reason:
                return None, None, None, None, [], "orderbook_not_found", False
            return None, None, None, None, [], None, False
        best_bid, best_ask, best_bid_size, best_ask_size = _extract_best_bid_ask_with_sizes(payload)
        ask_levels = _extract_ask_levels(payload, max_levels=_PRE_BREAKOUT_ORDERBOOK_DEPTH_LEVELS)
        return best_bid, best_ask, best_bid_size, best_ask_size, ask_levels, None, True

    def _effective_collateral_spend_limit_usd(self) -> Decimal | None:
        getter = getattr(self._trading_client, "get_balance_allowance", None)
        if not callable(getter):
            return None
        try:
            payload = getter(asset_type="COLLATERAL")
        except Exception:
            return None
        return _effective_spend_limit_usd(
            balance_usd=_extract_collateral_balance_usd(payload),
            allowance_usd=_extract_collateral_allowance_usd(payload),
        )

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
    def _order_metadata(order: TemperatureOrder) -> str | None:
        if order.entry_source is TemperatureEntrySource.PRE_BREAKOUT:
            return _PRE_BREAKOUT_ORDER_METADATA
        return None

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
