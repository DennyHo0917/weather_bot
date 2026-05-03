from datetime import UTC, datetime
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.execution import (
    PaperExecutionLedger,
    PaperFillModel,
    TemperaturePaperExecutionSimulator,
)
from pm_path_arb.temperature.models import (
    ExecutionIntent,
    PricingExplanation,
    TemperatureBucketMarket,
)
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.models.pricing import BucketFairValue
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    PositionState,
    ResolutionState,
    TemperatureBucketShape,
    TemperatureOrderState,
)


def _bucket(token_id: str, *, best_bid: str = "0.20", best_ask: str = "0.24") -> TemperatureBucketMarket:
    return TemperatureBucketMarket(
        bucket_market_id=f"bucket-{token_id}",
        token_id=token_id,
        condition_id=f"cond-{token_id}",
        raw_label="21C",
        bucket_label="21C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("21"),
        upper_bound_c=Decimal("21"),
        best_bid=Decimal(best_bid),
        best_ask=Decimal(best_ask),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    )


def _fair_value(token_id: str) -> BucketFairValue:
    return BucketFairValue(
        pricing_id=f"pricing-{token_id}",
        token_id=token_id,
        bucket_probability=Decimal("0.40"),
        fair_value=Decimal("0.40"),
        entry_price_target=Decimal("0.23"),
        exit_price_target=Decimal("0.58"),
        ev_net_entry=Decimal("0.08"),
        ev_net_exit=Decimal("0.03"),
        explanation=PricingExplanation(
            provider_ids=["open_meteo"],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0.01"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.21"),
            exit_price_assumption=Decimal("0.59"),
        ),
    )


def _entry_intent(token_id: str) -> ExecutionIntent:
    return ExecutionIntent(
        intent_id=f"cand-{token_id}:create",
        action=ExecutionIntentAction.CREATE,
        token_id=token_id,
        side=Side.BUY,
        candidate_id=f"cand-{token_id}",
        price=Decimal("0.21"),
        size=Decimal("10"),
        reason="risk_approved_entry",
        created_at=datetime.now(UTC),
    )


def _buy_no_entry_intent(token_id: str, *, reason: str, size: str) -> ExecutionIntent:
    return ExecutionIntent(
        intent_id=f"{reason}:{token_id}:create",
        action=ExecutionIntentAction.CREATE,
        token_id=token_id,
        side=Side.BUY,
        candidate_id=f"cand-{reason}-{token_id}",
        price=Decimal("0.24"),
        size=Decimal(size),
        reason=reason,
        created_at=datetime.now(UTC),
    )


def _exit_intent(token_id: str) -> ExecutionIntent:
    return ExecutionIntent(
        intent_id=f"pos:{token_id}:exit",
        action=ExecutionIntentAction.EXIT,
        token_id=token_id,
        side=Side.SELL,
        position_id=f"pos:{token_id}",
        price=Decimal("0.59"),
        size=Decimal("10"),
        reason="passive_exit",
        created_at=datetime.now(UTC),
    )


def _position(token_id: str) -> PositionThesis:
    now = datetime.now(UTC)
    return PositionThesis(
        position_id=f"pos:{token_id}",
        token_id=token_id,
        status=PositionState.OPEN,
        resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
        entry_fair_value=Decimal("0.40"),
        latest_fair_value=Decimal("0.42"),
        entry_distribution_id="dist-entry",
        latest_distribution_id="dist-latest",
        entry_price=Decimal("0.21"),
        current_price=Decimal("0.23"),
        open_size=Decimal("10"),
        created_at=now,
        updated_at=now,
    )


def test_temperature_paper_execution_simulator_keeps_resting_orders_under_no_fill() -> None:
    simulator = TemperaturePaperExecutionSimulator(fill_model=PaperFillModel.NO_FILL)
    now = datetime.now(UTC)

    result = simulator.simulate(
        intents=[_entry_intent("token-1")],
        buckets_by_token={"token-1": _bucket("token-1")},
        fair_values_by_token={"token-1": _fair_value("token-1")},
        distribution_id="dist-1",
        now=now,
    )

    assert len(result.ledger.open_orders) == 1
    assert result.ledger.positions == {}
    assert result.intent_results[0].filled is False
    assert result.intent_results[0].order is not None
    assert result.intent_results[0].order.status is TemperatureOrderState.RESTING


def test_temperature_paper_execution_simulator_fills_entry_and_exit_at_top_of_book() -> None:
    simulator = TemperaturePaperExecutionSimulator(fill_model=PaperFillModel.TOP_OF_BOOK)
    now = datetime.now(UTC)

    entry_result = simulator.simulate(
        intents=[_entry_intent("token-1")],
        buckets_by_token={"token-1": _bucket("token-1", best_bid="0.20", best_ask="0.21")},
        fair_values_by_token={"token-1": _fair_value("token-1")},
        distribution_id="dist-1",
        now=now,
    )

    assert entry_result.ledger.open_orders == {}
    assert entry_result.intent_results[0].filled is True
    assert entry_result.ledger.positions["token-1"].open_size == Decimal("10")

    exit_result = simulator.simulate(
        intents=[_exit_intent("token-1")],
        buckets_by_token={"token-1": _bucket("token-1", best_bid="0.59", best_ask="0.60")},
        fair_values_by_token={"token-1": _fair_value("token-1")},
        distribution_id="dist-2",
        now=now,
        ledger=entry_result.ledger,
    )

    assert exit_result.intent_results[0].filled is True
    assert exit_result.ledger.positions == {}


