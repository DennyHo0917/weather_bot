from datetime import UTC, datetime, timedelta
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.models import (
    DecisionLogRecord,
    FillJournalRecord,
    OrderJournalRecord,
    PreBreakoutPaperJournalRecord,
    PortfolioPerformanceSnapshot,
    PortfolioPositionPerformanceRecord,
    PortfolioReconciliationSnapshot,
    PositionSizeMismatch,
    ResolutionJournalRecord,
    TemperatureSameDayNoAnchorState,
    TemperatureOrder,
    YesBandPaperJournalRecord,
)
from pm_path_arb.temperature.persistence import (
    FileDecisionLogStore,
    FileExecutionJournalStore,
    FileTemperatureRunStateStore,
)
from pm_path_arb.temperature.types import (
    PreBreakoutPaperState,
    ResolutionState,
    TemperatureEntrySource,
    TemperatureOrderState,
    YesBandPaperState,
)


def test_file_decision_log_store_round_trips_records(tmp_path) -> None:
    store = FileDecisionLogStore(tmp_path / "decision.jsonl")
    record = DecisionLogRecord(
        run_id="run-1",
        entity_type="candidate",
        entity_id="cand-1",
        city_key="london",
        token_id="token-1",
        decision_type="candidate_priced",
        inputs_hash="abc123",
        decision_payload={
            "inputs": {"price": "0.21"},
            "outputs": {"ev": "0.08"},
            "reasons": ["positive_ev"],
            "state_before": {"state": "priced"},
            "state_after": {"state": "risk_approved"},
        },
        created_at=datetime.now(UTC),
    )

    store.append(record)
    loaded = store.load_all()

    assert loaded == [record]


