from __future__ import annotations

import json

from pm_path_arb.temperature.history.models.schema import ForecastFetchRequest, ForecastRawRecord
from pm_path_arb.temperature.history.parsers.taf_parser import parse_iem_taf_rows
from pm_path_arb.temperature.history.utils.retry import ResilientHttpClient

_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/taf.py"


class IemTafProvider:
    source = "iem_taf"
    source_priority = 2

    def __init__(self, *, requester: ResilientHttpClient) -> None:
        self._requester = requester

    def fetch(self, request: ForecastFetchRequest) -> list[ForecastRawRecord]:
        station_code = request.station.iata or request.station.icao
        if not station_code:
            return []

        payload = self._requester.get_text(
            _URL,
            params={
                "station": station_code,
                "sts": f"{request.start_date.isoformat()}T00:00Z",
                "ets": f"{request.end_date.isoformat()}T23:59Z",
                "fmt": "csv",
            },
        )
        records: list[ForecastRawRecord] = []
        for taf in parse_iem_taf_rows(payload):
            records.append(
                ForecastRawRecord(
                    station_id=request.station.station_id,
                    icao=request.station.icao,
                    source=self.source,
                    record_type="taf",
                    issue_time_utc=taf.issue_time_utc,
                    valid_from_utc=taf.valid_from_utc,
                    valid_to_utc=taf.valid_to_utc,
                    raw_taf=taf.raw_taf,
                    parsed_taf_json=taf.parsed_taf_json,
                    raw_json=json.dumps(
                        {
                            "issue_time_utc": taf.issue_time_utc.isoformat(),
                            "valid_from_utc": None if taf.valid_from_utc is None else taf.valid_from_utc.isoformat(),
                            "valid_to_utc": None if taf.valid_to_utc is None else taf.valid_to_utc.isoformat(),
                        },
                        ensure_ascii=True,
                        sort_keys=True,
                    ),
                    source_priority=self.source_priority,
                    qc_flag="ok",
                )
            )
        return records
