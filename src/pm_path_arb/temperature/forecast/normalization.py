from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from pm_path_arb.common.errors import ConfigurationError, ExternalApiUnavailableError
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint, ResolutionSource
from pm_path_arb.temperature.models.forecasts import ProviderForecast
from pm_path_arb.temperature.types import ForecastLifecycleState, ProviderKind, ProviderStatus


def require_coordinates(*, request: ForecastRequest, provider_id: str) -> tuple[float, float]:
    if request.latitude is None or request.longitude is None:
        raise ConfigurationError(f"{provider_id} forecast requests require latitude and longitude")
    return request.latitude, request.longitude


def request_contract_alignment_mode(
    *,
    request: ForecastRequest,
) -> str:
    return str(request.contract_alignment_mode or "city_coordinates_fallback")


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
                temp_ref=Decimal(str(raw_temp)),
                reference_unit="C",
            )
        )
    return points


def aggregate_hourly_weather_metadata(
    *,
    raw_rows: Iterable[tuple[Any, dict[str, Any]]],
    timezone_name: str,
    target_date: date,
) -> dict[str, str]:
    timezone = ZoneInfo(timezone_name)
    rows: list[dict[str, Any]] = []
    for raw_time, raw_values in raw_rows:
        if not isinstance(raw_values, dict):
            continue
        local_dt = parse_local_datetime(raw_time, timezone)
        if local_dt.date() != target_date:
            continue
        rows.append(
            {
                "local_dt": local_dt,
                "wind_speed": _to_decimal(raw_values.get("wind_speed")),
                "wind_gust": _to_decimal(raw_values.get("wind_gust")),
                "humidity": _to_decimal(raw_values.get("humidity")),
                "dew_point_c": _to_decimal(raw_values.get("dew_point_c")),
                "cloud_cover": _to_decimal(raw_values.get("cloud_cover")),
                "precip_probability": _to_decimal(raw_values.get("precip_probability")),
                "precip_amount": _to_decimal(raw_values.get("precip_amount")),
                "pressure": _to_decimal(raw_values.get("pressure")),
            }
        )

    if not rows:
        return {}
    rows.sort(key=lambda item: item["local_dt"])

    metadata: dict[str, str] = {}
    _set_decimal(metadata, "wind_speed_avg", _mean(_values(rows, "wind_speed")))
    _set_decimal(metadata, "wind_speed_max", _max(_values(rows, "wind_speed")))
    _set_decimal(metadata, "wind_gust_max", _max(_values(rows, "wind_gust")))
    _set_decimal(
        metadata,
        "wind_speed_morning_avg",
        _mean(_values(rows, "wind_speed", hour_start=6, hour_end=11)),
    )
    _set_decimal(
        metadata,
        "wind_speed_afternoon_avg",
        _mean(_values(rows, "wind_speed", hour_start=12, hour_end=17)),
    )

    _set_decimal(metadata, "humidity_avg", _mean(_values(rows, "humidity")))
    _set_decimal(metadata, "humidity_max", _max(_values(rows, "humidity")))
    _set_decimal(
        metadata,
        "humidity_morning_avg",
        _mean(_values(rows, "humidity", hour_start=6, hour_end=11)),
    )
    _set_decimal(
        metadata,
        "humidity_afternoon_avg",
        _mean(_values(rows, "humidity", hour_start=12, hour_end=17)),
    )

    _set_decimal(metadata, "dew_point_avg_c", _mean(_values(rows, "dew_point_c")))
    _set_decimal(metadata, "dew_point_max_c", _max(_values(rows, "dew_point_c")))

    _set_decimal(metadata, "cloud_cover_avg", _mean(_values(rows, "cloud_cover")))
    _set_decimal(metadata, "cloud_cover_max", _max(_values(rows, "cloud_cover")))
    _set_decimal(
        metadata,
        "cloud_cover_afternoon_avg",
        _mean(_values(rows, "cloud_cover", hour_start=12, hour_end=17)),
    )

    _set_decimal(metadata, "precip_probability_max", _max(_values(rows, "precip_probability")))
    _set_decimal(
        metadata,
        "precip_probability_afternoon_max",
        _max(_values(rows, "precip_probability", hour_start=12, hour_end=17)),
    )
    _set_decimal(metadata, "precip_amount_sum", _sum(_values(rows, "precip_amount")))
    _set_decimal(metadata, "pressure_avg", _mean(_values(rows, "pressure")))
    _set_decimal(metadata, "pressure_trend_3h", _pressure_trend_3h(rows))
    return metadata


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
    contract_alignment_mode: str | None = None,
    lifecycle_state: ForecastLifecycleState = ForecastLifecycleState.NORMALIZED,
    status: ProviderStatus = ProviderStatus.SUCCESS,
    provider_timestamp: datetime | None = None,
) -> ProviderForecast:
    payload = {
        **_resolution_contract_metadata(
            resolution_source=request.resolution_source,
            alignment_mode=(
                contract_alignment_mode
                if contract_alignment_mode is not None
                else request_contract_alignment_mode(request=request)
            ),
            alignment_metadata=request.alignment_metadata,
        ),
        **(metadata or {}),
    }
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
        metadata=payload,
    )


