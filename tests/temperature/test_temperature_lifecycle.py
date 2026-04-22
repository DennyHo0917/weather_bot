from datetime import UTC, datetime, timedelta
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.config import TemperatureExecutionConfig
from pm_path_arb.temperature.execution import (
    TemperatureExecutionPlanner,
    TemperatureOrderLifecycleService,
    TemperaturePositionLifecycleService,
)
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.models.pricing import BucketFairValue, PricingExplanation
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    PositionState,
    ResolutionState,
    TemperatureBucketShape,
    TemperatureEntrySource,
    TemperatureOrderState,
)


def _bucket(*, best_bid: str | None = "0.20", best_ask: str | None = "0.24") -> TemperatureBucketMarket:
    return TemperatureBucketMarket(
        bucket_market_id="bucket-1",
        token_id="token-1",
        condition_id="condition-1",
        raw_label="21C",
        bucket_label="21C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("21"),
        upper_bound_c=Decimal("21"),
        best_bid=None if best_bid is None else Decimal(best_bid),
        best_ask=None if best_ask is None else Decimal(best_ask),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    )


def _fair_value(*, entry_target: str = "0.23", exit_target: str = "0.56", ev_net_exit: str = "0.03") -> BucketFairValue:
    return BucketFairValue(
        pricing_id="pricing-1",
        token_id="token-1",
        bucket_probability=Decimal("0.40"),
        fair_value=Decimal("0.40"),
        entry_price_target=Decimal(entry_target),
        exit_price_target=Decimal(exit_target),
        ev_net_entry=Decimal("0.08"),
        ev_net_exit=Decimal(ev_net_exit),
        explanation=PricingExplanation(
            provider_ids=["open_meteo", "noaa_gfs", "icon"],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0.01"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.21"),
            exit_price_assumption=Decimal("0.55"),
        ),
    )


def _position(
    *,
    exit_required: bool = False,
    status: PositionState = PositionState.OPEN,
    open_size: str = "10",
    ordinary_open_size: str = "0",
    breakout_open_size: str = "0",
    ordinary_passive_exit_threshold_size: str | None = None,
) -> PositionThesis:
    now = datetime.now(UTC)
    return PositionThesis(
        position_id="pos:token-1",
        token_id="token-1",
        status=status,
        resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
        entry_fair_value=Decimal("0.40"),
        latest_fair_value=Decimal("0.42"),
        entry_distribution_id="dist-entry",
        latest_distribution_id="dist-latest",
        entry_price=Decimal("0.21"),
        current_price=Decimal("0.23"),
        open_size=Decimal(open_size),
        ordinary_open_size=Decimal(ordinary_open_size),
        breakout_open_size=Decimal(breakout_open_size),
        ordinary_passive_exit_threshold_size=(
            Decimal(ordinary_passive_exit_threshold_size)
            if ordinary_passive_exit_threshold_size is not None
            else None
        ),
        exit_required=exit_required,
        created_at=now,
        updated_at=now,
    )


def _resting_exit_order() -> TemperatureOrder:
    now = datetime.now(UTC)
    return TemperatureOrder(
        order_id="order-1",
        token_id="token-1",
        side=Side.SELL,
        status=TemperatureOrderState.RESTING,
        position_id="pos:token-1",
        rationale="passive_exit",
        price=Decimal("0.59"),
        original_size=Decimal("15"),
        open_size=Decimal("15"),
        created_at=now,
        updated_at=now,
    )


def test_build_exit_intent_uses_best_bid_for_required_exit() -> None:
    planner = TemperatureExecutionPlanner()

    intent = planner.build_exit_intent(
        position=_position(exit_required=True),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="0.02"),
        execution=TemperatureExecutionConfig(),
        now=datetime.now(UTC),
    )

    assert intent.action is ExecutionIntentAction.EXIT
    assert intent.side is Side.SELL
    assert intent.price == Decimal("0.55")
    assert intent.size == Decimal("10")
    assert intent.reason == "required_exit"


def test_build_exit_intent_required_exit_ignores_missing_ask_when_best_bid_exists() -> None:
    planner = TemperatureExecutionPlanner()

    intent = planner.build_exit_intent(
        position=_position(exit_required=True),
        bucket=_bucket(best_bid="0.55", best_ask=None),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="0.02"),
        execution=TemperatureExecutionConfig(),
        now=datetime.now(UTC),
    )

    assert intent.action is ExecutionIntentAction.EXIT
    assert intent.price == Decimal("0.55")
    assert intent.reason == "required_exit"


def test_build_exit_intent_holds_when_ordinary_inventory_is_below_threshold() -> None:
    planner = TemperatureExecutionPlanner()

    intent = planner.build_exit_intent(
        position=_position(exit_required=False),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=datetime.now(UTC),
    )

    assert intent.action is ExecutionIntentAction.HOLD
    assert intent.reason == "ordinary_inventory_below_exit_threshold"