def test_temperature_paper_execution_simulator_tracks_ordinary_and_breakout_position_components() -> None:
    simulator = TemperaturePaperExecutionSimulator(fill_model=PaperFillModel.TOP_OF_BOOK)
    now = datetime.now(UTC)

    result = simulator.simulate(
        intents=[
            _buy_no_entry_intent(
                "token-1",
                reason="buy_no_same_day_band_entry",
                size="20",
            ),
            _buy_no_entry_intent(
                "token-1",
                reason="buy_no_same_day_new_high_breakout_entry",
                size="30",
            ),
            _buy_no_entry_intent(
                "token-1",
                reason="buy_no_same_day_pre_breakout_entry",
                size="5",
            ),
        ],
        buckets_by_token={"token-1": _bucket("token-1", best_bid="0.20", best_ask="0.24")},
        fair_values_by_token={"token-1": _fair_value("token-1")},
        distribution_id="dist-components",
        now=now,
    )

    position = result.ledger.positions["token-1"]
    assert position.open_size == Decimal("55")
    assert position.ordinary_open_size == Decimal("20")
    assert position.breakout_open_size == Decimal("30")
    assert position.pullback_open_size == Decimal("0")
    assert position.pre_breakout_open_size == Decimal("5")


def test_temperature_paper_execution_simulator_keeps_orders_resting_inside_spread() -> None:
    simulator = TemperaturePaperExecutionSimulator(fill_model=PaperFillModel.TOP_OF_BOOK)
    now = datetime.now(UTC)

    entry_result = simulator.simulate(
        intents=[_entry_intent("token-1")],
        buckets_by_token={"token-1": _bucket("token-1", best_bid="0.20", best_ask="0.24")},
        fair_values_by_token={"token-1": _fair_value("token-1")},
        distribution_id="dist-1",
        now=now,
    )

    assert entry_result.intent_results[0].filled is False
    assert entry_result.ledger.positions == {}
    assert entry_result.ledger.open_orders["cand-token-1:create"].status is TemperatureOrderState.RESTING


def test_temperature_paper_execution_simulator_handles_cancel_intent() -> None:
    simulator = TemperaturePaperExecutionSimulator(fill_model=PaperFillModel.NO_FILL)
    now = datetime.now(UTC)
    ledger = PaperExecutionLedger()
    resting = simulator.simulate(
        intents=[_entry_intent("token-1")],
        buckets_by_token={"token-1": _bucket("token-1")},
        fair_values_by_token={"token-1": _fair_value("token-1")},
        distribution_id="dist-1",
        now=now,
        ledger=ledger,
    ).ledger

    cancel_intent = ExecutionIntent(
        intent_id="order-cancel",
        action=ExecutionIntentAction.CANCEL,
        token_id="token-1",
        order_id="cand-token-1:create",
        reason="operator_cancel",
        created_at=now,
    )
    canceled = simulator.simulate(
        intents=[cancel_intent],
        buckets_by_token={"token-1": _bucket("token-1")},
        fair_values_by_token={"token-1": _fair_value("token-1")},
        distribution_id="dist-1",
        now=now,
        ledger=resting,
    )

    assert canceled.ledger.open_orders == {}
    assert canceled.intent_results[0].order is not None
    assert canceled.intent_results[0].order.status is TemperatureOrderState.CANCELED


def test_temperature_paper_execution_simulator_reopens_position_when_exit_order_is_canceled() -> None:
    simulator = TemperaturePaperExecutionSimulator(fill_model=PaperFillModel.NO_FILL)
    now = datetime.now(UTC)
    ledger = PaperExecutionLedger(positions={"token-1": _position("token-1")})

    resting_exit = simulator.simulate(
        intents=[_exit_intent("token-1")],
        buckets_by_token={"token-1": _bucket("token-1", best_bid="0.55", best_ask="0.60")},
        fair_values_by_token={"token-1": _fair_value("token-1")},
        distribution_id="dist-2",
        now=now,
        ledger=ledger,
    )

    assert resting_exit.ledger.open_orders["pos:token-1:exit"].status is TemperatureOrderState.RESTING
    assert resting_exit.ledger.positions["token-1"].status is PositionState.REDUCING

    canceled = simulator.simulate(
        intents=[
            ExecutionIntent(
                intent_id="order-cancel-exit",
                action=ExecutionIntentAction.CANCEL,
                token_id="token-1",
                order_id="pos:token-1:exit",
                position_id="pos:token-1",
                reason="exit_thesis_changed",
                created_at=now,
            )
        ],
        buckets_by_token={"token-1": _bucket("token-1", best_bid="0.55", best_ask="0.60")},
        fair_values_by_token={"token-1": _fair_value("token-1")},
        distribution_id="dist-2",
        now=now,
        ledger=resting_exit.ledger,
    )

    assert canceled.ledger.open_orders == {}
    assert canceled.ledger.positions["token-1"].status is PositionState.OPEN
