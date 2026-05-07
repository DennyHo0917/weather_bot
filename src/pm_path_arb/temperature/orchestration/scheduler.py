from __future__ import annotations

import hashlib
from datetime import datetime
from decimal import Decimal

from pydantic import Field

from pm_path_arb.temperature.entry_sources import (
    entry_source_from_intent_reason,
    is_ordinary_entry_reason,
)
from pm_path_arb.temperature.config import (
    TemperatureAlphaConfig,
    TemperatureExecutionConfig,
    TemperatureForecastConfig,
    TemperaturePricingConfig,
    TemperatureRiskConfig,
)
from pm_path_arb.temperature.market_semantics import observed_high_bucket_for_unit
from pm_path_arb.temperature.execution import (
    PaperExecutionBatchResult,
    PaperExecutionLedger,
    TemperaturePaperExecutionSimulator,
)
from pm_path_arb.temperature.models.decisions import ExecutionIntent
from pm_path_arb.temperature.models import (
    ForecastSnapshot,
    PreBreakoutPaperJournalRecord,
    PricingSnapshot,
    TemperatureSameDayNoAnchorState,
    TemperatureCityProfile,
    TemperatureDistribution,
    TemperatureMarketEvent,
    TemperaturePreBreakoutPaperRecord,
    TemperatureRun,
    TemperatureYesBandPaperRecord,
    YesBandPaperJournalRecord,
)
from pm_path_arb.temperature.models.common import TemperatureBaseModel
from pm_path_arb.temperature.models.markets import build_tradable_bucket_map
from pm_path_arb.temperature.orchestration.maintenance import (
    TemperatureInventoryMaintenanceService,
    TemperatureMaintenanceCycleResult,
)
from pm_path_arb.temperature.models.system import CycleSummaryRecord
from pm_path_arb.temperature.orchestration.cycle import TemperatureEntryCycleResult
from pm_path_arb.temperature.orchestration.runtime import TemperaturePaperRuntime
from pm_path_arb.temperature.persistence import FileExecutionJournalStore
from pm_path_arb.temperature.risk import (
    TemperatureExposureBuilder,
    TemperatureExposureSnapshot,
    TemperatureKillSwitchState,
)
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    PreBreakoutPaperState,
    TemperatureEntrySource,
    YesBandPaperState,
)

_BREAKOUT_CONVERSION_CANCEL_REASON = "ordinary_position_converted_to_breakout"
_PRE_BREAKOUT_ENTRY_REASON = "buy_no_same_day_pre_breakout_entry"


def _increment_count(counts: dict[str, int], key: str, amount: int = 1) -> None:
    if amount <= 0:
        return
    counts[key] = counts.get(key, 0) + amount


def _merge_count_maps(*count_maps: dict[str, int] | None) -> dict[str, int]:
    merged: dict[str, int] = {}
    for count_map in count_maps:
        if not count_map:
            continue
        for key, value in count_map.items():
            if value <= 0:
                continue
            merged[key] = merged.get(key, 0) + value
    return merged


def _pre_breakout_paper_id(record: TemperaturePreBreakoutPaperRecord, *, channel: str) -> str:
    return ":".join(
        [
            "pre-breakout-paper",
            record.market_event_id,
            record.no_token_id,
            channel,
        ]
    )


def _pre_breakout_channel_entries(
    record: TemperaturePreBreakoutPaperRecord,
) -> list[tuple[str, Decimal, Decimal, Decimal | None, str]]:
    entries: list[tuple[str, Decimal, Decimal, Decimal | None, str]] = []
    if record.taker_qualified and record.taker_entry_price is not None:
        entries.append(
            (
                "taker",
                record.taker_entry_price,
                record.taker_fee_cost or Decimal("0"),
                record.taker_ev_net_entry,
                record.taker_reason,
            )
        )
    # Maker quotes are diagnostics here; without a fill source they are not positions.
    return entries