def test_build_exit_intent_lists_sell_when_position_reaches_order_shares() -> None:
    planner = TemperatureExecutionPlanner()

    intent = planner.build_exit_intent(
        position=_position(exit_required=False, open_size="15"),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=datetime.now(UTC),
        configured_order_shares=Decimal("15"),
    )

    assert intent.action is ExecutionIntentAction.EXIT
    assert intent.side is Side.SELL
    assert intent.price == Decimal("0.99")
    assert intent.size == Decimal("15")


def test_build_exit_intent_uses_position_specific_ordinary_exit_threshold() -> None:
    planner = TemperatureExecutionPlanner()

    intent = planner.build_exit_intent(
        position=_position(
            exit_required=False,
            open_size="7.5",
            ordinary_open_size="7.5",
            ordinary_passive_exit_threshold_size="7.5",
        ),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=datetime.now(UTC),
        configured_order_shares=Decimal("10"),
    )

    assert intent.action is ExecutionIntentAction.EXIT
    assert intent.price == Decimal("0.99")
    assert intent.size == Decimal("7.5")


def test_build_exit_intent_clamps_stale_position_specific_threshold_to_remaining_inventory() -> None:
    planner = TemperatureExecutionPlanner()

    intent = planner.build_exit_intent(
        position=_position(
            exit_required=False,
            open_size="3",
            ordinary_open_size="3",
            ordinary_passive_exit_threshold_size="7.5",
        ),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=datetime.now(UTC),
        configured_order_shares=Decimal("10"),
    )

    assert intent.action is ExecutionIntentAction.EXIT
    assert intent.price == Decimal("0.99")
    assert intent.size == Decimal("3")


def test_build_exit_intent_ignores_breakout_inventory_for_passive_exit_threshold() -> None:
    planner = TemperatureExecutionPlanner()

    intent = planner.build_exit_intent(
        position=_position(
            exit_required=False,
            open_size="26",
            ordinary_open_size="20",
            breakout_open_size="6",
        ),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="0.03"),
        execution=TemperatureExecutionConfig(),
        now=datetime.now(UTC),
        configured_order_shares=Decimal("26"),
    )

    assert intent.action is ExecutionIntentAction.HOLD
    assert intent.reason == "ordinary_inventory_below_exit_threshold"


