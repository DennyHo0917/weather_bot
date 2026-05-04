from __future__ import annotations

from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.app.temperature_live_stack import TemperatureLiveStack, build_temperature_live_stack
from pm_path_arb.app.temperature_paper_daemon import TemperaturePaperDaemonService
from pm_path_arb.app.temperature_paper_daemon import (
    _FORECAST_CYCLE_INTERVAL_SECONDS,
    _is_entry_intent,
    _was_order_filled,
    _was_order_submitted,
    _build_catalog_warnings,
    _local_forecast_cycle_start,
    _build_maintenance_cycle_inputs,
    _seconds_until_next_forecast_cycle,
    TemperatureExecutionSummary,
    TemperatureIntentLogRow,
    build_temperature_execution_summary,
    daemon_report_json,
    _render_bucket_label,
)
from pm_path_arb.common.errors import ConfigurationError, CycleStopRequestedError
from pm_path_arb.common.time import utc_now
from pm_path_arb.domain.value_objects.price_level import PriceLevel
from pm_path_arb.domain.entities.settlement import SettlementReport
from pm_path_arb.infra.notify import build_env_telegram_notifier
from pm_path_arb.infra.polymarket.clob_public import ClobPublicClientAdapter
from pm_path_arb.infra.polymarket.parsing import parse_decimal
from pm_path_arb.infra.polymarket.ws import PolymarketMarketWsAdapter
from pm_path_arb.marketdata import BreakoutTopBook, BreakoutTopBookCache, LocalOrderBookCache
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.forecast import ForecastRequest, TemperatureOfficialObservationService
from pm_path_arb.temperature.market_semantics import (
    bucket_invalidated_by_observed_high,
)
from pm_path_arb.temperature.models import (
    OfficialObservationSnapshot,
    TemperatureCityProfile,
    TemperatureMarketEvent,
    TemperatureSameDayNoAnchorState,
)
from pm_path_arb.temperature.orchestration import (
    TemperatureAutomationCityResult,
    TemperaturePaperAutomationResult,
    TemperaturePaperCycleInput,
)
from pm_path_arb.temperature.risk import TemperatureExposureBuilder, TemperatureExposureSnapshot

_USDC_SCALE = Decimal("1000000")
_TOP_OF_FORECAST_CYCLE_GUARD_SECONDS = 60
_BREAKOUT_BUILD_MAX_WORKERS = 8
_BREAKOUT_NOAA_MAX_WORKERS = 32
_BREAKOUT_OBSERVATION_FAILURE_RETRY_SECONDS = 30
_BREAKOUT_BUILD_HARVEST_BUDGET_SECONDS = 0.05
# NOAA/AWC fetch p50 is typically >200ms in live traffic; keep a slightly wider
# harvest budget so breakout can actually collect completed observations.
_BREAKOUT_NOAA_HARVEST_BUDGET_SECONDS = 1.5
_BREAKOUT_NOAA_FETCH_TIMEOUT_SECONDS = 4.0
_BREAKOUT_NOAA_SOURCE_NAME = "weather.gov"
_BREAKOUT_NOAA_SOURCE_URL = "https://aviationweather.gov/api/data/dataserver"
_BREAKOUT_ORDERBOOK_FETCH_TIMEOUT_SECONDS = 1.0
_BREAKOUT_ORDERBOOK_MAX_AGE_MS = 1500
_BREAKOUT_ORDERBOOK_WS_POLL_MAX_MESSAGES = 500
_BREAKOUT_ORDERBOOK_WS_POLL_TIMEOUT_SECONDS = 0.01
_BREAKOUT_TELEMETRY_SLOW_MS = 2000.0
_TEMPERATURE_WEATHER_FEE_RATE_BPS = Decimal("500")
_LIVE_FORECAST_BUILD_MAX_WORKERS = 8
_LIVE_CYCLE_TELEMETRY_SLOW_MS = 1000.0


class _CycleStageTimer:
    def __init__(self) -> None:
        now = time.perf_counter()
        self._started_at = now
        self._stage_started_at = now
        self._stages: list[tuple[str, float]] = []

    @property
    def total_ms(self) -> float:
        return (time.perf_counter() - self._started_at) * 1000.0

    @property
    def stages(self) -> list[tuple[str, float]]:
        return list(self._stages)

    def mark(self, stage: str) -> None:
        now = time.perf_counter()
        self._stages.append((stage, (now - self._stage_started_at) * 1000.0))
        self._stage_started_at = now


def _format_stage_timings(stages: list[tuple[str, float]]) -> str:
    if not stages:
        return "none"
    return " ".join(f"{stage}={elapsed_ms:.1f}" for stage, elapsed_ms in stages)


def _merge_same_day_no_skip_counts(
    *count_maps: Mapping[str, int] | None,
) -> dict[str, int]:
    merged: dict[str, int] = {}
    for count_map in count_maps:
        if not count_map:
            continue
        for reason, count in count_map.items():
            if not count:
                continue
            merged[str(reason)] = merged.get(str(reason), 0) + int(count)
    return merged


def _same_day_no_skip_counts_from_session_result(session_result) -> dict[str, int]:
    if session_result is None:
        return {}
    batch_result = getattr(session_result, "batch_result", None)
    outputs = getattr(batch_result, "outputs", []) or []
    merged: dict[str, int] = {}
    for output in outputs:
        cycle_summary = getattr(output, "cycle_summary", None)
        count_map = getattr(cycle_summary, "same_day_no_skip_counts", None)
        if not count_map:
            cycle_result = getattr(output, "cycle_result", None)
            count_map = getattr(cycle_result, "same_day_no_skip_counts", None)
        merged = _merge_same_day_no_skip_counts(merged, count_map)
    return merged


def _ordinary_buy_no_path_counts_from_session_result(session_result) -> dict[str, int]:
    if session_result is None:
        return {}
    count_map = getattr(session_result, "ordinary_buy_no_path_counts", None)
    if not count_map:
        batch_result = getattr(session_result, "batch_result", None)
        count_map = getattr(batch_result, "ordinary_buy_no_path_counts", None)
    return _merge_same_day_no_skip_counts(count_map)


def _yes_band_paper_counts_from_session_result(session_result) -> dict[str, int]:
    if session_result is None:
        return {}
    count_map = getattr(session_result, "yes_band_paper_counts", None)
    if not count_map:
        batch_result = getattr(session_result, "batch_result", None)
        count_map = getattr(batch_result, "yes_band_paper_counts", None)
    return _merge_same_day_no_skip_counts(count_map)


def _pre_breakout_paper_counts_from_session_result(session_result) -> dict[str, int]:
    if session_result is None:
        return {}
    count_map = getattr(session_result, "pre_breakout_paper_counts", None)
    if not count_map:
        batch_result = getattr(session_result, "batch_result", None)
        count_map = getattr(batch_result, "pre_breakout_paper_counts", None)
    return _merge_same_day_no_skip_counts(count_map)


