from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import logging
import threading
import time
from zoneinfo import ZoneInfo

import httpx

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
_OFFICIAL_TELEMETRY_SLOW_FETCH_MS = 1000.0
_OFFICIAL_OBSERVATION_TELEMETRY_STALE_DATA_AGE_SECONDS = 1800.0
_OPEN_METEO_PROVIDER_IDS = frozenset({"open_meteo", "noaa_gfs", "ecmwf", "icon"})
_OPEN_METEO_RATE_LIMIT_KEY = "api.open-meteo.com"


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


def _same_day_observation_guard_has_started(
    *,
    request: ForecastRequest,
    config: TemperatureForecastConfig,
    built_at: datetime,
) -> bool:
    local_now = built_at.astimezone(ZoneInfo(request.timezone))
    guard_local_time = config.same_day_observation_guard_local_time
    return (local_now.hour, local_now.minute) >= (
        guard_local_time.hour,
        guard_local_time.minute,
    )


def _latest_same_day_observed_at(official_observation) -> datetime | None:
    if official_observation is None or official_observation.status != "success":
        return None
    if official_observation.latest_observed_at is not None:
        return official_observation.latest_observed_at
    if official_observation.hourly_points:
        return official_observation.hourly_points[-1].ts_utc
    return None


def _observation_data_age_seconds(*, built_at: datetime, official_observation) -> float | None:
    latest_observed_at = _latest_same_day_observed_at(official_observation)
    if latest_observed_at is None:
        return None
    return max(0.0, (built_at - latest_observed_at).total_seconds())


def _same_day_observation_point_count(official_observation) -> int:
    if official_observation is None or official_observation.status != "success":
        return 0
    if official_observation.hourly_points:
        return len(official_observation.hourly_points)
    if official_observation.latest_observed_at is not None:
        return 1
    return 0


def _should_log_official_observation_telemetry(
    *,
    status: str | None,
    fetch_elapsed_ms: float,
    data_age_seconds: float | None,
) -> bool:
    return (
        status == "failed"
        or fetch_elapsed_ms >= _OFFICIAL_TELEMETRY_SLOW_FETCH_MS
        or (
            data_age_seconds is not None
            and data_age_seconds >= _OFFICIAL_OBSERVATION_TELEMETRY_STALE_DATA_AGE_SECONDS
        )
    )


def _should_log_official_forecast_telemetry(*, status: str | None, fetch_elapsed_ms: float) -> bool:
    return status == "failed" or fetch_elapsed_ms >= _OFFICIAL_TELEMETRY_SLOW_FETCH_MS


