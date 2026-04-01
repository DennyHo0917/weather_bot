from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from statistics import mean
from typing import Any

from pydantic import Field

from pm_path_arb.temperature.backtest.reporting import TemperatureBacktestReport
from pm_path_arb.temperature.backtest.simulator import (
    TemperatureBacktestInput,
    TemperatureBacktestSimulator,
    TemperatureBacktestStep,
)
from pm_path_arb.temperature.config import TemperatureStrategyConfig
from pm_path_arb.temperature.forecast.calibration import CalibrationEntry, CalibrationTableDocument
from pm_path_arb.temperature.models import TemperatureDistribution, TemperatureMarketEvent
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.orchestration.scheduler import TemperaturePaperCycleInput
from pm_path_arb.temperature.replay.dataset import TemperatureReplayDatasetBundle
from pm_path_arb.temperature.types import TemperatureBucketShape


class TemperatureTuningCandidate(TemperatureBaseModel):
    label: str
    entry_ev_threshold: Decimal | None = None
    exit_ev_threshold: Decimal | None = None
    max_order_notional_usd: Decimal | None = None
    max_global_notional_usd: Decimal | None = None
    daily_loss_limit_usd: Decimal | None = None


class TemperatureBacktestAggregateReport(TemperatureBaseModel):
    dataset_count: int
    resolved_dataset_count: int
    skipped_dataset_count: int
    total_step_count: int
    total_cycle_count: int
    total_filled_entry_count: int
    total_filled_exit_count: int
    total_open_position_count: int
    gross_entry_cost_usd: Decimal
    gross_exit_proceeds_usd: Decimal
    settlement_value_usd: Decimal
    net_pnl_usd: Decimal


class TemperatureTuningEvaluation(TemperatureBaseModel):
    label: str
    applied_overrides: dict[str, str] = Field(default_factory=dict)
    aggregate_report: TemperatureBacktestAggregateReport
    per_dataset_reports: dict[str, TemperatureBacktestReport] = Field(default_factory=dict)
    skipped_run_ids: list[str] = Field(default_factory=list)


class TemperatureTuningResult(TemperatureBaseModel):
    evaluations: list[TemperatureTuningEvaluation] = Field(default_factory=list)


class TemperatureCalibrationSuggestion(TemperatureBaseModel):
    document: CalibrationTableDocument
    sample_count: int


