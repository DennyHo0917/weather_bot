from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def station_zone(timezone_name: str) -> ZoneInfo:
    return ZoneInfo(timezone_name)


def local_day_bounds_utc(local_date: date, timezone_name: str) -> tuple[datetime, datetime]:
    zone = station_zone(timezone_name)
    start_local = datetime.combine(local_date, time.min, tzinfo=zone)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def utc_to_local_iso(value: datetime, timezone_name: str) -> str:
    return value.astimezone(station_zone(timezone_name)).isoformat()


def utc_to_local_date(value: datetime, timezone_name: str) -> date:
    return value.astimezone(station_zone(timezone_name)).date()


def iter_local_dates(start_date: date, end_date: date) -> list[date]:
    values: list[date] = []
    current = start_date
    while current <= end_date:
        values.append(current)
        current += timedelta(days=1)
    return values
