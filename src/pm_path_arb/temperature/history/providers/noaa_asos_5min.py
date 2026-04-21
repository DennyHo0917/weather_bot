from __future__ import annotations

import json
from datetime import date
import re

from pm_path_arb.temperature.history.models.schema import ObservationFetchRequest, ObservationRawRecord
from pm_path_arb.temperature.history.parsers.metar_parser import parse_metar
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient
from pm_path_arb.temperature.history.utils.timezone_utils import utc_to_local_iso

_ROOT = "https://www.ncei.noaa.gov/pub/data/asos-fivemin"
_LINE_TIME_PATTERN = re.compile(r"(\d{2})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2}):(\d{2})")


def _iter_months(start_date: date, end_date: date) -> list[tuple[int, int]]:
    months: list[tuple[int, int]] = []
    year = start_date.year
    month = start_date.month
    while (year, month) <= (end_date.year, end_date.month):
        months.append((year, month))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return months


class NoaaAsosFiveMinuteProvider:
    source = "noaa_asos_5min"
    source_priority = 3

    def __init__(self, *, requester: ResilientHttpClient) -> None:
        self._requester = requester

    def fetch(self, request: ObservationFetchRequest) -> list[ObservationRawRecord]:
        station_code = request.station.icao
        if not station_code or not station_code.startswith("K"):
            return []

        rows: list[ObservationRawRecord] = []
        for year, month in _iter_months(request.start_date, request.end_date):
            url = f"{_ROOT}/6401-{year}/64010{station_code}{year}{month:02d}.dat"
            try:
                payload = self._requester.get_text(url)
            except Exception:
                continue
            rows.extend(self._parse_payload(request, payload))

        start_bound = f"{request.start_date.isoformat()}T00:00:00+00:00"
        end_bound = f"{request.end_date.isoformat()}T23:59:59+00:00"
        return [
            row
            for row in rows
            if start_bound <= row.obs_time_utc.isoformat() <= end_bound
        ]

    def _parse_payload(self, request: ObservationFetchRequest, payload: str) -> list[ObservationRawRecord]:
        records: list[ObservationRawRecord] = []
        for raw_line in payload.splitlines():
            line = raw_line.strip()
            if not line or "5-MIN " not in line:
                continue
            raw_text = line.split("5-MIN ", 1)[1].strip().rstrip("$").strip()
            parsed = parse_metar(raw_text, fallback_obs_time_utc=_fallback_from_line(line))
            if parsed.obs_time_utc is None:
                continue
            records.append(
                ObservationRawRecord(
                    station_id=request.station.station_id,
                    icao=request.station.icao,
                    source=self.source,
                    obs_time_utc=parsed.obs_time_utc,
                    obs_time_local=utc_to_local_iso(parsed.obs_time_utc, request.station.timezone),
                    temperature_c=parsed.temperature_c,
                    dewpoint_c=parsed.dewpoint_c,
                    wind_speed_mps=parsed.wind_speed_mps,
                    wind_dir_deg=parsed.wind_dir_deg,
                    cloud_cover_text=parsed.cloud_cover_text,
                    raw_text=raw_text,
                    raw_json=json.dumps({"raw_line": line}, ensure_ascii=True, sort_keys=True),
                    source_priority=self.source_priority,
                    qc_flag="missing" if " NIL" in f" {raw_text} " else "ok",
                )
            )
        return records


def _fallback_from_line(line: str):
    match = _LINE_TIME_PATTERN.search(line)
    if match is None:
        return None
    month = int(match.group(1))
    day = int(match.group(2))
    year = 2000 + int(match.group(3))
    hour = int(match.group(4))
    minute = int(match.group(5))
    from datetime import UTC, datetime

    return datetime(year, month, day, hour, minute, tzinfo=UTC)
