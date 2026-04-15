from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    OfficialObservationSnapshot,
    PositionThesis,
    ResolutionSource,
    TemperatureBucketMarket,
    TemperatureDistribution,
    TemperatureMarketEvent,
)
from pm_path_arb.temperature.orchestration import TemperaturePaperCycleInput
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.portfolio import TemperatureObservationResolutionService
from pm_path_arb.temperature.types import (
    ResolutionState,
    TemperatureBucketShape,
    TemperatureMarketState,
    TemperatureMetric,
)


def _position(token_id: str) -> PositionThesis:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    return PositionThesis(
        position_id=f"pos:{token_id}",
        token_id=token_id,
        resolution_state=ResolutionState.AWAITING_OFFICIAL_RESULT,
        entry_fair_value=Decimal("0.42"),
        latest_fair_value=Decimal("0.42"),
        entry_distribution_id="dist-1",
        latest_distribution_id="dist-1",
        entry_price=Decimal("0.25"),
        current_price=Decimal("0.30"),
        open_size=Decimal("5"),
        created_at=now,
        updated_at=now,
    )


def _event() -> TemperatureMarketEvent:
    return TemperatureMarketEvent(
        market_event_id="event-1",
        city_key="london",
        display_name="London",
        timezone="Europe/London",
        target_date=date(2026, 4, 1),
        event_id="evt-1",
        event_slug="highest-temperature-in-london-on-april-1-2026",
        metric=TemperatureMetric.DAILY_HIGH,
        resolution_source=ResolutionSource(
            source_name="wunderground.com",
            url="https://www.wunderground.com/history/daily/gb/london/EGLC",
            timezone="Europe/London",
            metric=TemperatureMetric.DAILY_HIGH,
        ),
        state=TemperatureMarketState.ELIGIBLE,
        buckets=[
            TemperatureBucketMarket(
                bucket_market_id="bucket-1",
                token_id="yes-token-1",
                yes_token_id="yes-token-1",
                no_token_id="no-token-1",
                condition_id="condition-1",
                raw_label="21C",
                bucket_label="21C",
                bucket_shape=TemperatureBucketShape.EXACT,
                lower_bound_c=Decimal("21"),
                upper_bound_c=Decimal("21"),
                best_bid=Decimal("0.49"),
                best_ask=Decimal("0.51"),
                no_best_bid=Decimal("0.49"),
                no_best_ask=Decimal("0.51"),
                tick_size=Decimal("0.01"),
                min_order_size=Decimal("1"),
            )
        ],
    )


def _forecast_snapshot() -> ForecastSnapshot:
    now = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    return ForecastSnapshot(
        forecast_snapshot_id="forecast-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        providers=[],
        official_observation=OfficialObservationSnapshot(
            observation_id="obs-1",
            source_name="wunderground.com",
            source_url="https://www.wunderground.com/history/daily/gb/london/EGLC",
            target_date=date(2026, 4, 1),
            fetched_at=now,
            observed_high_c=Decimal("21"),
            observed_high_ref=Decimal("21"),
            observed_high_bucket_c=21,
            observation_finalized=True,
        ),
        built_at=now,
        freshness_ok=True,
        provider_disagreement_score=Decimal("0"),
    )


def _distribution() -> TemperatureDistribution:
    now = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    return TemperatureDistribution(
        distribution_id="dist-1",
        city_key="london",
        target_date=date(2026, 4, 1),
        probabilities_by_temp_c={21: Decimal("1")},
        support_min_c=21,
        support_max_c=21,
        generated_at=now,
    )


def test_observation_resolution_service_marks_positions_and_appends_journal_records(tmp_path) -> None:
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureObservationResolutionService(execution_journal_store=journal_store)
    cycle_input = TemperaturePaperCycleInput(
        event=_event(),
        distribution=_distribution(),
        forecast_snapshot=_forecast_snapshot(),
    )
    ledger = PaperExecutionLedger(
        positions={
            "yes-token-1": _position("yes-token-1"),
            "no-token-1": _position("no-token-1"),
        }
    )

    result = service.apply(
        ledger=ledger,
        cycle_outputs=[SimpleNamespace(cycle_input=cycle_input)],
        now=datetime(2026, 4, 1, 12, 0, tzinfo=UTC),
    )

    assert result.ledger.positions["yes-token-1"].resolution_state is ResolutionState.RESOLVED_YES
    assert result.ledger.positions["no-token-1"].resolution_state is ResolutionState.RESOLVED_NO

    records = journal_store.load_resolution_records()
    outcomes_by_token = {record.token_id: record.outcome for record in records}
    payouts_by_token = {record.token_id: record.payout_per_share for record in records}
    assert outcomes_by_token == {
        "yes-token-1": "won",
        "no-token-1": "lost",
    }
    assert payouts_by_token == {
        "yes-token-1": Decimal("1"),
        "no-token-1": Decimal("0"),
    }
