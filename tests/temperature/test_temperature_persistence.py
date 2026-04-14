from datetime import UTC, datetime, timedelta
from decimal import Decimal

from pm_path_arb.common.types import Side
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.models import (
    DecisionLogRecord,
    FillJournalRecord,
    OrderJournalRecord,
    PortfolioReconciliationSnapshot,
    PositionSizeMismatch,
    TemperatureNextDayNoAnchorState,
    TemperatureSameDayNoAnchorState,
    TemperatureOrder,
)
from pm_path_arb.temperature.persistence import (
    FileDecisionLogStore,
    FileExecutionJournalStore,
    FileTemperatureRunStateStore,
)
from pm_path_arb.temperature.types import TemperatureEntrySource, TemperatureOrderState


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

    store.append_order_record(order_record)
    store.append_fill_record(fill_record)
    store.append_reconciliation_snapshot(reconciliation)

    assert store.load_order_records() == [order_record]
    assert store.load_fill_records() == [fill_record]
    assert store.load_reconciliation_snapshots() == [reconciliation]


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


def test_file_temperature_run_state_store_round_trips_next_day_anchor_states(tmp_path) -> None:
    store = FileTemperatureRunStateStore(tmp_path / "state")
    now = datetime.now(UTC)
    anchor_state = TemperatureNextDayNoAnchorState(
        market_event_id="event-1",
        city_key="london",
        timezone="Europe/London",
        target_date=now.date(),
        reference_unit="C",
        anchor_predicted_bucket=16,
        anchored_at=now,
        source_name="wunderground.com",
        source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
        forecast_id="official-1",
        last_seen_predicted_bucket=18,
        last_seen_at=now,
        pending_predicted_bucket=18,
        pending_started_at=now,
        pending_confirmation_count=1,
    )

    store.save_next_day_no_anchor_states({"event-1": anchor_state})

    assert store.load_next_day_no_anchor_states() == {"event-1": anchor_state}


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
