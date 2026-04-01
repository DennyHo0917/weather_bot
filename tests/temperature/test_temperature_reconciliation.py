from datetime import UTC, datetime
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.temperature.models import ObservedPortfolioState, PositionThesis, TemperatureOrder
from pm_path_arb.temperature.portfolio import TemperaturePortfolioReconciliationService
from pm_path_arb.temperature.types import PositionState, ResolutionState, TemperatureOrderState


def _resting_order() -> TemperatureOrder:
    now = datetime.now(UTC)
    return TemperatureOrder(
        order_id="order-1",
        token_id="token-1",
        side=Side.BUY,
        status=TemperatureOrderState.RESTING,
        candidate_id="cand-1",
        pricing_id="pricing-1",
        rationale="risk_approved_entry",
        price=Decimal("0.21"),
        original_size=Decimal("10"),
        open_size=Decimal("10"),
        created_at=now,
        updated_at=now,
    )


def _position(status: PositionState = PositionState.OPEN, size: str = "10") -> PositionThesis:
    now = datetime.now(UTC)
    return PositionThesis(
        position_id="pos:token-1",
        token_id="token-1",
        status=status,
        resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
        entry_fair_value=Decimal("0.40"),
        latest_fair_value=Decimal("0.42"),
        entry_distribution_id="dist-1",
        latest_distribution_id="dist-2",
        entry_price=Decimal("0.21"),
        current_price=Decimal("0.23"),
        open_size=Decimal(size),
        created_at=now,
        updated_at=now,
    )


def test_reconciliation_is_healthy_when_internal_and_observed_match() -> None:
    service = TemperaturePortfolioReconciliationService()
    now = datetime.now(UTC)

    result = service.reconcile(
        internal_orders=[_resting_order()],
        internal_positions=[_position()],
        observed=ObservedPortfolioState(
            open_order_ids=["order-1"],
            position_sizes_by_token={"token-1": Decimal("10")},
            generated_at=now,
        ),
        now=now,
    )

    assert result.snapshot.healthy is True
    assert result.snapshot.actions == []
    assert result.positions[0].status is PositionState.OPEN


def test_reconciliation_marks_position_orphaned_on_size_mismatch() -> None:
    service = TemperaturePortfolioReconciliationService()
    now = datetime.now(UTC)

    result = service.reconcile(
        internal_orders=[_resting_order()],
        internal_positions=[_position()],
        observed=ObservedPortfolioState(
            open_order_ids=[],
            position_sizes_by_token={"token-1": Decimal("8")},
            generated_at=now,
        ),
        now=now,
    )

    assert result.snapshot.healthy is False
    assert "pause_trading" in result.snapshot.actions
    assert result.snapshot.missing_order_ids == ["order-1"]
    assert result.positions[0].status is PositionState.ORPHANED_NEEDS_RECONCILE


def test_reconciliation_reopens_orphaned_position_after_recovery() -> None:
    service = TemperaturePortfolioReconciliationService()
    now = datetime.now(UTC)

    result = service.reconcile(
        internal_orders=[],
        internal_positions=[_position(status=PositionState.ORPHANED_NEEDS_RECONCILE)],
        observed=ObservedPortfolioState(
            open_order_ids=[],
            position_sizes_by_token={"token-1": Decimal("10")},
            generated_at=now,
        ),
        now=now,
    )

    assert result.snapshot.healthy is True
    assert result.snapshot.reopened_position_ids == ["pos:token-1"]
    assert result.positions[0].status is PositionState.OPEN
