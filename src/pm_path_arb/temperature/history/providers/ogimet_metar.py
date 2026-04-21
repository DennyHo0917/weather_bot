from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

from pm_path_arb.temperature.history.models.schema import ObservationFetchRequest, ObservationRawRecord
from pm_path_arb.temperature.history.parsers.metar_parser import parse_metar
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient
from pm_path_arb.temperature.history.utils.timezone_utils import utc_to_local_iso

_URL = "https://www.ogimet.com/display_metars2.php"
_ENTRY_PATTERN = re.compile(
    r"SA\s+(\d{2})/(\d{2})/(\d{4})\s+(\d{2}):(\d{2})->\s+([^\n]+)",
    re.MULTILINE,
)


class OgimetMetarProvider:
    source = "ogimet_metar"
    source_priority = 2

    def __init__(self, *, requester: ResilientHttpClient) -> None:
        self._requester = requester

    def fetch(self, request: ObservationFetchRequest) -> list[ObservationRawRecord]:
        station_code = request.station.icao
        if not station_code:
            return []

        rows: list[ObservationRawRecord] = []
        current = request.start_date
        while current <= request.end_date:
            chunk_end = min(request.end_date, current + timedelta(days=2))
            html = self._requester.get_text(
                _URL,
                params={
                    "lang": "en",
                    "lugar": station_code,
                    "tipo": "SA",
                    "ord": "DIR",
                    "nil": "SI",
                    "fmt": "html",
                    "ano": current.year,
                    "mes": current.month,
                    "day": current.day,
                    "hora": 0,
                    "anof": chunk_end.year,
                    "mesf": chunk_end.month,
                    "dayf": chunk_end.day,
                    "horaf": 23,
                    "minf": 59,
                },
            )
            rows.extend(self._parse_html(request, html))
            current = chunk_end + timedelta(days=1)
        return rows

    def _parse_html(self, request: ObservationFetchRequest, html: str) -> list[ObservationRawRecord]:
        records: list[ObservationRawRecord] = []
        for match in _ENTRY_PATTERN.finditer(html):
            obs_time_utc = datetime(
                year=int(match.group(3)),
                month=int(match.group(2)),
                day=int(match.group(1)),
                hour=int(match.group(4)),
                minute=int(match.group(5)),
                tzinfo=UTC,
            )
            raw_text = match.group(6).strip()
            parsed = parse_metar(raw_text, fallback_obs_time_utc=obs_time_utc)
            records.append(
                ObservationRawRecord(
                    station_id=request.station.station_id,
                    icao=request.station.icao,
                    source=self.source,
                    obs_time_utc=parsed.obs_time_utc or obs_time_utc,
                    obs_time_local=utc_to_local_iso(parsed.obs_time_utc or obs_time_utc, request.station.timezone),
                    temperature_c=parsed.temperature_c,
                    dewpoint_c=parsed.dewpoint_c,
                    wind_speed_mps=parsed.wind_speed_mps,
                    wind_dir_deg=parsed.wind_dir_deg,
                    cloud_cover_text=parsed.cloud_cover_text,
                    raw_text=raw_text,
                    raw_json=json.dumps(
                        {
                            "obs_time_utc": obs_time_utc.isoformat(),
                            "raw_text": raw_text,
                        },
                        ensure_ascii=True,
                        sort_keys=True,
                    ),
                    source_priority=self.source_priority,
                    qc_flag="missing" if " NIL" in f" {raw_text} " else "ok",
                )
            )
        return records
