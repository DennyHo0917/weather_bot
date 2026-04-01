from datetime import UTC, datetime
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioSnapshot, LivePositionSnapshot
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import TemperatureOrder
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.portfolio import (
    TemperatureLivePortfolioObserver,
    TemperatureLivePortfolioReconciliationService,
)
from pm_path_arb.temperature.types import TemperatureOrderState


class _FakePortfolioService:
    def __init__(self, snapshot: LivePortfolioSnapshot) -> None:
        self._snapshot = snapshot

    def snapshot(self, **kwargs) -> LivePortfolioSnapshot:
        return self._snapshot


def test_temperature_live_portfolio_observer_filters_and_aggregates_positions() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    observer = TemperatureLivePortfolioObserver()
    snapshot = LivePortfolioSnapshot(
        funder_address="0xabc",
        api_credentials_loaded=True,
        current_positions=[
            LivePositionSnapshot(asset="token-1", size=Decimal("2")),
            LivePositionSnapshot(asset="token-1", size=Decimal("-1")),
            LivePositionSnapshot(asset="token-2", size=Decimal("4")),
        ],
        closed_positions=[],
        recent_activity=[],
        open_orders=[
            {"id": "exchange-1", "asset_id": "token-1"},
            {"id": "exchange-2", "asset_id": "token-2"},
        ],
        generated_at=now,
    )

    observed = observer.observe(
        snapshot=snapshot,
        tracked_token_ids={"token-1"},
    )

    assert observed.open_order_ids == ["exchange-1"]
    assert observed.position_sizes_by_token == {"token-1": Decimal("3")}


def test_temperature_live_reconciliation_restores_ambiguous_order_from_observed_open_order(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[],
                closed_positions=[],
                recent_activity=[],
                open_orders=[{"id": "exchange-1", "asset_id": "token-1"}],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )
    ledger = PaperExecutionLedger(
        open_orders={
            "exchange-1": TemperatureOrder(
                order_id="exchange-1",
                token_id="token-1",
                side=Side.BUY,
                status=TemperatureOrderState.ERROR_PENDING_RECONCILE,
                candidate_id="cand-1",
                price=Decimal("0.21"),
                original_size=Decimal("5"),
                open_size=Decimal("5"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
    )

    assert result.ledger.open_orders["exchange-1"].status is TemperatureOrderState.RESTING
    assert result.reconciliation.snapshot.healthy is True
    order_records = journal_store.load_order_records()
    assert order_records[0].trigger == "reconciled_live_order"