def _append_pre_breakout_paper_openings(
    *,
    records: list[TemperaturePreBreakoutPaperRecord],
    event: TemperatureMarketEvent,
    journal_store: FileExecutionJournalStore | None,
) -> None:
    if journal_store is None or not records:
        return
    existing_paper_ids = {
        record.paper_id for record in journal_store.load_pre_breakout_paper_records()
    }
    for record in records:
        for channel, entry_price, fee_cost, ev_net_entry, reason in _pre_breakout_channel_entries(record):
            paper_id = _pre_breakout_paper_id(record, channel=channel)
            if paper_id in existing_paper_ids:
                continue
            journal_store.append_pre_breakout_paper_record(
                PreBreakoutPaperJournalRecord(
                    journal_id=f"{paper_id}:opened:{record.created_at.isoformat()}",
                    paper_id=paper_id,
                    state=PreBreakoutPaperState.OPENED,
                    channel=channel,
                    record_id=record.record_id,
                    market_event_id=record.market_event_id,
                    event_id=event.event_id,
                    event_slug=event.event_slug,
                    city_key=record.city_key,
                    target_date=record.target_date,
                    forecast_snapshot_id=record.forecast_snapshot_id,
                    reference_unit=record.reference_unit,
                    observed_high_bucket=record.observed_high_bucket,
                    breakout_threshold_bucket=record.breakout_threshold_bucket,
                    breakout_probability=record.breakout_probability,
                    latest_source_temp=record.latest_source_temp,
                    latest_source_unit=record.latest_source_unit,
                    wu_source_temp_f=record.wu_source_temp_f,
                    settlement_bucket_now=record.settlement_bucket_now,
                    next_settlement_bucket=record.next_settlement_bucket,
                    settlement_tick_distance=record.settlement_tick_distance,
                    current_bucket_label=record.current_bucket_label,
                    target_bucket_label=record.target_bucket_label,
                    target_bucket_lower=record.target_bucket_lower,
                    target_bucket_upper=record.target_bucket_upper,
                    yes_token_id=record.yes_token_id,
                    no_token_id=record.no_token_id,
                    entry_price=entry_price,
                    fee_cost=fee_cost,
                    ev_net_entry=ev_net_entry,
                    entry_price_implied_prob=record.entry_price_implied_prob,
                    nowcast_probability_before_cap=record.nowcast_probability_before_cap,
                    warming_grade=record.warming_grade,
                    strong_warming_evidence_names=record.strong_warming_evidence_names,
                    dedup_warming_source_count=record.dedup_warming_source_count,
                    minutes_since_peak=record.minutes_since_peak,
                    minutes_since_latest=record.minutes_since_latest,
                    minutes_to_predicted_peak=record.minutes_to_predicted_peak,
                    opened_at=record.created_at,
                    reason=reason,
                    payload={
                        "yes_best_bid": record.yes_best_bid,
                        "yes_best_ask": record.yes_best_ask,
                        "no_best_bid": record.no_best_bid,
                        "no_best_ask": record.no_best_ask,
                        "no_best_bid_size": record.no_best_bid_size,
                        "no_best_ask_size": record.no_best_ask_size,
                        "taker_executable_size": record.taker_executable_size,
                        "trend_direction": record.trend_direction,
                        "warming_evidence_count": record.warming_evidence_count,
                        "cooling_evidence_count": record.cooling_evidence_count,
                        "weather_supports_heating": record.weather_supports_heating,
                        "weather_suppresses_heating": record.weather_suppresses_heating,
                        "latest_raw_report": record.latest_raw_report,
                        "latest_cloud_cover_text": record.latest_cloud_cover_text,
                        "latest_cloud_base_ft": record.latest_cloud_base_ft,
                        "latest_wind_speed_kt": record.latest_wind_speed_kt,
                        "latest_pressure_hpa": record.latest_pressure_hpa,
                        "trend_evidence_names": record.trend_evidence_names,
                        "warming_grade": record.warming_grade,
                        "strong_warming_evidence_names": record.strong_warming_evidence_names,
                        "dedup_warming_source_count": record.dedup_warming_source_count,
                        "latest_source_temp": record.latest_source_temp,
                        "latest_source_unit": record.latest_source_unit,
                        "wu_source_temp_f": record.wu_source_temp_f,
                        "settlement_bucket_now": record.settlement_bucket_now,
                        "next_settlement_bucket": record.next_settlement_bucket,
                        "settlement_tick_distance": record.settlement_tick_distance,
                        "minutes_since_peak": record.minutes_since_peak,
                        "minutes_since_latest": record.minutes_since_latest,
                        "minutes_to_predicted_peak": record.minutes_to_predicted_peak,
                        "raw_breakout_probability": record.raw_breakout_probability,
                        "breakout_probability_cap": record.breakout_probability_cap,
                        "breakout_probability_cap_reason": record.breakout_probability_cap_reason,
                        "provider_breakout_support_count": record.provider_breakout_support_count,
                        "provider_breakout_support_family_count": (
                            record.provider_breakout_support_family_count
                        ),
                        "fair_value_edge_cap": record.fair_value_edge_cap,
                        "entry_price_implied_prob": record.entry_price_implied_prob,
                        "nowcast_probability_before_cap": record.nowcast_probability_before_cap,
                    },
                    created_at=record.created_at,
                )
            )
            existing_paper_ids.add(paper_id)