def _official_forecast_timeout(official_forecast) -> bool:
    if official_forecast is None or official_forecast.status != "failed":
        return False
    reason = str(official_forecast.metadata.get("reason") or "").casefold()
    return "timed out" in reason or "timeout" in reason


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
        self._observation_guard_state_lock = threading.Lock()
        self._last_seen_same_day_observed_at: dict[tuple[str, str, str, str], datetime] = {}
        self._last_seen_same_day_observation_point_count: dict[
            tuple[str, str, str, str], int
        ] = {}
        self._provider_cache_lock = threading.Lock()
        self._provider_forecast_cache: dict[
            tuple[str, ...], tuple[ProviderForecast, datetime]
        ] = {}
        self._provider_rate_limit_until: dict[str, datetime] = {}

    @staticmethod
    def _same_day_observation_state_key(
        *,
        request: ForecastRequest,
        official_observation,
    ) -> tuple[str, str, str, str]:
        resolution_source = request.resolution_source
        source_name = str(
            (
                None if official_observation is None else official_observation.source_name
            )
            or (None if resolution_source is None else resolution_source.source_name)
            or ""
        ).casefold()
        source_url = str(
            (
                None if official_observation is None else official_observation.source_url
            )
            or (None if resolution_source is None else resolution_source.url)
            or ""
        )
        return (
            request.city_key.casefold(),
            request.timezone,
            request.target_date.isoformat(),
            f"{source_name}|{source_url}",
        )

    def _remember_same_day_observed_at(
        self,
        *,
        request: ForecastRequest,
        official_observation,
    ) -> datetime | None:
        state_key = self._same_day_observation_state_key(
            request=request,
            official_observation=official_observation,
        )
        current_latest = _latest_same_day_observed_at(official_observation)
        with self._observation_guard_state_lock:
            remembered_latest = self._last_seen_same_day_observed_at.get(state_key)
            if current_latest is None:
                return remembered_latest
            if remembered_latest is None or current_latest > remembered_latest:
                self._last_seen_same_day_observed_at[state_key] = current_latest
                return current_latest
            return remembered_latest

    def _remember_same_day_observation_point_count(
        self,
        *,
        request: ForecastRequest,
        official_observation,
    ) -> int:
        state_key = self._same_day_observation_state_key(
            request=request,
            official_observation=official_observation,
        )
        current_count = _same_day_observation_point_count(official_observation)
        with self._observation_guard_state_lock:
            remembered_count = self._last_seen_same_day_observation_point_count.get(
                state_key,
                0,
            )
            if current_count > remembered_count:
                self._last_seen_same_day_observation_point_count[state_key] = current_count
                return current_count
            return remembered_count

    def _assess_official_observation_trading_guard(
        self,
        *,
        request: ForecastRequest,
        config: TemperatureForecastConfig,
        built_at: datetime,
        official_observation,
    ) -> tuple[bool, str | None, str | None]:
        if _observation_guard_not_required(request=request, built_at=built_at):
            return True, None, None

        guard_started = _same_day_observation_guard_has_started(
            request=request,
            config=config,
            built_at=built_at,
        )
        latest_observed_at = self._remember_same_day_observed_at(
            request=request,
            official_observation=official_observation,
        )
        remembered_point_count = self._remember_same_day_observation_point_count(
            request=request,
            official_observation=official_observation,
        )
        if latest_observed_at is None:
            if not guard_started:
                return True, None, None
            guard_local_time = config.same_day_observation_guard_local_time
            return (
                False,
                "official_observation_unavailable_after_guard",
                (
                    "official observation feed unavailable after local guard time "
                    f"{guard_local_time.strftime('%H:%M')}"
                ),
            )

        current_latest = _latest_same_day_observed_at(official_observation)
        if (
            official_observation is not None
            and official_observation.status == "success"
            and current_latest == latest_observed_at
            and official_observation.minutes_since_latest is not None
        ):
            age_minutes = official_observation.minutes_since_latest
        else:
            age_minutes = max(0, int((built_at - latest_observed_at).total_seconds() // 60))
        if age_minutes >= config.same_day_observation_max_age_minutes:
            return (
                False,
                "official_observation_stale_after_first_point",
                (
                    f"latest same-day point at {latest_observed_at.isoformat()} "
                    f"is {age_minutes} minute(s) old after first observation; "
                    f"max allowed is {config.same_day_observation_max_age_minutes}"
                ),
            )

        if guard_started and remembered_point_count < config.same_day_observation_min_points_after_guard:
            guard_local_time = config.same_day_observation_guard_local_time
            return (
                False,
                "official_observation_too_sparse_after_guard",
                (
                    f"only {remembered_point_count} same-day point(s) available after local "
                    f"guard time {guard_local_time.strftime('%H:%M')}; minimum required is "
                    f"{config.same_day_observation_min_points_after_guard}"
                ),
            )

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

    @staticmethod
    def _provider_cache_key(*, provider, request: ForecastRequest) -> tuple[str, ...]:
        resolution_source = request.resolution_source
        return (
            provider.provider_id,
            request.city_key.casefold(),
            request.timezone,
            request.target_date.isoformat(),
            "" if request.latitude is None else str(request.latitude),
            "" if request.longitude is None else str(request.longitude),
            request.contract_alignment_mode,
            "" if resolution_source is None else resolution_source.source_name.casefold(),
            "" if resolution_source is None else str(resolution_source.station_id or ""),
            "" if resolution_source is None else str(resolution_source.url or ""),
        )

    def _cached_provider_forecast(
        self,
        *,
        provider,
        request: ForecastRequest,
        config: TemperatureForecastConfig,
        fetched_at: datetime,
    ) -> ProviderForecast | None:
        if config.provider_cache_ttl_minutes <= 0:
            return None
        cache_key = self._provider_cache_key(provider=provider, request=request)
        ttl = timedelta(minutes=config.provider_cache_ttl_minutes)
        with self._provider_cache_lock:
            cached_record = self._provider_forecast_cache.get(cache_key)
            if cached_record is None:
                return None
            cached, cached_at = cached_record
            age = fetched_at - cached_at
            if age < timedelta(0) or age > ttl:
                self._provider_forecast_cache.pop(cache_key, None)
                return None
        age_seconds = max(0, int(age.total_seconds()))
        return cached.model_copy(
            update={
                "metadata": {
                    **cached.metadata,
                    "cache_status": "hit",
                    "cache_age_seconds": age_seconds,
                    "cache_stored_at": cached_at.isoformat(),
                    "cache_original_fetched_at": cached.fetched_at.isoformat(),
                }
            }
        )

    def _remember_provider_forecast(
        self,
        *,
        provider,
        request: ForecastRequest,
        config: TemperatureForecastConfig,
        forecast: ProviderForecast,
        fetched_at: datetime,
    ) -> None:
        if config.provider_cache_ttl_minutes <= 0:
            return
        if forecast.status is not ProviderStatus.SUCCESS or forecast.high_c is None:
            return
        cache_key = self._provider_cache_key(provider=provider, request=request)
        with self._provider_cache_lock:
            self._provider_forecast_cache[cache_key] = (forecast, fetched_at)

    @staticmethod
    def _rate_limit_key_for_provider(provider_id: str) -> str | None:
        if provider_id in _OPEN_METEO_PROVIDER_IDS:
            return _OPEN_METEO_RATE_LIMIT_KEY
        return None

    def _active_rate_limit_cooldown(
        self,
        *,
        provider_id: str,
        config: TemperatureForecastConfig,
        fetched_at: datetime,
    ) -> tuple[str, datetime] | None:
        if config.open_meteo_429_cooldown_minutes <= 0:
            return None
        rate_limit_key = self._rate_limit_key_for_provider(provider_id)
        if rate_limit_key is None:
            return None
        with self._provider_cache_lock:
            cooldown_until = self._provider_rate_limit_until.get(rate_limit_key)
            if cooldown_until is None:
                return None
            if fetched_at >= cooldown_until:
                self._provider_rate_limit_until.pop(rate_limit_key, None)
                return None
        return rate_limit_key, cooldown_until

    def _remember_rate_limit(
        self,
        *,
        provider_id: str,
        config: TemperatureForecastConfig,
        fetched_at: datetime,
    ) -> None:
        if config.open_meteo_429_cooldown_minutes <= 0:
            return
        rate_limit_key = self._rate_limit_key_for_provider(provider_id)
        if rate_limit_key is None:
            return
        cooldown_until = fetched_at + timedelta(minutes=config.open_meteo_429_cooldown_minutes)
        with self._provider_cache_lock:
            current = self._provider_rate_limit_until.get(rate_limit_key)
            if current is None or cooldown_until > current:
                self._provider_rate_limit_until[rate_limit_key] = cooldown_until

    @staticmethod
    def _is_rate_limit_error(*, provider_id: str, exc: Exception) -> bool:
        if provider_id not in _OPEN_METEO_PROVIDER_IDS:
            return False
        current: BaseException | None = exc
        while current is not None:
            if (
                isinstance(current, httpx.HTTPStatusError)
                and current.response.status_code == 429
            ):
                return True
            current = current.__cause__ or current.__context__
        return "429 Too Many Requests" in str(exc)

    def _rate_limited_provider_forecast(
        self,
        *,
        provider,
        request: ForecastRequest,
        fetched_at: datetime,
        cooldown_key: str,
        cooldown_until: datetime,
        audit_only: bool,
    ) -> ProviderForecast:
        failed = self._failed_provider_forecast(
            provider=provider,
            request=request,
            fetched_at=fetched_at,
            exc=ExternalApiUnavailableError(
                f"{provider.provider_id} forecast request skipped for {request.city_key}: "
                f"{cooldown_key} rate limit cooldown active until {cooldown_until.isoformat()}"
            ),
            audit_only=audit_only,
        )
        return failed.model_copy(
            update={
                "metadata": {
                    **failed.metadata,
                    "rate_limit_cooldown_active": True,
                    "rate_limit_provider_group": cooldown_key,
                    "rate_limit_cooldown_until": cooldown_until.isoformat(),
                }
            }
        )

    def fetch_and_build(
        self,
        *,
        request: ForecastRequest,
        config: TemperatureForecastConfig,
        built_at: datetime | None = None,
        require_primary_ensemble: bool = True,
        include_primary_provider_audit: bool = False,
        official_observation_only: bool = False,
        log_official_warnings: bool = True,
    ) -> EnsembleBuildResult:
        fetched_at = built_at or datetime.now(UTC)
        observation_fetch_started = time.perf_counter()
        official_observation = self._observation_service.fetch(
            request=request,
            built_at=fetched_at,
        )
        observation_fetch_elapsed_ms = (time.perf_counter() - observation_fetch_started) * 1000.0
        observation_status = None if official_observation is None else official_observation.status
        observation_age_seconds = _observation_data_age_seconds(
            built_at=fetched_at,
            official_observation=official_observation,
        )
        breakout_mode = str(request.metadata.get("breakout_observation_mode") or "").strip()
        if (
            self._logger is not None
            and (official_observation_only or breakout_mode)
            and _should_log_official_observation_telemetry(
                status=observation_status,
                fetch_elapsed_ms=observation_fetch_elapsed_ms,
                data_age_seconds=observation_age_seconds,
            )
        ):
            self._logger.info(
                "forecast 埋点：official city=%s date=%s mode=%s status=%s fetch_ms=%.1f "
                "data_age_s=%s source=%s reason=%s",
                request.city_key,
                request.target_date.isoformat(),
                "official_only" if official_observation_only else breakout_mode,
                observation_status or "none",
                observation_fetch_elapsed_ms,
                (
                    "none"
                    if observation_age_seconds is None
                    else f"{observation_age_seconds:.1f}"
                ),
                None if official_observation is None else official_observation.source_name,
                (
                    None
                    if official_observation is None
                    else official_observation.metadata.get("reason")
                ),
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
            official_forecast_fetch_started = time.perf_counter()
            official_forecast = self._official_forecast_service.fetch(
                request=request,
                built_at=fetched_at,
                official_observation=official_observation,
            )
            official_forecast_fetch_elapsed_ms = (
                time.perf_counter() - official_forecast_fetch_started
            ) * 1000.0
            if (
                self._logger is not None
                and breakout_mode
                and _should_log_official_forecast_telemetry(
                    status=None if official_forecast is None else official_forecast.status,
                    fetch_elapsed_ms=official_forecast_fetch_elapsed_ms,
                )
            ):
                self._logger.info(
                    "forecast 埋点：official_forecast city=%s date=%s mode=%s status=%s fetch_ms=%.1f",
                    request.city_key,
                    request.target_date.isoformat(),
                    breakout_mode,
                    None if official_forecast is None else official_forecast.status,
                    official_forecast_fetch_elapsed_ms,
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
        if _official_forecast_timeout(official_forecast):
            return self._build_official_forecast_timeout_result(
                request=request,
                built_at=fetched_at,
                official_observation=official_observation,
                official_forecast=official_forecast,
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
            result = self._build_official_only_result(
                request=request,
                built_at=fetched_at,
                official_observation=official_observation,
                official_forecast=official_forecast,
            )
            if include_primary_provider_audit:
                audit_forecasts = self._fetch_provider_forecasts(
                    request=request,
                    config=config,
                    fetched_at=fetched_at,
                    fail_open=True,
                )
                result = result.model_copy(
                    update={
                        "forecast_snapshot": result.forecast_snapshot.model_copy(
                            update={
                                "providers": [
                                    *audit_forecasts,
                                    *result.forecast_snapshot.providers,
                                ],
                            }
                        )
                    }
                )
            return self._apply_official_observation_trading_guard(
                request=request,
                config=config,
                built_at=fetched_at,
                official_observation=official_observation,
                result=result,
                log_official_warnings=log_official_warnings,
            )
        forecasts = self._fetch_provider_forecasts(
            request=request,
            config=config,
            fetched_at=fetched_at,
            fail_open=False,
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

    def _fetch_provider_forecasts(
        self,
        *,
        request: ForecastRequest,
        config: TemperatureForecastConfig,
        fetched_at: datetime,
        fail_open: bool,
    ) -> list[ProviderForecast]:
        forecasts: list[ProviderForecast] = []
        for provider in self._registry.require(config.providers):
            cached_forecast = self._cached_provider_forecast(
                provider=provider,
                request=request,
                config=config,
                fetched_at=fetched_at,
            )
            if cached_forecast is not None:
                forecasts.append(cached_forecast)
                continue
            active_cooldown = self._active_rate_limit_cooldown(
                provider_id=provider.provider_id,
                config=config,
                fetched_at=fetched_at,
            )
            if active_cooldown is not None:
                cooldown_key, cooldown_until = active_cooldown
                forecasts.append(
                    self._rate_limited_provider_forecast(
                        provider=provider,
                        request=request,
                        fetched_at=fetched_at,
                        cooldown_key=cooldown_key,
                        cooldown_until=cooldown_until,
                        audit_only=fail_open,
                    )
                )
                continue
            try:
                forecast = provider.fetch(request)
                forecasts.append(forecast)
                self._remember_provider_forecast(
                    provider=provider,
                    request=request,
                    config=config,
                    forecast=forecast,
                    fetched_at=fetched_at,
                )
            except ExternalApiUnavailableError as exc:
                if self._is_rate_limit_error(provider_id=provider.provider_id, exc=exc):
                    self._remember_rate_limit(
                        provider_id=provider.provider_id,
                        config=config,
                        fetched_at=fetched_at,
                    )
                forecasts.append(
                    self._failed_provider_forecast(
                        provider=provider,
                        request=request,
                        fetched_at=fetched_at,
                        exc=exc,
                        audit_only=fail_open,
                    )
                )
            except Exception as exc:
                if self._is_rate_limit_error(provider_id=provider.provider_id, exc=exc):
                    self._remember_rate_limit(
                        provider_id=provider.provider_id,
                        config=config,
                        fetched_at=fetched_at,
                    )
                if not fail_open:
                    raise
                forecasts.append(
                    self._failed_provider_forecast(
                        provider=provider,
                        request=request,
                        fetched_at=fetched_at,
                        exc=exc,
                        audit_only=True,
                    )
                )
        return forecasts

    @staticmethod
    def _failed_provider_forecast(
        *,
        provider,
        request: ForecastRequest,
        fetched_at: datetime,
        exc: Exception,
        audit_only: bool,
    ) -> ProviderForecast:
        return ProviderForecast(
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
                "audit_only": audit_only,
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

    def _build_official_forecast_timeout_result(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        official_observation,
        official_forecast,
    ) -> EnsembleBuildResult:
        primary_providers = self._registry.primary_providers()
        reason = (
            None
            if official_forecast is None
            else official_forecast.metadata.get("reason")
        )
        blocked_provider = ProviderForecast(
            provider_forecast_id=(
                f"official_blocked:{request.city_key}:{request.target_date.isoformat()}:"
                f"{built_at.isoformat()}"
            ),
            provider_id="official_only",
            provider_kind=(
                primary_providers[0].provider_kind if primary_providers else ProviderKind.PRIMARY
            ),
            provider_name="OfficialOnlyBlocked",
            status=ProviderStatus.FAILED,
            lifecycle_state=ForecastLifecycleState.INVALID,
            provider_timestamp=None,
            fetched_at=built_at,
            high_c=None,
            metadata={
                "family": "official_only",
                "counts_toward_quorum": False,
                "blocked_by_official_forecast_failure": True,
                "official_forecast_status": (
                    None if official_forecast is None else official_forecast.status
                ),
                "official_forecast_reason": reason,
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
        distribution = TemperatureDistribution(
            distribution_id=(
                f"official_blocked:{request.city_key}:{request.target_date.isoformat()}:"
                f"{built_at.isoformat()}"
            ),
            city_key=request.city_key,
            target_date=request.target_date,
            probabilities_by_temp_c={0: Decimal("1")},
            support_min_c=0,
            support_max_c=0,
            generated_at=built_at,
        )
        forecast_snapshot = ForecastSnapshot(
            forecast_snapshot_id=(
                f"forecast:{request.city_key}:{request.target_date.isoformat()}:"
                f"{built_at.isoformat()}:official_blocked"
            ),
            city_key=request.city_key,
            target_date=request.target_date,
            providers=[blocked_provider],
            official_observation=official_observation,
            official_forecast=official_forecast,
            built_at=built_at,
            freshness_ok=False,
            official_observation_trading_ok=False,
            official_observation_trading_reason="official_forecast_unavailable",
            official_observation_trading_details=(
                "official forecast failed"
                if reason in {None, ""}
                else f"official forecast failed: {reason}"
            ),
            provider_disagreement_score=Decimal("0"),
            lifecycle_state=ForecastLifecycleState.INVALID,
        )
        return EnsembleBuildResult(
            forecast_snapshot=forecast_snapshot,
            distribution=distribution,
            excluded_provider_ids=["official_only"],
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
