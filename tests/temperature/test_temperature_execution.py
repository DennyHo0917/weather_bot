from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.domain.value_objects.price_level import PriceLevel
from pm_path_arb.temperature.config import TemperatureExecutionConfig
from pm_path_arb.temperature.execution import TemperatureExecutionPlanner
from pm_path_arb.temperature.models.common import ResolutionSource
from pm_path_arb.temperature.models.decisions import TradeCandidate
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.models.orders import TemperatureOrder
from pm_path_arb.temperature.models.pricing import BucketFairValue, PricingExplanation
from pm_path_arb.temperature.risk.limits import CandidateEnvelope, RiskApprovedCandidate, RiskDecision
from pm_path_arb.temperature.types import (
    CandidateRiskStatus,
    CandidateState,
    ExecutionIntentAction,
    TemperatureBucketShape,
    TemperatureMarketState,
    TemperatureMetric,
    TemperatureOrderState,
)


def _bucket(
    *,
    best_bid: str | None = "0.20",
    best_ask: str | None = "0.24",
    ask_levels: tuple[tuple[str, str], ...] = (),
) -> TemperatureBucketMarket:
    return TemperatureBucketMarket(
        bucket_market_id="bucket-1",
        token_id="token-1",
        condition_id="condition-1",
        raw_label="21C",
        bucket_label="21C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("21"),
        upper_bound_c=Decimal("21"),
        best_bid=Decimal(best_bid) if best_bid is not None else None,
        best_ask=Decimal(best_ask) if best_ask is not None else None,
        ask_levels=tuple(
            PriceLevel(price=Decimal(price), quantity=Decimal(quantity))
            for price, quantity in ask_levels
        ),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    )


def _event(bucket: TemperatureBucketMarket) -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id="event-1",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id="evt-1",
        event_slug="evt-1",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[bucket],
    )


def _fair_value(
    *,
    entry_target: str = "0.23",
    ev_net_entry: str = "0.08",
) -> BucketFairValue:
    return BucketFairValue(
        pricing_id="pricing-1",
        token_id="token-1",
        bucket_probability=Decimal("0.40"),
        fair_value=Decimal("0.40"),
        entry_price_target=Decimal(entry_target),
        exit_price_target=Decimal("0.45"),
        ev_net_entry=Decimal(ev_net_entry),
        ev_net_exit=Decimal("-0.01"),
        explanation=PricingExplanation(
            provider_ids=["open_meteo", "noaa_gfs", "icon"],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0.01"),
            stale_penalty=Decimal("0"),
            entry_price_assumption=Decimal("0.21"),
            exit_price_assumption=Decimal("0.23"),
        ),
    )


def _approved_candidate(bucket: TemperatureBucketMarket, fair_value: BucketFairValue) -> RiskApprovedCandidate:
    event = _event(bucket)
    candidate = TradeCandidate(
        candidate_id="cand-1",
        city_key=event.city_key,
        target_date=event.target_date,
        token_id=bucket.token_id,
        fair_value=fair_value.fair_value,
        market_price=Decimal("0.21"),
        edge=Decimal("0.19"),
        ev_net=fair_value.ev_net_entry,
        forecast_snapshot_id="forecast-1",
        risk_status=CandidateRiskStatus.APPROVED,
        state=CandidateState.RISK_APPROVED,
        decision_reason="positive_ev",
    )
    envelope = CandidateEnvelope(
        candidate=candidate,
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.21"),
    )
    decision = RiskDecision(
        candidate_id=candidate.candidate_id,
        token_id=candidate.token_id,
        approved=True,
        reason="risk_approved",
        proposed_price=Decimal("0.21"),
        proposed_size=Decimal("50"),
        reserved_notional_usd=Decimal("10.50"),
        decided_at=datetime.now(UTC),
    )
    return RiskApprovedCandidate(envelope=envelope, decision=decision)