def test_file_execution_journal_store_round_trips_records(tmp_path) -> None:
    store = FileExecutionJournalStore(tmp_path / "journals")
    now = datetime.now(UTC)
    order_record = OrderJournalRecord(
        journal_id="order-1:1",
        order_id="order-1",
        token_id="token-1",
        side=Side.BUY,
        status=TemperatureOrderState.RESTING,
        price=Decimal("0.21"),
        original_size=Decimal("10"),
        open_size=Decimal("10"),
        created_at=now,
    )
    fill_record = FillJournalRecord(
        fill_id="fill-1",
        order_id="order-1",
        token_id="token-1",
        side=Side.BUY,
        position_id="pos:token-1",
        fill_role="entry",
        price=Decimal("0.21"),
        size=Decimal("10"),
        remaining_order_size=Decimal("0"),
        resulting_position_size=Decimal("10"),
        created_at=now,
    )
    reconciliation = PortfolioReconciliationSnapshot(
        snapshot_id="recon-1",
        healthy=False,
        internal_open_order_ids=["order-1"],
        observed_open_order_ids=[],
        missing_order_ids=["order-1"],
        internal_position_sizes_by_token={"token-1": Decimal("10")},
        observed_position_sizes_by_token={"token-1": Decimal("8")},
        position_size_mismatches=[
            PositionSizeMismatch(
                token_id="token-1",
                internal_size=Decimal("10"),
                observed_size=Decimal("8"),
            )
        ],
        actions=["pause_trading"],
        created_at=now,
    )
    performance = PortfolioPerformanceSnapshot(
        snapshot_id="portfolio-1",
        funder_address="0xabc",
        api_credentials_loaded=True,
        total_value_usd=Decimal("123.45"),
        current_position_count=1,
        closed_position_count=1,
        open_order_count=1,
        observed_open_order_count=1,
        reconciliation_healthy=False,
        reconciliation_actions=["pause_trading"],
        current_market_value_usd=Decimal("80"),
        closed_market_value_usd=Decimal("10"),
        current_cash_pnl_usd=Decimal("5"),
        current_realized_pnl_usd=Decimal("2"),
        closed_realized_pnl_usd=Decimal("4"),
        current_positions=[
            PortfolioPositionPerformanceRecord(
                portfolio_bucket="current",
                token_id="token-1",
                size=Decimal("10"),
                current_value=Decimal("80"),
                cash_pnl=Decimal("5"),
            )
        ],
        closed_positions=[
            PortfolioPositionPerformanceRecord(
                portfolio_bucket="closed",
                token_id="token-2",
                size=Decimal("0"),
                realized_pnl=Decimal("4"),
            )
        ],
        generated_at=now,
    )
    resolution = ResolutionJournalRecord(
        journal_id="resolution-1",
        source="official_observation",
        token_id="token-1",
        position_id="pos:token-1",
        market_event_id="event-1",
        event_id="evt-1",
        event_slug="event-1",
        city_key="london",
        target_date=now.date(),
        outcome="won",
        resolution_state=ResolutionState.RESOLVED_YES,
        payout_per_share=Decimal("1"),
        observation_id="obs-1",
        observed_high_bucket=21,
        reference_unit="C",
        payload={"source_name": "wunderground.com"},
        created_at=now,
    )
    pre_breakout_paper = PreBreakoutPaperJournalRecord(
        journal_id="pre-breakout-paper:event-1:no-token-1:taker:opened",
        paper_id="pre-breakout-paper:event-1:no-token-1:taker",
        state=PreBreakoutPaperState.OPENED,
        channel="taker",
        market_event_id="event-1",
        event_id="evt-1",
        event_slug="event-1",
        city_key="london",
        target_date=now.date(),
        forecast_snapshot_id="forecast-1",
        observed_high_bucket=21,
        breakout_threshold_bucket=22,
        breakout_probability=Decimal("0.75"),
        target_bucket_label="21C",
        target_bucket_lower=21,
        target_bucket_upper=21,
        no_token_id="no-token-1",
        entry_price=Decimal("0.50"),
        fee_cost=Decimal("0.01"),
        ev_net_entry=Decimal("0.2325"),
        opened_at=now,
        created_at=now,
    )
    yes_band_paper = YesBandPaperJournalRecord(
        journal_id="yes-band-paper:event-1:35:abc:opened",
        paper_id="yes-band-paper:event-1:35:abc",
        state=YesBandPaperState.OPENED,
        market_event_id="event-1",
        event_id="evt-1",
        event_slug="event-1",
        city_key="london",
        target_date=now.date(),
        forecast_snapshot_id="forecast-1",
        protected_anchor_bucket=35,
        band_lower=34,
        band_upper=36,
        bucket_token_ids=["yes-token-34", "yes-token-35", "yes-token-36"],
        bucket_labels=["34C", "35C", "36C"],
        yes_asks=[Decimal("0.05"), Decimal("0.05"), Decimal("0.05")],
        yes_ask_sizes=[Decimal("20"), Decimal("20"), Decimal("20")],
        entry_price=Decimal("0.15"),
        basket_cost=Decimal("0.15"),
        fee_cost=Decimal("0.01"),
        in_band_probability=Decimal("0.60"),
        ev_net_entry=Decimal("0.44"),
        simulated_size=Decimal("20"),
        opened_at=now,
        created_at=now,
    )

    store.append_order_record(order_record)
    store.append_fill_record(fill_record)
    store.append_reconciliation_snapshot(reconciliation)
    store.append_performance_snapshot(performance)
    store.append_resolution_record(resolution)
    store.append_pre_breakout_paper_record(pre_breakout_paper)
    store.append_yes_band_paper_record(yes_band_paper)

    assert store.load_order_records() == [order_record]
    assert store.load_fill_records() == [fill_record]
    assert store.load_reconciliation_snapshots() == [reconciliation]
    assert store.load_performance_snapshots() == [performance]
    assert store.load_resolution_records() == [resolution]
    assert store.load_pre_breakout_paper_records() == [pre_breakout_paper]
    assert store.load_latest_pre_breakout_paper_records() == {
        pre_breakout_paper.paper_id: pre_breakout_paper
    }
    assert store.load_yes_band_paper_records() == [yes_band_paper]
    assert store.load_latest_yes_band_paper_records() == {
        yes_band_paper.paper_id: yes_band_paper
    }


