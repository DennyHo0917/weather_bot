from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.temperature.config import TemperatureExecutionConfig
from pm_path_arb.temperature.execution import PaperExecutionLedger, TemperatureExecutionPlanner
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent, build_tradable_bucket_map
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.types import ExecutionIntentAction


class TemperatureMaintenanceCycleResult(TemperatureBaseModel):
    execution_intents: list[ExecutionIntent] = Field(default_factory=list)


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
        open_exit_tokens: set[str] = set()

        for order in sorted(open_orders, key=lambda item: (item.token_id, item.order_id)):
            fair_value = fair_values_by_token.get(order.token_id)
            bucket = buckets_by_token.get(order.token_id)
            if fair_value is None or bucket is None:
                if (
                    cancel_stale_next_day_buy_no_orders
                    and order.position_id is None
                    and order.rationale == "buy_no_next_day_band_entry"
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
            if token_id in open_exit_tokens:
                continue
            fair_value = fair_values_by_token.get(token_id)
            bucket = buckets_by_token.get(token_id)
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

        return TemperatureMaintenanceCycleResult(execution_intents=intents)