def _approved_buy_no_candidate() -> RiskApprovedCandidate:
    bucket = TemperatureBucketMarket(
        bucket_market_id="bucket-15",
        token_id="yes-token-15",
        yes_token_id="yes-token-15",
        no_token_id="no-token-15",
        condition_id="condition-15",
        raw_label="15C",
        bucket_label="15C",
        bucket_shape=TemperatureBucketShape.EXACT,
        lower_bound_c=Decimal("15"),
        upper_bound_c=Decimal("15"),
        best_bid=Decimal("0.68"),
        best_ask=Decimal("0.70"),
        no_best_bid=Decimal("0.30"),
        no_best_ask=Decimal("0.32"),
        tick_size=Decimal("0.01"),
        min_order_size=Decimal("1"),
    ).as_no_bucket()
    assert bucket is not None
    event = _event(
        TemperatureBucketMarket(
            bucket_market_id="bucket-15",
            token_id="yes-token-15",
            yes_token_id="yes-token-15",
            no_token_id="no-token-15",
            condition_id="condition-15",
            raw_label="15C",
            bucket_label="15C",
            bucket_shape=TemperatureBucketShape.EXACT,
            lower_bound_c=Decimal("15"),
            upper_bound_c=Decimal("15"),
            best_bid=Decimal("0.68"),
            best_ask=Decimal("0.70"),
            no_best_bid=Decimal("0.30"),
            no_best_ask=Decimal("0.32"),
            tick_size=Decimal("0.01"),
            min_order_size=Decimal("1"),
        )
    )
    fair_value = BucketFairValue(
        pricing_id="pricing-buy-no",
        token_id="no-token-15",
        bucket_probability=Decimal("1"),
        fair_value=Decimal("1"),
        entry_price_target=Decimal("0.32"),
        exit_price_target=Decimal("0.98"),
        ev_net_entry=Decimal("0.67"),
        ev_net_exit=Decimal("1"),
        explanation=PricingExplanation(
            provider_ids=[],
            fee_cost=Decimal("0"),
            fill_penalty=Decimal("0"),
            stale_penalty=Decimal("0"),
            formula_version="buy_no_breakout_v1",
            entry_price_assumption=Decimal("0.32"),
            exit_price_assumption=Decimal("0.99"),
        ),
    )
    candidate = TradeCandidate(
        candidate_id="cand-buy-no",
        city_key=event.city_key,
        target_date=event.target_date,
        token_id="no-token-15",
        side="buy_no",
        fair_value=Decimal("1"),
        market_price=Decimal("0.32"),
        edge=Decimal("0.68"),
        ev_net=Decimal("0.67"),
        forecast_snapshot_id="forecast-1",
        risk_status=CandidateRiskStatus.APPROVED,
        state=CandidateState.RISK_APPROVED,
        decision_reason="official_new_high_invalidated_lower_exact_bucket",
    )
    envelope = CandidateEnvelope(
        candidate=candidate,
        event=event,
        bucket=bucket,
        fair_value=fair_value,
        bucket_index=0,
        bucket_width_c=1,
        expected_entry_price=Decimal("0.32"),
    )
    decision = RiskDecision(
        candidate_id=candidate.candidate_id,
        token_id=candidate.token_id,
        approved=True,
        reason="risk_approved",
        proposed_price=Decimal("0.32"),
        proposed_size=Decimal("30"),
        reserved_notional_usd=Decimal("9.60"),
        decided_at=datetime.now(UTC),
    )
    return RiskApprovedCandidate(envelope=envelope, decision=decision)


def _approved_same_day_buy_no_candidate() -> RiskApprovedCandidate:
    approved = _approved_buy_no_candidate()
    candidate = approved.envelope.candidate.model_copy(
        update={
            "candidate_id": "cand-same-day-buy-no",
            "decision_reason": "same_day_prediction_outside_range_no",
        }
    )
    envelope = approved.envelope.model_copy(update={"candidate": candidate})
    decision = approved.decision.model_copy(update={"candidate_id": candidate.candidate_id})
    return RiskApprovedCandidate(envelope=envelope, decision=decision)