class TemperatureBacktestTuner:
    def __init__(self, *, simulator: TemperatureBacktestSimulator | None = None) -> None:
        self._simulator = simulator or TemperatureBacktestSimulator()

    def grid_search(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        datasets: list[TemperatureReplayDatasetBundle],
        candidates: list[TemperatureTuningCandidate],
        now: datetime | None = None,
    ) -> TemperatureTuningResult:
        evaluated = [
            self.evaluate_candidate(
                strategy_config=strategy_config,
                datasets=datasets,
                candidate=candidate,
                now=now,
            )
            for candidate in candidates
        ]
        evaluated.sort(
            key=lambda item: (
                item.aggregate_report.net_pnl_usd,
                item.aggregate_report.resolved_dataset_count,
                -len(item.skipped_run_ids),
                item.label,
            ),
            reverse=True,
        )
        return TemperatureTuningResult(evaluations=evaluated)

    def evaluate_candidate(
        self,
        *,
        strategy_config: TemperatureStrategyConfig,
        datasets: list[TemperatureReplayDatasetBundle],
        candidate: TemperatureTuningCandidate,
        now: datetime | None = None,
    ) -> TemperatureTuningEvaluation:
        effective_now = now or datetime.now(UTC)
        tuned_config = self._apply_candidate(strategy_config=strategy_config, candidate=candidate)
        aggregate = TemperatureBacktestAggregateReport(
            dataset_count=len(datasets),
            resolved_dataset_count=0,
            skipped_dataset_count=0,
            total_step_count=0,
            total_cycle_count=0,
            total_filled_entry_count=0,
            total_filled_exit_count=0,
            total_open_position_count=0,
            gross_entry_cost_usd=Decimal("0"),
            gross_exit_proceeds_usd=Decimal("0"),
            settlement_value_usd=Decimal("0"),
            net_pnl_usd=Decimal("0"),
        )
        per_dataset_reports: dict[str, TemperatureBacktestReport] = {}
        skipped_run_ids: list[str] = []

        for dataset in datasets:
            backtest_input = replay_dataset_to_backtest_input(dataset)
            if not backtest_input.resolution_payouts_by_token:
                aggregate.skipped_dataset_count += 1
                skipped_run_ids.append(str(dataset.config["run_id"]))
                continue
            result = self._simulator.run(
                strategy_config=tuned_config,
                backtest_input=backtest_input,
                now=effective_now,
                run_id=f"tuning-{candidate.label}-{dataset.config['run_id']}",
            )
            report = result.report
            per_dataset_reports[str(dataset.config["run_id"])] = report
            aggregate.resolved_dataset_count += 1
            aggregate.total_step_count += report.step_count
            aggregate.total_cycle_count += report.cycle_count
            aggregate.total_filled_entry_count += report.filled_entry_count
            aggregate.total_filled_exit_count += report.filled_exit_count
            aggregate.total_open_position_count += report.open_position_count
            aggregate.gross_entry_cost_usd += report.gross_entry_cost_usd
            aggregate.gross_exit_proceeds_usd += report.gross_exit_proceeds_usd
            aggregate.settlement_value_usd += report.settlement_value_usd
            aggregate.net_pnl_usd += report.net_pnl_usd

        return TemperatureTuningEvaluation(
            label=candidate.label,
            applied_overrides=_candidate_overrides(candidate),
            aggregate_report=aggregate,
            per_dataset_reports=per_dataset_reports,
            skipped_run_ids=sorted(skipped_run_ids),
        )

    def suggest_calibration_table(
        self,
        *,
        datasets: list[TemperatureReplayDatasetBundle],
        source: str = "replay_backtest",
        minimum_samples: int = 1,
    ) -> TemperatureCalibrationSuggestion:
        grouped_errors: dict[tuple[str, int], list[Decimal]] = defaultdict(list)
        sample_count = 0
        for dataset in datasets:
            actual_temp_by_event = _actual_temp_c_by_market_event(dataset)
            distributions_by_event = _latest_distribution_by_market_event(dataset)
            for market_event_id, actual_temp_c in actual_temp_by_event.items():
                distribution = distributions_by_event.get(market_event_id)
                if distribution is None:
                    continue
                sample_count += 1
                expected_temp = _distribution_mean(distribution)
                event = _event_by_market_id(dataset).get(market_event_id)
                if event is None:
                    continue
                grouped_errors[(event.city_key.casefold(), event.target_date.month)].append(
                    expected_temp - actual_temp_c
                )

        entries: list[CalibrationEntry] = []
        for (city_key, month), errors in sorted(grouped_errors.items()):
            if len(errors) < minimum_samples:
                continue
            avg_bias = Decimal(str(mean(float(error) for error in errors))).quantize(Decimal("0.001"))
            mean_abs_error = Decimal(
                str(mean(abs(float(error)) for error in errors))
            ).quantize(Decimal("0.001"))
            sigma_multiplier = (Decimal("1.0") + (mean_abs_error / Decimal("5.0"))).quantize(
                Decimal("0.001")
            )
            if sigma_multiplier < Decimal("0.750"):
                sigma_multiplier = Decimal("0.750")
            if sigma_multiplier > Decimal("2.500"):
                sigma_multiplier = Decimal("2.500")
            entries.append(
                CalibrationEntry(
                    city_key=city_key,
                    month=month,
                    bias_c=avg_bias,
                    sigma_multiplier=sigma_multiplier,
                    sample_size=len(errors),
                )
            )

        return TemperatureCalibrationSuggestion(
            document=CalibrationTableDocument(
                schema_version="phase_1",
                source=source,
                generated_at=datetime.now(UTC),
                entries=entries,
            ),
            sample_count=sample_count,
        )

    @staticmethod
    def write_calibration_table(
        *,
        path: str | Path,
        suggestion: TemperatureCalibrationSuggestion,
    ) -> Path:
        output_path = Path(path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(suggestion.document.model_dump(mode="json"), indent=2, sort_keys=True, default=str),
            encoding="utf-8",
        )
        return output_path

    @staticmethod
    def _apply_candidate(
        *,
        strategy_config: TemperatureStrategyConfig,
        candidate: TemperatureTuningCandidate,
    ) -> TemperatureStrategyConfig:
        pricing_updates = {}
        risk_updates = {}
        if candidate.entry_ev_threshold is not None:
            pricing_updates["entry_ev_threshold"] = candidate.entry_ev_threshold
        if candidate.exit_ev_threshold is not None:
            pricing_updates["exit_ev_threshold"] = candidate.exit_ev_threshold
        if candidate.max_order_notional_usd is not None:
            risk_updates["max_order_notional_usd"] = candidate.max_order_notional_usd
        if candidate.max_global_notional_usd is not None:
            risk_updates["max_global_notional_usd"] = candidate.max_global_notional_usd
        if candidate.daily_loss_limit_usd is not None:
            risk_updates["daily_loss_limit_usd"] = candidate.daily_loss_limit_usd
        updated = {}
        if pricing_updates:
            updated["pricing"] = strategy_config.pricing.model_copy(update=pricing_updates)
        if risk_updates:
            updated["risk"] = strategy_config.risk.model_copy(update=risk_updates)
        if not updated:
            return strategy_config
        return strategy_config.model_copy(update=updated)