def _settle_pre_breakout_paper_records(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    journal_store: FileExecutionJournalStore | None,
) -> None:
    if journal_store is None:
        return
    observation = forecast_snapshot.official_observation
    if observation is None:
        return
    latest_records = journal_store.load_latest_pre_breakout_paper_records()
    for opened in latest_records.values():
        if opened.state is not PreBreakoutPaperState.OPENED:
            continue
        if opened.market_event_id != event.market_event_id:
            continue
        final_bucket = observed_high_bucket_for_unit(
            observation,
            unit=opened.reference_unit,
        )
        if (
            final_bucket is None
            or opened.target_bucket_lower is None
            or opened.target_bucket_upper is None
        ):
            continue
        bucket_wins = opened.target_bucket_lower <= final_bucket <= opened.target_bucket_upper
        if final_bucket > opened.target_bucket_upper:
            payout_per_share = Decimal("1")
            reason = "official_observation_breakout_reached"
        elif observation.observation_finalized:
            payout_per_share = Decimal("0") if bucket_wins else Decimal("1")
            reason = "official_observation_finalized"
        else:
            continue
        pnl_per_share = payout_per_share - opened.entry_price - opened.fee_cost
        pnl_total = pnl_per_share * opened.simulated_size
        journal_store.append_pre_breakout_paper_record(
            opened.model_copy(
                update={
                    "journal_id": (
                        f"{opened.paper_id}:settled:"
                        f"{observation.observation_id}:{now.isoformat()}"
                    ),
                    "state": PreBreakoutPaperState.SETTLED,
                    "settled_at": now,
                    "observation_id": observation.observation_id,
                    "observation_finalized": observation.observation_finalized,
                    "final_observed_high_bucket": final_bucket,
                    "final_observed_high_c": observation.observed_high_c,
                    "payout_per_share": payout_per_share,
                    "pnl_per_share": pnl_per_share,
                    "pnl_total": pnl_total,
                    "outcome": "won" if payout_per_share > 0 else "lost",
                    "reason": reason,
                    "payload": {
                        **opened.payload,
                        "opened_journal_id": opened.journal_id,
                        "source_name": observation.source_name,
                        "source_url": observation.source_url,
                    },
                    "created_at": now,
                }
            )
        )


def _yes_band_paper_id(record: TemperatureYesBandPaperRecord) -> str:
    token_hash = hashlib.sha256(
        "|".join(record.bucket_token_ids).encode("utf-8")
    ).hexdigest()[:16]
    return ":".join(
        [
            "yes-band-paper",
            "size20-top3",
            record.market_event_id,
            str(record.protected_anchor_bucket),
            token_hash,
        ]
    )


