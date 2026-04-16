from __future__ import annotations

from datetime import UTC, datetime, time
from decimal import Decimal
import logging
import threading
from zoneinfo import ZoneInfo

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.config import TemperatureForecastConfig
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.forecast.ensemble import EnsembleBuildResult, TemperatureEnsembleService
from pm_path_arb.temperature.forecast.official_forecasts import TemperatureOfficialForecastService
from pm_path_arb.temperature.forecast.observations import TemperatureOfficialObservationService
from pm_path_arb.temperature.market_semantics import round_temperature_bucket_for_unit
from pm_path_arb.temperature.forecast.registry import ForecastProviderRegistry
from pm_path_arb.temperature.models.forecasts import (
    ForecastSnapshot,
    ProviderForecast,
    TemperatureDistribution,
)
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderKind, ProviderStatus

_OFFICIAL_WARNING_THROTTLE_SECONDS = 300


def _format_official_reason(reason: str | None) -> str:
    if reason in {None, "", "unknown"}:
        return "未知原因"
    if reason == "wunderground_observation_not_yet_available":
        return "history 返回空数据，官方数据尚未发布"
    if reason == "wunderground_realtime_observation_unavailable":
        return "WU 实时观测接口暂不可用"
    if reason == "wunderground_timeseries_observation_unavailable":
        return "WU 真实历史接口暂不可用"
    if reason.startswith("wunderground_timeseries_observation_unavailable:"):
        detail = reason.split(":", 1)[1].strip()
        if detail:
            return f"WU 真实历史接口暂不可用（{detail}）"
        return "WU 真实历史接口暂不可用"
    if reason.startswith("wunderground_daily_hourly_mismatch:"):
        parts = {}
        for item in reason.split(":", 1)[1].split(":"):
            if "=" not in item:
                continue
            key, value = item.split("=", 1)
            parts[key] = value
        daily = parts.get("daily")
        hourly = parts.get("hourly")
        if daily is not None and hourly is not None:
            return f"WU 日最高温与逐小时高温不一致（日高温={daily}°F，小时高温={hourly}°F）"
        return "WU 日最高温与逐小时高温不一致"
    if reason == "weather_gov_missing_station_id":
        return "weather.gov 缺少站点 ID"
    return reason


def _official_observation_warning(reason: str | None) -> tuple[str, tuple[str, ...]]:
    if reason == "wunderground_observation_not_yet_available":
        return (
            "官方观测暂不可用，跳过城市：%s %s，原因：history 返回空数据，官方数据尚未发布",
            (),
        )
    return ("官方观测获取失败，跳过城市：%s %s，原因：%s", (_format_official_reason(reason),))


def _official_forecast_warning(reason: str | None) -> tuple[str, tuple[str, ...]]:
    return ("官方预报获取失败，跳过城市：%s %s，原因：%s", (_format_official_reason(reason),))


def _official_forecast_mismatch_warning(reason: str | None) -> tuple[str, tuple[str, ...]]:
    return (
        "官方预报存在日/小时高温偏差，继续使用日高温：%s %s，原因：%s",
        (_format_official_reason(reason),),
    )


def _observation_guard_not_required(
    *,
    request: ForecastRequest,
    built_at: datetime,
) -> bool:
    local_now = built_at.astimezone(ZoneInfo(request.timezone))
    return request.target_date != local_now.date()


def _same_day_observation_guard_details(
    *,
    local_time: time,
    guard_local_time: time,
) -> str:
    return (
        f"same-day observation guard is active after {guard_local_time.strftime('%H:%M')} local; "
        f"current local time is {local_time.strftime('%H:%M')}"
    )


