from __future__ import annotations

import csv
import io
import json
import math
import re
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from pm_path_arb.common.errors import ExternalApiUnavailableError
from pm_path_arb.temperature.forecast.base import ForecastRequest
from pm_path_arb.temperature.models.common import HourlyTemperaturePoint
from pm_path_arb.temperature.models.forecasts import OfficialObservationSnapshot
from pm_path_arb.weather.models import ResolvedCity
from pm_path_arb.weather.wunderground import WundergroundTemperatureProvider

_WUNDERGROUND_HOSTS = {"wunderground.com"}
_WEATHER_GOV_HOSTS = {"weather.gov", "noaa.gov"}
_PULLBACK_THRESHOLD_C = Decimal("0.2")
_DEFAULT_PULLBACK_EFFECTIVE_LOCAL_TIME = time(hour=12, minute=30)
_DEFAULT_PULLBACK_BREAKOUT_START_LOCAL_TIME = time(hour=13)
_DEFAULT_WUNDERGROUND_PULLBACK_LOCAL_TIME = time(hour=15)
_OBSERVED_BUCKET_STOP_LOSS_START_LEAD_HOURS = 3
_NEW_HIGH_SIGNAL_MAX_AGE_MINUTES = 15
_WUNDERGROUND_SITE_OBSERVATION_REFRESH_SECONDS = 10
_WUNDERGROUND_OBSERVATION_NOT_YET_AVAILABLE_REASON = "wunderground_observation_not_yet_available"
_WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_DEFAULT = "historical_json"
_TREND_SIGNAL_DELTA_THRESHOLD_C = Decimal("0.2")
_SUPPRESSIVE_LOW_CLOUD_BASE_FT = 6000
_OBSERVATION_AUDIT_RETENTION_DAYS = 7
_WUNDERGROUND_PULLBACK_LOCAL_TIME_BY_CITY_KEY = {
    # Derived from local Wunderground runtime snapshots on 2026-04-08.
    # Observed pullback medians are preferred. Cities without observed pullback
    # samples fall back to forecast median peak time plus one hour, and the
    # remaining sparse cities use regional approximations.
    "amsterdam": time(hour=18),
    "ankara": time(hour=15, minute=30),
    "atlanta": time(hour=18),
    "austin": time(hour=18),
    "beijing": time(hour=16),
    "buenos aires": time(hour=15),
    "busan": time(hour=17),
    "cape town": time(hour=15),
    "chengdu": time(hour=15, minute=30),
    "chicago": time(hour=16),
    "chongqing": time(hour=16),
    "dallas": time(hour=17),
    "denver": time(hour=17, minute=30),
    "helsinki": time(hour=17),
    "houston": time(hour=17),
    "jakarta": time(hour=15),
    "jeddah": time(hour=15),
    "kuala lumpur": time(hour=15),
    "lagos": time(hour=15),
    "london": time(hour=16, minute=30),
    "los angeles": time(hour=13),
    "lucknow": time(hour=16),
    "madrid": time(hour=17, minute=30),
    "mexico city": time(hour=16, minute=30),
    "miami": time(hour=14),
    "milan": time(hour=19),
    "munich": time(hour=18, minute=30),
    "nyc": time(hour=15),
    "panama city": time(hour=15),
    "paris": time(hour=18, minute=30),
    "san francisco": time(hour=15),
    "sao paulo": time(hour=15),
    "seattle": time(hour=18, minute=30),
    "seoul": time(hour=14),
    "shanghai": time(hour=14, minute=30),
    "shenzhen": time(hour=16),
    "singapore": time(hour=15),
    "taipei": time(hour=17),
    "tokyo": time(hour=14),
    "toronto": time(hour=13),
    "warsaw": time(hour=13, minute=30),
    "wellington": time(hour=16, minute=30),
    "wuhan": time(hour=19),
}
_WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY = {
    city_key: "historical_json" for city_key in _WUNDERGROUND_PULLBACK_LOCAL_TIME_BY_CITY_KEY
}
_METAR_CLOUD_TOKEN_PATTERN = re.compile(
    r"\b(?:FEW|SCT|BKN|OVC|VV)\d{3}(?:CB|TCU)?\b|\b(?:CLR|SKC|NSC|NCD|CAVOK)\b"
)
_METAR_WIND_TOKEN_PATTERN = re.compile(
    r"\b(?P<direction>\d{3}|VRB)(?P<speed>\d{2,3})(?:G(?P<gust>\d{2,3}))?KT\b"
)
_METAR_VISIBILITY_SM_PATTERN = re.compile(
    r"\b(?P<operator>P)?(?:(?P<whole>\d{1,2})(?:\s+(?P<num>\d)/(?P<den>\d))?|"
    r"(?P<frac_num>\d)/(?P<frac_den>\d))SM\b"
)
_METAR_TEMP_DEWPOINT_PATTERN = re.compile(r"\b(?P<temp>M?\d{2})/(?P<dewpoint>M?\d{2}|//)\b")
_METAR_ALTIMETER_INHG_PATTERN = re.compile(r"\bA(?P<value>\d{4})\b")
_METAR_QNH_HPA_PATTERN = re.compile(r"\bQ(?P<value>\d{4})\b")
_METAR_WEATHER_DESCRIPTORS = ("MI", "PR", "BC", "DR", "BL", "SH", "TS", "FZ")
_METAR_WEATHER_PHENOMENA = (
    "DZ",
    "RA",
    "SN",
    "SG",
    "IC",
    "PL",
    "GR",
    "GS",
    "UP",
    "BR",
    "FG",
    "FU",
    "VA",
    "DU",
    "SA",
    "HZ",
    "PY",
    "PO",
    "SQ",
    "FC",
    "SS",
    "DS",
)
_METAR_COOLING_WEATHER_FRAGMENTS = (
    "DZ",
    "RA",
    "SN",
    "SG",
    "IC",
    "PL",
    "GR",
    "GS",
    "UP",
    "FG",
    "TS",
    "SH",
    "FZ",
)
_METAR_OBSCURATION_WEATHER_FRAGMENTS = ("BR", "FG", "FU", "VA", "DU", "SA", "HZ", "PY")


def _celsius_to_fahrenheit(value_c: Decimal) -> Decimal:
    value_f = (value_c * Decimal("9")) / Decimal("5") + Decimal("32")
    return value_f.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def _normalize_city_key_for_mapping(city_key: str) -> str:
    return " ".join(str(city_key).split()).casefold()


def _is_wunderground_observation_not_yet_available(
    exc: ExternalApiUnavailableError,
    *,
    target_date: date,
) -> bool:
    message = str(exc)
    return message in {
        f"Wunderground hourly history did not include observations for {target_date.isoformat()}",
        "Wunderground observation timeseries response is missing observations",
        f"Wunderground observation timeseries did not include observations for {target_date.isoformat()}",
    }


def _wunderground_same_day_observation_mode(*, city_key: str) -> str:
    return _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY.get(
        _normalize_city_key_for_mapping(city_key),
        _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_DEFAULT,
    )


def _uses_delayed_wunderground_pullback_trigger(*, city_key: str) -> bool:
    return (
        _wunderground_pullback_effective_local_time(city_key=city_key)
        > _DEFAULT_PULLBACK_EFFECTIVE_LOCAL_TIME
    )


def _wunderground_pullback_local_time_override(*, city_key: str) -> time | None:
    return _WUNDERGROUND_PULLBACK_LOCAL_TIME_BY_CITY_KEY.get(
        _normalize_city_key_for_mapping(city_key)
    )


def _wunderground_pullback_effective_local_time(*, city_key: str) -> time:
    override = _wunderground_pullback_local_time_override(city_key=city_key)
    if override is not None:
        return override
    if _normalize_city_key_for_mapping(city_key) in _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY:
        return _DEFAULT_WUNDERGROUND_PULLBACK_LOCAL_TIME
    return _DEFAULT_PULLBACK_EFFECTIVE_LOCAL_TIME


