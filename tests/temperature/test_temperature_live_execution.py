from datetime import UTC, datetime
from decimal import Decimal

from py_clob_client_v2.exceptions import PolyApiException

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
    TemperatureEntrySource,
    TemperatureOrderState,
)


class _FakeTradingClient:
    def __init__(self) -> None:
        self.created_orders = []
        self.submitted_order_types = []
        self.canceled_orders = []
        self.fail_submit = None
        self.fail_submit_by_order_type = {}
        self.fail_cancel = None
        self.balance_allowance_payload = None

    def create_and_submit_order(self, order_args, *, options=None, order_type="GTC"):
        order_type = str(order_type).upper()
        self.submitted_order_types.append(order_type)
        configured_failure = self.fail_submit_by_order_type.get(order_type)
        if configured_failure is not None:
            raise configured_failure
        if self.fail_submit is not None:
            raise self.fail_submit
        self.created_orders.append((order_args, options, order_type))
        return {"orderID": f"exchange-{len(self.created_orders)}"}

    def cancel_order(self, order_id: str):
        if self.fail_cancel is not None:
            raise self.fail_cancel
        self.canceled_orders.append(order_id)
        return {"canceled": order_id}

    def get_balance_allowance(self, *, asset_type: str):
        assert asset_type == "COLLATERAL"
        if self.balance_allowance_payload is None:
            return {"available": "1000"}
        return self.balance_allowance_payload


class _FakePublicClient:
    def __init__(
        self,
        *,
        ask_price: str = "0.24",
        ask_size: str = "10",
        ask_levels: list[dict[str, str]] | None = None,
    ) -> None:
        self.fail_orderbook = None
        self.ask_price = ask_price
        self.ask_size = ask_size
        self.ask_levels = ask_levels

    def get_orderbook(self, token_id: str):
        assert token_id == "yes-token-1"
        if self.fail_orderbook is not None:
            raise self.fail_orderbook
        return {
            "asset_id": token_id,
            "bids": [{"price": "0.20", "size": "10"}],
            "asks": self.ask_levels or [{"price": self.ask_price, "size": self.ask_size}],
        }


