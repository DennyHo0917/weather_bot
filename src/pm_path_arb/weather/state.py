from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from pm_path_arb.weather.models import CityScheduleDayState, CityScheduleLedger


def schedule_key(city_key: str, local_date: date) -> str:
    return f"{city_key.casefold()}::{local_date.isoformat()}"


class FileCityScheduleStore:
    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    def load(self) -> CityScheduleLedger:
        if not self._path.exists():
            return CityScheduleLedger()
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return CityScheduleLedger()
        return CityScheduleLedger.model_validate(payload)

    def save(self, ledger: CityScheduleLedger) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(ledger.model_dump(mode="json"), indent=2, default=str),
            encoding="utf-8",
        )

    def get_day(self, ledger: CityScheduleLedger, *, city_key: str, local_date: date) -> CityScheduleDayState | None:
        return ledger.days.get(schedule_key(city_key, local_date))

    def set_day(self, ledger: CityScheduleLedger, state: CityScheduleDayState) -> None:
        ledger.days[schedule_key(state.city_key, state.local_date)] = state
