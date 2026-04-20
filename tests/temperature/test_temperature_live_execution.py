from datetime import UTC, datetime
from decimal import Decimal

from py_clob_client.exceptions import PolyApiException

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.execution import (
    PaperExecutionLedger,
    TemperatureLiveExecutionExecutor,
)
from pm_path_arb.temperature.models import ExecutionIntent, PositionThesis, TemperatureBucketMarket, TemperatureOrder
from pm_path_arb.temperature.models.pricing import BucketFairValue, PricingExplanation
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    PositionState,
    TemperatureBucketShape,
    TemperatureOrderState,
)


class _FakeTradingClient:
    def __init__(self) -> None:
        self.created_orders = []
        self.canceled_orders = []
        self.fail_submit = None
        self.fail_cancel = None

    def create_and_submit_order(self, order_args, *, options=None, order_type="GTC"):
        if self.fail_submit is not None:
            raise self.fail_submit
        self.created_orders.append((order_args, options, order_type))
        return {"orderID": f"exchange-{len(self.created_orders)}"}

    def cancel_order(self, order_id: str):
        if self.fail_cancel is not None:
            raise self.fail_cancel
        self.canceled_orders.append(order_id)
        return {"canceled": order_id}


class _FakePublicClient:
    def get_fee_rate(self, token_id: str):
        assert token_id == "yes-token-1"
        return {"fee_rate_bps": "7"}


def _bucket() -> TemperatureBucketMarket:
    return TemperatureBucketMarket(
        bucket_market_id="bucket-1",
        token_id="yes-token-1",
        condition_id="condition-1",
        raw_label="21C",
        bucket_label="21C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("21"),
        upper_bound_c=Decimal("21"),
        best_bid=Decimal("0.20"),
        best_ask=Decimal("0.24"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
        active=True,
    )


def _fair_value() -> BucketFairValue:
    return BucketFairValue(
        pricing_id="pricing-1",
        token_id="yes-token-1",
        bucket_probability=Decimal("0.32"),
        fair_value=Decimal("0.32"),
        entry_price_target=Decimal("0.23"),
        exit_price_target=Decimal("0.35"),
        ev_net_entry=Decimal("0.05"),
        ev_net_exit=Decimal("0.02"),
        explanation=PricingExplanation(
            provider_ids=["open_meteo", "noaa_gfs", "icon"],
            fee_cost=Decimal("0.00"),
            fill_penalty=Decimal("0.01"),
            stale_penalty=Decimal("0.00"),
        ),
    )


def _intent(action: ExecutionIntentAction, *, order_id=None, position_id=None, side=Side.BUY) -> ExecutionIntent:
    return ExecutionIntent(
        intent_id=f"intent-{action.value}",
        action=action,
        token_id="yes-token-1",
        side=side,
        candidate_id="candidate-1" if action in {ExecutionIntentAction.CREATE, ExecutionIntentAction.REPLACE} else None,
        position_id=position_id,
        order_id=order_id,
        price=Decimal("0.23") if side is Side.BUY else Decimal("0.35"),
        size=Decimal("5"),
        reason="test",
        created_at=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )


def test_temperature_live_execution_executor_submits_create_order() -> None:
    trading = _FakeTradingClient()
    executor = TemperatureLiveExecutionExecutor(
        trading_client=trading,
        public_client=_FakePublicClient(),
    )

    result = executor.execute_batch(
        intents=[_intent(ExecutionIntentAction.CREATE)],
        buckets_by_token={"yes-token-1": _bucket()},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.order_id == "exchange-1"
    assert result.intent_results[0].order.status is TemperatureOrderState.RESTING
    assert result.ledger.open_orders["exchange-1"].pricing_id == "pricing-1"
    assert trading.created_orders[0][0]["fee_rate_bps"] == 7


def test_temperature_live_execution_executor_cancel_removes_order_and_reopens_exit_position() -> None:
    trading = _FakeTradingClient()
    executor = TemperatureLiveExecutionExecutor(trading_client=trading)
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    ledger = PaperExecutionLedger(
        open_orders={
            "exchange-1": TemperatureOrder(
                order_id="exchange-1",
                token_id="yes-token-1",
                side=Side.SELL,
                status=TemperatureOrderState.RESTING,
                position_id="pos-1",
                price=Decimal("0.35"),
                original_size=Decimal("5"),
                open_size=Decimal("5"),
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "yes-token-1": PositionThesis(
                position_id="pos-1",
                token_id="yes-token-1",
                status=PositionState.REDUCING,
                entry_fair_value=Decimal("0.20"),
                latest_fair_value=Decimal("0.30"),
                entry_distribution_id="dist-0",
                latest_distribution_id="dist-1",
                entry_price=Decimal("0.20"),
                current_price=Decimal("0.35"),
                open_size=Decimal("5"),
                created_at=now,
                updated_at=now,
            )
        },
    )

    result = executor.execute_batch(
        intents=[_intent(ExecutionIntentAction.CANCEL, order_id="exchange-1", position_id="pos-1", side=Side.SELL)],
        buckets_by_token={"yes-token-1": _bucket()},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=now,
        ledger=ledger,
    )

    assert "exchange-1" not in result.ledger.open_orders
    assert result.ledger.positions["yes-token-1"].status is PositionState.OPEN
    assert trading.canceled_orders == ["exchange-1"]


def test_temperature_live_execution_executor_replace_buy_cancels_without_immediate_resubmit() -> None:
    trading = _FakeTradingClient()
    executor = TemperatureLiveExecutionExecutor(trading_client=trading)
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    ledger = PaperExecutionLedger(
        open_orders={
            "existing-1": TemperatureOrder(
                order_id="existing-1",
                token_id="yes-token-1",
                side=Side.BUY,
                status=TemperatureOrderState.RESTING,
                candidate_id="candidate-1",
                price=Decimal("0.22"),
                original_size=Decimal("5"),
                open_size=Decimal("5"),
                repricing_count=1,
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = executor.execute_batch(
        intents=[_intent(ExecutionIntentAction.REPLACE, order_id="existing-1")],
        buckets_by_token={"yes-token-1": _bucket()},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=now,
        ledger=ledger,
    )

    assert "existing-1" not in result.ledger.open_orders
    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.order_id == "existing-1"
    assert result.intent_results[0].order.status is TemperatureOrderState.CANCELED
    assert result.intent_results[0].order.repricing_count == 1
    assert trading.created_orders == []
    assert trading.canceled_orders == ["existing-1"]


def test_temperature_live_execution_executor_marks_ambiguous_submission_for_reconcile() -> None:
    trading = _FakeTradingClient()
    trading.fail_submit = PolyApiException(error_msg={"error": "nonce too low"})
    executor = TemperatureLiveExecutionExecutor(trading_client=trading)

    result = executor.execute_batch(
        intents=[_intent(ExecutionIntentAction.CREATE)],
        buckets_by_token={"yes-token-1": _bucket()},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.ERROR_PENDING_RECONCILE
    assert (
        result.intent_results[0].order_transitions[-1].transitions[0].reason
        == "PolyApiException[status_code=None, error_message={'error': 'nonce too low'}]"
    )
