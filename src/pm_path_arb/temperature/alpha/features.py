from __future__ import annotations

import math
from datetime import UTC, datetime, time
from decimal import Decimal
from statistics import mean
from zoneinfo import ZoneInfo

from pm_path_arb.temperature.alpha.models import TemperatureFeatureVector
from pm_path_arb.temperature.models import ForecastSnapshot, TemperatureCityProfile, TemperatureDistribution
from pm_path_arb.temperature.models.markets import TemperatureMarketEvent
from pm_path_arb.temperature.types import ProviderKind, ProviderStatus

_REQUIRED_FEATURE_FIELDS: tuple[str, ...] = (
    "mu_base_c",
    "sigma_base_c",
    "provider_disagreement_c",
    "provider_count",
    "time_to_resolution_minutes",
    "hourly_implied_high_c",
    "wind_speed_max",
    "humidity_avg",
    "dew_point_avg_c",
    "cloud_cover_avg",
    "precip_probability_max",
    "sunset_local_hour",
    "daylight_minutes",
)


class TemperatureAlphaFeatureExtractor:
    def build(
        self,
        *,
        event: TemperatureMarketEvent,
        forecast_snapshot: ForecastSnapshot,
        baseline_distribution: TemperatureDistribution,
        city_profile: TemperatureCityProfile | None = None,
        generated_at: datetime | None = None,
    ) -> TemperatureFeatureVector:
        effective_generated_at = generated_at or datetime.now(UTC)
        primary_providers = [
            provider
            for provider in forecast_snapshot.providers
            if provider.provider_kind is ProviderKind.PRIMARY
            and provider.status in {ProviderStatus.SUCCESS, ProviderStatus.STALE}
            and provider.high_c is not None
        ]
        family_names = {
            str(provider.metadata.get("family") or provider.provider_id) for provider in primary_providers
        }
        mu_base_c, sigma_base_c = _distribution_moments(baseline_distribution)
        hourly_implied_high_c = _hourly_implied_high(primary_providers)
        solar_window = _approximate_solar_window(city_profile=city_profile, target_date=event.target_date)
        hour_of_peak_temp = _hour_of_peak_temp(primary_providers, timezone_name=event.timezone)
        feature_payload: dict[str, object] = {
            "feature_vector_id": (
                f"fv:{event.market_event_id}:{forecast_snapshot.forecast_snapshot_id}:"
                f"{effective_generated_at.isoformat()}"
            ),
            "city_key": event.city_key,
            "target_date": event.target_date,
            "market_event_id": event.market_event_id,
            "metric": event.metric,
            "timezone": event.timezone,
            "generated_at": effective_generated_at,
            "source_distribution_id": baseline_distribution.distribution_id,
            "source_forecast_snapshot_id": forecast_snapshot.forecast_snapshot_id,
            "mu_base_c": mu_base_c,
            "sigma_base_c": sigma_base_c,
            "support_min_c": baseline_distribution.support_min_c,
            "support_max_c": baseline_distribution.support_max_c,
            "provider_disagreement_c": forecast_snapshot.provider_disagreement_score,
            "provider_count": len(primary_providers),
            "provider_family_count": max(1, len(family_names)),
            "freshness_ok": forecast_snapshot.freshness_ok,
            "degraded_freshness": any(
                provider.status is ProviderStatus.STALE for provider in primary_providers
            ),
            "forecast_age_minutes": _forecast_age_minutes(
                forecast_snapshot=forecast_snapshot,
                generated_at=effective_generated_at,
            ),
            "time_to_resolution_minutes": _time_to_resolution_minutes(
                event=event,
                generated_at=effective_generated_at,
            ),
            "refresh_count_6h": _refresh_count_6h(
                forecast_snapshot=forecast_snapshot,
                generated_at=effective_generated_at,
            ),
            "forecast_drift_1h_c": None,
            "forecast_drift_3h_c": None,
            "forecast_drift_abs_3h_c": None,
            "hourly_implied_high_c": hourly_implied_high_c,
            "daily_hourly_gap_c": (
                None if hourly_implied_high_c is None else mu_base_c - hourly_implied_high_c
            ),
            "wind_speed_avg": _metadata_mean(primary_providers, "wind_speed_avg"),
            "wind_speed_max": _metadata_mean(primary_providers, "wind_speed_max"),
            "wind_gust_max": _metadata_mean(primary_providers, "wind_gust_max"),
            "wind_speed_morning_avg": _metadata_mean(primary_providers, "wind_speed_morning_avg"),
            "wind_speed_afternoon_avg": _metadata_mean(primary_providers, "wind_speed_afternoon_avg"),
            "humidity_avg": _metadata_mean(primary_providers, "humidity_avg"),
            "humidity_max": _metadata_mean(primary_providers, "humidity_max"),
            "humidity_morning_avg": _metadata_mean(primary_providers, "humidity_morning_avg"),
            "humidity_afternoon_avg": _metadata_mean(primary_providers, "humidity_afternoon_avg"),
            "dew_point_avg_c": _metadata_mean(primary_providers, "dew_point_avg_c"),
            "dew_point_max_c": _metadata_mean(primary_providers, "dew_point_max_c"),
            "cloud_cover_avg": _metadata_mean(primary_providers, "cloud_cover_avg"),
            "cloud_cover_max": _metadata_mean(primary_providers, "cloud_cover_max"),
            "cloud_cover_afternoon_avg": _metadata_mean(primary_providers, "cloud_cover_afternoon_avg"),
            "precip_probability_max": _metadata_mean(primary_providers, "precip_probability_max"),
            "precip_probability_afternoon_max": _metadata_mean(
                primary_providers,
                "precip_probability_afternoon_max",
            ),
            "precip_amount_sum": _metadata_mean(primary_providers, "precip_amount_sum"),
            "pressure_avg": _metadata_mean(primary_providers, "pressure_avg"),
            "pressure_trend_3h": _metadata_mean(primary_providers, "pressure_trend_3h"),
            "diurnal_range_c": _diurnal_range(primary_providers),
            "hour_of_peak_temp": hour_of_peak_temp,
            "sunrise_local_hour": solar_window["sunrise_local_hour"],
            "sunset_local_hour": solar_window["sunset_local_hour"],
            "daylight_minutes": solar_window["daylight_minutes"],
            "sunrise_to_peak_minutes": _minutes_between_hours(
                solar_window["sunrise_local_hour"],
                hour_of_peak_temp,
            ),
            "peak_to_sunset_minutes": _minutes_from_peak_to_sunset(
                hour_of_peak_temp,
                solar_window["sunset_local_hour"],
            ),
            "feature_flags": _feature_flags(
                forecast_snapshot=forecast_snapshot,
                city_profile=city_profile,
                primary_providers=primary_providers,
            ),
        }
        feature_payload["feature_coverage_ratio"] = _feature_coverage_ratio(feature_payload)
        return TemperatureFeatureVector.model_validate(feature_payload)


