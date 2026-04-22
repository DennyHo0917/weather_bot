from __future__ import annotations

import json
import os
import random
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from email.utils import parsedate_to_datetime
from math import ceil
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field

from pm_path_arb.app.bootstrap import BootstrapContext
from pm_path_arb.app.live_runtime import LiveRuntimeController
from pm_path_arb.app.temperature_paper_stack import TemperaturePaperStack, build_temperature_paper_stack
from pm_path_arb.common.errors import CycleStopRequestedError, IllegalStateTransitionError
from pm_path_arb.common.time import utc_now
from pm_path_arb.common.types import SystemRunState
from pm_path_arb.infra.notify import build_env_telegram_notifier
from pm_path_arb.temperature.catalog import CatalogSnapshot, MarketRejectionReason
from pm_path_arb.temperature.execution import PaperExecutionLedger
from pm_path_arb.temperature.market_semantics import round_temperature_bucket_for_unit
from pm_path_arb.temperature.models.markets import TemperatureBucketMarket, TemperatureMarketEvent
from pm_path_arb.temperature.orchestration import (
    TemperatureAutomationCityResult,
    TemperaturePaperCycleInput,
)
from pm_path_arb.temperature.orchestration.session import TemperaturePaperSessionResult
from pm_path_arb.temperature.risk import TemperatureExposureBuilder, TemperatureExposureSnapshot
from pm_path_arb.temperature.types import (
    ExecutionIntentAction,
    TemperatureBucketShape,
    TemperatureOrderState,
)

_FORECAST_CYCLE_INTERVAL_SECONDS = 600
_HOURLY_CYCLE_INTERVAL_SECONDS = _FORECAST_CYCLE_INTERVAL_SECONDS
_MIN_INTENT_PRINT_PROBABILITY = Decimal("0.55")
_MAX_EXECUTION_REASON_CHARS = 120


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")


class TemperatureIntentLogRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    market_name: str
    local_time: str
    direction: str
    bucket_label: str
    price: str
    shares: str
    model_probability: str = ""
    market_probability: str = ""
    official_temperature: str = ""
    predicted_temperature: str = ""
    execution_status: str = ""


class TemperatureExecutionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screened_buy_yes_count: int = 0
    approved_buy_no_count: int = 0
    submitted_entry_count: int = 0
    filled_entry_count: int = 0
    submitted_exit_count: int = 0
    filled_exit_count: int = 0
    top_yes_summaries: list[str] = Field(default_factory=list)
    intent_rows: list[TemperatureIntentLogRow] = Field(default_factory=list)


def _execution_summary_is_empty(summary: TemperatureExecutionSummary) -> bool:
    return (
        summary.screened_buy_yes_count == 0
        and summary.approved_buy_no_count == 0
        and summary.submitted_entry_count == 0
        and summary.filled_entry_count == 0
        and summary.submitted_exit_count == 0
        and summary.filled_exit_count == 0
        and not summary.top_yes_summaries
        and not summary.intent_rows
    )


def _execution_summary_from_cycle_report(cycle_report) -> TemperatureExecutionSummary:
    return TemperatureExecutionSummary(
        screened_buy_yes_count=int(getattr(cycle_report, "screened_buy_yes_count", 0) or 0),
        approved_buy_no_count=int(getattr(cycle_report, "approved_buy_no_count", 0) or 0),
        submitted_entry_count=int(getattr(cycle_report, "submitted_entry_count", 0) or 0),
        filled_entry_count=int(getattr(cycle_report, "filled_entry_count", 0) or 0),
        submitted_exit_count=int(getattr(cycle_report, "submitted_exit_count", 0) or 0),
        filled_exit_count=int(getattr(cycle_report, "filled_exit_count", 0) or 0),
        top_yes_summaries=list(getattr(cycle_report, "top_yes_summaries", []) or []),
        intent_rows=list(getattr(cycle_report, "intent_rows", []) or []),
    )


def _merge_execution_summaries(
    summaries: list[TemperatureExecutionSummary],
) -> TemperatureExecutionSummary:
    merged = TemperatureExecutionSummary()
    for summary in summaries:
        merged.screened_buy_yes_count += summary.screened_buy_yes_count
        merged.approved_buy_no_count += summary.approved_buy_no_count
        merged.submitted_entry_count += summary.submitted_entry_count
        merged.filled_entry_count += summary.filled_entry_count
        merged.submitted_exit_count += summary.submitted_exit_count
        merged.filled_exit_count += summary.filled_exit_count
        for top_yes_summary in summary.top_yes_summaries:
            if top_yes_summary in merged.top_yes_summaries:
                continue
            merged.top_yes_summaries.append(top_yes_summary)
        merged.intent_rows.extend(summary.intent_rows)
    if len(merged.top_yes_summaries) > 3:
        merged.top_yes_summaries = merged.top_yes_summaries[:3]
    return merged


def _format_execution_summary_message(
    summary: TemperatureExecutionSummary,
    *,
    prefix: str,
) -> str:
    top_yes = "；".join(summary.top_yes_summaries) if summary.top_yes_summaries else "无"
    return (
        f"{prefix}："
        f"YES 筛选 {summary.screened_buy_yes_count} 条，"
        f"NO 获批 {summary.approved_buy_no_count} 条，"
        f"入场提交 {summary.submitted_entry_count} 条/成交 {summary.filled_entry_count} 条，"
        f"离场提交 {summary.submitted_exit_count} 条/成交 {summary.filled_exit_count} 条，"
        f"Top YES：{top_yes}"
    )


def _apply_execution_summary_to_cycle_report(cycle_report, summary: TemperatureExecutionSummary):
    report_fields = getattr(type(cycle_report), "model_fields", {})
    update = {
        "screened_buy_yes_count": summary.screened_buy_yes_count,
        "approved_buy_no_count": summary.approved_buy_no_count,
        "submitted_entry_count": summary.submitted_entry_count,
        "filled_entry_count": summary.filled_entry_count,
        "submitted_exit_count": summary.submitted_exit_count,
        "filled_exit_count": summary.filled_exit_count,
        "intent_rows": summary.intent_rows,
    }
    if "top_yes_summaries" in report_fields:
        update["top_yes_summaries"] = summary.top_yes_summaries
    return cycle_report.model_copy(update=update)


def _display_width(text: str) -> int:
    width = 0
    for char in text:
        width += 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
    return width


def _pad_display(text: str, width: int) -> str:
    return text + (" " * max(width - _display_width(text), 0))


def _format_decimal(value: Decimal) -> str:
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return str(int(normalized))
    return format(normalized, "f")


def _to_fahrenheit(value_c: Decimal) -> Decimal:
    return (value_c * Decimal("9") / Decimal("5")) + Decimal("32")


