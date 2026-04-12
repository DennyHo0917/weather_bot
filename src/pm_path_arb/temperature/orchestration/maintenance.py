from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.temperature.config import TemperatureExecutionConfig
from pm_path_arb.temperature.execution import PaperExecutionLedger, TemperatureExecutionPlanner
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent, build_tradable_bucket_map
from pm_path_arb.temperature.models.pricing import BucketFairValue, PricingExplanation
from pm_path_arb.temperature.types import ExecutionIntentAction

_BUY_NO_EXIT_PRICE = Decimal("0.99")
_BUY_NO_NEXT_DAY_BAND_ENTRY_REASON = "buy_no_next_day_band_entry"


class TemperatureMaintenanceCycleResult(TemperatureBaseModel):
    execution_intents: list[ExecutionIntent] = Field(default_factory=list)
    supplemental_fair_values: list[BucketFairValue] = Field(default_factory=list)


def _synthetic_buy_no_entry_fair_value(
    *,
    token_id: str,
    current_ask: Decimal,
    tick_size: Decimal,
    execution: TemperatureExecutionConfig,
) -> BucketFairValue:
    target_exit = max(
        Decimal("0"),
        _BUY_NO_EXIT_PRICE - (Decimal(execution.exit_buffer_ticks) * tick_size),
    )
    return BucketFairValue(
        pricing_id=f"synthetic-entry:{token_id}",
        token_id=token_id,
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=current_ask,
        exit_price_target=target_exit,
        ev_net_entry=max(Decimal("0"), _BUY_NO_EXIT_PRICE - current_ask),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            formula_version="buy_no_order_maintenance_v1",
            entry_price_assumption=current_ask,
            exit_price_assumption=_BUY_NO_EXIT_PRICE,
        ),
    )


def _synthetic_buy_no_exit_fair_value(
    *,
    token_id: str,
    current_ask: Decimal,
    tick_size: Decimal,
    execution: TemperatureExecutionConfig,
) -> BucketFairValue:
    target_exit = max(
        Decimal("0"),
        _BUY_NO_EXIT_PRICE - (Decimal(execution.exit_buffer_ticks) * tick_size),
    )
    return BucketFairValue(
        pricing_id=f"synthetic-exit:{token_id}",
        token_id=token_id,
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=current_ask,
        exit_price_target=target_exit,
        ev_net_entry=Decimal("0"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            formula_version="buy_no_position_maintenance_v1",
            entry_price_assumption=current_ask,
            exit_price_assumption=_BUY_NO_EXIT_PRICE,
        ),
    )


