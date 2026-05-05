from datetime import UTC, datetime
from decimal import Decimal

from pm_path_arb.common.types import RedemptionTaskStatus, SettlementActionType
from pm_path_arb.domain.entities.settlement import RedemptionTask, SettlementReport
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.models import PositionThesis
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.portfolio import TemperatureSettlementFeedbackService
from pm_path_arb.temperature.types import PositionState, ResolutionState


def _position(
    *,
    status: PositionState = PositionState.OPEN,
    resolution_state: ResolutionState = ResolutionState.AWAITING_OFFICIAL_RESULT,
) -> PositionThesis:
    now = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
    return PositionThesis(
        position_id="pos:token-1",
        token_id="token-1",
        status=status,
        resolution_state=resolution_state,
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


def _settlement_report(status: RedemptionTaskStatus) -> SettlementReport:
    now = datetime(2026, 4, 1, 0, 5, tzinfo=UTC)
    return SettlementReport(
        created_at=now,
        relayer_available=True,
        candidate_count=1,
        submitted_count=0,
        confirmed_count=0,
        succeeded_count=0,
        retryable_count=0,
        skipped_duplicate_count=0,
        failed_count=0,
        canceled_open_order_count=0,
        warnings=[],
        tasks=[
            RedemptionTask(
                task_key="0xabc:redeem:cond-1:token-1:5000000",
                action_type=SettlementActionType.REDEEM,
                funder_address="0xabc",
                condition_id="cond-1",
                asset="token-1",
                size_tokens=Decimal("5"),
                amount_raw=5_000_000,
                index_sets=[1],
                status=status,
                created_at=now,
                updated_at=now,
            )
        ],
    )


def test_settlement_feedback_does_not_resolve_awaiting_position_for_in_flight_task() -> None:
    service = TemperatureSettlementFeedbackService()
    now = datetime(2026, 4, 1, 0, 5, tzinfo=UTC)
    ledger = PaperExecutionLedger(positions={"token-1": _position()})

    result = service.apply(
        ledger=ledger,
        settlement=_settlement_report(RedemptionTaskStatus.SUBMITTED),
        now=now,
    )

    position = result.ledger.positions["token-1"]
    assert position.status is PositionState.OPEN
    assert position.resolution_state is ResolutionState.AWAITING_OFFICIAL_RESULT
    assert position.open_size == Decimal("5")
    assert result.updated_position_ids == []
    assert result.resolution_transitions == []
    assert result.position_transitions == []


def test_settlement_feedback_marks_resolved_yes_position_redeem_pending_for_in_flight_task() -> None:
    service = TemperatureSettlementFeedbackService()
    now = datetime(2026, 4, 1, 0, 5, tzinfo=UTC)
    ledger = PaperExecutionLedger(
        positions={
            "token-1": _position(resolution_state=ResolutionState.RESOLVED_YES),
        }
    )

    result = service.apply(
        ledger=ledger,
        settlement=_settlement_report(RedemptionTaskStatus.SUBMITTED),
        now=now,
    )

    position = result.ledger.positions["token-1"]
    assert position.status is PositionState.OPEN
    assert position.resolution_state is ResolutionState.REDEEM_PENDING
    assert position.open_size == Decimal("5")
    assert result.updated_position_ids == ["pos:token-1"]


def test_settlement_feedback_marks_position_redeemed_and_settled_on_success() -> None:
    service = TemperatureSettlementFeedbackService()
    now = datetime(2026, 4, 1, 0, 5, tzinfo=UTC)
    ledger = PaperExecutionLedger(positions={"token-1": _position()})

    result = service.apply(
        ledger=ledger,
        settlement=_settlement_report(RedemptionTaskStatus.SUCCEEDED),
        now=now,
    )

    position = result.ledger.positions["token-1"]
    assert position.status is PositionState.SETTLED
    assert position.resolution_state is ResolutionState.REDEEMED
    assert position.open_size == Decimal("0")


def test_settlement_feedback_appends_resolution_journal_records(tmp_path) -> None:
    journal_store = FileExecutionJournalStore(tmp_path / "execution")
    service = TemperatureSettlementFeedbackService(execution_journal_store=journal_store)
    now = datetime(2026, 4, 1, 0, 5, tzinfo=UTC)
    ledger = PaperExecutionLedger(positions={"token-1": _position()})

    service.apply(
        ledger=ledger,
        settlement=_settlement_report(RedemptionTaskStatus.SUCCEEDED),
        now=now,
    )

    records = journal_store.load_resolution_records()
    assert [record.outcome for record in records] == ["won", "redeem_pending", "redeemed"]
    assert records[-1].resolution_state is ResolutionState.REDEEMED
    assert records[-1].payload["settlement_status"] == RedemptionTaskStatus.SUCCEEDED.value