def _resting_order(
    *,
    created_at: datetime,
    price: str = "0.21",
    repricing_count: int = 0,
    rationale: str | None = None,
) -> TemperatureOrder:
    return TemperatureOrder(
        order_id="order-1",
        token_id="token-1",
        side=Side.BUY,
        status=TemperatureOrderState.RESTING,
        candidate_id="cand-1",
        rationale=rationale,
        price=Decimal(price),
        original_size=Decimal("50"),
        open_size=Decimal("50"),
        repricing_count=repricing_count,
        created_at=created_at,
        updated_at=created_at,
    )


def test_build_entry_intent_creates_passive_quote() -> None:
    planner = TemperatureExecutionPlanner()
    approved = _approved_candidate(_bucket(), _fair_value(entry_target="0.23"))

    intent = planner.build_entry_intent(
        approved=approved,
        execution=TemperatureExecutionConfig(),
        now=datetime.now(UTC),
    )

    assert intent.action is ExecutionIntentAction.CREATE
    assert intent.price == Decimal("0.21")
    assert intent.size == Decimal("50")
    assert intent.side is Side.BUY
    assert intent.candidate_id == "cand-1"


def test_build_entry_intent_crosses_no_ask_for_buy_no_breakout() -> None:
    planner = TemperatureExecutionPlanner()
    approved = _approved_buy_no_candidate()

    intent = planner.build_entry_intent(
        approved=approved,
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_min_entry_price=Decimal("0.60")),
        now=datetime.now(UTC),
    )

    assert intent.action is ExecutionIntentAction.CREATE
    assert intent.token_id == "no-token-15"
    assert intent.price == Decimal("0.33")
    assert intent.side is Side.BUY
    assert intent.maker_only is False
    assert intent.reason == "buy_no_same_day_new_high_breakout_entry"


def test_build_entry_intent_uses_second_no_ask_for_buy_no_breakout_when_available() -> None:
    planner = TemperatureExecutionPlanner()
    approved = _approved_buy_no_candidate()
    approved = approved.model_copy(
        update={
            "envelope": approved.envelope.model_copy(
                update={
                    "bucket": approved.envelope.bucket.model_copy(
                        update={
                            "ask_levels": (
                                PriceLevel(price=Decimal("0.32"), quantity=Decimal("4")),
                                PriceLevel(price=Decimal("0.35"), quantity=Decimal("18")),
                            )
                        }
                    ),
                    "candidate": approved.envelope.candidate.model_copy(
                        update={
                            "candidate_id": "cand-breakout-top-two",
                            "token_id": "no-token-15",
                            "decision_reason": "official_new_high_invalidated_lower_exact_bucket",
                        }
                    ),
                    "expected_entry_price": Decimal("0.35"),
                }
            ),
            "decision": approved.decision.model_copy(
                update={
                    "candidate_id": "cand-breakout-top-two",
                    "token_id": "no-token-15",
                    "proposed_price": Decimal("0.35"),
                }
            ),
        }
    )

    intent = planner.build_entry_intent(
        approved=approved,
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_min_entry_price=Decimal("0.30")),
        now=datetime.now(UTC),
    )

    assert intent.action is ExecutionIntentAction.CREATE
    assert intent.price == Decimal("0.35")
    assert intent.reason == "buy_no_same_day_new_high_breakout_entry"


def test_build_entry_intent_uses_ordinary_reason_for_same_day_buy_no() -> None:
    planner = TemperatureExecutionPlanner()
    approved = _approved_same_day_buy_no_candidate()

    intent = planner.build_entry_intent(
        approved=approved,
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_min_entry_price=Decimal("0.30")),
        now=datetime.now(UTC),
    )

    assert intent.action is ExecutionIntentAction.CREATE
    assert intent.token_id == "no-token-15"
    assert intent.price == Decimal("0.32")
    assert intent.reason == "buy_no_same_day_band_entry"