def _ordinary_buy_no_path_counts_from_forecast_steps(
    *,
    steps,
    eligible_event_count: int,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    if eligible_event_count > 0:
        counts["forecast_eligible_event"] = eligible_event_count
    step_list = list(steps or [])
    if not step_list:
        if eligible_event_count > 0:
            counts["forecast_cycle_input_not_built"] = eligible_event_count
        return counts
    cycle_input_count = sum(len(getattr(step, "cycle_inputs", []) or []) for step in step_list)
    expected_input_count = eligible_event_count * len(step_list)
    if cycle_input_count > 0:
        counts["forecast_cycle_input_built"] = cycle_input_count
    if expected_input_count > cycle_input_count:
        counts["forecast_cycle_input_not_built"] = expected_input_count - cycle_input_count
    for step in step_list:
        for cycle_input in getattr(step, "cycle_inputs", []) or []:
            if getattr(cycle_input, "breakout_only", False):
                counts["forecast_breakout_only_input"] = counts.get("forecast_breakout_only_input", 0) + 1
            elif getattr(cycle_input, "allow_buy_no", False):
                counts["forecast_ordinary_buy_no_input"] = (
                    counts.get("forecast_ordinary_buy_no_input", 0) + 1
                )
    return counts


def _format_same_day_no_skip_counts(counts: Mapping[str, int]) -> str:
    filtered = {reason: count for reason, count in counts.items() if count}
    if not filtered:
        return "none"
    return ",".join(f"{reason}={count}" for reason, count in sorted(filtered.items()))


def _log_live_cycle_stage_telemetry(
    logger,
    *,
    mode: str,
    cycle_number: int,
    eligible_event_count: int,
    prepared_step_count: int,
    maintenance_input_count: int,
    breakout_watch_count: int,
    same_day_no_skip_counts: Mapping[str, int] | None = None,
    ordinary_buy_no_path_counts: Mapping[str, int] | None = None,
    total_elapsed_ms: float,
    stages: list[tuple[str, float]],
) -> None:
    skip_counts = _merge_same_day_no_skip_counts(same_day_no_skip_counts)
    path_counts = _merge_same_day_no_skip_counts(ordinary_buy_no_path_counts)
    if (
        logger is None
        or (
            total_elapsed_ms < _LIVE_CYCLE_TELEMETRY_SLOW_MS
            and not skip_counts
            and not path_counts
        )
    ):
        return
    logger.info(
        "live cycle 埋点：mode=%s cycle=%s eligible=%s steps=%s maintenance_inputs=%s "
        "breakout_watch=%s same_day_no_skips=%s ordinary_no_path=%s total_ms=%.1f stages[%s]",
        mode,
        cycle_number,
        eligible_event_count,
        prepared_step_count,
        maintenance_input_count,
        breakout_watch_count,
        _format_same_day_no_skip_counts(skip_counts),
        _format_same_day_no_skip_counts(path_counts),
        total_elapsed_ms,
        _format_stage_timings(stages),
    )


def _resume_requested() -> bool:
    value = os.environ.get("TEMPERATURE_LIVE_DAEMON_RESUME")
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes"}


def _live_forecast_build_max_workers(item_count: int) -> int | None:
    if item_count <= 1:
        return None
    return min(_LIVE_FORECAST_BUILD_MAX_WORKERS, item_count)


def _normalize_collateral_balance(payload: dict[str, object], value: object) -> Decimal:
    amount = parse_decimal(value)
    if isinstance(payload.get("allowances"), dict):
        text = str(value).strip()
        if text and text.lstrip("-").isdigit():
            return amount / _USDC_SCALE
    return amount


def _extract_collateral_balance(payload: object) -> Decimal | None:
    if not isinstance(payload, dict):
        return None
    for key in ("available", "balance", "balance_available", "available_balance"):
        value = payload.get(key)
        if value not in {None, ""}:
            return _normalize_collateral_balance(payload, value)
    return None


def _format_balance(value: Decimal | None) -> str:
    if value is None:
        return "未知"
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return str(int(normalized))
    return format(normalized, "f")


def _extract_positions_value(payload: object) -> Decimal | None:
    if not isinstance(payload, list) or not payload:
        return None
    first = payload[0]
    if not isinstance(first, dict):
        return None
    value = first.get("value")
    if value in (None, ""):
        return None
    return parse_decimal(value)


def _is_local_forecast_cycle_boundary(timestamp: datetime) -> bool:
    local_timestamp = timestamp.astimezone()
    return (
        local_timestamp.minute % 10 == 0
        and local_timestamp.second == 0
        and local_timestamp.microsecond == 0
    )


def _normalize_city_name(city_name: str) -> str:
    return " ".join(str(city_name).split()).casefold()


def _unique_token_ids(token_ids) -> list[str]:
    unique: list[str] = []
    seen: set[str] = set()
    for token_id in token_ids:
        token = str(token_id or "")
        if not token or token in seen:
            continue
        seen.add(token)
        unique.append(token)
    return unique


def _blacklisted_city_names(strategy_config) -> set[str]:
    return {
        _normalize_city_name(city_name)
        for city_name in strategy_config.universe.blacklist_cities
    }


def _as_maintenance_watch_cycle_inputs(
    cycle_inputs: list[TemperaturePaperCycleInput],
) -> list[TemperaturePaperCycleInput]:
    return [
        cycle_input.model_copy(
            deep=True,
            update={
                "maintenance_only": True,
                "allow_ordinary_buy_no_entry_during_maintenance": True,
            },
        )
        for cycle_input in cycle_inputs
    ]


def _as_breakout_maintenance_watch_cycle_inputs(
    cycle_inputs: list[TemperaturePaperCycleInput],
) -> list[TemperaturePaperCycleInput]:
    return [
        cycle_input.model_copy(
            deep=True,
            update={
                "maintenance_only": True,
                "allow_ordinary_buy_no_entry_during_maintenance": False,
                "skip_inventory_maintenance": False,
            },
        )
        for cycle_input in cycle_inputs
    ]


def _merge_maintenance_watch_cycle_inputs(
    *,
    existing: list[TemperaturePaperCycleInput],
    additional: list[TemperaturePaperCycleInput],
) -> list[TemperaturePaperCycleInput]:
    merged: dict[tuple[str, str, str], TemperaturePaperCycleInput] = {
        (
            cycle_input.event.city_key,
            cycle_input.event.target_date.isoformat(),
            cycle_input.event.market_event_id,
        ): cycle_input.model_copy(deep=True)
        for cycle_input in existing
    }
    for cycle_input in additional:
        key = (
            cycle_input.event.city_key,
            cycle_input.event.target_date.isoformat(),
            cycle_input.event.market_event_id,
        )
        merged.setdefault(key, cycle_input.model_copy(deep=True))
    return [merged[key] for key in sorted(merged)]


def _breakout_output_has_submitted_entry(output) -> bool:
    execution_result = getattr(output, "execution_result", None)
    if execution_result is None:
        return False
    for intent_result in getattr(execution_result, "intent_results", []) or []:
        intent = getattr(intent_result, "intent", None)
        if intent is None or not _is_entry_intent(intent):
            continue
        if _was_order_submitted(intent_result) or _was_order_filled(intent_result):
            return True
    return False


def _successful_breakout_signal_keys(output) -> set[str]:
    execution_result = getattr(output, "execution_result", None)
    if execution_result is None:
        return set()
    event = getattr(getattr(output, "cycle_input", None), "event", None)
    market_event_id = None if event is None else getattr(event, "market_event_id", None)
    if not market_event_id:
        return set()
    successful_signal_keys: set[str] = set()
    for intent_result in getattr(execution_result, "intent_results", []) or []:
        intent = getattr(intent_result, "intent", None)
        if intent is None or not _is_entry_intent(intent):
            continue
        if not (_was_order_submitted(intent_result) or _was_order_filled(intent_result)):
            continue
        if getattr(intent, "reason", None) == "buy_no_same_day_new_high_breakout_entry":
            successful_signal_keys.add(_breakout_signal_key(market_event_id, "new_high"))
    return successful_signal_keys


def _filter_maintenance_watch_events(
    *,
    events: list[TemperatureMarketEvent],
    now: datetime,
    strategy_config,
) -> list[TemperatureMarketEvent]:
    filtered_events: list[TemperatureMarketEvent] = []
    blacklisted_city_names = _blacklisted_city_names(strategy_config)
    for event in events:
        if _normalize_city_name(event.city_key) in blacklisted_city_names:
            continue
        local_today = now.astimezone(ZoneInfo(event.timezone)).date()
        days_ahead = (event.target_date - local_today).days
        if days_ahead != 0:
            continue
        allow_buy_yes = strategy_config.execution.buy_yes
        allow_buy_no = strategy_config.execution.buy_no and days_ahead == 0
        if not allow_buy_yes and not allow_buy_no:
            continue
        filtered_events.append(event)
    return filtered_events


class TemperatureLiveCycleReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cycle_number: int
    started_at: str
    finished_at: str
    step_count: int
    discovery_mode: str
    configured_city_filter_count: int
    global_top_k_buckets: int
    resolved_city_count: int
    eligible_event_count: int
    rejected_event_count: int
    session_run_id: str | None = None
    city_results: list[TemperatureAutomationCityResult] = Field(default_factory=list)
    reconciliation_healthy: bool | None = None
    reconciliation_actions: list[str] = Field(default_factory=list)
    reconciliation_mismatch_count: int = 0
    screened_buy_yes_count: int = 0
    approved_buy_no_count: int = 0
    same_day_no_skip_counts: dict[str, int] = Field(default_factory=dict)
    ordinary_buy_no_path_counts: dict[str, int] = Field(default_factory=dict)
    yes_band_paper_counts: dict[str, int] = Field(default_factory=dict)
    pre_breakout_paper_counts: dict[str, int] = Field(default_factory=dict)
    submitted_entry_count: int = 0
    filled_entry_count: int = 0
    submitted_exit_count: int = 0
    filled_exit_count: int = 0
    settlement: SettlementReport | None = None
    intent_rows: list[TemperatureIntentLogRow] = Field(default_factory=list)
    catalog_warnings: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _breakout_signal_key(market_event_id: str, signal_type: str) -> str:
    return f"{market_event_id}::{signal_type}"


def _to_fahrenheit(value_c: Decimal) -> Decimal:
    return (value_c * Decimal("9") / Decimal("5")) + Decimal("32")


def _to_celsius(value_f: Decimal) -> Decimal:
    return (value_f - Decimal("32")) * Decimal("5") / Decimal("9")


def _format_breakout_temperature(
    *,
    event: TemperatureMarketEvent,
    value_c: Decimal | None,
    value_ref: Decimal | None,
    value_source_unit: str | None = None,
) -> str:
    if not event.buckets:
        return "" if value_c is None else str(value_c.normalize())
    reference_unit = (event.buckets[0].reference_unit or "C").upper()
    source_unit = str(value_source_unit or "C").upper()
    if reference_unit == "F":
        if source_unit == "F":
            value = value_ref
            if value is None and value_c is not None:
                value = _to_fahrenheit(value_c)
        else:
            value_in_c = value_c if value_c is not None else value_ref
            value = None if value_in_c is None else _to_fahrenheit(value_in_c)
    else:
        if source_unit == "F":
            if value_c is not None:
                value = value_c
            else:
                value = None if value_ref is None else _to_celsius(value_ref)
        else:
            value = value_c if value_c is not None else value_ref
    if value is None:
        return ""
    normalized = value.normalize()
    rendered = str(int(normalized)) if normalized == normalized.to_integral_value() else format(normalized, "f")
    return f"{rendered}°{reference_unit}"


def _breakout_observation_signature(observation: OfficialObservationSnapshot | None) -> tuple[str, ...] | None:
    if observation is None or observation.status != "success":
        return None
    latest_point = observation.hourly_points[-1] if observation.hourly_points else None
    return (
        "" if latest_point is None else latest_point.ts_utc.isoformat(),
        "" if observation.latest_observed_temp_c is None else str(observation.latest_observed_temp_c),
        "" if observation.observed_high_c is None else str(observation.observed_high_c),
        "" if observation.observed_high_bucket_c is None else str(observation.observed_high_bucket_c),
        "" if observation.new_high_at is None else observation.new_high_at.isoformat(),
    )


def _observation_data_age_seconds(
    *,
    observation: OfficialObservationSnapshot | None,
    reference_time: datetime,
) -> float | None:
    if observation is None or observation.status != "success":
        return None
    latest_observed_at = observation.latest_observed_at
    if latest_observed_at is None and observation.hourly_points:
        latest_observed_at = observation.hourly_points[-1].ts_utc
    if latest_observed_at is None:
        return None
    return max(0.0, (reference_time - latest_observed_at).total_seconds())


def _format_ms_stats(samples: list[float]) -> str:
    if not samples:
        return "n=0"
    sorted_samples = sorted(samples)
    sample_count = len(sorted_samples)
    p50 = sorted_samples[(sample_count - 1) // 2]
    p90 = sorted_samples[min(sample_count - 1, int((sample_count - 1) * 0.9))]
    return f"n={sample_count} p50={p50:.1f} p90={p90:.1f} max={sorted_samples[-1]:.1f}"


def _format_second_stats(samples: list[float]) -> str:
    if not samples:
        return "n=0"
    sorted_samples = sorted(samples)
    sample_count = len(sorted_samples)
    p50 = sorted_samples[(sample_count - 1) // 2]
    p90 = sorted_samples[min(sample_count - 1, int((sample_count - 1) * 0.9))]
    return f"n={sample_count} p50={p50:.1f}s p90={p90:.1f}s max={sorted_samples[-1]:.1f}s"


def _breakout_observation_sort_key(
    *,
    source_label: str,
    data_age_seconds: float | None,
) -> tuple[int, float, int]:
    return (
        1 if data_age_seconds is None else 0,
        float("inf") if data_age_seconds is None else data_age_seconds,
        0 if source_label == "noaa" else 1,
    )


def _max_signal_times(*signal_maps: dict[str, datetime]) -> dict[str, datetime]:
    merged: dict[str, datetime] = {}
    for signal_map in signal_maps:
        for signal_type, signal_at in signal_map.items():
            current = merged.get(signal_type)
            if current is None or signal_at > current:
                merged[signal_type] = signal_at
    return merged


def _should_log_breakout_prepare_telemetry(
    *,
    total_elapsed_ms: float,
    signal_type_count: int = 0,
    cycle_input_count: int = 0,
    noaa_timeout_count: int = 0,
    deferred_retry_count: int = 0,
) -> bool:
    return (
        signal_type_count > 0
        or cycle_input_count > 0
        or noaa_timeout_count > 0
        or deferred_retry_count > 0
        or total_elapsed_ms >= _BREAKOUT_TELEMETRY_SLOW_MS
    )


def _should_log_breakout_execute_telemetry(
    *,
    submitted_output_count: int,
    total_elapsed_ms: float,
) -> bool:
    return submitted_output_count > 0 or total_elapsed_ms >= _BREAKOUT_TELEMETRY_SLOW_MS


class TemperatureLiveDaemonReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    final_status: str
    stop_reason: str | None = None
    cycle_count: int
    cycles: list[TemperatureLiveCycleReport]
    errors: list[str]
    started_at: str
    finished_at: str
    transition_count: int


class _PersistedLiveMaintenanceState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    last_forecast_cycle_at: datetime | None = None
    cycle_inputs: list[TemperaturePaperCycleInput] = Field(default_factory=list)
    breakout_watch_inputs: list["_PersistedLiveBreakoutWatchInput"] = Field(default_factory=list)
    last_breakout_poll_at: datetime | None = None
    breakout_processed_signal_times: dict[str, datetime] = Field(default_factory=dict)


class _PersistedLiveBreakoutWatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: TemperatureMarketEvent
    city_profile: TemperatureCityProfile


@dataclass(frozen=True, slots=True)
class TemperatureLiveDaemonConfig:
    enabled: bool
    cycle_interval_seconds: int
    cycle_jitter_seconds: int
    failure_backoff_seconds: int
    failure_backoff_max_seconds: int
    max_consecutive_failures: int
    step_count: int
    auto_redeem: bool
    breakout_poll_seconds: int
    breakout_universe_refresh_seconds: int
    align_start_to_hour: bool = True


@dataclass(frozen=True, slots=True)
class _PreparedBreakoutSession:
    cycle_inputs: tuple[TemperaturePaperCycleInput, ...]
    breakout_signal_times: dict[str, datetime]
    baseline_cycle_inputs_by_event_id: dict[str, TemperaturePaperCycleInput]


@dataclass(frozen=True, slots=True)
class _BreakoutCycleBuildResult:
    cycle_input: TemperaturePaperCycleInput | None
    elapsed_ms: float


@dataclass(frozen=True, slots=True)
class _BreakoutNoaaFetchResult:
    observation: OfficialObservationSnapshot | None
    trading_guard: tuple[bool, str | None, str | None] | None
    elapsed_ms: float
    data_age_seconds: float | None


class EnvDrivenTemperatureLiveCycleRunner:
    def __init__(
        self,
        context: BootstrapContext,
        *,
        stop_requested=None,
        stack: TemperatureLiveStack | None = None,
    ) -> None:
        self._context = context
        self._stop_requested = stop_requested or (lambda: False)
        self._stack = stack or build_temperature_live_stack(context)
        self._ledger = PaperExecutionLedger()
        self._exposure = TemperatureExposureSnapshot()
        self._exposure_builder = TemperatureExposureBuilder()
        self._tracked_events_by_id: dict[str, TemperatureMarketEvent] = {}
        self._maintenance_cycle_inputs: list[TemperaturePaperCycleInput] = []
        self._breakout_watch_inputs: list[_PersistedLiveBreakoutWatchInput] = []
        self._last_breakout_poll_at: datetime | None = None
        self._last_breakout_universe_refresh_at: datetime | None = None
        self._breakout_processed_signal_times: dict[str, datetime] = {}
        self._breakout_observation_retry_after: dict[str, datetime] = {}
        self._breakout_observation_signatures: dict[str, tuple[str, ...]] = {}
        self._breakout_build_executor = ThreadPoolExecutor(
            max_workers=_BREAKOUT_BUILD_MAX_WORKERS,
            thread_name_prefix="temperature-breakout-build",
        )
        self._breakout_noaa_executor = ThreadPoolExecutor(
            max_workers=_BREAKOUT_NOAA_MAX_WORKERS,
            thread_name_prefix="temperature-breakout-noaa",
        )
        self._breakout_build_futures: dict[str, Future[_BreakoutCycleBuildResult]] = {}
        self._breakout_build_watch_inputs: dict[str, _PersistedLiveBreakoutWatchInput] = {}
        self._breakout_noaa_futures: dict[str, Future[_BreakoutNoaaFetchResult]] = {}
        forecast_service = getattr(self._stack, "forecast_service", None)
        injected_observation_service = getattr(forecast_service, "_observation_service", None)
        injected_fetch = getattr(injected_observation_service, "fetch", None)
        if callable(injected_fetch) and not isinstance(
            injected_observation_service,
            TemperatureOfficialObservationService,
        ):
            # Respect test/runtime injected observation service hooks.
            self._breakout_noaa_observation_service = injected_observation_service
        else:
            # Keep NOAA breakout fetches on an independent low-timeout client.
            self._breakout_noaa_observation_service = TemperatureOfficialObservationService(
                http_client=httpx.Client(
                    timeout=_BREAKOUT_NOAA_FETCH_TIMEOUT_SECONDS,
                    headers={"User-Agent": "Mozilla/5.0 pm-temperature-bot"},
                    limits=httpx.Limits(
                        max_connections=_BREAKOUT_NOAA_MAX_WORKERS,
                        max_keepalive_connections=_BREAKOUT_NOAA_MAX_WORKERS,
                    ),
                )
            )
        self._last_forecast_cycle_at = None
        self._maintenance_hour_start = None
        self._next_cycle_mode = "global_scan"
        self._state_lock = threading.RLock()
        self._execution_lock = threading.RLock()
        self._orderbook_lock = threading.RLock()
        self._breakout_marketdata_lock = threading.RLock()
        self._global_scan_inflight = False
        self._breakout_universe_refresh_inflight = False
        self._main_loop_breakout_poll_enabled = True
        self._fee_rate_fallback_logged_token_ids: set[str] = set()
        self._orderbook_cache = (
            None
            if getattr(self._stack, "public_client", None) is None
            else LocalOrderBookCache(self._stack.public_client)
        )
        self._breakout_orderbook_cache = self._build_breakout_orderbook_cache()
        self._breakout_orderbook_ws = self._build_breakout_orderbook_ws()
        self._breakout_orderbook_ws_cache = BreakoutTopBookCache()
        self._breakout_orderbook_ws_token_ids: set[str] = set()
        self._same_day_no_anchor_states: dict[str, TemperatureSameDayNoAnchorState] = (
            self._load_same_day_no_anchor_states()
        )
        bootstrap_now = utc_now()
        restored_maintenance_state = self._restore_persisted_maintenance_state(bootstrap_now)
        self._config = TemperatureLiveDaemonConfig(
            enabled=context.env_settings.polymarket_automation_enabled,
            cycle_interval_seconds=_FORECAST_CYCLE_INTERVAL_SECONDS,
            cycle_jitter_seconds=max(context.env_settings.polymarket_automation_cycle_jitter_seconds, 0),
            failure_backoff_seconds=max(context.env_settings.polymarket_automation_failure_backoff_seconds, 0),
            failure_backoff_max_seconds=max(
                context.env_settings.polymarket_automation_failure_backoff_max_seconds,
                0,
            ),
            max_consecutive_failures=max(
                context.env_settings.polymarket_automation_max_consecutive_failures,
                1,
            ),
            step_count=1,
            auto_redeem=context.env_settings.polymarket_automation_auto_redeem_enabled,
            breakout_poll_seconds=max(
                context.env_settings.polymarket_temperature_breakout_poll_seconds,
                1,
            ),
            breakout_universe_refresh_seconds=max(
                context.env_settings.polymarket_temperature_breakout_universe_refresh_seconds,
                1,
            ),
            align_start_to_hour=not _resume_requested() and not restored_maintenance_state,
        )

    def _load_same_day_no_anchor_states(self) -> dict[str, TemperatureSameDayNoAnchorState]:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return {}
        return run_state_store.load_same_day_no_anchor_states()

    def _reset_runtime_state(self) -> None:
        with self._state_lock:
            self._ledger = PaperExecutionLedger()
            self._exposure = TemperatureExposureSnapshot()
            self._tracked_events_by_id = {}
            self._maintenance_cycle_inputs = []
            self._breakout_watch_inputs = []
            self._last_breakout_poll_at = None
            self._last_breakout_universe_refresh_at = None
            self._breakout_processed_signal_times = {}
            self._breakout_observation_retry_after = {}
            self._breakout_observation_signatures = {}
            for future in self._breakout_build_futures.values():
                future.cancel()
            self._breakout_build_futures = {}
            self._breakout_build_watch_inputs = {}
            for future in self._breakout_noaa_futures.values():
                future.cancel()
            self._breakout_noaa_futures = {}
            self._last_forecast_cycle_at = None
            self._maintenance_hour_start = None
            self._next_cycle_mode = "global_scan"
            self._same_day_no_anchor_states = self._load_same_day_no_anchor_states()
            self._global_scan_inflight = False
            self._breakout_universe_refresh_inflight = False
            self._breakout_orderbook_ws_cache = BreakoutTopBookCache()
            self._breakout_orderbook_ws_token_ids = set()
        self._disconnect_breakout_orderbook_ws()
        self._restore_persisted_maintenance_state(utc_now())

    def _load_persisted_maintenance_state(self) -> _PersistedLiveMaintenanceState | None:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return None
        raw_state = run_state_store.load_live_maintenance_state()
        if not raw_state:
            return None
        try:
            return _PersistedLiveMaintenanceState.model_validate(raw_state)
        except Exception:
            return None

    def _restore_persisted_maintenance_state(self, now: datetime) -> bool:
        persisted_state = self._load_persisted_maintenance_state()
        if (
            persisted_state is None
            or persisted_state.last_forecast_cycle_at is None
            or not persisted_state.cycle_inputs
        ):
            return False
        maintenance_hour_start = _local_forecast_cycle_start(persisted_state.last_forecast_cycle_at)
        if (
            _local_forecast_cycle_start(now) != maintenance_hour_start
            or _is_local_forecast_cycle_boundary(now)
        ):
            return False
        with self._state_lock:
            self._last_forecast_cycle_at = persisted_state.last_forecast_cycle_at
            self._maintenance_hour_start = maintenance_hour_start
            self._maintenance_cycle_inputs = _as_maintenance_watch_cycle_inputs(
                persisted_state.cycle_inputs
            )
            self._breakout_watch_inputs = [
                watch_input.model_copy(deep=True)
                for watch_input in persisted_state.breakout_watch_inputs
            ]
            self._last_breakout_poll_at = persisted_state.last_breakout_poll_at
            self._last_breakout_universe_refresh_at = now
            self._breakout_processed_signal_times = dict(
                persisted_state.breakout_processed_signal_times
            )
            self._tracked_events_by_id = {
                cycle_input.event.market_event_id: cycle_input.event.model_copy(deep=True)
                for cycle_input in self._maintenance_cycle_inputs
            }
            for watch_input in self._breakout_watch_inputs:
                self._tracked_events_by_id.setdefault(
                    watch_input.event.market_event_id,
                    watch_input.event.model_copy(deep=True),
                )
            self._next_cycle_mode = "t1_maintenance"
        return True

    def recover_from_error(self, error: Exception) -> None:
        del error
        self._reset_runtime_state()

    def close(self) -> None:
        self._disconnect_breakout_orderbook_ws()

    @property
    def config(self) -> TemperatureLiveDaemonConfig:
        return self._config

    def stop_reason(self) -> str | None:
        if self._stop_requested():
            return "manual_stop"
        if self._kill_switch_active():
            return "kill_switch_active"
        return None

    def next_wait_seconds(self, now=None) -> int:
        reference_time = now or utc_now()
        if self._should_run_forecast_cycle(reference_time):
            return 0
        seconds_until_next_hour = _seconds_until_next_forecast_cycle(reference_time)
        scheduled_mode = self._scheduled_discovery_mode(reference_time)
        if scheduled_mode == "global_scan":
            if (
                self._last_forecast_cycle_at is not None
                and _local_forecast_cycle_start(reference_time)
                > _local_forecast_cycle_start(self._last_forecast_cycle_at)
            ):
                return 0
            return seconds_until_next_hour
        if scheduled_mode == "breakout_poll":
            breakout_wait_seconds = self._seconds_until_breakout_poll(reference_time)
            if breakout_wait_seconds is None:
                return seconds_until_next_hour
            return min(seconds_until_next_hour, breakout_wait_seconds)

        t1_seconds = self._stack.strategy_config.execution.t1_seconds
        if t1_seconds >= seconds_until_next_hour:
            wait_seconds = seconds_until_next_hour
        elif (
            seconds_until_next_hour - t1_seconds
            <= _TOP_OF_FORECAST_CYCLE_GUARD_SECONDS
        ):
            wait_seconds = seconds_until_next_hour
        else:
            wait_seconds = t1_seconds
        breakout_wait_seconds = self._seconds_until_breakout_poll(reference_time)
        if breakout_wait_seconds is None:
            return wait_seconds
        return min(wait_seconds, breakout_wait_seconds)

    def should_log_next_wait(self, now=None) -> bool:
        reference_time = now or utc_now()
        wait_seconds = self.next_wait_seconds(reference_time)
        if wait_seconds <= 0:
            return True
        return self._should_run_forecast_cycle(reference_time + timedelta(seconds=wait_seconds))

    def planned_discovery_mode(self, now=None) -> str:
        reference_time = now or utc_now()
        return self._scheduled_discovery_mode(reference_time)

    def run_cycle(self, cycle_number: int) -> TemperatureLiveCycleReport:
        self._raise_if_stopping("cycle bootstrap")
        started_at = utc_now()
        scheduled_mode = self._scheduled_discovery_mode(started_at)
        if scheduled_mode == "global_scan":
            report = self._run_forecast_cycle(cycle_number=cycle_number, started_at=started_at)
        elif scheduled_mode == "breakout_poll":
            report = self._run_breakout_poll_only_cycle(
                cycle_number=cycle_number,
                started_at=started_at,
            )
        else:
            report = self._run_maintenance_cycle(cycle_number=cycle_number, started_at=started_at)
        if (
            self._last_forecast_cycle_at is not None
            and _local_forecast_cycle_start(utc_now())
            > _local_forecast_cycle_start(self._last_forecast_cycle_at)
        ):
            return report
        if scheduled_mode != "breakout_poll" and self._breakout_poll_due(started_at):
            if not self._main_loop_breakout_poll_enabled:
                return report
            self._raise_if_stopping("breakout poll")
            self._refresh_breakout_watch_inputs(started_at=started_at)
            breakout_session_result = self._run_breakout_cycle(
                cycle_number=cycle_number,
                started_at=started_at,
            )
            report = self._merge_breakout_cycle_report(
                report=report,
                session_result=breakout_session_result,
            )
        return report

    def _apply_official_observation_resolutions(
        self,
        *,
        cycle_outputs,
        now: datetime,
    ) -> None:
        resolution_service = getattr(self._stack, "observation_resolution_service", None)
        if resolution_service is None:
            return
        resolution_result = resolution_service.apply(
            ledger=self._ledger,
            cycle_outputs=list(cycle_outputs),
            now=now,
        )
        self._ledger = resolution_result.ledger

    def _run_forecast_cycle(
        self,
        *,
        cycle_number: int,
        started_at,
    ) -> TemperatureLiveCycleReport:
        stage_timer = _CycleStageTimer()
        self._log_balance_snapshot()
        automation_service = self._stack.automation_service
        session_service = getattr(self._stack, "session_service", None)
        discovery_result = None
        prepared_steps = None
        prepared_step_count = 0
        use_split_global_scan = (
            session_service is not None
            and
            callable(getattr(automation_service, "discover_once", None))
            and callable(getattr(session_service, "build_forecast_t1_steps", None))
            and callable(getattr(session_service, "run_timeline", None))
        )
        # Hold the global-scan marker across discovery so the background breakout
        # thread does not race the top-of-cycle forecast path.
        with self._state_lock:
            self._global_scan_inflight = True
        try:
            if use_split_global_scan:
                discovery_result = automation_service.discover_once(
                    strategy_config=self._stack.strategy_config,
                    now=started_at,
                )
                stage_timer.mark("discover")
                if discovery_result.eligible_events:
                    prepared_steps = session_service.build_forecast_t1_steps(
                        strategy_config=self._stack.strategy_config,
                        events=discovery_result.eligible_events,
                        cities_by_key=discovery_result.cities_by_key,
                        now=started_at,
                        step_count=self._config.step_count,
                    )
                    prepared_step_count = len(prepared_steps)
                    stage_timer.mark("build_steps")

            reconciliation_healthy = None
            reconciliation_actions: list[str] = []
            reconciliation_mismatch_count = 0
            settlement = None
            current_events = []
            with self._execution_lock:
                pre_reconciliation = self._stack.live_reconciliation_service.reconcile(
                    ledger=self._ledger,
                    now=started_at,
                )
                self._ledger = pre_reconciliation.ledger
                pre_cycle_exposure = self._exposure_builder.from_observed_portfolio(
                    observed=pre_reconciliation.observed,
                    previous=self._exposure,
                )
                exposure_events = list(self._tracked_events_by_id.values())
                if not exposure_events and discovery_result is not None:
                    exposure_events = list(discovery_result.eligible_events)
                if exposure_events:
                    pre_cycle_exposure = self._exposure_builder.from_ledger(
                        ledger=self._ledger,
                        events=exposure_events,
                        previous=pre_cycle_exposure,
                    )
                self._exposure = self._with_live_available_balance(pre_cycle_exposure)
                stage_timer.mark("pre_reconcile")
                if use_split_global_scan:
                    session_result = None
                    if prepared_steps:
                        # Keep discovery YES quotes on the split global scan path,
                        # but require live NO quotes wherever buy_no logic uses them.
                        prepared_steps = self._overlay_live_no_orderbooks_for_steps(prepared_steps)
                        stage_timer.mark("overlay_orderbooks")
                        session_result = session_service.run_timeline(
                            strategy_config=self._stack.strategy_config,
                            steps=prepared_steps,
                            run_id=f"temperature-live-daemon-{cycle_number}",
                            export_replay_dataset=False,
                            initial_ledger=self._ledger,
                            initial_exposure=self._exposure,
                            initial_same_day_no_anchor_states=self._same_day_no_anchor_states,
                        )
                        stage_timer.mark("run_timeline")
                    result = TemperaturePaperAutomationResult(
                        city_results=discovery_result.city_results if discovery_result is not None else [],
                        catalog_snapshots=(
                            discovery_result.catalog_snapshots if discovery_result is not None else []
                        ),
                        eligible_event_count=(
                            len(discovery_result.eligible_events) if discovery_result is not None else 0
                        ),
                        session_result=session_result,
                    )
                else:
                    result = automation_service.run_once(
                        strategy_config=self._stack.strategy_config,
                        now=started_at,
                        step_count=self._config.step_count,
                        run_id=f"temperature-live-daemon-{cycle_number}",
                        export_replay_dataset=False,
                        initial_ledger=self._ledger,
                        initial_exposure=self._exposure,
                        initial_same_day_no_anchor_states=self._same_day_no_anchor_states,
                    )
                    stage_timer.mark("run_once")
                if result.session_result is not None:
                    self._ledger = result.session_result.batch_result.ledger.model_copy(deep=True)
                    self._exposure = result.session_result.batch_result.exposure.model_copy(deep=True)
                    self._same_day_no_anchor_states = {
                        market_event_id: state.model_copy(deep=True)
                        for market_event_id, state in result.session_result.same_day_no_anchor_states.items()
                    }
                    current_events = [
                        output.cycle_input.event
                        for output in result.session_result.batch_result.outputs
                    ]
                    for event in current_events:
                        self._tracked_events_by_id[event.market_event_id] = event
                    self._apply_official_observation_resolutions(
                        cycle_outputs=result.session_result.batch_result.outputs,
                        now=started_at,
                    )
                    stage_timer.mark("apply_resolution")
                    self._maintenance_cycle_inputs = self._build_maintenance_watch_inputs(
                        automation_result=result,
                        started_at=started_at,
                    )
                    stage_timer.mark("maintenance_watch")
                    self._breakout_watch_inputs = self._build_breakout_watch_inputs(
                        automation_result=result,
                        started_at=started_at,
                    )
                    stage_timer.mark("breakout_watch")
                    reconciliation = self._stack.live_reconciliation_service.reconcile(
                        ledger=self._ledger,
                        now=started_at,
                    )
                    self._ledger = reconciliation.ledger
                    reconciliation_healthy = reconciliation.reconciliation.snapshot.healthy
                    reconciliation_actions = list(reconciliation.reconciliation.snapshot.actions)
                    reconciliation_mismatch_count = len(
                        reconciliation.reconciliation.snapshot.position_size_mismatches
                    )
                    stage_timer.mark("post_reconcile")
                else:
                    self._maintenance_cycle_inputs = []
                    self._breakout_watch_inputs = []
                    self._breakout_processed_signal_times = {}
                    stage_timer.mark("clear_watch")
                if self._config.auto_redeem:
                    self._raise_if_stopping("settlement watcher")
                    settlement = self._stack.settlement_service.run_cycle()
                    feedback = self._stack.settlement_feedback_service.apply(
                        ledger=self._ledger,
                        settlement=settlement,
                        now=started_at,
                    )
                    self._ledger = feedback.ledger
                    stage_timer.mark("settlement")
                self._exposure = self._exposure_builder.from_ledger(
                    ledger=self._ledger,
                    events=list(self._tracked_events_by_id.values()),
                    previous=self._exposure,
                )
                stage_timer.mark("exposure")
                finished_at = utc_now()
                self._last_forecast_cycle_at = started_at
                self._maintenance_hour_start = (
                    _local_forecast_cycle_start(started_at) if self._maintenance_cycle_inputs else None
                )
                self._next_cycle_mode = (
                    "t1_maintenance" if self._maintenance_hour_start is not None else "global_scan"
                )
            self._prune_same_day_no_anchor_states(now=finished_at)
            self._persist_same_day_no_anchor_states()
            self._persist_maintenance_state()
            stage_timer.mark("persist")
            ordinary_buy_no_path_counts = _merge_same_day_no_skip_counts(
                _ordinary_buy_no_path_counts_from_forecast_steps(
                    steps=prepared_steps or [],
                    eligible_event_count=result.eligible_event_count,
                ),
                _ordinary_buy_no_path_counts_from_session_result(result.session_result),
            )
            _log_live_cycle_stage_telemetry(
                getattr(self._context, "logger", None),
                mode="global_scan",
                cycle_number=cycle_number,
                eligible_event_count=result.eligible_event_count,
                prepared_step_count=prepared_step_count,
                maintenance_input_count=len(self._maintenance_cycle_inputs),
                breakout_watch_count=len(self._breakout_watch_inputs),
                same_day_no_skip_counts=_same_day_no_skip_counts_from_session_result(
                    result.session_result
                ),
                ordinary_buy_no_path_counts=ordinary_buy_no_path_counts,
                total_elapsed_ms=stage_timer.total_ms,
                stages=stage_timer.stages,
            )
            return self._build_cycle_report(
                cycle_number=cycle_number,
                started_at=started_at,
                finished_at=finished_at,
                session_result=result.session_result,
                discovery_mode="global_scan",
                city_results=result.city_results,
                eligible_event_count=result.eligible_event_count,
                rejected_event_count=sum(len(snapshot.rejected_events) for snapshot in result.catalog_snapshots),
                catalog_warnings=_build_catalog_warnings(catalog_snapshots=result.catalog_snapshots),
                reconciliation_healthy=reconciliation_healthy,
                reconciliation_actions=reconciliation_actions,
                reconciliation_mismatch_count=reconciliation_mismatch_count,
                settlement=settlement,
                ordinary_buy_no_path_counts=ordinary_buy_no_path_counts,
            )
        finally:
            with self._state_lock:
                self._global_scan_inflight = False

    def _run_maintenance_cycle(
        self,
        *,
        cycle_number: int,
        started_at,
    ) -> TemperatureLiveCycleReport:
        stage_timer = _CycleStageTimer()
        with self._execution_lock:
            if self._last_forecast_cycle_at is None or not self._maintenance_cycle_inputs:
                raise RuntimeError("maintenance cycle requested before forecast cache is available")
            pre_reconciliation = self._stack.live_reconciliation_service.reconcile(
                ledger=self._ledger,
                now=started_at,
            )
            self._ledger = pre_reconciliation.ledger
            self._exposure = self._exposure_builder.from_observed_portfolio(
                observed=pre_reconciliation.observed,
                previous=self._exposure,
            )
            if self._tracked_events_by_id:
                self._exposure = self._exposure_builder.from_ledger(
                    ledger=self._ledger,
                    events=list(self._tracked_events_by_id.values()),
                    previous=self._exposure,
                )
            self._exposure = self._with_live_available_balance(self._exposure)
            maintenance_cycle_inputs = [
                cycle_input.model_copy(deep=True) for cycle_input in self._maintenance_cycle_inputs
            ]
            last_forecast_cycle_at = self._last_forecast_cycle_at
            stage_timer.mark("pre_reconcile")
        maintenance_inputs = _build_maintenance_cycle_inputs(
            maintenance_cycle_inputs,
            catalog_service=self._stack.catalog_service,
            now=started_at,
            t1_seconds=self._stack.strategy_config.execution.t1_seconds,
            last_forecast_cycle_at=last_forecast_cycle_at,
        )
        stage_timer.mark("build_inputs")
        maintenance_inputs = self._refresh_maintenance_forecasts(
            cycle_inputs=maintenance_inputs,
            now=started_at,
        )
        stage_timer.mark("refresh_forecasts")
        maintenance_inputs = self._overlay_live_orderbooks(maintenance_inputs)
        stage_timer.mark("overlay_orderbooks")
        with self._execution_lock:
            session_result = self._stack.session_service.run_session(
                strategy_config=self._stack.strategy_config,
                cycle_inputs=maintenance_inputs,
                now=started_at,
                run_id=f"temperature-live-daemon-maintenance-{cycle_number}",
                export_replay_dataset=False,
                initial_ledger=self._ledger,
                initial_exposure=self._exposure,
                initial_same_day_no_anchor_states=self._same_day_no_anchor_states,
            )
            stage_timer.mark("run_session")
            self._ledger = session_result.batch_result.ledger.model_copy(deep=True)
            self._exposure = session_result.batch_result.exposure.model_copy(deep=True)
            self._same_day_no_anchor_states = {
                market_event_id: state.model_copy(deep=True)
                for market_event_id, state in session_result.same_day_no_anchor_states.items()
            }
            for output in session_result.batch_result.outputs:
                self._tracked_events_by_id[output.cycle_input.event.market_event_id] = output.cycle_input.event
            self._apply_official_observation_resolutions(
                cycle_outputs=session_result.batch_result.outputs,
                now=started_at,
            )
            stage_timer.mark("apply_resolution")
            self._maintenance_cycle_inputs = _as_maintenance_watch_cycle_inputs(maintenance_inputs)
            reconciliation = self._stack.live_reconciliation_service.reconcile(
                ledger=self._ledger,
                now=started_at,
            )
            self._ledger = reconciliation.ledger
            reconciliation_healthy = reconciliation.reconciliation.snapshot.healthy
            reconciliation_actions = list(reconciliation.reconciliation.snapshot.actions)
            reconciliation_mismatch_count = len(
                reconciliation.reconciliation.snapshot.position_size_mismatches
            )
            stage_timer.mark("post_reconcile")
            finished_at = utc_now()
            if not self._maintenance_cycle_inputs:
                self._maintenance_hour_start = None
                self._next_cycle_mode = "global_scan"
            elif self._maintenance_hour_start is None:
                self._maintenance_hour_start = _local_forecast_cycle_start(started_at)
                self._next_cycle_mode = "t1_maintenance"
            elif _local_forecast_cycle_start(finished_at) > self._maintenance_hour_start:
                self._maintenance_hour_start = None
                self._next_cycle_mode = "global_scan"
            else:
                self._next_cycle_mode = "t1_maintenance"
        self._prune_same_day_no_anchor_states(now=finished_at)
        self._persist_same_day_no_anchor_states()
        self._persist_maintenance_state()
        stage_timer.mark("persist")
        ordinary_buy_no_path_counts = _ordinary_buy_no_path_counts_from_session_result(
            session_result
        )
        _log_live_cycle_stage_telemetry(
            getattr(self._context, "logger", None),
            mode="t1_maintenance",
            cycle_number=cycle_number,
            eligible_event_count=len(maintenance_inputs),
            prepared_step_count=0,
            maintenance_input_count=len(self._maintenance_cycle_inputs),
            breakout_watch_count=len(self._breakout_watch_inputs),
            same_day_no_skip_counts=_same_day_no_skip_counts_from_session_result(
                session_result
            ),
            ordinary_buy_no_path_counts=ordinary_buy_no_path_counts,
            total_elapsed_ms=stage_timer.total_ms,
            stages=stage_timer.stages,
        )
        return self._build_cycle_report(
            cycle_number=cycle_number,
            started_at=started_at,
            finished_at=finished_at,
            session_result=session_result,
            discovery_mode="t1_maintenance",
            city_results=[],
            eligible_event_count=len(maintenance_inputs),
            rejected_event_count=0,
            catalog_warnings=[],
            reconciliation_healthy=reconciliation_healthy,
            reconciliation_actions=reconciliation_actions,
            reconciliation_mismatch_count=reconciliation_mismatch_count,
            settlement=None,
            ordinary_buy_no_path_counts=ordinary_buy_no_path_counts,
        )

    def _run_breakout_poll_only_cycle(
        self,
        *,
        cycle_number: int,
        started_at: datetime,
    ) -> TemperatureLiveCycleReport:
        with self._execution_lock:
            pre_reconciliation = self._stack.live_reconciliation_service.reconcile(
                ledger=self._ledger,
                now=started_at,
            )
            self._ledger = pre_reconciliation.ledger
            self._exposure = self._exposure_builder.from_observed_portfolio(
                observed=pre_reconciliation.observed,
                previous=self._exposure,
            )
            if self._tracked_events_by_id:
                self._exposure = self._exposure_builder.from_ledger(
                    ledger=self._ledger,
                    events=list(self._tracked_events_by_id.values()),
                    previous=self._exposure,
                )

        self._refresh_breakout_watch_inputs(started_at=started_at)
        session_result = None
        if self._breakout_poll_due(started_at):
            self._raise_if_stopping("breakout poll")
            session_result = self._run_breakout_cycle(
                cycle_number=cycle_number,
                started_at=started_at,
            )

        with self._execution_lock:
            reconciliation = self._stack.live_reconciliation_service.reconcile(
                ledger=self._ledger,
                now=started_at,
            )
            self._ledger = reconciliation.ledger
            reconciliation_healthy = reconciliation.reconciliation.snapshot.healthy
            reconciliation_actions = list(reconciliation.reconciliation.snapshot.actions)
            reconciliation_mismatch_count = len(
                reconciliation.reconciliation.snapshot.position_size_mismatches
            )
            finished_at = utc_now()
        self._prune_same_day_no_anchor_states(now=finished_at)
        self._persist_same_day_no_anchor_states()
        self._persist_maintenance_state()
        return self._build_cycle_report(
            cycle_number=cycle_number,
            started_at=started_at,
            finished_at=finished_at,
            session_result=session_result,
            discovery_mode="breakout_poll",
            city_results=[],
            eligible_event_count=len(self._breakout_watch_inputs),
            rejected_event_count=0,
            catalog_warnings=[],
            reconciliation_healthy=reconciliation_healthy,
            reconciliation_actions=reconciliation_actions,
            reconciliation_mismatch_count=reconciliation_mismatch_count,
            settlement=None,
        )

    def _refresh_maintenance_forecasts(
        self,
        *,
        cycle_inputs: list[TemperaturePaperCycleInput],
        now: datetime,
    ) -> list[TemperaturePaperCycleInput]:
        forecast_cycle_builder = getattr(self._stack, "forecast_cycle_builder", None)
        logger = getattr(self._context, "logger", None)

        def refresh_one(cycle_input: TemperaturePaperCycleInput) -> TemperaturePaperCycleInput:
            requires_refresh = (
                cycle_input.maintenance_only
                and cycle_input.allow_ordinary_buy_no_entry_during_maintenance
            )
            if not requires_refresh:
                return cycle_input
            if forecast_cycle_builder is None or cycle_input.city_profile is None:
                return cycle_input.model_copy(
                    update={"allow_ordinary_buy_no_entry_during_maintenance": False}
                )
            try:
                refreshed = forecast_cycle_builder.build_cycle_input(
                    event=cycle_input.event,
                    city=cycle_input.city_profile,
                    forecast=self._stack.strategy_config.forecast,
                    now=now,
                    remaining_t1_cycles=cycle_input.remaining_t1_cycles,
                    fee_rate_bps=cycle_input.fee_rate_bps,
                    require_primary_ensemble=False,
                    include_primary_provider_audit=(
                        self._stack.strategy_config.execution.buy_no
                        and not self._stack.strategy_config.execution.buy_yes
                    ),
                )
            except Exception as exc:
                if logger is not None:
                    logger.warning(
                        "maintenance 预测刷新失败，关闭当轮新入场：%s，原因：%s",
                        cycle_input.event.market_event_id,
                        exc,
                    )
                return cycle_input.model_copy(
                    update={"allow_ordinary_buy_no_entry_during_maintenance": False}
                )
            return cycle_input.model_copy(
                update={
                    "event": refreshed.event,
                    "distribution": refreshed.distribution,
                    "forecast_snapshot": refreshed.forecast_snapshot,
                    "city_profile": refreshed.city_profile,
                }
            )

        worker_count = _live_forecast_build_max_workers(
            sum(
                1
                for cycle_input in cycle_inputs
                if (
                    cycle_input.maintenance_only
                    and cycle_input.allow_ordinary_buy_no_entry_during_maintenance
                )
            )
        )
        if worker_count is None:
            return [refresh_one(cycle_input) for cycle_input in cycle_inputs]
        with ThreadPoolExecutor(
            max_workers=worker_count,
            thread_name_prefix="temperature-maintenance-refresh",
        ) as executor:
            return list(executor.map(refresh_one, cycle_inputs))

    def _build_cycle_report(
        self,
        *,
        cycle_number: int,
        started_at,
        finished_at,
        session_result,
        discovery_mode: str,
        city_results: list[TemperatureAutomationCityResult],
        eligible_event_count: int,
        rejected_event_count: int,
        catalog_warnings: list[str],
        reconciliation_healthy,
        reconciliation_actions,
        reconciliation_mismatch_count: int,
        settlement,
        ordinary_buy_no_path_counts: Mapping[str, int] | None = None,
    ) -> TemperatureLiveCycleReport:
        warnings = list(catalog_warnings)
        warnings.extend(
            warning
            for city_result in city_results
            for warning in city_result.warnings
        )
        execution_summary = (
            build_temperature_execution_summary(session_result)
            if session_result is not None
            else TemperatureExecutionSummary()
        )
        same_day_no_skip_counts = _same_day_no_skip_counts_from_session_result(
            session_result
        )
        ordinary_buy_no_path_counts = _merge_same_day_no_skip_counts(
            ordinary_buy_no_path_counts,
            _ordinary_buy_no_path_counts_from_session_result(session_result),
        )
        yes_band_paper_counts = _yes_band_paper_counts_from_session_result(session_result)
        pre_breakout_paper_counts = _pre_breakout_paper_counts_from_session_result(session_result)
        if settlement is not None:
            warnings.extend(settlement.warnings)
        return TemperatureLiveCycleReport(
            cycle_number=cycle_number,
            started_at=started_at.isoformat(),
            finished_at=finished_at.isoformat(),
            step_count=self._config.step_count,
            discovery_mode=discovery_mode,
            configured_city_filter_count=len(self._stack.strategy_config.universe.target_cities),
            global_top_k_buckets=self._stack.strategy_config.universe.global_top_k_buckets,
            resolved_city_count=sum(1 for city_result in city_results if city_result.status == "resolved"),
            eligible_event_count=eligible_event_count,
            rejected_event_count=rejected_event_count,
            session_run_id=session_result.run.run_id if session_result is not None else None,
            city_results=city_results,
            reconciliation_healthy=reconciliation_healthy,
            reconciliation_actions=reconciliation_actions,
            reconciliation_mismatch_count=reconciliation_mismatch_count,
            screened_buy_yes_count=execution_summary.screened_buy_yes_count,
            approved_buy_no_count=execution_summary.approved_buy_no_count,
            same_day_no_skip_counts=same_day_no_skip_counts,
            ordinary_buy_no_path_counts=ordinary_buy_no_path_counts,
            yes_band_paper_counts=yes_band_paper_counts,
            pre_breakout_paper_counts=pre_breakout_paper_counts,
            submitted_entry_count=execution_summary.submitted_entry_count,
            filled_entry_count=execution_summary.filled_entry_count,
            submitted_exit_count=execution_summary.submitted_exit_count,
            filled_exit_count=execution_summary.filled_exit_count,
            settlement=settlement,
            intent_rows=execution_summary.intent_rows,
            catalog_warnings=catalog_warnings,
            warnings=warnings,
        )

    def _build_breakout_watch_inputs(
        self,
        *,
        automation_result,
        started_at: datetime,
    ) -> list[_PersistedLiveBreakoutWatchInput]:
        strategy_config = self._stack.strategy_config
        if not strategy_config.execution.buy_no or not strategy_config.execution.breakout_enabled:
            return []
        cities_by_key = {
            city_result.city_profile.city_key: city_result.city_profile
            for city_result in automation_result.city_results
            if city_result.city_profile is not None
        }
        if not cities_by_key:
            return []
        blacklisted_city_names = _blacklisted_city_names(strategy_config)
        watch_inputs_by_event_id: dict[str, _PersistedLiveBreakoutWatchInput] = {}
        for snapshot in automation_result.catalog_snapshots:
            for event in snapshot.eligible_events:
                if event.city_key not in cities_by_key:
                    continue
                if _normalize_city_name(event.city_key) in blacklisted_city_names:
                    continue
                if not self._is_same_day_wunderground_breakout_event(
                    event=event,
                    now=started_at,
                ):
                    continue
                watch_inputs_by_event_id[event.market_event_id] = _PersistedLiveBreakoutWatchInput(
                    event=event.model_copy(deep=True),
                    city_profile=cities_by_key[event.city_key].model_copy(deep=True),
                )
        return [
            watch_inputs_by_event_id[market_event_id]
            for market_event_id in sorted(watch_inputs_by_event_id)
        ]

    def _build_maintenance_watch_inputs(
        self,
        *,
        automation_result,
        started_at: datetime,
    ) -> list[TemperaturePaperCycleInput]:
        session_result = automation_result.session_result
        if session_result is None:
            return []
        fallback_inputs = _as_maintenance_watch_cycle_inputs(
            [output.cycle_input for output in session_result.batch_result.outputs]
        )
        strategy_config = self._stack.strategy_config
        if not strategy_config.execution.buy_no:
            return fallback_inputs
        forecast_cycle_builder = getattr(self._stack, "forecast_cycle_builder", None)
        if forecast_cycle_builder is None or not automation_result.catalog_snapshots:
            return fallback_inputs
        cities_by_key = {
            city_result.city_profile.city_key: city_result.city_profile
            for city_result in automation_result.city_results
            if city_result.city_profile is not None
        }
        if not cities_by_key:
            return fallback_inputs
        events_by_id: dict[str, TemperatureMarketEvent] = {}
        for snapshot in automation_result.catalog_snapshots:
            for event in snapshot.eligible_events:
                if event.city_key not in cities_by_key:
                    continue
                events_by_id[event.market_event_id] = event
        watch_events = _filter_maintenance_watch_events(
            events=list(events_by_id.values()),
            now=started_at,
            strategy_config=strategy_config,
        )
        if not watch_events:
            return fallback_inputs
        try:
            cycle_inputs = forecast_cycle_builder.build_cycle_inputs(
                events=watch_events,
                cities_by_key=cities_by_key,
                forecast=strategy_config.forecast,
                now=started_at,
                require_primary_ensemble=strategy_config.execution.buy_yes,
                include_primary_provider_audit=(
                    strategy_config.execution.buy_no
                    and not strategy_config.execution.buy_yes
                ),
                max_workers=_live_forecast_build_max_workers(len(watch_events)),
            )
        except Exception:
            return fallback_inputs
        return _as_maintenance_watch_cycle_inputs(cycle_inputs)

    def _should_run_forecast_cycle(self, now) -> bool:
        if self._last_forecast_cycle_at is None:
            return True
        return _local_forecast_cycle_start(now) > _local_forecast_cycle_start(
            self._last_forecast_cycle_at
        )

    def _scheduled_discovery_mode(self, now) -> str:
        if self._should_run_forecast_cycle(now):
            return "global_scan"
        if (
            self._next_cycle_mode == "t1_maintenance"
            and self._maintenance_hour_start is not None
            and self._maintenance_cycle_inputs
            and _local_forecast_cycle_start(now) == self._maintenance_hour_start
        ):
            return "t1_maintenance"
        if (
            self._maintenance_hour_start is not None
            and _local_forecast_cycle_start(now) > self._maintenance_hour_start
        ):
            self._maintenance_hour_start = None
            self._next_cycle_mode = "global_scan"
        if self._main_loop_breakout_poll_enabled and self._breakout_universe_refresh_supported():
            return "breakout_poll"
        return "global_scan"

    def set_main_loop_breakout_poll_enabled(self, enabled: bool) -> None:
        with self._state_lock:
            self._main_loop_breakout_poll_enabled = bool(enabled)

    def _log_fee_rate_fallback(self, token_ids: list[str]) -> None:
        logger = getattr(self._context, "logger", None)
        warning = getattr(logger, "warning", None)
        if not callable(warning):
            return
        unlogged = [
            token_id
            for token_id in token_ids
            if token_id not in self._fee_rate_fallback_logged_token_ids
        ]
        if not unlogged:
            return
        self._fee_rate_fallback_logged_token_ids.update(unlogged)
        warning(
            "temperature fee rate unavailable, using weather fallback %s bps for tokens=%s",
            _TEMPERATURE_WEATHER_FEE_RATE_BPS,
            ",".join(unlogged),
        )

    def _resolve_live_fee_rate_bps(self, token_ids, *, cache=None) -> Decimal:
        unique_token_ids = _unique_token_ids(token_ids)
        if not unique_token_ids:
            return Decimal("0")
        fee_cache = cache or self._orderbook_cache
        ensure_fee_rate_bps = getattr(fee_cache, "ensure_fee_rate_bps", None)
        if not callable(ensure_fee_rate_bps):
            return Decimal("0")
        fee_rates: list[Decimal] = []
        for token_id in unique_token_ids:
            try:
                fee_rate = Decimal(str(ensure_fee_rate_bps(token_id)))
            except Exception:
                continue
            if fee_rate > 0:
                fee_rates.append(fee_rate)
        if fee_rates:
            return max(fee_rates)
        self._log_fee_rate_fallback(unique_token_ids)
        return _TEMPERATURE_WEATHER_FEE_RATE_BPS

    def _with_live_fee_rate_bps(
        self,
        cycle_input: TemperaturePaperCycleInput,
        *,
        token_ids,
        cache=None,
    ) -> TemperaturePaperCycleInput:
        fee_rate_bps = self._resolve_live_fee_rate_bps(token_ids, cache=cache)
        if fee_rate_bps <= 0 or fee_rate_bps == cycle_input.fee_rate_bps:
            return cycle_input
        return cycle_input.model_copy(update={"fee_rate_bps": fee_rate_bps})

    def _overlay_live_orderbooks(
        self,
        cycle_inputs: list[TemperaturePaperCycleInput],
        *,
        refresh: bool = True,
    ) -> list[TemperaturePaperCycleInput]:
        if self._orderbook_cache is None or not cycle_inputs:
            return cycle_inputs
        with self._orderbook_lock:
            token_ids: list[str] = []
            for cycle_input in cycle_inputs:
                for bucket in cycle_input.event.buckets:
                    token_ids.append(bucket.primary_yes_token_id)
                    if bucket.no_token_id is not None:
                        token_ids.append(bucket.no_token_id)
            try:
                self._orderbook_cache.prefetch(token_ids, refresh=refresh)
            except Exception:
                return cycle_inputs
            refreshed_inputs: list[TemperaturePaperCycleInput] = []
            for cycle_input in cycle_inputs:
                refreshed_buckets = []
                cycle_token_ids: list[str] = []
                for bucket in cycle_input.event.buckets:
                    cycle_token_ids.append(bucket.primary_yes_token_id)
                    if bucket.no_token_id is not None:
                        cycle_token_ids.append(bucket.no_token_id)
                    updates = {}
                    try:
                        yes_book = self._get_cached_orderbook(
                            bucket.primary_yes_token_id,
                            fetch_missing=False,
                        )
                        updates["best_bid"] = yes_book.best_bid
                        updates["best_ask"] = yes_book.best_ask
                        updates["bid_levels"] = self._copy_price_levels(
                            getattr(yes_book.orderbook, "bids", ()),
                            is_bid=True,
                        )
                        updates["ask_levels"] = self._copy_price_levels(
                            getattr(yes_book.orderbook, "asks", ()),
                            is_bid=False,
                        )
                    except Exception:
                        pass
                    if bucket.no_token_id is not None:
                        updates["no_best_bid"] = None
                        updates["no_best_ask"] = None
                        updates["no_bid_levels"] = ()
                        updates["no_ask_levels"] = ()
                        try:
                            no_book = self._get_cached_orderbook(
                                bucket.no_token_id,
                                fetch_missing=False,
                            )
                            updates["no_best_bid"] = no_book.best_bid
                            updates["no_best_ask"] = no_book.best_ask
                            no_orderbook = getattr(no_book, "orderbook", None)
                            updates["no_bid_levels"] = self._copy_price_levels(
                                getattr(no_orderbook, "bids", ()),
                                is_bid=True,
                            )
                            updates["no_ask_levels"] = self._copy_price_levels(
                                getattr(no_orderbook, "asks", ()),
                                is_bid=False,
                            )
                        except Exception:
                            pass
                    refreshed_buckets.append(
                        bucket if not updates else bucket.model_copy(update=updates)
                    )
                refreshed_input = cycle_input.model_copy(
                    update={
                        "event": cycle_input.event.model_copy(update={"buckets": refreshed_buckets})
                    }
                )
                refreshed_inputs.append(
                    self._with_live_fee_rate_bps(
                        refreshed_input,
                        token_ids=cycle_token_ids,
                    )
                )
            return refreshed_inputs

    def _overlay_live_no_orderbooks(
        self,
        cycle_inputs: list[TemperaturePaperCycleInput],
        *,
        refresh: bool = True,
    ) -> list[TemperaturePaperCycleInput]:
        if self._orderbook_cache is None or not cycle_inputs:
            return cycle_inputs
        token_ids = [
            bucket.no_token_id
            for cycle_input in cycle_inputs
            for bucket in cycle_input.event.buckets
            if bucket.no_token_id is not None
        ]
        if not token_ids:
            return cycle_inputs
        with self._orderbook_lock:
            prefetched = True
            try:
                self._orderbook_cache.prefetch(token_ids, refresh=refresh)
            except Exception:
                prefetched = False
            refreshed_inputs: list[TemperaturePaperCycleInput] = []
            for cycle_input in cycle_inputs:
                refreshed_buckets = []
                cycle_token_ids: list[str] = []
                for bucket in cycle_input.event.buckets:
                    if bucket.no_token_id is None:
                        refreshed_buckets.append(bucket)
                        continue
                    cycle_token_ids.append(bucket.no_token_id)
                    updates = {
                        "no_best_bid": None,
                        "no_best_ask": None,
                        "no_bid_levels": (),
                        "no_ask_levels": (),
                    }
                    try:
                        no_book = self._get_cached_orderbook(
                            bucket.no_token_id,
                            refresh=refresh and not prefetched,
                            fetch_missing=not prefetched,
                        )
                        updates["no_best_bid"] = no_book.best_bid
                        updates["no_best_ask"] = no_book.best_ask
                        no_orderbook = getattr(no_book, "orderbook", None)
                        updates["no_bid_levels"] = self._copy_price_levels(
                            getattr(no_orderbook, "bids", ()),
                            is_bid=True,
                        )
                        updates["no_ask_levels"] = self._copy_price_levels(
                            getattr(no_orderbook, "asks", ()),
                            is_bid=False,
                        )
                    except Exception:
                        pass
                    refreshed_buckets.append(bucket.model_copy(update=updates))
                refreshed_input = cycle_input.model_copy(
                    update={
                        "event": cycle_input.event.model_copy(update={"buckets": refreshed_buckets})
                    }
                )
                refreshed_inputs.append(
                    self._with_live_fee_rate_bps(
                        refreshed_input,
                        token_ids=cycle_token_ids,
                    )
                )
            return refreshed_inputs

    def _overlay_live_orderbooks_for_steps(self, steps):
        if self._orderbook_cache is None or not steps:
            return steps
        refreshed_steps = []
        for step_index, step in enumerate(steps):
            cycle_inputs = getattr(step, "cycle_inputs", None)
            if not cycle_inputs:
                refreshed_steps.append(step)
                continue
            refreshed_cycle_inputs = self._overlay_live_orderbooks(
                list(cycle_inputs),
                refresh=step_index == 0,
            )
            if hasattr(step, "model_copy"):
                refreshed_steps.append(
                    step.model_copy(update={"cycle_inputs": refreshed_cycle_inputs})
                )
            else:
                refreshed_steps.append(
                    SimpleNamespace(
                        at=getattr(step, "at"),
                        cycle_inputs=refreshed_cycle_inputs,
                    )
                )
        return refreshed_steps

    def _overlay_live_no_orderbooks_for_steps(self, steps):
        if self._orderbook_cache is None or not steps:
            return steps
        refreshed_steps = []
        for step_index, step in enumerate(steps):
            cycle_inputs = getattr(step, "cycle_inputs", None)
            if not cycle_inputs:
                refreshed_steps.append(step)
                continue
            refreshed_cycle_inputs = self._overlay_live_no_orderbooks(
                list(cycle_inputs),
                refresh=step_index == 0,
            )
            if hasattr(step, "model_copy"):
                refreshed_steps.append(
                    step.model_copy(update={"cycle_inputs": refreshed_cycle_inputs})
                )
            else:
                refreshed_steps.append(
                    SimpleNamespace(
                        at=getattr(step, "at"),
                        cycle_inputs=refreshed_cycle_inputs,
                    )
                )
        return refreshed_steps

    def _get_cached_orderbook(
        self,
        token_id: str,
        *,
        refresh: bool = False,
        fetch_missing: bool = True,
    ):
        return self._get_cached_orderbook_from_cache(
            self._orderbook_cache,
            token_id,
            refresh=refresh,
            fetch_missing=fetch_missing,
        )

    @staticmethod
    def _get_cached_orderbook_from_cache(
        cache,
        token_id: str,
        *,
        refresh: bool = False,
        fetch_missing: bool = True,
    ):
        if cache is None:
            raise RuntimeError("orderbook cache is not configured")
        if not refresh and not fetch_missing:
            cached_getter = getattr(cache, "get_cached", None)
            if callable(cached_getter):
                return cached_getter(token_id)
            books = getattr(cache, "_books", None)
            if isinstance(books, dict):
                return books[token_id]
        getter = getattr(cache, "get")
        if refresh:
            try:
                return getter(token_id, refresh=True)
            except TypeError:
                return getter(token_id)
        return getter(token_id)

    def _build_breakout_orderbook_cache(self) -> LocalOrderBookCache | None:
        public_client = getattr(self._stack, "public_client", None)
        runtime_config = getattr(self._context, "runtime_config", None)
        polymarket_config = getattr(getattr(runtime_config, "app", None), "polymarket", None)
        clob_host = getattr(polymarket_config, "clob_host", None)
        if clob_host is None and isinstance(public_client, ClobPublicClientAdapter):
            clob_host = getattr(public_client, "_host", None)
        if clob_host:
            try:
                return LocalOrderBookCache(
                    ClobPublicClientAdapter(
                        str(clob_host),
                        timeout_s=_BREAKOUT_ORDERBOOK_FETCH_TIMEOUT_SECONDS,
                    )
                )
            except Exception:
                pass
        if public_client is None:
            return None
        return LocalOrderBookCache(public_client)

    def _build_breakout_orderbook_ws(self):
        injected_ws = getattr(self._stack, "breakout_orderbook_ws", None)
        if injected_ws is not None:
            return injected_ws
        if getattr(self._context, "runtime_config", None) is None:
            return None
        try:
            return PolymarketMarketWsAdapter()
        except Exception:
            return None

    def _disconnect_breakout_orderbook_ws(self) -> None:
        close = getattr(self._breakout_orderbook_ws, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
        self._breakout_orderbook_ws_token_ids = set()

    def _breakout_universe_no_token_ids(self) -> tuple[str, ...]:
        with self._state_lock:
            watch_inputs = [
                self._copy_breakout_watch_input(watch_input)
                for watch_input in self._breakout_watch_inputs
            ]
        token_ids: list[str] = []
        for watch_input in watch_inputs:
            for bucket in watch_input.event.buckets:
                no_token_id = bucket.no_token_id
                if no_token_id is None or no_token_id in token_ids:
                    continue
                token_ids.append(no_token_id)
        return tuple(token_ids)

    @staticmethod
    def _copy_price_levels(levels, *, is_bid: bool) -> tuple[PriceLevel, ...]:
        copied: list[PriceLevel] = []
        for level in list(levels or ()):
            price = getattr(level, "price", None)
            quantity = getattr(level, "quantity", None)
            if price is None or quantity is None:
                continue
            copied.append(
                PriceLevel(
                    price=parse_decimal(price),
                    quantity=parse_decimal(quantity),
                )
            )
        copied.sort(key=lambda level: level.price, reverse=is_bid)
        return tuple(copied[:2])

    def _sync_breakout_orderbook_ws(self) -> None:
        ws = self._breakout_orderbook_ws
        if ws is None:
            return
        target_token_ids = set(self._breakout_universe_no_token_ids())
        with self._breakout_marketdata_lock:
            if not target_token_ids:
                if self._breakout_orderbook_ws_token_ids:
                    unsubscribe = getattr(ws, "unsubscribe", None)
                    if callable(unsubscribe):
                        try:
                            unsubscribe(sorted(self._breakout_orderbook_ws_token_ids))
                        except Exception:
                            pass
                    self._breakout_orderbook_ws_cache.clear_tokens(self._breakout_orderbook_ws_token_ids)
                    self._breakout_orderbook_ws_token_ids.clear()
                return
            if not self._breakout_orderbook_ws_token_ids:
                connect = getattr(ws, "connect", None)
                subscribe_orderbooks = getattr(ws, "subscribe_orderbooks", None)
                if not callable(connect) or not callable(subscribe_orderbooks):
                    return
                try:
                    connect()
                    subscribe_orderbooks(sorted(target_token_ids))
                except Exception:
                    self._disconnect_breakout_orderbook_ws()
                    return
                self._breakout_orderbook_ws_token_ids = set(target_token_ids)
            else:
                subscribe_more = sorted(target_token_ids.difference(self._breakout_orderbook_ws_token_ids))
                unsubscribe_ids = sorted(self._breakout_orderbook_ws_token_ids.difference(target_token_ids))
                if subscribe_more:
                    subscribe = getattr(ws, "subscribe_more", None)
                    if callable(subscribe):
                        try:
                            subscribe(subscribe_more)
                        except Exception:
                            self._disconnect_breakout_orderbook_ws()
                            return
                if unsubscribe_ids:
                    unsubscribe = getattr(ws, "unsubscribe", None)
                    if callable(unsubscribe):
                        try:
                            unsubscribe(unsubscribe_ids)
                        except Exception:
                            self._disconnect_breakout_orderbook_ws()
                            return
                    self._breakout_orderbook_ws_cache.clear_tokens(unsubscribe_ids)
                self._breakout_orderbook_ws_token_ids = set(target_token_ids)
            poll_messages = getattr(ws, "poll_messages", None)
            if not callable(poll_messages):
                return
            try:
                messages = poll_messages(
                    max_messages=_BREAKOUT_ORDERBOOK_WS_POLL_MAX_MESSAGES,
                    timeout_s=_BREAKOUT_ORDERBOOK_WS_POLL_TIMEOUT_SECONDS,
                )
            except Exception:
                self._disconnect_breakout_orderbook_ws()
                return
            for message in messages or ():
                if isinstance(message, dict):
                    self._breakout_orderbook_ws_cache.apply_message(message)

    def _seed_breakout_ws_cache_from_http(self, token_ids: list[str]) -> None:
        if not token_ids:
            return
        with self._breakout_marketdata_lock:
            for cache in self._breakout_orderbook_caches():
                try:
                    self._prefetch_orderbooks(
                        cache,
                        token_ids,
                        refresh=True,
                        allow_individual_fallback=False,
                    )
                except Exception:
                    continue
                export_payloads = getattr(cache, "export_payloads", None)
                if not callable(export_payloads):
                    continue
                try:
                    payloads = export_payloads(token_ids)
                except Exception:
                    continue
                if payloads:
                    self._breakout_orderbook_ws_cache.seed_payloads(payloads)

    def _fresh_breakout_orderbook_ws_snapshot(
        self,
        token_id: str,
        *,
        max_age_ms: int,
    ) -> BreakoutTopBook | None:
        with self._breakout_marketdata_lock:
            if self._breakout_orderbook_ws_cache.requires_resync(token_id):
                return None
            if self._breakout_orderbook_ws_cache.is_stale(token_id, max_age_ms):
                return None
            try:
                return self._breakout_orderbook_ws_cache.get(token_id)
            except Exception:
                return None

    @classmethod
    def _breakout_updates_from_ws_snapshot(cls, snapshot: BreakoutTopBook) -> dict[str, object]:
        return {
            "no_best_bid": snapshot.best_bid,
            "no_best_ask": snapshot.best_ask,
            "no_bid_levels": cls._copy_price_levels(snapshot.bid_levels, is_bid=True),
            "no_ask_levels": cls._copy_price_levels(snapshot.ask_levels, is_bid=False),
        }

    @classmethod
    def _breakout_updates_from_orderbook(cls, book) -> dict[str, object]:
        orderbook = getattr(book, "orderbook", None)
        return {
            "no_best_bid": getattr(book, "best_bid", None),
            "no_best_ask": getattr(book, "best_ask", None),
            "no_bid_levels": cls._copy_price_levels(
                getattr(orderbook, "bids", ()) if orderbook is not None else (),
                is_bid=True,
            ),
            "no_ask_levels": cls._copy_price_levels(
                getattr(orderbook, "asks", ()) if orderbook is not None else (),
                is_bid=False,
            ),
        }

    def _breakout_orderbook_caches(self) -> tuple:
        caches: list = []
        for cache in (self._breakout_orderbook_cache, self._orderbook_cache):
            if cache is None:
                continue
            if any(cache is existing for existing in caches):
                continue
            caches.append(cache)
        return tuple(caches)

    @staticmethod
    def _prefetch_orderbooks(cache, token_ids: list[str], *, refresh: bool, allow_individual_fallback: bool) -> None:
        prefetch = getattr(cache, "prefetch")
        try:
            prefetch(
                token_ids,
                refresh=refresh,
                allow_individual_fallback=allow_individual_fallback,
            )
        except TypeError:
            prefetch(token_ids, refresh=refresh)

    @staticmethod
    def _cached_orderbook_is_fresh(cache, token_id: str, *, max_age_ms: int) -> bool:
        is_stale = getattr(cache, "is_stale", None)
        if not callable(is_stale):
            return True
        try:
            return not bool(is_stale(token_id, max_age_ms))
        except Exception:
            return False

    @staticmethod
    def _orderbook_local_timestamp(book) -> datetime | None:
        orderbook = getattr(book, "orderbook", None)
        timestamp = getattr(orderbook, "ts_local", None)
        return timestamp if isinstance(timestamp, datetime) else None

    def _best_fresh_breakout_orderbook(self, token_id: str):
        fresh_candidates: list[tuple[datetime | None, object]] = []
        for cache in self._breakout_orderbook_caches():
            if not self._cached_orderbook_is_fresh(
                cache,
                token_id,
                max_age_ms=_BREAKOUT_ORDERBOOK_MAX_AGE_MS,
            ):
                continue
            try:
                book = self._get_cached_orderbook_from_cache(cache, token_id)
            except Exception:
                continue
            fresh_candidates.append((self._orderbook_local_timestamp(book), book))
        if not fresh_candidates:
            raise RuntimeError(f"no fresh breakout orderbook for token {token_id}")
        timestamped_candidates = [
            candidate for candidate in fresh_candidates if candidate[0] is not None
        ]
        if timestamped_candidates:
            return max(timestamped_candidates, key=lambda candidate: candidate[0])[1]
        return fresh_candidates[0][1]

    @staticmethod
    def _breakout_target_no_token_ids(
        cycle_input: TemperaturePaperCycleInput,
    ) -> tuple[str, ...]:
        observation = cycle_input.forecast_snapshot.official_observation
        if observation is None or observation.status != "success":
            return ()
        token_ids: list[str] = []
        for bucket in cycle_input.event.buckets:
            no_token_id = bucket.no_token_id
            if no_token_id is None or no_token_id in token_ids:
                continue
            if bucket_invalidated_by_observed_high(bucket, observation):
                token_ids.append(no_token_id)
        return tuple(token_ids)

    def _overlay_live_breakout_orderbooks(
        self,
        cycle_inputs: list[TemperaturePaperCycleInput],
    ) -> list[TemperaturePaperCycleInput]:
        caches = self._breakout_orderbook_caches()
        if not caches and self._breakout_orderbook_ws is None:
            return cycle_inputs
        if not cycle_inputs:
            return cycle_inputs
        target_tokens_by_event_id: dict[str, set[str]] = {}
        target_token_ids: list[str] = []
        for cycle_input in cycle_inputs:
            target_no_token_ids = self._breakout_target_no_token_ids(cycle_input)
            if not target_no_token_ids:
                return self._overlay_live_orderbooks(cycle_inputs)
            target_tokens_by_event_id[cycle_input.event.market_event_id] = set(target_no_token_ids)
            target_token_ids.extend(target_no_token_ids)
        if self._breakout_orderbook_ws is not None:
            self._sync_breakout_orderbook_ws()
            missing_ws_token_ids = [
                token_id
                for token_id in target_token_ids
                if self._fresh_breakout_orderbook_ws_snapshot(
                    token_id,
                    max_age_ms=_BREAKOUT_ORDERBOOK_MAX_AGE_MS,
                )
                is None
            ]
            if missing_ws_token_ids:
                self._seed_breakout_ws_cache_from_http(missing_ws_token_ids)
                self._sync_breakout_orderbook_ws()
        with self._breakout_marketdata_lock:
            prefetch_cache = caches[0] if caches else None
            try:
                if prefetch_cache is not None:
                    self._prefetch_orderbooks(
                        prefetch_cache,
                        target_token_ids,
                        refresh=True,
                        allow_individual_fallback=False,
                    )
            except Exception:
                pass
            refreshed_inputs: list[TemperaturePaperCycleInput] = []
            for cycle_input in cycle_inputs:
                target_no_tokens = target_tokens_by_event_id.get(cycle_input.event.market_event_id)
                if not target_no_tokens:
                    refreshed_inputs.append(cycle_input)
                    continue
                refreshed_buckets = []
                for bucket in cycle_input.event.buckets:
                    if bucket.no_token_id not in target_no_tokens:
                        refreshed_buckets.append(bucket)
                        continue
                    updates = {
                        "no_best_bid": None,
                        "no_best_ask": None,
                        "no_bid_levels": (),
                        "no_ask_levels": (),
                    }
                    ws_snapshot = self._fresh_breakout_orderbook_ws_snapshot(
                        bucket.no_token_id,
                        max_age_ms=_BREAKOUT_ORDERBOOK_MAX_AGE_MS,
                    )
                    if ws_snapshot is not None:
                        updates.update(self._breakout_updates_from_ws_snapshot(ws_snapshot))
                    else:
                        try:
                            no_book = self._best_fresh_breakout_orderbook(bucket.no_token_id)
                            updates.update(self._breakout_updates_from_orderbook(no_book))
                        except Exception:
                            pass
                    refreshed_buckets.append(
                        bucket if not updates else bucket.model_copy(update=updates)
                    )
                refreshed_inputs.append(
                    self._with_live_fee_rate_bps(
                        cycle_input.model_copy(
                            update={
                                "event": cycle_input.event.model_copy(update={"buckets": refreshed_buckets})
                            }
                        ),
                        token_ids=target_no_tokens,
                        cache=prefetch_cache,
                    )
                )
            return refreshed_inputs

    @staticmethod
    def _is_same_day_wunderground_breakout_event(
        *,
        event: TemperatureMarketEvent,
        now: datetime,
    ) -> bool:
        if str(event.resolution_source.source_name or "").casefold() != "wunderground.com":
            return False
        local_today = now.astimezone(ZoneInfo(event.timezone)).date()
        return event.target_date == local_today

    def _seconds_until_breakout_poll(self, reference_time: datetime) -> int | None:
        with self._state_lock:
            if not self._breakout_watch_inputs:
                if not self._breakout_universe_refresh_supported():
                    return None
                if self._last_breakout_universe_refresh_at is None:
                    return 0
                elapsed_seconds = int(
                    (reference_time - self._last_breakout_universe_refresh_at).total_seconds()
                )
                return max(
                    self._config.breakout_universe_refresh_seconds - max(elapsed_seconds, 0),
                    0,
                )
            if self._last_breakout_poll_at is None:
                return 0
            elapsed_seconds = int((reference_time - self._last_breakout_poll_at).total_seconds())
            return max(self._config.breakout_poll_seconds - max(elapsed_seconds, 0), 0)

    def _breakout_poll_due(self, reference_time: datetime) -> bool:
        breakout_wait_seconds = self._seconds_until_breakout_poll(reference_time)
        return breakout_wait_seconds is not None and breakout_wait_seconds <= 0

    def _breakout_universe_refresh_supported(self) -> bool:
        execution = self._stack.strategy_config.execution
        if not execution.buy_no or not execution.breakout_enabled:
            return False
        automation_service = getattr(self._stack, "automation_service", None)
        global_discovery = getattr(automation_service, "_run_global_discovery", None)
        return callable(global_discovery)

    def _breakout_universe_refresh_due(self, reference_time: datetime) -> bool:
        if not self._breakout_universe_refresh_supported():
            return False
        with self._state_lock:
            if self._breakout_universe_refresh_inflight:
                return False
            if self._last_breakout_universe_refresh_at is None:
                return True
            elapsed_seconds = int(
                (reference_time - self._last_breakout_universe_refresh_at).total_seconds()
            )
            return elapsed_seconds >= self._config.breakout_universe_refresh_seconds

    def _refresh_breakout_watch_inputs(self, *, started_at: datetime) -> None:
        if not self._breakout_universe_refresh_supported():
            return
        with self._state_lock:
            if self._breakout_universe_refresh_inflight:
                return
            if self._last_breakout_universe_refresh_at is not None:
                elapsed_seconds = int(
                    (started_at - self._last_breakout_universe_refresh_at).total_seconds()
                )
                if elapsed_seconds < self._config.breakout_universe_refresh_seconds:
                    return
            self._breakout_universe_refresh_inflight = True
        try:
            automation_service = getattr(self._stack, "automation_service", None)
            breakout_discovery = getattr(automation_service, "discover_breakout_universe", None)
            if callable(breakout_discovery):
                discovery = breakout_discovery(
                    strategy_config=self._stack.strategy_config,
                    now=started_at,
                )
                refreshed_watch_inputs = self._build_breakout_watch_inputs(
                    automation_result=SimpleNamespace(
                        city_results=discovery.city_results,
                        catalog_snapshots=discovery.catalog_snapshots,
                    ),
                    started_at=started_at,
                )
            else:
                global_discovery = getattr(automation_service, "_run_global_discovery", None)
                if not callable(global_discovery):
                    return
                city_results, _, snapshots, _ = global_discovery()
                refreshed_watch_inputs = self._build_breakout_watch_inputs(
                    automation_result=SimpleNamespace(
                        city_results=city_results,
                        catalog_snapshots=snapshots,
                    ),
                    started_at=started_at,
                )
            with self._state_lock:
                self._breakout_watch_inputs = refreshed_watch_inputs
                self._last_breakout_universe_refresh_at = started_at
        except Exception:
            return
        finally:
            with self._state_lock:
                self._breakout_universe_refresh_inflight = False

    @staticmethod
    def _copy_breakout_watch_input(watch_input) -> _PersistedLiveBreakoutWatchInput:
        if hasattr(watch_input, "model_copy"):
            return watch_input.model_copy(deep=True)
        event = watch_input.event
        city_profile = watch_input.city_profile
        return _PersistedLiveBreakoutWatchInput(
            event=event.model_copy(deep=True) if hasattr(event, "model_copy") else event,
            city_profile=(
                city_profile.model_copy(deep=True)
                if hasattr(city_profile, "model_copy")
                else city_profile
            ),
        )

    def _build_breakout_cycle_input(
        self,
        *,
        watch_input: _PersistedLiveBreakoutWatchInput,
        started_at: datetime,
        logger,
    ) -> _BreakoutCycleBuildResult:
        forecast_cycle_builder = getattr(self._stack, "forecast_cycle_builder", None)
        build_started = time.perf_counter()
        if forecast_cycle_builder is None:
            return _BreakoutCycleBuildResult(
                cycle_input=None,
                elapsed_ms=(time.perf_counter() - build_started) * 1000.0,
            )
        try:
            cycle_input = forecast_cycle_builder.build_cycle_input(
                event=watch_input.event,
                city=watch_input.city_profile,
                forecast=self._stack.strategy_config.forecast,
                now=started_at,
                require_primary_ensemble=False,
                official_observation_only=True,
                log_official_warnings=False,
            )
        except Exception as exc:
            if logger is not None:
                logger.warning(
                    "breakout 历史轮询构建失败，跳过城市：%s %s，原因：%s",
                    watch_input.event.city_key,
                    watch_input.event.target_date.isoformat(),
                    exc,
                )
            return _BreakoutCycleBuildResult(
                cycle_input=None,
                elapsed_ms=(time.perf_counter() - build_started) * 1000.0,
            )
        return _BreakoutCycleBuildResult(
            cycle_input=cycle_input,
            elapsed_ms=(time.perf_counter() - build_started) * 1000.0,
        )

    @staticmethod
    def _breakout_observation_success(observation: OfficialObservationSnapshot | None) -> bool:
        return observation is not None and observation.status == "success"

    def _build_breakout_noaa_observation_request(
        self,
        *,
        watch_input: _PersistedLiveBreakoutWatchInput,
    ) -> ForecastRequest | None:
        resolution_source = watch_input.event.resolution_source
        if str(resolution_source.source_name or "").casefold() != "wunderground.com":
            return None
        station_id = str(resolution_source.station_id or "").strip().upper()
        if not station_id:
            return None
        noaa_resolution_source = resolution_source.model_copy(
            update={
                "source_name": _BREAKOUT_NOAA_SOURCE_NAME,
                "station_id": station_id,
                "url": _BREAKOUT_NOAA_SOURCE_URL,
            }
        )
        city_profile = watch_input.city_profile
        return ForecastRequest(
            city_key=city_profile.city_key,
            display_name=city_profile.display_name,
            timezone=city_profile.timezone,
            target_date=watch_input.event.target_date,
            latitude=city_profile.latitude,
            longitude=city_profile.longitude,
            resolution_source=noaa_resolution_source,
            contract_alignment_mode="breakout_noaa_fast_trigger",
            metadata={
                "market_event_id": watch_input.event.market_event_id,
                "event_slug": watch_input.event.event_slug,
                "breakout_observation_mode": "noaa_primary_trigger",
            },
        )

    def _assess_breakout_observation_trading_guard(
        self,
        *,
        request: ForecastRequest,
        observation: OfficialObservationSnapshot,
        started_at: datetime,
    ) -> tuple[bool, str | None, str | None]:
        forecast_service = getattr(self._stack, "forecast_service", None)
        assess_guard = getattr(forecast_service, "_assess_official_observation_trading_guard", None)
        if callable(assess_guard):
            try:
                return assess_guard(
                    request=request,
                    config=self._stack.strategy_config.forecast,
                    built_at=started_at,
                    official_observation=observation,
                )
            except Exception:
                pass
        latest_observed_at = observation.latest_observed_at
        age_minutes = observation.minutes_since_latest
        if age_minutes is None and latest_observed_at is not None:
            age_minutes = max(0, int((started_at - latest_observed_at).total_seconds() // 60))
        max_age_minutes = self._stack.strategy_config.forecast.same_day_observation_max_age_minutes
        if age_minutes is not None and age_minutes >= max_age_minutes:
            return (
                False,
                "official_observation_stale_after_first_point",
                (
                    f"latest same-day point at {latest_observed_at.isoformat() if latest_observed_at else 'unknown'} "
                    f"is {age_minutes} minute(s) old after first observation; max allowed is {max_age_minutes}"
                ),
            )
        return True, None, None

    def _fetch_breakout_noaa_observation(
        self,
        *,
        watch_input: _PersistedLiveBreakoutWatchInput,
        started_at: datetime,
    ) -> _BreakoutNoaaFetchResult:
        observation_service = self._breakout_noaa_observation_service
        if observation_service is None:
            forecast_service = getattr(self._stack, "forecast_service", None)
            observation_service = getattr(forecast_service, "_observation_service", None)
        fetch = getattr(observation_service, "fetch", None)
        fetch_started = time.perf_counter()
        if not callable(fetch):
            return _BreakoutNoaaFetchResult(
                observation=None,
                trading_guard=None,
                elapsed_ms=(time.perf_counter() - fetch_started) * 1000.0,
                data_age_seconds=None,
            )
        request = self._build_breakout_noaa_observation_request(watch_input=watch_input)
        if request is None:
            return _BreakoutNoaaFetchResult(
                observation=None,
                trading_guard=None,
                elapsed_ms=(time.perf_counter() - fetch_started) * 1000.0,
                data_age_seconds=None,
            )
        try:
            observation = fetch(request=request, built_at=started_at)
        except Exception:
            return _BreakoutNoaaFetchResult(
                observation=None,
                trading_guard=None,
                elapsed_ms=(time.perf_counter() - fetch_started) * 1000.0,
                data_age_seconds=None,
            )
        if not self._breakout_observation_success(observation):
            return _BreakoutNoaaFetchResult(
                observation=None,
                trading_guard=None,
                elapsed_ms=(time.perf_counter() - fetch_started) * 1000.0,
                data_age_seconds=None,
            )
        trading_guard = self._assess_breakout_observation_trading_guard(
            request=request,
            observation=observation,
            started_at=started_at,
        )
        return _BreakoutNoaaFetchResult(
            observation=observation,
            trading_guard=trading_guard,
            elapsed_ms=(time.perf_counter() - fetch_started) * 1000.0,
            data_age_seconds=_observation_data_age_seconds(
                observation=observation,
                reference_time=started_at,
            ),
        )

    @staticmethod
    def _with_breakout_observation(
        *,
        cycle_input: TemperaturePaperCycleInput,
        observation: OfficialObservationSnapshot,
        trading_guard: tuple[bool, str | None, str | None],
    ) -> TemperaturePaperCycleInput:
        trading_ok, trading_reason, trading_details = trading_guard
        snapshot = cycle_input.forecast_snapshot.model_copy(
            update={
                "official_observation": observation,
                "official_observation_trading_ok": trading_ok,
                "official_observation_trading_reason": trading_reason,
                "official_observation_trading_details": trading_details,
            }
        )
        return cycle_input.model_copy(update={"forecast_snapshot": snapshot})

    def _log_breakout_observation_update(
        self,
        *,
        cycle_input: TemperaturePaperCycleInput,
        observation: OfficialObservationSnapshot,
    ) -> None:
        logger = getattr(self._context, "logger", None)
        if logger is None:
            return
        latest_point = observation.hourly_points[-1] if observation.hourly_points else None
        logger.info(
            "breakout 观测更新：%s %s 最新=%s 最高=%s 最新点=%s",
            cycle_input.event.display_name,
            cycle_input.event.target_date.isoformat(),
            _format_breakout_temperature(
                event=cycle_input.event,
                value_c=observation.latest_observed_temp_c,
                value_ref=observation.latest_observed_temp_ref,
                value_source_unit=observation.reference_unit,
            ) or "未知",
            _format_breakout_temperature(
                event=cycle_input.event,
                value_c=observation.observed_high_c,
                value_ref=observation.observed_high_ref,
                value_source_unit=observation.reference_unit,
            ) or "未知",
            "未知" if latest_point is None else latest_point.ts_utc.isoformat(),
        )

    @staticmethod
    def _breakout_bucket_label_for_token(
        *,
        event: TemperatureMarketEvent,
        token_id: str,
    ) -> str:
        for bucket in event.buckets:
            if token_id == bucket.no_token_id:
                no_bucket = bucket.as_no_bucket()
                return _render_bucket_label(no_bucket or bucket)
            if token_id in {bucket.token_id, bucket.primary_yes_token_id}:
                return _render_bucket_label(bucket)
        return token_id

    def _log_breakout_submissions(self, *, session_result) -> None:
        logger = getattr(self._context, "logger", None)
        if logger is None or session_result is None:
            return
        for output in getattr(session_result.batch_result, "outputs", []) or []:
            execution_result = getattr(output, "execution_result", None)
            if execution_result is None:
                continue
            for intent_result in getattr(execution_result, "intent_results", []) or []:
                intent = getattr(intent_result, "intent", None)
                if intent is None or not _is_entry_intent(intent):
                    continue
                if not (_was_order_submitted(intent_result) or _was_order_filled(intent_result)):
                    continue
                logger.info(
                    "breakout 下单：%s %s bucket=%s price=%s shares=%s",
                    output.cycle_input.event.display_name,
                    output.cycle_input.event.target_date.isoformat(),
                    self._breakout_bucket_label_for_token(
                        event=output.cycle_input.event,
                        token_id=intent.token_id,
                    ),
                    intent.price,
                    intent.size,
                )

    def _prepare_breakout_session(
        self,
        *,
        started_at: datetime,
    ) -> _PreparedBreakoutSession | None:
        with self._state_lock:
            watch_inputs = [
                self._copy_breakout_watch_input(watch_input)
                for watch_input in self._breakout_watch_inputs
                if (
                    self._breakout_observation_retry_after.get(watch_input.event.market_event_id)
                    is None
                    or self._breakout_observation_retry_after[watch_input.event.market_event_id]
                    <= started_at
                )
            ]
            processed_signal_times = dict(self._breakout_processed_signal_times)
            logged_observation_signatures = dict(self._breakout_observation_signatures)
        blacklisted_city_names = _blacklisted_city_names(self._stack.strategy_config)
        watch_inputs = [
            watch_input
            for watch_input in watch_inputs
            if _normalize_city_name(watch_input.event.city_key) not in blacklisted_city_names
        ]
        if not watch_inputs:
            return None
        logger = getattr(self._context, "logger", None)
        if getattr(self._stack, "forecast_cycle_builder", None) is None:
            return None
        prepare_started = time.perf_counter()
        active_event_ids = {watch_input.event.market_event_id for watch_input in watch_inputs}
        with self._state_lock:
            stale_event_ids = set(self._breakout_build_futures).difference(active_event_ids)
            for market_event_id in stale_event_ids:
                future = self._breakout_build_futures.pop(market_event_id)
                future.cancel()
                self._breakout_build_watch_inputs.pop(market_event_id, None)
            stale_noaa_event_ids = set(self._breakout_noaa_futures).difference(active_event_ids)
            for market_event_id in stale_noaa_event_ids:
                future = self._breakout_noaa_futures.get(market_event_id)
                if future is None:
                    continue
                if future.done():
                    self._breakout_noaa_futures.pop(market_event_id, None)
                    continue
                if future.cancel():
                    self._breakout_noaa_futures.pop(market_event_id, None)
            for watch_input in watch_inputs:
                market_event_id = watch_input.event.market_event_id
                if market_event_id in self._breakout_build_futures:
                    continue
                self._breakout_build_watch_inputs[market_event_id] = watch_input
                self._breakout_build_futures[market_event_id] = self._breakout_build_executor.submit(
                    self._build_breakout_cycle_input,
                    watch_input=watch_input,
                    started_at=started_at,
                    logger=logger,
                )
            pending_futures = tuple(self._breakout_build_futures.values())
        build_wait_started = time.perf_counter()
        if pending_futures:
            wait(pending_futures, timeout=_BREAKOUT_BUILD_HARVEST_BUDGET_SECONDS)
        build_wait_elapsed_ms = (time.perf_counter() - build_wait_started) * 1000.0

        completed_by_event_id: dict[
            str,
            tuple[_PersistedLiveBreakoutWatchInput, _BreakoutCycleBuildResult],
        ] = {}
        with self._state_lock:
            completed_event_ids = [
                market_event_id
                for market_event_id, future in self._breakout_build_futures.items()
                if future.done()
            ]
            for market_event_id in completed_event_ids:
                future = self._breakout_build_futures.pop(market_event_id)
                watch_input = self._breakout_build_watch_inputs.pop(market_event_id, None)
                if watch_input is None:
                    continue
                try:
                    build_result = future.result()
                except Exception:
                    build_result = _BreakoutCycleBuildResult(cycle_input=None, elapsed_ms=0.0)
                completed_by_event_id[market_event_id] = (watch_input, build_result)
        if not completed_by_event_id:
            total_elapsed_ms = (time.perf_counter() - prepare_started) * 1000.0
            if logger is not None and _should_log_breakout_prepare_telemetry(
                total_elapsed_ms=total_elapsed_ms
            ):
                logger.info(
                    "breakout 埋点：prepare watch=%s build_done=0 build_wait_ms=%.1f total_ms=%.1f",
                    len(watch_inputs),
                    build_wait_elapsed_ms,
                    total_elapsed_ms,
                )
            return None

        completed_items: list[tuple[_PersistedLiveBreakoutWatchInput, TemperaturePaperCycleInput]] = []
        build_elapsed_ms_samples: list[float] = []
        for watch_input in watch_inputs:
            completed = completed_by_event_id.get(watch_input.event.market_event_id)
            if completed is None:
                continue
            completed_watch_input, build_result = completed
            build_elapsed_ms_samples.append(build_result.elapsed_ms)
            if build_result.cycle_input is None:
                continue
            completed_items.append((completed_watch_input, build_result.cycle_input))
        if not completed_items:
            total_elapsed_ms = (time.perf_counter() - prepare_started) * 1000.0
            if logger is not None and _should_log_breakout_prepare_telemetry(
                total_elapsed_ms=total_elapsed_ms
            ):
                logger.info(
                    "breakout 埋点：prepare watch=%s build_done=%s build_success=0 "
                    "build_wait_ms=%.1f build_ms[%s] total_ms=%.1f",
                    len(watch_inputs),
                    len(completed_by_event_id),
                    build_wait_elapsed_ms,
                    _format_ms_stats(build_elapsed_ms_samples),
                    total_elapsed_ms,
                )
            return None

        noaa_results_by_event_id: dict[str, _BreakoutNoaaFetchResult] = {}
        noaa_fetch_futures: dict[str, Future[_BreakoutNoaaFetchResult]] = {}
        noaa_submitted_count = 0
        noaa_reused_count = 0
        with self._state_lock:
            for completed_watch_input, _ in completed_items:
                market_event_id = completed_watch_input.event.market_event_id
                existing_future = self._breakout_noaa_futures.get(market_event_id)
                if existing_future is not None:
                    noaa_fetch_futures[market_event_id] = existing_future
                    noaa_reused_count += 1
                    continue
                submitted_future = self._breakout_noaa_executor.submit(
                    self._fetch_breakout_noaa_observation,
                    watch_input=completed_watch_input,
                    started_at=started_at,
                )
                self._breakout_noaa_futures[market_event_id] = submitted_future
                noaa_fetch_futures[market_event_id] = submitted_future
                noaa_submitted_count += 1
        noaa_wait_started = time.perf_counter()
        if noaa_fetch_futures:
            wait(tuple(noaa_fetch_futures.values()), timeout=_BREAKOUT_NOAA_HARVEST_BUDGET_SECONDS)
        noaa_wait_elapsed_ms = (time.perf_counter() - noaa_wait_started) * 1000.0
        noaa_timeout_count = 0
        for market_event_id, future in noaa_fetch_futures.items():
            if not future.done():
                noaa_timeout_count += 1
                noaa_results_by_event_id[market_event_id] = _BreakoutNoaaFetchResult(
                    observation=None,
                    trading_guard=None,
                    elapsed_ms=0.0,
                    data_age_seconds=None,
                )
                continue
            try:
                noaa_results_by_event_id[market_event_id] = future.result()
            except Exception:
                noaa_results_by_event_id[market_event_id] = _BreakoutNoaaFetchResult(
                    observation=None,
                    trading_guard=None,
                    elapsed_ms=0.0,
                    data_age_seconds=None,
                )
            with self._state_lock:
                current_future = self._breakout_noaa_futures.get(market_event_id)
                if current_future is future:
                    self._breakout_noaa_futures.pop(market_event_id, None)

        noaa_elapsed_ms_samples = [
            result.elapsed_ms
            for result in noaa_results_by_event_id.values()
            if result.elapsed_ms > 0
        ]
        noaa_age_seconds_samples = [
            result.data_age_seconds
            for result in noaa_results_by_event_id.values()
            if result.data_age_seconds is not None
        ]

        breakout_signal_times: dict[str, datetime] = {}
        breakout_cycle_inputs: list[TemperaturePaperCycleInput] = []
        baseline_cycle_inputs_by_event_id: dict[str, TemperaturePaperCycleInput] = {}
        breakout_enabled = self._stack.strategy_config.execution.breakout_enabled
        wu_age_seconds_samples: list[float] = []
        active_age_seconds_samples: list[float] = []
        selected_noaa_count = 0
        selected_wu_count = 0
        fallback_wu_only_count = 0
        fallback_noaa_only_count = 0
        deferred_retry_count = 0
        total_signal_type_count = 0
        for completed_watch_input, cycle_input in completed_items:
            observation = cycle_input.forecast_snapshot.official_observation
            wu_age_seconds = _observation_data_age_seconds(
                observation=observation,
                reference_time=started_at,
            )
            if wu_age_seconds is not None:
                wu_age_seconds_samples.append(wu_age_seconds)

            baseline_observation_ready = (
                self._breakout_observation_success(observation)
                and cycle_input.forecast_snapshot.official_observation_trading_ok
            )

            noaa_result = noaa_results_by_event_id.get(
                completed_watch_input.event.market_event_id,
                _BreakoutNoaaFetchResult(
                    observation=None,
                    trading_guard=None,
                    elapsed_ms=0.0,
                    data_age_seconds=None,
                ),
            )
            if not baseline_observation_ready:
                deferred_retry_count += 1
                with self._state_lock:
                    self._breakout_observation_retry_after[completed_watch_input.event.market_event_id] = (
                        started_at + timedelta(seconds=_BREAKOUT_OBSERVATION_FAILURE_RETRY_SECONDS)
                    )
                continue
            noaa_observation = noaa_result.observation
            noaa_trading_guard = noaa_result.trading_guard
            noaa_signals = self._collect_breakout_signals(
                observation=noaa_observation,
                city_key=completed_watch_input.event.city_key,
                timezone_name=completed_watch_input.event.timezone,
                breakout_enabled=breakout_enabled,
            )
            if noaa_trading_guard is not None and not noaa_trading_guard[0]:
                noaa_signals = {}
            wu_signals = self._collect_breakout_signals(
                observation=observation,
                city_key=completed_watch_input.event.city_key,
                timezone_name=completed_watch_input.event.timezone,
                breakout_enabled=breakout_enabled,
            )
            signal_ceiling_times = _max_signal_times(wu_signals, noaa_signals)

            active_cycle_input = cycle_input
            active_observation = observation
            active_signals = wu_signals
            noaa_cycle_input = (
                None
                if noaa_observation is None
                else self._with_breakout_observation(
                    cycle_input=cycle_input,
                    observation=noaa_observation,
                    trading_guard=noaa_trading_guard or (True, None, None),
                )
            )
            signal_candidates: list[
                tuple[str, OfficialObservationSnapshot, dict[str, datetime], TemperaturePaperCycleInput, float | None]
            ] = []
            if wu_signals and observation is not None:
                signal_candidates.append(
                    ("wu", observation, wu_signals, cycle_input, wu_age_seconds)
                )
            if noaa_signals and noaa_observation is not None and noaa_cycle_input is not None:
                signal_candidates.append(
                    (
                        "noaa",
                        noaa_observation,
                        noaa_signals,
                        noaa_cycle_input,
                        noaa_result.data_age_seconds,
                    )
                )
            if signal_candidates:
                (
                    selected_source_label,
                    active_observation,
                    active_signals,
                    active_cycle_input,
                    _selected_age_seconds,
                ) = min(
                    signal_candidates,
                    key=lambda candidate: _breakout_observation_sort_key(
                        source_label=candidate[0],
                        data_age_seconds=candidate[4],
                    ),
                )
                if selected_source_label == "noaa":
                    selected_noaa_count += 1
                else:
                    selected_wu_count += 1
            else:
                fallback_candidates: list[
                    tuple[str, OfficialObservationSnapshot, TemperaturePaperCycleInput, float | None]
                ] = []
                if self._breakout_observation_success(observation):
                    fallback_candidates.append(("wu", observation, cycle_input, wu_age_seconds))
                if (
                    self._breakout_observation_success(noaa_observation)
                    and noaa_observation is not None
                    and noaa_cycle_input is not None
                ):
                    fallback_candidates.append(
                        (
                            "noaa",
                            noaa_observation,
                            noaa_cycle_input,
                            noaa_result.data_age_seconds,
                        )
                    )
                if not fallback_candidates:
                    deferred_retry_count += 1
                    with self._state_lock:
                        self._breakout_observation_retry_after[completed_watch_input.event.market_event_id] = (
                            started_at + timedelta(seconds=_BREAKOUT_OBSERVATION_FAILURE_RETRY_SECONDS)
                        )
                    continue
                (
                    fallback_source_label,
                    active_observation,
                    active_cycle_input,
                    _fallback_age_seconds,
                ) = min(
                    fallback_candidates,
                    key=lambda candidate: _breakout_observation_sort_key(
                        source_label=candidate[0],
                        data_age_seconds=candidate[3],
                    ),
                )
                active_signals = {}
                if fallback_source_label == "noaa":
                    fallback_noaa_only_count += 1
                else:
                    fallback_wu_only_count += 1
            if active_observation is None:
                deferred_retry_count += 1
                with self._state_lock:
                    self._breakout_observation_retry_after[completed_watch_input.event.market_event_id] = (
                        started_at + timedelta(seconds=_BREAKOUT_OBSERVATION_FAILURE_RETRY_SECONDS)
                    )
                continue

            active_age_seconds = _observation_data_age_seconds(
                observation=active_observation,
                reference_time=started_at,
            )
            if active_age_seconds is not None:
                active_age_seconds_samples.append(active_age_seconds)

            observation_signature = _breakout_observation_signature(active_observation)
            with self._state_lock:
                self._breakout_observation_retry_after.pop(completed_watch_input.event.market_event_id, None)
            if (
                observation_signature is not None
                and active_observation is not None
                and logged_observation_signatures.get(completed_watch_input.event.market_event_id)
                != observation_signature
            ):
                self._log_breakout_observation_update(
                    cycle_input=active_cycle_input,
                    observation=active_observation,
                )
                with self._state_lock:
                    self._breakout_observation_signatures[completed_watch_input.event.market_event_id] = (
                        observation_signature
                    )
            signal_types: list[str] = []
            for signal_type, signal_at in active_signals.items():
                signal_key = _breakout_signal_key(completed_watch_input.event.market_event_id, signal_type)
                previous_signal_at = processed_signal_times.get(signal_key)
                effective_signal_at = signal_ceiling_times.get(signal_type, signal_at)
                if previous_signal_at is not None and effective_signal_at <= previous_signal_at:
                    continue
                signal_types.append(signal_type)
                breakout_signal_times[signal_key] = effective_signal_at
            if not signal_types:
                continue
            total_signal_type_count += len(signal_types)
            breakout_cycle_inputs.append(
                active_cycle_input.model_copy(
                    update={
                        "allow_buy_yes": False,
                        "breakout_only": True,
                        "breakout_signal_types": tuple(signal_types),
                        "skip_inventory_maintenance": True,
                    }
                )
            )
            baseline_cycle_inputs_by_event_id[completed_watch_input.event.market_event_id] = (
                cycle_input.model_copy(deep=True)
            )

        prepare_elapsed_ms = (time.perf_counter() - prepare_started) * 1000.0
        if logger is not None and _should_log_breakout_prepare_telemetry(
            total_elapsed_ms=prepare_elapsed_ms,
            signal_type_count=total_signal_type_count,
            cycle_input_count=len(breakout_cycle_inputs),
            noaa_timeout_count=noaa_timeout_count,
            deferred_retry_count=deferred_retry_count,
        ):
            logger.info(
                "breakout 埋点：prepare watch=%s build_done=%s build_success=%s "
                "build_wait_ms=%.1f build_ms[%s] noaa_req=%s noaa_new=%s noaa_reuse=%s "
                "noaa_done=%s noaa_timeout=%s "
                "noaa_wait_ms=%.1f noaa_ms[%s] wu_age[%s] noaa_age[%s] active_age[%s] "
                "picked_noaa=%s picked_wu=%s fallback_wu=%s fallback_noaa=%s deferred=%s "
                "signal_types=%s cycle_inputs=%s total_ms=%.1f",
                len(watch_inputs),
                len(completed_by_event_id),
                len(completed_items),
                build_wait_elapsed_ms,
                _format_ms_stats(build_elapsed_ms_samples),
                len(noaa_fetch_futures),
                noaa_submitted_count,
                noaa_reused_count,
                max(len(noaa_fetch_futures) - noaa_timeout_count, 0),
                noaa_timeout_count,
                noaa_wait_elapsed_ms,
                _format_ms_stats(noaa_elapsed_ms_samples),
                _format_second_stats(wu_age_seconds_samples),
                _format_second_stats(noaa_age_seconds_samples),
                _format_second_stats(active_age_seconds_samples),
                selected_noaa_count,
                selected_wu_count,
                fallback_wu_only_count,
                fallback_noaa_only_count,
                deferred_retry_count,
                total_signal_type_count,
                len(breakout_cycle_inputs),
                prepare_elapsed_ms,
            )
        if not breakout_cycle_inputs:
            return None
        return _PreparedBreakoutSession(
            cycle_inputs=tuple(breakout_cycle_inputs),
            breakout_signal_times=breakout_signal_times,
            baseline_cycle_inputs_by_event_id=baseline_cycle_inputs_by_event_id,
        )

    def _filter_fresh_breakout_cycle_inputs(
        self,
        *,
        cycle_inputs: tuple[TemperaturePaperCycleInput, ...],
        breakout_signal_times: dict[str, datetime],
    ) -> tuple[list[TemperaturePaperCycleInput], dict[str, datetime]]:
        with self._state_lock:
            processed_signal_times = dict(self._breakout_processed_signal_times)
        fresh_cycle_inputs: list[TemperaturePaperCycleInput] = []
        fresh_signal_times: dict[str, datetime] = {}
        for cycle_input in cycle_inputs:
            fresh_signal_types: list[str] = []
            for signal_type in cycle_input.breakout_signal_types:
                signal_key = _breakout_signal_key(cycle_input.event.market_event_id, signal_type)
                signal_at = breakout_signal_times.get(signal_key)
                if signal_at is None:
                    continue
                previous_signal_at = processed_signal_times.get(signal_key)
                if previous_signal_at is not None and signal_at <= previous_signal_at:
                    continue
                fresh_signal_types.append(signal_type)
                fresh_signal_times[signal_key] = signal_at
            if not fresh_signal_types:
                continue
            fresh_cycle_inputs.append(
                cycle_input.model_copy(update={"breakout_signal_types": tuple(fresh_signal_types)})
            )
        return fresh_cycle_inputs, fresh_signal_times

    def _mark_breakout_poll_complete(self, *, started_at: datetime) -> None:
        with self._state_lock:
            self._last_breakout_poll_at = started_at
        self._persist_maintenance_state()

    @staticmethod
    def _replace_output_cycle_input(
        *,
        output,
        cycle_input: TemperaturePaperCycleInput,
    ):
        model_copy = getattr(output, "model_copy", None)
        if callable(model_copy):
            return model_copy(update={"cycle_input": cycle_input})
        payload = dict(getattr(output, "__dict__", {}))
        if payload:
            payload["cycle_input"] = cycle_input
            return SimpleNamespace(**payload)
        return SimpleNamespace(
            cycle_input=cycle_input,
            execution_result=getattr(output, "execution_result", None),
        )

    def _sanitize_breakout_outputs_for_downstream(
        self,
        *,
        outputs,
        baseline_cycle_inputs_by_event_id: dict[str, TemperaturePaperCycleInput],
    ) -> list:
        sanitized_outputs: list = []
        for output in outputs:
            cycle_input = getattr(output, "cycle_input", None)
            if cycle_input is None:
                sanitized_outputs.append(output)
                continue
            baseline_cycle_input = baseline_cycle_inputs_by_event_id.get(cycle_input.event.market_event_id)
            if baseline_cycle_input is None:
                sanitized_outputs.append(output)
                continue
            sanitized_cycle_input = cycle_input.model_copy(
                update={
                    # NOAA observation is used only for breakout trigger timing; keep downstream
                    # resolution/maintenance semantics anchored to the original WU snapshot.
                    "forecast_snapshot": baseline_cycle_input.forecast_snapshot.model_copy(deep=True),
                }
            )
            sanitized_outputs.append(
                self._replace_output_cycle_input(
                    output=output,
                    cycle_input=sanitized_cycle_input,
                )
            )
        return sanitized_outputs

    def _execute_prepared_breakout_session(
        self,
        *,
        prepared_session: _PreparedBreakoutSession,
        started_at: datetime,
    ):
        logger = getattr(self._context, "logger", None)
        execute_started = time.perf_counter()
        session_service = getattr(self._stack, "session_service", None)
        if session_service is None:
            self._mark_breakout_poll_complete(started_at=started_at)
            if logger is not None:
                logger.info(
                    "breakout 埋点：execute skipped reason=session_service_missing total_ms=%.1f",
                    (time.perf_counter() - execute_started) * 1000.0,
                )
            return None
        with self._execution_lock:
            with self._state_lock:
                if self._global_scan_inflight:
                    return None
            filter_started = time.perf_counter()
            breakout_cycle_inputs, breakout_signal_times = self._filter_fresh_breakout_cycle_inputs(
                cycle_inputs=prepared_session.cycle_inputs,
                breakout_signal_times=prepared_session.breakout_signal_times,
            )
            filter_elapsed_ms = (time.perf_counter() - filter_started) * 1000.0
            if not breakout_cycle_inputs:
                self._mark_breakout_poll_complete(started_at=started_at)
                return None
            overlay_started = time.perf_counter()
            breakout_cycle_inputs = self._overlay_live_breakout_orderbooks(
                breakout_cycle_inputs
            )
            overlay_elapsed_ms = (time.perf_counter() - overlay_started) * 1000.0
            session_run_started = time.perf_counter()
            session_result = session_service.run_session(
                strategy_config=self._stack.strategy_config,
                cycle_inputs=breakout_cycle_inputs,
                now=started_at,
                run_id=f"temperature-live-daemon-breakout-{started_at.isoformat()}",
                export_replay_dataset=False,
                initial_ledger=self._ledger,
                initial_exposure=self._exposure,
                initial_same_day_no_anchor_states=self._same_day_no_anchor_states,
                apply_top_k_selection=False,
            )
            session_run_elapsed_ms = (time.perf_counter() - session_run_started) * 1000.0
            self._ledger = session_result.batch_result.ledger.model_copy(deep=True)
            self._exposure = session_result.batch_result.exposure.model_copy(deep=True)
            self._same_day_no_anchor_states = {
                market_event_id: state.model_copy(deep=True)
                for market_event_id, state in session_result.same_day_no_anchor_states.items()
            }
            for output in session_result.batch_result.outputs:
                self._tracked_events_by_id[output.cycle_input.event.market_event_id] = (
                    output.cycle_input.event
                )
            downstream_outputs = self._sanitize_breakout_outputs_for_downstream(
                outputs=session_result.batch_result.outputs,
                baseline_cycle_inputs_by_event_id=prepared_session.baseline_cycle_inputs_by_event_id,
            )
            self._apply_official_observation_resolutions(
                cycle_outputs=downstream_outputs,
                now=started_at,
            )
            successful_outputs = [
                output
                for output in downstream_outputs
                if _breakout_output_has_submitted_entry(output)
            ]
            if successful_outputs:
                self._maintenance_cycle_inputs = _merge_maintenance_watch_cycle_inputs(
                    existing=self._maintenance_cycle_inputs,
                    additional=_as_breakout_maintenance_watch_cycle_inputs(
                        [output.cycle_input for output in successful_outputs]
                    ),
                )
                if self._last_forecast_cycle_at is None:
                    self._last_forecast_cycle_at = started_at
                if self._maintenance_hour_start is None:
                    self._maintenance_hour_start = _local_forecast_cycle_start(started_at)
                self._next_cycle_mode = "t1_maintenance"
                self._log_breakout_submissions(session_result=session_result)
            successful_signal_keys: set[str] = set()
            for output in successful_outputs:
                successful_signal_keys.update(_successful_breakout_signal_keys(output))
            successful_breakout_signal_times = {
                signal_key: signal_at
                for signal_key, signal_at in breakout_signal_times.items()
                if signal_key in successful_signal_keys
            }
            with self._state_lock:
                self._breakout_processed_signal_times.update(successful_breakout_signal_times)
                self._last_breakout_poll_at = started_at
            self._persist_same_day_no_anchor_states()
            self._persist_maintenance_state()
            total_elapsed_ms = (time.perf_counter() - execute_started) * 1000.0
            if logger is not None and _should_log_breakout_execute_telemetry(
                submitted_output_count=len(successful_outputs),
                total_elapsed_ms=total_elapsed_ms,
            ):
                intent_result_count = sum(
                    len(getattr(getattr(output, "execution_result", None), "intent_results", []) or [])
                    for output in downstream_outputs
                )
                logger.info(
                    "breakout 埋点：execute prepared_inputs=%s fresh_inputs=%s "
                    "submitted_outputs=%s intent_results=%s filter_ms=%.1f "
                    "overlay_ms=%.1f session_ms=%.1f total_ms=%.1f",
                    len(prepared_session.cycle_inputs),
                    len(breakout_cycle_inputs),
                    len(successful_outputs),
                    intent_result_count,
                    filter_elapsed_ms,
                    overlay_elapsed_ms,
                    session_run_elapsed_ms,
                    total_elapsed_ms,
                )
            return session_result

    def run_background_breakout_poll(self):
        started_at = utc_now()
        with self._state_lock:
            if self._global_scan_inflight:
                return None
        breakout_poll_due = self._breakout_poll_due(started_at)
        breakout_universe_refresh_due = self._breakout_universe_refresh_due(started_at)
        if self._breakout_orderbook_ws is not None:
            self._sync_breakout_orderbook_ws()
        if not breakout_poll_due and not breakout_universe_refresh_due:
            return None
        self._refresh_breakout_watch_inputs(started_at=started_at)
        if self._breakout_orderbook_ws is not None:
            self._sync_breakout_orderbook_ws()
        with self._state_lock:
            if self._global_scan_inflight:
                return None
        if not self._reconcile_live_state_before_breakout(started_at=started_at):
            return None
        prepared_session = self._prepare_breakout_session(started_at=started_at)
        if prepared_session is None:
            self._mark_breakout_poll_complete(started_at=started_at)
            return None
        return self._execute_prepared_breakout_session(
            prepared_session=prepared_session,
            started_at=started_at,
        )

    def _run_breakout_cycle(
        self,
        *,
        cycle_number: int,
        started_at: datetime,
    ):
        del cycle_number
        prepared_session = self._prepare_breakout_session(started_at=started_at)
        if prepared_session is None:
            self._mark_breakout_poll_complete(started_at=started_at)
            return None
        return self._execute_prepared_breakout_session(
            prepared_session=prepared_session,
            started_at=started_at,
        )

    @staticmethod
    def _collect_breakout_signals(
        observation: OfficialObservationSnapshot | None,
        *,
        city_key: str,
        timezone_name: str,
        breakout_enabled: bool = True,
    ) -> dict[str, datetime]:
        del city_key, timezone_name
        if observation is None or observation.status != "success":
            return {}
        signals: dict[str, datetime] = {}
        if breakout_enabled and observation.new_high_at is not None:
            signals["new_high"] = observation.new_high_at
        return signals

    def _reconcile_live_state_before_breakout(self, *, started_at: datetime) -> bool:
        with self._execution_lock:
            with self._state_lock:
                if self._global_scan_inflight:
                    return False
            pre_reconciliation = self._stack.live_reconciliation_service.reconcile(
                ledger=self._ledger,
                now=started_at,
            )
            self._ledger = pre_reconciliation.ledger
            self._exposure = self._exposure_builder.from_observed_portfolio(
                observed=pre_reconciliation.observed,
                previous=self._exposure,
            )
            if self._tracked_events_by_id:
                self._exposure = self._exposure_builder.from_ledger(
                    ledger=self._ledger,
                    events=list(self._tracked_events_by_id.values()),
                    previous=self._exposure,
                )
        return True

    @staticmethod
    def _merge_breakout_cycle_report(
        *,
        report: TemperatureLiveCycleReport,
        session_result,
    ) -> TemperatureLiveCycleReport:
        if session_result is None:
            return report
        execution_summary = build_temperature_execution_summary(session_result)
        same_day_no_skip_counts = _merge_same_day_no_skip_counts(
            report.same_day_no_skip_counts,
            _same_day_no_skip_counts_from_session_result(session_result),
        )
        ordinary_buy_no_path_counts = _merge_same_day_no_skip_counts(
            report.ordinary_buy_no_path_counts,
            _ordinary_buy_no_path_counts_from_session_result(session_result),
        )
        yes_band_paper_counts = _merge_same_day_no_skip_counts(
            report.yes_band_paper_counts,
            _yes_band_paper_counts_from_session_result(session_result),
        )
        pre_breakout_paper_counts = _merge_same_day_no_skip_counts(
            report.pre_breakout_paper_counts,
            _pre_breakout_paper_counts_from_session_result(session_result),
        )
        return report.model_copy(
            update={
                "finished_at": utc_now().isoformat(),
                "approved_buy_no_count": (
                    report.approved_buy_no_count + execution_summary.approved_buy_no_count
                ),
                "submitted_entry_count": (
                    report.submitted_entry_count + execution_summary.submitted_entry_count
                ),
                "filled_entry_count": (
                    report.filled_entry_count + execution_summary.filled_entry_count
                ),
                "submitted_exit_count": (
                    report.submitted_exit_count + execution_summary.submitted_exit_count
                ),
                "filled_exit_count": (
                    report.filled_exit_count + execution_summary.filled_exit_count
                ),
                "same_day_no_skip_counts": same_day_no_skip_counts,
                "ordinary_buy_no_path_counts": ordinary_buy_no_path_counts,
                "yes_band_paper_counts": yes_band_paper_counts,
                "pre_breakout_paper_counts": pre_breakout_paper_counts,
                "intent_rows": list(report.intent_rows) + execution_summary.intent_rows,
            }
        )

    def _kill_switch_active(self) -> bool:
        kill_switch_path = self._stack.strategy_config.runtime.kill_switch_file
        return bool(kill_switch_path and kill_switch_path.exists())

    def _raise_if_stopping(self, phase: str) -> None:
        if self._stop_requested():
            raise CycleStopRequestedError(f"cycle stop requested during {phase}")

    def _log_balance_snapshot(self) -> None:
        logger = getattr(self._context, "logger", None)
        if logger is None:
            return
        cash_balance = self._available_balance_usd()
        positions_value = self._positions_value_usd()
        total_assets = self._total_assets_usd(
            cash_balance=cash_balance,
            positions_value=positions_value,
        )
        tradable = self._effective_available_balance_usd(cash_balance)
        logger.info(
            "账户总资产：%s，现金余额：%s，可交易余额：%s，持仓市值：%s",
            _format_balance(total_assets),
            _format_balance(cash_balance),
            _format_balance(tradable),
            _format_balance(positions_value),
        )

    def _available_balance_usd(self) -> Decimal | None:
        trading_client = getattr(self._stack, "trading_client", None)
        if trading_client is None:
            return None
        try:
            payload = trading_client.get_balance_allowance(asset_type="COLLATERAL")
        except Exception:
            return None
        return _extract_collateral_balance(payload)

    def _positions_value_usd(self) -> Decimal | None:
        data_api_client = getattr(self._stack, "data_api_client", None)
        portfolio_service = getattr(self._stack, "portfolio_service", None)
        funder_address = getattr(portfolio_service, "funder_address", None)
        if data_api_client is None or not funder_address:
            return None
        try:
            payload = data_api_client.get_value(user=funder_address)
        except Exception:
            return None
        return _extract_positions_value(payload)

    @staticmethod
    def _total_assets_usd(
        *,
        cash_balance: Decimal | None,
        positions_value: Decimal | None,
    ) -> Decimal | None:
        if cash_balance is None and positions_value is None:
            return None
        return (cash_balance or Decimal("0")) + (positions_value or Decimal("0"))

    def _effective_available_balance_usd(self, balance: Decimal | None) -> Decimal | None:
        if balance is None:
            return None
        runtime_config = getattr(self._context, "runtime_config", None)
        trading_config = getattr(runtime_config, "trading", None)
        use_available_balance = getattr(trading_config, "use_available_balance", True)
        min_cash_buffer_usd = getattr(trading_config, "min_cash_buffer_usd", Decimal("25"))
        if not use_available_balance:
            return balance
        return max(Decimal("0"), balance - Decimal(str(min_cash_buffer_usd)))

    def _with_live_available_balance(
        self,
        exposure: TemperatureExposureSnapshot,
    ) -> TemperatureExposureSnapshot:
        tradable_balance = self._effective_available_balance_usd(self._available_balance_usd())
        return exposure.model_copy(
            update={"available_balance_usd": tradable_balance or Decimal("0")}
        )

    def _prune_same_day_no_anchor_states(self, *, now) -> None:
        retained: dict[str, TemperatureSameDayNoAnchorState] = {}
        for market_event_id, state in self._same_day_no_anchor_states.items():
            local_today = now.astimezone(ZoneInfo(state.timezone)).date()
            if state.target_date < local_today:
                continue
            retained[market_event_id] = state
        self._same_day_no_anchor_states = retained

    def _persist_same_day_no_anchor_states(self) -> None:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return
        with self._state_lock:
            payload = {
                market_event_id: state.model_copy(deep=True)
                for market_event_id, state in self._same_day_no_anchor_states.items()
            }
        run_state_store.save_same_day_no_anchor_states(payload)

    def _persist_maintenance_state(self) -> None:
        run_state_store = getattr(self._stack, "run_state_store", None)
        if run_state_store is None:
            return
        with self._state_lock:
            payload = _PersistedLiveMaintenanceState(
                last_forecast_cycle_at=self._last_forecast_cycle_at,
                cycle_inputs=[cycle_input.model_copy(deep=True) for cycle_input in self._maintenance_cycle_inputs],
                breakout_watch_inputs=[
                    self._copy_breakout_watch_input(watch_input)
                    for watch_input in self._breakout_watch_inputs
                ],
                last_breakout_poll_at=self._last_breakout_poll_at,
                breakout_processed_signal_times=dict(self._breakout_processed_signal_times),
            )
        run_state_store.save_live_maintenance_state(payload.model_dump(mode="json"))


class TemperatureLiveDaemonService(TemperaturePaperDaemonService):
    _BACKGROUND_BREAKOUT_TICK_SECONDS = 1.0

    def _supports_background_breakout(self) -> bool:
        return callable(getattr(self._cycle_runner, "run_background_breakout_poll", None))

    def _run_background_breakout_loop(self) -> None:
        breakout_poll = getattr(self._cycle_runner, "run_background_breakout_poll", None)
        if not callable(breakout_poll):
            return
        while not self._stop_event.is_set():
            try:
                session_result = breakout_poll()
                if session_result is not None:
                    self._buffer_execution_summary(
                        build_temperature_execution_summary(session_result)
                    )
            except CycleStopRequestedError:
                return
            except Exception as exc:  # pragma: no cover - thread timing dependent
                if self._logger is not None:
                    self._logger.warning("breakout watcher 轮询失败：%s", exc)
            if self._stop_event.wait(self._BACKGROUND_BREAKOUT_TICK_SECONDS):
                return

    def run(self, *, max_cycles: int | None = None) -> TemperatureLiveDaemonReport:
        breakout_thread = None
        toggle_main_loop_breakout = getattr(
            self._cycle_runner,
            "set_main_loop_breakout_poll_enabled",
            None,
        )
        if self._supports_background_breakout():
            if callable(toggle_main_loop_breakout):
                toggle_main_loop_breakout(False)
            breakout_thread = threading.Thread(
                target=self._run_background_breakout_loop,
                name="temperature-live-breakout",
                daemon=True,
            )
            breakout_thread.start()
        try:
            return super().run(max_cycles=max_cycles)
        finally:
            self._stop_event.set()
            if breakout_thread is not None:
                breakout_thread.join(timeout=5)
            if callable(toggle_main_loop_breakout):
                toggle_main_loop_breakout(True)
            close_cycle_runner = getattr(self._cycle_runner, "close", None)
            if callable(close_cycle_runner):
                close_cycle_runner()


def build_env_temperature_live_daemon(context: BootstrapContext) -> TemperatureLiveDaemonService:
    stop_event = threading.Event()
    runner = EnvDrivenTemperatureLiveCycleRunner(context, stop_requested=stop_event.is_set)
    if not runner.config.enabled:
        raise ConfigurationError("POLYMARKET_AUTOMATION_ENABLED must be true to start the temperature live daemon")
    return TemperatureLiveDaemonService(
        cycle_runner=runner,
        logger=context.logger,
        stop_event=stop_event,
        report_path=(
            Path(context.env_settings.polymarket_automation_report_json)
            if context.env_settings.polymarket_automation_report_json
            else None
        ),
        heartbeat_path=(
            Path(context.env_settings.polymarket_automation_heartbeat_json)
            if context.env_settings.polymarket_automation_heartbeat_json
            else None
        ),
        telegram_notifier=build_env_telegram_notifier(context.env_settings, logger=context.logger),
        report_model=TemperatureLiveDaemonReport,
    )


__all__ = [
    "EnvDrivenTemperatureLiveCycleRunner",
    "TemperatureLiveCycleReport",
    "TemperatureLiveDaemonConfig",
    "TemperatureLiveDaemonReport",
    "TemperatureLiveDaemonService",
    "build_env_temperature_live_daemon",
    "daemon_report_json",
]
