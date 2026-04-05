from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from pm_path_arb.common.errors import IllegalStateTransitionError
from pm_path_arb.common.types import Side
from pm_path_arb.state_machines.temperature_sm import (
    CandidateStateMachine,
    ForecastStateMachine,
    PositionStateMachine,
    ResolutionStateMachine,
    TemperatureMarketStateMachine,
    TemperatureOrderStateMachine,
    TemperatureRunStateMachine,
)
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureMarketEvent,
    TemperatureOrder,
    TemperatureRun,
    TradeCandidate,
)
from pm_path_arb.temperature.models.positions import PositionThesis
from pm_path_arb.temperature.types import (
    CandidateState,
    ForecastLifecycleState,
    PositionState,
    ResolutionState,
    TemperatureBucketShape,
    TemperatureMarketState,
    TemperatureMetric,
    TemperatureOrderState,
    TemperatureRunState,
    TemperatureRuntimeMode,
)


def test_temperature_run_state_machine_transitions_to_ready() -> None:
    run = TemperatureRun(
        run_id="run-1",
        mode=TemperatureRuntimeMode.PAPER,
        status=TemperatureRunState.BOOTSTRAPPING,
        started_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    transitioned, record = TemperatureRunStateMachine().transition(
        run,
        TemperatureRunState.READY,
        "bootstrap_complete",
    )

    assert transitioned.status is TemperatureRunState.READY
    assert record.to_state == TemperatureRunState.READY.value


def test_temperature_market_state_machine_rejects_illegal_transition() -> None:
    event = TemperatureMarketEvent(
        market_event_id="market-event-1",
        city_key="shanghai",
        display_name="Shanghai",
        timezone="Asia/Shanghai",
        target_date=date(2026, 4, 1),
        event_id="evt-1",
        event_slug="shanghai-high-apr-1",
        metric=TemperatureMetric.DAILY_HIGH,
        state=TemperatureMarketState.DISCOVERED,
        resolution_source=ResolutionSource(
            source_name="official_station",
            timezone="Asia/Shanghai",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-1",
                token_id="token-1",
                condition_id="condition-1",
                raw_label="28C or higher",
                bucket_label="28C or higher",
                bucket_shape=TemperatureBucketShape.OPEN_HIGH,
                lower_bound_c=Decimal("28"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )

    with pytest.raises(IllegalStateTransitionError):
        TemperatureMarketStateMachine().transition(
            event,
            TemperatureMarketState.TRADABLE,
            "skip_normalization",
        )


def test_forecast_state_machine_marks_snapshot_stale() -> None:
    snapshot = ForecastSnapshot(
        forecast_snapshot_id="forecast-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        built_at=datetime.now(UTC),
        freshness_ok=True,
        provider_disagreement_score=Decimal("1.2"),
        lifecycle_state=ForecastLifecycleState.ENSEMBLED,
    )

    transitioned, _ = ForecastStateMachine().transition(
        snapshot,
        ForecastLifecycleState.STALE,
        "staleness_breach",
    )

    assert transitioned.lifecycle_state is ForecastLifecycleState.STALE


def test_candidate_state_machine_allows_execution_plan() -> None:
    candidate = TradeCandidate(
        candidate_id="cand-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        token_id="token-1",
        fair_value=Decimal("0.40"),
        market_price=Decimal("0.30"),
        edge=Decimal("0.10"),
        ev_net=Decimal("0.07"),
        forecast_snapshot_id="forecast-1",
        state=CandidateState.RISK_APPROVED,
        decision_reason="positive_ev",
    )

    transitioned, _ = CandidateStateMachine().transition(
        candidate,
        CandidateState.EXECUTION_PLANNED,
        "quote_built",
    )

    assert transitioned.state is CandidateState.EXECUTION_PLANNED


def test_temperature_order_state_machine_reconciles_ambiguous_submission() -> None:
    order = TemperatureOrder(
        order_id="order-1",
        token_id="token-1",
        side=Side.BUY,
        status=TemperatureOrderState.ERROR_PENDING_RECONCILE,
        candidate_id="cand-1",
        price=Decimal("0.29"),
        original_size=Decimal("5"),
        open_size=Decimal("5"),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    transitioned, _ = TemperatureOrderStateMachine().transition(
        order,
        TemperatureOrderState.RESTING,
        "reconciled_live_order",
    )

    assert transitioned.status is TemperatureOrderState.RESTING


def test_position_and_resolution_state_machines_progress_to_terminal_states() -> None:
    position = PositionThesis(
        position_id="pos-1",
        token_id="token-1",
        status=PositionState.REDUCING,
        resolution_state=ResolutionState.RESOLVED_YES,
        entry_fair_value=Decimal("0.42"),
        latest_fair_value=Decimal("0.39"),
        entry_distribution_id="dist-1",
        latest_distribution_id="dist-2",
        entry_price=Decimal("0.28"),
        open_size=Decimal("4"),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    closed, _ = PositionStateMachine().transition(position, PositionState.CLOSED, "exit_fill")
    redeemed, _ = ResolutionStateMachine().transition(
        position,
        ResolutionState.REDEEM_PENDING,
        "awaiting_redeem",
    )

    assert closed.status is PositionState.CLOSED
    assert redeemed.resolution_state is ResolutionState.REDEEM_PENDING


def test_position_state_machine_allows_reducing_to_orphaned_for_reconciliation() -> None:
    position = PositionThesis(
        position_id="pos-reconcile",
        token_id="token-1",
        status=PositionState.REDUCING,
        entry_fair_value=Decimal("0.42"),
        latest_fair_value=Decimal("0.39"),
        entry_distribution_id="dist-1",
        latest_distribution_id="dist-2",
        entry_price=Decimal("0.28"),
        open_size=Decimal("4"),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    transitioned, _ = PositionStateMachine().transition(
        position,
        PositionState.ORPHANED_NEEDS_RECONCILE,
        "reconciliation_mismatch",
    )

    assert transitioned.status is PositionState.ORPHANED_NEEDS_RECONCILE
