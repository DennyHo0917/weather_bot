from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pm_path_arb.infra.storage import JsonlModelStore
from pm_path_arb.state_machines.transition_models import StateTransitionRecord
from pm_path_arb.temperature.models import (
    DecisionLogRecord,
    FillJournalRecord,
    OrderJournalRecord,
    PreBreakoutPaperJournalRecord,
    PortfolioPerformanceSnapshot,
    PortfolioReconciliationSnapshot,
    PositionThesis,
    ResolutionJournalRecord,
    TemperatureOrder,
    YesBandPaperJournalRecord,
)


def build_decision_log_record(
    *,
    run_id: str,
    entity_type: str,
    entity_id: str,
    decision_type: str,
    inputs: dict[str, Any],
    outputs: dict[str, Any],
    reasons: list[str],
    state_before: dict[str, Any],
    state_after: dict[str, Any],
    created_at: datetime,
    city_key: str | None = None,
    target_date=None,
    token_id: str | None = None,
) -> DecisionLogRecord:
    payload = {
        "inputs": inputs,
        "outputs": outputs,
        "reasons": reasons,
        "state_before": state_before,
        "state_after": state_after,
    }
    normalized = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return DecisionLogRecord(
        run_id=run_id,
        entity_type=entity_type,
        entity_id=entity_id,
        city_key=city_key,
        target_date=target_date,
        token_id=token_id,
        decision_type=decision_type,
        inputs_hash=hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
        decision_payload=payload,
        created_at=created_at,
    )


class FileDecisionLogStore:
    def __init__(self, path: str | Path) -> None:
        self._store = JsonlModelStore(path, DecisionLogRecord)

    @property
    def path(self) -> Path:
        return self._store.path

    def append(self, record: DecisionLogRecord) -> None:
        self._store.append(record)

    def load_all(self) -> list[DecisionLogRecord]:
        return self._store.load_all()


