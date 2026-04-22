from __future__ import annotations

from datetime import datetime

from pydantic import Field

from pm_path_arb.temperature.config import TemperatureStrategyConfig
from pm_path_arb.temperature.models import PositionThesis
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.orchestration.cycle import TemperatureEntryCycleService
from pm_path_arb.temperature.replay.dataset import TemperatureReplayDatasetBundle
from pm_path_arb.temperature.risk import (
    TemperatureExposureBuilder,
    TemperatureExposureSnapshot,
    TemperatureKillSwitchState,
)


class ReplayCycleComparison(TemperatureBaseModel):
    market_event_id: str
    matched: bool
    expected_planned_candidate_ids: list[str] = Field(default_factory=list)
    actual_planned_candidate_ids: list[str] = Field(default_factory=list)
    expected_expired_candidate_ids: list[str] = Field(default_factory=list)
    actual_expired_candidate_ids: list[str] = Field(default_factory=list)
    expected_intent_actions_by_candidate: dict[str, str] = Field(default_factory=dict)
    actual_intent_actions_by_candidate: dict[str, str] = Field(default_factory=dict)
    mismatches: list[str] = Field(default_factory=list)


class TemperatureReplayRunReport(TemperatureBaseModel):
    run_id: str
    matched: bool
    cycle_reports: list[ReplayCycleComparison] = Field(default_factory=list)


class TemperatureReplayRunner:
    def __init__(
        self,
        *,
        cycle_service: TemperatureEntryCycleService | None = None,
        exposure_builder: TemperatureExposureBuilder | None = None,
    ) -> None:
        self._cycle_service = cycle_service or TemperatureEntryCycleService()
        self._exposure_builder = exposure_builder or TemperatureExposureBuilder()

    def run(
        self,
        *,
        dataset: TemperatureReplayDatasetBundle,
        replayed_at: datetime,
    ) -> TemperatureReplayRunReport:
        strategy_config = TemperatureStrategyConfig.model_validate(dataset.config["strategy_config"])
        markets_by_id = {market.market_event_id: market for market in dataset.markets}
        forecast_by_id = {item.forecast_snapshot_id: item for item in dataset.forecasts}
        distribution_by_id = {item.distribution_id: item for item in dataset.distributions}
        expected_actions = self._expected_intent_actions(dataset)
        position_records = [PositionThesis.model_validate(item) for item in dataset.position_records]

        exposure = TemperatureExposureSnapshot()
        cycle_reports: list[ReplayCycleComparison] = []
        for summary in sorted(dataset.cycle_summaries, key=lambda item: item.created_at):
            exposure = self._exposure_builder.from_records(
                order_records=dataset.order_records,
                position_records=position_records,
                events=dataset.markets,
                as_of=summary.created_at,
                previous=exposure,
                inclusive=False,
            )
            event = markets_by_id[summary.market_event_id]
            forecast_snapshot = forecast_by_id[summary.forecast_snapshot_id]
            distribution = distribution_by_id[summary.distribution_id]
            result = self._cycle_service.evaluate_event(
                event=event,
                distribution=distribution,
                forecast_snapshot=forecast_snapshot,
                exposure=exposure,
                kill_switch=TemperatureKillSwitchState(),
                pricing=strategy_config.pricing,
                execution=strategy_config.execution,
                risk=strategy_config.risk,
                forecast=strategy_config.forecast,
                now=summary.created_at,
                same_day_buy_no_start_local_time=strategy_config.universe.local_start_time,
                same_day_buy_no_start_local_time_by_city=(
                    strategy_config.universe.city_entry_hour_map
                ),
            )

            actual_actions = {
                intent.candidate_id: intent.action.value
                for intent in result.execution_intents
                if intent.candidate_id is not None
            }
            expected_cycle_actions = expected_actions.get(summary.market_event_id, {})
            mismatches: list[str] = []
            if summary.planned_candidate_ids != [item.candidate_id for item in result.planned_candidates]:
                mismatches.append("planned_candidate_ids")
            if summary.expired_candidate_ids != [item.candidate_id for item in result.expired_candidates]:
                mismatches.append("expired_candidate_ids")
            if expected_cycle_actions != actual_actions:
                mismatches.append("intent_actions")

            cycle_reports.append(
                ReplayCycleComparison(
                    market_event_id=summary.market_event_id,
                    matched=not mismatches,
                    expected_planned_candidate_ids=summary.planned_candidate_ids,
                    actual_planned_candidate_ids=[item.candidate_id for item in result.planned_candidates],
                    expected_expired_candidate_ids=summary.expired_candidate_ids,
                    actual_expired_candidate_ids=[item.candidate_id for item in result.expired_candidates],
                    expected_intent_actions_by_candidate=expected_cycle_actions,
                    actual_intent_actions_by_candidate=actual_actions,
                    mismatches=mismatches,
                )
            )

        return TemperatureReplayRunReport(
            run_id=str(dataset.config["run_id"]),
            matched=all(report.matched for report in cycle_reports),
            cycle_reports=cycle_reports,
        )

    @staticmethod
    def _expected_intent_actions(dataset: TemperatureReplayDatasetBundle) -> dict[str, dict[str, str]]:
        actions: dict[str, dict[str, str]] = {}
        for record in dataset.decision_logs:
            if record.entity_type != "candidate" or record.decision_type != "entry_cycle":
                continue
            market_event_id = record.entity_id.split(":", 1)[0]
            action = record.decision_payload["outputs"].get("intent_action")
            if not isinstance(action, str):
                continue
            actions.setdefault(market_event_id, {})[record.entity_id] = action
        return actions