class TemperatureInventoryMaintenanceService:
    def __init__(self, *, execution_planner: TemperatureExecutionPlanner | None = None) -> None:
        self._execution_planner = execution_planner or TemperatureExecutionPlanner()

    def review_event(
        self,
        *,
        event: TemperatureMarketEvent,
        fair_values: list[BucketFairValue],
        ledger: PaperExecutionLedger,
        execution: TemperatureExecutionConfig,
        now: datetime,
        configured_order_shares: Decimal | None = None,
        remaining_t1_cycles: int | None = None,
        cancel_stale_next_day_buy_no_orders: bool = False,
    ) -> TemperatureMaintenanceCycleResult:
        fair_values_by_token = {fair_value.token_id: fair_value for fair_value in fair_values}
        buckets_by_token = build_tradable_bucket_map(event.buckets)
        no_token_ids = {
            bucket.no_token_id
            for bucket in event.buckets
            if bucket.no_token_id is not None
        }
        event_token_ids = set(buckets_by_token)

        open_orders = [
            order
            for order in ledger.open_orders.values()
            if order.token_id in event_token_ids
        ]
        positions_by_token = {
            token_id: position
            for token_id, position in ledger.positions.items()
            if token_id in event_token_ids
        }

        intents: list[ExecutionIntent] = []
        supplemental_fair_values: dict[str, BucketFairValue] = {}
        open_exit_tokens: set[str] = set()
        open_entry_tokens: set[str] = set()

        for order in sorted(open_orders, key=lambda item: (item.token_id, item.order_id)):
            fair_value = fair_values_by_token.get(order.token_id)
            bucket = buckets_by_token.get(order.token_id)
            is_next_day_buy_no_entry = (
                order.position_id is None
                and order.rationale == _BUY_NO_NEXT_DAY_BAND_ENTRY_REASON
            )
            if order.position_id is None:
                open_entry_tokens.add(order.token_id)
            if (
                cancel_stale_next_day_buy_no_orders
                and is_next_day_buy_no_entry
                and fair_value is None
            ):
                intents.append(
                    ExecutionIntent(
                        intent_id=f"{order.order_id}:cancel",
                        action=ExecutionIntentAction.CANCEL,
                        token_id=order.token_id,
                        order_id=order.order_id,
                        candidate_id=order.candidate_id,
                        position_id=order.position_id,
                        reason="forecast_anchor_shifted",
                        created_at=now,
                    )
                )
                continue
            if (
                fair_value is None
                and bucket is not None
                and is_next_day_buy_no_entry
                and bucket.best_ask is not None
            ):
                fair_value = _synthetic_buy_no_entry_fair_value(
                    token_id=order.token_id,
                    current_ask=bucket.best_ask,
                    tick_size=bucket.tick_size,
                    execution=execution,
                )
                supplemental_fair_values[order.token_id] = fair_value
            if (
                fair_value is None
                and bucket is not None
                and order.position_id is not None
                and order.token_id in no_token_ids
                and bucket.best_ask is not None
            ):
                fair_value = _synthetic_buy_no_exit_fair_value(
                    token_id=order.token_id,
                    current_ask=bucket.best_ask,
                    tick_size=bucket.tick_size,
                    execution=execution,
                )
                supplemental_fair_values[order.token_id] = fair_value
            if fair_value is None or bucket is None:
                continue
            if order.position_id is not None:
                open_exit_tokens.add(order.token_id)
                position = positions_by_token.get(order.token_id)
                if position is None:
                    intents.append(
                        ExecutionIntent(
                            intent_id=f"{order.order_id}:cancel",
                            action=ExecutionIntentAction.CANCEL,
                            token_id=order.token_id,
                            order_id=order.order_id,
                            position_id=order.position_id,
                            reason="missing_position",
                            created_at=now,
                        )
                    )
                    continue
                intents.append(
                    self._execution_planner.review_resting_exit(
                        position=position,
                        order=order,
                        bucket=bucket,
                        fair_value=fair_value,
                        execution=execution,
                        now=now,
                        configured_order_shares=configured_order_shares,
                    )
                )
                continue

            intents.append(
                self._execution_planner.review_resting_entry(
                    order=order,
                    bucket=bucket,
                    fair_value=fair_value,
                    execution=execution,
                    now=now,
                    remaining_t1_cycles=remaining_t1_cycles,
                )
            )

        for token_id, position in sorted(positions_by_token.items(), key=lambda item: item[0]):
            if token_id in open_exit_tokens or token_id in open_entry_tokens:
                continue
            fair_value = fair_values_by_token.get(token_id)
            bucket = buckets_by_token.get(token_id)
            if (
                fair_value is None
                and bucket is not None
                and token_id in no_token_ids
                and bucket.best_ask is not None
            ):
                fair_value = _synthetic_buy_no_exit_fair_value(
                    token_id=token_id,
                    current_ask=bucket.best_ask,
                    tick_size=bucket.tick_size,
                    execution=execution,
                )
                supplemental_fair_values[token_id] = fair_value
            if fair_value is None or bucket is None:
                continue
            intents.append(
                self._execution_planner.build_exit_intent(
                    position=position,
                    bucket=bucket,
                    fair_value=fair_value,
                    execution=execution,
                    now=now,
                    has_pending_exit_order=False,
                    configured_order_shares=configured_order_shares,
                )
            )

        return TemperatureMaintenanceCycleResult(
            execution_intents=intents,
            supplemental_fair_values=list(supplemental_fair_values.values()),
        )
