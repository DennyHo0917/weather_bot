from datetime import UTC, datetime, timedelta
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.domain.entities.live_portfolio import LivePortfolioSnapshot, LivePositionSnapshot
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import FillJournalRecord, PositionThesis, TemperatureOrder
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.portfolio import (
    TemperatureLivePortfolioObserver,
    TemperatureLivePortfolioReconciliationService,
)
from pm_path_arb.temperature.types import PositionState, TemperatureEntrySource, TemperatureOrderState


class _FakePortfolioService:
    def __init__(self, snapshot: LivePortfolioSnapshot) -> None:
        self._snapshot = snapshot

    def snapshot(self, **kwargs) -> LivePortfolioSnapshot:
        return self._snapshot


def _append_persisted_mixed_source_position_history(
    journal_store: FileExecutionJournalStore,
    *,
    token_id: str,
    now: datetime,
) -> None:
    breakout_order = TemperatureOrder(
        order_id="breakout-1",
        token_id=token_id,
        side=Side.BUY,
        status=TemperatureOrderState.FILLED,
        candidate_id="cand-breakout-1",
        rationale="buy_no_same_day_new_high_breakout_entry",
        entry_source=TemperatureEntrySource.BREAKOUT,
        price=Decimal("0.80"),
        original_size=Decimal("80"),
        open_size=Decimal("0"),
        created_at=now,
        updated_at=now,
    )
    ordinary_order = TemperatureOrder(
        order_id="ordinary-1",
        token_id=token_id,
        side=Side.BUY,
        status=TemperatureOrderState.FILLED,
        candidate_id="cand-ordinary-1",
        rationale="buy_no_same_day_band_entry",
        entry_source=TemperatureEntrySource.ORDINARY,
        price=Decimal("0.70"),
        original_size=Decimal("40"),
        open_size=Decimal("0"),
        created_at=now,
        updated_at=now,
    )
    journal_store.append_order_transition(order=breakout_order, recorded_at=now)
    journal_store.append_order_transition(order=ordinary_order, recorded_at=now)
    journal_store.append_fill_record(
        FillJournalRecord(
            fill_id="fill-breakout-1",
            order_id="breakout-1",
            token_id=token_id,
            side=Side.BUY,
            position_id=f"pos:{token_id}",
            fill_role="entry",
            price=Decimal("0.80"),
            size=Decimal("80"),
            resulting_position_size=Decimal("80"),
            created_at=now,
        )
    )
    journal_store.append_fill_record(
        FillJournalRecord(
            fill_id="fill-ordinary-1",
            order_id="ordinary-1",
            token_id=token_id,
            side=Side.BUY,
            position_id=f"pos:{token_id}",
            fill_role="entry",
            price=Decimal("0.70"),
            size=Decimal("40"),
            resulting_position_size=Decimal("120"),
            created_at=now + timedelta(seconds=1),
        )
    )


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
            {"id": "exchange-1", "asset_id": "token-1", "size": "5", "price": "0.21", "side": "BUY"},
            {"id": "exchange-2", "asset_id": "token-2", "size": "4", "price": "0.18", "side": "BUY"},
        ],
        generated_at=now,
    )

    observed = observer.observe(
        snapshot=snapshot,
        tracked_token_ids={"token-1"},
    )

    assert observed.open_order_ids == ["exchange-1"]
    assert observed.open_orders[0].token_id == "token-1"
    assert observed.open_orders[0].open_size == Decimal("5")
    assert observed.position_sizes_by_token == {"token-1": Decimal("3")}


def test_temperature_live_portfolio_observer_derives_remaining_open_size_from_matched_amount() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    observer = TemperatureLivePortfolioObserver()
    snapshot = LivePortfolioSnapshot(
        funder_address="0xabc",
        api_credentials_loaded=True,
        current_positions=[],
        closed_positions=[],
        recent_activity=[],
        open_orders=[
            {
                "id": "exchange-1",
                "asset_id": "token-1",
                "original_size": "50",
                "size_matched": "12.5",
                "price": "0.94",
                "side": "BUY",
            }
        ],
        generated_at=now,
    )

    observed = observer.observe(
        snapshot=snapshot,
        tracked_token_ids={"token-1"},
    )

    assert observed.open_orders[0].open_size == Decimal("37.5")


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
    performance_snapshots = journal_store.load_performance_snapshots()
    assert performance_snapshots[0].current_position_count == 0
    assert performance_snapshots[0].open_order_count == 1