def _append_yes_band_paper_openings(
    *,
    records: list[TemperatureYesBandPaperRecord],
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    journal_store: FileExecutionJournalStore | None,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    if journal_store is None or not records:
        return counts
    observation = forecast_snapshot.official_observation
    if observation is not None and observation.observation_finalized:
        _increment_count(counts, "yes_band_paper_open_skip_finalized", len(records))
        return counts
    latest_records = journal_store.load_latest_yes_band_paper_records()
    existing_paper_ids = set(latest_records)
    for record in records:
        if not record.qualified:
            _increment_count(counts, "yes_band_paper_open_skip_unqualified")
            continue
        if (
            record.basket_cost is None
            or record.basket_executable_shares is None
            or record.basket_executable_shares <= 0
            or not record.bucket_token_ids
        ):
            _increment_count(counts, "yes_band_paper_open_skip_incomplete")
            continue
        paper_id = _yes_band_paper_id(record)
        if paper_id in existing_paper_ids:
            _increment_count(counts, "yes_band_paper_open_skip_duplicate")
            continue
        journal_store.append_yes_band_paper_record(
            YesBandPaperJournalRecord(
                journal_id=f"{paper_id}:opened:{record.created_at.isoformat()}",
                paper_id=paper_id,
                state=YesBandPaperState.OPENED,
                record_id=record.record_id,
                market_event_id=record.market_event_id,
                event_id=event.event_id,
                event_slug=event.event_slug,
                city_key=record.city_key,
                target_date=record.target_date,
                forecast_snapshot_id=record.forecast_snapshot_id,
                reference_unit=record.reference_unit,
                protected_anchor_bucket=record.protected_anchor_bucket,
                band_lower=record.band_lower,
                band_upper=record.band_upper,
                bucket_token_ids=list(record.bucket_token_ids),
                bucket_labels=list(record.bucket_labels),
                invalidated_bucket_labels=list(record.invalidated_bucket_labels),
                yes_asks=list(record.yes_asks),
                yes_ask_sizes=list(record.yes_ask_sizes),
                entry_price=record.basket_cost,
                basket_cost=record.basket_cost,
                fee_cost=record.fee_cost,
                in_band_probability=record.in_band_probability,
                ev_net_entry=record.ev_net_entry,
                simulated_size=record.basket_executable_shares,
                opened_at=record.created_at,
                reason=record.reason,
                payload={
                    "basket_required_balance_usd": record.basket_required_balance_usd,
                    "available_balance_usd": record.available_balance_usd,
                    "observed_high_c": record.observed_high_c,
                    "latest_observed_temp_c": record.latest_observed_temp_c,
                    "predicted_high_c": record.predicted_high_c,
                },
                created_at=record.created_at,
            )
        )
        existing_paper_ids.add(paper_id)
        _increment_count(counts, "yes_band_paper_opened")
    return counts


def _settle_yes_band_paper_records(
    *,
    event: TemperatureMarketEvent,
    forecast_snapshot: ForecastSnapshot,
    now: datetime,
    journal_store: FileExecutionJournalStore | None,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    if journal_store is None:
        return counts
    observation = forecast_snapshot.official_observation
    if observation is None or not observation.observation_finalized:
        return counts
    latest_records = journal_store.load_latest_yes_band_paper_records()
    if not latest_records:
        return counts
    buckets_by_yes_token = {bucket.primary_yes_token_id: bucket for bucket in event.buckets}
    for opened in latest_records.values():
        if opened.state is not YesBandPaperState.OPENED:
            continue
        if opened.market_event_id != event.market_event_id:
            continue
        final_bucket = observed_high_bucket_for_unit(
            observation,
            unit=opened.reference_unit,
        )
        if final_bucket is None:
            continue
        basket_buckets = [
            buckets_by_yes_token[token_id]
            for token_id in opened.bucket_token_ids
            if token_id in buckets_by_yes_token
        ]
        if len(basket_buckets) != len(opened.bucket_token_ids):
            _increment_count(counts, "yes_band_paper_settle_skip_bucket_missing")
            continue
        basket_wins = any(
            bucket.contains_integer_value(final_bucket, unit=opened.reference_unit)
            for bucket in basket_buckets
        )
        payout_per_share = Decimal("1") if basket_wins else Decimal("0")
        pnl_per_share = payout_per_share - opened.basket_cost - opened.fee_cost
        pnl_total = pnl_per_share * opened.simulated_size
        journal_store.append_yes_band_paper_record(
            opened.model_copy(
                update={
                    "journal_id": (
                        f"{opened.paper_id}:settled:"
                        f"{observation.observation_id}:{now.isoformat()}"
                    ),
                    "state": YesBandPaperState.SETTLED,
                    "settled_at": now,
                    "observation_id": observation.observation_id,
                    "observation_finalized": observation.observation_finalized,
                    "final_observed_high_bucket": final_bucket,
                    "final_observed_high_c": observation.observed_high_c,
                    "payout_per_share": payout_per_share,
                    "pnl_per_share": pnl_per_share,
                    "pnl_total": pnl_total,
                    "outcome": "won" if basket_wins else "lost",
                    "reason": "official_observation_finalized",
                    "payload": {
                        **opened.payload,
                        "opened_journal_id": opened.journal_id,
                        "source_name": observation.source_name,
                        "source_url": observation.source_url,
                    },
                    "created_at": now,
                }
            )
        )
        _increment_count(counts, "yes_band_paper_settled")
    return counts


def _pre_breakout_intent_blocked_by_settled_loss(
    *,
    intent: ExecutionIntent,
    event: TemperatureMarketEvent,
    journal_store: FileExecutionJournalStore | None,
) -> bool:
    if journal_store is None or intent.reason != _PRE_BREAKOUT_ENTRY_REASON:
        return False
    if intent.token_id is None:
        return False
    for record in journal_store.load_latest_pre_breakout_paper_records().values():
        if record.market_event_id != event.market_event_id:
            continue
        if record.no_token_id != intent.token_id:
            continue
        if record.channel != "taker":
            continue
        if record.state is not PreBreakoutPaperState.SETTLED:
            continue
        if record.outcome == "lost" and record.reason == "official_observation_finalized":
            return True
    return False


def _is_position_maintenance_intent(intent: ExecutionIntent) -> bool:
    return intent.position_id is not None and (
        intent.order_id is not None
        or intent.action is ExecutionIntentAction.EXIT
    )


def _effective_ordinary_order_shares_for_event(
    *,
    risk: TemperatureRiskConfig,
) -> Decimal | None:
    if risk.order_shares is None:
        return None
    return risk.order_shares.quantize(Decimal("1.000000"))


def _rewrite_maintenance_intents_for_breakout_conversion(
    *,
    intents: list[ExecutionIntent],
    converted_tokens: set[str],
    now: datetime,
) -> list[ExecutionIntent]:
    rewritten: list[ExecutionIntent] = []
    converted_exit_order_ids: set[str] = set()
    for intent in intents:
        if intent.token_id not in converted_tokens or not _is_position_maintenance_intent(intent):
            rewritten.append(intent)
            continue
        if intent.order_id is None:
            # Drop synthetic EXIT intents; this position is now converted to breakout handling.
            continue
        if intent.action is ExecutionIntentAction.CANCEL:
            rewritten.append(intent)
            converted_exit_order_ids.add(intent.order_id)
            continue
        if intent.order_id in converted_exit_order_ids:
            continue
        rewritten.append(
            ExecutionIntent(
                intent_id=f"{intent.order_id}:cancel:convert-breakout",
                action=ExecutionIntentAction.CANCEL,
                token_id=intent.token_id,
                order_id=intent.order_id,
                position_id=intent.position_id,
                reason=_BREAKOUT_CONVERSION_CANCEL_REASON,
                created_at=now,
            )
        )
        converted_exit_order_ids.add(intent.order_id)
    return rewritten


def _reconcile_breakout_entry_against_maintenance_exit(
    *,
    maintenance_intents: list[ExecutionIntent],
    entry_intents: list[ExecutionIntent],
    ledger: PaperExecutionLedger,
    now: datetime,
) -> tuple[list[ExecutionIntent], list[ExecutionIntent], bool]:
    position_maintenance_tokens = {
        intent.token_id
        for intent in maintenance_intents
        if _is_position_maintenance_intent(intent)
    }
    if not position_maintenance_tokens:
        return maintenance_intents, entry_intents, False

    converted_tokens: set[str] = set()
    rewritten_entries: list[ExecutionIntent] = []
    for intent in entry_intents:
        if (
            intent.action is not ExecutionIntentAction.CREATE
            or entry_source_from_intent_reason(intent.reason) is not TemperatureEntrySource.BREAKOUT
            or intent.token_id not in position_maintenance_tokens
        ):
            rewritten_entries.append(intent)
            continue

        position = ledger.positions.get(intent.token_id)
        if position is None:
            rewritten_entries.append(intent)
            continue

        ordinary_effective_size = position.source_open_size(
            TemperatureEntrySource.ORDINARY,
            include_unclassified_in_ordinary=True,
        )
        if ordinary_effective_size <= 0:
            rewritten_entries.append(intent)
            continue

        converted_breakout_size = position.breakout_open_size + ordinary_effective_size
        ledger.positions[intent.token_id] = position.model_copy(
            update={
                "ordinary_open_size": Decimal("0"),
                "breakout_open_size": converted_breakout_size,
                "exit_required": False,
                "updated_at": now,
            }
        )
        converted_tokens.add(intent.token_id)

        supplement_size = max(intent.size - converted_breakout_size, Decimal("0"))
        if supplement_size <= 0:
            continue
        rewritten_entries.append(
            intent.model_copy(
                update={"size": supplement_size}
            )
        )

    if not converted_tokens:
        return maintenance_intents, rewritten_entries, False
    rewritten_maintenance = _rewrite_maintenance_intents_for_breakout_conversion(
        intents=maintenance_intents,
        converted_tokens=converted_tokens,
        now=now,
    )
    return rewritten_maintenance, rewritten_entries, True


class TemperaturePaperCycleInput(TemperatureBaseModel):
    event: TemperatureMarketEvent
    distribution: TemperatureDistribution
    forecast_snapshot: ForecastSnapshot
    city_profile: TemperatureCityProfile | None = None
    allow_buy_yes: bool = True
    allow_buy_no: bool = True
    allowed_token_ids: tuple[str, ...] | None = None
    same_day_no_anchor_state: TemperatureSameDayNoAnchorState | None = None
    remaining_t1_cycles: int | None = None
    fee_rate_bps: Decimal = Decimal("0")
    maintenance_only: bool = False
    allow_ordinary_buy_no_entry_during_maintenance: bool = False
    breakout_only: bool = False
    breakout_signal_types: tuple[str, ...] | None = None
    skip_inventory_maintenance: bool = False


class TemperaturePaperCycleOutput(TemperatureBaseModel):
    cycle_input: TemperaturePaperCycleInput
    cycle_result: TemperatureEntryCycleResult
    pricing_snapshot: PricingSnapshot
    cycle_summary: CycleSummaryRecord
    maintenance_result: TemperatureMaintenanceCycleResult = Field(default_factory=TemperatureMaintenanceCycleResult)
    execution_result: PaperExecutionBatchResult | None = None


class TemperaturePaperBatchResult(TemperatureBaseModel):
    outputs: list[TemperaturePaperCycleOutput] = Field(default_factory=list)
    ledger: PaperExecutionLedger = Field(default_factory=PaperExecutionLedger)
    exposure: TemperatureExposureSnapshot
    ordinary_buy_no_path_counts: dict[str, int] = Field(default_factory=dict)
    yes_band_paper_counts: dict[str, int] = Field(default_factory=dict)
    pre_breakout_paper_counts: dict[str, int] = Field(default_factory=dict)
    high_anchor_correction_paper_counts: dict[str, int] = Field(default_factory=dict)


class TemperaturePaperScheduler:
    def __init__(
        self,
        *,
        runtime: TemperaturePaperRuntime,
        execution_backend=None,
        simulator: TemperaturePaperExecutionSimulator | None = None,
        execution_journal_store: FileExecutionJournalStore | None = None,
        exposure_builder: TemperatureExposureBuilder | None = None,
        maintenance_service: TemperatureInventoryMaintenanceService | None = None,
    ) -> None:
        self._runtime = runtime
        self._execution_backend = execution_backend or simulator
        self._execution_journal_store = execution_journal_store
        self._exposure_builder = exposure_builder or TemperatureExposureBuilder()
        self._maintenance_service = maintenance_service or TemperatureInventoryMaintenanceService()

    def run_batch(
        self,
        *,
        run: TemperatureRun,
        cycle_inputs: list[TemperaturePaperCycleInput],
        exposure: TemperatureExposureSnapshot,
        kill_switch: TemperatureKillSwitchState,
        alpha: TemperatureAlphaConfig | None = None,
        pricing: TemperaturePricingConfig,
        execution: TemperatureExecutionConfig,
        risk: TemperatureRiskConfig,
        forecast: TemperatureForecastConfig,
        now: datetime,
        ledger: PaperExecutionLedger | None = None,
    ) -> TemperaturePaperBatchResult:
        working_ledger = ledger.model_copy(deep=True) if ledger is not None else PaperExecutionLedger()
        working_exposure = exposure.model_copy(deep=True)
        outputs: list[TemperaturePaperCycleOutput] = []
        ordinary_buy_no_path_counts: dict[str, int] = {}
        yes_band_paper_counts: dict[str, int] = {}
        pre_breakout_paper_counts: dict[str, int] = {}
        high_anchor_correction_paper_counts: dict[str, int] = {}
        ordered_inputs = sorted(
            cycle_inputs,
            key=lambda item: (
                item.event.city_key,
                item.event.target_date.isoformat(),
                item.event.market_event_id,
            ),
        )
        market_registry: dict[str, TemperatureMarketEvent] = {
            cycle_input.event.market_event_id: cycle_input.event
            for cycle_input in ordered_inputs
        }
        for cycle_input in ordered_inputs:
            _increment_count(ordinary_buy_no_path_counts, "scheduler_input")
            if cycle_input.breakout_only:
                _increment_count(ordinary_buy_no_path_counts, "scheduler_breakout_only_input")
            elif cycle_input.allow_buy_no:
                _increment_count(ordinary_buy_no_path_counts, "scheduler_ordinary_buy_no_input")
                if cycle_input.maintenance_only:
                    if cycle_input.allow_ordinary_buy_no_entry_during_maintenance:
                        _increment_count(
                            ordinary_buy_no_path_counts,
                            "scheduler_maintenance_ordinary_entry_allowed",
                        )
                    else:
                        _increment_count(
                            ordinary_buy_no_path_counts,
                            "scheduler_maintenance_ordinary_entry_disabled",
                        )
            pre_cycle_ledger = working_ledger.model_copy(deep=True)
            cycle_result, pricing_snapshot, cycle_summary = self._runtime.run_entry_cycle(
                run=run,
                event=cycle_input.event,
                distribution=cycle_input.distribution,
                forecast_snapshot=cycle_input.forecast_snapshot,
                city_profile=cycle_input.city_profile,
                allow_buy_yes=cycle_input.allow_buy_yes,
                allow_buy_no=cycle_input.allow_buy_no,
                allowed_token_ids=cycle_input.allowed_token_ids,
                same_day_no_anchor_state=cycle_input.same_day_no_anchor_state,
                exposure=working_exposure.model_copy(deep=True),
                kill_switch=kill_switch,
                alpha=alpha,
                pricing=pricing,
                execution=execution,
                risk=risk,
                forecast=forecast,
                now=now,
                fee_rate_bps=cycle_input.fee_rate_bps,
                remaining_t1_cycles=cycle_input.remaining_t1_cycles,
                breakout_only=cycle_input.breakout_only,
                breakout_signal_types=cycle_input.breakout_signal_types,
            )
            _append_pre_breakout_paper_openings(
                records=cycle_result.pre_breakout_paper_records,
                event=cycle_input.event,
                journal_store=self._execution_journal_store,
            )
            _settle_pre_breakout_paper_records(
                event=cycle_input.event,
                forecast_snapshot=cycle_input.forecast_snapshot,
                now=now,
                journal_store=self._execution_journal_store,
            )
            yes_band_lifecycle_counts = _merge_count_maps(
                _append_yes_band_paper_openings(
                    records=cycle_result.yes_band_paper_records,
                    event=cycle_input.event,
                    forecast_snapshot=cycle_input.forecast_snapshot,
                    journal_store=self._execution_journal_store,
                ),
                _settle_yes_band_paper_records(
                    event=cycle_input.event,
                    forecast_snapshot=cycle_input.forecast_snapshot,
                    now=now,
                    journal_store=self._execution_journal_store,
                ),
            )
            maintenance_result = (
                TemperatureMaintenanceCycleResult()
                if cycle_input.skip_inventory_maintenance
                else self._maintenance_service.review_event(
                    event=cycle_input.event,
                    fair_values=cycle_result.fair_values,
                    forecast_snapshot=cycle_input.forecast_snapshot,
                    ledger=pre_cycle_ledger,
                    execution=execution,
                    now=now,
                    configured_order_shares=_effective_ordinary_order_shares_for_event(
                        risk=risk,
                    ),
                    remaining_t1_cycles=cycle_input.remaining_t1_cycles,
                )
            )
            yes_band_paper_counts = _merge_count_maps(
                yes_band_paper_counts,
                cycle_result.yes_band_paper_counts,
                yes_band_lifecycle_counts,
            )
            pre_breakout_paper_counts = _merge_count_maps(
                pre_breakout_paper_counts,
                cycle_result.pre_breakout_paper_counts,
            )
            high_anchor_correction_paper_counts = _merge_count_maps(
                high_anchor_correction_paper_counts,
                cycle_result.high_anchor_correction_paper_counts,
            )
            execution_result = None
            approved_side_by_candidate_id = {
                approved.envelope.candidate.candidate_id: approved.envelope.candidate.side
                for approved in cycle_result.risk_batch.approved
            }
            maintenance_position_activity_tokens = {
                intent.token_id
                for intent in maintenance_result.execution_intents
                if intent.position_id is not None
                and (
                    intent.order_id is not None
                    or intent.action is ExecutionIntentAction.EXIT
                )
            }
            executable_entry_intents: list[ExecutionIntent] = []
            for intent in cycle_result.execution_intents:
                if approved_side_by_candidate_id.get(intent.candidate_id or "") != "buy_no":
                    continue
                is_ordinary_intent = is_ordinary_entry_reason(intent.reason)
                if is_ordinary_intent:
                    _increment_count(ordinary_buy_no_path_counts, "scheduler_ordinary_intent")
                if is_ordinary_intent and intent.token_id in maintenance_position_activity_tokens:
                    _increment_count(
                        ordinary_buy_no_path_counts,
                        "scheduler_ordinary_intent_blocked_by_maintenance_activity",
                    )
                    continue
                if _pre_breakout_intent_blocked_by_settled_loss(
                    intent=intent,
                    event=cycle_input.event,
                    journal_store=self._execution_journal_store,
                ):
                    _increment_count(
                        ordinary_buy_no_path_counts,
                        "scheduler_pre_breakout_intent_blocked_by_settled_loss",
                    )
                    continue
                if cycle_input.maintenance_only and not (
                    cycle_input.allow_ordinary_buy_no_entry_during_maintenance
                    and is_ordinary_intent
                ):
                    if is_ordinary_intent:
                        _increment_count(
                            ordinary_buy_no_path_counts,
                            "scheduler_ordinary_intent_blocked_by_maintenance_mode",
                        )
                    continue
                if is_ordinary_intent:
                    _increment_count(
                        ordinary_buy_no_path_counts,
                        "scheduler_ordinary_intent_executable",
                    )
                executable_entry_intents.append(intent)
            reconciled_maintenance_intents, executable_entry_intents, ledger_reclassified_for_breakout = (
                _reconcile_breakout_entry_against_maintenance_exit(
                    maintenance_intents=list(maintenance_result.execution_intents),
                    entry_intents=executable_entry_intents,
                    ledger=working_ledger,
                    now=now,
                )
            )
            maintenance_result = maintenance_result.model_copy(
                update={"execution_intents": reconciled_maintenance_intents}
            )
            combined_intents: list[ExecutionIntent] = (
                list(maintenance_result.execution_intents) + executable_entry_intents
            )
            if ledger_reclassified_for_breakout and (self._execution_backend is None or not combined_intents):
                working_exposure = self._exposure_builder.from_ledger(
                    ledger=working_ledger,
                    events=list(market_registry.values()),
                    previous=working_exposure,
                )
            if self._execution_backend is not None and combined_intents:
                fair_values_by_token = {
                    fair_value.token_id: fair_value for fair_value in cycle_result.fair_values
                }
                fair_values_by_token.update(
                    {
                        fair_value.token_id: fair_value
                        for fair_value in maintenance_result.supplemental_fair_values
                    }
                )
                execution_result = self._execution_backend.execute_batch(
                    intents=combined_intents,
                    buckets_by_token=build_tradable_bucket_map(cycle_input.event.buckets),
                    fair_values_by_token=fair_values_by_token,
                    distribution_id=cycle_input.distribution.distribution_id,
                    now=now,
                    ledger=working_ledger,
                    journal_store=self._execution_journal_store,
                )
                working_ledger = execution_result.ledger
                working_exposure = self._exposure_builder.from_ledger(
                    ledger=working_ledger,
                    events=list(market_registry.values()),
                    previous=working_exposure,
                )
            outputs.append(
                TemperaturePaperCycleOutput(
                    cycle_input=cycle_input,
                    cycle_result=cycle_result,
                    pricing_snapshot=pricing_snapshot,
                    cycle_summary=cycle_summary,
                    maintenance_result=maintenance_result,
                    execution_result=execution_result,
                )
            )

        return TemperaturePaperBatchResult(
            outputs=outputs,
            ledger=working_ledger,
            exposure=working_exposure,
            ordinary_buy_no_path_counts=ordinary_buy_no_path_counts,
            yes_band_paper_counts=yes_band_paper_counts,
            pre_breakout_paper_counts=pre_breakout_paper_counts,
            high_anchor_correction_paper_counts=high_anchor_correction_paper_counts,
        )
