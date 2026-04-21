from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime

from pm_path_arb.temperature.history.models.schema import ObservationFetchRequest, ObservationRawRecord
from pm_path_arb.temperature.history.parsers.metar_parser import parse_metar
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient
from pm_path_arb.temperature.history.utils.timezone_utils import utc_to_local_iso

_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"


def _fahrenheit_to_celsius(value: str | None) -> float | None:
    if value in {None, "", "M", "null"}:
        return None
    return round((float(value) - 32.0) * (5.0 / 9.0), 3)


def _knots_to_mps(value: str | None) -> float | None:
    if value in {None, "", "M", "null"}:
        return None
    return round(float(value) * 0.514444, 3)


def _int_or_none(value: str | None) -> int | None:
    if value in {None, "", "M", "null"}:
        return None
    return int(float(value))


class IemMetarProvider:
    source = "iem_metar"
    source_priority = 1

    def __init__(self, *, requester: ResilientHttpClient) -> None:
        self._requester = requester

    def fetch(self, request: ObservationFetchRequest) -> list[ObservationRawRecord]:
        station_code = request.station.icao or request.station.iata or request.station.station_id
        payload = self._requester.get_text(
            _URL,
            params={
                "station": station_code,
                "sts": f"{request.start_date.isoformat()}T00:00:00Z",
                "ets": f"{request.end_date.isoformat()}T23:59:59Z",
                "data": "all",
                "tz": "UTC",
                "missing": "null",
            },
        )
        reader = csv.DictReader(io.StringIO(payload))
        rows: list[ObservationRawRecord] = []
        for row in reader:
            raw_text = row.get("metar") or None
            obs_time_utc = datetime.strptime(str(row["valid"]), "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            parsed = parse_metar(raw_text or "", fallback_obs_time_utc=obs_time_utc)
            cloud_tokens = [str(row.get(f"skyc{index}") or "").strip() for index in range(1, 5)]
            cloud_cover_text = " ".join(token for token in cloud_tokens if token and token != "M") or parsed.cloud_cover_text
            temperature_c = _fahrenheit_to_celsius(row.get("tmpf"))
            dewpoint_c = _fahrenheit_to_celsius(row.get("dwpf"))
            rows.append(
                ObservationRawRecord(
                    station_id=request.station.station_id,
                    icao=request.station.icao,
                    source=self.source,
                    obs_time_utc=obs_time_utc,
                    obs_time_local=utc_to_local_iso(obs_time_utc, request.station.timezone),
                    temperature_c=temperature_c if temperature_c is not None else parsed.temperature_c,
                    dewpoint_c=dewpoint_c if dewpoint_c is not None else parsed.dewpoint_c,
                    wind_speed_mps=_knots_to_mps(row.get("sknt")) or parsed.wind_speed_mps,
                    wind_dir_deg=_int_or_none(row.get("drct")) or parsed.wind_dir_deg,
                    cloud_cover_text=cloud_cover_text,
                    raw_text=raw_text,
                    raw_json=json.dumps(row, ensure_ascii=True, sort_keys=True),
                    source_priority=self.source_priority,
                    qc_flag="ok" if raw_text else "missing",
                )
            )
        return rows