def test_temperature_live_reconciliation_claims_observed_order_and_backfills_partial_fill(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("10"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[
                    {
                        "id": "exchange-1",
                        "asset_id": "token-1",
                        "side": "BUY",
                        "price": "0.21",
                        "size": "5",
                    }
                ],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )
    ledger = PaperExecutionLedger(
        open_orders={
            "internal-1": TemperatureOrder(
                order_id="internal-1",
                token_id="token-1",
                side=Side.BUY,
                status=TemperatureOrderState.ERROR_PENDING_RECONCILE,
                candidate_id="cand-1",
                price=Decimal("0.21"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
    )

    restored_order = result.ledger.open_orders["exchange-1"]
    assert restored_order.status is TemperatureOrderState.RESTING
    assert restored_order.open_size == Decimal("5")
    assert result.ledger.positions["token-1"].open_size == Decimal("10")
    assert result.reconciliation.snapshot.healthy is True

    fill_records = journal_store.load_fill_records()
    assert fill_records[0].order_id == "exchange-1"
    assert fill_records[0].size == Decimal("10")


def test_temperature_live_reconciliation_backfills_position_only_and_cancels_unobserved_residual(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("10"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )
    ledger = PaperExecutionLedger(
        open_orders={
            "internal-1": TemperatureOrder(
                order_id="internal-1",
                token_id="token-1",
                side=Side.BUY,
                status=TemperatureOrderState.ERROR_PENDING_RECONCILE,
                candidate_id="cand-1",
                price=Decimal("0.21"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
    )

    assert result.ledger.open_orders["internal-1"].status is TemperatureOrderState.CANCELED
    assert result.ledger.open_orders["internal-1"].open_size == Decimal("5")
    assert result.ledger.positions["token-1"].open_size == Decimal("10")
    assert result.reconciliation.snapshot.healthy is True

    order_records = journal_store.load_order_records()
    assert [record.trigger for record in order_records] == [
        "reconciled_live_order",
        "partial_fill",
        "request_cancel",
        "confirm_canceled",
    ]
    fill_records = journal_store.load_fill_records()
    assert fill_records[0].size == Decimal("10")
    assert fill_records[0].remaining_order_size == Decimal("5")


def test_temperature_live_reconciliation_backfills_resting_order_partial_fill_from_observed_order(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("10"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[
                    {
                        "id": "exchange-1",
                        "asset_id": "token-1",
                        "side": "BUY",
                        "price": "0.21",
                        "size": "5",
                    }
                ],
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
                status=TemperatureOrderState.RESTING,
                candidate_id="cand-1",
                price=Decimal("0.21"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
    )

    restored_order = result.ledger.open_orders["exchange-1"]
    assert restored_order.status is TemperatureOrderState.RESTING
    assert restored_order.open_size == Decimal("5")
    assert result.ledger.positions["token-1"].open_size == Decimal("10")
    assert result.reconciliation.snapshot.healthy is True

    fill_records = journal_store.load_fill_records()
    assert fill_records[0].order_id == "exchange-1"
    assert fill_records[0].size == Decimal("10")
    assert fill_records[0].remaining_order_size == Decimal("5")


def test_temperature_live_reconciliation_backfills_partial_fill_from_matched_open_order_fields(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("12.5"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[
                    {
                        "id": "exchange-1",
                        "asset_id": "token-1",
                        "side": "BUY",
                        "price": "0.94",
                        "original_size": "50",
                        "size_matched": "12.5",
                    }
                ],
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
                status=TemperatureOrderState.RESTING,
                candidate_id="cand-1",
                price=Decimal("0.94"),
                original_size=Decimal("50"),
                open_size=Decimal("50"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
    )

    restored_order = result.ledger.open_orders["exchange-1"]
    assert restored_order.status is TemperatureOrderState.RESTING
    assert restored_order.open_size == Decimal("37.5")
    assert result.ledger.positions["token-1"].open_size == Decimal("12.5")

    fill_records = journal_store.load_fill_records()
    assert fill_records[0].order_id == "exchange-1"
    assert fill_records[0].size == Decimal("12.5")
    assert fill_records[0].remaining_order_size == Decimal("37.5")


def test_temperature_live_reconciliation_backfills_resting_order_fill_from_observed_position(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("15"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[],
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
                status=TemperatureOrderState.RESTING,
                candidate_id="cand-1",
                price=Decimal("0.21"),
                original_size=Decimal("15"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
    )

    restored_order = result.ledger.open_orders["exchange-1"]
    assert restored_order.status is TemperatureOrderState.FILLED
    assert restored_order.open_size == Decimal("0")
    assert result.ledger.positions["token-1"].open_size == Decimal("15")
    assert result.reconciliation.snapshot.healthy is True

    order_records = journal_store.load_order_records()
    assert [record.trigger for record in order_records] == ["fill_complete"]
    fill_records = journal_store.load_fill_records()
    assert fill_records[0].order_id == "exchange-1"
    assert fill_records[0].size == Decimal("15")
    assert fill_records[0].remaining_order_size == Decimal("0")


def test_temperature_live_reconciliation_confirms_canceled_pending_exit_and_reopens_position(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("10"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )
    ledger = PaperExecutionLedger(
        open_orders={
            "pos:token-1:exit": TemperatureOrder(
                order_id="pos:token-1:exit",
                token_id="token-1",
                side=Side.SELL,
                status=TemperatureOrderState.CANCEL_PENDING,
                position_id="pos:token-1",
                price=Decimal("0.59"),
                original_size=Decimal("10"),
                open_size=Decimal("10"),
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "token-1": PositionThesis(
                position_id="pos:token-1",
                token_id="token-1",
                status=PositionState.REDUCING,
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
        },
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
    )

    assert result.ledger.open_orders["pos:token-1:exit"].status is TemperatureOrderState.CANCELED
    assert result.ledger.positions["token-1"].status is PositionState.OPEN
    assert result.ledger.positions["token-1"].open_size == Decimal("10")
    assert result.reconciliation.snapshot.healthy is True

    order_records = journal_store.load_order_records()
    assert [record.trigger for record in order_records] == ["confirm_canceled"]


def test_temperature_live_reconciliation_backfills_resting_exit_fill_from_observed_position(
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
                open_orders=[],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )
    ledger = PaperExecutionLedger(
        open_orders={
            "pos:token-1:exit": TemperatureOrder(
                order_id="pos:token-1:exit",
                token_id="token-1",
                side=Side.SELL,
                status=TemperatureOrderState.RESTING,
                position_id="pos:token-1",
                price=Decimal("0.59"),
                original_size=Decimal("10"),
                open_size=Decimal("10"),
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "token-1": PositionThesis(
                position_id="pos:token-1",
                token_id="token-1",
                status=PositionState.REDUCING,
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
        },
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
    )

    assert result.ledger.open_orders["pos:token-1:exit"].status is TemperatureOrderState.FILLED
    assert result.ledger.open_orders["pos:token-1:exit"].open_size == Decimal("0")
    assert result.ledger.positions == {}
    assert result.reconciliation.snapshot.healthy is True

    fill_records = journal_store.load_fill_records()
    assert fill_records[0].fill_role == "exit"
    assert fill_records[0].size == Decimal("10")
    assert fill_records[0].remaining_order_size == Decimal("0")


def test_temperature_live_reconciliation_backfills_exit_fill_from_matched_open_order_without_overfill(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("50"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[
                    {
                        "id": "pos:token-1:exit",
                        "asset_id": "token-1",
                        "side": "SELL",
                        "price": "0.59",
                        "size": "40",
                    }
                ],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )
    ledger = PaperExecutionLedger(
        open_orders={
            "pos:token-1:exit": TemperatureOrder(
                order_id="pos:token-1:exit",
                token_id="token-1",
                side=Side.SELL,
                status=TemperatureOrderState.RESTING,
                position_id="pos:token-1",
                price=Decimal("0.59"),
                original_size=Decimal("100"),
                open_size=Decimal("100"),
                created_at=now,
                updated_at=now,
            )
        },
        positions={
            "token-1": PositionThesis(
                position_id="pos:token-1",
                token_id="token-1",
                status=PositionState.REDUCING,
                entry_fair_value=Decimal("0.40"),
                latest_fair_value=Decimal("0.42"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-latest",
                entry_price=Decimal("0.21"),
                current_price=Decimal("0.23"),
                open_size=Decimal("100"),
                created_at=now,
                updated_at=now,
            )
        },
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
    )

    restored_order = result.ledger.open_orders["pos:token-1:exit"]
    assert restored_order.status is TemperatureOrderState.RESTING
    assert restored_order.open_size == Decimal("40")
    assert result.ledger.positions["token-1"].open_size == Decimal("50")
    assert result.ledger.positions["token-1"].status is PositionState.REDUCING
    assert result.reconciliation.snapshot.healthy is True

    fill_records = journal_store.load_fill_records()
    assert fill_records[0].fill_role == "exit"
    assert fill_records[0].size == Decimal("50")
    assert fill_records[0].remaining_order_size == Decimal("40")


def test_temperature_live_reconciliation_synthesizes_missing_observed_position() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("45"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[],
                generated_at=now,
            )
        ),
    )

    result = service.reconcile(
        ledger=PaperExecutionLedger(),
        now=now,
        tracked_token_ids={"token-1"},
    )

    assert result.ledger.positions["token-1"].open_size == Decimal("45")
    assert result.ledger.positions["token-1"].status is PositionState.ORPHANED_NEEDS_RECONCILE


def test_temperature_live_reconciliation_synthesizes_missing_observed_open_order() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[],
                closed_positions=[],
                recent_activity=[],
                open_orders=[
                    {
                        "id": "exchange-1",
                        "asset_id": "token-1",
                        "side": "BUY",
                        "price": "0.85",
                        "size": "15",
                    }
                ],
                generated_at=now,
            )
        ),
    )

    result = service.reconcile(
        ledger=PaperExecutionLedger(),
        now=now,
        tracked_token_ids={"token-1"},
    )

    synthesized = result.ledger.open_orders["exchange-1"]
    assert synthesized.token_id == "token-1"
    assert synthesized.open_size == Decimal("15")
    assert synthesized.status is TemperatureOrderState.RESTING


def test_temperature_live_reconciliation_restores_persisted_breakout_identity_for_observed_open_order(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 15, tzinfo=UTC)
    created_at = now - timedelta(minutes=15)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    journal_store.append_order_transition(
        order=TemperatureOrder(
            order_id="exchange-1",
            token_id="token-1",
            side=Side.BUY,
            status=TemperatureOrderState.RESTING,
            candidate_id="cand-breakout-1",
            pricing_id="pricing-breakout-1",
            rationale="buy_no_same_day_new_high_breakout_entry",
            entry_source=TemperatureEntrySource.BREAKOUT,
            price=Decimal("0.85"),
            original_size=Decimal("15"),
            open_size=Decimal("15"),
            repricing_count=2,
            created_at=created_at,
            updated_at=created_at,
        ),
        recorded_at=created_at,
    )
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[],
                closed_positions=[],
                recent_activity=[],
                open_orders=[
                    {
                        "id": "exchange-1",
                        "asset_id": "token-1",
                        "side": "BUY",
                        "price": "0.85",
                        "size": "10",
                    }
                ],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )

    result = service.reconcile(
        ledger=PaperExecutionLedger(),
        now=now,
        tracked_token_ids={"token-1"},
    )

    restored = result.ledger.open_orders["exchange-1"]
    assert restored.candidate_id == "cand-breakout-1"
    assert restored.pricing_id == "pricing-breakout-1"
    assert restored.rationale == "buy_no_same_day_new_high_breakout_entry"
    assert restored.entry_source is TemperatureEntrySource.BREAKOUT
    assert restored.original_size == Decimal("15")
    assert restored.open_size == Decimal("10")
    assert restored.repricing_count == 2
    assert restored.created_at == created_at


def test_temperature_live_reconciliation_restores_persisted_source_sizes_for_orphaned_position(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 15, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    _append_persisted_mixed_source_position_history(
        journal_store,
        token_id="token-1",
        now=now - timedelta(minutes=10),
    )
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("120"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )

    result = service.reconcile(
        ledger=PaperExecutionLedger(),
        now=now,
        tracked_token_ids={"token-1"},
    )

    restored = result.ledger.positions["token-1"]
    assert restored.status is PositionState.ORPHANED_NEEDS_RECONCILE
    assert restored.open_size == Decimal("120")
    assert restored.ordinary_open_size == Decimal("40")
    assert restored.breakout_open_size == Decimal("80")


def test_temperature_live_reconciliation_repairs_partial_source_sizes_from_persisted_fills(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 15, tzinfo=UTC)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    _append_persisted_mixed_source_position_history(
        journal_store,
        token_id="token-1",
        now=now - timedelta(minutes=10),
    )
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("120"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )
    ledger = PaperExecutionLedger(
        positions={
            "token-1": PositionThesis(
                position_id="pos:token-1",
                token_id="token-1",
                status=PositionState.OPEN,
                entry_fair_value=Decimal("0.80"),
                latest_fair_value=Decimal("0.80"),
                entry_distribution_id="dist-entry",
                latest_distribution_id="dist-entry",
                entry_price=Decimal("0.80"),
                current_price=Decimal("0.80"),
                open_size=Decimal("120"),
                breakout_open_size=Decimal("38.13"),
                created_at=now - timedelta(minutes=5),
                updated_at=now - timedelta(minutes=5),
            )
        }
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
        tracked_token_ids={"token-1"},
    )

    restored = result.ledger.positions["token-1"]
    assert restored.status is PositionState.OPEN
    assert restored.open_size == Decimal("120")
    assert restored.ordinary_open_size == Decimal("40")
    assert restored.breakout_open_size == Decimal("80")


def test_temperature_live_reconciliation_restores_persisted_exit_identity_for_observed_open_order(
    tmp_path,
) -> None:
    now = datetime(2026, 4, 1, 0, 15, tzinfo=UTC)
    created_at = now - timedelta(minutes=15)
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    journal_store.append_order_transition(
        order=TemperatureOrder(
            order_id="exit-1",
            token_id="token-1",
            side=Side.SELL,
            status=TemperatureOrderState.RESTING,
            position_id="pos:token-1",
            rationale="passive_exit",
            price=Decimal("0.59"),
            original_size=Decimal("8"),
            open_size=Decimal("8"),
            created_at=created_at,
            updated_at=created_at,
        ),
        recorded_at=created_at,
    )
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("8"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[
                    {
                        "id": "exit-1",
                        "asset_id": "token-1",
                        "side": "SELL",
                        "price": "0.59",
                        "size": "8",
                    }
                ],
                generated_at=now,
            )
        ),
        execution_journal_store=journal_store,
    )

    result = service.reconcile(
        ledger=PaperExecutionLedger(),
        now=now,
        tracked_token_ids={"token-1"},
    )

    restored = result.ledger.open_orders["exit-1"]
    assert restored.side is Side.SELL
    assert restored.position_id == "pos:token-1"
    assert restored.candidate_id is None
    assert restored.rationale == "passive_exit"
    assert restored.created_at == created_at


def test_temperature_live_reconciliation_updates_internal_position_size_to_observed() -> None:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    service = TemperatureLivePortfolioReconciliationService(
        portfolio_service=_FakePortfolioService(
            LivePortfolioSnapshot(
                funder_address="0xabc",
                api_credentials_loaded=True,
                current_positions=[LivePositionSnapshot(asset="token-1", size=Decimal("45"))],
                closed_positions=[],
                recent_activity=[],
                open_orders=[],
                generated_at=now,
            )
        ),
    )
    ledger = PaperExecutionLedger(
        positions={
            "token-1": PositionThesis(
                position_id="pos:token-1",
                token_id="token-1",
                status=PositionState.OPEN,
                entry_fair_value=Decimal("0.2"),
                latest_fair_value=Decimal("0.2"),
                entry_distribution_id="dist-1",
                latest_distribution_id="dist-1",
                entry_price=Decimal("0.2"),
                current_price=Decimal("0.2"),
                open_size=Decimal("15"),
                created_at=now,
                updated_at=now,
            )
        }
    )

    result = service.reconcile(
        ledger=ledger,
        now=now,
        tracked_token_ids={"token-1"},
    )

    assert result.ledger.positions["token-1"].open_size == Decimal("45")
    assert result.ledger.positions["token-1"].status is PositionState.ORPHANED_NEEDS_RECONCILE
