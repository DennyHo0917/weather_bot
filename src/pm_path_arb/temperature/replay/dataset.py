from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import ConfigDict, Field

from pm_path_arb.temperature.alpha import (
    AlphaAuditRecord,
    CorrectedTemperatureDistribution,
    CorrectedTemperatureEstimate,
    ScoredTemperatureOpportunity,
    TemperatureFeatureVector,
)
from pm_path_arb.temperature.config import TemperatureStrategyConfig
from pm_path_arb.temperature.models import (
    CycleSummaryRecord,
    DecisionLogRecord,
    FillJournalRecord,
    ForecastSnapshot,
    OrderJournalRecord,
    PreBreakoutPaperJournalRecord,
    PortfolioReconciliationSnapshot,
    PricingSnapshot,
    TemperatureDistribution,
    TemperatureMarketEvent,
    TemperatureRun,
    YesBandPaperJournalRecord,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.persistence import FileDecisionLogStore, FileExecutionJournalStore

if TYPE_CHECKING:
    from pm_path_arb.temperature.orchestration.scheduler import TemperaturePaperBatchResult

_REQUIRED_DATASET_FILES = (
    "config.json",
    "cycle_summary.jsonl",
    "markets.jsonl",
    "books.jsonl",
    "forecasts.jsonl",
    "distributions.jsonl",
    "pricing.jsonl",
    "candidates.jsonl",
    "risk.jsonl",
    "orders.jsonl",
    "fills.jsonl",
    "positions.jsonl",
    "reconciliation.jsonl",
    "resolutions.jsonl",
)


class TemperatureReplayDatasetBundle(TemperatureBaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_root: Path
    config: dict[str, Any]
    cycle_summaries: list[CycleSummaryRecord]
    markets: list[TemperatureMarketEvent]
    forecasts: list[ForecastSnapshot]
    distributions: list[TemperatureDistribution]
    corrected_distributions: list[CorrectedTemperatureDistribution] = Field(default_factory=list)
    feature_vectors: list[TemperatureFeatureVector] = Field(default_factory=list)
    alpha_estimates: list[CorrectedTemperatureEstimate] = Field(default_factory=list)
    alpha_scores: list[ScoredTemperatureOpportunity] = Field(default_factory=list)
    alpha_audits: list[AlphaAuditRecord] = Field(default_factory=list)
    pricing_snapshots: list[PricingSnapshot]
    decision_logs: list[DecisionLogRecord]
    order_records: list[OrderJournalRecord]
    fill_records: list[FillJournalRecord]
    pre_breakout_paper_records: list[PreBreakoutPaperJournalRecord] = Field(default_factory=list)
    yes_band_paper_records: list[YesBandPaperJournalRecord] = Field(default_factory=list)
    reconciliation_records: list[PortfolioReconciliationSnapshot]
    candidates: list[dict[str, Any]]
    risk_records: list[dict[str, Any]]
    position_records: list[dict[str, Any]]
    resolution_records: list[dict[str, Any]]


class FileTemperatureReplayDataset:
    def __init__(self, root_dir: str | Path) -> None:
        self._root_dir = Path(root_dir)

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    def export_batch(
        self,
        *,
        run: TemperatureRun,
        strategy_config: TemperatureStrategyConfig,
        batch_result: TemperaturePaperBatchResult,
        decision_log_store: FileDecisionLogStore | None = None,
        execution_journal_store: FileExecutionJournalStore | None = None,
        version_metadata: dict[str, Any] | None = None,
        resolution_records: list[dict[str, Any]] | None = None,
    ) -> Path:
        dataset_dir = self._root_dir / run.run_id
        dataset_dir.mkdir(parents=True, exist_ok=True)

        config_payload = {
            "run_id": run.run_id,
            "mode": run.mode.value,
            "strategy_config": strategy_config.model_dump(mode="json"),
            "version_metadata": version_metadata or {
                "schema_version": "phase_1",
                "application_version": "local-dev",
                "provider_registry_version": "phase_1",
            },
        }
        (dataset_dir / "config.json").write_text(
            json.dumps(config_payload, indent=2, sort_keys=True, default=str),
            encoding="utf-8",
        )

        cycle_outputs = batch_result.outputs
        self._write_jsonl(
            dataset_dir / "cycle_summary.jsonl",
            (output.cycle_summary.model_dump(mode="json") for output in cycle_outputs),
        )
        self._write_jsonl(
            dataset_dir / "markets.jsonl",
            (output.cycle_input.event.model_dump(mode="json") for output in cycle_outputs),
        )
        self._write_jsonl(
            dataset_dir / "books.jsonl",
            (
                {
                    "market_event_id": output.cycle_input.event.market_event_id,
                    "created_at": output.cycle_summary.created_at,
                    "buckets": [bucket.model_dump(mode="json") for bucket in output.cycle_input.event.buckets],
                }
                for output in cycle_outputs
            ),
        )
        self._write_jsonl(
            dataset_dir / "forecasts.jsonl",
            (output.cycle_input.forecast_snapshot.model_dump(mode="json") for output in cycle_outputs),
        )
        self._write_jsonl(
            dataset_dir / "distributions.jsonl",
            (output.cycle_input.distribution.model_dump(mode="json") for output in cycle_outputs),
        )
        self._write_jsonl(
            dataset_dir / "corrected_distributions.jsonl",
            (
                output.cycle_result.alpha_result.corrected_distribution.model_dump(mode="json")
                for output in cycle_outputs
                if output.cycle_result.alpha_result is not None
            ),
        )
        self._write_jsonl(
            dataset_dir / "feature_vectors.jsonl",
            (
                output.cycle_result.alpha_result.feature_vector.model_dump(mode="json")
                for output in cycle_outputs
                if output.cycle_result.alpha_result is not None
            ),
        )
        self._write_jsonl(
            dataset_dir / "alpha_estimates.jsonl",
            (
                output.cycle_result.alpha_result.estimate.model_dump(mode="json")
                for output in cycle_outputs
                if output.cycle_result.alpha_result is not None
            ),
        )
        self._write_jsonl(
            dataset_dir / "alpha_scores.jsonl",
            (
                score.model_dump(mode="json")
                for output in cycle_outputs
                for score in output.cycle_result.scored_opportunities
            ),
        )
        self._write_jsonl(
            dataset_dir / "alpha_audits.jsonl",
            (
                {
                    "audit_id": f"audit:{output.cycle_input.event.market_event_id}:{output.cycle_summary.created_at.isoformat()}",
                    "run_id": run.run_id,
                    "market_event_id": output.cycle_input.event.market_event_id,
                    "city_key": output.cycle_input.event.city_key,
                    "target_date": output.cycle_input.event.target_date,
                    "baseline_distribution_id": output.cycle_result.alpha_result.baseline_distribution_id,
                    "corrected_distribution_id": output.cycle_result.alpha_result.corrected_distribution_id,
                    "feature_vector_id": output.cycle_result.alpha_result.feature_vector.feature_vector_id,
                    "estimate_id": output.cycle_result.alpha_result.estimate.estimate_id,
                    "alpha_status": output.cycle_result.alpha_result.alpha_status,
                    "fallback_reason": output.cycle_result.alpha_result.fallback_reason,
                    "model_versions": output.cycle_result.alpha_result.model_versions,
                    "created_at": output.cycle_summary.created_at,
                }
                for output in cycle_outputs
                if output.cycle_result.alpha_result is not None
            ),
        )
        self._write_jsonl(
            dataset_dir / "pricing.jsonl",
            (output.pricing_snapshot.model_dump(mode="json") for output in cycle_outputs),
        )
        self._write_jsonl(
            dataset_dir / "candidates.jsonl",
            (
                envelope.candidate.model_dump(mode="json")
                for output in cycle_outputs
                for envelope in output.cycle_result.candidate_envelopes
            ),
        )
        self._write_jsonl(
            dataset_dir / "risk.jsonl",
            (
                decision.model_dump(mode="json")
                for output in cycle_outputs
                for decision in (
                    [approved.decision for approved in output.cycle_result.risk_batch.approved]
                    + output.cycle_result.risk_batch.rejected
                )
            ),
        )

        order_records = execution_journal_store.load_order_records() if execution_journal_store is not None else []
        fill_records = execution_journal_store.load_fill_records() if execution_journal_store is not None else []
        pre_breakout_paper_records = (
            execution_journal_store.load_pre_breakout_paper_records()
            if execution_journal_store is not None
            else []
        )
        yes_band_paper_records = (
            execution_journal_store.load_yes_band_paper_records()
            if execution_journal_store is not None
            else []
        )
        reconciliation_records = (
            execution_journal_store.load_reconciliation_snapshots() if execution_journal_store is not None else []
        )
        journal_resolution_records = (
            [record.model_dump(mode="json") for record in execution_journal_store.load_resolution_records()]
            if execution_journal_store is not None
            else []
        )
        decision_logs = decision_log_store.load_all() if decision_log_store is not None else []
        self._write_jsonl(
            dataset_dir / "decision_log.jsonl",
            (record.model_dump(mode="json") for record in decision_logs),
        )

        self._write_jsonl(
            dataset_dir / "orders.jsonl",
            (record.model_dump(mode="json") for record in order_records),
        )
        self._write_jsonl(
            dataset_dir / "fills.jsonl",
            (record.model_dump(mode="json") for record in fill_records),
        )
        self._write_jsonl(
            dataset_dir / "pre_breakout_paper_journal.jsonl",
            (record.model_dump(mode="json") for record in pre_breakout_paper_records),
        )
        self._write_jsonl(
            dataset_dir / "yes_band_paper_journal.jsonl",
            (record.model_dump(mode="json") for record in yes_band_paper_records),
        )
        self._write_jsonl(
            dataset_dir / "positions.jsonl",
            (
                result.position.model_dump(mode="json")
                for output in cycle_outputs
                if output.execution_result is not None
                for result in output.execution_result.intent_results
                if result.position is not None
            ),
        )
        self._write_jsonl(
            dataset_dir / "reconciliation.jsonl",
            (record.model_dump(mode="json") for record in reconciliation_records),
        )
        self._write_jsonl(
            dataset_dir / "resolutions.jsonl",
            resolution_records if resolution_records is not None else journal_resolution_records,
        )
        return dataset_dir

    def load(self, *, run_id: str) -> TemperatureReplayDatasetBundle:
        dataset_dir = self._root_dir / run_id
        self._ensure_required_files(dataset_dir)

        config = json.loads((dataset_dir / "config.json").read_text(encoding="utf-8"))
        return TemperatureReplayDatasetBundle(
            dataset_root=dataset_dir,
            config=config,
            cycle_summaries=self._read_jsonl(dataset_dir / "cycle_summary.jsonl", CycleSummaryRecord),
            markets=self._read_jsonl(dataset_dir / "markets.jsonl", TemperatureMarketEvent),
            forecasts=self._read_jsonl(dataset_dir / "forecasts.jsonl", ForecastSnapshot),
            distributions=self._read_jsonl(dataset_dir / "distributions.jsonl", TemperatureDistribution),
            corrected_distributions=self._read_jsonl(
                dataset_dir / "corrected_distributions.jsonl",
                CorrectedTemperatureDistribution,
                optional=True,
            ),
            feature_vectors=self._read_jsonl(
                dataset_dir / "feature_vectors.jsonl",
                TemperatureFeatureVector,
                optional=True,
            ),
            alpha_estimates=self._read_jsonl(
                dataset_dir / "alpha_estimates.jsonl",
                CorrectedTemperatureEstimate,
                optional=True,
            ),
            alpha_scores=self._read_jsonl(
                dataset_dir / "alpha_scores.jsonl",
                ScoredTemperatureOpportunity,
                optional=True,
            ),
            alpha_audits=self._read_jsonl(
                dataset_dir / "alpha_audits.jsonl",
                AlphaAuditRecord,
                optional=True,
            ),
            pricing_snapshots=self._read_jsonl(dataset_dir / "pricing.jsonl", PricingSnapshot),
            decision_logs=self._read_jsonl(dataset_dir / "decision_log.jsonl", DecisionLogRecord, optional=True),
            order_records=self._read_jsonl(dataset_dir / "orders.jsonl", OrderJournalRecord),
            fill_records=self._read_jsonl(dataset_dir / "fills.jsonl", FillJournalRecord),
            pre_breakout_paper_records=self._read_jsonl(
                dataset_dir / "pre_breakout_paper_journal.jsonl",
                PreBreakoutPaperJournalRecord,
                optional=True,
            ),
            yes_band_paper_records=self._read_jsonl(
                dataset_dir / "yes_band_paper_journal.jsonl",
                YesBandPaperJournalRecord,
                optional=True,
            ),
            reconciliation_records=self._read_jsonl(
                dataset_dir / "reconciliation.jsonl",
                PortfolioReconciliationSnapshot,
            ),
            candidates=self._read_jsonl_dicts(dataset_dir / "candidates.jsonl"),
            risk_records=self._read_jsonl_dicts(dataset_dir / "risk.jsonl"),
            position_records=self._read_jsonl_dicts(dataset_dir / "positions.jsonl"),
            resolution_records=self._read_jsonl_dicts(dataset_dir / "resolutions.jsonl"),
        )

    def load_with_decisions(
        self,
        *,
        run_id: str,
        decision_log_store: FileDecisionLogStore | None = None,
    ) -> TemperatureReplayDatasetBundle:
        bundle = self.load(run_id=run_id)
        if decision_log_store is None:
            return bundle
        return bundle.model_copy(update={"decision_logs": decision_log_store.load_all()})

    @staticmethod
    def _write_jsonl(path: Path, records) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, sort_keys=True, default=str))
                handle.write("\n")

    @staticmethod
    def _read_jsonl(path: Path, model_type, *, optional: bool = False):
        if not path.exists():
            if optional:
                return []
            raise FileNotFoundError(path)
        records = []
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                payload = line.strip()
                if not payload:
                    continue
                try:
                    records.append(model_type.model_validate(json.loads(payload)))
                except Exception:
                    if optional:
                        return []
                    raise
        return records

    @staticmethod
    def _read_jsonl_dicts(path: Path) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                payload = line.strip()
                if not payload:
                    continue
                parsed = json.loads(payload)
                if isinstance(parsed, dict):
                    records.append(parsed)
        return records

    @staticmethod
    def _ensure_required_files(dataset_dir: Path) -> None:
        missing = [name for name in _REQUIRED_DATASET_FILES if not (dataset_dir / name).exists()]
        if missing:
            raise FileNotFoundError(
                f"replay dataset is incomplete at {dataset_dir}: missing {', '.join(sorted(missing))}"
            )
