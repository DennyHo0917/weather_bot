from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from pm_path_arb.common.errors import ConfigurationError, ExternalApiUnavailableError
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderKind, ProviderStatus


def require_coordinates(*, request: ForecastRequest, provider_id: str) -> tuple[float, float]:
    if request.latitude is None or request.longitude is None:
        raise ConfigurationError(f"{provider_id} forecast requests require latitude and longitude")
    return request.latitude, request.longitude


def build_hourly_points(
    *,
    raw_points: Iterable[tuple[Any, Any]],
    timezone_name: str,
    target_date: date,
) -> list[HourlyTemperaturePoint]:
    timezone = ZoneInfo(timezone_name)
    points: list[HourlyTemperaturePoint] = []
    for raw_time, raw_temp in raw_points:
        if raw_temp is None:
            continue
        local_dt = parse_local_datetime(raw_time, timezone)
        if local_dt.date() != target_date:
            continue
        points.append(
            HourlyTemperaturePoint(
                ts_utc=local_dt.astimezone(UTC),
                temp_c=Decimal(str(raw_temp)),
            )
        )
    return points


def parse_local_datetime(value: Any, timezone: ZoneInfo) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ExternalApiUnavailableError("hourly forecast timestamp is missing")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone)
    return parsed.replace(tzinfo=timezone)


def build_provider_forecast(
    *,
    provider_id: str,
    provider_kind: ProviderKind,
    provider_name: str,
    request: ForecastRequest,
    fetched_at: datetime,
    high_c: Decimal | None,
    hourly_points: list[HourlyTemperaturePoint],
    metadata: dict[str, Any] | None = None,
    lifecycle_state: ForecastLifecycleState = ForecastLifecycleState.NORMALIZED,
    status: ProviderStatus = ProviderStatus.SUCCESS,
    provider_timestamp: datetime | None = None,
) -> ProviderForecast:
    return ProviderForecast(
        provider_forecast_id=(
            f"{provider_id}:{request.city_key}:{request.target_date.isoformat()}:{fetched_at.isoformat()}"
        ),
        provider_id=provider_id,
        provider_kind=provider_kind,
        provider_name=provider_name,
        status=status,
        lifecycle_state=lifecycle_state,
        provider_timestamp=provider_timestamp or fetched_at,
        fetched_at=fetched_at,
        high_c=high_c,
        hourly_points=hourly_points,
        metadata=metadata or {},
    )


def build_disabled_provider_forecast(
    *,
    provider_id: str,
    provider_kind: ProviderKind,
    provider_name: str,
    request: ForecastRequest,
    reason: str,
    metadata: dict[str, Any] | None = None,
    fetched_at: datetime | None = None,
) -> ProviderForecast:
    effective_fetched_at = fetched_at or datetime.now(UTC)
    payload = {"reason": reason, **(metadata or {})}
    return ProviderForecast(
        provider_forecast_id=(
            f"{provider_id}:{request.city_key}:{request.target_date.isoformat()}:{effective_fetched_at.isoformat()}:disabled"
        ),
        provider_id=provider_id,
        provider_kind=provider_kind,
        provider_name=provider_name,
        status=ProviderStatus.DISABLED,
        lifecycle_state=ForecastLifecycleState.MISSING,
        provider_timestamp=None,
        fetched_at=effective_fetched_at,
        high_c=None,
        metadata=payload,
    )