class FileExecutionJournalStore:
    def __init__(self, root_dir: str | Path) -> None:
        root = Path(root_dir)
        self._order_store = JsonlModelStore(root / "order_journal.jsonl", OrderJournalRecord)
        self._fill_store = JsonlModelStore(root / "fill_journal.jsonl", FillJournalRecord)
        self._reconciliation_store = JsonlModelStore(
            root / "reconciliation.jsonl",
            PortfolioReconciliationSnapshot,
        )
        self._performance_store = JsonlModelStore(
            root / "performance_journal.jsonl",
            PortfolioPerformanceSnapshot,
        )
        self._resolution_store = JsonlModelStore(
            root / "resolution_journal.jsonl",
            ResolutionJournalRecord,
        )
        self._pre_breakout_paper_store = JsonlModelStore(
            root / "pre_breakout_paper_journal.jsonl",
            PreBreakoutPaperJournalRecord,
        )
        self._yes_band_paper_store = JsonlModelStore(
            root / "yes_band_paper_journal.jsonl",
            YesBandPaperJournalRecord,
        )

    @property
    def order_journal_path(self) -> Path:
        return self._order_store.path

    @property
    def fill_journal_path(self) -> Path:
        return self._fill_store.path

    @property
    def reconciliation_path(self) -> Path:
        return self._reconciliation_store.path

    @property
    def performance_journal_path(self) -> Path:
        return self._performance_store.path

    @property
    def resolution_journal_path(self) -> Path:
        return self._resolution_store.path

    @property
    def pre_breakout_paper_journal_path(self) -> Path:
        return self._pre_breakout_paper_store.path

    @property
    def yes_band_paper_journal_path(self) -> Path:
        return self._yes_band_paper_store.path

    def append_order_record(self, record: OrderJournalRecord) -> None:
        self._order_store.append(record)

    def append_fill_record(self, record: FillJournalRecord) -> None:
        self._fill_store.append(record)

    def append_reconciliation_snapshot(self, snapshot: PortfolioReconciliationSnapshot) -> None:
        self._reconciliation_store.append(snapshot)

    def append_performance_snapshot(self, snapshot: PortfolioPerformanceSnapshot) -> None:
        self._performance_store.append(snapshot)

    def append_resolution_record(self, record: ResolutionJournalRecord) -> None:
        self._resolution_store.append(record)

    def append_pre_breakout_paper_record(self, record: PreBreakoutPaperJournalRecord) -> None:
        self._pre_breakout_paper_store.append(record)

    def append_yes_band_paper_record(self, record: YesBandPaperJournalRecord) -> None:
        self._yes_band_paper_store.append(record)

    def load_order_records(self) -> list[OrderJournalRecord]:
        return self._order_store.load_all()

    def load_latest_order_records(self) -> dict[str, OrderJournalRecord]:
        latest: dict[str, OrderJournalRecord] = {}
        for record in sorted(
            self._order_store.load_all(),
            key=lambda item: (item.created_at, item.journal_id),
        ):
            latest[record.order_id] = record
        return latest

    def load_fill_records(self) -> list[FillJournalRecord]:
        return self._fill_store.load_all()

    def load_reconciliation_snapshots(self) -> list[PortfolioReconciliationSnapshot]:
        return self._reconciliation_store.load_all()

    def load_performance_snapshots(self) -> list[PortfolioPerformanceSnapshot]:
        return self._performance_store.load_all()

    def load_resolution_records(self) -> list[ResolutionJournalRecord]:
        return self._resolution_store.load_all()

    def load_pre_breakout_paper_records(self) -> list[PreBreakoutPaperJournalRecord]:
        return self._pre_breakout_paper_store.load_all()

    def load_yes_band_paper_records(self) -> list[YesBandPaperJournalRecord]:
        return self._yes_band_paper_store.load_all()

    def load_latest_pre_breakout_paper_records(self) -> dict[str, PreBreakoutPaperJournalRecord]:
        latest: dict[str, PreBreakoutPaperJournalRecord] = {}
        for record in sorted(
            self._pre_breakout_paper_store.load_all(),
            key=lambda item: (item.created_at, item.journal_id),
        ):
            latest[record.paper_id] = record
        return latest

    def load_latest_yes_band_paper_records(self) -> dict[str, YesBandPaperJournalRecord]:
        latest: dict[str, YesBandPaperJournalRecord] = {}
        for record in sorted(
            self._yes_band_paper_store.load_all(),
            key=lambda item: (item.created_at, item.journal_id),
        ):
            latest[record.paper_id] = record
        return latest

    def append_order_transition(
        self,
        *,
        order: TemperatureOrder,
        transition: StateTransitionRecord | None = None,
        recorded_at: datetime,
    ) -> OrderJournalRecord:
        trigger = transition.trigger if transition is not None else "snapshot"
        from_state = transition.from_state if transition is not None else "unknown"
        to_state = transition.to_state if transition is not None else order.status.value
        record = OrderJournalRecord(
            journal_id=":".join(
                [
                    order.order_id,
                    recorded_at.isoformat(),
                    str(trigger),
                    str(from_state),
                    str(to_state),
                ]
            ),
            order_id=order.order_id,
            token_id=order.token_id,
            side=order.side,
            status=order.status,
            intent_id=order.intent_id,
            candidate_id=order.candidate_id,
            position_id=order.position_id,
            pricing_id=order.pricing_id,
            rationale=order.rationale,
            entry_source=order.entry_source,
            price=order.price,
            original_size=order.original_size,
            open_size=order.open_size,
            repricing_count=order.repricing_count,
            trigger=transition.trigger if transition is not None else None,
            from_state=transition.from_state if transition is not None else None,
            to_state=transition.to_state if transition is not None else None,
            reason=transition.reason if transition is not None else None,
            payload=transition.payload if transition is not None and transition.payload is not None else {},
            created_at=recorded_at,
        )
        self.append_order_record(record)
        return record

    def append_fill_event(
        self,
        *,
        fill_id: str,
        order: TemperatureOrder,
        position: PositionThesis | None,
        fill_role: str,
        fill_price,
        fill_size,
        recorded_at: datetime,
    ) -> FillJournalRecord:
        record = FillJournalRecord(
            fill_id=fill_id,
            order_id=order.order_id,
            token_id=order.token_id,
            side=order.side,
            position_id=position.position_id if position is not None else order.position_id,
            fill_role=fill_role,
            price=fill_price,
            size=fill_size,
            remaining_order_size=order.open_size,
            resulting_position_size=position.open_size if position is not None else None,
            created_at=recorded_at,
        )
        self.append_fill_record(record)
        return record