def test_build_entry_intent_places_ordinary_buy_no_at_bid_when_spread_is_wide() -> None:
    planner = TemperatureExecutionPlanner()
    approved = _approved_same_day_buy_no_candidate()
    wide_bucket = approved.envelope.bucket.model_copy(
        update={
            "best_bid": Decimal("0.20"),
            "best_ask": Decimal("0.32"),
        }
    )
    approved = approved.model_copy(
        update={
            "envelope": approved.envelope.model_copy(update={"bucket": wide_bucket}),
        }
    )

    intent = planner.build_entry_intent(
        approved=approved,
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_min_entry_price=Decimal("0.30")),
        now=datetime.now(UTC),
    )

    assert intent.action is ExecutionIntentAction.CREATE
    assert intent.price == Decimal("0.20")
    assert intent.maker_only is True
    assert intent.reason == "buy_no_same_day_band_entry"


def test_build_entry_intent_holds_buy_no_below_entry_floor() -> None:
    planner = TemperatureExecutionPlanner()
    approved = _approved_same_day_buy_no_candidate()

    intent = planner.build_entry_intent(
        approved=approved,
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_min_entry_price=Decimal("0.60")),
        now=datetime.now(UTC),
    )

    assert intent.action is ExecutionIntentAction.HOLD
    assert intent.reason == "buy_no_entry_price_below_floor"


def test_build_entry_intent_holds_when_event_is_locked_or_book_invalid() -> None:
    planner = TemperatureExecutionPlanner()
    approved = _approved_candidate(_bucket(best_ask=None), _fair_value(entry_target="0.23"))

    locked_intent = planner.build_entry_intent(
        approved=approved,
        execution=TemperatureExecutionConfig(min_lifecycle_t1_cycles=3),
        now=datetime.now(UTC),
        remaining_t1_cycles=2,
    )
    invalid_book_intent = planner.build_entry_intent(
        approved=approved,
        execution=TemperatureExecutionConfig(),
        now=datetime.now(UTC),
    )

    assert locked_intent.action is ExecutionIntentAction.HOLD
    assert locked_intent.reason == "event_locked"
    assert invalid_book_intent.action is ExecutionIntentAction.HOLD
    assert invalid_book_intent.reason == "invalid_book"


def test_review_resting_entry_replaces_quote_on_t1() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)
    order = _resting_order(created_at=now - timedelta(seconds=181), price="0.20", repricing_count=0)

    intent = planner.review_resting_entry(
        order=order,
        bucket=_bucket(best_bid="0.20", best_ask="0.30"),
        fair_value=_fair_value(entry_target="0.28"),
        execution=TemperatureExecutionConfig(),
        now=now,
    )

    assert intent.action is ExecutionIntentAction.REPLACE
    assert intent.price == Decimal("0.21")
    assert intent.size == Decimal("50")
    assert intent.order_id == "order-1"


def test_review_resting_entry_reprices_to_current_book_when_market_moves_lower() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)
    order = _resting_order(created_at=now - timedelta(seconds=181), price="0.24", repricing_count=0)

    intent = planner.review_resting_entry(
        order=order,
        bucket=_bucket(best_bid="0.18", best_ask="0.30"),
        fair_value=_fair_value(entry_target="0.28"),
        execution=TemperatureExecutionConfig(),
        now=now,
    )

    assert intent.action is ExecutionIntentAction.REPLACE
    assert intent.price == Decimal("0.19")
    assert intent.size == Decimal("50")


def test_review_resting_entry_replaces_stale_ordinary_buy_no_at_current_ask() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)
    order = _resting_order(
        created_at=now - timedelta(seconds=181),
        price="0.20",
        repricing_count=9,
        rationale="buy_no_same_day_band_entry",
    )

    intent = planner.review_resting_entry(
        order=order,
        bucket=_bucket(best_bid="0.26", best_ask="0.30"),
        fair_value=_fair_value(entry_target="0.28"),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            buy_no_min_entry_price=Decimal("0.30"),
            buy_no_max_entry_price=Decimal("0.95"),
        ),
        now=now,
    )

    assert intent.action is ExecutionIntentAction.REPLACE
    assert intent.price == Decimal("0.30")
    assert intent.size == Decimal("50")
    assert intent.maker_only is False
    assert intent.reason == "quote_age_exceeded"