def _bucket(
    *,
    best_bid: str = "0.20",
    best_ask: str = "0.24",
    tick_size: str = "0.01",
    min_order_size: str = "1",
) -> TemperatureBucketMarket:
    return TemperatureBucketMarket(
        bucket_market_id="bucket-1",
        token_id="yes-token-1",
        condition_id="condition-1",
        raw_label="21C",
        bucket_label="21C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("21"),
        upper_bound_c=Decimal("21"),
        best_bid=Decimal(best_bid),
        best_ask=Decimal(best_ask),
        tick_size=Decimal(tick_size),
        min_order_size=Decimal(min_order_size),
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


def _intent(
    action: ExecutionIntentAction,
    *,
    order_id=None,
    position_id=None,
    side=Side.BUY,
    reason: str = "test",
    price: str | None = None,
    size: str = "5",
) -> ExecutionIntent:
    return ExecutionIntent(
        intent_id=f"intent-{action.value}",
        action=action,
        token_id="yes-token-1",
        side=side,
        candidate_id="candidate-1" if action in {ExecutionIntentAction.CREATE, ExecutionIntentAction.REPLACE} else None,
        position_id=position_id,
        order_id=order_id,
        price=(
            Decimal(price)
            if price is not None
            else (Decimal("0.23") if side is Side.BUY else Decimal("0.35"))
        ),
        size=Decimal(size),
        reason=reason,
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
    submitted_order_args = trading.created_orders[0][0]
    assert submitted_order_args == {
        "token_id": "yes-token-1",
        "price": "0.23",
        "size": "5",
        "side": "BUY",
    }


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


def test_temperature_live_execution_executor_replace_buy_resubmits_immediately() -> None:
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
    assert result.intent_results[0].order.order_id == "exchange-1"
    assert result.intent_results[0].order.status is TemperatureOrderState.RESTING
    assert result.intent_results[0].order.repricing_count == 2
    assert len(trading.created_orders) == 1
    assert trading.canceled_orders == ["existing-1"]


def test_temperature_live_execution_executor_replace_breakout_buy_resubmits_immediately() -> None:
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
                entry_source=TemperatureEntrySource.BREAKOUT,
                rationale="buy_no_same_day_new_high_breakout_entry",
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
        intents=[_intent(ExecutionIntentAction.REPLACE, order_id="existing-1", reason="t1_reprice")],
        buckets_by_token={"yes-token-1": _bucket()},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=now,
        ledger=ledger,
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.RESTING
    assert trading.canceled_orders == ["existing-1"]
    assert len(trading.created_orders) == 1
    assert trading.created_orders[0][2] == "FAK"


def test_temperature_live_execution_executor_breakout_uses_fak_then_falls_back_to_gtc() -> None:
    trading = _FakeTradingClient()
    trading.fail_submit_by_order_type["FAK"] = ValueError("fak rejected")
    executor = TemperatureLiveExecutionExecutor(trading_client=trading)

    result = executor.execute_batch(
        intents=[
            _intent(
                ExecutionIntentAction.CREATE,
                reason="buy_no_same_day_new_high_breakout_entry",
            )
        ],
        buckets_by_token={"yes-token-1": _bucket()},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.RESTING
    assert trading.submitted_order_types == ["FAK", "GTC"]
    assert [order_type for _args, _opts, order_type in trading.created_orders] == ["GTC"]


def test_temperature_live_execution_executor_pre_breakout_uses_fak_with_metadata_tag() -> None:
    trading = _FakeTradingClient()
    executor = TemperatureLiveExecutionExecutor(
        trading_client=trading,
        public_client=_FakePublicClient(ask_size="10"),
    )

    result = executor.execute_batch(
        intents=[
            _intent(
                ExecutionIntentAction.CREATE,
                reason="buy_no_same_day_pre_breakout_entry",
                price="0.24",
                size="5",
            )
        ],
        buckets_by_token={"yes-token-1": _bucket(best_ask="0.24")},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.entry_source is TemperatureEntrySource.PRE_BREAKOUT
    assert trading.submitted_order_types == ["FAK"]
    submitted_order_args = trading.created_orders[0][0]
    assert submitted_order_args["metadata"].startswith("0x")
    assert submitted_order_args["metadata"] != "0x" + ("0" * 64)


def test_temperature_live_execution_executor_pre_breakout_lifts_fak_price_for_market_buy_amount_precision() -> None:
    trading = _FakeTradingClient()
    executor = TemperatureLiveExecutionExecutor(
        trading_client=trading,
        public_client=_FakePublicClient(ask_price="0.579", ask_size="10"),
    )

    result = executor.execute_batch(
        intents=[
            _intent(
                ExecutionIntentAction.CREATE,
                reason="buy_no_same_day_pre_breakout_entry",
                price="0.587",
                size="5",
            )
        ],
        buckets_by_token={"yes-token-1": _bucket(best_ask="0.579", tick_size="0.001")},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.RESTING
    assert trading.submitted_order_types == ["FAK"]
    submitted_order_args = trading.created_orders[0][0]
    assert submitted_order_args["price"] == "0.580"
    assert Decimal(submitted_order_args["price"]) * Decimal(submitted_order_args["size"]) == Decimal("2.900")


def test_temperature_live_execution_executor_pre_breakout_rejects_when_market_buy_amount_precision_cannot_fit_cap() -> None:
    trading = _FakeTradingClient()
    executor = TemperatureLiveExecutionExecutor(
        trading_client=trading,
        public_client=_FakePublicClient(ask_price="0.579", ask_size="10"),
    )

    result = executor.execute_batch(
        intents=[
            _intent(
                ExecutionIntentAction.CREATE,
                reason="buy_no_same_day_pre_breakout_entry",
                price="0.579",
                size="5",
            )
        ],
        buckets_by_token={"yes-token-1": _bucket(best_ask="0.579", tick_size="0.001")},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.REJECTED
    assert result.intent_results[0].order_transitions[-1].transitions[0].reason == (
        "marketable_buy_amount_precision_invalid"
    )
    assert trading.created_orders == []


def test_temperature_live_execution_executor_pre_breakout_rejects_without_depth_for_size() -> None:
    trading = _FakeTradingClient()
    executor = TemperatureLiveExecutionExecutor(
        trading_client=trading,
        public_client=_FakePublicClient(ask_size="4"),
    )

    result = executor.execute_batch(
        intents=[
            _intent(
                ExecutionIntentAction.CREATE,
                reason="buy_no_same_day_pre_breakout_entry",
                price="0.24",
                size="5",
            )
        ],
        buckets_by_token={"yes-token-1": _bucket(best_ask="0.24")},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.REJECTED
    assert result.intent_results[0].order_transitions[-1].transitions[0].reason == (
        "pre_breakout_no_ask_depth_insufficient"
    )
    assert trading.created_orders == []


def test_temperature_live_execution_executor_pre_breakout_uses_three_level_vwap_depth() -> None:
    trading = _FakeTradingClient()
    executor = TemperatureLiveExecutionExecutor(
        trading_client=trading,
        public_client=_FakePublicClient(
            ask_levels=[
                {"price": "0.60", "size": "5"},
                {"price": "0.70", "size": "5"},
            ],
        ),
    )

    result = executor.execute_batch(
        intents=[
            _intent(
                ExecutionIntentAction.CREATE,
                reason="buy_no_same_day_pre_breakout_entry",
                price="0.65",
                size="8",
            )
        ],
        buckets_by_token={"yes-token-1": _bucket(best_ask="0.60")},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.RESTING
    assert trading.submitted_order_types == ["FAK"]
    submitted_order_args = trading.created_orders[0][0]
    assert submitted_order_args["price"] == "0.70"
    assert submitted_order_args["size"] == "8"


def test_temperature_live_execution_executor_pre_breakout_rejects_when_three_level_vwap_exceeds_cap() -> None:
    trading = _FakeTradingClient()
    executor = TemperatureLiveExecutionExecutor(
        trading_client=trading,
        public_client=_FakePublicClient(
            ask_levels=[
                {"price": "0.60", "size": "5"},
                {"price": "0.80", "size": "5"},
            ],
        ),
    )

    result = executor.execute_batch(
        intents=[
            _intent(
                ExecutionIntentAction.CREATE,
                reason="buy_no_same_day_pre_breakout_entry",
                price="0.65",
                size="8",
            )
        ],
        buckets_by_token={"yes-token-1": _bucket(best_ask="0.60")},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.REJECTED
    assert result.intent_results[0].order_transitions[-1].transitions[0].reason == (
        "pre_breakout_no_ask_vwap_above_entry_price"
    )
    assert trading.created_orders == []


def test_temperature_live_execution_executor_clips_buy_size_to_available_balance() -> None:
    trading = _FakeTradingClient()
    trading.balance_allowance_payload = {"available": "0.5"}
    executor = TemperatureLiveExecutionExecutor(trading_client=trading)

    result = executor.execute_batch(
        intents=[_intent(ExecutionIntentAction.CREATE, size="5", price="0.23")],
        buckets_by_token={"yes-token-1": _bucket()},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.RESTING
    assert result.intent_results[0].order.original_size == Decimal("2.173913")
    assert trading.created_orders[0][0]["size"] == "2.173913"


def test_temperature_live_execution_executor_ignores_non_monetary_allowances_map_for_share_sizing() -> None:
    trading = _FakeTradingClient()
    trading.balance_allowance_payload = {
        "balance": "105305134",
        "allowances": {"0xspender": "1"},
    }
    executor = TemperatureLiveExecutionExecutor(trading_client=trading)

    result = executor.execute_batch(
        intents=[_intent(ExecutionIntentAction.CREATE, size="5", price="0.23")],
        buckets_by_token={"yes-token-1": _bucket()},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.RESTING
    assert result.intent_results[0].order.original_size == Decimal("5")
    assert trading.created_orders[0][0]["size"] == "5"


def test_temperature_live_execution_executor_rejects_when_balance_clip_is_below_min_order_size() -> None:
    trading = _FakeTradingClient()
    trading.balance_allowance_payload = {"available": "0.1"}
    executor = TemperatureLiveExecutionExecutor(trading_client=trading)

    result = executor.execute_batch(
        intents=[_intent(ExecutionIntentAction.CREATE, size="5", price="0.23")],
        buckets_by_token={"yes-token-1": _bucket(min_order_size="1")},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.REJECTED
    assert result.intent_results[0].order_transitions[-1].transitions[0].reason == "insufficient_balance_allowance"
    assert trading.created_orders == []


def test_temperature_live_execution_executor_rejects_when_live_orderbook_is_missing() -> None:
    trading = _FakeTradingClient()
    public_client = _FakePublicClient()
    public_client.fail_orderbook = RuntimeError("the orderbook 123 does not exist")
    executor = TemperatureLiveExecutionExecutor(trading_client=trading, public_client=public_client)

    result = executor.execute_batch(
        intents=[_intent(ExecutionIntentAction.CREATE)],
        buckets_by_token={"yes-token-1": _bucket()},
        fair_values_by_token={"yes-token-1": _fair_value()},
        distribution_id="dist-1",
        now=datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    )

    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.REJECTED
    assert result.intent_results[0].order_transitions[-1].transitions[0].reason == "orderbook_not_found"
    assert trading.created_orders == []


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