def test_review_resting_exit_keeps_sell_when_min_quote_lifetime_not_reached() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)

    intent = planner.review_resting_exit(
        position=_position(exit_required=False, open_size="15", status=PositionState.OPEN),
        order=_resting_exit_order().model_copy(
            update={"created_at": now, "price": Decimal("0.80")}
        ),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert intent.action is ExecutionIntentAction.HOLD
    assert intent.reason == "min_quote_lifetime_not_reached"


def test_review_resting_exit_reprices_required_exit_immediately_to_best_bid() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)

    intent = planner.review_resting_exit(
        position=_position(exit_required=True, open_size="15", status=PositionState.OPEN),
        order=_resting_exit_order().model_copy(
            update={"created_at": now, "price": Decimal("0.80")}
        ),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert intent.action is ExecutionIntentAction.REPLACE
    assert intent.price == Decimal("0.55")
    assert intent.reason == "required_exit"


def test_review_resting_exit_reprices_required_exit_even_when_order_is_stale() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)

    intent = planner.review_resting_exit(
        position=_position(exit_required=True, open_size="15", status=PositionState.OPEN),
        order=_resting_exit_order().model_copy(
            update={"created_at": now - timedelta(seconds=901), "price": Decimal("0.80")}
        ),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert intent.action is ExecutionIntentAction.REPLACE
    assert intent.price == Decimal("0.55")
    assert intent.reason == "required_exit"


def test_review_resting_exit_does_not_relax_required_exit_quote() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)

    intent = planner.review_resting_exit(
        position=_position(exit_required=True, open_size="15", status=PositionState.OPEN),
        order=_resting_exit_order().model_copy(
            update={"created_at": now, "price": Decimal("0.23")}
        ),
        bucket=_bucket(best_bid="0.80", best_ask="0.81"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert intent.action is ExecutionIntentAction.HOLD
    assert intent.reason == "quote_aligned_with_book"


def test_review_resting_exit_cancels_untouched_passive_exit_below_threshold() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)

    intent = planner.review_resting_exit(
        position=_position(exit_required=False, open_size="10", status=PositionState.OPEN),
        order=_resting_exit_order().model_copy(
            update={"created_at": now - timedelta(seconds=181), "price": Decimal("0.80")}
        ),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert intent.action is ExecutionIntentAction.CANCEL
    assert intent.reason == "ordinary_inventory_below_exit_threshold"


def test_review_resting_exit_reprices_partially_filled_passive_exit_with_book_quote() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)

    intent = planner.review_resting_exit(
        position=_position(exit_required=False, open_size="10", ordinary_open_size="10", status=PositionState.OPEN),
        order=_resting_exit_order().model_copy(
            update={
                "created_at": now - timedelta(seconds=181),
                "price": Decimal("0.80"),
                "original_size": Decimal("15"),
                "open_size": Decimal("10"),
                "entry_source": TemperatureEntrySource.ORDINARY,
                "rationale": "t1_exit_reprice",
            }
        ),
        bucket=_bucket(best_bid="0.55", best_ask="0.60"),
        fair_value=_fair_value(exit_target="0.56", ev_net_exit="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=now,
        configured_order_shares=Decimal("15"),
    )

    assert intent.action is ExecutionIntentAction.REPLACE
    assert intent.price == Decimal("0.59")
    assert intent.size == Decimal("10")


def test_order_lifecycle_and_entry_fill_open_position() -> None:
    now = datetime.now(UTC)
    order_service = TemperatureOrderLifecycleService()
    position_service = TemperaturePositionLifecycleService()
    intent = ExecutionIntent(
        intent_id="cand-1:create",
        action=ExecutionIntentAction.CREATE,
        token_id="token-1",
        side=Side.BUY,
        candidate_id="cand-1",
        price=Decimal("0.21"),
        size=Decimal("10"),
        reason="risk_approved_entry",
        created_at=now,
    )

    planned = order_service.create_order_from_intent(intent=intent, pricing_id="pricing-1", now=now)
    submitting = order_service.begin_submission(planned.order)
    resting = order_service.acknowledge_resting(submitting.order)
    filled = order_service.apply_fill(order=resting.order, fill_size=Decimal("10"), filled_at=now)
    position = position_service.record_entry_fill(
        order=filled.order,
        fill_size=Decimal("10"),
        fill_price=Decimal("0.21"),
        fair_value=_fair_value(),
        distribution_id="dist-1",
        now=now,
    )

    assert filled.order.status is TemperatureOrderState.FILLED
    assert position.position.status is PositionState.OPEN
    assert position.position.open_size == Decimal("10")
    assert position.position.entry_price == Decimal("0.21")


def test_order_lifecycle_records_ordinary_passive_exit_threshold_size() -> None:
    now = datetime.now(UTC)
    order_service = TemperatureOrderLifecycleService()
    position_service = TemperaturePositionLifecycleService()
    intent = ExecutionIntent(
        intent_id="cand-ordinary:create",
        action=ExecutionIntentAction.CREATE,
        token_id="token-1",
        side=Side.BUY,
        candidate_id="cand-ordinary",
        price=Decimal("0.95"),
        size=Decimal("7.5"),
        reason="buy_no_same_day_band_entry",
        created_at=now,
    )

    planned = order_service.create_order_from_intent(intent=intent, pricing_id="pricing-1", now=now)
    submitting = order_service.begin_submission(planned.order)
    resting = order_service.acknowledge_resting(submitting.order)
    filled = order_service.apply_fill(order=resting.order, fill_size=Decimal("7.5"), filled_at=now)
    position = position_service.record_entry_fill(
        order=filled.order,
        fill_size=Decimal("7.5"),
        fill_price=Decimal("0.95"),
        fair_value=_fair_value(entry_target="0.95"),
        distribution_id="dist-1",
        now=now,
    )

    assert position.position.ordinary_open_size == Decimal("7.5")
    assert position.position.ordinary_passive_exit_threshold_size == Decimal("7.5")


def test_exit_lifecycle_reduces_and_closes_position() -> None:
    now = datetime.now(UTC)
    position_service = TemperaturePositionLifecycleService()
    reducing = position_service.mark_exit_live(position=_position(exit_required=True))
    closed = position_service.record_exit_fill(
        position=reducing.position,
        fill_size=Decimal("10"),
        fill_price=Decimal("0.59"),
        fair_value=_fair_value(exit_target="0.56"),
        distribution_id="dist-2",
        now=now,
    )

    assert reducing.position.status is PositionState.REDUCING
    assert closed.position.status is PositionState.CLOSED
    assert closed.position.open_size == Decimal("0")


def test_passive_exit_fill_reduces_only_ordinary_inventory() -> None:
    now = datetime.now(UTC)
    position_service = TemperaturePositionLifecycleService()
    reducing = position_service.mark_exit_live(
        position=_position(
            exit_required=False,
            status=PositionState.OPEN,
            open_size="40",
            ordinary_open_size="26",
            breakout_open_size="14",
        )
    )
    updated = position_service.record_exit_fill(
        position=reducing.position,
        fill_size=Decimal("6"),
        fill_price=Decimal("0.59"),
        fair_value=_fair_value(exit_target="0.56"),
        distribution_id="dist-2",
        now=now,
        source=TemperatureEntrySource.ORDINARY,
    )

    assert updated.position.open_size == Decimal("34")
    assert updated.position.ordinary_open_size == Decimal("20")
    assert updated.position.breakout_open_size == Decimal("14")


def test_cancel_exit_returns_position_to_open() -> None:
    now = datetime.now(UTC)
    position_service = TemperaturePositionLifecycleService()
    reducing = position_service.mark_exit_live(position=_position(exit_required=True))
    reopened = position_service.cancel_exit(position=reducing.position, now=now)

    assert reopened.position.status is PositionState.OPEN