class TemperatureForecastPipelineService:
    def __init__(
        self,
        *,
        registry: ForecastProviderRegistry,
        ensemble_service: TemperatureEnsembleService | None = None,
        observation_service: TemperatureOfficialObservationService | None = None,
        official_forecast_service: TemperatureOfficialForecastService | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._registry = registry
        self._ensemble_service = ensemble_service or TemperatureEnsembleService()
        self._observation_service = observation_service or TemperatureOfficialObservationService()
        self._official_forecast_service = (
            official_forecast_service or TemperatureOfficialForecastService()
        )
        self._logger = logger
        self._official_warning_lock = threading.Lock()
        self._last_official_warning_at: dict[tuple[str, str, str, str], datetime] = {}

    @staticmethod
    def _assess_official_observation_trading_guard(
        *,
        request: ForecastRequest,
        config: TemperatureForecastConfig,
        built_at: datetime,
        official_observation,
    ) -> tuple[bool, str | None, str | None]:
        if _observation_guard_not_required(request=request, built_at=built_at):
            return True, None, None

        local_now = built_at.astimezone(ZoneInfo(request.timezone))
        point_count = (
            0
            if official_observation is None or official_observation.status != "success"
            else len(official_observation.hourly_points)
        )
        latest_observed_at = None
        if official_observation is not None and official_observation.status == "success":
            latest_observed_at = official_observation.latest_observed_at
            if latest_observed_at is None and official_observation.hourly_points:
                latest_observed_at = official_observation.hourly_points[-1].ts_utc
        if point_count > 0:
            if latest_observed_at is None:
                return (
                    False,
                    "official_observation_missing_latest_timestamp",
                    "same-day official observation reported point(s) without a latest timestamp",
                )
            age_minutes = official_observation.minutes_since_latest
            if age_minutes is None:
                age_minutes = max(0, int((built_at - latest_observed_at).total_seconds() // 60))
            if age_minutes > config.same_day_observation_max_age_minutes:
                return (
                    False,
                    "official_observation_stale_after_first_point",
                    (
                        f"latest same-day point at {latest_observed_at.isoformat()} "
                        f"is {age_minutes} minute(s) old after first observation; "
                        f"max allowed is {config.same_day_observation_max_age_minutes}"
                    ),
                )
        if local_now.time() < config.same_day_observation_guard_local_time:
            return True, None, None

        guard_context = _same_day_observation_guard_details(
            local_time=local_now.time(),
            guard_local_time=config.same_day_observation_guard_local_time,
        )
        if official_observation is None or official_observation.status != "success":
            return (
                False,
                "official_observation_unavailable_after_guard",
                f"{guard_context}; official observation is unavailable",
            )
        if point_count < config.same_day_observation_min_points_after_guard:
            return (
                False,
                "official_observation_sparse_after_guard",
                (
                    f"{guard_context}; only {point_count} same-day point(s) available, "
                    f"need at least {config.same_day_observation_min_points_after_guard}"
                ),
            )

        if official_observation.observation_finalized:
            return True, None, None

        return True, None, None

    def _apply_official_observation_trading_guard(
        self,
        *,
        request: ForecastRequest,
        config: TemperatureForecastConfig,
        built_at: datetime,
        official_observation,
        result: EnsembleBuildResult,
        log_official_warnings: bool,
    ) -> EnsembleBuildResult:
        trading_ok, reason, details = self._assess_official_observation_trading_guard(
            request=request,
            config=config,
            built_at=built_at,
            official_observation=official_observation,
        )
        updated_snapshot = result.forecast_snapshot.model_copy(
            update={
                "official_observation_trading_ok": trading_ok,
                "official_observation_trading_reason": reason,
                "official_observation_trading_details": details,
            }
        )
        updated_result = result.model_copy(update={"forecast_snapshot": updated_snapshot})
        if (
            not trading_ok
            and self._logger is not None
            and log_official_warnings
            and self._should_log_official_warning(
                warning_kind="official_observation_guard",
                city_key=request.city_key,
                target_date=request.target_date,
                reason=reason,
                built_at=built_at,
            )
        ):
            self._logger.warning(
                "官方观测交易保护触发，暂停城市：%s %s，原因：%s",
                request.city_key,
                request.target_date.isoformat(),
                details or reason or "unknown",
            )
        return updated_result

    def _should_log_official_warning(
        self,
        *,
        warning_kind: str,
        city_key: str,
        target_date,
        reason: str | None,
        built_at: datetime,
    ) -> bool:
        warning_key = (
            warning_kind,
            city_key,
            target_date.isoformat(),
            reason or "unknown",
        )
        with self._official_warning_lock:
            last_logged_at = self._last_official_warning_at.get(warning_key)
            if last_logged_at is not None:
                elapsed_seconds = (built_at - last_logged_at).total_seconds()
                if elapsed_seconds < _OFFICIAL_WARNING_THROTTLE_SECONDS:
                    return False
            self._last_official_warning_at[warning_key] = built_at
        return True

    def fetch_and_build(
        self,
        *,
        request: ForecastRequest,
        config: TemperatureForecastConfig,
        built_at: datetime | None = None,
        require_primary_ensemble: bool = True,
        official_observation_only: bool = False,
        log_official_warnings: bool = True,
    ) -> EnsembleBuildResult:
        fetched_at = built_at or datetime.now(UTC)
        official_observation = self._observation_service.fetch(
            request=request,
            built_at=fetched_at,
        )
        if (
            official_observation is not None
            and official_observation.status == "failed"
            and self._logger is not None
            and log_official_warnings
            and self._should_log_official_warning(
                warning_kind="official_observation",
                city_key=request.city_key,
                target_date=request.target_date,
                reason=official_observation.metadata.get("reason"),
                built_at=fetched_at,
            )
        ):
            warning_message, warning_extra_args = _official_observation_warning(
                official_observation.metadata.get("reason")
            )
            self._logger.warning(
                warning_message,
                request.city_key,
                request.target_date.isoformat(),
                *warning_extra_args,
            )
        official_forecast = None
        if not official_observation_only:
            official_forecast = self._official_forecast_service.fetch(
                request=request,
                built_at=fetched_at,
                official_observation=official_observation,
            )
        if (
            official_forecast is not None
            and official_forecast.status == "failed"
            and self._logger is not None
            and log_official_warnings
            and self._should_log_official_warning(
                warning_kind="official_forecast",
                city_key=request.city_key,
                target_date=request.target_date,
                reason=official_forecast.metadata.get("reason"),
                built_at=fetched_at,
            )
        ):
            warning_message, warning_extra_args = _official_forecast_warning(
                official_forecast.metadata.get("reason")
            )
            self._logger.warning(
                warning_message,
                request.city_key,
                request.target_date.isoformat(),
                *warning_extra_args,
            )
        if (
            official_forecast is not None
            and official_forecast.status == "success"
            and self._logger is not None
            and log_official_warnings
        ):
            mismatch_reason = official_forecast.metadata.get("daily_hourly_mismatch_reason")
            if mismatch_reason and self._should_log_official_warning(
                warning_kind="official_forecast_mismatch",
                city_key=request.city_key,
                target_date=request.target_date,
                reason=mismatch_reason,
                built_at=fetched_at,
            ):
                warning_message, warning_extra_args = _official_forecast_mismatch_warning(
                    mismatch_reason
                )
                self._logger.warning(
                    warning_message,
                    request.city_key,
                    request.target_date.isoformat(),
                    *warning_extra_args,
                )
        if official_observation_only:
            return self._apply_official_observation_trading_guard(
                request=request,
                config=config,
                built_at=fetched_at,
                official_observation=official_observation,
                result=self._build_official_only_result(
                    request=request,
                    built_at=fetched_at,
                    official_observation=official_observation,
                    official_forecast=None,
                ),
                log_official_warnings=log_official_warnings,
            )
        if not require_primary_ensemble:
            return self._apply_official_observation_trading_guard(
                request=request,
                config=config,
                built_at=fetched_at,
                official_observation=official_observation,
                result=self._build_official_only_result(
                    request=request,
                    built_at=fetched_at,
                    official_observation=official_observation,
                    official_forecast=official_forecast,
                ),
                log_official_warnings=log_official_warnings,
            )
        forecasts: list[ProviderForecast] = []
        for provider in self._registry.require(config.providers):
            try:
                forecasts.append(provider.fetch(request))
            except ExternalApiUnavailableError as exc:
                forecasts.append(
                    ProviderForecast(
                        provider_forecast_id=(
                            f"{provider.provider_id}:{request.city_key}:{request.target_date.isoformat()}:"
                            f"{fetched_at.isoformat()}:failed"
                        ),
                        provider_id=provider.provider_id,
                        provider_kind=provider.provider_kind,
                        provider_name=provider.__class__.__name__,
                        status=ProviderStatus.FAILED,
                        lifecycle_state=ForecastLifecycleState.INVALID,
                        provider_timestamp=None,
                        fetched_at=fetched_at,
                        high_c=None,
                        metadata={
                            "error": str(exc),
                            "resolution_contract_present": request.resolution_source is not None,
                            "resolution_source_name": (
                                None
                                if request.resolution_source is None
                                else request.resolution_source.source_name
                            ),
                            "resolution_source_url": (
                                None if request.resolution_source is None else request.resolution_source.url
                            ),
                            "resolution_station_id": (
                                None
                                if request.resolution_source is None
                                else request.resolution_source.station_id
                            ),
                            "resolution_station_name": (
                                None
                                if request.resolution_source is None
                                else request.resolution_source.station_name
                            ),
                            "contract_alignment_mode": "fetch_failed_before_alignment",
                            "requested_contract_alignment_mode": request.contract_alignment_mode,
                            "alignment_metadata": request.alignment_metadata,
                        },
                    )
                )

        result = self._ensemble_service.build(
            city_key=request.city_key,
            target_date=request.target_date,
            providers=forecasts,
            official_observation=official_observation,
            official_forecast=official_forecast,
            config=config,
            built_at=fetched_at,
        )
        return self._apply_official_observation_trading_guard(
            request=request,
            config=config,
            built_at=fetched_at,
            official_observation=official_observation,
            result=result,
            log_official_warnings=log_official_warnings,
        )

    def _build_official_only_result(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        official_observation,
        official_forecast,
    ) -> EnsembleBuildResult:
        primary_providers = self._registry.primary_providers()
        representative_high_c = self._representative_high_c(
            official_observation=official_observation,
            official_forecast=official_forecast,
        )
        synthetic_provider = ProviderForecast(
            provider_forecast_id=(
                f"official_only:{request.city_key}:{request.target_date.isoformat()}:{built_at.isoformat()}"
            ),
            provider_id="official_only",
            provider_kind=(
                primary_providers[0].provider_kind if primary_providers else ProviderKind.PRIMARY
            ),
            provider_name="OfficialOnlyFallback",
            status=ProviderStatus.SUCCESS,
            lifecycle_state=ForecastLifecycleState.ENSEMBLED,
            provider_timestamp=built_at,
            fetched_at=built_at,
            high_c=representative_high_c,
            metadata={
                "family": "official_only",
                "counts_toward_quorum": False,
                "contract_alignment_mode": request.contract_alignment_mode,
                "alignment_metadata": request.alignment_metadata,
                "resolution_contract_present": request.resolution_source is not None,
                "resolution_source_name": (
                    None
                    if request.resolution_source is None
                    else request.resolution_source.source_name
                ),
                "resolution_source_url": (
                    None if request.resolution_source is None else request.resolution_source.url
                ),
            },
        )
        representative_bucket = round_temperature_bucket_for_unit(
            representative_high_c,
            unit="C",
        )
        distribution = TemperatureDistribution(
            distribution_id=(
                f"official_only:{request.city_key}:{request.target_date.isoformat()}:{built_at.isoformat()}"
            ),
            city_key=request.city_key,
            target_date=request.target_date,
            probabilities_by_temp_c={representative_bucket: Decimal("1")},
            support_min_c=representative_bucket,
            support_max_c=representative_bucket,
            generated_at=built_at,
        )
        forecast_snapshot = ForecastSnapshot(
            forecast_snapshot_id=(
                f"forecast:{request.city_key}:{request.target_date.isoformat()}:{built_at.isoformat()}:official_only"
            ),
            city_key=request.city_key,
            target_date=request.target_date,
            providers=[synthetic_provider],
            official_observation=official_observation,
            official_forecast=official_forecast,
            built_at=built_at,
            freshness_ok=True,
            provider_disagreement_score=Decimal("0"),
            lifecycle_state=ForecastLifecycleState.ENSEMBLED,
        )
        return EnsembleBuildResult(
            forecast_snapshot=forecast_snapshot,
            distribution=distribution,
            included_provider_ids=["official_only"],
            provider_weights={"official_only": Decimal("1")},
            disagreement_score_c=Decimal("0"),
        )

    @staticmethod
    def _representative_high_c(*, official_observation, official_forecast) -> Decimal:
        if (
            official_forecast is not None
            and official_forecast.status == "success"
            and official_forecast.predicted_high_c is not None
        ):
            return official_forecast.predicted_high_c
        if (
            official_observation is not None
            and official_observation.status == "success"
            and official_observation.observed_high_c is not None
        ):
            return official_observation.observed_high_c
        if (
            official_observation is not None
            and official_observation.status == "success"
            and official_observation.latest_observed_temp_c is not None
        ):
            return official_observation.latest_observed_temp_c
        return Decimal("0")