def test_file_execution_journal_store_generates_distinct_journal_ids_per_transition(tmp_path) -> None:
    store = FileExecutionJournalStore(tmp_path / "journals")
    now = datetime.now(UTC)
    base_order = TemperatureOrder(
        order_id="order-1",
        token_id="token-1",
        side=Side.BUY,
        status=TemperatureOrderState.RESTING,
        candidate_id="cand-1",
        price=Decimal("0.21"),
        original_size=Decimal("10"),
        open_size=Decimal("10"),
        created_at=now,
        updated_at=now,
    )

    submitting_record = store.append_order_transition(
        order=base_order.model_copy(update={"status": TemperatureOrderState.SUBMITTING}),
        transition=StateTransitionRecord(
            entity_type="temperature_order",
            entity_id="order-1",
            from_state="planned",
            to_state="submitting",
            trigger="submit",
            ts_utc=now,
        ),
        recorded_at=now,
    )
    resting_record = store.append_order_transition(
        order=base_order,
        transition=StateTransitionRecord(
            entity_type="temperature_order",
            entity_id="order-1",
            from_state="submitting",
            to_state="resting",
            trigger="acknowledge_resting",
            ts_utc=now,
        ),
        recorded_at=now,
    )

    assert submitting_record.journal_id != resting_record.journal_id
    assert [record.journal_id for record in store.load_order_records()] == [
        submitting_record.journal_id,
        resting_record.journal_id,
    ]


def test_file_execution_journal_store_loads_latest_order_identity_by_order_id(tmp_path) -> None:
    store = FileExecutionJournalStore(tmp_path / "journals")
    created_at = datetime.now(UTC)
    base_order = TemperatureOrder(
        order_id="order-1",
        token_id="token-1",
        side=Side.BUY,
        status=TemperatureOrderState.RESTING,
        candidate_id="cand-1",
        price=Decimal("0.21"),
        original_size=Decimal("10"),
        open_size=Decimal("10"),
        created_at=created_at,
        updated_at=created_at,
    )

    store.append_order_transition(
        order=base_order,
        recorded_at=created_at,
    )
    store.append_order_transition(
        order=base_order.model_copy(
            update={
                "pricing_id": "pricing-2",
                "entry_source": TemperatureEntrySource.BREAKOUT,
                "repricing_count": 2,
            }
        ),
        recorded_at=created_at + timedelta(microseconds=1),
    )

    latest = store.load_latest_order_records()

    assert latest["order-1"].pricing_id == "pricing-2"
    assert latest["order-1"].entry_source is TemperatureEntrySource.BREAKOUT
    assert latest["order-1"].repricing_count == 2


def test_file_temperature_run_state_store_round_trips_same_day_anchor_states(tmp_path) -> None:
    store = FileTemperatureRunStateStore(tmp_path / "state")
    now = datetime.now(UTC)
    anchor_state = TemperatureSameDayNoAnchorState(
        market_event_id="event-1",
        city_key="seoul",
        timezone="Asia/Seoul",
        target_date=now.date(),
        reference_unit="C",
        protected_predicted_buckets=(18, 19),
        anchored_at=now,
        source_name="wunderground.com",
        source_url="https://www.wunderground.com/history/daily/kr/seoul/RKSS",
        forecast_id="official-1",
        last_seen_predicted_bucket=18,
        last_seen_at=now,
    )

    store.save_same_day_no_anchor_states({"event-1": anchor_state})

    assert store.load_same_day_no_anchor_states() == {"event-1": anchor_state}


def test_file_temperature_run_state_store_round_trips_live_maintenance_state(tmp_path) -> None:
    store = FileTemperatureRunStateStore(tmp_path / "state")
    payload = {
        "last_forecast_cycle_at": "2026-04-05T06:00:00+00:00",
        "cycle_inputs": [{"event": {"market_event_id": "event-1"}}],
    }

    store.save_live_maintenance_state(payload)

    assert store.load_live_maintenance_state() == payload