def test_review_resting_entry_replaces_stale_same_day_buy_no_at_current_bid_when_spread_is_wide() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)
    order = _resting_order(
        created_at=now - timedelta(seconds=181),
        price="0.22",
        repricing_count=0,
        rationale="buy_no_same_day_band_entry",
    )

    intent = planner.review_resting_entry(
        order=order,
        bucket=_bucket(best_bid="0.20", best_ask="0.30"),
        fair_value=_fair_value(entry_target="0.28"),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            buy_no_min_entry_price=Decimal("0.30"),
            buy_no_max_entry_price=Decimal("0.95"),
        ),
        now=now,
    )

    assert intent.action is ExecutionIntentAction.REPLACE
    assert intent.price == Decimal("0.20")
    assert intent.size == Decimal("50")
    assert intent.maker_only is True
    assert intent.reason == "quote_age_exceeded"


def test_review_resting_entry_cancels_ordinary_buy_no_above_entry_cap() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)
    order = _resting_order(
        created_at=now - timedelta(seconds=181),
        price="0.20",
        repricing_count=0,
        rationale="buy_no_same_day_band_entry",
    )

    intent = planner.review_resting_entry(
        order=order,
        bucket=_bucket(best_bid="0.20", best_ask="0.96"),
        fair_value=_fair_value(entry_target="0.28"),
        execution=TemperatureExecutionConfig(buy_no=True, buy_no_max_entry_price=Decimal("0.95")),
        now=now,
    )

    assert intent.action is ExecutionIntentAction.CANCEL
    assert intent.reason == "buy_no_entry_price_exceeded"


def test_review_resting_entry_cancels_buy_no_below_entry_floor() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)
    order = _resting_order(
        created_at=now - timedelta(seconds=181),
        price="0.62",
        repricing_count=0,
        rationale="buy_no_same_day_band_entry",
    )

    intent = planner.review_resting_entry(
        order=order,
        bucket=_bucket(best_bid="0.20", best_ask="0.30"),
        fair_value=_fair_value(entry_target="0.28"),
        execution=TemperatureExecutionConfig(
            buy_no=True,
            buy_no_min_entry_price=Decimal("0.60"),
            buy_no_max_entry_price=Decimal("0.95"),
        ),
        now=now,
    )

    assert intent.action is ExecutionIntentAction.CANCEL
    assert intent.reason == "buy_no_entry_price_below_floor"


def test_review_resting_entry_reprices_breakout_buy_no() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)
    order = _resting_order(
        created_at=now - timedelta(seconds=181),
        price="0.20",
        repricing_count=0,
        rationale="buy_no_same_day_breakout_entry",
    )

    intent = planner.review_resting_entry(
        order=order,
        bucket=_bucket(best_bid="0.20", best_ask="0.30"),
        fair_value=_fair_value(entry_target="0.28"),
        execution=TemperatureExecutionConfig(buy_no_min_entry_price=Decimal("0.60")),
        now=now,
    )

    assert intent.action is ExecutionIntentAction.REPLACE
    assert intent.price == Decimal("0.21")
    assert intent.size == Decimal("50")


def test_review_resting_entry_holds_or_cancels_on_boundary_conditions() -> None:
    planner = TemperatureExecutionPlanner()
    now = datetime.now(UTC)
    young_order = _resting_order(created_at=now - timedelta(seconds=30))
    stale_order = _resting_order(created_at=now - timedelta(seconds=901), price="0.24")

    hold_intent = planner.review_resting_entry(
        order=young_order,
        bucket=_bucket(best_bid="0.20", best_ask="0.30"),
        fair_value=_fair_value(entry_target="0.28"),
        execution=TemperatureExecutionConfig(),
        now=now,
    )
    cancel_intent = planner.review_resting_entry(
        order=stale_order,
        bucket=_bucket(best_bid="0.20", best_ask="0.30"),
        fair_value=_fair_value(entry_target="0.23", ev_net_entry="-0.01"),
        execution=TemperatureExecutionConfig(),
        now=now,
    )

    assert hold_intent.action is ExecutionIntentAction.HOLD
    assert hold_intent.reason == "min_quote_lifetime_not_reached"
    assert cancel_intent.action is ExecutionIntentAction.CANCEL
    assert cancel_intent.reason == "quote_age_exceeded"