def _distribution_moments(distribution: TemperatureDistribution) -> tuple[Decimal, Decimal]:
    mu = sum(
        Decimal(temp_c) * probability
        for temp_c, probability in distribution.probabilities_by_temp_c.items()
    )
    variance = sum(
        ((Decimal(temp_c) - mu) ** 2) * probability
        for temp_c, probability in distribution.probabilities_by_temp_c.items()
    )
    sigma = variance.sqrt() if variance > 0 else Decimal("0.000001")
    return mu, sigma


def _hourly_implied_high(providers: list) -> Decimal | None:
    values = [point.temp_c for provider in providers for point in provider.hourly_points]
    return max(values) if values else None


def _hour_of_peak_temp(providers: list, *, timezone_name: str) -> int | None:
    if not providers:
        return None
    timezone = ZoneInfo(timezone_name)
    peak_point = None
    for provider in providers:
        for point in provider.hourly_points:
            if peak_point is None or point.temp_c > peak_point.temp_c or (
                point.temp_c == peak_point.temp_c and point.ts_utc < peak_point.ts_utc
            ):
                peak_point = point
    if peak_point is None:
        return None
    return peak_point.ts_utc.astimezone(timezone).hour


def _diurnal_range(providers: list) -> Decimal | None:
    values = [point.temp_c for provider in providers for point in provider.hourly_points]
    if not values:
        return None
    return max(values) - min(values)