def build_disabled_provider_forecast(
    *,
    provider_id: str,
    provider_kind: ProviderKind,
    provider_name: str,
    request: ForecastRequest,
    reason: str,
    metadata: dict[str, Any] | None = None,
    contract_alignment_mode: str | None = None,
    fetched_at: datetime | None = None,
) -> ProviderForecast:
    effective_fetched_at = fetched_at or datetime.now(UTC)
    payload = {
        "reason": reason,
        **_resolution_contract_metadata(
            resolution_source=request.resolution_source,
            alignment_mode=(
                contract_alignment_mode
                if contract_alignment_mode is not None
                else request_contract_alignment_mode(request=request)
            ),
            alignment_metadata=request.alignment_metadata,
        ),
        **(metadata or {}),
    }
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


def _resolution_contract_metadata(
    *,
    resolution_source: ResolutionSource | None,
    alignment_mode: str,
    alignment_metadata: dict[str, object],
) -> dict[str, Any]:
    if resolution_source is None:
        return {
            "resolution_contract_present": False,
            "contract_alignment_mode": "missing_contract",
            "alignment_metadata": alignment_metadata,
        }
    return {
        "resolution_contract_present": True,
        "contract_alignment_mode": alignment_mode,
        "resolution_source_name": resolution_source.source_name,
        "resolution_source_url": resolution_source.url,
        "resolution_station_id": resolution_source.station_id,
        "resolution_station_name": resolution_source.station_name,
        "resolution_station_latitude": resolution_source.latitude,
        "resolution_station_longitude": resolution_source.longitude,
        "resolution_metric": resolution_source.metric.value,
        "resolution_timezone": resolution_source.timezone,
        "alignment_metadata": alignment_metadata,
    }


def _to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _values(
    rows: list[dict[str, Any]],
    key: str,
    *,
    hour_start: int | None = None,
    hour_end: int | None = None,
) -> list[Decimal]:
    values: list[Decimal] = []
    for row in rows:
        hour = row["local_dt"].hour
        if hour_start is not None and hour < hour_start:
            continue
        if hour_end is not None and hour > hour_end:
            continue
        value = row.get(key)
        if value is not None:
            values.append(value)
    return values


def _mean(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum(values, start=Decimal("0")) / Decimal(len(values))


def _max(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    return max(values)


def _sum(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum(values, start=Decimal("0"))


def _set_decimal(target: dict[str, str], key: str, value: Decimal | None) -> None:
    if value is None:
        return
    target[key] = str(value)


def _pressure_trend_3h(rows: list[dict[str, Any]]) -> Decimal | None:
    pressure_rows = [row for row in rows if row.get("pressure") is not None]
    if len(pressure_rows) < 2:
        return None
    latest = pressure_rows[-1]
    cutoff = latest["local_dt"] - timedelta(hours=3)
    earlier = None
    for row in reversed(pressure_rows[:-1]):
        if row["local_dt"] <= cutoff:
            earlier = row
            break
    if earlier is None:
        return None
    return latest["pressure"] - earlier["pressure"]
