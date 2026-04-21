from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from pm_path_arb.temperature.history.models.schema import ObservationFetchRequest, ObservationRawRecord
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient
from pm_path_arb.temperature.history.utils.timezone_utils import utc_to_local_iso

_URL = "https://www.ncei.noaa.gov/access/services/data/v1"
_NOTES_PATTERN = re.compile(r"(?:isd_station_id|noaa_isd)\s*[:=]\s*([A-Z0-9]+)", re.IGNORECASE)


def _parse_isd_scalar(value: Any, *, divisor: float = 1.0) -> float | None:
    if value in {None, ""}:
        return None
    head = str(value).split(",", 1)[0].strip()
    if not head or head in {"+9999", "-9999", "9999", "99999"}:
        return None
    return round(float(head) / divisor, 3)


def _parse_isd_wind(value: Any) -> tuple[int | None, float | None]:
    if value in {None, ""}:
        return None, None
    pieces = str(value).split(",")
    if len(pieces) < 4:
        return None, None
    direction = None if pieces[0] in {"999", ""} else int(pieces[0])
    speed = None if pieces[3] in {"9999", ""} else round(float(pieces[3]) / 10.0, 3)
    return direction, speed


class NoaaIsdProvider:
    source = "noaa_isd"
    source_priority = 4

    def __init__(self, *, requester: ResilientHttpClient) -> None:
        self._requester = requester

    def fetch(self, request: ObservationFetchRequest) -> list[ObservationRawRecord]:
        station_id = self._station_id(request)
        if station_id is None:
            return []

        payload = self._requester.get_json(
            _URL,
            params={
                "dataset": "global-hourly",
                "stations": station_id,
                "startDate": f"{request.start_date.isoformat()}T00:00:00Z",
                "endDate": f"{request.end_date.isoformat()}T23:59:59Z",
                "format": "json",
            },
        )
        rows = payload if isinstance(payload, list) else []
        parsed_rows: list[ObservationRawRecord] = []
        for row in rows:
            parsed = self._parse_row(request, row)
            if parsed is not None:
                parsed_rows.append(parsed)
        return parsed_rows

    def _station_id(self, request: ObservationFetchRequest) -> str | None:
        configured = request.station.provider_station_ids.get("noaa_isd")
        if configured:
            return configured
        if request.station.notes:
            match = _NOTES_PATTERN.search(request.station.notes)
            if match is not None:
                return match.group(1).upper()
        return None

    def _parse_row(self, request: ObservationFetchRequest, row: dict[str, Any]) -> ObservationRawRecord | None:
        raw_date = row.get("DATE") or row.get("date")
        if raw_date in {None, ""}:
            return None
        obs_time_utc = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00")).astimezone(UTC)
        wind_dir_deg, wind_speed_mps = _parse_isd_wind(row.get("WND") or row.get("wnd"))
        return ObservationRawRecord(
            station_id=request.station.station_id,
            icao=request.station.icao,
            source=self.source,
            obs_time_utc=obs_time_utc,
            obs_time_local=utc_to_local_iso(obs_time_utc, request.station.timezone),
            temperature_c=_parse_isd_scalar(row.get("TMP") or row.get("tmp"), divisor=10.0),
            dewpoint_c=_parse_isd_scalar(row.get("DEW") or row.get("dew"), divisor=10.0),
            wind_speed_mps=wind_speed_mps,
            wind_dir_deg=wind_dir_deg,
            cloud_cover_text=str(row.get("GA1") or row.get("GF1") or row.get("clouds") or "").strip() or None,
            raw_text=None,
            raw_json=json.dumps(row, ensure_ascii=True, sort_keys=True, default=str),
            source_priority=self.source_priority,
            qc_flag="ok",
        )