def replay_dataset_to_backtest_input(
    dataset: TemperatureReplayDatasetBundle,
) -> TemperatureBacktestInput:
    markets = _event_by_market_id(dataset)
    forecasts = {item.forecast_snapshot_id: item for item in dataset.forecasts}
    distributions = {item.distribution_id: item for item in dataset.distributions}
    grouped_steps: dict[datetime, list[TemperaturePaperCycleInput]] = defaultdict(list)
    for summary in dataset.cycle_summaries:
        grouped_steps[summary.created_at].append(
            TemperaturePaperCycleInput(
                event=markets[summary.market_event_id],
                forecast_snapshot=forecasts[summary.forecast_snapshot_id],
                distribution=distributions[summary.distribution_id],
            )
        )
    steps = [
        TemperatureBacktestStep(at=at, cycles=grouped_steps[at])
        for at in sorted(grouped_steps)
    ]
    return TemperatureBacktestInput(
        steps=steps,
        resolution_payouts_by_token=_resolution_payouts(dataset.resolution_records),
    )


def _resolution_payouts(resolution_records: list[dict[str, Any]]) -> dict[str, Decimal]:
    payouts: dict[str, Decimal] = {}
    for record in resolution_records:
        token_id = record.get("token_id") or record.get("asset")
        if not isinstance(token_id, str) or not token_id:
            continue
        payout = record.get("payout_per_share")
        if payout is None:
            payout = record.get("payout")
        if payout is None:
            payout = record.get("settlement_value")
        if payout is None:
            continue
        payouts[token_id] = Decimal(str(payout))
    return payouts


def _actual_temp_c_by_market_event(dataset: TemperatureReplayDatasetBundle) -> dict[str, Decimal]:
    events = _event_by_market_id(dataset)
    token_to_event: dict[str, TemperatureMarketEvent] = {}
    for event in events.values():
        for bucket in event.buckets:
            token_to_event[bucket.token_id] = event

    actuals: dict[str, Decimal] = {}
    for record in dataset.resolution_records:
        market_event_id = record.get("market_event_id")
        actual_temp_c = record.get("actual_temp_c")
        if isinstance(market_event_id, str) and actual_temp_c is not None:
            actuals[market_event_id] = Decimal(str(actual_temp_c))
            continue

        token_id = record.get("token_id") or record.get("asset")
        payout = record.get("payout_per_share", record.get("payout"))
        if not isinstance(token_id, str) or Decimal(str(payout or "0")) <= 0:
            continue
        event = token_to_event.get(token_id)
        if event is None:
            continue
        exact_bucket = next(
            (
                bucket
                for bucket in event.buckets
                if bucket.token_id == token_id and bucket.bucket_shape is TemperatureBucketShape.EXACT
            ),
            None,
        )
        if exact_bucket is None or exact_bucket.lower_bound_c is None:
            continue
        actuals[event.market_event_id] = exact_bucket.lower_bound_c
    return actuals


def _distribution_mean(distribution: TemperatureDistribution) -> Decimal:
    total = Decimal("0")
    for temp_c, probability in distribution.probabilities_by_temp_c.items():
        total += Decimal(temp_c) * probability
    return total


def _event_by_market_id(dataset: TemperatureReplayDatasetBundle) -> dict[str, TemperatureMarketEvent]:
    return {event.market_event_id: event for event in dataset.markets}


def _latest_distribution_by_market_event(
    dataset: TemperatureReplayDatasetBundle,
) -> dict[str, TemperatureDistribution]:
    distributions = {item.distribution_id: item for item in dataset.distributions}
    latest_by_event: dict[str, TemperatureDistribution] = {}
    latest_ts_by_event: dict[str, datetime] = {}
    for summary in dataset.cycle_summaries:
        distribution = distributions.get(summary.distribution_id)
        if distribution is None:
            continue
        current_ts = latest_ts_by_event.get(summary.market_event_id)
        if current_ts is not None and current_ts >= summary.created_at:
            continue
        latest_ts_by_event[summary.market_event_id] = summary.created_at
        latest_by_event[summary.market_event_id] = distribution
    return latest_by_event


def _candidate_overrides(candidate: TemperatureTuningCandidate) -> dict[str, str]:
    payload: dict[str, str] = {}
    for field in (
        "entry_ev_threshold",
        "exit_ev_threshold",
        "max_order_notional_usd",
        "max_global_notional_usd",
        "daily_loss_limit_usd",
    ):
        value = getattr(candidate, field)
        if value is not None:
            payload[field] = str(value)
    return payload