def _official_pullback_effective_local_time(
    *,
    city_key: str,
    source_name: str | None,
) -> time:
    if str(source_name or "").casefold() == "wunderground.com":
        return _wunderground_pullback_effective_local_time(city_key=city_key)
    return _DEFAULT_PULLBACK_EFFECTIVE_LOCAL_TIME


def _official_pullback_breakout_start_local_time(
    *,
    city_key: str,
    source_name: str | None,
) -> time:
    if str(source_name or "").casefold() == "wunderground.com":
        override = _wunderground_pullback_local_time_override(city_key=city_key)
        if override is not None:
            return override
        if _normalize_city_key_for_mapping(city_key) in _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_BY_CITY_KEY:
            return _DEFAULT_WUNDERGROUND_PULLBACK_LOCAL_TIME
    return _DEFAULT_PULLBACK_BREAKOUT_START_LOCAL_TIME


def _subtract_hours_from_local_time(value: time, *, hours: int) -> time:
    total_minutes = max(0, (value.hour * 60) + value.minute - (hours * 60))
    return time(hour=total_minutes // 60, minute=total_minutes % 60)


def _official_observed_bucket_stop_loss_start_local_time(
    *,
    city_key: str,
    source_name: str | None,
    default_start_local_time: time,
) -> time:
    if str(source_name or "").casefold() != "wunderground.com":
        return default_start_local_time

    normalized_city_key = _normalize_city_key_for_mapping(city_key)
    if normalized_city_key not in _WUNDERGROUND_PULLBACK_LOCAL_TIME_BY_CITY_KEY:
        return default_start_local_time

    derived_start = _subtract_hours_from_local_time(
        _official_pullback_effective_local_time(
            city_key=city_key,
            source_name=source_name,
        ),
        hours=_OBSERVED_BUCKET_STOP_LOSS_START_LEAD_HOURS,
    )
    return min(default_start_local_time, derived_start)


def _observation_audit_record_date(created_at: datetime) -> date:
    if created_at.tzinfo is None:
        return created_at.date()
    return created_at.astimezone(UTC).date()


def _observation_audit_daily_path(base_path: Path, *, audit_date: date) -> Path:
    return base_path.with_name(f"{base_path.stem}.{audit_date.isoformat()}{base_path.suffix}")


def _observation_audit_shard_pattern(base_path: Path) -> re.Pattern[str]:
    return re.compile(
        rf"^{re.escape(base_path.stem)}\.(\d{{4}}-\d{{2}}-\d{{2}}){re.escape(base_path.suffix)}$"
    )


def _prune_observation_audit_files(base_path: Path, *, current_date: date) -> None:
    cutoff_date = current_date - timedelta(days=_OBSERVATION_AUDIT_RETENTION_DAYS - 1)
    if not base_path.parent.exists():
        return

    pattern = _observation_audit_shard_pattern(base_path)
    for candidate in base_path.parent.iterdir():
        if not candidate.is_file():
            continue
        match = pattern.fullmatch(candidate.name)
        if match is None:
            continue
        try:
            shard_date = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        if shard_date < cutoff_date:
            try:
                candidate.unlink()
            except OSError:
                continue

    if not base_path.is_file():
        return
    try:
        legacy_modified_date = datetime.fromtimestamp(base_path.stat().st_mtime, tz=UTC).date()
    except OSError:
        return
    if legacy_modified_date < cutoff_date:
        try:
            base_path.unlink()
        except OSError:
            return


class TemperatureOfficialObservationService:
    def __init__(
        self,
        *,
        wunderground_provider: WundergroundTemperatureProvider | None = None,
        http_client: httpx.Client | None = None,
        cache_path: str | Path | None = None,
        observation_audit_jsonl: str | Path | None = None,
        supplementary_observation_sources: tuple[str, ...] = (),
        supplementary_observation_timeout_seconds: float = 3.0,
        supplementary_observation_alert_delta_c: Decimal = Decimal("2.0"),
    ) -> None:
        self._client = http_client or httpx.Client(
            timeout=20.0,
            headers={"User-Agent": "Mozilla/5.0 pm-temperature-bot"},
        )
        self._wunderground_provider = wunderground_provider or WundergroundTemperatureProvider(
            http_client=self._client
        )
        self._cache_path = None if cache_path is None else Path(cache_path)
        self._cache_lock = threading.RLock()
        self._observation_audit_jsonl = (
            None if observation_audit_jsonl is None else Path(observation_audit_jsonl)
        )
        self._observation_audit_lock = threading.RLock()
        self._observation_audit_retention_checked_for: date | None = None
        self._wunderground_same_day_cache = self._load_wunderground_same_day_cache()
        self._wunderground_same_day_site_refresh_at: dict[
            tuple[str, str, date, str], datetime
        ] = {}
        self._supplementary_observation_sources = {
            source.strip().casefold()
            for source in supplementary_observation_sources
            if source.strip()
        }
        self._supplementary_observation_timeout_seconds = supplementary_observation_timeout_seconds
        self._supplementary_observation_alert_delta_c = Decimal(
            str(supplementary_observation_alert_delta_c)
        )

    def _load_wunderground_same_day_cache(
        self,
    ) -> dict[tuple[str, str, date, str], list[HourlyTemperaturePoint]]:
        from pm_path_arb.temperature.models.common import HourlyTemperaturePoint

        if self._cache_path is None or not self._cache_path.exists():
            return {}
        try:
            payload = json.loads(self._cache_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(payload, list):
            return {}

        cache: dict[tuple[str, str, date, str], list[HourlyTemperaturePoint]] = {}
        for raw_entry in payload:
            if not isinstance(raw_entry, dict):
                continue
            raw_points = raw_entry.get("hourly_points")
            if not isinstance(raw_points, list):
                continue
            try:
                cache_key = (
                    _normalize_city_key_for_mapping(raw_entry["city_key"]),
                    str(raw_entry["timezone"]),
                    date.fromisoformat(str(raw_entry["target_date"])),
                    str(raw_entry.get("station_key") or ""),
                )
                points = [
                    HourlyTemperaturePoint.model_validate(raw_point)
                    for raw_point in raw_points
                    if isinstance(raw_point, dict)
                ]
            except Exception:
                continue
            if not points:
                continue
            cache[cache_key] = _merge_same_day_hourly_points(points)
        return cache

    def _persist_wunderground_same_day_cache(self) -> None:
        if self._cache_path is None:
            return
        with self._cache_lock:
            payload = []
            for cache_key, points in sorted(self._wunderground_same_day_cache.items()):
                city_key, timezone_name, target_date, station_key = cache_key
                payload.append(
                    {
                        "city_key": city_key,
                        "timezone": timezone_name,
                        "target_date": target_date.isoformat(),
                        "station_key": station_key,
                        "hourly_points": [point.model_dump(mode="json") for point in points],
                    }
                )
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._cache_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def fetch(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
    ) -> OfficialObservationSnapshot | None:
        resolution_source = request.resolution_source
        if resolution_source is None:
            return None
        local_today = built_at.astimezone(ZoneInfo(request.timezone)).date()
        if request.target_date > local_today:
            return None
        hostname = str(resolution_source.source_name or "").casefold()
        if hostname in _WUNDERGROUND_HOSTS:
            snapshot = self._fetch_wunderground(request=request, built_at=built_at)
        elif hostname in _WEATHER_GOV_HOSTS:
            snapshot = self._fetch_weather_gov(request=request, built_at=built_at)
        else:
            snapshot = self._unsupported_snapshot(
                request=request,
                built_at=built_at,
                reason="unsupported_resolution_source",
            )
        try:
            self._append_observation_audit(
                request=request,
                built_at=built_at,
                snapshot=snapshot,
            )
        except Exception as exc:
            snapshot.metadata["observation_audit_write_error"] = str(exc)
        return snapshot

    def _append_observation_audit(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        snapshot: OfficialObservationSnapshot,
    ) -> None:
        if self._observation_audit_jsonl is None:
            return
        payload = {
            "record_type": "temperature_official_observation",
            "created_at": built_at.isoformat(),
            "city_key": request.city_key,
            "display_name": request.display_name,
            "timezone": request.timezone,
            "target_date": request.target_date.isoformat(),
            "resolution_source": request.resolution_source.model_dump(mode="json"),
            "snapshot": snapshot.model_dump(mode="json"),
        }
        line = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._observation_audit_lock:
            audit_date = _observation_audit_record_date(built_at)
            audit_path = _observation_audit_daily_path(
                self._observation_audit_jsonl,
                audit_date=audit_date,
            )
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            if self._observation_audit_retention_checked_for != audit_date:
                _prune_observation_audit_files(
                    self._observation_audit_jsonl,
                    current_date=audit_date,
                )
                self._observation_audit_retention_checked_for = audit_date
            with audit_path.open("a", encoding="utf-8") as handle:
                handle.write(f"{line}\n")

    def _fetch_wunderground(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
    ) -> OfficialObservationSnapshot:
        city = ResolvedCity(
            city_key=request.city_key,
            requested_name=request.display_name,
            display_name=request.display_name,
            timezone=request.timezone,
            latitude=float(
                request.resolution_source.latitude
                if request.resolution_source.latitude is not None
                else (request.latitude or 0)
            ),
            longitude=float(
                request.resolution_source.longitude
                if request.resolution_source.longitude is not None
                else (request.longitude or 0)
            ),
            country_code=None,
            country=None,
            admin1=None,
            reference_unit="C",
            wunderground_url=str(request.resolution_source.url or ""),
            market_terms=(request.city_key,),
        )
        timezone = ZoneInfo(request.timezone)
        local_today = built_at.astimezone(timezone).date()
        same_local_day = request.target_date == local_today
        observation_mode = _WUNDERGROUND_SAME_DAY_OBSERVATION_MODE_DEFAULT
        hourly_points: list[HourlyTemperaturePoint] = []
        source_unit = "F"
        source_metadata: dict[str, object] = {}

        if same_local_day:
            (
                preferred_hourly_points,
                preferred_metadata,
                preferred_failure_reason,
            ) = self._fetch_wunderground_same_day_points(
                request=request,
                city=city,
                built_at=built_at,
            )
            if preferred_hourly_points:
                observation_mode = "timeseries_sitebased"
                hourly_points = preferred_hourly_points
                source_metadata = preferred_metadata
            else:
                if preferred_failure_reason is None:
                    preferred_failure_reason = "wunderground_realtime_observation_unavailable"
                return self._failed_snapshot(
                    request=request,
                    built_at=built_at,
                    reason=preferred_failure_reason,
                )
        else:
            try:
                reference = self._wunderground_provider.fetch_daily_high(
                    city=city,
                    target_date=request.target_date,
                    source_url=request.resolution_source.url,
                )
            except ExternalApiUnavailableError as exc:
                return self._failed_snapshot(
                    request=request,
                    built_at=built_at,
                    reason=str(exc),
                )
            except Exception as exc:
                return self._failed_snapshot(
                    request=request,
                    built_at=built_at,
                    reason=str(exc),
                )
            source_unit = str(reference.source_unit or "F").upper()
            hourly_points = _filter_same_day_hourly_points(
                points=[
                    _convert_legacy_hourly_point(raw_point) for raw_point in reference.hourly_points
                ],
                timezone=timezone,
                target_date=request.target_date,
                built_at=built_at,
            )
            source_metadata = {
                "hourly_source_url": reference.hourly_source_url,
                "daily_source_url": reference.source_url,
                "hourly_point_count": len(hourly_points),
                "source_unit": reference.source_unit,
            }

        observed_high_default_c = None if same_local_day else reference.high_c
        bucket_mapper = _round_temperature_bucket
        observed_high_c = max(
            (point.temp_c for point in hourly_points),
            default=observed_high_default_c,
        )
        latest_observed_at = hourly_points[-1].ts_utc if hourly_points else None
        latest_observed_temp_c = hourly_points[-1].temp_c if hourly_points else None
        latest_observed_bucket_c = (
            bucket_mapper(latest_observed_temp_c)
            if latest_observed_temp_c is not None
            else None
        )
        peak_point, pullback_point = _detect_first_pullback(
            hourly_points,
            timezone_name=request.timezone,
            effective_local_time=_official_pullback_effective_local_time(
                city_key=request.city_key,
                source_name=request.resolution_source.source_name,
            ),
        )
        observed_high_bucket_c = (
            bucket_mapper(observed_high_c) if observed_high_c is not None else None
        )
        previous_high_bucket_c, new_high_at = _detect_new_high_breakout(
            hourly_points,
            built_at=built_at,
            bucket_mapper=bucket_mapper,
        )
        minutes_since_peak = None
        if peak_point is not None:
            minutes_since_peak = max(0, int((built_at - peak_point.ts_utc).total_seconds() // 60))
        minutes_since_latest = None
        if latest_observed_at is not None:
            minutes_since_latest = max(
                0,
                int((built_at - latest_observed_at).total_seconds() // 60),
            )

        metadata = {
            "adapter": "wunderground",
            "observation_mode": observation_mode,
            **source_metadata,
        }
        metadata.update(
            self._supplementary_observation_metadata(
                request=request,
                built_at=built_at,
                official_hourly_points=hourly_points,
                official_observed_high_c=observed_high_c,
                official_latest_observed_temp_c=latest_observed_temp_c,
            )
        )

        return OfficialObservationSnapshot(
            observation_id=(
                f"obs:wunderground:{request.city_key}:{request.target_date.isoformat()}:"
                f"{built_at.isoformat()}"
            ),
            source_name="wunderground.com",
            source_url=request.resolution_source.url,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            reference_unit=source_unit,
            observed_high_c=observed_high_c,
            observed_high_ref=(
                _celsius_to_fahrenheit(observed_high_c) if observed_high_c is not None else None
            ),
            observed_high_bucket_c=observed_high_bucket_c,
            latest_observed_temp_c=latest_observed_temp_c,
            latest_observed_temp_ref=(
                _celsius_to_fahrenheit(latest_observed_temp_c)
                if latest_observed_temp_c is not None
                else None
            ),
            latest_observed_bucket_c=latest_observed_bucket_c,
            latest_observed_at=latest_observed_at,
            peak_observed_at=None if peak_point is None else peak_point.ts_utc,
            first_pullback_seen=pullback_point is not None,
            first_pullback_at=None if pullback_point is None else pullback_point.ts_utc,
            prior_observed_high_bucket_c=previous_high_bucket_c,
            new_high_detected=new_high_at is not None,
            new_high_at=new_high_at,
            minutes_since_latest=minutes_since_latest,
            minutes_since_peak=minutes_since_peak,
            observation_finalized=_observation_finalized(
                request=request,
                built_at=built_at,
                first_pullback_seen=pullback_point is not None,
            ),
            hourly_points=hourly_points,
            metadata=metadata,
        )

    def _fetch_wunderground_same_day_points(
        self,
        *,
        request: ForecastRequest,
        city: ResolvedCity,
        built_at: datetime,
    ) -> tuple[list[HourlyTemperaturePoint], dict[str, object], str | None]:
        timezone = ZoneInfo(request.timezone)
        cache_key = _wunderground_same_day_cache_key(request=request)
        with self._cache_lock:
            cached_points = list(self._wunderground_same_day_cache.get(cache_key, ()))
        history_points = _filter_same_day_hourly_points(
            points=cached_points,
            timezone=timezone,
            target_date=request.target_date,
            built_at=built_at,
        )
        timeseries_reference = None
        timeseries_failure_reason: str | None = None
        fetch_observation_timeseries = getattr(
            self._wunderground_provider,
            "fetch_observation_timeseries",
            None,
        )
        if callable(fetch_observation_timeseries):
            try:
                timeseries_reference = fetch_observation_timeseries(
                    city=city,
                    target_date=request.target_date,
                    source_url=request.resolution_source.url,
                )
            except ExternalApiUnavailableError as exc:
                timeseries_reference = None
                if _is_wunderground_observation_not_yet_available(
                    exc,
                    target_date=request.target_date,
                ):
                    timeseries_failure_reason = _WUNDERGROUND_OBSERVATION_NOT_YET_AVAILABLE_REASON
            except Exception:
                timeseries_reference = None
            else:
                history_points = _merge_same_day_hourly_points(
                    history_points,
                    _filter_same_day_hourly_points(
                        points=[
                            _convert_legacy_hourly_point(raw_point)
                            for raw_point in timeseries_reference.hourly_points
                        ],
                        timezone=timezone,
                        target_date=request.target_date,
                        built_at=built_at,
                    ),
                )
                if not history_points and timeseries_failure_reason is None:
                    timeseries_failure_reason = _WUNDERGROUND_OBSERVATION_NOT_YET_AVAILABLE_REASON

        site_reference = None
        fetch_site_observation = getattr(
            self._wunderground_provider,
            "fetch_site_observation",
            None,
        )
        with self._cache_lock:
            last_site_refresh_at = self._wunderground_same_day_site_refresh_at.get(cache_key)
        latest_cached_point_age_seconds = None if last_site_refresh_at is None else max(
            0.0,
            (built_at - last_site_refresh_at).total_seconds(),
        )
        should_refresh_site_observation = (
            latest_cached_point_age_seconds is None
            or latest_cached_point_age_seconds > _WUNDERGROUND_SITE_OBSERVATION_REFRESH_SECONDS
        )
        if callable(fetch_site_observation) and should_refresh_site_observation:
            try:
                resolved_latitude = (
                    request.resolution_source.latitude
                    if request.resolution_source.latitude is not None
                    else request.latitude
                )
                resolved_longitude = (
                    request.resolution_source.longitude
                    if request.resolution_source.longitude is not None
                    else request.longitude
                )
                site_reference = fetch_site_observation(
                    city=city,
                    target_date=request.target_date,
                    source_url=request.resolution_source.url,
                    latitude=resolved_latitude,
                    longitude=resolved_longitude,
                    expected_station_code=request.resolution_source.station_id,
                )
                with self._cache_lock:
                    self._wunderground_same_day_site_refresh_at[cache_key] = built_at
            except Exception:
                site_reference = None

        if not history_points:
            return [], {}, timeseries_failure_reason

        merged_points = history_points
        if site_reference is not None:
            merged_points = _merge_same_day_hourly_points(
                history_points,
                _filter_same_day_hourly_points(
                    points=[
                        _convert_legacy_hourly_point(raw_point) for raw_point in site_reference.hourly_points
                    ],
                    timezone=timezone,
                    target_date=request.target_date,
                    built_at=built_at,
                ),
            )

        with self._cache_lock:
            self._wunderground_same_day_cache[cache_key] = merged_points
        self._persist_wunderground_same_day_cache()
        return (
            merged_points,
            {
                "hourly_source_url": (
                    None if timeseries_reference is None else timeseries_reference.hourly_source_url
                ),
                "daily_source_url": request.resolution_source.url,
                "site_observation_source_url": (
                    None if site_reference is None else site_reference.hourly_source_url
                ),
                "hourly_point_count": len(merged_points),
                "cached_point_count": len(cached_points),
                "timeseries_point_count": (
                    0 if timeseries_reference is None else len(timeseries_reference.hourly_points)
                ),
                "site_observation_point_count": (
                    0 if site_reference is None else len(site_reference.hourly_points)
                ),
                "site_observation_refresh_age_seconds": latest_cached_point_age_seconds,
                "source_unit": "F",
            },
            None,
        )

    def _supplementary_observation_metadata(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        official_hourly_points: list[HourlyTemperaturePoint],
        official_observed_high_c: Decimal | None,
        official_latest_observed_temp_c: Decimal | None,
    ) -> dict[str, object]:
        if "aviationweather" not in self._supplementary_observation_sources:
            return {}
        station_id = str(request.resolution_source.station_id or "").strip().upper()
        if not station_id:
            return {}

        timezone = ZoneInfo(request.timezone)
        local_today = built_at.astimezone(timezone).date()
        if request.target_date < local_today:
            local_end = datetime.combine(request.target_date, datetime.max.time(), tzinfo=timezone)
        else:
            local_end = built_at.astimezone(timezone)
        local_start = datetime.combine(request.target_date, datetime.min.time(), tzinfo=timezone)

        source_record: dict[str, object] = {
            "source_name": "aviationweather.gov",
            "station_id": station_id,
            "status": "success",
            "timeout_seconds": self._supplementary_observation_timeout_seconds,
        }
        try:
            hourly_points, metadata = self._fetch_aviationweather_metars(
                station_id=station_id,
                start_utc=local_start.astimezone(UTC),
                end_utc=local_end.astimezone(UTC),
                timeout_seconds=self._supplementary_observation_timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            source_record.update(
                {
                    "status": "timeout",
                    "reason": str(exc),
                }
            )
            return {"supplementary_observations": [source_record]}
        except Exception as exc:
            source_record.update(
                {
                    "status": "failed",
                    "reason": str(exc),
                }
            )
            return {"supplementary_observations": [source_record]}

        latest_point = hourly_points[-1]
        observed_high_c = max(point.temp_c for point in hourly_points)
        official_high_delta_c = (
            None
            if official_observed_high_c is None
            else observed_high_c - official_observed_high_c
        )
        official_latest_delta_c = (
            None
            if official_latest_observed_temp_c is None
            else latest_point.temp_c - official_latest_observed_temp_c
        )
        alerts = _supplementary_temperature_delta_alerts(
            source_name="aviationweather.gov",
            station_id=station_id,
            threshold_c=self._supplementary_observation_alert_delta_c,
            official_high_delta_c=official_high_delta_c,
            official_latest_delta_c=official_latest_delta_c,
            latest_observed_at=latest_point.ts_utc,
        )
        trend_signal = _temperature_trend_signal(
            built_at=built_at,
            timezone_name=request.timezone,
            official_points=official_hourly_points,
            supplementary_points=hourly_points,
            official_observed_high_c=official_observed_high_c,
            supplementary_observed_high_c=observed_high_c,
            supplementary_latest_vs_official_delta_c=official_latest_delta_c,
        )
        source_record.update(
            {
                **metadata,
                "latest_observed_at": latest_point.ts_utc.isoformat(),
                "latest_observed_temp_c": str(latest_point.temp_c),
                "observed_high_c": str(observed_high_c),
                "official_high_delta_c": (
                    None if official_high_delta_c is None else str(official_high_delta_c)
                ),
                "official_latest_delta_c": (
                    None if official_latest_delta_c is None else str(official_latest_delta_c)
                ),
                "temperature_delta_alert": bool(alerts),
                "temperature_trend_signal": trend_signal,
                "hourly_points": [
                    point.model_dump(mode="json")
                    for point in hourly_points
                ],
            }
        )
        metadata_payload: dict[str, object] = {
            "supplementary_observations": [source_record],
            "temperature_trend_signal": trend_signal,
        }
        if alerts:
            source_record["alerts"] = alerts
            metadata_payload["supplementary_observation_alerts"] = alerts
        return metadata_payload

    def _fetch_weather_gov(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
    ) -> OfficialObservationSnapshot:
        station_id = str(request.resolution_source.station_id or "").strip().upper()
        if not station_id:
            return self._unsupported_snapshot(
                request=request,
                built_at=built_at,
                reason="weather_gov_missing_station_id",
            )
        timezone = ZoneInfo(request.timezone)
        local_today = built_at.astimezone(timezone).date()
        if request.target_date < local_today:
            local_end = datetime.combine(request.target_date, datetime.max.time(), tzinfo=timezone)
        else:
            local_end = built_at.astimezone(timezone)
        local_start = datetime.combine(request.target_date, datetime.min.time(), tzinfo=timezone)
        try:
            hourly_points, metadata = self._fetch_aviationweather_metars(
                station_id=station_id,
                start_utc=local_start.astimezone(UTC),
                end_utc=local_end.astimezone(UTC),
            )
        except ExternalApiUnavailableError as exc:
            return self._failed_snapshot(
                request=request,
                built_at=built_at,
                reason=str(exc),
            )

        bucket_mapper = _round_temperature_bucket
        observed_high_c = max((point.temp_c for point in hourly_points), default=None)
        observed_high_bucket_c = (
            bucket_mapper(observed_high_c) if observed_high_c is not None else None
        )
        latest_observed_at = hourly_points[-1].ts_utc if hourly_points else None
        latest_observed_temp_c = hourly_points[-1].temp_c if hourly_points else None
        latest_observed_bucket_c = (
            bucket_mapper(latest_observed_temp_c)
            if latest_observed_temp_c is not None
            else None
        )
        peak_point, pullback_point = _detect_first_pullback(
            hourly_points,
            timezone_name=request.timezone,
            effective_local_time=_DEFAULT_PULLBACK_EFFECTIVE_LOCAL_TIME,
        )
        previous_high_bucket_c, new_high_at = _detect_new_high_breakout(
            hourly_points,
            built_at=built_at,
            bucket_mapper=bucket_mapper,
        )
        minutes_since_peak = None
        if peak_point is not None:
            minutes_since_peak = max(0, int((built_at - peak_point.ts_utc).total_seconds() // 60))
        minutes_since_latest = None
        if latest_observed_at is not None:
            minutes_since_latest = max(
                0,
                int((built_at - latest_observed_at).total_seconds() // 60),
            )
        return OfficialObservationSnapshot(
            observation_id=(
                f"obs:weather-gov:{request.city_key}:{request.target_date.isoformat()}:"
                f"{built_at.isoformat()}"
            ),
            source_name="weather.gov",
            source_url=request.resolution_source.url,
            status="success",
            target_date=request.target_date,
            fetched_at=built_at,
            reference_unit="C",
            observed_high_c=observed_high_c,
            observed_high_ref=observed_high_c,
            observed_high_bucket_c=observed_high_bucket_c,
            latest_observed_temp_c=latest_observed_temp_c,
            latest_observed_temp_ref=latest_observed_temp_c,
            latest_observed_bucket_c=latest_observed_bucket_c,
            latest_observed_at=latest_observed_at,
            peak_observed_at=None if peak_point is None else peak_point.ts_utc,
            first_pullback_seen=pullback_point is not None,
            first_pullback_at=None if pullback_point is None else pullback_point.ts_utc,
            prior_observed_high_bucket_c=previous_high_bucket_c,
            new_high_detected=new_high_at is not None,
            new_high_at=new_high_at,
            minutes_since_latest=minutes_since_latest,
            minutes_since_peak=minutes_since_peak,
            observation_finalized=_observation_finalized(
                request=request,
                built_at=built_at,
                first_pullback_seen=pullback_point is not None,
            ),
            hourly_points=hourly_points,
            metadata={
                "adapter": "aviationweather_dataserver",
                "station_id": station_id,
                **metadata,
            },
        )

    def _fetch_aviationweather_metars(
        self,
        *,
        station_id: str,
        start_utc: datetime,
        end_utc: datetime,
        timeout_seconds: float | None = None,
    ) -> tuple[list[object], dict[str, object]]:
        request_kwargs = {
            "params": {
                "requestType": "retrieve",
                "dataSource": "metars",
                "format": "csv",
                "stationString": station_id,
                "startTime": start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "endTime": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        }
        if timeout_seconds is not None:
            request_kwargs["timeout"] = timeout_seconds
        response = self._client.get(
            "https://aviationweather.gov/api/data/dataserver",
            **request_kwargs,
        )
        response.raise_for_status()
        rows = list(csv.DictReader(io.StringIO(response.text)))
        hourly_points = []
        station_name = None
        latitude = None
        longitude = None
        for row in rows:
            raw_temp = _strip_or_none(row.get("temp_c"))
            raw_time = _strip_or_none(row.get("observation_time"))
            if not raw_temp or not raw_time:
                continue
            try:
                point_dt = datetime.fromisoformat(raw_time.replace("Z", "+00:00")).astimezone(UTC)
                temp_c = Decimal(str(raw_temp))
            except Exception:
                continue
            raw_report = _strip_or_none(row.get("raw_text"))
            cloud_cover_text, cloud_base_ft, cloud_layers = _metar_cloud_summary(raw_report)
            metar_summary = _metar_weather_summary(raw_report)
            hourly_points.append(
                _convert_point(
                    ts_utc=point_dt,
                    temp_c=temp_c,
                    raw_report=raw_report,
                    weather_source="aviationweather.gov",
                    condition=" ".join(metar_summary.get("weather_codes", [])) or None,
                    cloud_cover_text=cloud_cover_text,
                    cloud_base_ft=cloud_base_ft,
                    metadata={
                        "station_id": _strip_or_none(row.get("station_id")),
                        "cloud_layers": cloud_layers,
                        "metar": metar_summary,
                    },
                )
            )
            station_name = station_name or _strip_or_none(row.get("station_id")) or _strip_or_none(row.get("raw_text"))
            latitude = latitude or _strip_or_none(row.get("latitude"))
            longitude = longitude or _strip_or_none(row.get("longitude"))
        hourly_points.sort(key=lambda item: item.ts_utc)
        if not hourly_points:
            raise ExternalApiUnavailableError(
                f"aviationweather dataserver returned no METAR observations for {station_id}"
            )
        latest_point = hourly_points[-1]
        return hourly_points, {
            "observation_count": len(hourly_points),
            "station_name": station_name,
            "latitude": latitude,
            "longitude": longitude,
            "latest_raw_report": latest_point.raw_report,
            "latest_cloud_cover_text": latest_point.cloud_cover_text,
            "latest_cloud_base_ft": latest_point.cloud_base_ft,
            "latest_metar": latest_point.metadata.get("metar", {}),
        }

    def _unsupported_snapshot(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        reason: str,
    ) -> OfficialObservationSnapshot:
        return OfficialObservationSnapshot(
            observation_id=(
                f"obs:unsupported:{request.city_key}:{request.target_date.isoformat()}:"
                f"{built_at.isoformat()}"
            ),
            source_name=str(request.resolution_source.source_name),
            source_url=request.resolution_source.url,
            status="unsupported",
            target_date=request.target_date,
            fetched_at=built_at,
            metadata={"reason": reason},
        )

    def _failed_snapshot(
        self,
        *,
        request: ForecastRequest,
        built_at: datetime,
        reason: str,
    ) -> OfficialObservationSnapshot:
        return OfficialObservationSnapshot(
            observation_id=(
                f"obs:failed:{request.city_key}:{request.target_date.isoformat()}:"
                f"{built_at.isoformat()}"
            ),
            source_name=str(request.resolution_source.source_name),
            source_url=request.resolution_source.url,
            status="failed",
            target_date=request.target_date,
            fetched_at=built_at,
            metadata={"reason": reason},
        )


def _convert_legacy_hourly_point(raw_point) -> object:
    from pm_path_arb.temperature.models.common import HourlyTemperaturePoint

    condition = getattr(raw_point, "condition", None)
    return HourlyTemperaturePoint(
        ts_utc=raw_point.local_time.astimezone(UTC),
        temp_c=raw_point.temperature_c,
        temp_ref=raw_point.temperature_f,
        reference_unit="F",
        condition=condition,
        weather_source="wunderground.com",
    )


def _filter_same_day_hourly_points(
    *,
    points: list[HourlyTemperaturePoint],
    timezone: ZoneInfo,
    target_date: date,
    built_at: datetime,
) -> list[HourlyTemperaturePoint]:
    return sorted(
        (
            point
            for point in points
            if point.ts_utc.astimezone(timezone).date() == target_date
            and point.ts_utc <= built_at
        ),
        key=lambda item: item.ts_utc,
    )


def _merge_same_day_hourly_points(*point_groups: list[HourlyTemperaturePoint]) -> list[HourlyTemperaturePoint]:
    points_by_timestamp: dict[datetime, HourlyTemperaturePoint] = {}
    for points in point_groups:
        for point in points:
            points_by_timestamp[point.ts_utc] = point
    return [points_by_timestamp[ts_utc] for ts_utc in sorted(points_by_timestamp)]


def _convert_point(
    *,
    ts_utc: datetime,
    temp_c: Decimal,
    raw_report: str | None = None,
    weather_source: str | None = None,
    condition: str | None = None,
    cloud_cover_text: str | None = None,
    cloud_base_ft: int | None = None,
    metadata: dict[str, object] | None = None,
):
    from pm_path_arb.temperature.models.common import HourlyTemperaturePoint

    return HourlyTemperaturePoint(
        ts_utc=ts_utc,
        temp_c=temp_c,
        temp_ref=temp_c,
        reference_unit="C",
        condition=condition,
        cloud_cover_text=cloud_cover_text,
        cloud_base_ft=cloud_base_ft,
        raw_report=raw_report,
        weather_source=weather_source,
        metadata=metadata or {},
    )


def _strip_or_none(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _fahrenheit_delta(value_c: Decimal) -> Decimal:
    return (value_c * Decimal("9") / Decimal("5")).quantize(Decimal("0.001"))


def _supplementary_temperature_delta_alerts(
    *,
    source_name: str,
    station_id: str,
    threshold_c: Decimal,
    official_high_delta_c: Decimal | None,
    official_latest_delta_c: Decimal | None,
    latest_observed_at: datetime,
) -> list[dict[str, object]]:
    triggered_deltas = []
    for delta_name, delta_c in (
        ("observed_high", official_high_delta_c),
        ("latest_observed", official_latest_delta_c),
    ):
        if delta_c is None:
            continue
        abs_delta_c = abs(delta_c)
        if abs_delta_c < threshold_c:
            continue
        triggered_deltas.append(
            {
                "name": delta_name,
                "delta_c": str(delta_c),
                "abs_delta_c": str(abs_delta_c),
                "delta_f": str(_fahrenheit_delta(delta_c)),
                "abs_delta_f": str(_fahrenheit_delta(abs_delta_c)),
            }
        )
    if not triggered_deltas:
        return []
    return [
        {
            "type": "supplementary_observation_temperature_delta",
            "severity": "warning",
            "source_name": source_name,
            "station_id": station_id,
            "threshold_c": str(threshold_c),
            "threshold_f": str(_fahrenheit_delta(threshold_c)),
            "latest_observed_at": latest_observed_at.isoformat(),
            "triggered_deltas": triggered_deltas,
        }
    ]


def _temperature_trend_signal(
    *,
    built_at: datetime,
    timezone_name: str,
    official_points: list[HourlyTemperaturePoint],
    supplementary_points: list[HourlyTemperaturePoint],
    official_observed_high_c: Decimal | None,
    supplementary_observed_high_c: Decimal | None,
    supplementary_latest_vs_official_delta_c: Decimal | None,
    threshold_c: Decimal = _TREND_SIGNAL_DELTA_THRESHOLD_C,
) -> dict[str, object]:
    evidence: list[dict[str, object]] = []
    warming_count = 0
    cooling_count = 0

    def add_evidence(name: str, direction: str, **details: object) -> None:
        nonlocal warming_count, cooling_count
        evidence.append({"name": name, "direction": direction, **details})
        if direction == "warming":
            warming_count += 1
        elif direction == "cooling":
            cooling_count += 1

    _add_latest_change_evidence(
        evidence_fn=add_evidence,
        source_name="wunderground.com",
        points=official_points,
        threshold_c=threshold_c,
    )
    _add_latest_high_evidence(
        evidence_fn=add_evidence,
        source_name="wunderground.com",
        points=official_points,
        observed_high_c=official_observed_high_c,
        threshold_c=threshold_c,
    )
    _add_latest_change_evidence(
        evidence_fn=add_evidence,
        source_name="aviationweather.gov",
        points=supplementary_points,
        threshold_c=threshold_c,
    )
    _add_latest_high_evidence(
        evidence_fn=add_evidence,
        source_name="aviationweather.gov",
        points=supplementary_points,
        observed_high_c=supplementary_observed_high_c,
        threshold_c=threshold_c,
    )
    if supplementary_latest_vs_official_delta_c is not None:
        abs_delta_c = abs(supplementary_latest_vs_official_delta_c)
        if abs_delta_c >= threshold_c:
            direction = "warming" if supplementary_latest_vs_official_delta_c > 0 else "cooling"
            add_evidence(
                "supplementary_latest_vs_official",
                direction,
                source_name="aviationweather.gov",
                reference_source_name="wunderground.com",
                delta_c=str(supplementary_latest_vs_official_delta_c),
                abs_delta_c=str(abs_delta_c),
                delta_f=str(_fahrenheit_delta(supplementary_latest_vs_official_delta_c)),
                abs_delta_f=str(_fahrenheit_delta(abs_delta_c)),
            )
    if supplementary_points:
        _add_cloud_trend_evidence(
            evidence_fn=add_evidence,
            point=supplementary_points[-1],
        )
        _add_metar_weather_trend_evidence(
            evidence_fn=add_evidence,
            point=supplementary_points[-1],
        )

    if warming_count > cooling_count:
        direction = "warming"
    elif cooling_count > warming_count:
        direction = "cooling"
    elif warming_count or cooling_count:
        direction = "mixed"
    else:
        direction = "flat"

    return {
        "basis": "audit_only",
        "direction": direction,
        "threshold_c": str(threshold_c),
        "threshold_f": str(_fahrenheit_delta(threshold_c)),
        "built_at_local": built_at.astimezone(ZoneInfo(timezone_name)).isoformat(),
        "warming_evidence_count": warming_count,
        "cooling_evidence_count": cooling_count,
        "evidence": evidence,
    }


def _add_latest_change_evidence(
    *,
    evidence_fn: Callable[..., None],
    source_name: str,
    points: list[HourlyTemperaturePoint],
    threshold_c: Decimal,
) -> None:
    if len(points) < 2:
        return
    previous_point = points[-2]
    latest_point = points[-1]
    delta_c = latest_point.temp_c - previous_point.temp_c
    abs_delta_c = abs(delta_c)
    if abs_delta_c < threshold_c:
        return
    evidence_fn(
        "latest_observation_change",
        "warming" if delta_c > 0 else "cooling",
        source_name=source_name,
        previous_observed_at=previous_point.ts_utc.isoformat(),
        latest_observed_at=latest_point.ts_utc.isoformat(),
        previous_temp_c=str(previous_point.temp_c),
        latest_temp_c=str(latest_point.temp_c),
        delta_c=str(delta_c),
        abs_delta_c=str(abs_delta_c),
        delta_f=str(_fahrenheit_delta(delta_c)),
        abs_delta_f=str(_fahrenheit_delta(abs_delta_c)),
    )


def _add_latest_high_evidence(
    *,
    evidence_fn: Callable[..., None],
    source_name: str,
    points: list[HourlyTemperaturePoint],
    observed_high_c: Decimal | None,
    threshold_c: Decimal,
) -> None:
    if not points or observed_high_c is None:
        return
    latest_point = points[-1]
    delta_from_high_c = latest_point.temp_c - observed_high_c
    if delta_from_high_c == 0:
        evidence_fn(
            "latest_observation_at_observed_high",
            "supporting",
            source_name=source_name,
            latest_observed_at=latest_point.ts_utc.isoformat(),
            latest_temp_c=str(latest_point.temp_c),
            observed_high_c=str(observed_high_c),
            interpretation="not_pulled_back",
        )
        return
    abs_delta_from_high_c = abs(delta_from_high_c)
    if delta_from_high_c < 0 and abs_delta_from_high_c >= threshold_c:
        evidence_fn(
            "latest_observation_below_observed_high",
            "cooling",
            source_name=source_name,
            latest_observed_at=latest_point.ts_utc.isoformat(),
            latest_temp_c=str(latest_point.temp_c),
            observed_high_c=str(observed_high_c),
            delta_c=str(delta_from_high_c),
            abs_delta_c=str(abs_delta_from_high_c),
            delta_f=str(_fahrenheit_delta(delta_from_high_c)),
            abs_delta_f=str(_fahrenheit_delta(abs_delta_from_high_c)),
        )


def _add_cloud_trend_evidence(
    *,
    evidence_fn: Callable[..., None],
    point: HourlyTemperaturePoint,
) -> None:
    cloud_layers = point.metadata.get("cloud_layers")
    if not isinstance(cloud_layers, list):
        cloud_layers = []
    suppressive_layers = []
    for raw_layer in cloud_layers:
        if not isinstance(raw_layer, dict):
            continue
        cover = str(raw_layer.get("cover") or "")
        base_ft = raw_layer.get("base_ft")
        if cover not in {"BKN", "OVC", "VV"}:
            continue
        if cover == "VV" or (isinstance(base_ft, int) and base_ft <= _SUPPRESSIVE_LOW_CLOUD_BASE_FT):
            suppressive_layers.append(raw_layer)
    if suppressive_layers:
        evidence_fn(
            "latest_cloud_signal",
            "cooling",
            source_name=point.weather_source or "unknown",
            latest_observed_at=point.ts_utc.isoformat(),
            cloud_cover_text=point.cloud_cover_text,
            cloud_base_ft=point.cloud_base_ft,
            interpretation="suppressive_low_cloud",
            cloud_layers=suppressive_layers,
        )
        return
    if point.cloud_cover_text:
        evidence_fn(
            "latest_cloud_signal",
            "supporting",
            source_name=point.weather_source or "unknown",
            latest_observed_at=point.ts_utc.isoformat(),
            cloud_cover_text=point.cloud_cover_text,
            cloud_base_ft=point.cloud_base_ft,
            interpretation="not_suppressive",
        )


def _add_metar_weather_trend_evidence(
    *,
    evidence_fn: Callable[..., None],
    point: HourlyTemperaturePoint,
) -> None:
    metar = point.metadata.get("metar")
    if not isinstance(metar, dict):
        return

    weather_codes = [
        str(code).upper()
        for code in metar.get("weather_codes", [])
        if str(code).strip()
    ]
    cooling_reasons: list[str] = []
    if any(_metar_weather_code_blocks_warming(code) for code in weather_codes):
        cooling_reasons.append("precipitation_fog_or_convective_weather")

    visibility_sm = _metadata_decimal(metar, "visibility_sm")
    if (
        visibility_sm is not None
        and visibility_sm <= Decimal("3")
        and any(_metar_weather_code_is_obscuration(code) for code in weather_codes)
    ):
        cooling_reasons.append("restricted_visibility")

    dewpoint_spread_c = _metadata_decimal(metar, "dewpoint_spread_c")
    if (
        dewpoint_spread_c is not None
        and dewpoint_spread_c <= Decimal("2")
        and (weather_codes or _metar_point_has_suppressive_cloud(point))
    ):
        cooling_reasons.append("near_saturated_air")

    if not cooling_reasons:
        return

    evidence_fn(
        "latest_metar_weather_signal",
        "cooling",
        source_name=point.weather_source or "unknown",
        latest_observed_at=point.ts_utc.isoformat(),
        reasons=cooling_reasons,
        weather_codes=weather_codes,
        visibility_sm=metar.get("visibility_sm"),
        dewpoint_spread_c=metar.get("dewpoint_spread_c"),
        wind_speed_kt=metar.get("wind_speed_kt"),
        wind_gust_kt=metar.get("wind_gust_kt"),
        pressure_hpa=metar.get("pressure_hpa"),
        interpretation="blocked_warming",
    )


def _metar_point_has_suppressive_cloud(point: HourlyTemperaturePoint) -> bool:
    cloud_layers = point.metadata.get("cloud_layers")
    if not isinstance(cloud_layers, list):
        return False
    for raw_layer in cloud_layers:
        if not isinstance(raw_layer, dict):
            continue
        cover = str(raw_layer.get("cover") or "")
        base_ft = raw_layer.get("base_ft")
        if cover == "VV":
            return True
        if cover in {"BKN", "OVC"} and isinstance(base_ft, int) and base_ft <= _SUPPRESSIVE_LOW_CLOUD_BASE_FT:
            return True
    return False


def _metar_cloud_summary(raw_report: str | None) -> tuple[str | None, int | None, list[dict[str, object]]]:
    if not raw_report:
        return None, None, []
    cloud_layers: list[dict[str, object]] = []
    cloud_bases: list[int] = []
    for token in _METAR_CLOUD_TOKEN_PATTERN.findall(raw_report):
        has_base = len(token) >= 6 and token[3:6].isdigit()
        cover = token[:3] if has_base else token
        base_ft = None
        modifier = None
        if has_base:
            base_ft = int(token[3:6]) * 100
            cloud_bases.append(base_ft)
            modifier = token[6:] or None
        layer = {"token": token, "cover": cover, "base_ft": base_ft}
        if modifier is not None:
            layer["modifier"] = modifier
        cloud_layers.append(layer)
    if not cloud_layers:
        return None, None, []
    return " ".join(layer["token"] for layer in cloud_layers), min(cloud_bases, default=None), cloud_layers


def _metar_weather_summary(raw_report: str | None) -> dict[str, object]:
    if not raw_report:
        return {}

    summary: dict[str, object] = {}
    wind_match = _METAR_WIND_TOKEN_PATTERN.search(raw_report)
    if wind_match is not None:
        direction = wind_match.group("direction")
        summary["wind_direction"] = direction
        if direction != "VRB":
            summary["wind_direction_degrees"] = int(direction)
        summary["wind_speed_kt"] = int(wind_match.group("speed"))
        if wind_match.group("gust") is not None:
            summary["wind_gust_kt"] = int(wind_match.group("gust"))

    visibility_match = _METAR_VISIBILITY_SM_PATTERN.search(raw_report)
    if visibility_match is not None:
        visibility_sm = _parse_metar_visibility_sm(visibility_match)
        if visibility_sm is not None:
            summary["visibility_sm"] = _decimal_to_plain_string(visibility_sm)
            if visibility_match.group("operator") == "P":
                summary["visibility_operator"] = ">"
    elif " CAVOK " in f" {raw_report.upper()} ":
        summary["visibility_cavok"] = True

    weather_codes = _metar_weather_codes(raw_report)
    if weather_codes:
        summary["weather_codes"] = weather_codes

    temp_match = _METAR_TEMP_DEWPOINT_PATTERN.search(raw_report)
    if temp_match is not None:
        temp_c = _parse_metar_signed_temperature_c(temp_match.group("temp"))
        dewpoint_c = _parse_metar_signed_temperature_c(temp_match.group("dewpoint"))
        if temp_c is not None:
            summary["temperature_c"] = _decimal_to_plain_string(temp_c)
        if dewpoint_c is not None:
            summary["dewpoint_c"] = _decimal_to_plain_string(dewpoint_c)
        if temp_c is not None and dewpoint_c is not None:
            summary["dewpoint_spread_c"] = _decimal_to_plain_string(temp_c - dewpoint_c)

    altimeter_match = _METAR_ALTIMETER_INHG_PATTERN.search(raw_report)
    if altimeter_match is not None:
        altimeter_inhg = Decimal(altimeter_match.group("value")) / Decimal("100")
        summary["altimeter_inhg"] = _decimal_to_plain_string(altimeter_inhg)
        summary["pressure_hpa"] = _decimal_to_plain_string(
            (altimeter_inhg * Decimal("33.8638866667")).quantize(Decimal("0.1"))
        )
    else:
        qnh_match = _METAR_QNH_HPA_PATTERN.search(raw_report)
        if qnh_match is not None:
            pressure_hpa = Decimal(qnh_match.group("value"))
            summary["pressure_hpa"] = _decimal_to_plain_string(pressure_hpa)
            summary["altimeter_inhg"] = _decimal_to_plain_string(
                (pressure_hpa * Decimal("0.0295299830714")).quantize(Decimal("0.01"))
            )

    return summary


def _parse_metar_visibility_sm(match: re.Match[str]) -> Decimal | None:
    whole = Decimal(match.group("whole") or "0")
    if match.group("num") is not None and match.group("den") is not None:
        return whole + (Decimal(match.group("num")) / Decimal(match.group("den")))
    if match.group("frac_num") is not None and match.group("frac_den") is not None:
        return Decimal(match.group("frac_num")) / Decimal(match.group("frac_den"))
    return whole


def _parse_metar_signed_temperature_c(raw_value: str) -> Decimal | None:
    value = raw_value.strip().upper()
    if value == "//":
        return None
    if value.startswith("M"):
        return -Decimal(value[1:])
    return Decimal(value)


def _metar_weather_codes(raw_report: str) -> list[str]:
    codes: list[str] = []
    for token in raw_report.replace("=", " ").split():
        code = token.strip().upper()
        if _is_metar_weather_code(code) and code not in codes:
            codes.append(code)
    return codes


def _is_metar_weather_code(code: str) -> bool:
    if not code or any(char.isdigit() for char in code):
        return False
    remaining = code
    if remaining[0] in {"+", "-"}:
        remaining = remaining[1:]
    if remaining.startswith("VC"):
        remaining = remaining[2:]
    consumed_descriptor = False
    while remaining:
        descriptor = next(
            (
                candidate
                for candidate in _METAR_WEATHER_DESCRIPTORS
                if remaining.startswith(candidate)
            ),
            None,
        )
        if descriptor is None:
            break
        consumed_descriptor = True
        remaining = remaining[len(descriptor):]
    if not remaining:
        return consumed_descriptor

    consumed_phenomenon = False
    while remaining:
        phenomenon = next(
            (
                candidate
                for candidate in _METAR_WEATHER_PHENOMENA
                if remaining.startswith(candidate)
            ),
            None,
        )
        if phenomenon is None:
            return False
        consumed_phenomenon = True
        remaining = remaining[len(phenomenon):]
    return consumed_phenomenon


def _metar_weather_code_blocks_warming(code: str) -> bool:
    normalized = code.upper().lstrip("+-")
    return any(fragment in normalized for fragment in _METAR_COOLING_WEATHER_FRAGMENTS)


def _metar_weather_code_is_obscuration(code: str) -> bool:
    normalized = code.upper().lstrip("+-")
    return any(fragment in normalized for fragment in _METAR_OBSCURATION_WEATHER_FRAGMENTS)


def _metadata_decimal(metadata: dict[str, object], key: str) -> Decimal | None:
    value = metadata.get(key)
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (ArithmeticError, ValueError):
        return None


def _decimal_to_plain_string(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _wunderground_same_day_cache_key(
    *,
    request: ForecastRequest,
) -> tuple[str, str, date, str]:
    return (
        _normalize_city_key_for_mapping(request.city_key),
        request.timezone,
        request.target_date,
        str(request.resolution_source.station_id or request.resolution_source.url or ""),
    )


def _detect_first_pullback(hourly_points, *, timezone_name: str, effective_local_time: time):
    peak_point = None
    timezone = ZoneInfo(timezone_name)
    for point in hourly_points:
        if peak_point is None or point.temp_c > peak_point.temp_c:
            peak_point = point
            continue
        local_time = point.ts_utc.astimezone(timezone).time()
        if local_time < effective_local_time:
            continue
        if point.temp_c <= peak_point.temp_c - _PULLBACK_THRESHOLD_C:
            return peak_point, point
    return peak_point, None


def _round_temperature_bucket(value: Decimal) -> int:
    lower_bucket = value.to_integral_value(rounding=ROUND_FLOOR)
    if value - lower_bucket >= Decimal("0.7"):
        return int(lower_bucket + 1)
    return int(lower_bucket)


def _truncate_temperature_bucket(value: Decimal) -> int:
    return int(value)


def _detect_new_high_breakout(
    hourly_points,
    *,
    built_at: datetime,
    bucket_mapper: Callable[[Decimal], int],
) -> tuple[int | None, datetime | None]:
    if len(hourly_points) < 2:
        return None, None
    latest_point = hourly_points[-1]
    prior_points = hourly_points[:-1]
    prior_high_c = max((point.temp_c for point in prior_points), default=None)
    if prior_high_c is None:
        return None, None
    latest_bucket = bucket_mapper(latest_point.temp_c)
    prior_bucket = bucket_mapper(prior_high_c)
    age_minutes = max(0, int((built_at - latest_point.ts_utc).total_seconds() // 60))
    if latest_bucket <= prior_bucket:
        return None, None
    if age_minutes > _NEW_HIGH_SIGNAL_MAX_AGE_MINUTES:
        return None, None
    return prior_bucket, latest_point.ts_utc


def _observation_finalized(
    *,
    request: ForecastRequest,
    built_at: datetime,
    first_pullback_seen: bool,
) -> bool:
    if first_pullback_seen:
        return True
    timezone = ZoneInfo(request.timezone)
    local_now = built_at.astimezone(timezone)
    if local_now.date() > request.target_date:
        return True
    if local_now.date() < request.target_date:
        return False
    if request.latitude is None or request.longitude is None:
        return False
    sunset_hour = _approximate_sunset_hour(
        latitude=request.latitude,
        target_date=request.target_date,
    )
    current_hour = Decimal(str(local_now.hour)) + (Decimal(str(local_now.minute)) / Decimal("60"))
    return current_hour >= sunset_hour


def _approximate_sunset_hour(*, latitude: float, target_date) -> Decimal:
    day_of_year = target_date.timetuple().tm_yday
    latitude_radians = math.radians(latitude)
    declination = math.radians(23.44) * math.sin(2 * math.pi * (284 + day_of_year) / 365)
    cosine_hour_angle = -math.tan(latitude_radians) * math.tan(declination)
    if cosine_hour_angle <= -1:
        daylight_hours = 24.0
    elif cosine_hour_angle >= 1:
        daylight_hours = 0.0
    else:
        daylight_hours = (2 * math.degrees(math.acos(cosine_hour_angle))) / 15.0
    sunset = min(24.0, 12.0 + (daylight_hours / 2.0))
    return Decimal(f"{sunset:.2f}")