def _format_probability(value: Decimal | None) -> str:
    if value is None:
        return ""
    percentage = (value * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    normalized = percentage.normalize()
    if normalized == normalized.to_integral_value():
        return f"{int(normalized)}%"
    return f"{format(normalized, 'f')}%"


def _should_print_intent(*, probability: Decimal) -> bool:
    return probability >= _MIN_INTENT_PRINT_PROBABILITY


def _format_local_time(timestamp: datetime, timezone_name: str) -> str:
    try:
        local_time = timestamp.astimezone(ZoneInfo(timezone_name))
    except Exception:
        return timestamp.isoformat(timespec="minutes")
    return local_time.strftime("%Y-%m-%d %H:%M")


def _format_temperature_number(value: Decimal | None) -> str | None:
    if value is None:
        return None
    normalized = value.normalize()
    if normalized == normalized.to_integral_value():
        return str(int(normalized))
    return format(normalized, "f")


def _format_temperature_value(value_c: Decimal | None, unit: str) -> str:
    if value_c is None:
        return ""
    unit_normalized = unit.upper()
    display_value = _to_fahrenheit(value_c) if unit_normalized == "F" else value_c
    rounded_bucket = round_temperature_bucket_for_unit(
        display_value,
        unit=unit_normalized,
    )
    return f"{rounded_bucket}°{unit_normalized}"


def _render_bucket_label(bucket: TemperatureBucketMarket) -> str:
    unit = (bucket.reference_unit or "C").upper()
    suffix = f"°{unit}"
    low = bucket.lower_bound_ref if unit == "F" else bucket.lower_bound_c
    high = bucket.upper_bound_ref if unit == "F" else bucket.upper_bound_c
    low_text = _format_temperature_number(low)
    high_text = _format_temperature_number(high)

    if bucket.bucket_shape is TemperatureBucketShape.EXACT and low_text is not None:
        return f"{low_text}{suffix}"
    if (
        bucket.bucket_shape is TemperatureBucketShape.BOUNDED
        and low_text is not None
        and high_text is not None
    ):
        return f"{low_text}-{high_text}{suffix}"
    if bucket.bucket_shape is TemperatureBucketShape.OPEN_HIGH and low_text is not None:
        return f"{low_text}{suffix}+"
    if bucket.bucket_shape is TemperatureBucketShape.OPEN_LOW and high_text is not None:
        return f"≤{high_text}{suffix}"
    return bucket.bucket_label


def _format_market_name(event: TemperatureMarketEvent) -> str:
    return f"{event.display_name} {event.target_date.isoformat()}"


def _predicted_temperature_text(
    distribution,
    *,
    forecast_snapshot,
    unit: str,
) -> str:
    official_forecast = getattr(forecast_snapshot, "official_forecast", None)
    if (
        official_forecast is not None
        and official_forecast.status == "success"
        and official_forecast.predicted_high_c is not None
    ):
        return _format_temperature_value(official_forecast.predicted_high_c, unit)
    probabilities = distribution.probabilities_by_temp_c
    if not probabilities:
        return ""
    total_probability = sum(probabilities.values(), Decimal("0"))
    if total_probability <= 0:
        return ""
    weighted_sum = sum(Decimal(temp_c) * probability for temp_c, probability in probabilities.items())
    mean_temp_c = weighted_sum / total_probability
    return _format_temperature_value(mean_temp_c, unit)


def _iter_order_transitions(intent_result) -> list[object]:
    transitions = []
    for update in getattr(intent_result, "order_transitions", []) or []:
        transitions.extend(getattr(update, "transitions", []) or [])
    return transitions


def _is_entry_intent(intent) -> bool:
    return (
        intent.action in {ExecutionIntentAction.CREATE, ExecutionIntentAction.REPLACE}
        and intent.position_id is None
    )


def _is_exit_intent(intent) -> bool:
    return intent.action is ExecutionIntentAction.EXIT or (
        intent.action is ExecutionIntentAction.REPLACE and intent.position_id is not None
    )


def _was_order_submitted(intent_result) -> bool:
    order = getattr(intent_result, "order", None)
    if order is None:
        return False
    if order.status in {
        TemperatureOrderState.RESTING,
        TemperatureOrderState.PARTIAL_FILL,
        TemperatureOrderState.FILLED,
    }:
        return True
    return any(
        getattr(transition, "to_state", None) == TemperatureOrderState.RESTING.value
        for transition in _iter_order_transitions(intent_result)
    )


def _was_order_filled(intent_result) -> bool:
    order = getattr(intent_result, "order", None)
    return bool(
        getattr(intent_result, "filled", False)
        or (order is not None and order.status is TemperatureOrderState.FILLED)
    )


def _format_execution_reason(reason: str | None) -> str:
    if not reason:
        return ""
    normalized = " ".join(str(reason).split())
    if not normalized:
        return ""
    if normalized.startswith("PolyApiException["):
        normalized = f"交易接口异常：{normalized}"
    elif normalized.startswith("RuntimeError:"):
        normalized = f"运行时异常：{normalized}"
    elif normalized.startswith("ConfigurationError:"):
        normalized = f"配置错误：{normalized}"
    elif normalized.startswith("ValueError:"):
        normalized = f"参数错误：{normalized}"
    elif normalized.startswith("http_"):
        normalized = f"HTTP 拒单：{normalized}"
    if len(normalized) <= _MAX_EXECUTION_REASON_CHARS:
        return normalized
    return normalized[: _MAX_EXECUTION_REASON_CHARS - 3] + "..."


def _latest_transition_reason(intent_result) -> str:
    for transition in reversed(_iter_order_transitions(intent_result)):
        reason = getattr(transition, "reason", None)
        if reason:
            return _format_execution_reason(reason)
    return ""


def _execution_status_text(intent_result) -> str:
    order = getattr(intent_result, "order", None)
    if order is None:
        return ""
    if _was_order_filled(intent_result):
        return "已成交"
    if order.status in {TemperatureOrderState.RESTING, TemperatureOrderState.PARTIAL_FILL}:
        return "已提交"
    if order.status is TemperatureOrderState.ERROR_PENDING_RECONCILE:
        reason = _latest_transition_reason(intent_result)
        return f"待对账（{reason}）" if reason else "待对账"
    if order.status is TemperatureOrderState.REJECTED:
        reason = _latest_transition_reason(intent_result)
        return f"已拒绝（{reason}）" if reason else "已拒绝"
    if order.status is TemperatureOrderState.CANCELED:
        return "已撤单"
    if _was_order_submitted(intent_result):
        return "已提交"
    return ""


def build_temperature_execution_summary(
    session_result: TemperaturePaperSessionResult,
) -> TemperatureExecutionSummary:
    screened_buy_yes_count = 0
    approved_buy_no_count = 0
    submitted_entry_count = 0
    filled_entry_count = 0
    submitted_exit_count = 0
    filled_exit_count = 0
    top_yes_candidates: list[tuple[float, str]] = []
    rows: list[TemperatureIntentLogRow] = []

    for output in session_result.batch_result.outputs:
        approved_by_candidate_id = {
            approved.envelope.candidate.candidate_id: approved
            for approved in output.cycle_result.risk_batch.approved
        }
        for approved in output.cycle_result.risk_batch.approved:
            candidate = approved.envelope.candidate
            if candidate.side == "buy_yes":
                screened_buy_yes_count += 1
                top_yes_candidates.append(
                    (
                        float(candidate.ev_net),
                        f"{approved.envelope.event.display_name} {approved.envelope.bucket.bucket_label} ev={candidate.ev_net:.3f}",
                    )
                )
            elif candidate.side == "buy_no":
                approved_buy_no_count += 1

        execution_result = getattr(output, "execution_result", None)
        if execution_result is None:
            continue

        for intent_result in execution_result.intent_results:
            intent = intent_result.intent
            if _is_entry_intent(intent):
                if _was_order_submitted(intent_result):
                    submitted_entry_count += 1
                if _was_order_filled(intent_result):
                    filled_entry_count += 1
            elif _is_exit_intent(intent):
                if _was_order_submitted(intent_result):
                    submitted_exit_count += 1
                if _was_order_filled(intent_result):
                    filled_exit_count += 1

            if intent.action not in {ExecutionIntentAction.CREATE, ExecutionIntentAction.REPLACE}:
                continue
            if intent.candidate_id is None or intent.price is None:
                continue

            approved = approved_by_candidate_id.get(intent.candidate_id)
            if approved is None:
                continue

            candidate = approved.envelope.candidate
            event = approved.envelope.event
            bucket = approved.envelope.bucket
            fair_value = approved.envelope.fair_value
            if not _should_print_intent(probability=fair_value.bucket_probability):
                continue

            execution_status = _execution_status_text(intent_result)
            if not execution_status:
                continue

            official_observation = output.cycle_input.forecast_snapshot.official_observation
            current_official_high_temp_c = None
            if official_observation is not None:
                current_official_high_temp_c = official_observation.observed_high_c
            rows.append(
                TemperatureIntentLogRow(
                    market_name=_format_market_name(event),
                    local_time=_format_local_time(intent.created_at, event.timezone),
                    direction="买YES" if candidate.side == "buy_yes" else "买NO",
                    bucket_label=_render_bucket_label(bucket),
                    price=_format_decimal(intent.price),
                    shares=_format_decimal(intent.size),
                    model_probability=(
                        _format_probability(fair_value.bucket_probability)
                        if candidate.side == "buy_yes"
                        else ""
                    ),
                    market_probability=(
                        _format_probability(candidate.market_price)
                        if candidate.side == "buy_yes"
                        else ""
                    ),
                    official_temperature=(
                        _format_temperature_value(current_official_high_temp_c, bucket.reference_unit)
                        if current_official_high_temp_c is not None
                        else ""
                    ),
                    predicted_temperature=(
                        _predicted_temperature_text(
                            output.cycle_input.distribution,
                            forecast_snapshot=output.cycle_input.forecast_snapshot,
                            unit=bucket.reference_unit,
                        )
                        if candidate.side == "buy_no"
                        else ""
                    ),
                    execution_status=execution_status,
                )
            )

    top_yes_candidates.sort(key=lambda item: item[0], reverse=True)
    return TemperatureExecutionSummary(
        screened_buy_yes_count=screened_buy_yes_count,
        approved_buy_no_count=approved_buy_no_count,
        submitted_entry_count=submitted_entry_count,
        filled_entry_count=filled_entry_count,
        submitted_exit_count=submitted_exit_count,
        filled_exit_count=filled_exit_count,
        top_yes_summaries=[summary for _ev_net, summary in top_yes_candidates[:3]],
        intent_rows=rows,
    )


def build_temperature_intent_rows(
    session_result: TemperaturePaperSessionResult,
) -> list[TemperatureIntentLogRow]:
    return build_temperature_execution_summary(session_result).intent_rows


def _format_cycle_summary(
    cycle: "TemperaturePaperCycleReport",
    *,
    display_cycle_number: int | None = None,
) -> str:
    screened_buy_yes_count = int(getattr(cycle, "screened_buy_yes_count", 0) or 0)
    approved_buy_no_count = int(getattr(cycle, "approved_buy_no_count", 0) or 0)
    submitted_entry_count = int(getattr(cycle, "submitted_entry_count", 0) or 0)
    filled_entry_count = int(getattr(cycle, "filled_entry_count", 0) or 0)
    submitted_exit_count = int(getattr(cycle, "submitted_exit_count", 0) or 0)
    filled_exit_count = int(getattr(cycle, "filled_exit_count", 0) or 0)
    top_yes_summaries = list(getattr(cycle, "top_yes_summaries", []) or [])
    top_yes = "；".join(top_yes_summaries) if top_yes_summaries else "无"
    catalog_warnings = list(getattr(cycle, "catalog_warnings", []) or [])
    visible_cycle_number = (
        cycle.cycle_number if display_cycle_number is None else display_cycle_number
    )
    warning_suffix = _format_catalog_warning_summary(catalog_warnings=catalog_warnings)
    return (
        f"第 {visible_cycle_number} 轮完成："
        f"过去 10 分钟汇总，"
        f"解析城市 {cycle.resolved_city_count} 个，"
        f"可交易事件 {cycle.eligible_event_count} 个，"
        f"YES 筛选 {screened_buy_yes_count} 条，"
        f"NO 获批 {approved_buy_no_count} 条，"
        f"入场提交 {submitted_entry_count} 条/成交 {filled_entry_count} 条，"
        f"离场提交 {submitted_exit_count} 条/成交 {filled_exit_count} 条，"
        f"Top YES：{top_yes}"
        f"{warning_suffix}"
    )


def _build_catalog_warnings(*, catalog_snapshots: list[CatalogSnapshot]) -> list[str]:
    unsupported_source_count = 0
    for snapshot in catalog_snapshots:
        unsupported_source_count += sum(
            1
            for rejected_event in snapshot.rejected_events
            if rejected_event.reason is MarketRejectionReason.UNSUPPORTED_RESOLUTION_SOURCE
        )

    warnings: list[str] = []
    if unsupported_source_count:
        warnings.append(
            "已拉黑 "
            f"{unsupported_source_count} 个非 WU 结算源市场：当前仅允许 wunderground.com 结算源"
        )
    return warnings


def _format_catalog_warning_summary(*, catalog_warnings: list[str]) -> str:
    normalized_warnings = [warning.strip() for warning in catalog_warnings if warning.strip()]
    if not normalized_warnings:
        return ""
    preview = "；".join(normalized_warnings[:2])
    if len(normalized_warnings) > 2:
        preview = f"{preview}；等 {len(normalized_warnings)} 条"
    return f"；告警：{preview}"


def _format_cycle_intent_table(cycle) -> str | None:
    rows = list(getattr(cycle, "intent_rows", []) or [])
    if not rows:
        return None

    headers = [
        "市场名称",
        "当地时间",
        "方向",
        "下单温度",
        "下单价格",
        "下单股数",
        "执行状态",
        "当前结算源温度",
        "预测温度",
    ]
    table_rows = [
        [
            row.market_name.replace("|", "/"),
            row.local_time.replace("|", "/"),
            row.direction.replace("|", "/"),
            row.bucket_label.replace("|", "/"),
            row.price.replace("|", "/"),
            row.shares.replace("|", "/"),
            row.execution_status.replace("|", "/"),
            row.official_temperature.replace("|", "/"),
            row.predicted_temperature.replace("|", "/"),
        ]
        for row in rows
    ]
    column_widths = []
    for index, header in enumerate(headers):
        content_width = max(_display_width(table_row[index]) for table_row in table_rows)
        column_widths.append(max(_display_width(header), content_width))

    def _render_separator() -> str:
        return "+" + "+".join("-" * (width + 2) for width in column_widths) + "+"

    def _render_row(cells: list[str]) -> str:
        padded = [_pad_display(cell, width) for cell, width in zip(cells, column_widths, strict=True)]
        return "| " + " | ".join(padded) + " |"

    lines = ["过去 10 分钟下单执行结果：", _render_separator(), _render_row(headers), _render_separator()]
    for table_row in table_rows:
        lines.append(_render_row(table_row))
    lines.append(_render_separator())
    return "\n".join(lines)


def _format_cycle_intent_telegram_table(cycle) -> str | None:
    rows = list(getattr(cycle, "intent_rows", []) or [])
    if not rows:
        return None

    headers = [
        "市场名称",
        "当地时间",
        "方向",
        "下单温度",
        "下单价格",
        "下单股数",
        "执行状态",
        "当前结算源温度",
        "预测温度",
    ]

    table_rows = [
        [
            row.market_name.replace("|", "/"),
            row.local_time.replace("|", "/"),
            row.direction.replace("|", "/"),
            row.bucket_label.replace("|", "/"),
            row.price.replace("|", "/"),
            row.shares.replace("|", "/"),
            row.execution_status.replace("|", "/"),
            row.official_temperature.replace("|", "/"),
            row.predicted_temperature.replace("|", "/"),
        ]
        for row in rows
    ]
    column_widths = []
    for index, header in enumerate(headers):
        content_width = max(_display_width(table_row[index]) for table_row in table_rows)
        column_widths.append(max(_display_width(header), content_width))

    def _render_separator() -> str:
        return "+" + "+".join("-" * (width + 2) for width in column_widths) + "+"

    def _render_row(cells: list[str]) -> str:
        padded = [_pad_display(cell, width) for cell, width in zip(cells, column_widths, strict=True)]
        return "| " + " | ".join(padded) + " |"

    lines = ["过去 10 分钟下单执行结果：", _render_separator(), _render_row(headers), _render_separator()]
    for table_row in table_rows:
        lines.append(_render_row(table_row))
    lines.append(_render_separator())
    return "\n".join(lines)


def _format_cycle_failure(*, cycle_number: int, exc: Exception, retry_in_seconds: int) -> str:
    if retry_in_seconds > 0:
        return f"第 {cycle_number} 轮失败：{type(exc).__name__}: {exc}，{retry_in_seconds}s 后重试"
    return f"第 {cycle_number} 轮失败：{type(exc).__name__}: {exc}"


def _seconds_until_next_hour(now: datetime) -> int:
    local_now = now.astimezone()
    next_hour = local_now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return max(ceil((next_hour - local_now).total_seconds()), 0)


def _local_forecast_cycle_start(timestamp: datetime) -> datetime:
    local_timestamp = timestamp.astimezone()
    cycle_minute = (local_timestamp.minute // 10) * 10
    return local_timestamp.replace(minute=cycle_minute, second=0, microsecond=0)


def _seconds_until_next_forecast_cycle(now: datetime) -> int:
    local_now = now.astimezone()
    next_cycle = _local_forecast_cycle_start(local_now) + timedelta(
        seconds=_FORECAST_CYCLE_INTERVAL_SECONDS
    )
    return max(ceil((next_cycle - local_now).total_seconds()), 0)


def _format_next_run_time(*, wait_seconds: int, now: datetime | None = None) -> str:
    base_time = (now or utc_now()).astimezone()
    next_run = base_time + timedelta(seconds=max(wait_seconds, 0))
    return next_run.strftime("%H:%M:%S")


class TemperaturePaperCycleReport(BaseModel):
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
    submitted_entry_count: int = 0
    filled_entry_count: int = 0
    submitted_exit_count: int = 0
    filled_exit_count: int = 0
    top_yes_summaries: list[str] = Field(default_factory=list)
    intent_rows: list[TemperatureIntentLogRow] = Field(default_factory=list)
    catalog_warnings: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


def _local_hour_start(timestamp: datetime) -> datetime:
    return timestamp.astimezone().replace(minute=0, second=0, microsecond=0)


def _build_maintenance_cycle_inputs(
    cycle_inputs: list[TemperaturePaperCycleInput],
    *,
    catalog_service,
    now: datetime,
    t1_seconds: int,
    last_forecast_cycle_at: datetime,
) -> list[TemperaturePaperCycleInput]:
    elapsed_t1_cycles = max(
        int((now - last_forecast_cycle_at).total_seconds() // max(t1_seconds, 1)),
        0,
    )
    refreshed_inputs: list[TemperaturePaperCycleInput] = []
    for cycle_input in cycle_inputs:
        refreshed_event = catalog_service.refresh_event(cycle_input.event) or cycle_input.event
        remaining_t1_cycles = cycle_input.remaining_t1_cycles
        if remaining_t1_cycles is not None:
            remaining_t1_cycles = max(remaining_t1_cycles - elapsed_t1_cycles, 0)
        refreshed_inputs.append(
            cycle_input.model_copy(
                update={
                    "event": refreshed_event,
                    "remaining_t1_cycles": remaining_t1_cycles,
                    "maintenance_only": True,
                }
            )
        )
    return refreshed_inputs


class TemperaturePaperDaemonReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    final_status: str
    stop_reason: str | None = None
    cycle_count: int
    cycles: list[TemperaturePaperCycleReport]
    errors: list[str]
    started_at: str
    finished_at: str
    transition_count: int


@dataclass(frozen=True, slots=True)
class TemperaturePaperDaemonConfig:
    enabled: bool
    cycle_interval_seconds: int
    cycle_jitter_seconds: int
    failure_backoff_seconds: int
    failure_backoff_max_seconds: int
    max_consecutive_failures: int
    step_count: int
    align_start_to_hour: bool = False


class TemperaturePaperCycleRunner(Protocol):
    @property
    def config(self) -> TemperaturePaperDaemonConfig: ...

    def stop_reason(self) -> str | None: ...

    def next_wait_seconds(self, now: datetime | None = None) -> int: ...

    def should_log_next_wait(self, now: datetime | None = None) -> bool: ...

    def planned_discovery_mode(self, now: datetime | None = None) -> str: ...

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport: ...

    def recover_from_error(self, error: Exception) -> None: ...


class EnvDrivenTemperaturePaperCycleRunner:
    def __init__(
        self,
        context: BootstrapContext,
        *,
        stop_requested=None,
        stack: TemperaturePaperStack | None = None,
    ) -> None:
        self._context = context
        self._stop_requested = stop_requested or (lambda: False)
        self._stack = stack or build_temperature_paper_stack(context)
        self._ledger = PaperExecutionLedger()
        self._exposure = TemperatureExposureSnapshot()
        self._exposure_builder = TemperatureExposureBuilder()
        self._tracked_events_by_id: dict[str, TemperatureMarketEvent] = {}
        self._maintenance_cycle_inputs: list[TemperaturePaperCycleInput] = []
        self._last_forecast_cycle_at: datetime | None = None
        self._config = TemperaturePaperDaemonConfig(
            enabled=context.env_settings.polymarket_automation_enabled,
            cycle_interval_seconds=_HOURLY_CYCLE_INTERVAL_SECONDS,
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
            align_start_to_hour=False,
        )

    def _reset_runtime_state(self) -> None:
        self._ledger = PaperExecutionLedger()
        self._exposure = TemperatureExposureSnapshot()
        self._tracked_events_by_id = {}
        self._maintenance_cycle_inputs = []
        self._last_forecast_cycle_at = None

    def recover_from_error(self, error: Exception) -> None:
        del error
        self._reset_runtime_state()

    @property
    def config(self) -> TemperaturePaperDaemonConfig:
        return self._config

    def stop_reason(self) -> str | None:
        if self._stop_requested():
            return "manual_stop"
        if self._kill_switch_active():
            return "kill_switch_active"
        return None

    def next_wait_seconds(self, now: datetime | None = None) -> int:
        reference_time = now or utc_now()
        if (
            self._last_forecast_cycle_at is not None
            and _local_forecast_cycle_start(reference_time)
            > _local_forecast_cycle_start(self._last_forecast_cycle_at)
        ):
            return 0
        if self._last_forecast_cycle_at is None or not self._maintenance_cycle_inputs:
            return _seconds_until_next_forecast_cycle(reference_time)
        return min(
            self._stack.strategy_config.execution.t1_seconds,
            _seconds_until_next_forecast_cycle(reference_time),
        )

    def should_log_next_wait(self, now: datetime | None = None) -> bool:
        reference_time = now or utc_now()
        wait_seconds = self.next_wait_seconds(reference_time)
        if wait_seconds <= 0:
            return True
        return self._should_run_forecast_cycle(reference_time + timedelta(seconds=wait_seconds))

    def planned_discovery_mode(self, now: datetime | None = None) -> str:
        reference_time = now or utc_now()
        return "global_scan" if self._should_run_forecast_cycle(reference_time) else "t1_maintenance"

    def run_cycle(self, cycle_number: int) -> TemperaturePaperCycleReport:
        self._raise_if_stopping("cycle bootstrap")
        started_at = utc_now()
        if self._should_run_forecast_cycle(started_at):
            return self._run_forecast_cycle(cycle_number=cycle_number, started_at=started_at)
        return self._run_maintenance_cycle(cycle_number=cycle_number, started_at=started_at)

    def _run_forecast_cycle(
        self,
        *,
        cycle_number: int,
        started_at: datetime,
    ) -> TemperaturePaperCycleReport:
        result = self._stack.automation_service.run_once(
            strategy_config=self._stack.strategy_config,
            now=started_at,
            step_count=self._config.step_count,
            run_id=f"temperature-daemon-{cycle_number}",
            export_replay_dataset=True,
            initial_ledger=self._ledger,
            initial_exposure=self._exposure,
        )
        if result.session_result is not None:
            self._ledger = result.session_result.batch_result.ledger.model_copy(deep=True)
            for output in result.session_result.batch_result.outputs:
                self._tracked_events_by_id[output.cycle_input.event.market_event_id] = output.cycle_input.event
            self._exposure = self._exposure_builder.from_ledger(
                ledger=self._ledger,
                events=list(self._tracked_events_by_id.values()),
                previous=self._exposure,
            )
            self._maintenance_cycle_inputs = [
                output.cycle_input.model_copy(update={"maintenance_only": True})
                for output in result.session_result.batch_result.outputs
            ]
        else:
            self._maintenance_cycle_inputs = []
        self._last_forecast_cycle_at = started_at
        finished_at = utc_now()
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
        )

    def _run_maintenance_cycle(
        self,
        *,
        cycle_number: int,
        started_at: datetime,
    ) -> TemperaturePaperCycleReport:
        if self._last_forecast_cycle_at is None or not self._maintenance_cycle_inputs:
            raise RuntimeError("maintenance cycle requested before forecast cache is available")
        maintenance_inputs = _build_maintenance_cycle_inputs(
            self._maintenance_cycle_inputs,
            catalog_service=self._stack.catalog_service,
            now=started_at,
            t1_seconds=self._stack.strategy_config.execution.t1_seconds,
            last_forecast_cycle_at=self._last_forecast_cycle_at,
        )
        session_result = self._stack.session_service.run_session(
            strategy_config=self._stack.strategy_config,
            cycle_inputs=maintenance_inputs,
            now=started_at,
            run_id=f"temperature-daemon-maintenance-{cycle_number}",
            export_replay_dataset=False,
            initial_ledger=self._ledger,
            initial_exposure=self._exposure,
        )
        self._ledger = session_result.batch_result.ledger.model_copy(deep=True)
        for output in session_result.batch_result.outputs:
            self._tracked_events_by_id[output.cycle_input.event.market_event_id] = output.cycle_input.event
        self._exposure = self._exposure_builder.from_ledger(
            ledger=self._ledger,
            events=list(self._tracked_events_by_id.values()),
            previous=self._exposure,
        )
        self._maintenance_cycle_inputs = [
            output.cycle_input.model_copy(update={"maintenance_only": True})
            for output in session_result.batch_result.outputs
        ]
        finished_at = utc_now()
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
        )

    def _build_cycle_report(
        self,
        *,
        cycle_number: int,
        started_at: datetime,
        finished_at: datetime,
        session_result: TemperaturePaperSessionResult | None,
        discovery_mode: str,
        city_results: list[TemperatureAutomationCityResult],
        eligible_event_count: int,
        rejected_event_count: int,
        catalog_warnings: list[str],
    ) -> TemperaturePaperCycleReport:
        execution_summary = (
            build_temperature_execution_summary(session_result)
            if session_result is not None
            else TemperatureExecutionSummary()
        )
        warnings = list(catalog_warnings)
        warnings.extend(
            warning
            for city_result in city_results
            for warning in city_result.warnings
        )
        return TemperaturePaperCycleReport(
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
            screened_buy_yes_count=execution_summary.screened_buy_yes_count,
            approved_buy_no_count=execution_summary.approved_buy_no_count,
            submitted_entry_count=execution_summary.submitted_entry_count,
            filled_entry_count=execution_summary.filled_entry_count,
            submitted_exit_count=execution_summary.submitted_exit_count,
            filled_exit_count=execution_summary.filled_exit_count,
            top_yes_summaries=execution_summary.top_yes_summaries,
            intent_rows=execution_summary.intent_rows,
            catalog_warnings=catalog_warnings,
            warnings=warnings,
        )

    def _should_run_forecast_cycle(self, now: datetime) -> bool:
        if self._last_forecast_cycle_at is None or not self._maintenance_cycle_inputs:
            return True
        return _local_forecast_cycle_start(now) > _local_forecast_cycle_start(
            self._last_forecast_cycle_at
        )

    def _kill_switch_active(self) -> bool:
        kill_switch_path = self._stack.strategy_config.runtime.kill_switch_file
        return bool(kill_switch_path and kill_switch_path.exists())

    def _raise_if_stopping(self, phase: str) -> None:
        if self._stop_requested():
            raise CycleStopRequestedError(f"cycle stop requested during {phase}")


class TemperaturePaperDaemonService:
    def __init__(
        self,
        *,
        cycle_runner: TemperaturePaperCycleRunner,
        runtime_controller: LiveRuntimeController | None = None,
        logger=None,
        stop_event: threading.Event | None = None,
        random_source: random.Random | None = None,
        report_path: Path | None = None,
        heartbeat_path: Path | None = None,
        telegram_notifier=None,
        report_model: type[BaseModel] | None = None,
    ) -> None:
        self._cycle_runner = cycle_runner
        self._runtime_controller = runtime_controller or LiveRuntimeController()
        self._logger = logger
        self._stop_event = stop_event or threading.Event()
        self._random = random_source or random.Random()
        self._stop_reason: str | None = None
        self._report_path = report_path
        self._heartbeat_path = heartbeat_path
        self._telegram_notifier = telegram_notifier
        self._report_model = report_model or TemperaturePaperDaemonReport
        self._deferred_execution_lock = threading.Lock()
        self._deferred_execution_summaries: list[TemperatureExecutionSummary] = []
        self._pending_telegram_execution_summary: TemperatureExecutionSummary | None = None

    @staticmethod
    def _log_context(*, run_id: str, discovery_mode: str | None = None) -> str:
        parts = [f"pid={os.getpid()}", f"run_id={run_id}"]
        if discovery_mode is not None:
            parts.append(f"discovery_mode={discovery_mode}")
        return " ".join(parts)

    @staticmethod
    def _should_surface_cycle(cycle_report: TemperaturePaperCycleReport) -> bool:
        return cycle_report.discovery_mode not in {"t1_maintenance", "breakout_poll"}

    def _should_log_next_wait(self, *, backoff_override_seconds: int | None) -> bool:
        if backoff_override_seconds is not None:
            return True
        runner_decider = getattr(self._cycle_runner, "should_log_next_wait", None)
        if callable(runner_decider):
            try:
                return bool(runner_decider(utc_now()))
            except TypeError:
                return bool(runner_decider())
        return True

    def request_stop(self, reason: str = "manual_stop") -> None:
        self._stop_reason = reason
        self._stop_event.set()

    def _recover_cycle_runner(self, error: Exception) -> bool:
        recover = getattr(self._cycle_runner, "recover_from_error", None)
        if not callable(recover):
            return False
        recover(error)
        return True

    def _buffer_execution_summary(self, summary: TemperatureExecutionSummary) -> None:
        if _execution_summary_is_empty(summary):
            return
        with self._deferred_execution_lock:
            self._deferred_execution_summaries.append(summary)

    def _buffer_unsurfaced_cycle_report(self, cycle_report) -> None:
        self._buffer_execution_summary(_execution_summary_from_cycle_report(cycle_report))

    def _snapshot_deferred_execution_summaries(self) -> list[TemperatureExecutionSummary]:
        with self._deferred_execution_lock:
            return list(self._deferred_execution_summaries)

    def _clear_deferred_execution_summaries(self) -> None:
        with self._deferred_execution_lock:
            self._deferred_execution_summaries.clear()

    def _prepare_surfaced_cycle_report(self, cycle_report):
        deferred = self._snapshot_deferred_execution_summaries()
        if not deferred:
            return cycle_report
        merged = _merge_execution_summaries(
            [*deferred, _execution_summary_from_cycle_report(cycle_report)]
        )
        return _apply_execution_summary_to_cycle_report(cycle_report, merged)

    def _prepare_telegram_cycle_report(self, cycle_report):
        pending = self._pending_telegram_execution_summary
        if pending is None:
            return cycle_report
        merged = _merge_execution_summaries(
            [pending, _execution_summary_from_cycle_report(cycle_report)]
        )
        return _apply_execution_summary_to_cycle_report(cycle_report, merged)

    def _flush_final_telegram_summary(self) -> None:
        if self._telegram_notifier is None:
            self._pending_telegram_execution_summary = None
            self._clear_deferred_execution_summaries()
            return
        summaries = self._snapshot_deferred_execution_summaries()
        if self._pending_telegram_execution_summary is not None:
            summaries.insert(0, self._pending_telegram_execution_summary)
        if not summaries:
            return
        merged = _merge_execution_summaries(summaries)
        if _execution_summary_is_empty(merged):
            return
        summary = _format_execution_summary_message(
            merged,
            prefix="停止前补发过去 10 分钟下单汇总",
        )
        table = _format_cycle_intent_telegram_table(
            SimpleNamespace(intent_rows=merged.intent_rows)
        )
        try:
            self._telegram_notifier.send_cycle_update(summary=summary, table=table)
        except Exception as exc:  # pragma: no cover - network dependent
            if self._logger is not None:
                self._logger.warning("telegram 停止前补发失败：%s", exc)
            return
        self._pending_telegram_execution_summary = None
        self._clear_deferred_execution_summaries()

    def run(self, *, max_cycles: int | None = None) -> TemperaturePaperDaemonReport:
        started_at = utc_now()
        system_run, transition_records = self._runtime_controller.start()
        cycles: list[TemperaturePaperCycleReport] = []
        errors: list[str] = []
        consecutive_failures = 0
        override_wait_seconds: int | None = None

        startup_wait_seconds = self._initial_start_wait_seconds()
        if startup_wait_seconds > 0:
            if self._logger is not None:
                startup_mode = self._cycle_runner.planned_discovery_mode(utc_now())
                self._logger.info(
                    "%s 当前非整点，等待到 %s 后启动",
                    self._log_context(run_id=str(system_run.run_id), discovery_mode=startup_mode),
                    _format_next_run_time(wait_seconds=startup_wait_seconds),
                )
            self._write_heartbeat(
                run_id=str(system_run.run_id),
                status=system_run.status.value,
                cycles=cycles,
                errors=errors,
                phase="startup_waiting",
                active_cycle_number=1,
            )
            if self._stop_event.wait(startup_wait_seconds):
                if self._stop_reason is None:
                    self._stop_reason = "manual_stop"

        while not self._stop_event.is_set():
            if max_cycles is not None and len(cycles) >= max_cycles:
                self.request_stop("max_cycles_reached")
                break

            external_stop_reason = self._cycle_runner.stop_reason()
            if external_stop_reason is not None:
                self.request_stop(external_stop_reason)
                break

            self._write_heartbeat(
                run_id=str(system_run.run_id),
                status=system_run.status.value,
                cycles=cycles,
                errors=errors,
                phase="cycle_started",
                active_cycle_number=len(cycles) + 1,
            )
            try:
                planned_mode = self._cycle_runner.planned_discovery_mode(utc_now())
                cycle_report = self._cycle_runner.run_cycle(len(cycles) + 1)
                cycles.append(cycle_report)
                consecutive_failures = 0
                override_wait_seconds = None
                surfaced = self._should_surface_cycle(cycle_report)
                if surfaced:
                    cycle_report = self._prepare_surfaced_cycle_report(cycle_report)
                    cycles[-1] = cycle_report
                    self._clear_deferred_execution_summaries()
                else:
                    self._buffer_unsurfaced_cycle_report(cycle_report)
                surfaced_cycle_number = sum(
                    1 for completed_cycle in cycles if self._should_surface_cycle(completed_cycle)
                )
                surface_summary = _format_cycle_summary(
                    cycle_report,
                    display_cycle_number=surfaced_cycle_number,
                )
                if self._logger is not None and surfaced:
                    self._logger.info(
                        "%s temperature paper daemon %s",
                        self._log_context(
                            run_id=str(system_run.run_id),
                            discovery_mode=cycle_report.discovery_mode,
                        ),
                        surface_summary,
                    )
                    intent_table = _format_cycle_intent_table(cycle_report)
                    if intent_table is not None:
                        self._logger.info(intent_table)
                else:
                    intent_table = _format_cycle_intent_table(cycle_report)
                telegram_cycle_report = (
                    self._prepare_telegram_cycle_report(cycle_report)
                    if surfaced
                    else cycle_report
                )
                telegram_summary = _format_cycle_summary(
                    telegram_cycle_report,
                    display_cycle_number=surfaced_cycle_number,
                )
                telegram_intent_table = _format_cycle_intent_telegram_table(
                    telegram_cycle_report
                )
                if self._telegram_notifier is not None and surfaced:
                    try:
                        self._telegram_notifier.send_cycle_update(
                            summary=telegram_summary,
                            table=telegram_intent_table,
                        )
                        self._pending_telegram_execution_summary = None
                    except Exception as exc:  # pragma: no cover - network dependent
                        self._pending_telegram_execution_summary = (
                            _execution_summary_from_cycle_report(telegram_cycle_report)
                        )
                        if self._logger is not None:
                            self._logger.warning("telegram 推送失败：%s", exc)
                if system_run.status in {SystemRunState.DEGRADED, SystemRunState.PAUSED}:
                    system_run, recovered = self._runtime_controller.transition(
                        system_run,
                        SystemRunState.READY,
                        trigger="cycle_recovered",
                    )
                    transition_records.extend(recovered)
                self._write_heartbeat(
                    run_id=str(system_run.run_id),
                    status=system_run.status.value,
                    cycles=cycles,
                    errors=errors,
                    phase="cycle_completed",
                )
                if max_cycles is not None and len(cycles) >= max_cycles:
                    self.request_stop("max_cycles_reached")
                    break
            except IllegalStateTransitionError as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
                consecutive_failures += 1
                override_wait_seconds = self._retry_wait_seconds_for(exc, consecutive_failures)
                recovered_runner = self._recover_cycle_runner(exc)
                if self._logger is not None:
                    recovery_suffix = "，已重置运行态准备重试" if recovered_runner else ""
                    self._logger.error(
                        "%s temperature paper daemon %s%s",
                        self._log_context(
                            run_id=str(system_run.run_id),
                            discovery_mode=planned_mode,
                        ),
                        _format_cycle_failure(
                            cycle_number=len(cycles) + 1,
                            exc=exc,
                            retry_in_seconds=override_wait_seconds or 0,
                        ),
                        recovery_suffix,
                    )
                if system_run.status == SystemRunState.READY:
                    system_run, degraded = self._runtime_controller.transition(
                        system_run,
                        SystemRunState.DEGRADED,
                        trigger="cycle_failed",
                        reason=type(exc).__name__,
                        payload={"error": str(exc), "source": "temperature_paper_daemon"},
                    )
                    transition_records.extend(degraded)
                if (
                    consecutive_failures >= self._cycle_runner.config.max_consecutive_failures
                    and system_run.status in {SystemRunState.READY, SystemRunState.DEGRADED}
                ):
                    system_run, paused = self._runtime_controller.transition(
                        system_run,
                        SystemRunState.PAUSED,
                        trigger="consecutive_failures_exceeded",
                        reason=type(exc).__name__,
                        payload={
                            "error": str(exc),
                            "consecutive_failures": consecutive_failures,
                            "source": "temperature_paper_daemon",
                        },
                    )
                    transition_records.extend(paused)
                self._write_heartbeat(
                    run_id=str(system_run.run_id),
                    status=system_run.status.value,
                    cycles=cycles,
                    errors=errors,
                    phase="illegal_transition_recovered",
                    active_cycle_number=len(cycles) + 1,
                )
            except CycleStopRequestedError:
                if self._stop_reason is None:
                    self._stop_reason = "manual_stop"
                self._write_heartbeat(
                    run_id=str(system_run.run_id),
                    status=system_run.status.value,
                    cycles=cycles,
                    errors=errors,
                    phase="cycle_interrupted",
                    active_cycle_number=len(cycles) + 1,
                )
                break
            except Exception as exc:  # pragma: no cover
                errors.append(f"{type(exc).__name__}: {exc}")
                consecutive_failures += 1
                override_wait_seconds = self._retry_wait_seconds_for(exc, consecutive_failures)
                if self._logger is not None:
                    self._logger.error(
                        "%s temperature paper daemon %s",
                        self._log_context(
                            run_id=str(system_run.run_id),
                            discovery_mode=planned_mode,
                        ),
                        _format_cycle_failure(
                            cycle_number=len(cycles) + 1,
                            exc=exc,
                            retry_in_seconds=override_wait_seconds or 0,
                        ),
                    )
                if system_run.status == SystemRunState.READY:
                    system_run, degraded = self._runtime_controller.transition(
                        system_run,
                        SystemRunState.DEGRADED,
                        trigger="cycle_failed",
                        reason=type(exc).__name__,
                        payload={"error": str(exc)},
                    )
                    transition_records.extend(degraded)
                if (
                    consecutive_failures >= self._cycle_runner.config.max_consecutive_failures
                    and system_run.status in {SystemRunState.READY, SystemRunState.DEGRADED}
                ):
                    system_run, paused = self._runtime_controller.transition(
                        system_run,
                        SystemRunState.PAUSED,
                        trigger="consecutive_failures_exceeded",
                        reason=type(exc).__name__,
                        payload={
                            "error": str(exc),
                            "consecutive_failures": consecutive_failures,
                        },
                    )
                    transition_records.extend(paused)
                self._write_heartbeat(
                    run_id=str(system_run.run_id),
                    status=system_run.status.value,
                    cycles=cycles,
                    errors=errors,
                    phase="cycle_failed",
                    active_cycle_number=len(cycles) + 1,
                )

            wait_seconds = self._next_wait_seconds(backoff_override_seconds=override_wait_seconds)
            if (
                wait_seconds > 0
                and self._logger is not None
                and not self._stop_event.is_set()
                and self._should_log_next_wait(backoff_override_seconds=override_wait_seconds)
            ):
                self._logger.info(
                    "%s 下次运行时间 %s",
                    self._log_context(
                        run_id=str(system_run.run_id),
                        discovery_mode=self._cycle_runner.planned_discovery_mode(
                            utc_now() + timedelta(seconds=wait_seconds)
                        ),
                    ),
                    _format_next_run_time(wait_seconds=wait_seconds),
                )
            if wait_seconds > 0 and self._stop_event.wait(wait_seconds):
                if self._stop_reason is None:
                    self._stop_reason = "manual_stop"
                break

        self._flush_final_telegram_summary()
        system_run, stop_records = self._runtime_controller.graceful_stop(
            system_run,
            trigger=self._stop_reason or "daemon_stop",
        )
        transition_records.extend(stop_records)
        finished_at = utc_now()
        report = self._report_model(
            run_id=str(system_run.run_id),
            final_status=system_run.status.value,
            stop_reason=self._stop_reason,
            cycle_count=len(cycles),
            cycles=cycles,
            errors=errors,
            started_at=started_at.isoformat(),
            finished_at=finished_at.isoformat(),
            transition_count=len(transition_records),
        )
        if self._report_path is not None:
            _write_json(self._report_path, report.model_dump(mode="json"))
        self._write_heartbeat(
            run_id=report.run_id,
            status=report.final_status,
            cycles=cycles,
            errors=errors,
            final=True,
            stop_reason=report.stop_reason,
            phase="stopped",
        )
        return report

    def _write_heartbeat(
        self,
        *,
        run_id: str,
        status: str,
        cycles: list[TemperaturePaperCycleReport],
        errors: list[str],
        final: bool = False,
        stop_reason: str | None = None,
        phase: str | None = None,
        active_cycle_number: int | None = None,
    ) -> None:
        if self._heartbeat_path is None:
            return
        last_cycle = cycles[-1].model_dump(mode="json") if cycles else None
        _write_json(
            self._heartbeat_path,
            {
                "run_id": run_id,
                "status": status,
                "stop_reason": stop_reason,
                "cycle_count": len(cycles),
                "error_count": len(errors),
                "errors": errors[-10:],
                "last_cycle": last_cycle,
                "final": final,
                "phase": phase,
                "active_cycle_number": active_cycle_number,
                "updated_at": utc_now().isoformat(),
            },
        )

    def _next_wait_seconds(self, *, backoff_override_seconds: int | None = None) -> int:
        if backoff_override_seconds is not None:
            return max(backoff_override_seconds, 0)
        runner_wait = getattr(self._cycle_runner, "next_wait_seconds", None)
        if callable(runner_wait):
            try:
                return max(int(runner_wait(utc_now())), 0)
            except TypeError:
                return max(int(runner_wait()), 0)
        return _seconds_until_next_forecast_cycle(utc_now())

    def _initial_start_wait_seconds(self) -> int:
        if not getattr(self._cycle_runner.config, "align_start_to_hour", False):
            return 0
        now = utc_now().astimezone()
        if (
            now.minute % 10 == 0
            and now.second == 0
            and now.microsecond == 0
        ):
            return 0
        return _seconds_until_next_forecast_cycle(now)

    def _retry_wait_seconds_for(self, exc: Exception, consecutive_failures: int) -> int:
        base = max(self._cycle_runner.config.failure_backoff_seconds, 0)
        maximum = max(self._cycle_runner.config.failure_backoff_max_seconds, base)
        retry_after = self._retry_after_seconds(exc)
        if retry_after is not None:
            return min(max(retry_after, base), maximum)
        if base <= 0:
            return 0
        exponent = max(consecutive_failures - 1, 0)
        return min(base * (2**exponent), maximum)

    @staticmethod
    def _retry_after_seconds(exc: Exception) -> int | None:
        if not isinstance(exc, httpx.HTTPStatusError):
            return None
        header = exc.response.headers.get("Retry-After")
        if header is None:
            return None
        value = header.strip()
        if not value:
            return None
        if value.isdigit():
            return max(int(value), 0)
        try:
            target = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        return max(int((target - utc_now()).total_seconds()), 0)


def build_env_temperature_paper_daemon(context: BootstrapContext) -> TemperaturePaperDaemonService:
    stop_event = threading.Event()
    runner = EnvDrivenTemperaturePaperCycleRunner(context, stop_requested=stop_event.is_set)
    if not runner.config.enabled:
        raise ConfigurationError("POLYMARKET_AUTOMATION_ENABLED must be true to start the temperature daemon")
    return TemperaturePaperDaemonService(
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
    )


def daemon_report_json(report: TemperaturePaperDaemonReport) -> str:
    return json.dumps(report.model_dump(mode="json"), indent=2, default=str)