def _forecast_age_minutes(*, forecast_snapshot: ForecastSnapshot, generated_at: datetime) -> int:
    timestamps = [
        provider.provider_timestamp
        for provider in forecast_snapshot.providers
        if provider.provider_timestamp is not None
    ]
    if not timestamps:
        return 0
    freshest = max(timestamps)
    return max(0, int((generated_at - freshest).total_seconds() // 60))


def _time_to_resolution_minutes(*, event: TemperatureMarketEvent, generated_at: datetime) -> int:
    timezone = ZoneInfo(event.timezone)
    end_of_day_local = datetime.combine(event.target_date, time(23, 59, 59), tzinfo=timezone)
    end_of_day_utc = end_of_day_local.astimezone(UTC)
    return max(0, int((end_of_day_utc - generated_at).total_seconds() // 60))


def _refresh_count_6h(*, forecast_snapshot: ForecastSnapshot, generated_at: datetime) -> int:
    six_hours = 6 * 60 * 60
    timestamps = {
        provider.provider_id
        for provider in forecast_snapshot.providers
        if provider.provider_timestamp is not None
        and (generated_at - provider.provider_timestamp).total_seconds() <= six_hours
    }
    return len(timestamps)


def _metadata_mean(providers: list, key: str) -> Decimal | None:
    values: list[Decimal] = []
    for provider in providers:
        raw_value = provider.metadata.get(key)
        if raw_value is None:
            continue
        try:
            values.append(Decimal(str(raw_value)))
        except Exception:
            continue
    if not values:
        return None
    return Decimal(str(mean(values)))


def _approximate_solar_window(
    *,
    city_profile: TemperatureCityProfile | None,
    target_date,
) -> dict[str, Decimal | int | None]:
    if city_profile is None:
        return {
            "sunrise_local_hour": None,
            "sunset_local_hour": None,
            "daylight_minutes": None,
        }
    day_of_year = target_date.timetuple().tm_yday
    latitude_radians = math.radians(city_profile.latitude)
    declination = math.radians(23.44) * math.sin(2 * math.pi * (284 + day_of_year) / 365)
    cosine_hour_angle = -math.tan(latitude_radians) * math.tan(declination)
    if cosine_hour_angle <= -1:
        daylight_hours = 24.0
    elif cosine_hour_angle >= 1:
        daylight_hours = 0.0
    else:
        daylight_hours = (2 * math.degrees(math.acos(cosine_hour_angle))) / 15.0
    sunrise = max(0.0, 12.0 - (daylight_hours / 2.0))
    sunset = min(24.0, 12.0 + (daylight_hours / 2.0))
    return {
        "sunrise_local_hour": Decimal(f"{sunrise:.2f}"),
        "sunset_local_hour": Decimal(f"{sunset:.2f}"),
        "daylight_minutes": int(round(daylight_hours * 60)),
    }


def _minutes_between_hours(start_hour: Decimal | None, end_hour: int | None) -> int | None:
    if start_hour is None or end_hour is None:
        return None
    return int((Decimal(end_hour) - start_hour) * Decimal("60"))


def _minutes_from_peak_to_sunset(peak_hour: int | None, sunset_hour: Decimal | None) -> int | None:
    if peak_hour is None or sunset_hour is None:
        return None
    return int((sunset_hour - Decimal(peak_hour)) * Decimal("60"))


def _feature_flags(
    *,
    forecast_snapshot: ForecastSnapshot,
    city_profile: TemperatureCityProfile | None,
    primary_providers: list,
) -> list[str]:
    flags: list[str] = []
    if not forecast_snapshot.freshness_ok:
        flags.append("freshness_not_ok")
    if any(provider.status is ProviderStatus.STALE for provider in primary_providers):
        flags.append("degraded_freshness")
    if city_profile is None:
        flags.append("missing_city_profile")
    if not any(provider.hourly_points for provider in primary_providers):
        flags.append("missing_hourly_points")
    return flags


def _feature_coverage_ratio(feature_payload: dict[str, object]) -> Decimal:
    non_null_required = 0
    for field_name in _REQUIRED_FEATURE_FIELDS:
        value = feature_payload.get(field_name)
        if value is not None:
            non_null_required += 1
    return Decimal(non_null_required) / Decimal(len(_REQUIRED_FEATURE_FIELDS))
